"""Plain-assert checks for live.py. Run: python live/test_live.py"""
import copy
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import live

IDS = {1: "Annie", 2: "Olaf", 3: "Galio", 4: "TwistedFate", 5: "XinZhao", 99: "Lux", 245: "Ekko", 64: "LeeSin",
       103: "Ahri", 86: "Garen", 222: "Jinx", 412: "Thresh", 157: "Yasuo"}
to_cid = IDS.get


def clean(state):
    state = dict(state)
    assert isinstance(state.pop("t"), int)
    return state


def pick(cell, done=True):
    return {"actorCellId": cell, "championId": 0, "completed": done, "type": "pick", "isInProgress": not done}


def player(cell, champ=0, intent=0, pos="", **extra):
    return dict({"cellId": cell, "championId": champ, "championPickIntent": intent, "assignedPosition": pos}, **extra)


def session(my, their, actions, bans=None, local=0):
    return {"localPlayerCellId": local, "myTeam": my, "theirTeam": their, "actions": actions,
            "bans": bans or {"myTeamBans": [], "theirTeamBans": []}}


ME0 = {"cid": None, "pos": None, "locked": False, "intent": None}

# 1. nothing picked yet
s = session([player(0, pos="jungle"), player(1, pos="middle")], [player(5), player(6)], [[pick(0, False), pick(1, False)]])
assert clean(live.champ_select_state(s, to_cid)) == {
    "v": 1, "client": True, "phase": "ChampSelect", "live": True,
    "me": dict(ME0, pos="jungle"), "ally": [], "enemy": [], "bans": []}

# 2. hover only (client shows the hover in championId of an unfinished pick)
s = session([player(0, champ=245, pos="jungle")], [], [[pick(0, False)]])
r = clean(live.champ_select_state(s, to_cid))
assert r["me"] == {"cid": None, "pos": "jungle", "locked": False, "intent": "Ekko"}, r["me"]
# hover through championPickIntent
s = session([player(0, intent=245, pos="jungle")], [], [[pick(0, False)]])
assert live.champ_select_state(s, to_cid)["me"]["intent"] == "Ekko"

# 3. locked, with allies, bans and position mapping
s = session([player(0, 245, 0, "jungle"), player(1, 103, 0, "middle"), player(2, 86, 0, "top"),
             player(3, 222, 0, "bottom"), player(4, 412, 0, "utility")],
            [], [[pick(i) for i in range(5)]],
            bans={"myTeamBans": [157, 0, 9999], "theirTeamBans": [157, 99]})
r = clean(live.champ_select_state(s, to_cid))
assert r["me"] == {"cid": "Ekko", "pos": "jungle", "locked": True, "intent": None}
assert r["ally"] == [{"cid": "Ahri", "pos": "mid", "locked": True}, {"cid": "Garen", "pos": "top", "locked": True},
                     {"cid": "Jinx", "pos": "adc", "locked": True}, {"cid": "Thresh", "pos": "support", "locked": True}]
assert r["bans"] == ["Yasuo", "Lux"], r["bans"]

# 4. enemy partly revealed: only revealed ones listed, positions unknown
s = session([player(0, 245, 0, "jungle")], [player(5, 64), player(6), player(7, 103), player(8, 0, 86)],
            [[pick(0), pick(5), pick(7), pick(8, False)]])
r = clean(live.champ_select_state(s, to_cid))
assert r["enemy"] == [{"cid": "LeeSin", "pos": None, "locked": True}, {"cid": "Ahri", "pos": None, "locked": True},
                      {"cid": "Garen", "pos": None, "locked": False}], r["enemy"]

# 5. odd / missing fields never raise
for bad in (None, [], "x", 5, {}, {"myTeam": None, "theirTeam": "x", "actions": 3, "bans": []},
            {"localPlayerCellId": "a", "myTeam": [None, 1, {"cellId": None, "championId": "245"}],
             "theirTeam": [{"championId": True}, {"championId": -4}], "actions": [None, [None, 1, {"type": "pick"}]],
             "bans": {"myTeamBans": "x", "theirTeamBans": [None, "157", True]}}):
    r = live.champ_select_state(bad, to_cid)
    assert r["phase"] == "ChampSelect" and r["live"] is True and r["me"] == ME0, r
r = live.champ_select_state({"bans": {"theirTeamBans": ["157"]}}, to_cid)
assert r["bans"] == ["Yasuo"]
# no action list at all: a champion in the slot counts as picked
r = live.champ_select_state({"localPlayerCellId": 0, "myTeam": [player(0, 245, 0, "jungle")]}, to_cid)
assert r["me"]["cid"] == "Ekko" and r["me"]["locked"] is True
assert live.role_of("middle") == "mid" and live.role_of("") is None and live.role_of(None) is None

# 6. no personal data in the serialized state
secret = ["SID-424242", "PUUID-abcdef", "Summoner Name", "Name#Tag", "GAMEID-777", "ACCT-99"]
s = session([player(0, 245, 0, "jungle", summonerId=424242, puuid="PUUID-abcdef", gameName="Summoner Name",
                    tagLine="Tag", summonerName="Name#Tag", accountId="ACCT-99"),
             player(1, 103, 0, "middle", summonerId=1, puuid="PUUID-abcdef2", gameName="Other")],
            [player(5, 64, 0, "", puuid="PUUID-abcdef3", gameName="Enemy")], [[pick(0), pick(1), pick(5)]])
s["gameId"] = "GAMEID-777"

def dumps_no_t(state):
    return json.dumps(clean(state))   # the timestamp is digits and could contain "777" by chance


blob = dumps_no_t(live.champ_select_state(s, to_cid))
for x in secret + ["Other", "Enemy", "424242", "PUUID", "GAMEID", "777"]:
    assert x not in blob, x
gf = {"gameId": "GAMEID-777", "gameData": {"gameId": 777, "teamOne": [
          {"championId": 245, "puuid": "PUUID-abcdef", "summonerName": "Summoner Name", "summonerId": 424242},
          {"championId": 103, "puuid": "PUUID-2", "gameName": "Other"}],
      "teamTwo": [{"championId": 64, "puuid": "PUUID-3", "gameName": "Enemy"}]}}
blob = dumps_no_t(live.gameflow_state("InProgress", gf, "PUUID-abcdef", to_cid, None))
for x in secret + ["Other", "Enemy", "PUUID", "GAMEID", "777", "424242"]:
    assert x not in blob, x

# 7. gameflow states
snap = live.champ_select_state(session(
    [player(0, 245, 0, "jungle"), player(1, 103, 0, "middle")], [player(5, 64)], [[pick(0), pick(1), pick(5)]],
    bans={"myTeamBans": [157], "theirTeamBans": []}), to_cid)
r = clean(live.gameflow_state("InProgress", gf, "PUUID-abcdef", to_cid, snap))
assert r["phase"] == "InProgress" and r["live"] is True
assert r["me"] == {"cid": "Ekko", "pos": "jungle", "locked": True, "intent": None}
assert r["ally"] == [{"cid": "Ahri", "pos": "mid", "locked": True}]
assert r["enemy"] == [{"cid": "LeeSin", "pos": None, "locked": True}]
assert r["bans"] == ["Yasuo"]
# other team is mine
gf2 = {"gameData": {"teamOne": gf["gameData"]["teamTwo"], "teamTwo": gf["gameData"]["teamOne"]}}
r = clean(live.gameflow_state("InProgress", gf2, "PUUID-abcdef", to_cid, None))
assert r["me"]["cid"] == "Ekko" and r["me"]["pos"] is None
assert [a["cid"] for a in r["ally"]] == ["Ahri"] and [a["cid"] for a in r["enemy"]] == ["LeeSin"]
assert r["ally"][0]["pos"] is None
# unknown puuid: snapshot kept, or empty state
r = live.gameflow_state("GameStart", gf, None, to_cid, snap)
assert r["phase"] == "GameStart" and r["live"] and r["me"]["cid"] == "Ekko"
r = live.gameflow_state("GameStart", None, None, to_cid, None)
assert r["live"] and r["me"] == ME0 and r["ally"] == [] and r["enemy"] == []

# 8. other states, lockfile parsing, demo
r = clean(live.offline_state())
assert r["client"] is False and r["live"] is False and r["phase"] == "None" and r["ally"] == []
r = clean(live.make_state("Lobby"))
assert r["client"] is True and r["live"] is False and r["enemy"] == []
assert live.parse_lockfile("LeagueClient:1234:5555:pw/abc_D:https\n") == (5555, "pw/abc_D")
for bad in ("", "a:b", "LeagueClient:1:x:pw:https", "LeagueClient:1:0:pw:https", "LeagueClient:1:5:pw:http", "LeagueClient:1:5::https"):
    assert live.parse_lockfile(bad) is None, bad
phases = {live.demo_state(t)["phase"] for t in range(40)}
assert phases == {"ChampSelect", "InProgress", "None"}, phases
assert live.demo_state(14)["enemy"][-1]["cid"] == "Thresh" and len(live.demo_state(14)["enemy"]) == 5
assert live.demo_state(23)["me"]["cid"] == "Ekko" and live.demo_state(18)["me"]["intent"] == "Ekko"
assert live.demo_state(36)["live"] is False

# 9. odd ids never raise ("\u00b2".isdigit() is True but int() fails on it)
for v in ("\u00b2", "\u0663", "12\u00b2", "1e3", "-5", " 5", "", None, 3.5, [], {}, True, float("nan"), "245 "):
    assert live.int_id(v) == 0, v
assert live.int_id(245) == 245 and live.int_id("245") == 245
s = session([player(0, "\u00b2", "\u0663", "jungle"), None, 7, player(1, 103, 0, "middle", cellId=[1]), player(2, 86, 0, "top")],
            [player(5, 64), {"championId": "\u00b2"}, player(6, 4.5, [])], [[pick(2)]], local=0)
r = clean(live.champ_select_state(s, to_cid))
assert r["me"] == dict(ME0, pos="jungle") and [a["cid"] for a in r["ally"]] == ["Ahri", "Garen"], r
assert [e["cid"] for e in r["enemy"]] == ["LeeSin"]


# 10. poller: scripted fake client
class FakeLcu:
    """get() answers from a dict path -> (status, json) or an exception to raise."""
    def __init__(self, port, password):
        self.port, self.password = port, password
        self.script = SCRIPTS[password]

    def get(self, path):
        r = self.script[path] if not callable(self.script) else self.script(path)
        if isinstance(r, Exception):
            raise r
        return r


class FakeFinder:
    def __init__(self, *creds):
        self.creds = list(creds)

    def candidates(self):
        return iter(self.creds)


class Ids:
    get = staticmethod(to_cid)


PHASE, SESSION, GFS, ME = ("/lol-gameflow/v1/gameflow-phase", "/lol-champ-select/v1/session",
                           "/lol-gameflow/v1/session", "/lol-summoner/v1/current-summoner")
CE = live.ClientError("x")
SCRIPTS = {}
full = session([player(0, 245, 0, "jungle"), player(1, 103, 0, "middle")], [player(5, 64)], [[pick(0), pick(1), pick(5)]],
               bans={"myTeamBans": [157], "theirTeamBans": []})
calls = []
SCRIPTS["good"] = lambda path: (calls.append(path), {PHASE: (200, "ChampSelect"), SESSION: (200, full)}[path])[1]
SCRIPTS["stale"] = {PHASE: CE}
d = live.Draft()
pl = live.Poller(d, FakeFinder((1, "stale"), (2, "good")), Ids, FakeLcu)   # stale lockfile first, live one second
pl.step()
st = json.loads(d.json())
assert st["client"] is True and st["me"]["cid"] == "Ekko" and pl.lcu.password == "good", st

# 3b. A: a candidate is accepted only on 200 + JSON string; otherwise the next one is tried
SCRIPTS["notclient404"] = {PHASE: (404, None)}
SCRIPTS["notclient500"] = {PHASE: (500, None)}
SCRIPTS["notclientobj"] = {PHASE: (200, {"a": 1})}
SCRIPTS["notclientbad"] = {PHASE: live.BadResponse("x")}
d = live.Draft()
pl = live.Poller(d, FakeFinder((1, "notclient404"), (1, "notclient500"), (1, "notclientobj"), (1, "notclientbad"), (2, "good")), Ids, FakeLcu)
pl.step()
assert pl.lcu.password == "good" and json.loads(d.json())["client"] is True
d = live.Draft()
pl = live.Poller(d, FakeFinder((1, "notclient404"), (1, "notclientobj")), Ids, FakeLcu)
assert pl.step() == live.LOCKFILE_RETRY and json.loads(d.json())["client"] is False and pl.lcu is None
# during polling, 3 non-200 phase answers in a row mean the client is gone; 1-2 only mark the frame stale
bad = {"n": 0, "mode": "ok"}
SCRIPTS["wobble"] = lambda path: (200, "ChampSelect") if path == PHASE and bad["mode"] == "ok" else (
    (503, None) if path == PHASE else (200, full))
d = live.Draft()
pl = live.Poller(d, FakeFinder((1, "wobble")), Ids, FakeLcu)
pl.step()
bad["mode"] = "bad"
pl.step()
assert json.loads(d.json())["stale"] is True and pl.lcu is not None
pl.step()
assert pl.lcu is not None
pl.step()
assert pl.lcu is None and json.loads(d.json())["client"] is False
bad["mode"] = "ok"
d = live.Draft()
pl = live.Poller(d, FakeFinder((1, "wobble")), Ids, FakeLcu)
pl.step()
bad["mode"] = "bad"
pl.step()
bad["mode"] = "ok"
pl.step()
bad["mode"] = "bad"
pl.step()
pl.step()
assert pl.lcu is not None, "a good answer resets the run"

# 3c. C: HTTP 200 with a truncated body goes through the real parse path and marks the frame stale
class Trunc(live.Lcu):
    def __init__(self):
        self.body = b'{"myTeam": ['

    def _request(self, path):
        return 200, self.body


tr = Trunc()
try:
    tr.get(PHASE)
    raise AssertionError("truncated body accepted")
except live.BadResponse:
    pass


class TruncLcu(FakeLcu):
    """Real Lcu.get parsing on top of scripted raw bodies."""
    def get(self, path):
        raw_ = self.script(path)
        t = Trunc()
        t.body = raw_
        return t.get(path)


RAW = {"mode": "ok"}
SCRIPTS["rawtrunc"] = lambda path: (b'"ChampSelect"' if path == PHASE else
                                    (live.json.dumps(full).encode() if RAW["mode"] == "ok" else b'{"myTeam": ['))
d = live.Draft()
pl = live.Poller(d, FakeFinder((1, "rawtrunc")), Ids, TruncLcu)
pl.step()
t0 = json.loads(d.json())["t"]
RAW["mode"] = "bad"
pl.step()
st = json.loads(d.json())
assert st["stale"] is True and st["t"] == t0 and st["me"]["cid"] == "Ekko", st      # snapshot kept, t not re-stamped
assert pl.snapshot["me"]["cid"] == "Ekko"
SCRIPTS["rawbadphase"] = lambda path: b'"ChampS' if path == PHASE else b""
pl.lcu = TruncLcu(1, "rawbadphase")                                                  # phase body truncated mid-poll
pl.step()
st = json.loads(d.json())
assert st["stale"] is True and st["t"] == t0 and pl.snapshot is not None and st["me"]["cid"] == "Ekko", st
RAW["mode"] = "ok"
pl.lcu = TruncLcu(1, "rawtrunc")
pl.step()
assert "stale" not in json.loads(d.json())

# 3a. credentials go stale (new password on the same port): 401/403 surfaces as ClientError -> client false
class Http401(live.Lcu):
    def __init__(self):
        pass

    def _request(self, path):
        return self.status, b"{}"


for code in (401, 403):
    h = Http401()
    h.status = code
    try:
        h.get(PHASE)
        raise AssertionError("no error for %d" % code)
    except live.ClientError:
        pass
h.status = 404
assert h.get(PHASE) == (404, None)
h.status = 200
h._request = lambda path: (200, b"\"None\"")
assert h.get(PHASE) == (200, "None")
SCRIPTS["revoked"] = {PHASE: live.ClientError("401")}
live_script = {"on": True}
SCRIPTS["flip"] = lambda path: ((200, "ChampSelect") if path == PHASE else (200, full)) if live_script["on"] else live.ClientError("401")
d = live.Draft()
pl = live.Poller(d, FakeFinder((1, "flip")), Ids, FakeLcu)
pl.step()
assert json.loads(d.json())["client"] is True
live_script["on"] = False        # client restarted with a new password; lockfile still lists the old one
assert pl.step() == live.LOCKFILE_RETRY
st = json.loads(d.json())
assert st["client"] is False and st["live"] is False and pl.lcu is None, st
pl.step()
assert json.loads(d.json())["client"] is False        # stays false while every candidate is refused
live_script["on"] = True
pl.step()
assert json.loads(d.json())["client"] is True         # until a request succeeds

# 4. the session 404s while the phase still says ChampSelect: keep the snapshot
mode = {"session": 200}
SCRIPTS["race"] = lambda path: (200, "ChampSelect") if path == PHASE else ((200, full) if mode["session"] == 200 else (mode["session"], None))
d = live.Draft()
pl = live.Poller(d, FakeFinder((1, "race")), Ids, FakeLcu)
pl.step()
for code in (404, 500):
    mode["session"] = code
    pl.step()
    st = json.loads(d.json())
    assert st["phase"] == "ChampSelect" and st["me"]["cid"] == "Ekko" and st["ally"][0]["cid"] == "Ahri" and st["bans"] == ["Yasuo"], st
    assert "stale" not in st
# B: empty and placeholder sessions do not wipe it either (the script of the live FakeLcu is swapped here)
for junk in ({}, {"myTeam": [{}], "theirTeam": [{}]}, {"myTeam": [None, 5], "theirTeam": []},
             {"myTeam": [{"championId": 0, "championPickIntent": 0, "assignedPosition": ""}], "theirTeam": [{}]},
             {"myTeam": [{"cellId": True}], "theirTeam": []}):
    pl.lcu.script = lambda path, junk=junk: (200, "ChampSelect") if path == PHASE else (200, junk)
    pl.step()
    st = json.loads(d.json())
    assert st["me"]["cid"] == "Ekko" and st["ally"] and st["bans"] == ["Yasuo"], (junk, st)
# a genuine update with the same players still goes through: an ally un-hovers, bans unchanged
upd = session([player(0, 245, 0, "jungle"), player(1, 0, 0, "middle")], [player(5, 64)], [[pick(0), pick(1, False), pick(5)]],
              bans={"myTeamBans": [157], "theirTeamBans": []})
pl.lcu.script = lambda path: (200, "ChampSelect") if path == PHASE else (200, upd)
pl.step()
st = json.loads(d.json())
assert st["ally"] == [] and st["me"]["cid"] == "Ekko"
# ... but a reply that lost the bans is treated as a race, and so is one with no players
upd2 = session([player(0, 245, 0, "jungle")], [], [[pick(0)]])
pl.lcu.script = lambda path: (200, "ChampSelect") if path == PHASE else (200, upd2)
pl.step()
assert json.loads(d.json())["bans"] == ["Yasuo"]
# a player entry with only a cellId is a real (empty) entry
assert live.session_usable({"myTeam": [{"cellId": 0}]}) and not live.session_usable({"myTeam": [{}]})
# with nothing known yet an empty session is just an empty draft
d = live.Draft()
pl = live.Poller(d, FakeFinder((1, "race")), Ids, FakeLcu)
pl.step()
st = json.loads(d.json())
assert st["live"] is True and st["me"]["cid"] is None and st["enemy"] == []
# the gameflow session keeps snapshot data it lacks, and never drops a known champion
snap2 = live.champ_select_state(session(
    [player(0, 245, 0, "jungle"), player(1, 103, 0, "middle"), player(2, 86, 0, "top")],
    [player(5, 64), player(6, 222), player(7, 412)], [[pick(i) for i in (0, 1, 2, 5, 6, 7)]],
    bans={"myTeamBans": [157], "theirTeamBans": []}), to_cid)
partial = {"gameData": {"teamOne": [{"championId": 245, "puuid": "PUUID-zz"}, {"championId": 0}], "teamTwo": [{"championId": 64}, {"championId": 0}]}}
r = live.gameflow_state("InProgress", partial, "PUUID-zz", to_cid, snap2)
assert r["me"] == {"cid": "Ekko", "pos": "jungle", "locked": True, "intent": None}
assert [(a["cid"], a["pos"]) for a in r["ally"]] == [("Ahri", "mid"), ("Garen", "top")], r["ally"]
assert [e["cid"] for e in r["enemy"]] == ["LeeSin", "Jinx", "Thresh"] and r["bans"] == ["Yasuo"], r["enemy"]
r = live.gameflow_state("InProgress", {"gameData": {"teamOne": [], "teamTwo": []}}, None, to_cid, snap2)
assert r["me"]["cid"] == "Ekko" and len(r["ally"]) == 2 and len(r["enemy"]) == 3
# poller: the puuid is read once per connection, even with a snapshot, and only kept in memory
asked = []
SCRIPTS["game"] = lambda path: (asked.append(path), {PHASE: (200, "InProgress"), GFS: (200, partial), ME: (200, {"puuid": "PUUID-zz"})}[path])[1]
import contextlib, io
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    pl = live.Poller(live.Draft(), FakeFinder((1, "game")), Ids, FakeLcu)
    pl.snapshot = snap2
    pl.step()
    assert ME in asked and GFS in asked, asked
    assert pl.puuid == "PUUID-zz"
    n = asked.count(ME)
    pl.step()
    assert asked.count(ME) == n, "puuid is read once per connection"
st = json.loads(pl.draft.json())
assert st["me"]["cid"] == "Ekko" and "PUUID" not in pl.draft.json().decode()
assert "PUUID" not in buf.getvalue(), buf.getvalue()

# D/E: a champion trade after the snapshot. Snapshot: me Ekko, ally Ahri. Gameflow: I hold Ahri, the ally Ekko.
snap3 = live.champ_select_state(session([player(0, 245, 0, "jungle"), player(1, 103, 0, "middle")], [player(5, 64)],
                                        [[pick(0), pick(1), pick(5)]]), to_cid)
swap = {"gameData": {"teamOne": [{"championId": 103, "puuid": "PUUID-me"}, {"championId": 245, "puuid": "PUUID-al"}],
                     "teamTwo": [{"championId": 64, "puuid": "PUUID-en"}]}}
r = live.gameflow_state("InProgress", swap, "PUUID-me", to_cid, snap3)
assert r["me"]["cid"] == "Ahri" and r["me"]["pos"] == "jungle", r["me"]       # the position stays with the player
assert [a["cid"] for a in r["ally"]] == ["Ekko"], r["ally"]
assert "Ahri" not in [a["cid"] for a in r["ally"]]
assert [a["pos"] for a in r["ally"]] == ["mid"], r["ally"]                  # the ally keeps his own position
# five allies, last-second trade with the mid laner; positions by puuid (memory) and by the exchange rule
snap5 = live.champ_select_state(session([player(0, 245, 0, "jungle"), player(1, 103, 0, "middle"), player(2, 86, 0, "top"),
                                         player(3, 222, 0, "bottom"), player(4, 412, 0, "utility")], [player(5, 64)],
                                        [[pick(c) for c in range(6)]]), to_cid)
want = {"Ekko": "mid", "Garen": "top", "Jinx": "adc", "Thresh": "support"}
gf5 = {"gameData": {"teamOne": [{"championId": 103, "puuid": "PUUID-me"}, {"championId": 245, "puuid": "PUUID-a1"},
                                {"championId": 86, "puuid": "PUUID-a2"}, {"championId": 222, "puuid": "PUUID-a3"},
                                {"championId": 412, "puuid": "PUUID-a4"}], "teamTwo": [{"championId": 64, "puuid": "PUUID-en"}]}}
slots = {"PUUID-me": "jungle", "PUUID-a1": "mid", "PUUID-a2": "top", "PUUID-a3": "adc", "PUUID-a4": "support"}
for sp in (slots, None):
    r = live.gameflow_state("InProgress", gf5, "PUUID-me", to_cid, snap5, sp)
    assert r["me"]["cid"] == "Ahri" and r["me"]["pos"] == "jungle"
    assert {a["cid"]: a["pos"] for a in r["ally"]} == want, (sp is None, r["ally"])
# two allies traded (only the puuid map can see it): each keeps his slot's position
gf6 = json.loads(json.dumps(gf5))
gf6["gameData"]["teamOne"][2]["championId"], gf6["gameData"]["teamOne"][3]["championId"] = 222, 86
r = live.gameflow_state("InProgress", gf6, "PUUID-me", to_cid, snap5, slots)
assert {a["cid"]: a["pos"] for a in r["ally"]} == {"Ekko": "mid", "Jinx": "top", "Garen": "adc", "Thresh": "support"}
# poller wiring: positions read by puuid in champ select are used after a trade, and never shown
cs5 = session([player(0, 245, 0, "jungle", puuid="PUUID-me"), player(1, 103, 0, "middle", puuid="PUUID-a1"),
               player(2, 86, 0, "top", puuid="PUUID-a2"), player(3, 222, 0, "bottom", puuid="PUUID-a3"),
               player(4, 412, 0, "utility", puuid="PUUID-a4")], [player(5, 64)], [[pick(c) for c in range(6)]])
STEP5 = {"phase": "ChampSelect"}
SCRIPTS["swap5"] = lambda path: {PHASE: (200, STEP5["phase"]), SESSION: (200, cs5), GFS: (200, gf6),
                                 ME: (200, {"puuid": "PUUID-me"})}[path]
with contextlib.redirect_stdout(io.StringIO()):
    pl5 = live.Poller(live.Draft(), FakeFinder((1, "swap5")), Ids, FakeLcu)
    pl5.step()
    STEP5["phase"] = "InProgress"
    pl5.step()
st5 = json.loads(pl5.draft.json())
assert st5["me"]["cid"] == "Ahri" and st5["me"]["pos"] == "jungle", st5["me"]
assert {a["cid"]: a["pos"] for a in st5["ally"]} == {"Ekko": "mid", "Jinx": "top", "Garen": "adc", "Thresh": "support"}, st5["ally"]
assert "PUUID" not in pl5.draft.json().decode()
assert live.slot_positions(session([player(0, 245, 0, "jungle", puuid="PUUID-me"), player(1, 103, 0, "", puuid="PUUID-x"),
                                    player(2, 86, 0, "top")], [], [[pick(0)]]), to_cid) == {"PUUID-me": "jungle"}
# no puuid, ambiguous: both teams match the snapshot equally -> no me, never listed among allies
amb = {"gameData": {"teamOne": [{"championId": 245}, {"championId": 103}], "teamTwo": [{"championId": 245}, {"championId": 103}]}}
r = live.gameflow_state("InProgress", amb, None, to_cid, snap3)
assert r["me"] == ME0, r["me"]
# no puuid, trade seen only by champion: swap leaves the same two champions -> cannot tell, but me is never an ally
r = live.gameflow_state("InProgress", swap, None, to_cid, snap3)
assert r["me"]["cid"] in ("Ekko", None)   # champion matching cannot see a trade: a known limit of the fallback
assert r["me"]["cid"] not in [a["cid"] for a in r["ally"]]
# thin snapshot (only me known) and no puuid -> no me
thin = live.champ_select_state(session([player(0, 245, 0, "jungle")], [], [[pick(0)]]), to_cid)
r = live.gameflow_state("InProgress", swap, None, to_cid, thin)
assert r["me"] == ME0 and r["live"] is True
# puuid not found among the players (spectator, bots): same as unavailable
r = live.gameflow_state("InProgress", swap, "PUUID-nobody", to_cid, thin)
assert r["me"] == ME0
# no game data yet: snapshot stays untouched
r = live.gameflow_state("GameStart", {"gameData": {}}, "PUUID-me", to_cid, snap3)
assert r["me"]["cid"] == "Ekko"

# 5. a poll that fails to parse marks the frame stale, keeps t, and the next good poll clears it
boom = {"on": False}
def flaky(path):
    if boom["on"]:
        raise RuntimeError("bad field")
    return {PHASE: (200, "ChampSelect"), SESSION: (200, full)}[path]
SCRIPTS["flaky"] = flaky
d = live.Draft()
pl = live.Poller(d, FakeFinder((1, "flaky")), Ids, FakeLcu)
pl.step()
t0 = json.loads(d.json())["t"]
boom["on"] = True
pl.step()
st = json.loads(d.json())
assert st["stale"] is True and st["t"] == t0 and st["me"]["cid"] == "Ekko", st
boom["on"] = False
pl.step()
assert "stale" not in json.loads(d.json())

# 5b. Data Dragon map: wrong shapes are rejected and retried on the normal interval
class FakeSite:
    def __init__(self, doc):
        self.doc = doc

    def ddragon_version(self):
        return "1.0.1"


real_get = live.http_get
try:
    for doc in ('[]', '{"data": []}', '{"data": {"X": 1}}', '{"data": {"A": {"key": "\u00b2"}}}', 'nope'):
        live.http_get = lambda url, limit=0, doc=doc: doc.encode()
        m = live.IdMap(FakeSite(doc))
        assert m.get(5) is None and m.next_try > __import__("time").time() and m.map == {}, doc
    live.http_get = lambda url, limit=0: b'{"data": {"Annie": {"key": "1"}, "Bad": {"key": "x"}}}'
    m = live.IdMap(FakeSite(None))
    assert m.get(1) == "Annie" and m.map == {1: "Annie"}
finally:
    live.http_get = real_get

# 2. redirects are refused
import http.server, threading, urllib.error
class Redir(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(302)
        self.send_header("Location", "http://127.0.0.1:1/")
        self.end_headers()
        self.wfile.write(b"x" * 100)

    def log_message(self, *a):
        pass


srv = http.server.HTTPServer(("127.0.0.1", 0), Redir)
threading.Thread(target=srv.serve_forever, daemon=True).start()
try:
    live.http_get("http://127.0.0.1:%d/a" % srv.server_port)
    raise AssertionError("redirect was followed")
except urllib.error.HTTPError as e:
    assert e.code == 302
assert live.Site("http://127.0.0.1:%d/" % srv.server_port, False).fetch("data", "index.json") == (502, None)
srv.shutdown()

# 7. duplicate Host headers are rejected (checked against a real handler)
import socket
draft = live.Draft()
httpd = live.ThreadingHTTPServer(("127.0.0.1", 0), live.make_handler(draft, live.Site("http://127.0.0.1:1/", True), 0))
port = httpd.server_port
httpd.RequestHandlerClass = live.make_handler(draft, live.Site("http://127.0.0.1:1/", True), port)
threading.Thread(target=httpd.serve_forever, daemon=True).start()


def raw(*hosts):
    c = socket.create_connection(("127.0.0.1", port), timeout=5)
    c.sendall(("GET /draft HTTP/1.1\r\n" + "".join("Host: %s\r\n" % h for h in hosts) + "Connection: close\r\n\r\n").encode())
    data = b""
    while True:
        b = c.recv(4096)
        if not b:
            break
        data += b
    c.close()
    return int(data.split()[1])


ok = "127.0.0.1:%d" % port
assert raw(ok) == 200
assert raw("evil.example") == 403
assert raw(ok, "evil.example") == 403 and raw("evil.example", ok) == 403 and raw(ok, ok) == 403
assert live.make_handler(draft, None, port).timeout == 10
httpd.shutdown()

# 11. champ-select token ("sel"): same select -> same token, new select -> new token, raw id never shown
def cs_session(chat=None, gid=None, bans=True):
    x = session([player(0, 245, 0, "jungle"), player(1, 103, 0, "middle")], [player(5, 64)], [[pick(0), pick(1), pick(5)]],
                bans={"myTeamBans": [157] if bans else [], "theirTeamBans": []})
    if chat is not None:
        x["chatDetails"] = {"multiUserChatId": chat}
    if gid is not None:
        x["gameId"] = gid
    return x


SEL = {"phase": "ChampSelect", "s": cs_session(chat="RAWCHAT-aaa111")}
SCRIPTS["sel"] = lambda path: (200, SEL["phase"]) if path == PHASE else (
    (200, SEL["s"]) if path == SESSION else (200, partial) if path == GFS else (200, {"puuid": "PUUID-zz"}))
d = live.Draft()
pl = live.Poller(d, FakeFinder((1, "sel")), Ids, FakeLcu)
with contextlib.redirect_stdout(io.StringIO()):
    pl.step()
    t1 = json.loads(d.json())["sel"]
    pl.step()
    assert json.loads(d.json())["sel"] == t1 and len(t1) == 12
    assert "RAWCHAT" not in d.json().decode() and "aaa111" not in d.json().decode()
    SEL["phase"] = "InProgress"                      # carried on the snapshot into the game
    pl.step()
    assert json.loads(d.json())["sel"] == t1
    SEL["phase"] = "Lobby"
    pl.step()
    assert "sel" not in json.loads(d.json())         # absent outside champ select
    SEL["phase"], SEL["s"] = "ChampSelect", cs_session(chat="RAWCHAT-bbb222")
    pl.step()
    t2 = json.loads(d.json())["sel"]
    assert t2 != t1
    # gameId when there is no chat id; a counter when there is neither
    SEL["phase"] = "Lobby"; pl.step()
    SEL["phase"], SEL["s"] = "ChampSelect", cs_session(gid=5550009999)
    pl.step()
    t3 = json.loads(d.json())["sel"]
    assert t3 not in (t1, t2) and "5550009999" not in d.json().decode()
    SEL["phase"] = "Lobby"; pl.step()
    SEL["phase"], SEL["s"] = "ChampSelect", cs_session()
    pl.step()
    t4 = json.loads(d.json())["sel"]
    pl.step()
    assert json.loads(d.json())["sel"] == t4 and t4 not in (t1, t2, t3)
    SEL["phase"] = "Lobby"; pl.step()
    SEL["phase"] = "ChampSelect"; pl.step()
    assert json.loads(d.json())["sel"] != t4         # counter moved: a new select
    # after a connection gap the same select gives the same token again (session-derived value)
    SEL["s"] = cs_session(chat="RAWCHAT-bbb222")
    SEL["phase"] = "Lobby"; pl.step()
    SEL["phase"] = "ChampSelect"; pl.step()
    assert json.loads(d.json())["sel"] == t2
    pl._lost()
    pl.step()
    assert json.loads(d.json())["sel"] == t2
    # a new select seen without the phase in between (new chat id, no bans yet): the old snapshot
    # with bans is not kept for it
    SEL["s"] = cs_session(chat="RAWCHAT-ccc333", bans=False)
    pl.step()
    st_new = json.loads(d.json())
    assert st_new["sel"] not in (t1, t2) and st_new["bans"] == [], st_new
    # inside one select a vanishing ban list is still treated as a race (old snapshot kept)
    SEL["s"] = cs_session(chat="RAWCHAT-ddd444")
    pl.step()
    with_bans = json.loads(d.json())
    SEL["s"] = cs_session(chat="RAWCHAT-ddd444", bans=False)
    pl.step()
    assert json.loads(d.json())["bans"] == with_bans["bans"] and json.loads(d.json())["sel"] == with_bans["sel"]
# a token is fixed for the select: a chat id appearing later does not change it
tok = live.SelToken(b"salt")
tok.phase("ChampSelect")
a = tok.token(cs_session())
assert tok.token(cs_session(chat="late")) == a
# ...it binds to that token: id late + reconnect into the same select -> the same token
tok.lost()
assert tok.token(cs_session(chat="late")) is None     # not in a select until the phase says so
tok.phase("ChampSelect")
assert tok.token(cs_session(chat="late")) == a
# missed gap + changed id: a different reliable id is a new select although no other phase was seen
b = tok.token(cs_session(chat="other"))
assert b != a and tok.token(cs_session(chat="other")) == b
assert tok.token(cs_session(gid=777)) not in (a, b)
# a session without a reliable id keeps whatever token the select has
c = tok.token(cs_session(gid=777))
assert tok.token(cs_session()) == c
assert live.SelToken(b"salt").raw_value({"gameId": 0}) is None and live.SelToken.raw_value({"gameId": True}) is None
# demo: fixed token per cycle, only during the select and the game
assert live.demo_state(10)["sel"] == live.demo_state(20)["sel"] == live.demo_state(30)["sel"]
assert live.demo_state(50)["sel"] != live.demo_state(10)["sel"] and "sel" not in live.demo_state(36)
assert "sel" not in live.offline_state() and "sel" not in live.make_state("Lobby")

# 12. game review routes: saved files (--games-dir) and the client path through a fake Lcu
import shutil, tempfile
import test_score as TS
tmp = tempfile.mkdtemp(prefix="lol-review-test-")
try:
    gdir = os.path.join(tmp, "games")
    os.mkdir(gdir)
    gids = [5550000001, 5550000002, 5550000003]
    saved = {}
    for i, gid in enumerate(gids):
        g, tl = TS.make_game(gid=gid, minutes=25 + i, win_blue=bool(i % 2))
        g["gameCreation"] = 1000 + i
        for ident in g["participantIdentities"]:
            if ident["participantId"] != 4:            # only the local player (pid 4) repeats across games
                ident["player"]["puuid"] = "PUUID-other-%d-%d" % (i, ident["participantId"])
        saved[gid] = (g, tl)
        with open(os.path.join(gdir, "%d_game.json" % gid), "w", encoding="utf-8") as f:
            json.dump(g, f)
        with open(os.path.join(gdir, "%d_timeline.json" % gid), "w", encoding="utf-8") as f:
            json.dump(tl, f)
    short, short_tl = TS.make_game(gid=5550000009, seconds=600)
    with open(os.path.join(gdir, "5550000009_game.json"), "w", encoding="utf-8") as f:
        json.dump(short, f)
    with open(os.path.join(gdir, "5550000009_timeline.json"), "w", encoding="utf-8") as f:
        json.dump(short_tl, f)
    open(os.path.join(gdir, "notes.txt"), "w").close()

    LANE = {"AdcA": {"p": "26.24", "r": {"AdcB": [0, 0.0, 0, 1500, 0]}}}
    CHAMPS = {v[0]: {"tags": v[1]} for v in TS.CHAMP.values()}

    class FakeDataSite:
        def fetch(self, kind, name):
            doc = {"lane-adc.json": LANE, "champs.json": CHAMPS}.get(name)
            return (200, json.dumps(doc).encode()) if doc is not None else (404, None)

    class FakeIds:
        def get(self, n):
            return TS.CHAMP.get(n, (None,))[0]

    store_path = os.path.join(tmp, "profile", live.STORE_DIR_NAME, "reference.json")
    store = live.RefStore(store_path)
    rv = live.Reviewer(live.FileGames(gdir), store, FakeDataSite(), FakeIds())
    assert os.path.exists(store_path) and live.valid_store_file(store_path)   # a new store: the file did not exist
    assert rv.backfill(rv.source.all_ids()) == 3                # games added to the store (the short one is not)
    assert rv.backfill(rv.source.all_ids()) == 0                # idempotent
    rows_n = len(store.rows(rv.source.acct))
    assert rows_n == 30, rows_n                                  # 3 scored games x 10; the short game adds none

    httpd2 = live.ThreadingHTTPServer(("127.0.0.1", 0), live.make_handler(live.Draft(), FakeDataSite(), 0, "index.html", rv))
    p2 = httpd2.server_port
    httpd2.RequestHandlerClass = live.make_handler(live.Draft(), FakeDataSite(), p2, "index.html", rv)
    threading.Thread(target=httpd2.serve_forever, daemon=True).start()
    rv.blind = True                                              # --blind (tested off further down)

    def get(path, host=None, method="GET"):
        c = http.client.HTTPConnection("127.0.0.1", p2, timeout=10)
        c.request(method, path, headers={"Host": host or "127.0.0.1:%d" % p2})
        r = c.getresponse()
        body = r.read()
        c.close()
        return r.status, body, r.getheader("Cache-Control")

    import http.client
    st, body, cc = get("/games")
    assert st == 200 and cc == "no-store", (st, body)
    lst = json.loads(body)
    assert lst["notes"] == [] and lst["v"] == 1
    lst = lst["games"]
    assert [x["id"] for x in lst] == [5550000003, 5550000002, 5550000001, 5550000009], lst   # no gameCreation: last
    x = lst[0]
    assert set(x) == {"id", "queue", "patch", "minutes", "win", "my"} and x["queue"] == 400 and x["patch"] == "16.23"
    assert x["my"] == {"cid": "AdcA", "role": "adc"} and x["minutes"] == 27.0 and x["win"] is False
    st, body, _ = get("/game/5550000003")
    assert st == 200
    gj = json.loads(body)
    assert set(gj) == {"v", "id", "minutes", "queue", "patch", "refused", "winner", "sides", "ref", "teams", "notes", "cannot", "sess", "epoch", "acct", "boot"}
    assert [x_["side"] for x_ in gj["sides"]] == ["blue", "red"] and gj["sides"][gj["winner"]]["win"] is True
    assert gj["sides"][1 - gj["winner"]]["win"] is False
    assert gj["ref"] == {"layer": "A", "n": 2, "trial_n": 10, "lane": "adjusted", "lane_tier": "Emerald+", "store": "ok"}, gj["ref"]
    assert gj["id"] == 5550000003 and len(gj["teams"]) == 2 and all(len(t) == 5 for t in gj["teams"])
    pme = [p for t in gj["teams"] for p in t if p["me"]]
    assert len(pme) == 1 and pme[0]["role"] == "adc" and pme[0]["cid"] == "AdcA"
    pl0 = pme[0]
    others = [p for t in gj["teams"] for p in t if not p["me"]]
    assert len(others) == 9 and all(p["total"] is None and p["sub"] is None and p["plus"] == p["minus"] == p["flags"] == [] for p in others)
    assert all(p["cid"] and p["role"] for p in others)
    assert set(pl0) == {"cid", "role", "roleConf", "me", "total", "sub", "plus", "minus", "flags"}
    assert set(pl0["sub"]) == {"farm", "fight", "map", "surv", "vis", "util"} and {"s", "lo", "hi", "trial"} <= set(pl0["total"])
    # the lane fixture (AdcA vs AdcB, 1500 games) is used, so the tier note is shown
    assert {"k": "lane_expect_tier", "tier": "Emerald+", "src": "MetaBot.GG"} in gj["notes"]
    # two other games are in the local reference for this queue
    assert pl0["total"]["n"] == 2 and pl0["total"]["trial"] is True
    st, body, _ = get("/game/5550000009")
    assert st == 200 and json.loads(body)["refused"] == "short"
    # once read, the list says why a game has no role
    x9 = [x_ for x_ in json.loads(get("/games")[1])["games"] if x_["id"] == 5550000009][0]
    assert x9["refused"] == "short" and x9["my"]["role"] is None
    assert all("refused" not in x_ for x_ in json.loads(get("/games")[1])["games"] if x_["id"] != 5550000009)
    # blind review: rosters only
    st, body, _ = get("/game/5550000003?blind=1")
    bj = json.loads(body)
    assert st == 200 and set(bj) == {"v", "id", "blind", "teams", "sess", "epoch", "acct", "boot"} and bj["blind"] is True and bj["id"] == 5550000003
    assert all(len(t) == 5 and all(set(p_) == {"cid", "role"} for p_ in t) for t in bj["teams"])
    assert [[p_["cid"] for p_ in t] for t in bj["teams"]] == [[p_["cid"] for p_ in t] for t in gj["teams"]]
    for k in ('"total"', '"sub"', '"plus"', '"minus"', '"flags"', '"winner"', '"sides"', '"me"', '"minutes"', '"notes"',
              '"roleConf"', '"ref"', '"win"', '"s"', '"pts"'):
        assert k.encode() not in body, k
    bj9 = json.loads(get("/game/5550000009?blind=1")[1])
    assert bj9["refused"] == "short" and set(bj9) == {"v", "id", "blind", "teams", "refused", "sess", "epoch", "acct", "boot"}
    assert get("/game/1234?blind=1")[0] == 404                                  # same access rules
    for bad in ("/game/5550000003?blind=0", "/game/5550000003?blind=1&x=1", "/game/5550000003?x=1",
                "/games?blind=0", "/games?x=1", "/games?blind=1&blind=1"):
        assert get(bad)[0] == 400, (bad, get(bad)[0])
    assert get("/game/5550000003?")[0] == 200                                   # an empty query is no query
    # blind list: reviewable games only, nothing about the result
    st, body, _ = get("/games?blind=1")
    bl = json.loads(body)
    assert st == 200 and b'"win"' not in body and b"refused" not in body and bl["blind"] is True and bl["pending"] == 0
    assert [x_["id"] for x_ in bl["games"]] == [5550000003, 5550000002, 5550000001], bl      # the short game is left out
    assert all(set(x_) == {"id", "queue", "patch", "minutes", "my"} and set(x_["my"]) == {"cid", "role"} for x_ in bl["games"])
    assert bl["games"][0]["my"] == {"cid": "AdcA", "role": "adc"}
    # sess: one random value per run in games-dir mode, the same on every route
    sessions = {json.loads(get(u)[1])["sess"] for u in ("/games", "/games?blind=1", "/game/5550000003",
                                                         "/game/5550000003?blind=1", "/draft")}
    assert len(sessions) == 1 and live.re.fullmatch(r"[0-9a-f]{16}", sessions.pop())
    # --blind on: /draft says so; off: the blind routes answer 404 blind_disabled, nothing else changes
    assert json.loads(get("/draft")[1])["blind"] is True
    rv.blind = False
    for u in ("/games?blind=1", "/game/5550000003?blind=1", "/game/5550000009?blind=1", "/game/1234?blind=1"):
        st_b, body_b, _ = get(u)
        assert st_b == 404 and json.loads(body_b) == {"error": "blind_disabled"}, (u, st_b, body_b)
    assert json.loads(get("/draft")[1])["blind"] is False and get("/games")[0] == 200 and get("/game/5550000003")[0] == 200
    rv.blind = True
    # boot: one random id per process (per Draft), on /draft and every review answer
    boots = {json.loads(get(u)[1])["boot"] for u in ("/games", "/games?blind=1", "/game/5550000003", "/game/5550000003?blind=1", "/draft")}
    assert len(boots) == 1 and live.re.fullmatch(r"[0-9a-f]{16}", next(iter(boots)))
    assert live.Draft().boot != live.Draft().boot
    # games-dir mode: acct is a fixed tag from the install secret and the literal "games-dir"
    import hmac as _hmac0
    with open(os.path.join(os.path.dirname(store_path), live.SECRET_NAME), "rb") as f:
        sec0 = f.read()
    assert json.loads(get("/games")[1])["acct"] == _hmac0.new(sec0, b"games-dir", live.hashlib.sha256).hexdigest()[:16]
    assert json.loads(get("/draft")[1])["acct"] == json.loads(get("/games")[1])["acct"]
    # the blind list never blocks: a fresh helper answers at once with pending, the backfill reads the rest
    import time as _t0
    rvb = live.Reviewer(live.FileGames(gdir), live.RefStore(os.path.join(tmp, "profile_b", "reference.json")), FakeDataSite(), FakeIds())
    real_bf = rvb.backfill
    def slow_backfill(ids, ident=None):
        _t0.sleep(0.5)
        return real_bf(ids, ident)
    rvb.backfill = slow_backfill
    t0 = _t0.monotonic()
    b1 = rvb.games(blind=True)
    assert _t0.monotonic() - t0 < 2.0 and b1["pending"] == 4 and b1["games"] == [] and rvb.backfilling, b1
    while rvb.backfilling and _t0.monotonic() - t0 < 30:
        _t0.sleep(0.05)
    b2 = rvb.games(blind=True)
    assert b2["pending"] == 0 and [x_["id"] for x_ in b2["games"]] == [5550000003, 5550000002, 5550000001], b2
    assert b2["games"][0]["my"] == {"cid": "AdcA", "role": "adc"} and "win" not in json.dumps(b2)
    for bad in ("/game/1234", "/game/abc", "/game/", "/game/5550000003/x", "/game/0x10", "/game/1234567890123456"):
        assert get(bad)[0] == 404, bad
    assert get("/games", host="evil.example")[0] == 403
    assert get("/games", method="POST")[0] == 405
    # nothing identifying in any response or in the store file
    blob = b"".join(get(pth)[1] for pth in ("/games", "/game/5550000001", "/game/5550000002", "/game/5550000003"))
    store_text = open(store_path, encoding="utf-8").read()
    for sec in TS.SECRETS + ["PUUID", "puuid", "gameName", "summonerName"]:
        assert sec.encode() not in blob, sec
        assert sec not in store_text, sec
    for gid in gids:
        assert str(gid) not in store_text
    sdoc = json.loads(store_text)
    assert set(sdoc) == {"tool", "v", "salt", "rows", "seen"} and sdoc["seen"] == []     # the short game is never stored
    assert all(set(r) == {"g", "q", "p", "r", "me", "m", "a"} and r["a"] == rv.source.acct for r in sdoc["rows"])
    # the store refuses a path inside the repository
    try:
        live.RefStore(os.path.join(os.path.dirname(os.path.abspath(__file__)), "ref.json"))
        raise AssertionError("store inside the repo accepted")
    except ValueError:
        pass
    httpd2.shutdown()
    httpd2.server_close()

    # --- file mode limits: listed ids only, internal gameId must match the name, "me" must be found
    gdir2 = os.path.join(tmp, "games2")
    os.mkdir(gdir2)

    def save(folder, name_id, g, tl):
        with open(os.path.join(folder, "%d_game.json" % name_id), "w", encoding="utf-8") as f:
            json.dump(g, f)
        with open(os.path.join(folder, "%d_timeline.json" % name_id), "w", encoding="utf-8") as f:
            json.dump(tl, f)
    for gid in gids:
        save(gdir2, gid, *saved[gid])
    renamed = copy.deepcopy(saved[gids[0]][0])
    renamed["gameCreation"] = 5000
    save(gdir2, 5550000044, renamed, saved[gids[0]][1])              # file name and gameId disagree
    nome = copy.deepcopy(saved[gids[1]][0])
    nome["gameId"], nome["gameCreation"] = 5550000055, 4000
    for ident in nome["participantIdentities"]:
        ident["player"]["puuid"] = "PUUID-stranger-%d" % ident["participantId"]
    save(gdir2, 5550000055, nome, saved[gids[1]][1])                 # the local player is not in it
    fg = live.FileGames(gdir2)
    ids2 = [x["id"] for x in fg.recent()]
    assert 5550000044 not in ids2 and 5550000055 in ids2
    for bad in (5550000044, 5550000055):
        try:
            fg.load(bad)
            raise AssertionError("opened %d" % bad)
        except live.NoGame:
            pass
    real_list = live.REVIEW_LIST
    try:
        live.REVIEW_LIST = 2
        fg2 = live.FileGames(gdir2)
        listed = [x["id"] for x in fg2.recent()]
        assert len(listed) == 2 and gids[0] not in listed
        try:
            fg2.load(gids[0])                                          # on disk, but beyond the listed limit
            raise AssertionError("unlisted file opened")
        except live.NoGame:
            pass
        assert sorted(fg2.all_ids()) == sorted(listed)
    finally:
        live.REVIEW_LIST = real_list

    # --- reference store: never overwrite a file that is not ours, lock + merge, retry after a failed write
    def store_at(name, content=None):
        pth = os.path.join(tmp, "stores", name)
        os.makedirs(os.path.dirname(pth), exist_ok=True)
        if content is not None:
            with open(pth, "wb") as f:
                f.write(content)
        return pth
    AC = "0123456789abcdef"                                    # an account tag
    for name, content in (("corrupt.json", b'{"tool": "lol-matchup-review", "v": 2, "salt": "ab'),
                          ("foreign.json", b'{"settings": {"theme": "dark"}}'),
                          ("oldschema.json", b'{"v": 1, "salt": "00", "rows": []}')):
        pth = store_at(name, content)
        st_ = live.RefStore(pth)
        assert st_.available is False and st_.rows(AC) == []
        rvx = live.Reviewer(live.FileGames(gdir), st_, FakeDataSite(), FakeIds())
        assert rvx.backfill(rvx.source.all_ids()) == 0
        assert st_.put("k", [{"g": "k", "q": 400, "p": "16.23", "r": "adc", "me": False, "m": {}}], AC) is False
        assert rvx.games(background=False)["notes"] == [{"k": "store", "state": "unavailable"}]
        gx = rvx.game(5550000003)
        assert {"k": "store", "state": "unavailable"} in gx["notes"]
        assert [p_["total"]["n"] for t in gx["teams"] for p_ in t if p_["me"]] == [0]      # layer A only
        with open(pth, "rb") as f:
            assert f.read() == content, name                                    # byte-identical
        assert "not deleted" in live.clear_store(pth) and os.path.exists(pth)
    # two store objects on one file, interleaved writes: nothing lost
    pth = store_at("shared.json")
    sa, sb = live.RefStore(pth), live.RefStore(pth)
    row = lambda k: [{"g": k, "q": 400, "p": "16.23", "r": "mid", "me": False, "m": {"cspm": 1.0}}]
    assert sa.put("a1", row("a1"), AC) and sb.put("b1", row("b1"), AC) and sa.put("a2", row("a2"), AC) and sb.put("", [], AC) is False
    disk = json.loads(open(pth, encoding="utf-8").read())
    assert {r["g"] for r in disk["rows"]} == {"a1", "b1", "a2"} and disk["seen"] == []
    assert {r["g"] for r in sa.rows(AC)} == {"a1", "b1", "a2"}
    # a stored game is never replaced (first complete record wins), whatever the new rows hold
    a1_before = [r for r in json.loads(open(pth, encoding="utf-8").read())["rows"] if r["g"] == "a1"]
    def a1_on_disk():
        return [r for r in json.loads(open(pth, encoding="utf-8").read())["rows"] if r["g"] == "a1"]
    thin = [{"g": "a1", "q": 400, "p": "16.23", "r": "mid", "me": False, "m": {}}]
    same_counts = [{"g": "a1", "q": 400, "p": "16.23", "r": "top", "me": True, "m": {"cspm": 9.0}}]
    richer = [{"g": "a1", "q": 400, "p": "16.23", "r": "mid", "me": False, "m": {"cspm": 2.0, "kp": 0.5}}]
    for new in (thin, same_counts, richer, []):
        sa.put("a1", new, AC)
        assert a1_on_disk() == a1_before
        assert [r for r in sa.rows(AC) if r["g"] == "a1"] == [{k: v for k, v in r.items() if k != "a"} for r in a1_before]
    assert sa.put("a1", same_counts, AC) is True                     # True: the store holds rows of that game
    # degraded reads never enter: missing or invalid queue, patch or role (same counts as a good row)
    good = {"g": "e1", "q": 400, "p": "16.23", "r": "mid", "me": False, "m": {"cspm": 1.0}}
    for bad in ({"q": None}, {"q": "400"}, {"q": True}, {"q": 0}, {"p": ""}, {"p": None}, {"p": "16"},
                {"r": None}, {"r": "bot"}, {"g": "other"}, {"m": None}):
        assert sa.put("e1", [dict(good, **bad)], AC) is False, bad
        assert sb.put("e1", [good, dict(good, me=True, **bad)], AC) is False, bad      # one bad row refuses the game
    assert not sa.has("e1", AC) and "e1" not in {r["g"] for r in json.loads(open(pth, encoding="utf-8").read())["rows"]}
    assert sa.put("e1", [good], AC) and sa.has("e1", AC)
    mem0 = live.RefStore(None)
    assert mem0.put("e2", [dict(good, g="e2", q=None)], AC) is False and not mem0.has("e2", AC)
    # a failed write leaves memory and file as they were; the retry succeeds
    real_replace = live.os.replace
    try:
        live.os.replace = lambda a_, b_: (_ for _ in ()).throw(OSError("disk full"))
        assert sa.put("c1", row("c1"), AC) is False
        assert not sa.has("c1", AC) and "c1" not in {r["g"] for r in json.loads(open(pth, encoding="utf-8").read())["rows"]}
    finally:
        live.os.replace = real_replace
    assert sa.put("c1", row("c1"), AC) and sa.has("c1", AC) and "c1" in {r["g"] for r in json.loads(open(pth, encoding="utf-8").read())["rows"]}
    assert not [n for n in os.listdir(os.path.dirname(pth)) if n.endswith(".tmp")]
    # the lock times out: the write is skipped, not forced
    real_timeout = live.STORE_LOCK_TIMEOUT
    live.STORE_LOCK_TIMEOUT = 0.2
    try:
        with sb._file_lock() as got:
            assert got
            quiet_log, live.log = live.log, (lambda m: None)
            try:
                assert sa.put("d1", row("d1"), AC) is False
            finally:
                live.log = quiet_log
        assert sa.put("d1", row("d1"), AC) is True
    finally:
        live.STORE_LOCK_TIMEOUT = real_timeout
    # memory-only store (demo): no file at all
    mem = live.RefStore(None)
    assert mem.put("x", row("x"), AC) and mem.has("x", AC) and mem.available
    # --clear-store removes a valid store and its lock file
    assert live.clear_store(pth).startswith("deleted") and not os.path.exists(pth) and not os.path.exists(pth + ".lock")
    assert live.clear_store(pth).startswith("no reference store")

    # client path: the same games through a scripted Lcu (GET only; the password never leaks)
    LIST, GAMEP, TLP, MEP, CH = (live.ClientGames.LIST % live.REVIEW_LIST, live.ClientGames.GAME, live.ClientGames.TIMELINE,
                                 live.ClientGames.ME, live.ClientGames.CHAMPS)
    asked2 = []
    state = {"up": True}

    def client_script(path):
        asked2.append(path)
        if not state["up"]:
            return live.ClientError("x")
        if path == MEP:
            return (200, {"puuid": "PUUID-0f0f0f4", "gameName": "Secret Player"})
        if path == LIST:
            return (200, {"games": {"games": [saved[g][0] for g in reversed(gids)]}})
        if path == CH:
            return (200, [{"id": k, "alias": v[0], "name": "x"} for k, v in TS.CHAMP.items()] + [{"id": 99, "alias": "../x"}])
        for gid in gids:
            if path == GAMEP % gid:
                return (200, saved[gid][0])
            if path == TLP % gid:
                return (200, saved[gid][1])
        return (404, None)

    SCRIPTS["pw-SECRET-1"] = client_script
    store2 = live.RefStore(os.path.join(tmp, "profile2", "reference.json"))
    cg = live.ClientGames(FakeFinder((1, "pw-SECRET-1")), FakeLcu)
    rv2 = live.Reviewer(cg, store2, FakeDataSite(), None)
    lst2 = rv2.games(background=False)["games"]
    assert [x["id"] for x in lst2] == list(reversed(gids)) and lst2[0]["my"]["cid"] == "AdcA" and lst2[0]["my"]["role"] is None
    assert cg.lcu._max_body == live.GAME_MAX_BODY
    out = rv2.game(5550000002)
    assert out["id"] == 5550000002 and [p for t in out["teams"] for p in t if p["me"]][0]["role"] == "adc"
    assert rv2.games(background=False)["games"][1]["my"]["role"] == "adc"           # known once the game is stored
    try:
        rv2.game(5550000077)                                                 # not in my list: never fetched
        raise AssertionError("unlisted game opened")
    except live.NoGame:
        pass
    assert GAMEP % 5550000077 not in asked2 and TLP % 5550000077 not in asked2
    assert rv2.backfill(cg.all_ids()) == 2
    blob = json.dumps(lst2) + json.dumps(out) + open(os.path.join(tmp, "profile2", "reference.json"), encoding="utf-8").read()
    for sec in TS.SECRETS + ["PUUID", "pw-SECRET"]:
        assert sec not in blob, sec
    state["up"] = False
    try:
        rv2.games(background=False)
        raise AssertionError("no error with the client gone")
    except live.ClientError:
        pass
    # through the handler: client gone -> 503, generic message
    httpd3 = live.ThreadingHTTPServer(("127.0.0.1", 0), live.make_handler(live.Draft(), FakeDataSite(), 0, "index.html", rv2))
    p3 = httpd3.server_port
    httpd3.RequestHandlerClass = live.make_handler(live.Draft(), FakeDataSite(), p3, "index.html", rv2)
    threading.Thread(target=httpd3.serve_forever, daemon=True).start()
    c = http.client.HTTPConnection("127.0.0.1", p3, timeout=10)
    c.request("GET", "/games", headers={"Host": "127.0.0.1:%d" % p3})
    r = c.getresponse()
    b3 = r.read()
    assert r.status == 503 and b"pw-SECRET" not in b3, (r.status, b3)
    c.close()
    httpd3.shutdown()
    httpd3.server_close()

    # --- one connection generation: an account switch clears the list; "me" must be in the game
    state["up"] = True
    who = {"puuid": "PUUID-0f0f0f4"}
    plain = lambda path: (200, {"puuid": who["puuid"]}) if path == MEP else client_script(path)
    MODE = {"f": plain}
    SCRIPTS["pw-SECRET-2"] = lambda path: MODE["f"](path)
    cg5 = live.ClientGames(FakeFinder((1, "pw-SECRET-2")), FakeLcu)
    rv5 = live.Reviewer(cg5, live.RefStore(None), FakeDataSite(), None)
    assert len(rv5.games(background=False)["games"]) == 3 and cg5.listed
    gen0 = cg5.gen
    # sess: stable while the identity holds, random (nothing from the puuid), replaced on a switch
    s0 = rv5.games(background=False)["sess"]
    assert s0 == rv5.game(5550000002)["sess"] == rv5.game(5550000002, blind=True)["sess"] == rv5.sess()
    assert live.re.fullmatch(r"[0-9a-f]{16}", s0)
    pu = who["puuid"]
    for frag in (pu, pu.lower(), pu.encode().hex(), live.hashlib.sha256(pu.encode()).hexdigest()[:16]):
        assert frag not in s0
    who["puuid"] = "PUUID-someone-else"                          # another account logs in on the same client
    del asked2[:]
    try:
        rv5.game(5550000002)                                     # re-listed for the new player, who is not in it
        raise AssertionError("game returned for a player who is not in it")
    except live.NoGame:
        pass
    assert cg5.gen > gen0 and rv5.sess() not in (s0, None)
    s1 = rv5.sess()
    # the player changes on the same connection WHILE the detail is being read: discarded as not found
    who["puuid"] = "PUUID-0f0f0f4"
    rv5.games(background=False)
    def switching(path):
        if path == TLP % 5550000002:
            who["puuid"] = "PUUID-someone-else"
        return (200, {"puuid": who["puuid"]}) if path == MEP else client_script(path)
    MODE["f"] = switching
    gen2 = cg5.gen
    try:
        rv5.game(5550000002)
        raise AssertionError("game returned after the player changed during the read")
    except live.NoGame:
        pass
    assert cg5.gen > gen2 and cg5.listed == set() and rv5.sess() != s1
    cg5._new_generation(None)                                    # identity lost (what _confirm does on a failed re-read)
    assert rv5.sess() is None
    # ...and while the list is read
    who["puuid"] = "PUUID-0f0f0f4"
    MODE["f"] = lambda path: (who.__setitem__("puuid", "PUUID-x") if path == LIST else None) or plain(path)
    try:
        rv5.games(background=False)
        raise AssertionError("list returned after the player changed during the read")
    except live.NoGame:
        pass
    assert cg5.listed == set()
    MODE["f"] = plain
    cg5.listed = set()
    who["puuid"] = "PUUID-0f0f0f4"
    rv5.games(background=False)
    gen1 = cg5.gen
    cg5.lcu = None                                               # connection dropped: reconnect clears the list
    cg5._get(MEP)
    assert cg5.gen > gen1 and cg5.listed == set()

    # --- identity changes at each stage of a request: 409-style refusal, never data under the new sess
    import time as _time
    def stage_switch(trigger):
        who["puuid"] = "PUUID-0f0f0f4"
        MODE["f"] = plain
        rv5.games(background=False)
        def f(path):
            if path == trigger:
                who["puuid"] = "PUUID-other-" + str(len(path))
            return plain(path)
        MODE["f"] = f
    for trig, call in ((LIST, lambda: rv5.games(background=False)), (LIST, lambda: rv5.games(background=False, blind=True)),
                       (GAMEP % 5550000002, lambda: rv5.game(5550000002)), (TLP % 5550000002, lambda: rv5.game(5550000002)),
                       (TLP % 5550000002, lambda: rv5.game(5550000002, blind=True))):
        stage_switch(trig)
        e0 = cg5.epoch
        try:
            call()
            raise AssertionError("answered across an identity change (%s)" % trig)
        except live.IdentityChanged:
            pass
        assert cg5.epoch > e0
    # during scoring (no client request left): an identity refresh lands meanwhile
    stage_switch(None)
    real_score = live.score.score
    def score_and_switch(*a, **k):
        cg5._new_generation("PUUID-during-scoring")
        return real_score(*a, **k)
    try:
        live.score.score = score_and_switch
        try:
            rv5.game(5550000002)
            raise AssertionError("answered across an identity change during scoring")
        except live.IdentityChanged:
            pass
    finally:
        live.score.score = real_score
    MODE["f"] = plain
    who["puuid"] = "PUUID-0f0f0f4"
    g_ok = rv5.game(5550000002)
    assert (g_ok["epoch"], g_ok["sess"], g_ok["acct"]) == cg5.ident() and isinstance(g_ok["epoch"], int)

    # --- the real start order: fresh helper, logged-in client, only /draft polled
    profile6 = os.path.join(tmp, "profile6")
    store6 = os.path.join(profile6, "reference.json")
    def helper6():
        cg6 = live.ClientGames(FakeFinder((1, "pw-SECRET-2")), FakeLcu)
        rv6 = live.Reviewer(cg6, live.RefStore(store6), FakeDataSite(), None)
        h6 = live.ThreadingHTTPServer(("127.0.0.1", 0), live.make_handler(live.Draft(), FakeDataSite(), 0))
        h6.RequestHandlerClass = live.make_handler(live.Draft(), FakeDataSite(), h6.server_port, "index.html", rv6)
        threading.Thread(target=h6.serve_forever, daemon=True).start()
        return cg6, rv6, h6
    def draft6(h):
        c = http.client.HTTPConnection("127.0.0.1", h.server_port, timeout=10)
        c.request("GET", "/draft", headers={"Host": "127.0.0.1:%d" % h.server_port})
        d = json.loads(c.getresponse().read())
        c.close()
        return d
    def wait_draft(h, ok, limit=5.0):
        t0 = _time.monotonic()
        while _time.monotonic() - t0 < limit:
            d = draft6(h)
            if ok(d):
                return d
            _time.sleep(0.05)
        raise AssertionError("draft never reached the expected state: %r" % d)
    who["puuid"] = "PUUID-0f0f0f4"
    real_age = live.IDENTITY_MAX_AGE
    live.IDENTITY_MAX_AGE = 0.2
    try:
        cg6, rv6, h6 = helper6()
        d1 = draft6(h6)
        assert d1["review"] is True and d1["app"] == "lol-matchup"
        d1 = wait_draft(h6, lambda d: d["sess"] is not None)
        assert live.re.fullmatch(r"[0-9a-f]{16}", d1["sess"]) and live.re.fullmatch(r"[0-9a-f]{16}", d1["acct"])
        assert isinstance(d1["epoch"], int) and d1["epoch"] >= 1
        acct_a = d1["acct"]
        who["puuid"] = "PUUID-second-account"                 # account switch, still only /draft polled
        d2 = wait_draft(h6, lambda d: d["sess"] not in (None, d1["sess"]))
        assert d2["epoch"] > d1["epoch"] and d2["acct"] not in (None, acct_a)
        acct_b = d2["acct"]
        # the client goes away: identity lost
        state["up"] = False
        MODE["f"] = lambda path: live.ClientError("gone")
        d3 = wait_draft(h6, lambda d: d["sess"] is None)
        assert d3["acct"] is None and d3["review"] is True and d3["epoch"] > d2["epoch"]
        MODE["f"] = plain
        state["up"] = True
        h6.shutdown()
        h6.server_close()
        # restart: the same account gets the same acct (install secret kept next to the store)
        who["puuid"] = "PUUID-0f0f0f4"
        cg7, rv7, h7 = helper6()
        d7 = wait_draft(h7, lambda d: d["sess"] is not None)
        assert d7["acct"] == acct_a and d7["sess"] != d1["sess"]
        h7.shutdown()
        h7.server_close()
    finally:
        live.IDENTITY_MAX_AGE = real_age
    secret_file = os.path.join(profile6, live.SECRET_NAME)
    with open(secret_file, "rb") as f:
        sec = f.read()
    assert len(sec) == 32
    # acct is the HMAC of the puuid under the secret; no plain puuid, hash or hex of it
    import hmac as _hmac
    assert acct_a == _hmac.new(sec, b"PUUID-0f0f0f4", live.hashlib.sha256).hexdigest()[:16]
    for pu_ in ("PUUID-0f0f0f4", "PUUID-second-account"):
        for frag in (live.hashlib.sha256(pu_.encode()).hexdigest()[:16], pu_.encode().hex()[:16], pu_.lower()):
            assert frag not in (acct_a, acct_b)
    assert sec.hex() not in json.dumps([d1, d2, d3, d7]) and sec.hex()[:16] not in json.dumps([d1, d2, d3, d7])
    # --clear-store keeps the secret (deleting it would orphan the page's stored blind answers)
    open(store6 + ".probe", "w").close()
    os.unlink(store6 + ".probe")
    assert live.clear_store(store6).startswith("deleted") and os.path.exists(secret_file)
    # no usable secret: acct is null (memory store, or a damaged secret file)
    assert live.load_install_secret(None) is None
    bad_dir = os.path.join(tmp, "profile8")
    os.makedirs(bad_dir)
    with open(os.path.join(bad_dir, live.SECRET_NAME), "wb") as f:
        f.write(b"short")
    assert live.load_install_secret(os.path.join(bad_dir, "reference.json")) is None
    with open(os.path.join(bad_dir, live.SECRET_NAME), "rb") as f:
        assert f.read() == b"short"                                # never overwritten
    cg8 = live.ClientGames(FakeFinder((1, "pw-SECRET-2")), FakeLcu)
    rv8 = live.Reviewer(cg8, live.RefStore(os.path.join(bad_dir, "reference.json")), FakeDataSite(), None)
    assert rv8.games(background=False)["acct"] is None and rv8.games(background=False)["sess"] is not None
    # an HTTP answer across a switch is a 409
    stage_switch(GAMEP % 5550000002)
    h9 = live.ThreadingHTTPServer(("127.0.0.1", 0), live.make_handler(live.Draft(), FakeDataSite(), 0))
    h9.RequestHandlerClass = live.make_handler(live.Draft(), FakeDataSite(), h9.server_port, "index.html", rv5)
    threading.Thread(target=h9.serve_forever, daemon=True).start()
    c = http.client.HTTPConnection("127.0.0.1", h9.server_port, timeout=10)
    c.request("GET", "/game/5550000002", headers={"Host": "127.0.0.1:%d" % h9.server_port})
    r9 = c.getresponse()
    assert r9.status == 409 and json.loads(r9.read()) == {"error": "identity_changed"}
    c.close()
    h9.shutdown()
    h9.server_close()
    MODE["f"] = plain
    who["puuid"] = "PUUID-0f0f0f4"

    # --- the reference store is partitioned by account
    class TwoAccounts:
        """A source where two accounts played the same games, from different seats."""
        def __init__(self, games):
            self.games, self.who, self.epoch = games, "A", 1      # games: gid -> (g, t, {who: me pid})
            self.fail_after_switch = None
        def set_secret(self, secret):
            self.secret = secret
        def ident(self):
            return (self.epoch, "s" + self.who, live.acct_tag(self.secret, self.who.encode()))
        def switch(self, w):
            self.who, self.epoch = w, self.epoch + 1
        def refresh_async(self):
            pass
        def recent(self, cap=None):
            if cap is not None:
                cap.append(self.ident())
            return [dict(live.game_summary(g, me[self.who]), my={"cid": None, "cnum": 0, "role": None})
                    for gid, (g, t, me) in sorted(self.games.items(), reverse=True)]
        def load(self, gid, cap=None):
            if cap is not None:
                cap.append(self.ident())
            if self.fail_after_switch is not None:
                self.switch(self.fail_after_switch)              # the account changes while this game is read
                self.fail_after_switch = None
                raise live.NoGame()                              # ...and the new account does not list it
            g, t, me = self.games[gid]
            return g, t, me[self.who]
        def all_ids(self):
            return sorted(self.games, reverse=True)
        def champ_names(self):
            return {}
    gA, tA = TS.make_game()
    gA["gameId"] = 5550000777
    two = TwoAccounts({5550000777: (gA, tA, {"A": 4, "B": 2})})          # A played adc, B jungle
    st10 = live.RefStore(os.path.join(tmp, "profile10", "reference.json"))
    rv10 = live.Reviewer(two, st10, FakeDataSite(), FakeIds())
    acA = two.ident()[2]
    assert rv10.backfill(two.all_ids()) == 1 and rv10.games(background=False)["games"][0]["my"]["role"] == "adc"
    two.switch("B")
    acB = two.ident()[2]
    assert acA != acB and rv10.games(background=False)["games"][0]["my"]["role"] is None     # nothing of A's
    assert rv10.backfill(two.all_ids()) == 1 and rv10.games(background=False)["games"][0]["my"]["role"] == "jungle"
    assert len(st10.rows(acA)) == len(st10.rows(acB)) == 10 and st10.my_role(st10.key(5550000777), acA) == "adc"
    assert [r["me"] for r in st10.rows(acB) if r["me"]] == [True] and st10.rows(None) == []
    gB = rv10.game(5550000777)
    assert [p_["role"] for t_ in gB["teams"] for p_ in t_ if p_["me"]] == ["jungle"] and gB["ref"]["store"] == "ok"
    # a switch during a backfill does not mark the game unreadable for the first account
    st11 = live.RefStore(os.path.join(tmp, "profile11", "reference.json"))
    two11 = TwoAccounts({5550000777: (gA, tA, {"A": 4, "B": 2})})
    rv11 = live.Reviewer(two11, st11, FakeDataSite(), FakeIds())
    two11.fail_after_switch = "B"
    assert rv11.backfill(two11.all_ids(), two11.ident()) == 0
    assert rv11.skip == {} and rv11.ok == {}
    two11.switch("A")
    assert rv11.backfill(two11.all_ids()) == 1 and rv11.games(background=False)["games"][0]["my"]["role"] == "adc"
    # without an account tag the store is not used at all
    two12 = TwoAccounts({5550000777: (gA, tA, {"A": 4, "B": 2})})
    rv12 = live.Reviewer(two12, live.RefStore(None), FakeDataSite(), FakeIds())           # no secret: acct null
    assert two12.ident()[2] is None
    g12 = rv12.game(5550000777)
    assert g12["ref"]["store"] == "unavailable" and {"k": "store", "state": "unavailable"} in g12["notes"]
    # demo without --games-dir: the review routes answer with a note and nothing else
    httpd5 = live.ThreadingHTTPServer(("127.0.0.1", 0), live.make_handler(live.Draft(), FakeDataSite(), 0))
    p5 = httpd5.server_port
    httpd5.RequestHandlerClass = live.make_handler(live.Draft(), FakeDataSite(), p5, "index.html", None, "demo mode: game review needs --games-dir")
    threading.Thread(target=httpd5.serve_forever, daemon=True).start()
    for pth_ in ("/games", "/game/5550000002"):
        c = http.client.HTTPConnection("127.0.0.1", p5, timeout=10)
        c.request("GET", pth_, headers={"Host": "127.0.0.1:%d" % p5})
        r = c.getresponse()
        assert r.status == 404 and json.loads(r.read()) == {"error": "review disabled", "note": "demo mode: game review needs --games-dir"}
        c.close()
    c = http.client.HTTPConnection("127.0.0.1", p5, timeout=10)
    c.request("GET", "/draft", headers={"Host": "127.0.0.1:%d" % p5})
    d5 = json.loads(c.getresponse().read())
    c.close()
    assert d5["sess"] is None and d5["app"] == "lol-matchup" and d5["review"] is False and d5["epoch"] is None and d5["acct"] is None
    httpd5.shutdown()
    httpd5.server_close()
    # without a reviewer the routes do not exist
    httpd4 = live.ThreadingHTTPServer(("127.0.0.1", 0), live.make_handler(live.Draft(), FakeDataSite(), 0))
    p4 = httpd4.server_port
    httpd4.RequestHandlerClass = live.make_handler(live.Draft(), FakeDataSite(), p4)
    threading.Thread(target=httpd4.serve_forever, daemon=True).start()
    c = http.client.HTTPConnection("127.0.0.1", p4, timeout=10)
    c.request("GET", "/games", headers={"Host": "127.0.0.1:%d" % p4})
    assert c.getresponse().status == 404
    c.close()
    httpd4.shutdown()
    httpd4.server_close()

    # 13. main(argv, on_ready): on_ready gets the URL and the server, a shutdown from another thread
    # returns from main; PortBusy when the port is taken; SITE_DIR is read at call time
    quiet = lambda m: None
    real_log, real_site_dir = live.log, live.SITE_DIR
    live.log = quiet                      # the demo thread keeps running in the background; keep it silent
    try:
        sd = os.path.join(tmp, "site")
        os.mkdir(sd)
        with open(os.path.join(sd, "index.html"), "w", encoding="utf-8") as f:
            f.write("<p>custom site dir</p>")
        live.SITE_DIR = live.Path(sd)
        seen = {}

        def ready(url, server):
            seen["url"], seen["server"] = url, server
            seen["thread"] = threading.current_thread() is threading.main_thread()

            def later():
                cc_ = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
                cc_.request("GET", "/", headers={"Host": "127.0.0.1:%d" % server.server_port})
                seen["page"] = cc_.getresponse().read()
                cc_.request("GET", "/draft", headers={"Host": "127.0.0.1:%d" % server.server_port})
                seen["draft"] = json.loads(cc_.getresponse().read())
                cc_.close()
                server.shutdown()
            threading.Thread(target=later, daemon=True).start()

        argv = ["--demo", "--port", "0", "--local-data", "--store", os.path.join(tmp, "profile3", "r.json")]
        real_cg = live.ClientGames
        live.ClientGames = lambda *a, **k: (_ for _ in ()).throw(AssertionError("demo built a client game source"))
        try:
            assert live.main(argv, on_ready=ready) is None
        finally:
            live.ClientGames = real_cg
        assert not os.path.exists(os.path.join(tmp, "profile3", "r.json"))     # demo wrote no store
        assert seen["url"] == "http://127.0.0.1:%d/" % seen["server"].server_port and seen["thread"] is True
        assert seen["page"] == b"<p>custom site dir</p>"
        assert seen["draft"]["app"] == "lol-matchup" and seen["draft"]["mode"] == "demo"
        # a second helper on a port where a helper is listening: PortBusy (SO_REUSEADDR is off on Windows)
        first = live.bind_server(0, live.make_handler(live.Draft(), FakeDataSite(), 0))
        try:
            try:
                live.bind_server(first.server_port, live.make_handler(live.Draft(), FakeDataSite(), first.server_port))
                raise AssertionError("bound a port with a live helper listening")
            except live.PortBusy:
                pass
        finally:
            first.server_close()
        assert live.HelperServer.allow_reuse_address == (sys.platform != "win32")
        blocker = socket.socket()
        blocker.bind(("127.0.0.1", 0))
        blocker.listen(1)
        busy = blocker.getsockname()[1]
        try:
            live.main(["--demo", "--port", str(busy), "--local-data", "--store", os.path.join(tmp, "profile3", "r.json")],
                      on_ready=lambda u, s: (_ for _ in ()).throw(AssertionError("served on a busy port")))
            raise AssertionError("no PortBusy")
        except live.PortBusy as e:
            assert "cannot listen on 127.0.0.1:%d" % busy in str(e)
        finally:
            blocker.close()
        # a store file that is not ours never stops the helper: it starts, leaves the file alone and
        # says "store: unavailable"; only a --store inside the repository is refused
        foreign = os.path.join(tmp, "foreign.json")
        with open(foreign, "w", encoding="utf-8") as f:
            f.write('{"mine": true}')
        got = {}

        def ready2(url, server):
            def later():
                cc_ = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=30)
                cc_.request("GET", "/games", headers={"Host": "127.0.0.1:%d" % server.server_port})
                got["games"] = json.loads(cc_.getresponse().read())
                cc_.close()
                server.shutdown()
            threading.Thread(target=later, daemon=True).start()
        assert live.main(["--demo", "--port", "0", "--local-data", "--games-dir", gdir, "--store", foreign], on_ready=ready2) is None
        assert got["games"]["notes"] == [{"k": "store", "state": "unavailable"}] and len(got["games"]["games"]) == 4
        assert open(foreign, encoding="utf-8").read() == '{"mine": true}'
        real_err = sys.stderr
        try:
            sys.stderr = io.StringIO()
            try:
                live.main(["--port", "0", "--store", os.path.join(os.path.dirname(os.path.abspath(__file__)), "r.json")],
                          on_ready=lambda u, s_: s_.shutdown())
                raise AssertionError("--store inside the repository accepted")
            except SystemExit:
                pass
        finally:
            sys.stderr = real_err
        # our own v2 store (rows without an account): emptied to v3 at start, the run goes on, a note says so
        old = os.path.join(tmp, "profile5", "r.json")
        os.makedirs(os.path.dirname(old))
        old_doc = {"tool": live.STORE_TOOL, "v": 2, "salt": "ab" * 16, "seen": [],
                   "rows": [{"g": "k1", "q": 420, "p": "16.23", "r": "mid", "me": True, "m": {"cspm": 7.0}}]}
        with open(old, "w", encoding="utf-8") as f:
            json.dump(old_doc, f)
        got3 = {}
        def ready3(url, server):
            def later():
                cc_ = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=30)
                cc_.request("GET", "/games", headers={"Host": "127.0.0.1:%d" % server.server_port})
                got3["games"] = json.loads(cc_.getresponse().read())
                cc_.close()
                server.shutdown()
            threading.Thread(target=later, daemon=True).start()
        assert live.main(["--port", "0", "--local-data", "--games-dir", gdir, "--store", old], on_ready=ready3) is None
        assert {"k": "store", "state": "migrated"} in got3["games"]["notes"] and len(got3["games"]["games"]) == 4
        new_doc = json.loads(open(old, encoding="utf-8").read())
        assert new_doc["v"] == live.STORE_VERSION and all(r.get("a") for r in new_doc["rows"])
        assert not any(r["g"] == "k1" for r in new_doc["rows"])
        with open(old, "w", encoding="utf-8") as f:
            json.dump(old_doc, f)
        said = []
        live.log = said.append
        assert live.main(["--clear-store", "--store", old]) is None and not os.path.exists(old)   # old schema: still ours
        assert said[-1].startswith("deleted")
        said.clear()
        assert live.main(["--clear-store", "--store", foreign]) is None and os.path.exists(foreign)
        ours = os.path.join(tmp, "profile4", "r.json")
        live.RefStore(ours)
        assert live.main(["--clear-store", "--store", ours]) is None and not os.path.exists(ours)
        assert said[0].startswith("not deleted") and said[1].startswith("deleted")
        live.log = quiet
    finally:
        live.SITE_DIR = real_site_dir
finally:
    shutil.rmtree(tmp, ignore_errors=True)

# ---- 14. PowerShell install-folder fallback: no console window, cached negative result ----
class _FakeRun:
    def __init__(self, out):
        self.out, self.calls = out, []

    def __call__(self, args, **kw):
        self.calls.append(kw)
        return type("R", (), {"stdout": self.out})()

real_run, real_platform, real_time = live.subprocess.run, live.sys.platform, live.time.time
clock = [1000.0]
try:
    live.time.time = lambda: clock[0]
    live.sys.platform = "win32"
    fr = _FakeRun("")
    live.subprocess.run = fr
    f = live.LockfileFinder()
    assert f._from_process() is None and len(fr.calls) == 1
    assert fr.calls[0]["creationflags"] & 0x08000000, "CREATE_NO_WINDOW not passed on Windows"
    clock[0] += live.PS_THROTTLE + 1          # past the positive throttle, still inside the negative cache
    assert f._from_process() is None and len(fr.calls) == 1
    clock[0] += live.PS_NEGATIVE_TTL
    f._from_process()
    assert len(fr.calls) == 2
    live.sys.platform = "linux"
    fr2 = _FakeRun("x")
    live.subprocess.run = fr2
    assert live.LockfileFinder()._from_process() is None and not fr2.calls
finally:
    live.subprocess.run, live.sys.platform, live.time.time = real_run, real_platform, real_time


# ---- 15. /draft names the tool and its mode in every state ----
for mode, want in ((None, "live"), ("live", "live"), ("demo", "demo"), ("other", "live")):
    dd = live.Draft() if mode is None else live.Draft(mode)
    states = [json.loads(dd.json())]
    dd.mark_stale()
    states.append(json.loads(dd.json()))
    dd.set(live.make_state("ChampSelect", live=True))
    states.append(json.loads(dd.json()))
    dd.set(live.demo_state(10))
    states.append(json.loads(dd.json()))
    assert all(x["app"] == "lol-matchup" and x["mode"] == want for x in states), (mode, states)
    assert "app" not in dd.state and "mode" not in dd.state        # added on output only

print("all tests passed")
