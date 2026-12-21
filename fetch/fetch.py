"""Fetch matchup data for every champion and role; write site/data/*.json and site/img/.

Sources (public, low frequency, honest User-Agent):
  - Riot Data Dragon: patch, champion names, spells, icons (once per game version); the
    spell tooltips' own markup gives each ability's crowd control, damage types, shield,
    heal, stealth and move-speed tags
  - CommunityDragon (raw.communitydragon.org, game data extracted from the live client every
    patch): whether each ability is aimed at a unit or is a skillshot, and whether it is a dash or teleport. One small file per
    champion, fetched once per patch with a pause between requests; only the result is cached
  - lolalytics champion pages: matchup win rates and games, win rate by game length
    (tier gold_plus, all regions; every 12 h); also the champion's win rate against the
    enemies in the other four lanes; the win rate with each teammate from
    the "Synergy" tab (a1.lolalytics.com/mega build-team, one request per champion and role, cached in
    cache/lolateam.json). Both pages of every pair, opponents and teammates, are averaged into
    site/data/draft.json for the draft view, see draft_pairs; nav.lanes, the share of each
    champion's games in each of the five lanes, goes to index.json as "laneShare"
    {cid: {role: percent}} (2 decimals, as lolalytics gives it, not renormalised; a role that is
    missing or unreadable is absent, which is not the same as 0; cached in cache/laneshare.json)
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
OPGG_MAX_NET_FAILS = 5     # timeouts / connection errors in a row: OP.GG is down, stop asking this run
OPGG_MAX_FAILS = 40        # failures of any kind in a row (a champion it does not know fails 6 times per role)
JC_MAX_FAILS = 5
DD_PAUSE = 0.2
LANE_SHARE_MIN = 8.0       # % of a champion's games; extra lanes below this are skipped
LANE_GAMES_MIN = 3000      # estimated games in that lane
OPGG_TOP = 6               # most common opponents per champion-role that get OP.GG tags
OPGG_TTL = 24 * 3600
JC_TTL = 7 * 24 * 3600
CD_BASE = "https://raw.communitydragon.org/latest"
CD_PAUSE = 2
CD_MAX_FAILS = 5           # consecutive CommunityDragon failures before giving up this run
CROSS_MIN_GAMES = 100      # cross-lane and teammate rows under this many games are dropped to bound the file size
MIN_PER_ROLE = 20          # full run: each role needs at least this many champions
DD_SCHEMA = 14             # bump when the stored Data Dragon fields change
ITEM_TOP = 5               # options kept per item slot
STALE_SHARE = 0.1          # "updated" is the time that all but this share of the matchup records reach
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


# Riot marks the effects in a spell tooltip as <status>Stunning</status>, <magicDamage>...,
# <shield>, <healing>, <speed>, <keywordStealth>. Status wording varies by champion, so the words
# are matched on their stems and normalised to the kinds the page has labels for.
STATUS_KINDS = [
    (r"\bstun", "stun"), (r"\bpull|\bdrag", "pull"), (r"\broot|\bsnare", "root"),
    (r"\bcharm", "charm"), (r"\bfear|\bflee|\bterrif", "fear"), (r"\btaunt", "taunt"),
    (r"\bsuppress", "suppress"), (r"\bsleep|\basleep|\bdrowsy", "sleep"), (r"\bsilenc", "silence"),
    (r"\bpolymorph", "polymorph"), (r"\bslow", "slow"), (r"\bblind", "blind"), (r"\bground", "ground"),
    (r"\bdisarm", "disarm"), (r"\bcrippl", "cripple"), (r"\bnearsight", "nearsight"),
    (r"\bberserk", "berserk"),  # Renata R: not in the page's label table, shown as the raw word
]
# Tooltips also use <status> for words that are not an effect on the enemy: "Disabling" and
# "Immobilizing" only appear in cleanse / immunity / reaction sentences (Alistar R, Morgana E,
# Milio R, Olaf R, Udyr E, Fiora W, Yuumi W, Volibear Q ...), so treating them as root would
# be wrong; "Up" / "Back" are the second half of "Knocking them <status>Up</status>".
STATUS_IGNORE = re.compile(r"(?:disabling|immobiliz\w*|up|back|away)")
_UNKNOWN_STATUS = set()
DMG_TAGS = {"physicalDamage": "physical", "magicDamage": "magic", "trueDamage": "true"}
FLAG_TAGS = {"shield": "sh", "healing": "hl", "speed": "sp"}  # stealth is checked on the tag's text, see dd_tags
# <keywordStealth> also wraps "True Sight" (the reveal effect), so only these words count as stealth.
STEALTH_WORD = re.compile(r"invisib|camouflag|stealth", re.I)
# ...and not when the sentence is about revealing stealthed enemies (Diana Q, Xin Zhao W).
STEALTH_NOT = re.compile(r"reveal|unless|not stealth", re.I)
# Heuristic for "moves the caster": the tooltip says dash / blink / leap / jump / teleport. It
# skips "enemies dash" style wording but can still over-report; it reads wording only. Spells only
# (a passive that "dashes" is not an ability to plan around). CommunityDragon's own spell tags add
# the dashes whose tooltip never uses those words.
MOVE_WORDS = re.compile(r"\b(?:dash(?:es|ing)?|blinks?|leaps?|jumps?|teleports?)\b", re.I)
MOVE_NOT_CASTER = re.compile(r"\b(?:enemies|enemy|targets?|champions?|them|minions?)\s+(?:\w+\s+)?$", re.I)
# A <status> word is not an effect on an enemy when a removal / immunity phrase governs it (the
# phrase must take the word as its object, e.g. "removes all <status>Slowing</status> effects", "immunity
# to <status>Slows</status>", "cannot be <status>Slowed</status>") or when it is about the caster itself
# (Blitzcrank W slows himself afterwards, Vi Q slows herself while charging). Merely sharing a clause
# with "resistance" or "Unstoppable" does not count. Conservative: when unsure, keep the tag.
REMOVAL_VERB = re.compile(r"(?:remov\w*|cleans\w*|purif\w*|immune to|immunity (?:to|from)|resist\w* (?:to|against)|"
                          r"break\w* free (?:of|from)|(?:cannot|can't) be|unaffected by|reduc\w*(?: the)? duration of)\s*$", re.I)
# words that may sit between such a phrase and the status word: "removes all existing Slows and Stuns"
REMOVAL_FILLER = {"all", "any", "existing", "the", "and", "or", "effects", "effect", "his", "her", "its", "their",
                  "crowd", "control", "negative", "hard", "a", "an", "this", "that", "these", "those"}
REMOVAL_AFTER = re.compile(r"\s*(?:immunity|resistance|immune)\b", re.I)  # "<status>Slow</status> immunity"
# A reflexive right after the effect word ("Slowing herself"); "Pulling enemies towards herself" and
# "Knocks Up enemies where he lands" (after "launches himself") are effects on enemies and stay.
SELF_CUE = re.compile(r"\s*(?:himself|herself|itself|themself|themselves)\b", re.I)
CLAUSE_END = re.compile(r"[.,;:]\s|<br\s*/?>")
_STATUS_STEM = re.compile("|".join(p for p, _ in STATUS_KINDS) + r"|\bdisabl|\bimmobil|\bknock|\bups?\b", re.I)
SENTENCE_END = re.compile(r"[.;:]\s|<br\s*/?>")
# Passive descriptions are plain text with no <status> tags, so hard crowd control is read from
# the wording. This is a heuristic (no slows, no pushes) and deliberately narrow: an active verb whose
# object is an enemy ("stuns enemies", "will root its target", "roots them"), or "the target is
# stunned" outside a "whenever / when / if" sentence. Not "Grasping Roots" (Zyra), "stunning or
# displacing" (Alistar), "a stunned enemy" (Sejuani), "Immobilizing effects help stack Plasma" (Kai'Sa,
# Lucian, Neeko, Samira) or "Whenever an enemy is stunned by an ally ..." (reactions).
_OBJ = r"(?:(?:the|its|his|her|their|an?|all|nearby|those)\s+)*(?:enem\w+|targets?|champions?|them|it)\b"
PASSIVE_CC = [
    (rf"\b(?:stuns?|stunning)\s+{_OBJ}", "stun"), (rf"\b(?:roots?|rooting)\s+{_OBJ}", "root"),
    (rf"\bknock(?:s|ing)?\s+(?:{_OBJ}\s+)?up\b(?!\s+to\b)", "knockup"),
    (rf"\bknock(?:s|ing)?\s+(?:{_OBJ}\s+)?(?:back|away)\b", "knockback"),
    (rf"\b(?:charms?|charming)\s+{_OBJ}", "charm"), (rf"\b(?:fears?|fearing)\s+{_OBJ}", "fear"),
    (rf"\b(?:taunts?|taunting)\s+{_OBJ}", "taunt"), (rf"\bput(?:s|ting)\s+{_OBJ}\s+to sleep\b", "sleep"),
    (rf"\b(?:silences?|silencing)\s+{_OBJ}", "silence"), (rf"\b(?:suppress(?:es)?|suppressing)\s+{_OBJ}", "suppress"),
    (rf"\b(?:polymorphs?|polymorphing)\s+{_OBJ}", "polymorph"),
]
_PASSIVE_VOICE = [(r"\b(?:the|that) (?:target|enemy|champion) (?:is|becomes) stunned\b", "stun"),
                  (r"\b(?:the|that) (?:target|enemy|champion) (?:is|becomes) rooted\b", "root"),
                  (r"\b(?:the|that) (?:target|enemy|champion) (?:is|becomes) charmed\b", "charm"),
                  (r"\b(?:the|that) (?:target|enemy|champion) (?:is|becomes) feared\b", "fear")]
_REACTION = re.compile(r"\b(?:whenever|when|if|while|as|after)\b", re.I)
T_ORDER = ("cc", "dmg", "tg", "mv", "sh", "hl", "st", "sp")


def knock_direction(words):
    """The direction word in a short run of words: "up" (not "up to 400 units"), "back" / "away",
    or "" when there is none. "Knocks enemies back up to 400 units" is a knock-back."""
    for n, x in enumerate(words):
        if x in ("back", "away"):
            return "back"
        if x in ("up", "upward") and words[n + 1:n + 2] != ["to"]:
            return "up"
    return ""


def status_kind(word, after=""):
    """One <status> phrase -> a kind from the page's table, None for a word that is not an
    effect, or the lowercased word itself when unknown (logged once per run, never dropped).
    `after` is the plain text that follows the tag: Riot often splits "Knocking them <status>Up</status>"
    (or writes "<status>Knocks them Up</status>"), so the direction of a knock is read from the
    words inside the phrase first and then from the next few words."""
    w = re.sub(r"\{\{.*?\}\}", " ", word.lower())  # "{{ slow_amount*100 }}%" is a number, not a word
    w = " ".join(re.sub(r"[^a-z ]+", " ", w).split())
    if not w or STATUS_IGNORE.fullmatch(w):
        return None
    if re.search(r"\bairborne\b", w):
        return "knockup"
    if re.search(r"\bpush", w):
        return "knockback"
    if re.search(r"\bknock", w):
        d = knock_direction(w.split())
        if d == "up":
            return "knockup"
        if d == "back":
            return "knockback"
        d = knock_direction(after.split()[:6])
        if w == "knocked":  # "enemies are Knocked through them" describes someone else's effect: only with a direction
            return {"up": "knockup", "back": "knockback"}.get(d)
        # a bare "Knocks" / "Knocking": "them Up" -> knockup; "enemies in the chosen direction" -> knockback
        return "knockup" if d == "up" else "knockback"
    for pat, kind in STATUS_KINDS:
        if re.search(pat, w):
            return kind
    if w not in _UNKNOWN_STATUS:
        _UNKNOWN_STATUS.add(w)
        log("unknown status word, kept as-is:", repr(w))
    return w


def self_names(name):
    """The champion's name as the tooltips write it: the full name plus its first and last word
    ("Nunu & Willump" is "Nunu" in the text)."""
    words = [w for w in re.split(r"[\s&]+", name or "") if len(w) >= 3]
    return sorted({name, *words} - {""}, key=len, reverse=True)


def clause_bounds(text, start, end):
    """Bounds of the clause around text[start:end]: from the previous comma / full stop / <br>
    to the next one."""
    cs = 0
    for m in CLAUSE_END.finditer(text, 0, start):
        cs = m.end()
    m = CLAUSE_END.search(text, end)
    return cs, (m.start() if m else len(text))


def not_on_enemy(text, start, end, names):
    """Why the effect at text[start:end] does not land on an enemy (a short reason), else ''.
    A removal / immunity phrase that takes the word as its object, a reflexive right after it, or
    the champion's own name right before ("Blitzcrank is Slowed") or right after ("Slowing Vi")."""
    cs, ce = clause_bounds(text, start, end)
    before = re.sub(r"\{\{.*?\}\}", " ", strip_tags(text[cs:start]))
    after = re.sub(r"\{\{.*?\}\}", " ", strip_tags(text[end:ce]))
    # the removal phrase may be a whole list over commas ("Removes all Slows, Roots and Stuns"), so the
    # walk back starts at the sentence start; it still stops at the first word that is not filler
    ss = 0
    for m in SENTENCE_END.finditer(text, 0, start):
        ss = m.end()
    words = re.findall(r"[\w']+", re.sub(r"\{\{.*?\}\}", " ", strip_tags(text[ss:start])))
    k = len(words)
    while k and (words[k - 1].lower() in REMOVAL_FILLER or _STATUS_STEM.search(words[k - 1])):
        k -= 1
    m = REMOVAL_VERB.search(" ".join(words[:k]))
    if m:
        return "removal/immunity: " + m.group(0).strip()
    m = REMOVAL_AFTER.match(after)
    if m:
        return "removal/immunity: " + m.group(0).strip()
    m = SELF_CUE.match(after)
    if m:
        return "self: " + m.group(0).strip()
    if names:
        alt = "|".join(re.escape(n) for n in names)
        # "Blitzcrank is Slowed" with the name as the clause's subject; "Enemies close to Sion are Stunned" is not
        if re.match(rf"\s*(?:(?:and|then|but)\s+)?(?:{alt})\s+(?:is|are|becomes?|gets?)\s*$", before, re.I):
            return "self: champion name before the effect"
        if re.match(rf"\s*(?:{alt})\b", after, re.I):
            return "self: champion name after the effect"
    return ""


# One clause with both a removal / immunity cue and two or more status words ("Removes all Slows and
# Stuns nearby enemies" would be ambiguous: the first word is removed, the second applied). The
# rule above only looks at what governs each word, so such a clause is not resolved; it is logged
# once per run so a tooltip of this shape gets noticed. Today's tooltips: 3 clauses (Milio R,
# Olaf R, Udyr E), all cleanse / immunity sentences whose words are ignored correctly.
REMOVAL_ANY = re.compile(r"remov\w*|cleans\w*|purif\w*|immun\w*|cannot be|can't be|unaffected by|"
                         r"resist\w* (?:to|against)|reduc\w*(?: the)? duration of|break\w* free", re.I)
_AMBIGUOUS_LOGGED = set()


def ambiguous_removal_clauses(text):
    """Sentences of a tooltip that have a removal / immunity cue and at least two status words."""
    text = text or ""
    per_clause = {}
    for m in re.finditer(r"<status>(.*?)</status>", text, re.S):
        ss = max([0] + [x.end() for x in SENTENCE_END.finditer(text, 0, m.start())])
        se = SENTENCE_END.search(text, m.end())
        per_clause.setdefault((ss, se.start() if se else len(text)), []).append(m.group(1))
    return [strip_tags(text[cs:ce]) for (cs, ce), words in per_clause.items()
            if len(words) >= 2 and REMOVAL_ANY.search(re.sub(r"\{\{.*?\}\}", " ", strip_tags(text[cs:ce])))]


def dd_tags(text, name="", passive=False, audit=None, label=""):
    """Ability tags from one Data Dragon tooltip: {"cc": [...], "dmg": [...], "sh": True, ...},
    only the keys that apply. cc and dmg keep the order of first appearance. `passive` adds the
    wording heuristic for passive descriptions. `audit`, when a list, collects what was ignored
    or inferred as (kind, why, sentence) for review."""
    text = text or ""
    names = self_names(name)
    t, cc, dmg = {}, [], []
    if label and label not in _AMBIGUOUS_LOGGED and ambiguous_removal_clauses(text):
        _AMBIGUOUS_LOGGED.add(label)
        log("ambiguous removal clause:", label)

    def note(kind, why, s, e):
        if audit is not None:
            cs, ce = clause_bounds(text, s, e)
            audit.append((kind, why, " ".join(strip_tags(text[cs:ce]).split())))

    groups = []  # <status>Knocked</status> <status>Up</status> is one phrase
    for m in re.finditer(r"<status>(.*?)</status>", text, re.S):
        if groups and not text[groups[-1][1]:m.start()].strip():
            groups[-1] = (groups[-1][0], m.end(), groups[-1][2] + " " + m.group(1))
        else:
            groups.append((m.start(), m.end(), m.group(1)))
    for gs, ge, phrase in groups:
        ce = clause_bounds(text, gs, ge)[1]  # the direction word must be in the same clause
        after = " ".join(re.sub(r"<[^>]+>", " ", text[ge:ce]).lower().split())
        kind = status_kind(phrase, re.sub(r"[^a-z ]+", "", after))
        if not kind:
            continue
        why = not_on_enemy(text, gs, ge, names)
        if not why and passive:  # "If the enemy is <status>Knocked Up</status>" (Samira) is a reaction, not an effect she applies
            cs, ce = clause_bounds(text, gs, ge)
            if _REACTION.search(strip_tags(text[cs:gs])):
                why = "reaction wording"
        if why:
            note(kind, why, gs, ge)
        elif kind not in cc:
            cc.append(kind)
    if passive:
        plain = re.sub(r"<br\s*/?>", ". ", text)
        for pat, kind in PASSIVE_CC + _PASSIVE_VOICE:
            for m in re.finditer(pat, plain, re.I):
                cs, ce = clause_bounds(plain, m.start(), m.end())
                # a capital letter only counts at the start of a clause ("Stuns the target ..."); in the
                # middle it is a name ("Grasping Roots", Zyra)
                if plain[m.start()].isupper() and plain[cs:m.start()].strip():
                    continue
                why = not_on_enemy(plain, m.start(), m.end(), names)
                if not why:
                    r = _REACTION.search(plain[cs:m.start()])
                    # "Whenever an ally stuns an enemy, she ...": a reaction unless the champion is the subject
                    if r and ((pat, kind) in _PASSIVE_VOICE
                              or not any(re.search(rf"\b{re.escape(n)}\b", plain[cs + r.end():m.start()], re.I) for n in names)):
                        why = "reaction wording"
                if audit is not None:
                    cs, ce = clause_bounds(plain, m.start(), m.end())
                    audit.append((kind, why or "passive wording", " ".join(strip_tags(plain[cs:ce]).split())))
                if not why and kind not in cc:
                    cc.append(kind)
    for m in re.finditer(r"<(\w+)[^>]*>", text):
        d = DMG_TAGS.get(m.group(1))
        if d and d not in dmg:
            dmg.append(d)
        f = FLAG_TAGS.get(m.group(1))
        if f:
            t[f] = True
    for m in re.finditer(r"<keywordStealth>(.*?)</keywordStealth>", text, re.S):
        cs, ce = clause_bounds(text, m.start(), m.end())
        if STEALTH_WORD.search(m.group(1)) and not STEALTH_NOT.search(strip_tags(text[cs:ce])):
            t["st"] = True
        else:
            note("st", "not stealth: " + m.group(1).strip(), m.start(), m.end())
    if not passive:
        plain = re.sub(r"\{\{.*?\}\}", " ", strip_tags(text))
        for m in MOVE_WORDS.finditer(plain):
            if not MOVE_NOT_CASTER.search(plain[max(0, m.start() - 30):m.start()]):
                t["mv"] = True
                break
    if cc:
        t["cc"] = cc
    if dmg:
        t["dmg"] = dmg
    return {k: t[k] for k in T_ORDER if k in t}


def merge_tags(*parts):
    """Combine tag dicts (Data Dragon's and CommunityDragon's) in the page's key order; None if all are empty."""
    t = {}
    for p in parts:
        if isinstance(p, dict):  # an optional source may hand back anything
            t.update(p)
    t = {k: t[k] for k in T_ORDER if t.get(k)}
    return t or None


# Crowd control that Riot's tooltip does not mark (a second form, a weapon, plain words without the
# <status> markup) or marks although champions are not affected. (champion, slot) -> (add, drop).
# Each entry was checked against the ability's page on the League wiki on 2026-12-21 (patch 16.24).
# Not here on purpose: walls that only nudge a champion aside (Anivia W, Jarvan IV R, Yorick W, Irelia R).
CC_FIX = {
    ("RekSai", "W"): (("knockup",), ()),        # Unburrow
    ("Mordekaiser", "E"): (("pull",), ()),
    ("Aphelios", "Q"): (("root",), ()),         # with Gravitum
    ("Gnar", "W"): (("stun",), ()),             # Mega Gnar
    ("TahmKench", "R"): (("suppress",), ()),    # Devour on an enemy
    ("Bard", "R"): (("stun",), ()),             # stasis on enemy champions
    ("Taliyah", "R"): (("knockback",), ()),
    ("Poppy", "W"): (("knockup",), ()),         # on enemies that dash into the field
    ("Aatrox", "R"): ((), ("fear",)),           # minions and monsters only
    ("Quinn", "Q"): ((), ("disarm",)),          # non-champions only
}


def fix_cc(cid, slot, t):
    """The merged tags of one ability with CC_FIX applied; None when nothing is left."""
    if (cid, slot) not in CC_FIX:
        return t
    add, drop = CC_FIX[(cid, slot)]
    old = [k for k in (t or {}).get("cc", []) if k not in drop]
    cc = [k for k in add if k not in old] + old
    return merge_tags({k: v for k, v in (t or {}).items() if k != "cc"}, {"cc": cc} if cc else {})


# Floors for the tags read from tooltips. Today (16.24.1): 692 of 692 spells have a tooltip, 173 of
# 173 passives a description; spells with cc 313, damage 565, shield 59, heal 84, move speed 106,
# stealth 15. A renamed field or markup would make a whole class of tags come out empty and look like
# a valid, smaller result, so below the floors (about half of today's counts; for the text fields
# tight enough that losing 40 tooltips fails) the cached copy is kept instead.
DD_FLOOR_TOOLTIPS = 650
DD_FLOOR_PASSIVES = 160
DD_FLOORS = {"cc": 150, "dmg": 300, "sh": 30, "hl": 40, "sp": 50, "st": 7}


def dd_check_tags(champs, full):
    """Raise if the tooltip fields or their markup look gone."""
    tips = sum(1 for c in full.values() for sp in c["spells"] if isinstance(sp.get("tooltip"), str) and sp["tooltip"])
    desc = sum(1 for c in full.values() if isinstance(c["passive"].get("description"), str) and c["passive"]["description"])
    got = {k: sum(1 for c in champs.values() for sp in c["spells"] if sp["t"].get(k)) for k in DD_FLOORS}
    low = {k: n for k, n in got.items() if n < DD_FLOORS[k]}
    if tips < DD_FLOOR_TOOLTIPS or desc < DD_FLOOR_PASSIVES or low:
        raise ValueError(f"tooltip data looks changed: {tips} tooltips (floor {DD_FLOOR_TOOLTIPS}), {desc} passive texts "
                         f"(floor {DD_FLOOR_PASSIVES}), spells per tag below floor: {low or 'none'}")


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
                "passiveT": dd_tags(c["passive"].get("description"), c["name"], passive=True),
                "spells": [{"slot": slot, "name": sp["name"], "cd": sp["cooldown"], "range": sp["range"],
                            "cost": sp["cost"], "costType": strip_tags(sp.get("costType", "")),
                            "img": (sp.get("image") or {}).get("full"), "t": dd_tags(sp.get("tooltip"), c["name"], label=f"{c['name']} {slot}")}
                           for slot, sp in zip("QWER", c["spells"])],
            }
        items = {iid: {"name": it.get("name", ""), "zh": (items_zh.get(iid) or {}).get("name", "")}
                 for iid, it in items_en.items() if isinstance(it, dict)}
        if len(champs) < 150 or len(items) < 100:
            raise ValueError(f"suspiciously small Data Dragon data: {len(champs)} champions, {len(items)} items")
        dd_check_tags(champs, full)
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


# ---------- CommunityDragon ----------

# mTargetingTypeData.__type -> how the ability is aimed: unit (point-and-click on a target),
# skill (aimed at a direction or a place, no target needed), either (a unit or a place), auto
# (no aiming). Assumption: a missing field means the engine default, a targeted unit. That held
# for all 104 abilities without the field at the time of writing (each is unit-targeted on the
# wiki), but nothing guarantees it, so re-check it when the game data format changes.
CD_TG = {"Target": "unit", "TargetOrLocation": "either", "Self": "auto", "SelfAoe": "auto",
         **{k: "skill" for k in ("Direction", "Cone", "DragDirection", "Location", "LocationClamped",
                                 "Area", "AreaClamped", "WallDetection", "TerrainLocation", "TerrainType")}}
_UNKNOWN_TARGETING = set()
CD_SCHEMA = 5              # bump when the stored CommunityDragon result changes
# What a run fetched is only kept when it looks like today's data (16.24: 104 of 692 abilities have no
# targeting field, none has a type outside CD_TG, 67 carry a dash / teleport tag). A systematic rename
# in the game data would turn everything into "unit", drop every tag or erase `mv`, and that must not
# replace good data. Checked when a run fetched at least CD_CHECK_MIN champions.
CD_CHECK_MIN = 50
CD_MISSING_SHARE = (0.05, 0.30)
CD_UNKNOWN_MAX = 0.03
CD_MOVE_SHARE_MIN = 0.04   # today 67 / 692 = 9.7%
CD_RETRY = 24 * 3600       # after an implausible run, skip the source for this long
CD_MIN_ALIASES = 150
# What every one of today's 692 abilities has in its mSpell (an emptied or stripped object must fail):
# these keys, and at least 8 keys in all (the smallest today has 13).
CD_SPELL_KEYS = {"mImgIconName", "mClientData", "__type"}
CD_SPELL_MIN_KEYS = 8
# movement tags set on the spell itself (precise but incomplete: 63 of 162 dashes the wiki lists)
CD_MOVE_TAGS = {"Trait_PlayerSelectedDashDirection", "PositiveEffect_Teleport"}


def cd_targeting(ms):
    """One CommunityDragon `mSpell` object -> unit / skill / either / auto, or None for a type
    that is not in CD_TG (logged once per run)."""
    tdata = ms.get("mTargetingTypeData")
    if tdata is None:
        return "unit"
    kind = tdata.get("__type") if isinstance(tdata, dict) else None
    if kind not in CD_TG and kind not in _UNKNOWN_TARGETING:
        _UNKNOWN_TARGETING.add(kind)
        log("unknown targeting type, no tg:", repr(kind))
    return CD_TG.get(kind)


def cd_parse(text):
    """One champion's .bin.json -> {"t": {"Q": {"tg": ..., "mv": True}, ... all four slots}, "m": abilities
    without a targeting field, "u": abilities with a type not in CD_TG}. Strict about shapes:
    anything unexpected, or nothing usable at all, raises so the caller keeps the cached entry."""
    d = json.loads(text)
    if not isinstance(d, dict):
        raise ValueError("not an object")
    roots = [v for k, v in d.items() if k.endswith("/CharacterRecords/Root") and isinstance(v, dict)]
    if len(roots) != 1 or not isinstance(roots[0].get("spells"), list) or len(set(map(str, roots[0]["spells"]))) != 4 \
            or not all(isinstance(x, str) for x in roots[0]["spells"]):
        raise ValueError("no character record with four distinct spells")
    out, missing, unknown = {}, 0, 0
    for slot, path in zip("QWER", roots[0]["spells"]):
        ms = (d.get(path) or {}).get("mSpell") if isinstance(d.get(path), dict) else None  # a form-changing ability: the first listed spell is the base cast
        if not isinstance(ms, dict) or len(ms) < CD_SPELL_MIN_KEYS or not CD_SPELL_KEYS <= set(ms):
            raise ValueError(f"{slot}: mSpell at {path!r} is missing or has no real content")
        tags = ms.get("mSpellTags", [])
        if not isinstance(tags, list) or not all(isinstance(x, str) for x in tags):
            raise ValueError(f"{slot}: mSpellTags is not a list of strings")
        if "mTargetingTypeData" not in ms:
            missing += 1
        else:
            tdata = ms["mTargetingTypeData"]
            if not isinstance(tdata, dict) or not isinstance(tdata.get("__type"), str):
                raise ValueError(f"{slot}: mTargetingTypeData has no __type")
            unknown += tdata["__type"] not in CD_TG
        t = {}
        tg = cd_targeting(ms)
        if tg:
            t["tg"] = tg
        if CD_MOVE_TAGS & set(tags):
            t["mv"] = True
        out[slot] = t  # all four slots, possibly {}: a slot without a known tag is not a missing slot
    if not any(out.values()):
        raise ValueError("nothing usable in this file")
    return {"t": out, "m": missing, "u": unknown}


def cd_plausible(entries):
    """'' when entries (what one run fetched) look like today's data, else the reason they do not."""
    entries = list(entries)
    n = 4 * len(entries)
    if not n:
        return "no entries"
    missing = sum(e["m"] for e in entries) / n
    unknown = sum(e["u"] for e in entries) / n
    moves = sum(1 for e in entries for t in e["t"].values() if t.get("mv")) / n
    if not CD_MISSING_SHARE[0] <= missing <= CD_MISSING_SHARE[1]:
        return f"{missing:.0%} of abilities without a targeting field (expected {CD_MISSING_SHARE[0]:.0%} to {CD_MISSING_SHARE[1]:.0%})"
    if unknown > CD_UNKNOWN_MAX:
        return f"{unknown:.0%} of abilities with an unknown targeting type (expected at most {CD_UNKNOWN_MAX:.0%})"
    if moves < CD_MOVE_SHARE_MIN:
        return f"{moves:.1%} of abilities with a dash / teleport tag (expected at least {CD_MOVE_SHARE_MIN:.0%})"
    return ""


def cd_version():
    """Current patch as major.minor, e.g. "16.24". The full version string also carries a build
    number that changes on hotfixes; targeting does not, so it is not part of the cache key."""
    v = json.loads(get(f"{CD_BASE}/content-metadata.json")).get("version")
    m = re.match(r"(\d+\.\d+)\.", v if isinstance(v, str) else "")
    if not m:
        raise ValueError(f"odd CommunityDragon version {v!r}")
    return m.group(1)


def cd_aliases():
    """Data Dragon champion key -> CommunityDragon's folder name (lowercase alias)."""
    rows = json.loads(get(f"{CD_BASE}/plugins/rcp-be-lol-game-data/global/default/v1/champion-summary.json"))
    if not isinstance(rows, list):
        raise ValueError("champion-summary is not a list")
    out = {str(r["id"]): r["alias"].lower() for r in rows if isinstance(r, dict) and type(r.get("id")) is int
           and r["id"] > 0 and isinstance(r.get("alias"), str) and re.fullmatch(r"[A-Za-z0-9]+", r["alias"])}
    if len(out) < CD_MIN_ALIASES:
        raise ValueError(f"only {len(out)} usable entries in champion-summary")
    return out


CD_TG_VALUES = {"unit", "skill", "either", "auto"}


def _cd_empty():
    return {"schema": CD_SCHEMA, "c": {}, "retry_after": 0, "failed": {}}


def _cd_entry_ok(e):
    """One cached champion: its patch, counts consistent with four abilities, and all four slots
    present, each a {tg, mv} map of known keys and value types (a slot may be empty)."""
    if not isinstance(e, dict) or not (isinstance(e.get("patch"), str) and re.fullmatch(r"\d+\.\d+", e["patch"])):
        return False
    m, u = e.get("m"), e.get("u")
    if type(m) is not int or type(u) is not int or not (0 <= m <= 4 and 0 <= u <= 4 and m + u <= 4):
        return False
    t = e.get("t")
    if not isinstance(t, dict) or set(t) != {"Q", "W", "E", "R"} or not any(t.values()):
        return False
    for x in t.values():
        if not isinstance(x, dict) or set(x) - {"tg", "mv"}:
            return False
        if ("tg" in x and not (isinstance(x["tg"], str) and x["tg"] in CD_TG_VALUES)) or ("mv" in x and x["mv"] is not True):
            return False
    return True


def _cd_clean(cache):
    """The stored cache, checked entry by entry: each entry is validated on its own, and a bad one
    (anything of the wrong type, however deep) is dropped alone and refetched. A wrong overall shape
    or an older schema means an empty cache."""
    out = _cd_empty()
    try:
        if not isinstance(cache, dict) or cache.get("schema") != CD_SCHEMA or not isinstance(cache.get("c"), dict):
            return out
        for cid, e in cache["c"].items():
            try:
                if isinstance(cid, str) and _cd_entry_ok(e):
                    out["c"][cid] = {k: e[k] for k in ("patch", "t", "m", "u")}
            except Exception:
                pass
        # a retry time outside [now - 1 year, now + 48 h] is a bug (e.g. milliseconds): ignored and removed
        ra = cache.get("retry_after")
        if isinstance(ra, (int, float)) and not isinstance(ra, bool) and math.isfinite(ra) \
                and now() - 365 * 86400 <= ra <= now() + 48 * 3600:
            out["retry_after"] = ra
        if isinstance(cache.get("failed"), dict):
            out["failed"] = {k: v for k, v in cache["failed"].items() if isinstance(k, str)
                             and isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)}
    except Exception:
        return _cd_empty()
    return out


def _cd_pass(errors, champs, only, cache):
    """Bring the cache up to date; mutates it. One entry per champion, stamped with the patch it
    was fetched for. Only champions without an entry for the current patch are fetched, and a
    fetched file replaces the old entry only after the strict parse and the end-of-run checks, so
    the previous patch's entry keeps being served until then. Nothing of a run is kept unless the
    whole run passes: a job cancelled half way loses that run's progress by design (no partial state)."""
    if cache["retry_after"] > now():
        log("communitydragon: skipped until", datetime.fromtimestamp(cache["retry_after"], timezone.utc).isoformat(timespec="minutes"))
        return
    ver = cd_version()
    time.sleep(CD_PAUSE)
    stale = [c for c in champs if c in only and cache["c"].get(c, {}).get("patch") != ver]
    if not stale:
        return
    alias = cd_aliases()
    time.sleep(CD_PAUSE)
    # never-tried champions first, then known failures, the one that failed longest ago first, so a
    # persistent failure costs one request per run and never holds back the others
    stale.sort(key=lambda c: (c in cache["failed"], cache["failed"].get(c, 0), c))
    fetched, newly_failed, noalias, fails, stop = {}, {}, [], 0, ""
    for n, cid in enumerate(stale, 1):
        a = alias.get(champs[cid]["key"])
        if not a:  # not a failed request, not persisted: reported once below
            noalias.append(cid)
            continue
        try:
            e = cd_parse(get(f"{CD_BASE}/game/data/characters/{a}/{a}.bin.json"))
            e["patch"] = ver
            fetched[cid] = e
            fails = 0
        except SourceBlocked as ex:
            errors.append(f"communitydragon stopped: {ex}")
            log("STOP", ex)
            stop = "block"
            break
        except Exception as ex:
            errors.append(f"communitydragon {cid}: {type(ex).__name__}: {ex}")
            log("error communitydragon", cid, ex)
            newly_failed[cid] = now()
            if cid not in cache["failed"]:  # known-bad files neither count towards the breaker nor reset it
                fails += 1
                if fails >= CD_MAX_FAILS:
                    errors.append(f"communitydragon stopped after {fails} failures in a row")
                    log("STOP communitydragon", fails, "failures in a row")
                    stop = "breaker"
                    break
        if n % 25 == 0:
            log(f"communitydragon {n}/{len(stale)}")
        time.sleep(CD_PAUSE)
    if noalias:
        errors.append(f"communitydragon: not in champion-summary: {', '.join(noalias)}")
    cache["failed"].update(newly_failed)  # cumulative: kept until the champion succeeds, even if this run is discarded
    if stop:
        # after a block or the breaker no further request is made, not even the patch re-read, so
        # this run's files cannot be validated and are discarded
        errors.append(f"communitydragon: this run's {len(fetched)} files discarded (stopped)")
        if stop == "block":
            cache["retry_after"] = now() + CD_RETRY
        return
    # the files are read from /latest: if the patch switched during the run, nothing of it is trusted
    try:
        changed = cd_version() != ver
    except Exception as ex:  # includes a block; a failure that repeats must not repeat the whole fetch every run
        errors.append(f"communitydragon: could not re-check the patch ({type(ex).__name__}: {ex}); this run's "
                      f"{len(fetched)} files discarded; source skipped for 24 h")
        cache["retry_after"] = now() + CD_RETRY
        return
    if changed:
        errors.append(f"communitydragon: patch changed from {ver} during the run; this run's {len(fetched)} files discarded")
        return
    if len(fetched) >= CD_CHECK_MIN:
        why = cd_plausible(fetched.values())
        if why:
            errors.append(f"communitydragon: this run's {len(fetched)} files rejected ({why}); source skipped for 24 h")
            cache["retry_after"] = now() + CD_RETRY
            return
    cache["c"].update(fetched)
    for cid in fetched:
        cache["failed"].pop(cid, None)


def _cd_save(errors, cache):
    try:
        save_cache("communitydragon", cache)
    except Exception as e:
        errors.append(f"communitydragon cache not saved: {type(e).__name__}: {e}")


def communitydragon(errors, champs, only):
    """Ability targeting and movement flags {champion id: {"Q": {...}}}. An optional source: it
    never raises, and any failure leaves what is cached. Only the parsed result is cached. A cache
    file that cannot be read (I/O error) makes the source skip this run and is never overwritten."""
    try:
        raw = load_cache("communitydragon", {})
    except Exception as e:
        errors.append(f"communitydragon cache unreadable, source skipped: {type(e).__name__}: {e}")
        return {}
    cache = _cd_clean(raw)
    try:
        _cd_pass(errors, champs, only, cache)
    except Exception as e:  # includes SourceBlocked from the version or alias request
        errors.append(f"communitydragon: {type(e).__name__}: {e}")
        log("communitydragon failed:", e)
        if isinstance(e, SourceBlocked):
            cache["retry_after"] = now() + CD_RETRY
    _cd_save(errors, cache)
    return {cid: e["t"] for cid, e in cache["c"].items()}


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
    if isinstance(x, bool) or not isinstance(x, (int, float)) or (isinstance(x, float) and not math.isfinite(x)):
        raise ValueError(f"not a number: {x!r}")  # (math.isfinite overflows on a huge int, so only floats go through it)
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


def _enemy_rows(d, ln, key_to_id):
    """lolalytics enemy rows for one lane -> [[champion id, win rate, games], ...]."""
    out = []
    for r in d["enemy"][ln]:
        row = dict(zip(d["enemy_h"], r))
        cid = key_to_id.get(str(row.get("id")))
        n = row.get("n")
        if not cid or not n:
            continue
        out.append([cid, _num(row["wr"], 0, 100), int(_num(n, 1))])
    return out


CROSS_MIN_READABLE = 0.8   # share of a lane's rows that must have a valid win rate and game count


def _cross_rows(d, ln, key_to_id):
    """Rows against the enemies of another lane, [[champion id, win rate, games], ...], games at
    least CROSS_MIN_GAMES. Stricter than the same-lane rows (those keep their old behaviour): every
    row must have the header's length; a row is readable when its id (an int or a digit string), win
    rate and games all have the expected types; at least CROSS_MIN_READABLE of a non-empty lane's rows
    must be readable and at least one must have a champion id we know. An unknown id here and there is
    a legitimate skip, a whole column of them (or of nulls) is a format change."""
    rows, head = d["enemy"][ln], d["enemy_h"]
    if not isinstance(rows, list) or not isinstance(head, list):
        raise ValueError(f"{ln}: rows or header are not lists")
    out, readable, known = [], 0, 0
    for r in rows:
        if not isinstance(r, list) or len(r) != len(head):
            raise ValueError(f"{ln}: a row has {len(r) if isinstance(r, list) else type(r).__name__} fields, "
                             f"the header {len(head)}")
        row = dict(zip(head, r))
        try:
            rid = row["id"]
            if not (type(rid) is int or (isinstance(rid, str) and rid.isdigit())):
                raise ValueError("id")
            wr, n = _num(row["wr"], 0, 100), int(_num(row["n"], 1))
        except (ValueError, KeyError):
            continue
        readable += 1
        cid = key_to_id.get(str(rid))
        if cid:
            known += 1
            if n >= CROSS_MIN_GAMES:
                out.append([cid, wr, n])
    if rows and readable < CROSS_MIN_READABLE * len(rows):
        raise ValueError(f"{ln}: only {readable} of {len(rows)} rows have a valid id, win rate and game count")
    if rows and not known:
        raise ValueError(f"{ln}: none of {len(rows)} rows has a known champion id")
    return out


TEAM_TTL = 10 * 3600       # a re-run within 10 h on the same patch reuses the cached teammate rows


def lola_team(cid, lane, patch):
    """The Synergy tab's data: the champion's win rate with each teammate, per teammate lane."""
    if not isinstance(patch, str) or not re.fullmatch(r"\d{1,3}\.\d{1,3}", patch):
        raise ValueError(f"unusable patch {patch!r}")
    url = (f"https://a1.lolalytics.com/mega/?ep=build-team&v=1&patch={patch}&c={lola_slug(cid)}"
           f"&lane={lane}&tier={TIER}&queue=ranked&region=all")
    return json.loads(get(url))


def team_parse(d, lane, key_to_id):
    """build-team JSON for a page in lolalytics lane `lane` -> ({our role: [[teammate id, wr, games], ...]}, None)
    for the four other roles, or (None, why). Never raises. Rows go through _cross_rows (types, ranges, header
    length, 80% readable, games >= CROSS_MIN_GAMES); the response must say valid, every other lane must be
    there, and at least one must have rows."""
    try:
        if not isinstance(d, dict):
            raise ValueError("not an object")
        resp = d.get("response")
        if not isinstance(resp, dict) or resp.get("valid") is not True:
            raise ValueError("response is not marked valid")
        team, head = d.get("team"), d.get("team_h")
        if not isinstance(team, dict) or not isinstance(head, list) or not all(h in head for h in ("id", "wr", "n")):
            raise ValueError("team or team_h missing or malformed")
        if lane not in FROM_LOLA:
            raise ValueError(f"unknown lane {lane!r}")
        out, seen = {}, 0
        for ln, role in FROM_LOLA.items():
            if ln == lane:
                continue
            if not isinstance(team.get(ln), list):
                raise ValueError(f"no {ln} teammate list")
            seen += len(team[ln])
            out[role] = [[cid, round(wr, 2), n] for cid, wr, n in _cross_rows({"enemy": team, "enemy_h": head}, ln, key_to_id)]
        if not seen:
            raise ValueError("no teammate rows")
        return out, None
    except Exception as e:
        return None, f"{type(e).__name__}: {e}"


def team_fresh(old, patch, t_now):
    """A cached teammate entry for this patch younger than TEAM_TTL. Never raises."""
    try:
        t = old["t"]
        return (old["patch"] == patch and isinstance(old["rows"], dict) and not isinstance(t, bool)
                and isinstance(t, (int, float)) and 0 <= t_now - t < TEAM_TTL)
    except Exception:
        return False


# ---------- draft pairs ----------

ONE_PAGE_MIN = 300         # a pair on one page only (mostly off-role picks) needs more games to be kept: file size
PRIOR_DEFAULT = 1000       # DraftGap's "medium" risk level; used where there is too little to estimate from
PRIOR_RANGE = (300, 10000)
PRIOR_MIN_PAIRS = 100
PRIOR_MIN_GAMES = 300      # pairs with fewer games say little about the spread


def rating(p):
    """Win rate (0-1) -> Elo-style rating, as DraftGap does."""
    return -400 * math.log10(1 / p - 1)


def unrating(r):
    return 1 / (1 + 10 ** (-r / 400))


def fit_prior(obs):
    """How many games at the expected rate to add to a pair before believing it (DraftGap adds a fixed number).
    obs: [(win rate 0-1, expected rating, games)]. A pair's distance from its expected rating is real effect
    plus sampling noise; the noise is known from the games, so the spread that is left over (method of
    moments) is the real one, and the best number of prior games is the one whose own noise equals it."""
    k = 400 / math.log(10)
    use = [(rating(p) - e, k * k / (n * p * (1 - p))) for p, e, n in obs if n >= PRIOR_MIN_GAMES and 0 < p < 1]
    if len(use) < PRIOR_MIN_PAIRS:
        return PRIOR_DEFAULT
    w = [1 / v for _, v in use]
    sw = sum(w)
    mean = sum(d * x for (d, _), x in zip(use, w)) / sw
    q = sum(x * (d - mean) ** 2 for (d, _), x in zip(use, w))
    spread = (q - (len(use) - 1)) / (sw - sum(x * x for x in w) / sw)
    return PRIOR_RANGE[1] if spread <= 0 else round(min(max(4 * k * k / spread, PRIOR_RANGE[0]), PRIOR_RANGE[1]))


def draft_pairs(role_files, cross_files, team, patch):
    """site/data/draft.json: every pair of champions, as opponents ("vs") and as teammates ("with").
      {"v": 1, "patch", "tier", "lift": {role: %}, "prior": {"vs": {"top-jungle": games}, "with": {...}},
       "ids": [champion id, ...],
       "vs":   {"top-jungle": [[top champion, jungle champion, win rate, games, jungle champion, ...], ...]},
       "with": {"top-jungle": the same, win rate together}}
    Champions are positions in "ids", a win rate is the first champion's in hundredths of a percent, and
    negative games mark a pair that only one page has. Role pairs are in ROLES order; "top-top" has each pair
    once. Win rates and games are the average of the two champions' pages. The players a page counts are
    inside the rank filter and win more than half of their games ("lift", about 50.9%); that cancels in the
    average of an opponents' pair. When only one page has the pair the lift is taken out. For teammates it
    stays in, both pages carry it."""
    lift = {}
    for r in ROLES:
        n = sum(c["n"] for c in role_files[r].values())
        lift[r] = sum(c["wr"] * c["n"] for c in role_files[r].values()) / n if n else 50.0
    base = {r: rating(lift[r] / 100) for r in ROLES}
    own = {r: {c: rating(rec["wr"] / 100) for c, rec in role_files[r].items() if 0 < rec["wr"] < 100} for r in ROLES}

    def one_page(p, r):  # % from one page only -> % without the lift
        return 100 * unrating(rating(p / 100) - base[r]) if 0 < p < 100 else p

    def enemies(ra, rb):  # {(a, b): (wr of a, games)} from the pages of the champions in ra
        out = {}
        for a, rec in role_files[ra].items():
            for b, wr, n in rec["enemy"] if ra == rb else cross_files[ra].get(a, {}).get(rb, []):
                out[a, b] = (wr, n)
        return out

    def mates(ra, rb):
        out = {}
        for a in role_files[ra]:
            e = team.get(f"{ra}|{a}") if isinstance(team, dict) else None
            if isinstance(e, dict) and e.get("patch") == patch and isinstance(e.get("rows"), dict):
                for b, wr, n in e["rows"].get(rb) or []:
                    out[a, b] = (wr, n)
        return out

    vs, mate, prior = {}, {}, {"vs": {}, "with": {}}
    for i, ra in enumerate(ROLES):
        for rb in ROLES[i:]:
            key, rows, obs = f"{ra}-{rb}", {}, []
            left, right = enemies(ra, rb), enemies(rb, ra)
            for a, b in sorted(set(left) | {(a, b) for b, a in right}):
                if ra == rb and a >= b:
                    continue
                x, y = left.get((a, b)), right.get((b, a))
                if x and y:
                    wr, n = (x[0] + 100 - y[0]) / 2, (x[1] + y[1]) / 2
                else:
                    wr, n = (one_page(x[0], ra), x[1]) if x else (100 - one_page(y[0], rb), y[1])
                if n < (CROSS_MIN_GAMES if x and y else ONE_PAGE_MIN):
                    continue
                rows.setdefault(a, []).append((b, round(wr * 100), round(n) if x and y else -round(n)))
                if x and y and a in own[ra] and b in own[rb]:
                    obs.append((wr / 100, own[ra][a] - own[rb][b], n))
            vs[key], prior["vs"][key] = rows, fit_prior(obs)
            if ra == rb:
                continue
            rows, obs = {}, []
            left, right = mates(ra, rb), mates(rb, ra)
            for a, b in sorted(set(left) | {(a, b) for b, a in right}):
                x, y = left.get((a, b)), right.get((b, a))
                got = [q for q in (x, y) if q]
                wr, n = sum(q[0] for q in got) / len(got), sum(q[1] for q in got) / len(got)
                if len(got) < 2 and n < ONE_PAGE_MIN:
                    continue
                rows.setdefault(a, []).append((b, round(wr * 100), round(n) if x and y else -round(n)))
                if x and y and a in own[ra] and b in own[rb]:
                    obs.append((wr / 100, own[ra][a] + own[rb][b] - (base[ra] + base[rb]) / 2, n))
            mate[key], prior["with"][key] = rows, fit_prior(obs)
    ids = sorted({c for g in (vs, mate) for rows in g.values() for a, l in rows.items() for c in (a, *(x[0] for x in l))})
    at = {c: k for k, c in enumerate(ids)}
    pack = lambda g: {key: [[at[a]] + [v for b, wr, n in l for v in (at[b], wr, n)] for a, l in rows.items()] for key, rows in g.items()}
    return {"v": 1, "patch": patch, "tier": TIER, "lift": {r: round(v, 3) for r, v in lift.items()},
            "prior": prior, "ids": ids, "vs": pack(vs), "with": pack(mate)}


def _keep_cross(rec, old, errors, label):
    """After a cross-lane parse failure: report it and keep the previously cached cross rows, if any."""
    if rec.get("crossErr"):
        errors.append(f"lolalytics {label} cross-lane: {rec.pop('crossErr')}")
        if old and old.get("cross"):
            rec["cross"] = old["cross"]
        else:
            rec.pop("cross", None)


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
    enemy = _enemy_rows(d, lane, key_to_id)
    if not enemy:
        raise ValueError("no matchup rows")
    # The page also has the win rate against the enemies in the other four lanes (e.g. a mid
    # champion against each enemy jungler). Small samples are dropped to keep the files small;
    # a lane the page does not list is simply absent.
    # Cross-lane rows are an extra like the items: a bad row must not cost the same-lane record.
    cross, cross_err = {}, None
    try:
        for ln in d["enemy"]:
            if ln in FROM_LOLA and ln != lane:
                rows = _cross_rows(d, ln, key_to_id)
                if rows:
                    cross[FROM_LOLA[ln]] = rows
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        cross, cross_err = None, f"{type(e).__name__}: {e}"
    rec = {
        "patch": h["patch"], "wr": _num(h["wr"], 0, 100), "avgWr": _num(h["avgWr"], 0, 100),
        "n": int(_num(h["n"], 1)), "pr": _num(h["pr"], 0, 100), "tier": h["tier"],
        "rank": h["rank"], "rankTotal": h.get("rankTotal"),
        "time": time_rows, "enemy": enemy, "cross": cross,
    }
    if cross_err:
        rec["crossErr"] = cross_err
    try:  # items are extra: a bad item block must not cost the matchup record
        rec["build"] = lola_build(d)
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        rec["build"], rec["buildErr"] = None, f"{type(e).__name__}: {e}"
    lanes = d["nav"]["lanes"]
    if not isinstance(lanes, dict):
        raise ValueError("nav.lanes is not a dict")
    return FROM_LOLA[lane], rec, lanes


def lane_share_out(shares, champs):
    """The cached shares for index.json: only known champions, only valid roles and numbers
    (the cache file is read back from disk, so it is re-checked here)."""
    out = {}
    if not isinstance(shares, dict):
        return out
    for cid, row in shares.items():
        if cid not in champs or not isinstance(row, dict):
            continue
        ok = {r: v for r, v in row.items() if r in ROLES and not isinstance(v, bool)
              and isinstance(v, (int, float)) and 0 <= v <= 100}  # never raises, whatever the JSON held
        if ok:
            out[cid] = ok
    return out


def lane_shares(lanes, main_lane):
    """nav.lanes -> ({our role: percent of the champion's games, 2 decimals}, None), or (None, why).
    Only readable numbers (int/float, not bool, finite, 0-100) are kept and unknown lane names are
    ignored; the percentages are stored as lolalytics gives them, not renormalised. A lane that is
    missing or unreadable is absent from the result (the page tells "absent" from 0). When the main
    lane's own share is not readable the whole row is refused: it would hide where the games are."""
    out = {}
    for ln, v in lanes.items():
        if ln not in FROM_LOLA or isinstance(v, bool) or not isinstance(v, (int, float)):
            continue
        if 0 <= v <= 100:  # also False for NaN and infinity; compares a huge int exactly, never raises
            out[FROM_LOLA[ln]] = round(v, 2)
    if FROM_LOLA[main_lane] not in out:
        return None, f"main lane {main_lane!r} share missing or unreadable ({lanes.get(main_lane)!r})"
    return out, None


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

def champs_json(champs, mk):
    """site/data/champs.json: Data Dragon names and spells with the tags from Data Dragon (`t`
    stored in the cache) merged with CommunityDragon's targeting and movement flags (`mk`);
    every passive gets tg "passive"."""
    out = {}
    for cid, c in champs.items():
        extra = mk.get(cid) if isinstance(mk, dict) else None
        extra = extra if isinstance(extra, dict) else {}
        spells = []
        for sp, slot in zip(c["spells"], "QWER"):
            s = {k: v for k, v in sp.items() if k != "t"}
            t = fix_cc(cid, slot, merge_tags(sp.get("t"), extra.get(slot)))  # absent in a Data Dragon cache older than DD_SCHEMA
            if t:
                s["t"] = t
            spells.append(s)
        out[cid] = {"name": c["name"], "zh": c["zh"], "zhName": c.get("zhName", ""), "tags": c["tags"],
                    "passive": c["passive"], "passiveImg": c.get("passiveImg"), "spells": spells}
        pt = merge_tags(c.get("passiveT"), {"tg": "passive"})
        if pt:
            out[cid]["passiveT"] = pt
    return out


def iso_time(text):
    """ISO time -> epoch seconds, or None."""
    try:
        return datetime.fromisoformat(text).timestamp()
    except (TypeError, ValueError):
        return None


def data_time(lola, prev_iso, run_time):
    """When the matchup data was fetched: the time that all but STALE_SHARE of the records reach. A run whose
    source refused it publishes old records, and must not call them new. A record without a time (cached
    before times were kept) counts as old as the last published data."""
    old = iso_time(prev_iso)
    ts = sorted(r["t"] if type(r.get("t")) in (int, float) else run_time if old is None else old for r in lola.values())
    return ts[int(len(ts) * STALE_SHARE)] if ts else run_time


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
    mk = communitydragon(errors, champs, set(ids))

    # lolalytics: one record per (champion, role)
    lola = load_cache("lolalytics", {})  # "role|cid" -> record
    shares = load_cache("laneshare", {})  # cid -> {role: % of the champion's games}; kept for champions not refreshed this run
    if not isinstance(shares, dict):
        shares = {}
    fresh = {}
    complete = {}  # cid -> roles, only for champions whose main page and every extra lane succeeded
    fails = 0
    lola_stopped = False  # refused, or too many failures: no further request to lolalytics this run, on any host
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
            lola_stopped = True
            break
        except Exception as e:
            errors.append(f"lolalytics {cid}: {type(e).__name__}: {e}")
            log("error", cid, e)
            fails += 1
            if fails >= LOLA_MAX_FAILS:  # the page format probably changed: stop instead of hitting every champion
                errors.append(f"lolalytics stopped after {fails} failures in a row")
                log("STOP", fails, "failures in a row")
                lola_stopped = True
                break
            time.sleep(LOLA_PAUSE)
            continue
        fails = 0
        try:  # from the page already fetched: no extra request; a failure here is an error line, never an abort
            sh, why = lane_shares(lanes, LOLA[role])
        except Exception as e:
            sh, why = None, f"{type(e).__name__}: {e}"
        if sh:
            shares[cid] = sh
        else:  # the previous entry, if any, stays
            errors.append(f"lolalytics {cid} lane share: {why}")
        if rec.get("buildErr"):
            errors.append(f"lolalytics {cid} items: {rec.pop('buildErr')}")
        _keep_cross(rec, lola.get(f"{role}|{cid}"), errors, cid)
        rec["t"] = int(now())
        fresh[f"{role}|{cid}"] = rec
        got, ok = {role}, not bad_share  # an unreadable lane share means the lane list is not known to be complete
        total = rec["n"] / max(main_share, 0.1) * 100
        extra = [ln for ln, share in lanes.items()
                 if ln != LOLA[role] and ln in FROM_LOLA and isinstance(share, (int, float))
                 and 0 <= share <= 100 and share >= LANE_SHARE_MIN and total * share / 100 >= LANE_GAMES_MIN]
        time.sleep(LOLA_PAUSE)
        stop = False
        for ln in extra:
            try:
                r2, rec2, _ = lola_record(lola_page(cid, ln), key_to_id)
                if r2 != FROM_LOLA[ln]:
                    raise ValueError(f"asked for {FROM_LOLA[ln]}, page is {r2}")
                if rec2.get("buildErr"):
                    errors.append(f"lolalytics {cid} {r2} items: {rec2.pop('buildErr')}")
                _keep_cross(rec2, lola.get(f"{r2}|{cid}"), errors, f"{cid} {r2}")
                rec2["t"] = int(now())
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
            lola_stopped = True
            break
    # A role a champion is no longer played in is dropped only when that champion's lane list
    # was fetched completely this run; anything that failed keeps its last good record.
    lola = {k: v for k, v in lola.items()
            if not (k.split("|")[1] in complete and k.split("|")[0] not in complete[k.split("|")[1]])}
    lola.update(fresh)
    save_cache("lolalytics", lola)
    save_cache("laneshare", shares)

    # win rates with each teammate: one build-team request per champion and role whose build page was
    # fetched this run (the patch is the one that page reported); a failure keeps the cached rows.
    # Same site, so nothing is asked once lolalytics has refused a request in this run
    team = load_cache("lolateam", {})  # "role|cid" -> {"t", "patch", "rows": {role: [[teammate id, wr, games], ...]}}
    team = {k: v for k, v in team.items() if k in lola} if isinstance(team, dict) else {}
    fails = 0
    for n, key in enumerate([] if lola_stopped else sorted(fresh), 1):
        role, cid = key.split("|")
        if team_fresh(team.get(key), fresh[key]["patch"], now()):
            continue
        try:
            rows, why = team_parse(lola_team(cid, LOLA[role], fresh[key]["patch"]), LOLA[role], key_to_id)
        except SourceBlocked as e:
            errors.append(f"lolalytics teammates stopped: {e}")
            log("STOP", e)
            break
        except Exception as e:
            rows, why = None, f"{type(e).__name__}: {e}"
        if rows is None:
            errors.append(f"lolalytics {cid} {role} teammates: {why}")
            fails += 1
            if fails >= LOLA_MAX_FAILS:
                errors.append(f"lolalytics teammates stopped after {fails} failures in a row")
                log("STOP", fails, "teammate failures in a row")
                break
        else:
            fails = 0
            team[key] = {"t": now(), "patch": fresh[key]["patch"], "rows": rows}
        if n % 50 == 0:
            log(f"lolalytics teammates {n}/{len(fresh)}")
        time.sleep(LOLA_PAUSE)
    save_cache("lolateam", team)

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
    fails = net_fails = 0
    for n, (role, me, vs) in enumerate(todo, 1):
        try:
            opgg[f"{role}|{me}|{vs}"] = {"t": now(), "v": opgg_matchup(role, me, vs, names)}
            fails = net_fails = 0
        except SourceBlocked as e:
            errors.append(f"opgg stopped: {e}")
            log("STOP", e)
            break
        except Exception as e:
            errors.append(f"opgg {role} {me} vs {vs}: {type(e).__name__}: {e}")
            # each call may wait 60 s: without a limit a dead server would hold the job until it is killed
            fails += 1
            net_fails = net_fails + 1 if isinstance(e, OSError) else 0  # URLError and timeouts are OSErrors
            if fails >= OPGG_MAX_FAILS or net_fails >= OPGG_MAX_NET_FAILS:
                errors.append(f"opgg stopped after {fails} failures in a row")
                log("STOP opgg", fails, "failures in a row")
                break
        if n % 100 == 0:
            log(f"opgg {n}/{len(todo)}")
            save_cache("opgg", opgg)
        time.sleep(OPGG_PAUSE)
    save_cache("opgg", opgg)

    # JungleClear for every champion with a jungle record
    jc = load_cache("jungleclear", {})  # cid -> {"t": ts, "v": [...]}
    fails = 0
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
            fails = 0
            log("jungleclear", cid, len(rows))
        except SourceBlocked as e:
            errors.append(f"jungleclear stopped: {e}")
            log("STOP", e)
            break
        except Exception as e:
            errors.append(f"jungleclear {cid}: {type(e).__name__}: {e}")
            fails += 1
            if fails >= JC_MAX_FAILS:
                errors.append(f"jungleclear stopped after {fails} failures in a row")
                log("STOP jungleclear", fails, "failures in a row")
                break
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
    cross_files = {r: {} for r in ROLES}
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
        if rec.get("cross"):  # records cached before cross-lane rows were added have none
            cross_files[role][cid] = rec["cross"]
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
    write_json(OUT / "champs.json", champs_json(champs, mk))
    write_json(OUT / "draft.json", draft_pairs(role_files, cross_files, team, patch))
    for name in ["duo.json", *(f"cross-{r}.json" for r in ROLES)]:  # replaced by draft.json; the folder comes back from the cache
        (OUT / name).unlink(missing_ok=True)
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
    prev = load_json(OUT / "index.json", {})
    updated = data_time(lola, prev.get("updated") if isinstance(prev, dict) else None, now())
    write_json(OUT / "index.json", {  # written last: the page reads it first
        "updated": datetime.fromtimestamp(updated, timezone.utc).isoformat(timespec="seconds"),  # age of the matchup data
        "ran": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "patch": patch, "otherPatch": sum(n for p, n in patches.items() if p != patch),
        "ddragon": dd["version"], "tier": TIER, "region": "all",
        "opggTop": OPGG_TOP, "laneTier": MB_TIER,
        "roles": roles_index,
        "laneShare": lane_share_out(shares, champs),
        "names": {cid: [c["name"], c["zh"], c.get("zhName", "")] for cid, c in champs.items()},
        "errors": errors[:50], "errorCount": len(errors),
    })
    log(f"done in {int(now() - started)}s; champion-roles {len(lola)}; opgg tags {len(opgg)}; "
        f"metabot pages {sum(len(f) for f in lane_files.values())}; errors {len(errors)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
