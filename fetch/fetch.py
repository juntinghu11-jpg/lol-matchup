"""Fetch matchup data for every champion and role; write site/data/*.json and site/img/.

Sources (public, low frequency, honest User-Agent):
  - Riot Data Dragon: patch, champion names, spells, icons (once per game version)
  - lolalytics champion pages: matchup win rates and games, win rate by game length
    (tier gold_plus, all regions; every 12 h)
  - OP.GG MCP: lane advantage, solo-kill advantage, play style, tip for each champion's
    most common opponents (cached 24 h)
  - JungleClear: full-clear times for junglers (cached 7 days)
  - MetaBot.GG counters pages: gold, CS and XP difference at 15:00 and MetaBot's own
    wins/loses-lane verdict against every opponent in each champion's main role
    (Emerald+, current patch; every 12 h). Its terms allow reuse with a followed link to
    the page each number came from; the site links every lane number to its page.

A source that answers 403/429 or a challenge page is stopped for this run; its last
good data is kept. Any other failure keeps the last good record for what it touched.
Before site data is written the result is checked; if it is empty or shrank sharply,
nothing is written and the script exits 1 so the workflow does not deploy or cache it.
Standard library only.

  python fetch.py            full run
  python fetch.py --limit 5  only the first 5 champions (for testing)
"""
import argparse
import html
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

UA = "lol-matchup-site/0.4 (personal project; refresh every 12h; python-urllib)"
TIER = "gold_plus"
LOLA_PAUSE = 4
LOLA_MAX_FAILS = 5          # consecutive non-blocked lolalytics failures before giving up this run
JC_PAUSE = 4
OPGG_PAUSE = 0.5
DD_PAUSE = 0.2
LANE_SHARE_MIN = 8.0       # % of a champion's games; extra lanes below this are skipped
LANE_GAMES_MIN = 3000      # estimated games in that lane
OPGG_TOP = 6               # most common opponents per champion-role that get OP.GG tags
OPGG_TTL = 24 * 3600
JC_TTL = 7 * 24 * 3600
MIN_PER_ROLE = 20          # full run: each role needs at least this many champions
DD_SCHEMA = 3              # bump when the stored Data Dragon fields change
ITEM_TOP = 5               # options kept per item slot
MIN_KEEP = 0.7             # full run: total champion-roles may not drop below 70% of last output
MB_PAUSE = 2               # MetaBot asks for "a reasonable request rate"; its MCP allows ~60/min
MB_MAX_FAILS = 5
MB_TTL = 10 * 3600         # MetaBot recalculates about twice a day; a re-run within 10 h reuses pages
MB_MAX_AGE = 4 * 24 * 3600 # older cached lane tables are not published
MB_TIER = "Emerald+"       # lane matchups exist only for all ranks and Emerald+; the page default is Emerald+
MB_ROLE = {"Top": "top", "Jungle": "jungle", "Mid": "mid", "ADC": "adc", "Support": "support"}
MB_HEAD = ["Opponent", "Their win rate", "Gold @15", "CS @15", "XP @15", "Verdict", "Games"]

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "site" / "data"
IMG = ROOT / "site" / "img"
CACHE = Path(__file__).resolve().parent / "cache"

ROLES = ["top", "jungle", "mid", "adc", "support"]
LOLA = {"top": "top", "jungle": "jungle", "mid": "middle", "adc": "bottom", "support": "support"}
FROM_LOLA = {v: k for k, v in LOLA.items()}

# Challenge / verification page markers. Title-like ones are only checked near the top of the
# page; the Cloudflare-specific ones anywhere.
CHALLENGE_HEAD = ("Just a moment...", "Attention Required!", "Verify you are human", "Checking your browser")
# Normal Cloudflare pages also load /cdn-cgi/challenge-platform/scripts/jsd/main.js (passive
# bot detection), so only the interstitial's own markers count: its /challenge-platform/h/
# orchestrate path and the _cf_chl_opt / cf-chl- names.
CHALLENGE_ANY = ("cf-challenge", "/challenge-platform/h/", "cf-chl-", "cf_chl_")
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


class SourceBlocked(Exception):
    pass


def now():
    return time.time()


def log(*a):
    print(*a, flush=True)


def is_challenge(text):
    head = text[:5000]
    return any(m in head for m in CHALLENGE_HEAD) or any(m in text for m in CHALLENGE_ANY)


def cf_challenge(resp):
    """Cloudflare marks its challenge responses with this header."""
    h = getattr(resp, "headers", None) or {}
    return str(h.get("cf-mitigated", "")).lower() == "challenge"


def get(url, data=None, headers=None, raw=False):
    h = {"User-Agent": UA}
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            if cf_challenge(r):
                raise SourceBlocked(f"challenge (cf-mitigated header) at {url}")
            body = r.read()
    except urllib.error.HTTPError as e:
        if e.code in (403, 429) or cf_challenge(e):
            raise SourceBlocked(f"HTTP {e.code} at {url}")
        try:
            err_body = e.read().decode("utf-8", "replace")
        except Exception:
            err_body = ""
        if is_challenge(err_body):
            raise SourceBlocked(f"challenge page (HTTP {e.code}) at {url}")
        raise
    if raw:
        if body.lstrip()[:1] == b"<":  # an HTML page where bytes were expected
            if is_challenge(body.decode("utf-8", "replace")):
                raise SourceBlocked(f"challenge page at {url}")
            raise ValueError(f"HTML instead of binary at {url}")
        return body
    text = body.decode("utf-8", "replace")
    if is_challenge(text):
        raise SourceBlocked(f"challenge page at {url}")
    return text


def write_json(path, obj):
    """Write atomically: a killed run leaves the old file or the new one, never half of one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, path)


def load_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return default


def load_cache(name, default):
    return load_json(CACHE / f"{name}.json", default)


def save_cache(name, obj):
    write_json(CACHE / f"{name}.json", obj)


# ---------- Data Dragon ----------

def strip_tags(s):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s or "")).strip()


def ddragon(errors):
    """Champion and item metadata for the current game version. Any failure, including
    malformed data, falls back to the cached copy when there is one."""
    cached = load_cache("ddragon", {})
    try:
        ver = json.loads(get("https://ddragon.leagueoflegends.com/api/versions.json"))[0]
        if cached.get("version") == ver and cached.get("schema") == DD_SCHEMA:
            return cached
        base = f"https://ddragon.leagueoflegends.com/cdn/{ver}"
        full = json.loads(get(f"{base}/data/en_US/championFull.json"))["data"]
        time.sleep(DD_PAUSE)
        zh = json.loads(get(f"{base}/data/zh_CN/champion.json"))["data"]
        time.sleep(DD_PAUSE)
        items_en = json.loads(get(f"{base}/data/en_US/item.json"))["data"]
        time.sleep(DD_PAUSE)
        items_zh = json.loads(get(f"{base}/data/zh_CN/item.json"))["data"]
        champs = {}
        for cid, c in full.items():
            z = zh.get(cid) or {}
            champs[cid] = {
                "key": c["key"],
                "name": c["name"],
                "zh": z.get("title", ""),     # zh_CN puts the champion's name in "title"
                "zhName": z.get("name", ""),  # ...and the epithet players also search by (e.g. 盲僧)
                "tags": c["tags"],
                "passive": c["passive"]["name"],
                "passiveImg": (c["passive"].get("image") or {}).get("full"),
                "spells": [{"slot": slot, "name": sp["name"], "cd": sp["cooldown"], "range": sp["range"],
                            "cost": sp["cost"], "costType": strip_tags(sp.get("costType", "")),
                            "img": (sp.get("image") or {}).get("full")}
                           for slot, sp in zip("QWER", c["spells"])],
            }
        items = {iid: {"name": it.get("name", ""), "zh": (items_zh.get(iid) or {}).get("name", "")}
                 for iid, it in items_en.items() if isinstance(it, dict)}
        if len(champs) < 150 or len(items) < 100:
            raise ValueError(f"suspiciously small Data Dragon data: {len(champs)} champions, {len(items)} items")
    except SourceBlocked:
        if cached.get("champs"):
            errors.append(f"ddragon blocked; using cached {cached['version']}")
            return cached
        raise
    except Exception as e:
        if cached.get("champs"):
            errors.append(f"ddragon: {type(e).__name__}: {e}; using cached {cached['version']}")
            log("ddragon failed, using cache:", e)
            return cached
        raise
    out = {"version": ver, "schema": DD_SCHEMA, "champs": champs, "items": items}
    save_cache("ddragon", out)
    return out


def ddragon_icons(dd, errors):
    """Download champion icons that are missing or not valid PNGs. Runs every time, so an
    icon that failed once is retried on the next run instead of staying missing all patch."""
    base = f"https://ddragon.leagueoflegends.com/cdn/{dd['version']}"
    IMG.mkdir(parents=True, exist_ok=True)
    for cid in dd["champs"]:
        f = IMG / f"{cid}.png"
        if f.exists() and f.read_bytes()[:8] == PNG_MAGIC:
            continue
        try:
            body = get(f"{base}/img/champion/{cid}.png", raw=True)
            if body[:8] != PNG_MAGIC:
                raise ValueError("not a PNG")
            f.write_bytes(body)
        except SourceBlocked as e:
            errors.append(f"ddragon icons stopped: {e}")
            log("STOP", e)
            break
        except Exception as e:
            errors.append(f"ddragon icon {cid}: {type(e).__name__}: {e}")
        time.sleep(DD_PAUSE)


# ---------- lolalytics ----------

def b36(n):
    a = "0123456789abcdefghijklmnopqrstuvwxyz"
    r = ""
    while True:
        n, d = divmod(n, 36)
        r = a[d] + r
        if n == 0:
            return r


def qwik_data(text):
    m = re.search(r'<script\s+type=["\']qwik/json["\'][^>]*>([\s\S]*?)</script>', text, re.I)
    if not m:
        raise ValueError("no qwik json")
    objs = json.loads(m.group(1))["objs"]

    def parse(i, depth=0):
        o = objs[int(i, 36)]
        if depth > 40:
            return None
        if isinstance(o, list):
            return [parse(v, depth + 1) for v in o]
        if isinstance(o, dict):
            return {k: parse(v, depth + 1) for k, v in o.items()}
        return o

    for k, o in enumerate(objs):
        if isinstance(o, dict) and "enemy" in o and "header" in o and "avgWr" in o:
            return parse(b36(k))
    raise ValueError("no champion data object")


def lola_slug(cid):
    return "wukong" if cid == "MonkeyKing" else cid.lower()


def lola_page(cid, lane=None):
    url = f"https://lolalytics.com/lol/{lola_slug(cid)}/build/?tier={TIER}"
    if lane:
        url += f"&lane={lane}"
    return qwik_data(get(url))


def _num(x, lo=None, hi=None):
    if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x):
        raise ValueError(f"not a number: {x!r}")
    if (lo is not None and x < lo) or (hi is not None and x > hi):
        raise ValueError(f"out of range: {x!r}")
    return x


def _item_rows(rows, top):
    """lolalytics [id, wr, pr, n, minute] rows -> (top N rows, games in the slot, slot win rate).
    pr is the share of all the champion's games; minute is the average purchase time."""
    out, games, wins = [], 0, 0.0
    for r in rows or []:
        if not isinstance(r, list) or len(r) < 4:
            raise ValueError("item row malformed")
        iid, wr, pr, n = r[0], _num(r[1], 0, 100), _num(r[2], 0), int(_num(r[3], 0))
        if type(iid) is not int or iid <= 0 or iid == 9999 or not n:  # 9999: no item bought
            continue
        games += n
        wins += wr * n
        if len(out) < top:
            out.append([iid, wr, pr, n, _num(r[4], 0) if len(r) > 4 else None])
    return out, games, round(wins / games, 2) if games else None


def _set_rows(rows, top):
    """lolalytics ["1101_2003", wr, pr, n] rows -> [[1101, 2003], wr, pr, n]."""
    out = []
    for r in rows or []:
        if not isinstance(r, list) or len(r) < 4 or not isinstance(r[0], str):
            raise ValueError("item set row malformed")
        parts = r[0].split("_")
        n = int(_num(r[3], 0))
        if not r[0] or not all(x.isdigit() for x in parts):  # "" = nothing bought; anything else odd is skipped
            continue
        ids = [int(x) for x in parts]
        if n:
            out.append([ids, _num(r[1], 0, 100), _num(r[2], 0), n])
        if len(out) >= top:
            break
    return out


def lola_build(d):
    """Items from the same lolalytics page: starting set, 3-item core (boots included),
    boots, and the options for item slots 1-5 with each slot's games and win rate."""
    slots = [_item_rows(d.get(f"item{k}"), ITEM_TOP) for k in range(1, 6)]
    b = {"start": _set_rows(d.get("startSet"), 3),
         "core": _set_rows(d.get("builtBootSet3"), 5),
         "boots": _item_rows(d.get("boots"), 4)[0],
         "slots": [s[0] for s in slots], "slotN": [s[1] for s in slots], "slotWr": [s[2] for s in slots]}
    if not b["core"] and not any(b["slots"]):
        raise ValueError("no item data")
    return b


def lola_record(d, key_to_id):
    """Parse one lolalytics page. Raises ValueError on anything malformed, so the caller
    keeps the last good record instead of storing bad numbers."""
    h = d["header"]
    lane = h["lane"]
    if lane not in FROM_LOLA:
        raise ValueError(f"unknown lane {lane!r}")
    t = d.get("sidebar", {}).get("time") or {}
    games, wins = t.get("time") or {}, t.get("timeWin") or {}
    time_rows = []
    for i in range(1, 8):
        g, w = games.get(str(i), 0), wins.get(str(i), 0)
        _num(g, 0), _num(w, 0)
        if w > g:
            raise ValueError("time bucket wins > games")
        time_rows.append([g, w])
    enemy = []
    for r in d["enemy"][lane]:
        row = dict(zip(d["enemy_h"], r))
        cid = key_to_id.get(str(row.get("id")))
        n = row.get("n")
        if not cid or not n:
            continue
        enemy.append([cid, _num(row["wr"], 0, 100), int(_num(n, 1))])
    if not enemy:
        raise ValueError("no matchup rows")
    rec = {
        "patch": h["patch"], "wr": _num(h["wr"], 0, 100), "avgWr": _num(h["avgWr"], 0, 100),
        "n": int(_num(h["n"], 1)), "pr": _num(h["pr"], 0, 100), "tier": h["tier"],
        "rank": h["rank"], "rankTotal": h.get("rankTotal"),
        "time": time_rows, "enemy": enemy,
    }
    try:  # items are extra: a bad item block must not cost the matchup record
        rec["build"] = lola_build(d)
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        rec["build"], rec["buildErr"] = None, f"{type(e).__name__}: {e}"
    lanes = d["nav"]["lanes"]
    if not isinstance(lanes, dict):
        raise ValueError("nav.lanes is not a dict")
    return FROM_LOLA[lane], rec, lanes


# ---------- OP.GG MCP ----------

def opgg_name(display):
    s = display.replace("&", " ").replace("'", "").replace(".", "")
    return "_".join(s.upper().split())


def opgg_matchup(role, me, vs, names):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "name": "lol_get_lane_matchup_guide",
        "arguments": {"my_champion": opgg_name(names[me]), "opponent_champion": opgg_name(names[vs]),
                      "position": role, "client_app": "lol-matchup-site/0.3"}}}).encode()
    text = get("https://mcp-api.op.gg/mcp", data=body,
               headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"})
    r = json.loads(text)
    if "error" in r:
        raise ValueError(r["error"].get("message", r["error"]))
    d = json.loads(r["result"]["content"][0]["text"])["data"]
    return [d.get("lane_advantage_champion"), d.get("lane_solo_kill_advantage_champion"),
            d.get("recommended_play_style"), d.get("opponent_champion_tip")]


# ---------- JungleClear ----------

def jungleclear(cid):
    """Return the champion's clears, [] if JungleClear has no page for it (404).
    Raises on anything else, so the caller keeps the last good list."""
    url = f"https://www.jungleclear.lol/en/champion/{lola_slug(cid)}"
    try:
        s = get(url)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return []
        raise
    chunks = re.findall(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)', s, re.S)
    if not chunks:
        raise ValueError("no Next.js flight data")
    txt = "".join(json.loads('"' + c + '"') for c in chunks)
    k = txt.find('"clears":[')
    if k < 0:
        raise ValueError("no clears array")
    arr, _ = json.JSONDecoder().raw_decode(txt, k + len('"clears":'))
    if not isinstance(arr, list):
        raise ValueError("clears is not a list")
    out = [[c.get("time"), c.get("seconds"), c.get("smites"), c.get("patch"), c.get("player"),
            (c.get("steps") or [{}])[0].get("label"), c.get("videoUrl")] for c in arr if isinstance(c, dict)]
    return sorted(out, key=lambda c: c[1] if isinstance(c[1], (int, float)) else 9999)


# ---------- MetaBot.GG ----------

def mb_url(cid):
    return f"https://metabot.gg/en/league/champion/{cid}/counters"


# each field has one exact shape; anything else means the page changed and the page is refused
_MB_SHAPE = {
    "Gold @15": re.compile(r"[+-]?\d{1,3}(?:,\d{3})*"),
    "XP @15": re.compile(r"[+-]?\d{1,3}(?:,\d{3})*"),
    "CS @15": re.compile(r"[+-]?\d+\.\d"),
    "Games": re.compile(r"\d{1,3}(?:,\d{3})*"),
}
MB_SIDE_NOTE = "gold, CS and XP are the opponent's lead at 15:00"  # the page says whose side the numbers are on


def _mb_num(label, cell):
    """'+211', '−1,034', '−6.7', '1,311' -> number; a dash -> None; any other text raises."""
    t = html.unescape(re.sub(r"<[^>]+>", "", cell)).replace("\u2212", "-").strip()
    if t in ("\u2014", "\u2013", "-", ""):
        return None
    if not _MB_SHAPE[label].fullmatch(t):
        raise ValueError(f"{label} has an unexpected format: {t!r}")
    return float(t.replace(",", "")) if label == "CS @15" else int(t.replace(",", ""))


def metabot(cid, known):
    """Lane stats at 15:00 against every opponent in the champion's main role.
    Returns (role, patch, rows); rows = {opponent: [gold, cs, xp, games, lane]} from the
    OPPONENT's side (that is how MetaBot prints them), lane = 1 the opponent wins the lane,
    -1 loses it, 0 MetaBot calls neither. Raises if the page no longer looks as expected:
    a half-read table must not replace a good cached one."""
    s = get(mb_url(cid))
    title = html.unescape((re.search(r"<title>([^<]*)</title>", s) or [None, ""])[1])
    m = re.search(r" (Top|Jungle|Mid|ADC|Support) Counters\b", title)
    if not m:
        raise ValueError(f"no role in title {title[:80]!r}")
    info = dict((k.strip(), html.unescape(v).strip()) for k, v in re.findall(
        r'_dataInfoLabel">([^<]+)</dt><dd class="[^"]*_dataInfoValue">(?:<time[^>]*>)?([^<]+)', s))
    if info.get("Tier") != MB_TIER:
        raise ValueError(f"tier is {info.get('Tier')!r}, expected {MB_TIER}")
    patch = info.get("Patch", "")
    if not re.fullmatch(r"\d+\.\d+", patch):
        raise ValueError(f"odd patch {patch!r}")
    text = html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s)))
    if MB_SIDE_NOTE not in text:
        raise ValueError("the note saying the numbers are the opponent's lead is gone")
    t = s.find("<table")
    e = s.find("</table>", t)
    if t < 0 or e < 0:
        raise ValueError("no complete table")
    seg = s[t:e]
    head = [html.unescape(re.sub(r"<[^>]+>", "", h)).replace("\u200b", "").strip()
            for h in re.findall(r"<th[^>]*>(.*?)</th>", seg[:seg.find("</thead>")], re.S)]
    if head != MB_HEAD:
        raise ValueError(f"table columns changed: {head}")
    body = seg.split("<tr")[2:]
    count = re.search(r"\b(\d[\d,]*) matchups\b", text)
    if not count or int(count.group(1).replace(",", "")) != len(body):
        raise ValueError(f"page states {count and count.group(0)!r}, table has {len(body)} rows")
    rows, badges_seen = {}, 0
    for r in body:
        opp = re.search(rf'href="/en/league/champion/{re.escape(cid)}/matchups/([A-Za-z]+)"', r)
        if not opp:
            raise ValueError("a row without its matchup link")
        cells = dict(re.findall(r'<td[^>]*data-label="([^"]+)"[^>]*>(.*?)</td>', r, re.S))
        if any(k not in cells for k in MB_HEAD[1:]):
            raise ValueError(f"row {opp.group(1)} lacks cells: {sorted(cells)}")
        gold, cs, xp, games = (_mb_num(k, cells[k]) for k in ("Gold @15", "CS @15", "XP @15", "Games"))
        badges = re.findall(r'_badge[^"]*">([^<]+)<', cells["Verdict"])
        badges_seen += len(badges)
        if opp.group(1) not in known or opp.group(1) == cid or gold is None or not games:
            continue  # a champion Data Dragon doesn't know yet, or no lane numbers for this pair
        lane = 1 if "Wins lane" in badges else -1 if "Loses lane" in badges else 0
        rows[opp.group(1)] = [gold, None if cs is None else cs + 0.0, xp, games, lane]  # + 0.0 turns -0.0 into 0.0
    if not badges_seen:
        raise ValueError("no verdict badges found: badge markup changed")
    if len(rows) < 5:
        raise ValueError(f"only {len(rows)} usable rows")
    return MB_ROLE[m.group(1)], patch, rows


# ---------- main ----------

def check_output(role_files, limit):
    """Refuse to publish a result that is empty or much smaller than the last one."""
    counts = {r: len(role_files[r]) for r in ROLES}
    total = sum(counts.values())
    if total == 0:
        return f"no champion data at all ({counts})"
    if limit:
        return None
    thin = [r for r in ROLES if counts[r] < MIN_PER_ROLE]
    if thin:
        return f"too few champions in {thin} ({counts})"
    prev = 0
    for r in ROLES:
        prev += len(load_json(OUT / f"role-{r}.json", {}))
    if prev and total < prev * MIN_KEEP:
        return f"champion-roles dropped from {prev} to {total}"
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()
    started = now()
    errors = []

    dd = ddragon(errors)
    ddragon_icons(dd, errors)
    champs = dd["champs"]
    log("Data Dragon", dd["version"], len(champs), "champions")
    key_to_id = {c["key"]: cid for cid, c in champs.items()}
    names = {cid: c["name"] for cid, c in champs.items()}
    ids = sorted(champs)
    if args.limit:
        ids = ids[:args.limit]

    # lolalytics: one record per (champion, role)
    lola = load_cache("lolalytics", {})  # "role|cid" -> record
    fresh = {}
    complete = {}  # cid -> roles, only for champions whose main page and every extra lane succeeded
    fails = 0
    for i, cid in enumerate(ids, 1):
        try:
            d = lola_page(cid)
            role, rec, lanes = lola_record(d, key_to_id)
            main_share = _num(lanes.get(LOLA[role], 100), 0, 100)
            bad_share = [ln for ln, v in lanes.items() if ln in FROM_LOLA and
                         (isinstance(v, bool) or not isinstance(v, (int, float)))]
        except SourceBlocked as e:
            errors.append(f"lolalytics stopped: {e}")
            log("STOP", e)
            break
        except Exception as e:
            errors.append(f"lolalytics {cid}: {type(e).__name__}: {e}")
            log("error", cid, e)
            fails += 1
            if fails >= LOLA_MAX_FAILS:  # the page format probably changed: stop instead of hitting every champion
                errors.append(f"lolalytics stopped after {fails} failures in a row")
                log("STOP", fails, "failures in a row")
                break
            time.sleep(LOLA_PAUSE)
            continue
        fails = 0
        if rec.get("buildErr"):
            errors.append(f"lolalytics {cid} items: {rec.pop('buildErr')}")
        fresh[f"{role}|{cid}"] = rec
        got, ok = {role}, not bad_share  # an unreadable lane share means the lane list is not known to be complete
        total = rec["n"] / max(main_share, 0.1) * 100
        extra = [ln for ln, share in lanes.items()
                 if ln != LOLA[role] and ln in FROM_LOLA and isinstance(share, (int, float))
                 and share >= LANE_SHARE_MIN and total * share / 100 >= LANE_GAMES_MIN]
        time.sleep(LOLA_PAUSE)
        stop = False
        for ln in extra:
            try:
                r2, rec2, _ = lola_record(lola_page(cid, ln), key_to_id)
                if r2 != FROM_LOLA[ln]:
                    raise ValueError(f"asked for {FROM_LOLA[ln]}, page is {r2}")
                if rec2.get("buildErr"):
                    errors.append(f"lolalytics {cid} {r2} items: {rec2.pop('buildErr')}")
                fresh[f"{r2}|{cid}"] = rec2
                got.add(r2)
            except SourceBlocked as e:
                errors.append(f"lolalytics stopped: {e}")
                log("STOP", e)
                ok, stop = False, True
                break
            except Exception as e:
                errors.append(f"lolalytics {cid} {FROM_LOLA[ln]}: {type(e).__name__}: {e}")
                ok = False
            time.sleep(LOLA_PAUSE)
        if ok:
            complete[cid] = got
        log(f"lolalytics {i}/{len(ids)} {cid}: {role}" + (f" + {', '.join(FROM_LOLA[x] for x in extra)}" if extra else ""))
        if stop:
            break
    # A role a champion is no longer played in is dropped only when that champion's lane list
    # was fetched completely this run; anything that failed keeps its last good record.
    lola = {k: v for k, v in lola.items()
            if not (k.split("|")[1] in complete and k.split("|")[0] not in complete[k.split("|")[1]])}
    lola.update(fresh)
    save_cache("lolalytics", lola)

    # OP.GG tags for each champion-role's most common opponents
    opgg = load_cache("opgg", {})  # "role|me|vs" -> {"t": ts, "v": [...]}
    todo = []
    for key, rec in lola.items():
        role, me = key.split("|")
        if me not in ids:
            continue
        for vs, _, _ in sorted(rec["enemy"], key=lambda r: -r[2])[:OPGG_TOP]:
            k = f"{role}|{me}|{vs}"
            if now() - opgg.get(k, {}).get("t", 0) > OPGG_TTL:
                todo.append((role, me, vs))
    log("OP.GG calls needed:", len(todo))
    for n, (role, me, vs) in enumerate(todo, 1):
        try:
            opgg[f"{role}|{me}|{vs}"] = {"t": now(), "v": opgg_matchup(role, me, vs, names)}
        except SourceBlocked as e:
            errors.append(f"opgg stopped: {e}")
            log("STOP", e)
            break
        except Exception as e:
            errors.append(f"opgg {role} {me} vs {vs}: {type(e).__name__}: {e}")
        if n % 100 == 0:
            log(f"opgg {n}/{len(todo)}")
            save_cache("opgg", opgg)
        time.sleep(OPGG_PAUSE)
    save_cache("opgg", opgg)

    # JungleClear for every champion with a jungle record
    jc = load_cache("jungleclear", {})  # cid -> {"t": ts, "v": [...]}
    for key in lola:
        role, cid = key.split("|")
        if role != "jungle" or cid not in ids or now() - jc.get(cid, {}).get("t", 0) < JC_TTL:
            continue
        try:
            rows = jungleclear(cid)
            old = jc.get(cid, {}).get("v")
            if not rows and old:
                errors.append(f"jungleclear {cid}: page gone (404), kept {len(old)} cached clears")
                rows = old
            jc[cid] = {"t": now(), "v": rows}
            log("jungleclear", cid, len(rows))
        except SourceBlocked as e:
            errors.append(f"jungleclear stopped: {e}")
            log("STOP", e)
            break
        except Exception as e:
            errors.append(f"jungleclear {cid}: {type(e).__name__}: {e}")
        time.sleep(JC_PAUSE)
    save_cache("jungleclear", jc)

    # MetaBot lane tables, one page per champion (its main role only)
    mb = load_cache("metabot", {})  # cid -> {"t": ts, "role", "patch", "rows"}
    fails = 0
    for n, cid in enumerate(ids, 1):
        if now() - mb.get(cid, {}).get("t", 0) < MB_TTL:
            continue
        try:
            role, mpatch, rows = metabot(cid, champs)
            mb[cid] = {"t": now(), "role": role, "patch": mpatch, "rows": rows}
            fails = 0
        except SourceBlocked as e:
            errors.append(f"metabot stopped: {e}")
            log("STOP", e)
            break
        except Exception as e:
            errors.append(f"metabot {cid}: {type(e).__name__}: {e}")
            log("error metabot", cid, e)
            fails += 1
            if fails >= MB_MAX_FAILS:
                errors.append(f"metabot stopped after {fails} failures in a row")
                log("STOP metabot", fails, "failures in a row")
                break
        if n % 25 == 0:
            log(f"metabot {n}/{len(ids)}")
            save_cache("metabot", mb)
        time.sleep(MB_PAUSE)
    save_cache("metabot", mb)

    # ---------- build and check site data ----------
    roles_index = {r: [] for r in ROLES}
    role_files = {r: {} for r in ROLES}
    for key, rec in lola.items():
        role, cid = key.split("|")
        if cid not in champs:
            continue
        roles_index[role].append([cid, rec["wr"], rec["n"], rec["pr"], rec["tier"]])
        tags = {}
        for vs, _, _ in rec["enemy"]:
            t = opgg.get(f"{role}|{cid}|{vs}")
            if t:
                tags[vs] = t["v"]
        role_files[role][cid] = {k: rec[k] for k in ("patch", "wr", "avgWr", "n", "pr", "tier", "rank", "rankTotal", "time", "enemy")}
        role_files[role][cid]["opgg"] = tags
        role_files[role][cid]["build"] = rec.get("build")  # records cached before items were added have none
    patches = Counter(r["patch"] for files in role_files.values() for r in files.values())
    patch = patches.most_common(1)[0][0] if patches else dd["version"]
    problem = check_output(role_files, args.limit)
    if problem:
        log("NOT WRITING site data:", problem)
        for e in errors[:20]:
            log("  ", e)
        return 1
    for r in ROLES:
        roles_index[r].sort(key=lambda x: -x[2])
        write_json(OUT / f"role-{r}.json", role_files[r])
    write_json(OUT / "champs.json", {cid: {"name": c["name"], "zh": c["zh"], "zhName": c.get("zhName", ""), "tags": c["tags"],
                                           "passive": c["passive"], "passiveImg": c.get("passiveImg"), "spells": c["spells"]} for cid, c in champs.items()})
    used = set()
    for files in role_files.values():
        for rec in files.values():
            b = rec.get("build") or {}
            for ids, *_ in b.get("start", []) + b.get("core", []):
                used.update(ids)
            for row in b.get("boots", []) + [r for s in b.get("slots", []) for r in s]:
                used.add(row[0])
    dd_items = dd.get("items", {})
    write_json(OUT / "items.json", {str(i): [dd_items[str(i)]["name"], dd_items[str(i)]["zh"]]
                                    for i in sorted(used) if str(i) in dd_items})
    write_json(OUT / "jungle.json", {cid: v["v"] for cid, v in jc.items() if v.get("v")})
    lane_files = {r: {} for r in ROLES}
    for cid, v in mb.items():
        if cid in champs and v.get("role") in lane_files and now() - v.get("t", 0) < MB_MAX_AGE:
            lane_files[v["role"]][cid] = {"p": v["patch"], "r": v["rows"]}
    for r in ROLES:
        write_json(OUT / f"lane-{r}.json", lane_files[r])
    write_json(OUT / "index.json", {  # written last: the page reads it first
        "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "patch": patch, "otherPatch": sum(n for p, n in patches.items() if p != patch),
        "ddragon": dd["version"], "tier": TIER, "region": "all",
        "opggTop": OPGG_TOP, "laneTier": MB_TIER,
        "roles": roles_index,
        "names": {cid: [c["name"], c["zh"], c.get("zhName", "")] for cid, c in champs.items()},
        "errors": errors[:50], "errorCount": len(errors),
    })
    log(f"done in {int(now() - started)}s; champion-roles {len(lola)}; opgg tags {len(opgg)}; "
        f"metabot pages {sum(len(f) for f in lane_files.values())}; errors {len(errors)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
