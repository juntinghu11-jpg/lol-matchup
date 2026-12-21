"""Local companion for the matchup page: follows champ select in the League client.

A browser page cannot talk to the League client, so this program does it:
  - reads the client's local API (127.0.0.1 only, GET only, read-only),
  - keeps one small draft state (champion ids, positions, phase, timestamp; no names),
  - serves the page, its public data files and that state from http://127.0.0.1:<port>/,
  - reviews the logged-in player's recent games (/games, /game/<id>; scoring in score.py).
    Game reviews identify players by team, role and champion only. A small reference file of
    derived numbers (no names, no ids; games keyed by a salted hash) is kept in the user's
    profile folder, never in this repository.

The client's lockfile password stays in memory. It is never printed, logged, written to
disk or returned by any route. This program never writes to the client, never starts or
stops any League or Riot process and never sends keyboard or mouse input.
Standard library only.

  python live.py                run with the League client open
  python live.py --demo         scripted draft, no client needed
  python live.py --games-dir D  game reviews from saved <id>_game.json / <id>_timeline.json files
"""
import argparse
import base64
import contextlib
import hashlib
import http.client
import json
import os
import re
import ssl
import subprocess
import sys
import threading
import tempfile
import time
import urllib.error
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))    # score.py sits next to this file (also under python -I)
import score  # noqa: E402

UA = "lol-matchup-live/0.1 (local companion; python-urllib)"
DEFAULT_SITE = "https://juntinghu11-jpg.github.io/lol-matchup/"
DEFAULT_PORT = 8766
SITE_DIR = Path(__file__).resolve().parent.parent / "site"
CLIENT_HOST = "127.0.0.1"          # the only host the unverified SSL context is ever used for
CLIENT_TIMEOUT = 2
UPSTREAM_TIMEOUT = 10
UPSTREAM_MAX = 32 * 1024 * 1024
JSON_TTL = 600
IDMAP_TTL = 600                    # an unknown champion id refetches the id map at most this often
IDMAP_RETRY = 30                   # after a failed fetch
LOCKFILE_RETRY = 5
PS_THROTTLE = 30                   # PowerShell fallback at most this often
PS_NEGATIVE_TTL = 120              # after it found no client, wait this long before asking again
CREATE_NO_WINDOW = 0x08000000      # Windows: no console window for the child (pythonw / packaged app)
POLL_SELECT = 1
POLL_IDLE = 3
LIVE_PHASES = ("ChampSelect", "GameStart", "InProgress")
ROLE_MAP = {"top": "top", "jungle": "jungle", "middle": "mid", "bottom": "adc", "utility": "support",
            "mid": "mid", "adc": "adc", "support": "support"}
DATA_RE = re.compile(r"^/data/([a-z]+(?:-[a-z]+)?)\.json$")
IMG_RE = re.compile(r"^/img/([A-Za-z]+)\.png$")
PAGE_RE = re.compile(r"^[a-z0-9-]+\.html$")
GAME_RE = re.compile(r"^/game/([0-9]{1,15})$")
BLIND_KEYS = ("cid", "role")                 # all a blind-review roster shows per player
GAME_FILE_RE = re.compile(r"^([0-9]{1,15})_game\.json$")
REVIEW_QUEUES = (400, 420, 440, 480, 490)     # normal draft, ranked solo, flex, swiftplay, quickplay
REVIEW_LIST = 20                               # games listed by /games
GAME_MAX_BODY = 32 * 1024 * 1024               # game detail and timeline can be large
REPO_DIR = Path(__file__).resolve().parent.parent
STORE_DIR_NAME = "lol-matchup-review"


def log(msg):
    """All console output goes through here (a caller may replace live.log). A windowed app has
    no stdout (sys.stdout is None): then nothing is printed."""
    out = sys.stdout
    if out is None:
        return
    try:
        print(msg, file=out, flush=True)
    except (OSError, ValueError):
        pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None                    # a 3xx surfaces as HTTPError and counts as an upstream failure


OPENER = urllib.request.build_opener(_NoRedirect)


def http_get(url, limit=UPSTREAM_MAX):
    """GET without following redirects; raises ValueError if the body is over `limit` bytes."""
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with OPENER.open(req, timeout=UPSTREAM_TIMEOUT) as r:
        body = r.read(limit + 1)
    if len(body) > limit:
        raise ValueError("response too large")
    return body


# ---------- lockfile and client ----------

def parse_lockfile(text):
    """'LeagueClient:<pid>:<port>:<password>:https' -> (port, password) or None."""
    parts = text.strip().split(":")
    if len(parts) != 5 or parts[4] != "https":
        return None
    try:
        port = int(parts[2])
    except ValueError:
        return None
    if not 0 < port < 65536 or not parts[3]:
        return None
    return port, parts[3]


def default_lockfiles():
    paths = [Path(f"{x}:\\Riot Games\\League of Legends\\lockfile") for x in "CDEFG"]
    paths.append(Path("/Applications/League of Legends.app/Contents/LoL/lockfile"))
    return paths


class LockfileFinder:
    def __init__(self, explicit=None):
        self.explicit = explicit
        self.ps_next = 0.0          # earliest time the PowerShell fallback may run again
        self.ps_path = None         # lockfile path it found last time (reused while it still reads)

    def _candidates(self):
        if self.explicit:
            yield Path(self.explicit)
        env = os.environ.get("LOL_LOCKFILE")
        if env:
            yield Path(env)
        yield from default_lockfiles()

    def _from_process(self):
        """Windows only: install folder of the running client. Reads ExecutablePath only,
        never the command line (it holds the auth token). Runs PowerShell at most every
        PS_THROTTLE seconds, and only every PS_NEGATIVE_TTL seconds after it found nothing;
        a path it found is reused without PowerShell while that lockfile still reads."""
        if sys.platform != "win32":
            return None
        if self.ps_path is not None and self._read(self.ps_path):
            return self.ps_path
        now = time.time()
        if now < self.ps_next:
            return None
        # the WQL query names ExecutablePath, so CommandLine (which holds the auth token) is never loaded
        cmd = ("Get-CimInstance -Query \"SELECT ExecutablePath FROM Win32_Process "
               "WHERE Name='LeagueClientUx.exe'\" | Select-Object -ExpandProperty ExecutablePath")
        kw = {"creationflags": CREATE_NO_WINDOW} if sys.platform == "win32" else {}
        try:
            r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd],
                               capture_output=True, text=True, timeout=10, **kw)
            out = (r.stdout or "").strip()
        except (OSError, subprocess.SubprocessError, ValueError):
            out = ""
        line = out.splitlines()[0].strip() if out else ""
        self.ps_path = Path(line).parent / "lockfile" if line else None
        self.ps_next = now + (PS_THROTTLE if self.ps_path else PS_NEGATIVE_TTL)
        return self.ps_path

    def candidates(self):
        """Yields (port, password) for every lockfile that exists and parses, in order. The caller
        tries each one: a stale lockfile may be listed before the live one."""
        for p in self._candidates():
            creds = self._read(p)
            if creds:
                yield creds
        extra = self._from_process()
        creds = self._read(extra) if extra else None
        if creds:
            yield creds

    @staticmethod
    def _read(path):
        try:
            if path.is_file():
                return parse_lockfile(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            pass
        return None


class ClientError(Exception):
    """Any failure talking to the client. The message is generic on purpose."""


class BadResponse(Exception):
    """The client answered 200 but the body is not valid JSON (for example truncated)."""


class Lcu:
    """GET-only reader for the League client API on 127.0.0.1."""

    def __init__(self, port, password, max_body=4_000_000):
        self._port = port
        self._max_body = max_body
        self._auth = "Basic " + base64.b64encode(f"riot:{password}".encode()).decode()
        # The client uses a self-signed Riot certificate. This context is only ever used
        # for CLIENT_HOST (127.0.0.1) below.
        self._ctx = ssl.create_default_context()
        self._ctx.check_hostname = False
        self._ctx.verify_mode = ssl.CERT_NONE

    def _request(self, path):
        conn = None
        try:
            conn = http.client.HTTPSConnection(CLIENT_HOST, self._port, timeout=CLIENT_TIMEOUT, context=self._ctx)
            conn.request("GET", path, headers={"Authorization": self._auth, "Accept": "application/json"})
            resp = conn.getresponse()
            body = resp.read(getattr(self, "_max_body", 4_000_000))
            status = resp.status
        except (OSError, http.client.HTTPException, ssl.SSLError):
            raise ClientError("client request failed") from None
        finally:
            if conn is not None:
                conn.close()
        return status, body

    def get(self, path):
        """-> (status, parsed JSON or None). Raises ClientError when the client is unreachable
        or refuses the credentials (401/403: a restarted client has a new password)."""
        status, body = self._request(path)
        if status in (401, 403):
            raise ClientError("client request failed")
        if status != 200:
            return status, None
        try:
            return status, json.loads(body)
        except ValueError:
            raise BadResponse("unparseable response") from None


# ---------- the site (page, data files, icons) ----------

class Site:
    def __init__(self, base, local_data):
        self.base = base if base.endswith("/") else base + "/"
        self.local_data = local_data
        self.cache = {}                       # key -> (stored_at, bytes)
        self.lock = threading.Lock()

    def _upstream(self, rel):
        return http_get(self.base + rel)

    def fetch(self, kind, name):
        """kind 'data' or 'img'. -> (status, bytes or None): 200, 404 or 502."""
        key = f"{kind}/{name}"
        ttl = JSON_TTL if kind == "data" else None
        with self.lock:
            hit = self.cache.get(key)
        if hit and (ttl is None or time.time() - hit[0] < ttl):
            return 200, hit[1]
        if self.local_data:
            p = SITE_DIR / kind / name
            try:
                return (200, p.read_bytes()) if p.is_file() else (404, None)
            except OSError:
                return 404, None
        try:
            body = self._upstream(key)
        except urllib.error.HTTPError as e:
            return (404, None) if e.code == 404 else (502, None)
        except (urllib.error.URLError, OSError, ValueError):
            return 502, None
        looks_ok = (body[:1] in (b"{", b"[")) if kind == "data" else body.startswith(b"\x89PNG")
        if not looks_ok:
            return 502, None
        with self.lock:
            self.cache[key] = (time.time(), body)
        return 200, body

    def ddragon_version(self):
        status, body = self.fetch("data", "index.json")
        if status == 200:
            try:
                v = json.loads(body).get("ddragon")
                if isinstance(v, str) and re.fullmatch(r"[0-9.]+", v):
                    return v
            except (ValueError, AttributeError):
                pass
        return json.loads(http_get("https://ddragon.leagueoflegends.com/api/versions.json"))[0]


class IdMap:
    """Numeric champion id -> Data Dragon id. Fetched once, refetched when an unknown id shows up."""

    def __init__(self, site):
        self.site = site
        self.map = {}
        self.next_try = 0.0

    def _load(self):
        ver = self.site.ddragon_version()
        url = f"https://ddragon.leagueoflegends.com/cdn/{ver}/data/en_US/champion.json"
        doc = json.loads(http_get(url))
        data = doc.get("data") if isinstance(doc, dict) else None
        if not isinstance(data, dict):
            raise ValueError("unexpected champion.json shape")
        new = {}
        for cid, c in data.items():
            if isinstance(c, dict) and isinstance(cid, str):
                num = int_id(c.get("key"))
                if num:
                    new[num] = cid
        if not new:
            raise ValueError("empty champion map")
        return new

    def get(self, num):
        if not num:
            return None
        if num not in self.map and time.time() >= self.next_try:
            try:
                self.map = self._load()
                self.next_try = time.time() + IDMAP_TTL
            except (urllib.error.URLError, OSError, ValueError, IndexError, TypeError, AttributeError):
                self.next_try = time.time() + IDMAP_RETRY
                log("could not load the champion id map, will retry")
        return self.map.get(num)


# ---------- draft state (pure functions, tested in test_live.py) ----------

def int_id(v):
    if isinstance(v, bool):
        return 0
    if isinstance(v, int):
        return v if v > 0 else 0
    if isinstance(v, str) and v.isascii() and v.isdigit():   # "²".isdigit() is True but int("²") raises
        return int(v)
    return 0


def role_of(v):
    return ROLE_MAP.get(v.lower()) if isinstance(v, str) else None


def empty_me():
    return {"cid": None, "pos": None, "locked": False, "intent": None}


def make_state(phase, client=True, live=False, me=None, ally=None, enemy=None, bans=None, sel=None):
    st = {"v": 1, "client": client, "phase": phase, "live": live, "me": me or empty_me(),
          "ally": ally or [], "enemy": enemy or [], "bans": bans or [], "t": int(time.time())}
    if sel:
        st["sel"] = sel                   # opaque champ-select token, see SelToken
    return st


def offline_state():
    return make_state("None", client=False)


def pick_locked(actions, cell):
    """True if the cell has a completed pick action, False if it has only unfinished ones,
    None if the session lists no pick action for it."""
    found = False
    for group in actions if isinstance(actions, list) else []:
        for a in group if isinstance(group, list) else []:
            if isinstance(a, dict) and a.get("type") == "pick" and a.get("actorCellId") == cell:
                if a.get("completed") is True:
                    return True
                found = True
    return False if found else None


def read_player(p, actions, to_cid):
    cell = p.get("cellId")
    champ = to_cid(int_id(p.get("championId")))
    intent = to_cid(int_id(p.get("championPickIntent")))
    done = pick_locked(actions, cell)
    # no pick action listed for this cell: a champion in the slot counts as picked
    locked = champ is not None and done is not False
    return {"cell": cell, "champ": champ, "intent": intent, "locked": locked, "pos": role_of(p.get("assignedPosition"))}


def as_list(v):
    return v if isinstance(v, list) else []


def safe_player(p, actions, to_cid):
    """read_player that never raises: one odd entry must not break the rest of the draft."""
    try:
        return read_player(p, actions, to_cid) if isinstance(p, dict) else None
    except (TypeError, ValueError, AttributeError, KeyError):
        return None


def has_content(state):
    return bool(state) and bool(state["me"]["cid"] or state["me"]["intent"] or state["ally"] or state["enemy"] or state["bans"])


def session_usable(session):
    """True when the session has at least one real player entry: an int cellId or a champion
    (picked or hovered). A session of placeholders such as {"myTeam": [{}]} is not usable."""
    if not isinstance(session, dict):
        return False
    for key in ("myTeam", "theirTeam"):
        for p in as_list(session.get(key)):
            if isinstance(p, dict) and (
                    (isinstance(p.get("cellId"), int) and not isinstance(p.get("cellId"), bool))
                    or int_id(p.get("championId")) or int_id(p.get("championPickIntent"))):
                return True
    return False


def champ_select_state(session, to_cid, sel=None):
    """Champ-select session JSON -> draft state. `sel`: the opaque token of this champ select."""
    session = session if isinstance(session, dict) else {}
    actions = session.get("actions")
    local = session.get("localPlayerCellId")
    mine, ally = empty_me(), []
    for p in as_list(session.get("myTeam")):
        r = safe_player(p, actions, to_cid)
        if r is None:
            continue
        if local is not None and r["cell"] == local:
            hover = r["champ"] or r["intent"]
            mine = {"cid": r["champ"] if r["locked"] else None, "pos": r["pos"], "locked": r["locked"],
                    "intent": None if r["locked"] else hover}
        else:
            cid = r["champ"] or r["intent"]
            if cid:
                ally.append({"cid": cid, "pos": r["pos"], "locked": r["locked"]})
    enemy = []
    for p in as_list(session.get("theirTeam")):
        r = safe_player(p, actions, to_cid)
        cid = r and (r["champ"] or r["intent"])
        if cid:
            enemy.append({"cid": cid, "pos": r["pos"], "locked": r["locked"]})
    bans = []
    b = session.get("bans")
    for key in ("myTeamBans", "theirTeamBans"):
        for n in as_list(b.get(key)) if isinstance(b, dict) else []:
            cid = to_cid(int_id(n))
            if cid and cid not in bans:
                bans.append(cid)
    return make_state("ChampSelect", live=True, me=mine, ally=ally, enemy=enemy, bans=bans, sel=sel)


def slot_positions(session, to_cid):
    """{puuid: assigned position} for my team's champ-select slots. Positions belong to the player,
    not the champion, so a champion trade after the snapshot keeps everyone's position. Kept in
    memory only (never in the state, never logged)."""
    out = {}
    session = session if isinstance(session, dict) else {}
    for p in as_list(session.get("myTeam")):
        r = safe_player(p, session.get("actions"), to_cid)
        u = p.get("puuid") if isinstance(p, dict) else None
        if r is not None and r["pos"] and isinstance(u, str) and u:
            out[u] = r["pos"]
    return out


def find_by_puuid(teams, puuid):
    if puuid:
        for i, team in enumerate(teams):
            for p in team:
                if isinstance(p, dict) and p.get("puuid") == puuid:
                    return i, p
    return None


def find_by_champions(teams, snap, to_cid):
    """Fallback when the puuid is unavailable. Matches the snapshot's champions against each team.
    Returns None when the snapshot is thin (fewer than two known champions on my side) or the
    match is ambiguous. The entry for "me" is the one with my snapshot champion, or None when that
    is not exactly one entry. This cannot see a champion trade made after the snapshot, which is
    why the puuid is the primary way."""
    me_cid = snap["me"]["cid"]
    known = {a["cid"] for a in snap["ally"]} | ({me_cid} if me_cid else set())
    if len(known) < 2:
        return None
    champs = [[to_cid(int_id(p.get("championId"))) if isinstance(p, dict) else None for p in team] for team in teams]
    scores = [sum(1 for c in cs if c in known) for cs in champs]
    best = max(scores)
    if best < 2 or scores.count(best) > 1:
        return None
    i = scores.index(best)
    mine = [p for p, c in zip(teams[i], champs[i]) if me_cid and c == me_cid]
    return i, (mine[0] if len(mine) == 1 else None)


def gameflow_state(phase, gf, my_puuid, to_cid, snapshot, slot_pos=None):
    """Gameflow session -> draft state for GameStart/InProgress.
    "Me" is the entry whose puuid is mine (the puuid is only compared here, never stored in the
    state). Without a puuid, champion matching is a fallback; when it is ambiguous or the snapshot is
    thin, there is no "me" rather than a guess. I am never listed among the allies. Anything the
    gameflow data lacks (positions, bans, champions it does not list) is kept from the snapshot.
    Positions follow the player: by puuid from `slot_pos` when known; otherwise, when I traded my
    champion with an ally, the ally now holding my old champion takes that ally's old position."""
    snap = snapshot or make_state(phase, live=True)
    kept = dict(snap, phase=phase, live=True, client=True, t=int(time.time()))
    data = gf.get("gameData") if isinstance(gf, dict) else None
    teams = [as_list(data.get(k)) for k in ("teamOne", "teamTwo")] if isinstance(data, dict) else []
    if len(teams) != 2 or not (teams[0] or teams[1]):
        return kept                       # gameflow has no player data yet: nothing to contradict the snapshot
    by_puuid = find_by_puuid(teams, my_puuid)
    found = by_puuid or find_by_champions(teams, snap, to_cid)
    if found is None:
        return dict(kept, me=empty_me())
    i, me_entry = found
    pos_ally = {a["cid"]: a["pos"] for a in snap["ally"]}
    pos_enemy = {a["cid"]: a["pos"] for a in snap["enemy"]}
    gf_me = to_cid(int_id(me_entry.get("championId"))) if me_entry else None
    if by_puuid:
        me = dict(snap["me"])
        if gf_me:
            me.update(cid=gf_me, locked=True, intent=None)
    elif me_entry and gf_me:
        me = dict(snap["me"], cid=gf_me, locked=True, intent=None)
    else:
        me = empty_me()
    me_cid = me["cid"]
    old_me = snap["me"]["cid"]
    if (by_puuid or me_entry) and old_me and me_cid and old_me != me_cid and me_cid in pos_ally:
        pos_ally[old_me] = pos_ally.pop(me_cid)                  # the two champions were exchanged
    slot_pos = slot_pos or {}
    only = None if (by_puuid or me_entry) else set(pos_ally)      # without a "me": only champions already known as allies

    def lst(team, positions, skip, old, cap, allowed=None):
        out, seen = [], set()
        for p in team:
            if isinstance(p, dict) and p is not skip:
                cid = to_cid(int_id(p.get("championId")))
                if cid and cid not in seen and cid != me_cid and (allowed is None or cid in allowed):
                    u = p.get("puuid")
                    pos = slot_pos.get(u) if isinstance(u, str) and u in slot_pos else positions.get(cid)
                    out.append({"cid": cid, "pos": pos, "locked": True})
                    seen.add(cid)
        for e in old:
            if len(out) < cap and e["cid"] not in seen and e["cid"] != me_cid:
                out.append(dict(e))
                seen.add(e["cid"])
        return out

    return make_state(phase, live=True, me=me, ally=lst(teams[i], pos_ally, me_entry, snap["ally"], 4, only),
                      enemy=lst(teams[1 - i], pos_enemy, None, snap["enemy"], 5), bans=snap["bans"], sel=snap.get("sel"))


def summary(state):
    """One short line of champion names for the console; only changes are printed."""
    me = state["me"]
    return "me={}{} ally={} enemy={}".format(
        me["cid"] or me["intent"] or "-", "/" + me["pos"] if me["pos"] else "",
        len(state["ally"]), ",".join(e["cid"] for e in state["enemy"]) or "-")


# ---------- champ-select token ----------

class SelToken:
    """Opaque short token for the current champ select, so the page can tell a new champ select
    from the same one after a connection gap. Derived as a truncated SHA-256 of a per-process
    random salt plus a value from the session that is constant within one select: the chat room
    id (chatDetails.multiUserChatId), else a non-zero gameId (both "reliable ids"), else a counter
    that goes up each time the phase enters ChampSelect from another phase.
    Once a reliable id is seen for the current select it is bound to the current token (also when
    the token was made from the counter before the id appeared). A later DIFFERENT reliable id
    means a new select and a new token, even if no other phase was seen in between; coming back
    (after a connection gap) to a select whose reliable id was already bound returns its token.
    Raw values stay in memory (a few recent ones) and are never put in the state, printed or logged.
    Field names are taken from community documentation and are unverified on a real client."""

    KEEP = 16                      # reliable ids remembered for reconnects

    def __init__(self, salt=None):
        self._salt = salt if salt is not None else os.urandom(16)
        self._counter = 0
        self._token = None
        self._bound = None         # reliable id bound to the current token
        self._in_select = False
        self._known = {}           # reliable id -> token, most recent last

    @staticmethod
    def raw_value(session):
        if not isinstance(session, dict):
            return None
        chat = session.get("chatDetails")
        muc = chat.get("multiUserChatId") if isinstance(chat, dict) else None
        if isinstance(muc, str) and muc:
            return "chat:" + muc
        gid = session.get("gameId")
        if isinstance(gid, int) and not isinstance(gid, bool) and gid > 0:
            return "game:%d" % gid
        return None

    def _reset(self):
        self._token = None
        self._bound = None

    def phase(self, phase):
        """Call on every poll with the phase; entering ChampSelect starts a new select."""
        if phase == "ChampSelect":
            if not self._in_select:
                self._in_select = True
                self._counter += 1
                self._reset()
        else:
            self._in_select = False
            self._reset()

    def lost(self):
        self._in_select = False
        self._reset()

    def current(self):
        """The token of the select in progress, or None."""
        return self._token if self._in_select else None

    def _remember(self, raw, token):
        self._known.pop(raw, None)
        self._known[raw] = token
        while len(self._known) > self.KEEP:
            self._known.pop(next(iter(self._known)))

    def _hash(self, raw):
        return hashlib.sha256(self._salt + raw.encode("utf-8")).hexdigest()[:12]

    def token(self, session):
        """Token for the select in progress; None while there is no usable session yet."""
        if not self._in_select or not session_usable(session):
            return self._token
        raw = self.raw_value(session)
        if raw is not None and self._bound is not None and raw != self._bound:
            self._counter += 1                         # a different select without a visible gap
            self._reset()
        if self._token is None:
            if raw is not None:
                self._token = self._known.get(raw) or self._hash(raw)
            else:
                self._token = self._hash("count:%d" % self._counter)
        if raw is not None and self._bound is None:
            self._bound = raw
            self._remember(raw, self._token)
        return self._token


def demo_sel(cycle):
    return hashlib.sha256(b"demo:%d" % cycle).hexdigest()[:12]


# ---------- poller ----------

PHASE_PATH = "/lol-gameflow/v1/gameflow-phase"
BAD_PHASE_LIMIT = 3                # non-200 phase answers in a row before the client counts as lost


APP_NAME = "lol-matchup"            # /draft says which tool answers and in which mode (the launcher checks both)


class Draft:
    """Shared state: written by one poller thread, read by request threads. Every /draft answer
    carries app (APP_NAME) and mode ("demo" or "live"), in every phase and state."""

    def __init__(self, mode="live"):
        self.lock = threading.Lock()
        self.state = offline_state()
        self.mode = "demo" if mode == "demo" else "live"
        self.boot = os.urandom(8).hex()           # fixed for the life of the process (one Draft per run)

    def set(self, state):
        with self.lock:
            self.state = state

    def mark_stale(self):
        """A poll failed to parse: flag the old frame instead of letting it pass as fresh (t is kept)."""
        with self.lock:
            self.state = dict(self.state, stale=True)

    def json(self):
        with self.lock:
            return json.dumps(dict(self.state, app=APP_NAME, mode=self.mode), separators=(",", ":")).encode()


class Poller:
    """Reads the client and updates the draft. step() does one poll and returns the seconds to sleep."""

    def __init__(self, draft, finder, idmap, lcu_factory=Lcu):
        self.draft, self.finder, self.idmap, self.factory = draft, finder, idmap, lcu_factory
        self.lcu = None
        self.puuid = None
        self.snapshot = None
        self.slot_pos = {}                # {puuid: position} of my team in champ select, memory only
        self.last_phase = None
        self.last_line = None
        self.waiting_logged = False
        self.bad_phase = 0
        self.sel = SelToken()

    def _connect(self):
        """Tries every lockfile candidate; the first whose client answers wins. -> first phase reply or None."""
        for creds in self.finder.candidates():
            lcu = self.factory(*creds)
            try:
                first = lcu.get(PHASE_PATH)
            except (ClientError, BadResponse):
                continue
            if first[0] != 200 or not isinstance(first[1], str):
                continue                  # something else is listening on that port
            self.lcu, self.puuid, self.bad_phase = lcu, None, 0
            self.waiting_logged = False
            log("client found")
            return first
        return None

    def _lost(self):
        self.lcu = None
        self.snapshot = None
        self.slot_pos = {}
        self.sel.lost()
        self.draft.set(offline_state())
        if not self.waiting_logged:
            log("waiting for the League client...")
            self.waiting_logged = True
        self.last_phase = None

    def step(self):
        try:
            first = self.lcu.get(PHASE_PATH) if self.lcu else self._connect()
            if first is None:
                self._lost()
                return LOCKFILE_RETRY
            return self._poll(first)
        except ClientError:
            # port and password change when the client restarts (401/403, refused): look again
            self._lost()
            return LOCKFILE_RETRY
        except Exception:
            log("unexpected error while reading the client, continuing")
            self.draft.mark_stale()
            return POLL_IDLE

    def _poll(self, first):
        status, phase = first
        if status != 200 or not isinstance(phase, str):
            self.bad_phase += 1
            if self.bad_phase >= BAD_PHASE_LIMIT:
                raise ClientError("client request failed")
            self.draft.mark_stale()
            return POLL_IDLE
        self.bad_phase = 0
        self.sel.phase(phase)
        if phase == "ChampSelect":
            st, session = self.lcu.get("/lol-champ-select/v1/session")
            parsed = None
            if st == 200 and session_usable(session):
                parsed = champ_select_state(session, self.idmap.get, sel=self.sel.token(session))
            # a snapshot from another champ select (another sel token) is never reused
            same_select = (self.snapshot is not None and self.sel.current() is not None
                           and self.snapshot.get("sel") == self.sel.current())
            if parsed is not None and same_select and has_content(self.snapshot) \
                    and self.snapshot["bans"] and not parsed["bans"]:
                parsed = None             # bans never disappear inside one champ select: a race, not an update
            if parsed is not None:
                state = self.snapshot = parsed
                self.slot_pos = slot_positions(session, self.idmap.get)
            elif has_content(self.snapshot) and same_select:
                # the session can vanish a moment before the phase changes: never wipe what we know
                state = dict(self.snapshot, phase="ChampSelect", live=True, t=int(time.time()))
            else:
                state = champ_select_state(None, self.idmap.get)
        elif phase in LIVE_PHASES:
            st, gf = self.lcu.get("/lol-gameflow/v1/session")
            if self.puuid is None and st == 200:
                # the puuid only tells which team is mine; kept in memory for this connection
                st2, me = self.lcu.get("/lol-summoner/v1/current-summoner")
                p = me.get("puuid") if st2 == 200 and isinstance(me, dict) else None
                self.puuid = p if isinstance(p, str) and p else None
            state = gameflow_state(phase, gf if st == 200 else None, self.puuid, self.idmap.get, self.snapshot,
                                   self.slot_pos if self.snapshot is not None else None)
        else:
            self.snapshot = None
            self.slot_pos = {}
            state = make_state(phase)
        self.draft.set(state)
        if phase != self.last_phase:
            log("champ select started" if phase == "ChampSelect" else f"phase: {phase}")
            self.last_phase = phase
            self.last_line = None
        line = summary(state) if state["live"] else None
        if line and line != self.last_line:
            log("draft: " + line)
        self.last_line = line
        return POLL_SELECT if phase == "ChampSelect" else POLL_IDLE


def poll_client(draft, finder, idmap):
    poller = Poller(draft, finder, idmap)
    while True:
        time.sleep(poller.step())


# ---------- demo ----------

DEMO_ENEMY = ["LeeSin", "Ahri", "Garen", "Jinx", "Thresh"]
DEMO_ALLY = [("Ornn", "top"), ("Orianna", "mid"), ("Kaisa", "adc"), ("Lulu", "support")]
DEMO_PERIOD = 40


def demo_state(elapsed):
    """Scripted draft, repeating every DEMO_PERIOD seconds."""
    t = elapsed % DEMO_PERIOD
    sel = demo_sel(int(elapsed // DEMO_PERIOD))
    if t >= 35:
        return make_state("None")
    n_enemy = max(0, min(5, int((t - 2) // 3) + 1)) if t >= 2 else 0
    n_ally = max(0, min(4, int((t - 3) // 3) + 1)) if t >= 3 else 0
    ally = [{"cid": c, "pos": p, "locked": True} for c, p in DEMO_ALLY[:n_ally]]
    enemy = [{"cid": c, "pos": None, "locked": True} for c in DEMO_ENEMY[:n_enemy]]
    bans = ["Yasuo", "Zed", "Yone"] if t >= 1 else []
    if t >= 28:
        return make_state("InProgress", live=True, me={"cid": "Ekko", "pos": "jungle", "locked": True, "intent": None},
                          ally=ally, enemy=enemy, bans=bans, sel=sel)
    me = {"cid": None, "pos": "jungle", "locked": False, "intent": None}
    if t >= 22:
        me = {"cid": "Ekko", "pos": "jungle", "locked": True, "intent": None}
    elif t >= 17:
        me["intent"] = "Ekko"
    return make_state("ChampSelect", live=True, me=me, ally=ally, enemy=enemy, bans=bans, sel=sel)


def run_demo(draft):
    start = time.time()
    last = None
    while True:
        state = demo_state(time.time() - start)
        draft.set(state)
        line = state["phase"] + " " + summary(state)
        if line != last:
            log("demo: " + line)
            last = line
        time.sleep(0.5)


# ---------- game review (scoring is in score.py) ----------

class NoGame(Exception):
    """The id is not one of the logged-in player's listed games (or the file is missing)."""


class IdentityChanged(NoGame):
    """The logged-in player changed (or was lost) between the start of a review request and its
    answer: the data must not be shown under the new identity. Served as 409."""


SECRET_NAME = "review-secret.bin"         # next to the reference store: the install secret for `acct`
IDENTITY_MAX_AGE = 10.0                   # seconds between identity re-reads driven by /draft polling


def load_install_secret(store_path):
    """32 random bytes created once next to the reference store and kept there (also across
    --clear-store). Never printed or served. None when there is no store file location or the
    file cannot be read or created; then `acct` is null."""
    if store_path is None:
        return None
    path = Path(store_path).parent / SECRET_NAME
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        except FileExistsError:
            fd = None
        if fd is not None:
            with os.fdopen(fd, "wb") as f:
                f.write(os.urandom(32))
        with open(path, "rb") as f:
            data = f.read(33)
    except OSError:
        return None
    return data if len(data) == 32 else None


def acct_tag(secret, data):
    """16 hex of HMAC-SHA256(install secret, data): stable per account on this PC, opaque without the secret."""
    if not secret or not data:
        return None
    import hmac
    return hmac.new(secret, data, hashlib.sha256).hexdigest()[:16]


def default_store_path():
    """The user's profile data folder, never the repository."""
    if sys.platform == "win32" and os.environ.get("LOCALAPPDATA"):
        base = Path(os.environ["LOCALAPPDATA"])
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / STORE_DIR_NAME / "reference.json"


def inside(path, folder):
    try:
        Path(path).resolve().relative_to(Path(folder).resolve())
        return True
    except ValueError:
        return False


STORE_TOOL = "lol-matchup-review"   # marker: a file without it is not a store of this tool
STORE_VERSION = 3                       # v3: every row carries the account tag "a" (rows of v2 had none)
STORE_OLD_VERSIONS = (2,)               # own older schemas: replaced by an empty v3 store, rows dropped
ACCT_RE = re.compile(r"[0-9a-f]{16}")
STORE_LOCK_TIMEOUT = 5.0           # seconds to wait for the cross-process lock before skipping a write


class RefStore:
    """Local reference store: one JSON file of derived per-player metric rows (role, queue, patch,
    a 'me' flag and metric values rounded to 3 decimals; no names, ids, champions or team side).
    Games are keyed by a salted SHA-256 of the game id; the random salt lives in the same file.
    The file is never inside the repository.

    A new store is created only when the file does not exist. An existing file that is not a valid
    store of this tool (unreadable, corrupt, other schema, someone else's file) is left untouched:
    the store is "unavailable", nothing is written this run and scores use layer A only.
    Writes take a cross-process lock (a .lock file next to the store), re-read the file, merge by
    game key, write a temp file and replace; memory is updated only after the replace succeeded.
    path=None: memory only (demo), never written."""

    def __init__(self, path):
        self.path = Path(path) if path is not None else None
        if self.path is not None and inside(self.path, REPO_DIR):
            raise ValueError("the reference store must not be inside the repository")
        self.lock = threading.Lock()
        self.available = True
        self.migrated = False
        self._doc = self._empty()
        if self.path is None:
            return
        if not self.path.exists():
            with self._file_lock() as got:
                if got and not self.path.exists():
                    if not self._write(self._doc):
                        self.available = False
                    return
        doc = self._read_file()
        if doc is None and self._old_own():
            # our own older schema: its rows have no account, so they cannot be kept; start empty
            with self._file_lock() as got:
                if got and self._old_own() and self._write(self._doc):
                    self.migrated = True
                    return
            doc = self._read_file()
        if doc is None:
            self.available = False        # leave the file alone; a fresh salt keeps key() working
        else:
            self._doc = doc

    @staticmethod
    def _empty():
        return {"tool": STORE_TOOL, "v": STORE_VERSION, "salt": os.urandom(16).hex(), "rows": [], "seen": []}

    @staticmethod
    def valid(doc):
        return (isinstance(doc, dict) and doc.get("tool") == STORE_TOOL and doc.get("v") == STORE_VERSION
                and isinstance(doc.get("salt"), str) and re.fullmatch(r"[0-9a-f]{32}", doc["salt"]) is not None
                and isinstance(doc.get("rows"), list) and all(isinstance(r, dict) for r in doc["rows"])
                and isinstance(doc.get("seen"), list) and all(isinstance(k, str) for k in doc["seen"]))

    def _read_file(self):
        try:
            doc = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return doc if self.valid(doc) else None

    @staticmethod
    def valid_old(doc):
        return (isinstance(doc, dict) and doc.get("tool") == STORE_TOOL and doc.get("v") in STORE_OLD_VERSIONS
                and RefStore.valid(dict(doc, v=STORE_VERSION)))

    def _old_own(self):
        try:
            return self.valid_old(json.loads(self.path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return False

    @contextlib.contextmanager
    def _file_lock(self):
        """Exclusive lock on <store>.lock across processes; yields False on timeout or error."""
        fh = None
        got = False
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fh = open(str(self.path) + ".lock", "a+b")
            deadline = time.time() + STORE_LOCK_TIMEOUT
            while True:
                try:
                    if sys.platform == "win32":
                        import msvcrt
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    got = True
                    break
                except OSError:
                    if time.time() >= deadline:
                        break
                    time.sleep(0.05)
        except OSError:
            got = False
        try:
            yield got
        finally:
            if fh is not None:
                if got:
                    try:
                        if sys.platform == "win32":
                            import msvcrt
                            fh.seek(0)
                            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                        else:
                            import fcntl
                            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                    except OSError:
                        pass
                fh.close()

    def _write(self, doc):
        tmp = None
        try:
            fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".ref-", suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(doc, f, separators=(",", ":"))
            os.replace(tmp, self.path)
            return True
        except OSError:
            if tmp:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
            return False

    def key(self, gid):
        with self.lock:
            salt = self._doc["salt"]
        return hashlib.sha256((salt + ":" + str(int(gid))).encode()).hexdigest()[:16]

    # Every read and write is inside one account's partition (rows tagged "a" = acct). Without an
    # account tag the store is not used at all.

    def has(self, key, acct):
        with self.lock:
            return bool(acct) and any(r.get("g") == key and r.get("a") == acct for r in self._doc["rows"])

    def rows(self, acct):
        with self.lock:
            if not (self.available and acct):
                return []
            return [{k: v for k, v in r.items() if k != "a"} for r in self._doc["rows"] if r.get("a") == acct]

    def my_role(self, key, acct):
        with self.lock:
            for r in self._doc["rows"]:
                if acct and r.get("g") == key and r.get("a") == acct and r.get("me"):
                    return r.get("r")
        return None

    PATCH_RE = re.compile(r"\d{1,3}\.\d{1,3}")

    @classmethod
    def row_ok(cls, r, key):
        """A row may enter the store only with its game key, a queue id, a patch and a role."""
        q = r.get("q") if isinstance(r, dict) else None
        p = r.get("p") if isinstance(r, dict) else None
        return (isinstance(r, dict) and r.get("g") == key and isinstance(q, int) and not isinstance(q, bool)
                and q > 0 and isinstance(p, str) and cls.PATCH_RE.fullmatch(p) is not None
                and r.get("r") in score.ROLES and isinstance(r.get("m"), dict))

    @staticmethod
    def _merge(doc, key, rows, acct):
        """-> new doc with the rows of a game not yet stored for this account, or the same doc when
        it is: the first complete record of a game wins and is never replaced."""
        if any(r.get("g") == key and r.get("a") == acct for r in doc["rows"]):
            return doc
        return dict(doc, rows=list(doc["rows"]) + [dict(r, a=acct) for r in rows])

    def put(self, key, rows, acct):
        """Store the rows of one game for one account. Rows enter only when every row has queue,
        patch and role (a refused or degraded read is never written) and the account tag is valid;
        a game already stored for that account is never replaced. True when the store holds rows
        of that game for that account."""
        if not rows or not all(self.row_ok(r, key) for r in rows):
            return False
        if not (isinstance(acct, str) and ACCT_RE.fullmatch(acct)):
            return False
        with self.lock:
            if self.path is None:
                self._doc = self._merge(self._doc, key, rows, acct)
                return True
            if not self.available:
                return False
            with self._file_lock() as got:
                if not got:
                    log("game review: reference store busy, write skipped")
                    return False
                disk = self._read_file() if self.path.exists() else self._empty() | {"salt": self._doc["salt"]}
                if disk is None or disk["salt"] != self._doc["salt"]:
                    self.available = False         # replaced or damaged by someone else: stop writing
                    return False
                merged = self._merge(disk, key, rows, acct)
                if merged == disk:
                    self._doc = disk
                    return True
                if not self._write(merged):
                    return False
                self._doc = merged
                return True


def valid_store_file(path):
    """True when path is a readable, valid reference store of this tool."""
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return RefStore.valid(doc) or RefStore.valid_old(doc)


def clear_store(path):
    """--clear-store: delete the store file after checking it is a valid store of this tool. -> message."""
    path = Path(path)
    if not path.exists():
        return "no reference store at %s" % path
    if not valid_store_file(path):
        return "not deleted: %s is not a reference store of this tool" % path
    st = RefStore.__new__(RefStore)          # only for the lock helper; nothing is created or read
    st.path = path
    with st._file_lock() as got:
        if not got:
            return "not deleted: the store is in use"
        try:
            path.unlink()
        except OSError:
            return "not deleted: could not remove %s" % path
    try:
        os.unlink(str(path) + ".lock")
    except OSError:
        pass
    return "deleted %s" % path


def game_summary(game, me_pid):
    """One /games entry from a game JSON (list or detail shape). me_pid may be None."""
    me = None
    for p in as_list(game.get("participants")):
        if isinstance(p, dict) and me_pid is not None and p.get("participantId") == me_pid:
            me = p
    ver = game.get("gameVersion") if isinstance(game.get("gameVersion"), str) else ""
    st = me.get("stats") if me and isinstance(me.get("stats"), dict) else {}
    return {"id": int_id(game.get("gameId")), "queue": game.get("queueId") if isinstance(game.get("queueId"), int) else None,
            "patch": ".".join(ver.split(".")[:2]), "minutes": round(score.parse_duration(game) / 60, 1),
            "win": st.get("win") if isinstance(st.get("win"), bool) else None,
            "my": {"cid": None, "cnum": int_id(me.get("championId")) if me else 0, "role": None}}


def me_by_puuid(game, puuid):
    """participantId whose puuid matches; the puuid is compared in memory only."""
    if not puuid:
        return None
    for i in as_list(game.get("participantIdentities")):
        pl = i.get("player") if isinstance(i, dict) else None
        if isinstance(pl, dict) and pl.get("puuid") == puuid and isinstance(i.get("participantId"), int):
            return i["participantId"]
    return None


def reviewable(game):
    return (isinstance(game, dict) and game.get("mapId") == 11 and game.get("queueId") in REVIEW_QUEUES
            and game.get("gameMode") in ("CLASSIC", None))


class FileGames:
    """Development source: saved <id>_game.json / <id>_timeline.json files in a folder the user
    names. Read-only. The local player is the puuid present in the most files (more than half,
    and unique); it is only compared in memory. Like the client path, only the listed games
    (the newest REVIEW_LIST reviewable ones) can be opened, the file's own gameId must match its
    name, and the local player must be in the game."""

    def __init__(self, folder):
        self.sess = os.urandom(8).hex()           # one fixed random epoch per run
        self.epoch, self.acct = 1, None
        self.folder = Path(folder)
        self.ids = sorted((int(m.group(1)) for m in (GAME_FILE_RE.match(p.name) for p in self.folder.iterdir())
                           if m and (self.folder / (m.group(1) + "_timeline.json")).is_file()), reverse=True)
        self._puuid = self._find_me()
        self.listed = None

    def _read(self, gid, kind):
        try:
            return json.loads((self.folder / ("%d_%s.json" % (gid, kind))).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise NoGame() from None

    def _find_me(self):
        count = {}
        for gid in self.ids:
            try:
                g = self._read(gid, "game")
            except NoGame:
                continue
            for i in as_list(g.get("participantIdentities")) if isinstance(g, dict) else []:
                pl = i.get("player") if isinstance(i, dict) else None
                pu = pl.get("puuid") if isinstance(pl, dict) else None
                if isinstance(pu, str) and pu:
                    count[pu] = count.get(pu, 0) + 1
        top = sorted(count.values(), reverse=True)
        if not top or top[0] * 2 <= len(self.ids) or (len(top) > 1 and top[1] == top[0]):
            return None
        return next(pu for pu, n in count.items() if n == top[0])

    def _ok(self, gid, g):
        return reviewable(g) and int_id(g.get("gameId")) == gid

    def set_secret(self, secret):
        self.acct = acct_tag(secret, b"games-dir")

    def ident(self):
        return (self.epoch, self.sess, self.acct)

    def refresh_async(self):
        pass                                      # the saved files' player never changes during a run

    def recent(self, cap=None):
        if cap is not None:
            cap.append(self.ident())
        out = []
        for gid in self.ids:
            try:
                g = self._read(gid, "game")
            except NoGame:
                continue
            if self._ok(gid, g):
                out.append((g.get("gameCreation") if isinstance(g.get("gameCreation"), int) else 0, gid, g))
        out.sort(key=lambda x: (-x[0], -x[1]))
        out = out[:REVIEW_LIST]
        self.listed = {gid for _, gid, _ in out}
        return [game_summary(g, me_by_puuid(g, self._puuid)) for _, _, g in out]

    def load(self, gid, cap=None):
        if self.listed is None:
            self.recent()
        if cap is not None:
            cap.append(self.ident())
        if gid not in self.listed:
            raise NoGame()
        g, t = self._read(gid, "game"), self._read(gid, "timeline")
        if not self._ok(gid, g) or not isinstance(t, dict):
            raise NoGame()
        me = me_by_puuid(g, self._puuid)
        if me is None:
            raise NoGame()
        return g, t, me

    def all_ids(self):
        if self.listed is None:
            self.recent()
        return sorted(self.listed, reverse=True)

    def champ_names(self):
        return {}


class ClientGames:
    """The logged-in player's games from the League client: GET only, 127.0.0.1 only, through Lcu.
    Only games in the player's own recent list can be opened. The identity (current puuid, kept in
    memory only), the listed ids and every detail read belong to one connection generation: a
    reconnect or a change of the logged-in player clears the list, and a detail read that spans a
    change is discarded. The logged-in player must be a participant of the game."""
    LIST = "/lol-match-history/v1/products/lol/current-summoner/matches?begIndex=0&endIndex=%d"
    GAME = "/lol-match-history/v1/games/%d"
    TIMELINE = "/lol-match-history/v1/game-timelines/%d"
    ME = "/lol-summoner/v1/current-summoner"
    CHAMPS = "/lol-game-data/assets/v1/champion-summary.json"

    def __init__(self, finder, lcu_factory=Lcu):
        self.finder, self.factory = finder, lcu_factory
        self.lcu = None
        self.puuid = None
        self.gen = 0
        self.listed = set()
        self.sess = None                          # opaque epoch for the page's cache, see _new_generation
        self.epoch, self.acct, self.secret = 0, None, None
        self._ident = (0, None, None)
        self.checked, self.refreshing = 0.0, False
        self.refresh_lock = threading.Lock()
        self.lock = threading.Lock()

    def set_secret(self, secret):
        self.secret = secret

    def ident(self):
        """(epoch, sess, acct) of the current identity, read as one tuple."""
        return self._ident

    def _new_generation(self, puuid):
        self.gen += 1
        self.puuid = puuid
        self.listed = set()
        # a fresh random token whenever the identity is (re)established or lost; never derived from it
        new = os.urandom(8).hex() if puuid else None
        if new != self.sess:
            self.epoch += 1
        self.sess = new
        self.acct = acct_tag(self.secret, puuid.encode()) if puuid else None
        self._ident = (self.epoch, self.sess, self.acct)

    def refresh_async(self):
        """Re-reads who is logged in, at most every IDENTITY_MAX_AGE seconds, in the background
        (driven by /draft polling, so the identity is known before any review request). One GET
        to 127.0.0.1; a lost client clears the identity."""
        now = time.monotonic()
        with self.refresh_lock:
            if self.refreshing or (self.checked and now - self.checked < IDENTITY_MAX_AGE):
                return
            self.refreshing, self.checked = True, now

        def go():
            try:
                with self.lock:
                    try:
                        self._check_identity()
                    except (ClientError, BadResponse):
                        self.lcu = None
                        if self.sess is not None:
                            self._new_generation(None)
            finally:
                self.checked, self.refreshing = time.monotonic(), False
        threading.Thread(target=go, daemon=True).start()

    @staticmethod
    def _puuid_of(st, me):
        return me["puuid"] if st == 200 and isinstance(me, dict) and isinstance(me.get("puuid"), str) and me["puuid"] else None

    def _connect(self):
        for creds in self.finder.candidates():
            lcu = self.factory(*creds)
            lcu._max_body = GAME_MAX_BODY
            try:
                pu = self._puuid_of(*lcu.get(self.ME))
            except (ClientError, BadResponse):
                continue
            if pu:
                self.lcu = lcu
                self._new_generation(pu)          # every (re)connect starts a new generation
                return
        raise ClientError("client request failed")

    def _get(self, path):
        """GET with one reconnect; raises ClientError when no client answers."""
        for attempt in (0, 1):
            if self.lcu is None:
                self._connect()
            try:
                return self.lcu.get(path)
            except ClientError:
                self.lcu = None
                if attempt:
                    raise
        raise ClientError("client request failed")

    def _check_identity(self):
        """Asks who is logged in; a different player starts a new generation."""
        pu = self._puuid_of(*self._get(self.ME))
        if pu is None:
            raise ClientError("client request failed")
        if pu != self.puuid:
            self._new_generation(pu)

    def _confirm(self, gen, puuid):
        """After the data requests: the same connection and the same player as before them, else
        the result is discarded, the list cleared and the answer is "not found"."""
        try:
            self._check_identity()
        except ClientError:
            self._new_generation(None)
            raise IdentityChanged() from None
        if self.gen != gen or self.puuid != puuid:
            if self.gen == gen:
                self._new_generation(self.puuid)
            raise IdentityChanged()

    def recent(self, cap=None):
        with self.lock:
            self._check_identity()
            gen, puuid = self.gen, self.puuid
            if cap is not None:
                cap.append(self._ident)
            st, d = self._get(self.LIST % REVIEW_LIST)
            self._confirm(gen, puuid)              # identity re-read after the list request
            games = (d.get("games") or {}).get("games") if st == 200 and isinstance(d, dict) else None
            out = []
            for g in as_list(games):
                if reviewable(g) and int_id(g.get("gameId")):
                    out.append(game_summary(g, me_by_puuid(g, self.puuid)))
            self.listed = {x["id"] for x in out}
            return out

    def load(self, gid, cap=None):
        with self.lock:
            self._check_identity()
            listed = gid in self.listed
        if not listed:
            self.recent()
        with self.lock:
            gen, puuid = self.gen, self.puuid
            if cap is not None:
                cap.append(self._ident)
            if gid not in self.listed:
                raise NoGame()
            st, g = self._get(self.GAME % gid)
            st2, t = self._get(self.TIMELINE % gid)
            self._confirm(gen, puuid)              # identity re-read after the detail and timeline requests
            if st != 200 or st2 != 200 or not isinstance(g, dict) or not isinstance(t, dict) or int_id(g.get("gameId")) != gid:
                raise NoGame()
            me = me_by_puuid(g, self.puuid)        # the identity read after the requests
            if me is None:
                raise NoGame()
            return g, t, me

    def all_ids(self):
        return sorted(self.listed, reverse=True)

    def champ_names(self):
        """numeric id -> Data Dragon id from the client's own asset list (alias), if it answers."""
        try:
            with self.lock:
                st, d = self._get(self.CHAMPS)
        except (ClientError, BadResponse):
            return {}
        out = {}
        for c in as_list(d) if st == 200 else []:
            if isinstance(c, dict) and int_id(c.get("id")) and isinstance(c.get("alias"), str) and re.fullmatch(r"[A-Za-z]+", c["alias"]):
                out[int_id(c["id"])] = c["alias"]
        return out


class Reviewer:
    """Ties a game source, the reference store and the site's public data (lane data, champion
    tags) to score.py. Output: the /games and /game/<id> JSON."""

    def __init__(self, source, store, site, idmap=None):
        self.source, self.store, self.site, self.idmap = source, store, site, idmap
        self.names = {}
        self.lock = threading.Lock()
        self.backfilling = False
        # per account (acct, key): games read this run and found unreviewable / reviewable (my role)
        self.skip = {}
        self.ok = {}
        self.blind = False                        # --blind: blind review routes enabled
        source.set_secret(load_install_secret(store.path))

    def _data(self, name):
        st, body = self.site.fetch("data", name)
        if st != 200:
            return None
        try:
            return json.loads(body)
        except ValueError:
            return None

    def lane_expect(self):
        out = {}
        for role in score.ROLES:
            d = self._data("lane-%s.json" % role)
            if isinstance(d, dict):
                out[role] = d
        return out

    def champ_info(self, nums):
        if not self.names:
            self.names = self.source.champ_names()
        tags = self._data("champs.json") or {}
        out = {}
        for n in nums:
            cid = self.names.get(n) or (self.idmap.get(n) if self.idmap else None)
            if cid:
                t = tags.get(cid, {}).get("tags") if isinstance(tags.get(cid), dict) else None
                out[n] = {"id": cid, "tags": t if isinstance(t, list) else None}
        return out

    def store_state(self, acct):
        if not (self.store.available and acct):
            return "unavailable"
        return "memory" if self.store.path is None else "ok"

    def store_notes(self, acct):
        out = [] if self.store.available and acct else [{"k": "store", "state": "unavailable"}]
        if self.store.migrated:
            out.append({"k": "store", "state": "migrated"})      # older rows had no account and were dropped
        return out

    def _features(self, gid, cap=None):
        """Reads and derives one game for the identity captured during its read; the result is
        recorded only in that identity's account partition, and only if it is still current."""
        cap = [] if cap is None else cap
        g, t, me = self.source.load(gid, cap)
        nums = [int_id(p.get("championId")) for p in as_list(g.get("participants")) if isinstance(p, dict)]
        roles = score.infer_roles(g, t)
        f = score.features(g, t, roles, self.champ_info(nums), me)
        key = self.store.key(gid)
        rows = score.metric_rows(f, key)
        ident = cap[0] if cap else self.source.ident()
        if self.source.ident() != ident:
            raise IdentityChanged()
        acct = ident[2]
        if rows:
            if acct:
                self.store.put(key, rows, acct)
            self.ok[(acct, key)] = next((pl["role"] for pl in f["players"].values() if pl["me"]), None)
        else:
            self.skip[(acct, key)] = score.refusal(f["meta"]) or "no_rows"   # not retried this run
        return f, key

    def _known(self, key, acct):
        return self.store.has(key, acct) or (acct, key) in self.skip or (acct, key) in self.ok

    def sess(self):
        return self.source.ident()[1]

    def ident(self):
        return self.source.ident()

    def refresh(self):
        self.source.refresh_async()

    def _bind(self, cap, out):
        """Labels a response with the identity captured before its reads, or refuses it when the
        identity changed meanwhile (the data would belong to another account)."""
        if not cap or self.source.ident() != cap[0]:
            raise IdentityChanged()
        epoch, sess, acct = cap[0]
        out.update(sess=sess, epoch=epoch, acct=acct)
        return out

    def backfill(self, ids, ident=None):
        """Reads listed games not yet known for the identity it started with (feeds layer B and
        the blind list). Stops, discarding the game in flight, as soon as the identity changes."""
        ident = ident or self.source.ident()
        acct = ident[2]
        n = 0
        for gid in ids:
            if self.source.ident() != ident:
                break
            key = self.store.key(gid)
            if self._known(key, acct):
                continue
            try:
                self._features(gid)
                n += 1 if self.store.available and self.store.has(key, acct) else 0
            except IdentityChanged:
                break                             # another account: its own list will be read
            except ClientError:
                continue                          # transient: tried again on a later request
            except (NoGame, BadResponse, OSError, ValueError, KeyError, TypeError, AttributeError):
                if self.source.ident() != ident:
                    break                         # "not listed" after a switch is not about this game
                self.skip[(acct, key)] = "unreadable"   # not reviewable this run; leaves `pending`
        return n

    def backfill_async(self, ids, ident=None):
        with self.lock:
            if self.backfilling:
                return
            self.backfilling = True

        def go():
            try:
                n = self.backfill(ids, ident)
                if n:
                    log("game review: added %d game(s) to the local reference" % n)
            finally:
                with self.lock:
                    self.backfilling = False
        threading.Thread(target=go, daemon=True).start()

    def games(self, background=True, blind=False):
        cap = []
        lst = self.source.recent(cap)
        ident = cap[0] if cap else self.source.ident()
        acct = ident[2]
        if blind:
            return self._bind(cap, self._blind_list(lst, background, ident))
        names = self.champ_info([x["my"]["cnum"] for x in lst if x["my"]["cnum"]])
        for x in lst:
            c = x["my"].pop("cnum")
            key = self.store.key(x["id"])
            x["my"]["cid"] = (names.get(c) or {}).get("id") or (c or None)
            x["my"]["role"] = self.store.my_role(key, acct) or self.ok.get((acct, key))
            why = self.skip.get((acct, key))
            if why:
                x["refused"] = why                # "remake", "short", ... (known once the game was read)
        missing = [x["id"] for x in lst if not self._known(self.store.key(x["id"]), acct)]
        if missing and background:
            self.backfill_async(missing, ident)
        return self._bind(cap, {"v": 1, "games": lst, "notes": self.store_notes(acct)})

    def _blind_list(self, lst, background, ident):
        """Blind review list: only games known to be reviewable, and no field that reveals the
        result (no win, no refusal reason). Never reads games itself: unread games are counted in
        `pending` and read by the background backfill (started here if it is not running)."""
        names = self.champ_info([x["my"]["cnum"] for x in lst if x["my"]["cnum"]])
        acct = ident[2]
        out, unread = [], []
        for x in lst:
            key = self.store.key(x["id"])
            role = self.store.my_role(key, acct) or self.ok.get((acct, key))
            if (acct, key) in self.skip:
                continue
            if (acct, key) not in self.ok and not self.store.has(key, acct):
                unread.append(x["id"])
                continue
            c = x["my"]["cnum"]
            out.append({"id": x["id"], "queue": x["queue"], "patch": x["patch"], "minutes": x["minutes"],
                        "my": {"cid": (names.get(c) or {}).get("id") or (c or None), "role": role}})
        if unread and background:
            self.backfill_async(unread, ident)
        return {"v": 1, "blind": True, "games": out, "pending": len(unread), "notes": self.store_notes(acct)}

    def game(self, gid, blind=False):
        cap = []
        f, key = self._features(gid, cap)
        if blind:
            # rosters only: no scores, reasons, flags, winner, "me" marker or minutes
            teams = [[], []]
            order = lambda q: (f["players"][q]["team"], score.ROLES.index(f["players"][q]["role"])
                               if f["players"][q]["role"] in score.ROLES else 9, q)
            for q in sorted(f["players"], key=order):
                pl = f["players"][q]
                teams[0 if pl["team"] == 100 else 1].append({"cid": pl["cid"] or pl["cnum"], "role": pl["role"]})
            out = {"v": 1, "id": gid, "blind": True, "teams": teams}
            why = score.refusal(f["meta"])
            if why:
                out["refused"] = why
            return self._bind(cap, out)
        acct = cap[0][2] if cap else None
        ref = score.build_reference(self.store.rows(acct), f["meta"]["queue"], exclude=key)
        res = score.score(f, ref, self.lane_expect())
        # Riot's policies do not allow a channel for evaluating other players: the others are only champion and role.
        # They are scored in memory because a score is relative to the game, and dropped here
        for p in (p for team in res["teams"] for p in team if not p["me"]):
            p.update(total=None, sub=None, plus=[], minus=[], flags=[])
        out = {"v": 1, "id": gid, "minutes": res["minutes"], "queue": res["queue"], "patch": res["patch"],
               "refused": res["refused"], "winner": res["winner"], "sides": res["sides"], "teams": res["teams"],
               "ref": dict(res["ref"], store=self.store_state(acct)),
               "notes": res["notes"] + self.store_notes(acct), "cannot": res["cannot"]}
        return self._bind(cap, out)


# ---------- http ----------

def make_handler(draft, site, port, page="index.html", reviewer=None, review_off=None):
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    index_path = SITE_DIR / "index.html"
    page_path = SITE_DIR / page

    class Handler(BaseHTTPRequestHandler):
        server_version = "lol-matchup-live"
        timeout = 10                   # drop stalled connections

        def log_message(self, fmt, *args):
            pass

        def _send(self, status, body, ctype="text/plain; charset=utf-8", cache="no-cache"):
            body = body if body is not None else b""
            try:
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", cache)
                self.send_header("X-Content-Type-Options", "nosniff")
                if status == 405:
                    self.send_header("Allow", "GET, HEAD")
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

        def _route(self):
            hosts = self.headers.get_all("Host") or []
            if len(hosts) != 1 or hosts[0].strip().lower() not in allowed_hosts:
                return self._send(403, b"forbidden host")
            parts = urlsplit(self.path)
            path = parts.path
            if path in ("/", "/index.html", "/" + page):
                target = index_path if path == "/index.html" else page_path
                try:
                    return self._send(200, target.read_bytes(), "text/html; charset=utf-8")
                except OSError:
                    return self._send(404, b"page not found")
            if path == "/draft":
                body = draft.json()
                # the review source's identity epoch, so the page can drop cached games (no client request here)
                if reviewer is not None:
                    reviewer.refresh()             # background identity read, at most every IDENTITY_MAX_AGE s
                    epoch, sess, acct = reviewer.ident()
                else:
                    epoch, sess, acct = None, None, None
                extra = {"review": reviewer is not None, "blind": bool(reviewer is not None and reviewer.blind),
                         "boot": draft.boot, "sess": sess, "epoch": epoch, "acct": acct}
                body = body[:-1] + b"," + json.dumps(extra, separators=(",", ":")).encode()[1:]
                return self._send(200, body, "application/json", "no-store")
            if parts.query and not (reviewer is not None and parts.query == "blind=1"):
                if path == "/games" or GAME_RE.match(path):
                    return self._send(400, b"bad query")      # ?blind=1 is the only query a review route takes
            if reviewer is not None and (path == "/games" or GAME_RE.match(path)):
                return self._review(path, parts.query == "blind=1")
            if review_off and (path == "/games" or GAME_RE.match(path)):
                body = json.dumps({"error": "review disabled", "note": review_off}, separators=(",", ":")).encode()
                return self._send(404, body, "application/json", "no-store")
            m = DATA_RE.match(path)
            if m:
                return self._file(site.fetch("data", m.group(1) + ".json"), "application/json")
            m = IMG_RE.match(path)
            if m:
                return self._file(site.fetch("img", m.group(1) + ".png"), "image/png")
            return self._send(404, b"not found")

        def _review(self, path, blind=False):
            def js(status, obj):
                if status == 200:
                    obj = dict(obj, boot=draft.boot)
                return self._send(status, json.dumps(obj, separators=(",", ":")).encode(), "application/json", "no-store")
            if blind and not reviewer.blind:
                return js(404, {"error": "blind_disabled"})
            try:
                if path == "/games":
                    return js(200, reviewer.games(blind=blind))
                return js(200, reviewer.game(int(GAME_RE.match(path).group(1)), blind=blind))
            except IdentityChanged:
                return js(409, {"error": "identity_changed"})
            except NoGame:
                return js(404, {"error": "unknown game"})
            except ClientError:
                return js(503, {"error": "client not available"})
            except Exception:
                # never echo exception text: it could carry data from the game files
                log("game review failed (%s)" % sys.exc_info()[0].__name__)
                return js(500, {"error": "review failed"})

        def _file(self, result, ctype):
            status, body = result
            if status == 200:
                return self._send(200, body, ctype)
            return self._send(status, b"not found" if status == 404 else b"upstream fetch failed")

        def do_GET(self):
            self._route()

        def do_HEAD(self):
            self._route()

        def _no(self):
            self._send(405, b"method not allowed")

        do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _no

    return Handler


class PortBusy(Exception):
    """The local port cannot be bound (another copy running?). The message is user-facing."""


class HelperServer(ThreadingHTTPServer):
    # On Windows SO_REUSEADDR lets a second server bind a port that already has a live listener, so
    # PortBusy would never fire; elsewhere keep it so a port closed a moment ago can be bound again.
    allow_reuse_address = sys.platform != "win32"


def bind_server(port, handler):
    try:
        server = HelperServer(("127.0.0.1", port), handler)
    except OSError:
        raise PortBusy(f"cannot listen on 127.0.0.1:{port}; is another copy running? Try --port.") from None
    server.daemon_threads = True
    return server


def main(argv=None, on_ready=None):
    """argv: arguments without the program name (None: sys.argv[1:]). on_ready(url, server), if
    given, is called from this thread once the server is bound and before it serves, instead of
    opening the browser; it may start a thread that later calls server.shutdown(), after which
    main() returns. Raises PortBusy when the port is taken. SITE_DIR and log are read at call time."""
    ap = argparse.ArgumentParser(description="Local companion: the matchup page follows League champ select.")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--lockfile", help="path to the League client lockfile")
    ap.add_argument("--site", default=DEFAULT_SITE, help="where data files and icons come from")
    ap.add_argument("--local-data", action="store_true", help="serve site/data and site/img from this checkout")
    ap.add_argument("--demo", action="store_true", help="scripted draft, no client needed")
    ap.add_argument("--no-open", action="store_true", help="do not open the browser")
    ap.add_argument("--page", default="index.html", help="which page in site/ the root URL serves (default index.html)")
    ap.add_argument("--games-dir", help="development: review saved <id>_game.json / <id>_timeline.json files from this folder instead of the client")
    ap.add_argument("--store", help="reference store file (default: %s)" % default_store_path())
    ap.add_argument("--blind", action="store_true", help="enable the blind review routes (off by default)")
    ap.add_argument("--clear-store", action="store_true", help="delete the reference store (after checking it is one) and exit")
    args = ap.parse_args(argv)
    if not PAGE_RE.match(args.page) or not (SITE_DIR / args.page).is_file():
        ap.error("--page must be a file name like index.html that exists in site/")
    if not re.match(r"^https?://", args.site):
        ap.error("--site must start with http:// or https://")
    if args.games_dir and not Path(args.games_dir).is_dir():
        ap.error("--games-dir must be an existing folder")
    store_path = Path(args.store) if args.store else default_store_path()
    if inside(store_path, REPO_DIR):
        ap.error("--store must be outside the repository")
    if args.clear_store:
        log(clear_store(store_path))
        return

    draft = Draft("demo" if args.demo else "live")
    site = Site(args.site, args.local_data)
    idmap = IdMap(site)
    reviewer, review_off = None, None
    if args.games_dir:
        # demo never writes the real store: memory only unless --store was given explicitly
        store = RefStore(store_path if (args.store or not args.demo) else None)
        reviewer = Reviewer(FileGames(args.games_dir), store, site, idmap)
    elif args.demo:
        review_off = "demo mode: game review needs --games-dir"     # never reads the client's match history
    else:
        reviewer = Reviewer(ClientGames(LockfileFinder(args.lockfile)), RefStore(store_path), site, idmap)
    if reviewer is not None:
        reviewer.blind = bool(args.blind)
    if reviewer is not None and reviewer.store.migrated:
        log("game review: the reference store had an older format without accounts; it was emptied and refills from your games")
    if reviewer is not None and not reviewer.store.available:
        log("game review: the reference store could not be read; it is left untouched and scores use layer A only")
    server = bind_server(args.port, make_handler(draft, site, args.port, args.page, reviewer, review_off))
    port = server.server_port
    if port != args.port:                 # --port 0: the Host check must use the port actually bound
        server.RequestHandlerClass = make_handler(draft, site, port, args.page, reviewer, review_off)
    try:
        if args.games_dir:
            source = reviewer.source
            n = reviewer.backfill(source.all_ids())
            log("game review: %d saved game(s) found, %d added to the local reference" % (len(source.all_ids()), n))
        if args.demo:
            threading.Thread(target=run_demo, args=(draft,), daemon=True).start()
        else:
            threading.Thread(target=poll_client, args=(draft, LockfileFinder(args.lockfile), idmap), daemon=True).start()
        url = f"http://127.0.0.1:{port}/"
        log(f"serving {url}" + (" (demo)" if args.demo else ""))
        if on_ready is not None:
            on_ready(url, server)
        elif not args.no_open:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    finally:
        server.server_close()


if __name__ == "__main__":
    try:
        main()
    except PortBusy as e:
        sys.exit(str(e))
