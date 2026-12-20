"""Fetch matchup data for every champion and role; write site/data/*.json and site/img/.

Sources (public, low frequency, honest User-Agent):
  - Riot Data Dragon: patch, champion names, spells, icons (once per game version)
  - lolalytics champion pages: matchup win rates and games, win rate by game length
    (tier gold_plus, all regions; every 12 h)
  - OP.GG MCP: lane advantage, solo-kill advantage, play style, tip for each champion's
    most common opponents (cached 24 h)
  - JungleClear: full-clear times for junglers (cached 7 days)

A source that answers 403/429 or a challenge page is stopped for this run; its last
cached data is kept. Standard library only.

  python fetch.py            full run
  python fetch.py --limit 5  only the first 5 champions (for testing)
"""
import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

UA = "lol-matchup-site/0.2 (personal project; refresh every 12h; python-urllib)"
TIER = "gold_plus"
LOLA_PAUSE = 4
JC_PAUSE = 4
OPGG_PAUSE = 0.5
LANE_SHARE_MIN = 8.0       # % of a champion's games; extra lanes below this are skipped
LANE_GAMES_MIN = 3000      # estimated games in that lane
OPGG_TOP = 6               # most common opponents per champion-role that get OP.GG tags
OPGG_TTL = 24 * 3600
JC_TTL = 7 * 24 * 3600

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "site" / "data"
IMG = ROOT / "site" / "img"
CACHE = Path(__file__).resolve().parent / "cache"

ROLES = ["top", "jungle", "mid", "adc", "support"]
LOLA = {"top": "top", "jungle": "jungle", "mid": "middle", "adc": "bottom", "support": "support"}
FROM_LOLA = {v: k for k, v in LOLA.items()}


class SourceBlocked(Exception):
    pass


def now():
    return time.time()


def log(*a):
    print(*a, flush=True)


def get(url, data=None, headers=None, raw=False):
    h = {"User-Agent": UA}
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            body = r.read()
    except urllib.error.HTTPError as e:
        if e.code in (403, 429):
            raise SourceBlocked(f"HTTP {e.code} at {url}")
        raise
    if raw:
        return body
    text = body.decode("utf-8", "replace")
    if "cf-challenge" in text or "Just a moment..." in text[:3000]:
        raise SourceBlocked(f"challenge page at {url}")
    return text


def load_cache(name, default):
    f = CACHE / f"{name}.json"
    if f.exists():
        return json.loads(f.read_text(encoding="utf-8"))
    return default


def save_cache(name, obj):
    CACHE.mkdir(parents=True, exist_ok=True)
    (CACHE / f"{name}.json").write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def write_out(name, obj):
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"{name}.json").write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


# ---------- Data Dragon ----------

def strip_tags(s):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s or "")).strip()


def ddragon():
    ver = json.loads(get("https://ddragon.leagueoflegends.com/api/versions.json"))[0]
    cached = load_cache("ddragon", {})
    if cached.get("version") == ver:
        return cached
    base = f"https://ddragon.leagueoflegends.com/cdn/{ver}"
    full = json.loads(get(f"{base}/data/en_US/championFull.json"))["data"]
    zh = json.loads(get(f"{base}/data/zh_CN/champion.json"))["data"]
    champs = {}
    for cid, c in full.items():
        champs[cid] = {
            "key": c["key"],
            "name": c["name"],
            "zh": zh.get(cid, {}).get("title", ""),  # zh_CN puts the champion's name in "title"
            "tags": c["tags"],
            "passive": c["passive"]["name"],
            "spells": [{"slot": slot, "name": s["name"], "cd": s["cooldown"], "range": s["range"],
                        "cost": s["cost"], "costType": strip_tags(s.get("costType", ""))}
                       for slot, s in zip("QWER", c["spells"])],
        }
    IMG.mkdir(parents=True, exist_ok=True)
    for cid in champs:
        f = IMG / f"{cid}.png"
        if not f.exists():
            f.write_bytes(get(f"{base}/img/champion/{cid}.png", raw=True))
    out = {"version": ver, "champs": champs}
    save_cache("ddragon", out)
    return out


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


def lola_record(d, key_to_id):
    h = d["header"]
    lane = h["lane"]
    t = d.get("sidebar", {}).get("time") or {}
    games, wins = t.get("time", {}), t.get("timeWin", {})
    enemy = []
    for r in d["enemy"][lane]:
        row = dict(zip(d["enemy_h"], r))
        cid = key_to_id.get(str(row["id"]))
        if cid and row.get("n"):
            enemy.append([cid, row["wr"], row["n"]])
    return FROM_LOLA[lane], {
        "patch": h["patch"], "wr": h["wr"], "avgWr": h["avgWr"], "n": h["n"],
        "pr": h["pr"], "tier": h["tier"], "rank": h["rank"], "rankTotal": h.get("rankTotal"),
        "time": [[games.get(str(i), 0), wins.get(str(i), 0)] for i in range(1, 8)],
        "enemy": enemy,
    }, d["nav"]["lanes"]


# ---------- OP.GG MCP ----------

def opgg_name(display):
    s = display.replace("&", " ").replace("'", "").replace(".", "")
    return "_".join(s.upper().split())


def opgg_matchup(role, me, vs, names):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "name": "lol_get_lane_matchup_guide",
        "arguments": {"my_champion": opgg_name(names[me]), "opponent_champion": opgg_name(names[vs]),
                      "position": role, "client_app": "lol-matchup-site/0.2"}}}).encode()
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
    url = f"https://www.jungleclear.lol/en/champion/{lola_slug(cid)}"
    try:
        s = get(url)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return []
        raise
    chunks = re.findall(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)', s, re.S)
    txt = "".join(json.loads('"' + c + '"') for c in chunks)
    k = txt.find('"clears":[')
    if k < 0:
        return []
    st = k + len('"clears":')
    depth = 0
    for n, ch in enumerate(txt[st:], st):
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                arr = json.loads(txt[st:n + 1])
                break
    out = [[c.get("time"), c.get("seconds"), c.get("smites"), c.get("patch"), c.get("player"),
            (c.get("steps") or [{}])[0].get("label"), c.get("videoUrl")] for c in arr]
    return sorted(out, key=lambda c: c[1] or 9999)


# ---------- main ----------

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()
    started = now()
    errors = []

    dd = ddragon()
    champs = dd["champs"]
    log("Data Dragon", dd["version"], len(champs), "champions")
    key_to_id = {c["key"]: cid for cid, c in champs.items()}
    names = {cid: c["name"] for cid, c in champs.items()}
    ids = sorted(champs)
    if args.limit:
        ids = ids[:args.limit]

    # lolalytics: one record per (champion, role)
    lola = load_cache("lolalytics", {})  # "role|cid" -> record (kept if a later run is blocked)
    fresh = {}
    blocked = False
    for i, cid in enumerate(ids, 1):
        if blocked:
            break
        try:
            d = lola_page(cid)
            role, rec, lanes = lola_record(d, key_to_id)
            fresh[f"{role}|{cid}"] = rec
            total = rec["n"] / max(lanes.get(LOLA[role], 100), 0.1) * 100
            extra = [ln for ln, share in lanes.items()
                     if ln != LOLA[role] and share >= LANE_SHARE_MIN and total * share / 100 >= LANE_GAMES_MIN]
            time.sleep(LOLA_PAUSE)
            for ln in extra:
                d = lola_page(cid, ln)
                r2, rec2, _ = lola_record(d, key_to_id)
                fresh[f"{r2}|{cid}"] = rec2
                time.sleep(LOLA_PAUSE)
            log(f"lolalytics {i}/{len(ids)} {cid}: {role}" + (f" + {', '.join(FROM_LOLA[x] for x in extra)}" if extra else ""))
        except SourceBlocked as e:
            blocked = True
            errors.append(f"lolalytics stopped: {e}")
            log("STOP", e)
        except Exception as e:
            errors.append(f"lolalytics {cid}: {type(e).__name__}: {e}")
            log("error", cid, e)
            time.sleep(LOLA_PAUSE)
    if not blocked:
        lola = {k: v for k, v in lola.items() if k.split("|")[1] not in ids}  # drop stale roles of refetched champs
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
            errors.append(f"opgg {role} {me} vs {vs}: {e}")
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
            jc[cid] = {"t": now(), "v": jungleclear(cid)}
            log("jungleclear", cid, len(jc[cid]["v"]))
        except SourceBlocked as e:
            errors.append(f"jungleclear stopped: {e}")
            log("STOP", e)
            break
        except Exception as e:
            errors.append(f"jungleclear {cid}: {e}")
        time.sleep(JC_PAUSE)
    save_cache("jungleclear", jc)

    # ---------- write site data ----------
    patch = next((r["patch"] for r in lola.values()), dd["version"])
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
        role_files[role][cid] = {k: rec[k] for k in ("wr", "avgWr", "n", "pr", "tier", "rank", "rankTotal", "time", "enemy")}
        role_files[role][cid]["opgg"] = tags
    for r in ROLES:
        roles_index[r].sort(key=lambda x: -x[2])
        write_out(f"role-{r}", role_files[r])
    write_out("champs", {cid: {"name": c["name"], "zh": c["zh"], "tags": c["tags"], "passive": c["passive"],
                               "spells": c["spells"]} for cid, c in champs.items()})
    write_out("jungle", {cid: v["v"] for cid, v in jc.items() if v.get("v")})
    write_out("index", {
        "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "patch": patch, "ddragon": dd["version"], "tier": TIER, "region": "all",
        "opggTop": OPGG_TOP,
        "roles": roles_index,
        "names": {cid: [c["name"], c["zh"]] for cid, c in champs.items()},
        "errors": errors[:50], "errorCount": len(errors),
    })
    log(f"done in {int(now() - started)}s; champion-roles {len(lola)}; opgg tags {len(opgg)}; errors {len(errors)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
