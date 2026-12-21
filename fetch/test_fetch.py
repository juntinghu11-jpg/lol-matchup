"""Offline tests for fetch.py: standard library only, no network, nothing written outside a temp dir.

Run from the repo root or from inside fetch/:  python -I fetch/test_fetch.py
Prints one line per group and "all tests passed" at the end; exits 1 on the first failure.
Fixtures are small and inline: a few real Data Dragon tooltips, generated minimal CommunityDragon
character files and a generated minimal lolalytics page.
"""
import copy
import json
import os
import sys
import tempfile
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import fetch as f  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="fetch-test-"))
f.CACHE = TMP            # every cache read/write of fetch.py goes to the temp dir
f.OUT = TMP / "out"      # and so would any data file
f.CD_PAUSE = 0
f.log = lambda *a: None  # fetch.py logs a lot; the tests print one line per group

# ---------- fixtures ----------

# Real Data Dragon text (patch 16.24), kept verbatim because the rules were written against it.
TOOLTIPS = {
    'Garen.Q': 'Garen removes all <status>Slowing</status> effects on him and gains <speed>{{ movementspeedamount*100 }}% Move Speed</speed> for {{ movementspeedduration }} second(s).<br /><br />His next Attack <status>Silences</status> for {{ silenceduration }} seconds and does <physicalDamage>{{ totaldamage }} physical damage</physicalDamage>.{{ spellmodifierdescriptionappend }}',
    'Blitzcrank.W': 'Blitzcrank supercharges themself, gaining <speed>{{ movespeedmod*100 }}% decaying Move Speed</speed> and <attackSpeed>{{ attackspeedmod*100 }}% Attack Speed</attackSpeed> for {{ duration }} seconds.<br /><br />Afterwards, Blitzcrank is <status>Slowed</status> by {{ movespeedmodreduction*100 }}% for {{ slowduration }} seconds.{{ spellmodifierdescriptionappend }}',
    'Vi.Q': '<charge>Begin Charging:</charge> Vi begins charging a powerful punch, <status>Slowing</status> herself by {{ selfslow }}%.<br /><br /><release>Release:</release> Vi dashes forward dealing between <physicalDamage>{{ totaldamage }} and {{ maxdamagetooltip }} physical damage</physicalDamage> based on charge time and applying <spellName>Denting Blows</spellName> to all enemies hit. Vi stops upon colliding with an enemy champion, and <status>Knocks</status> them <status>Back</status>.{{ spellmodifierdescriptionappend }}',
    'LeeSin.Q': "Lee Sin projects a discordant wave of sound, dealing <physicalDamage>{{ initialdamage }} physical damage</physicalDamage> to the first enemy hit, granting <keywordStealth>True Sight</keywordStealth> of them, and allows Lee Sin to <recast>Recast</recast> for the next {{ reactivatetime }} seconds.<br /><br /><recast>Recast:</recast> Lee Sin dashes to the enemy hit by the sound wave, dealing between <physicalDamage>{{ recastdamage }} to {{ empowereddamage }} physical damage</physicalDamage> scaling with the target's missing Health. {{ spellmodifierdescriptionappend }}",
    'MonkeyKing.W': 'Wukong dashes and becomes <keywordStealth>Invisible</keywordStealth> for {{ stealthduration }} second, leaving behind a stationary <keywordMajor>Clone</keywordMajor> for {{ cloneduration }} seconds.<br /><br />The <keywordMajor>Clone</keywordMajor> Attacks nearby enemies Wukong has recently damaged and will mimic his ultimate, each dealing {{ clonedamagemod*100 }}% of normal damage.{{ spellmodifierdescriptionappend }}',
    'Sion.E': 'Sion fires a shockwave, dealing <magicDamage>{{ totaldamage }} magic damage</magicDamage>, <status>Slowing</status> them by {{ slowamount }}% for {{ slowduration }} seconds and removing <scaleArmor>{{ armorshred }}% Armor</scaleArmor> for {{ armorshredduration }} seconds. Non-champions hit are <status>Knocked Back</status>. Enemies hit by a <status>Knocked Back</status> unit take the same damage and effects.{{ spellmodifierdescriptionappend }}',
    'Sion.R': 'Sion charges Unstoppably in a direction for 8 seconds, turning towards the mouse cursor. Sion stops on colliding with an enemy champion or wall or on <recast>Recasting</recast> this Ability.  <br /><br />At the end of the charge, Sion deals between <physicalDamage>{{ mindamagetotal }} and {{ maxdamagetotal }} physical damage</physicalDamage> based on distance travelled. Enemies close to Sion are <status>Stunned</status> for between {{ minstunduration }} and {{ maxstunduration }} seconds based on distance travelled. Enemies in a larger area are <status>Slowed</status> by {{ slowamount }}% for 3 seconds.{{ spellmodifierdescriptionappend }}',
    'Zac.E': '<charge>Begin Charging:</charge> Zac pulls himself taut, charging up a dash over {{ channeltime }} seconds.<br /><br /><release>Release:</release> Zac launches himself and <status>Knocks Up</status> enemies where he lands for up to {{ maxstun }} second (based on charge time), dealing them <magicDamage>{{ damage }} magic damage</magicDamage>. Zac spawns an extra chunk of <keywordMajor>Goo</keywordMajor> for each enemy champion hit.{{ spellmodifierdescriptionappend }}',
    'Rell.R': 'Rell explodes in a magnetic fury, violently <status>Pulling</status> nearby enemies towards herself. Then Rell constantly <status>Drags</status> nearby enemies towards herself and deals <magicDamage>{{ totaldamage }} magic damage</magicDamage> over the next {{ duration }} seconds.{{ spellmodifierdescriptionappend }}',
    'Urgot.R': 'Urgot fires a chem-drill, impaling the first champion hit, dealing <physicalDamage>{{ rcalculateddamage }} physical damage</physicalDamage> and <status>Slowing</status> for {{ rslowduration }} seconds by 1% per 1% missing Health, up to {{ rmovespeedmod }}%.<br /><br />If the impaled victim falls below {{ rhealththreshold }}% Health, Urgot can <recast>Recast</recast> this Ability, <status>Suppressing</status> the victim and dragging them to himself. On reaching Urgot, they are killed and nearby enemies are <status>Feared</status> for {{ rfearduration }} seconds.{{ spellmodifierdescriptionappend }}',
    'Quinn.Q': 'Quinn orders Valor to dive, making the first enemy hit with <keywordMajor>Harrier</keywordMajor>, reducing their vision radius for {{ visionreductionduration }} seconds and dealing <physicalDamage>{{ totaldamage }} physical damage</physicalDamage> to all surrounding enemies.<br /><br />If the first enemy struck is not a champion, it is <status>Disarmed</status> for {{ visionreductionduration }} seconds.{{ spellmodifierdescriptionappend }}',
    'Ekko.W': "<spellPassive>Passive:</spellPassive> Ekko's Attacks against enemies below {{ belowhealththreshold*100 }}% Health deal <magicDamage>{{ missinghealthpercent }} missing Health magic damage</magicDamage>.<br /><br /><spellActive>Active:</spellActive> Ekko launches a chronosphere lasting {{ slowzoneduration }} seconds after a delay that <status>Slows</status> enemies inside by {{ slowpercent }}%. If Ekko enters the sphere, he detonates it, <status>Stunning</status> for {{ stunduration }} seconds and gaining <shield>{{ totalshield }} Shield</shield>.{{ spellmodifierdescriptionappend }}",
    'Leona.E': 'Leona thrusts with a sword of light, dealing <magicDamage>{{ totaldamagetooltip }} magic damage</magicDamage>. The last champion struck will be <status>Rooted</status> for {{ rootduration }} seconds and Leona will dash to them.{{ spellmodifierdescriptionappend }}',
}

PASSIVES = {
    'Annie': "After casting 4 spells, Annie's next offensive spell will stun the target.<br><br>Annie begins the game and respawns with Pyromania available.",
    'Nautilus': "Nautilus' first Attack against a target deals increased physical damage and roots them briefly.",
    'Kennen': 'Kennen stuns enemies he hits 3 times with his abilities.',
    'Braum': "Braum's basic attacks apply Concussive Blows. Once the first stack is applied, <font color='#FFF673'>ally</font> basic attacks also stack Concussive Blows. <br><br>Upon reaching 4 stacks, the target is stunned and takes magic damage. For the next few seconds they cannot receive new stacks, but take bonus magic damage from Braum's attacks.",
    'DrMundo': "Dr. Mundo resists the first Immobilizing effect that hits him, instead losing Health and dropping a chemical cannister nearby. Dr. Mundo can pick it up by walking over it, restoring Health and reducing this Ability's Cooldown.<br><br>Dr. Mundo also has significantly increased Health regeneration.<br>",
    'Zyra': 'Seeds spawn around Zyra periodically, becoming faster with level. Zyra can cast Deadly Spines or Grasping Roots near seeds to grow plants, who fight for Zyra.',
    'Sejuani': 'After being out of combat, Sejuani gains Frost Armor which grants Armor and Magic Resist and immunity to slows. Frost Armor persists for a short time after Sejuani takes damage.  Sejuani can damage a stunned enemy to shatter it, dealing massive magic damage.',
}

NAMES = {"Annie": "Annie", "Nautilus": "Nautilus", "Kennen": "Kennen", "Braum": "Braum",
         "DrMundo": "Dr. Mundo", "Zyra": "Zyra", "Sejuani": "Sejuani"}


def sp(key, **kw):
    """Tags of one real tooltip, e.g. sp("Garen.Q")."""
    return f.dd_tags(TOOLTIPS[key], key.split(".")[0], **kw)


def pa(cid):
    return f.dd_tags(PASSIVES[cid], NAMES[cid], passive=True)


def K(text, name="X"):
    return f.dd_tags(text, name).get("cc")


def P(text, name="Ann"):
    return f.dd_tags(text, name, passive=True).get("cc")


def raises(fn, *args, exc=ValueError):
    try:
        fn(*args)
    except exc:
        return True
    return False


# A minimal CommunityDragon character file: the root record lists four spell paths, each an
# mSpell with the keys every real ability has (cd_parse insists on those).
def mspell(target=None, tags=()):
    m = {"mImgIconName": ["x.dds"], "mClientData": {}, "__type": "SpellObject", "mSpellTags": list(tags),
         "mAffectsTypeFlags": 1, "cooldownTime": [1], "Cooldown": [1], "castRange": [1], "mAnimationName": "a"}
    if target:
        m["mTargetingTypeData"] = {"__type": target}
    return {"mSpell": m}


def char_dict(alias, specs):
    paths = [f"Characters/{alias}/Spells/{alias}{s}Ability/{alias}{s}" for s in "QWER"]
    d = {f"Characters/{alias}/CharacterRecords/Root": {"spells": paths}}
    for p, (target, tags) in zip(paths, specs):
        d[p] = mspell(target, tags)
    return d


DASH, TELE = "Trait_PlayerSelectedDashDirection", "PositiveEffect_Teleport"
EKKO_LIKE = [("Location", []), ("Location", []), ("Location", [DASH]), ("Self", [TELE])]


def synthetic_spec(i):
    """Spell kinds shaped like the real corpus: 15% without a targeting field, 10% dashes."""
    out = []
    for j in range(4):
        k = (i * 4 + j) % 20
        if k < 3:
            out.append((None, []))
        elif k < 5:
            out.append(("Location", [DASH]))
        else:
            out.append((["Location", "Self", "Target", "Direction"][k % 4], []))
    return out


N_CHAMPS = 173
CHAMPS = {f"C{i:03d}": {"key": str(i + 1), "name": f"Champ{i}"} for i in range(N_CHAMPS)}
ORDER = sorted(CHAMPS)
ALIAS = {c["key"]: f"Champ{i}" for i, c in enumerate(CHAMPS.values())}
BINS = {cid: json.dumps(char_dict(f"Champ{i}", synthetic_spec(i))) for i, cid in enumerate(ORDER)}
SUMMARY = json.dumps([{"id": int(k), "alias": a} for k, a in ALIAS.items()] + [{"id": -1, "alias": "None"}])

# A minimal lolalytics page: a header, five enemy lanes of 30 champions, the nav block.
LOLA_IDS = list(range(100, 130))
K2I = {str(100 + n): f"Champ{n}" for n in range(30)}
HEAD = ["id", "wr", "d1", "d2", "pr", "n"]


def lola_page():
    rows = [[i, 50.0 + (i % 7), 0.0, 0.0, 1.0, 500 + i] for i in LOLA_IDS]
    return {"header": {"patch": "16.24", "lane": "middle", "wr": 52.4, "avgWr": 51.6, "pr": 4.8, "n": 270000,
                       "tier": "S+", "rank": 1, "rankTotal": 99},
            "sidebar": {"time": {"time": {str(i): 1000 for i in range(1, 8)},
                                 "timeWin": {str(i): 500 for i in range(1, 8)}}},
            "enemy_h": HEAD, "enemy": {ln: copy.deepcopy(rows) for ln in ("top", "jungle", "middle", "bottom", "support")},
            "nav": {"lanes": {"top": 2.4, "jungle": 41.9, "middle": 53.8, "bottom": 0.8, "support": 1.1}}}


# ---------- groups ----------

def group_tags_on_real_tooltips():
    """Data Dragon tag rules keep their answers on real text (self-slows, removal text, stealth, passives)."""
    assert "slow" not in sp("Garen.Q").get("cc", []) and "silence" in sp("Garen.Q")["cc"]
    assert "slow" not in sp("Blitzcrank.W").get("cc", [])
    t = sp("Vi.Q")
    assert "slow" not in t.get("cc", []) and "knockback" in t["cc"]
    assert all("st" not in sp(k) for k in ("LeeSin.Q", "Thresh.Q", "Diana.Q") if k in TOOLTIPS)
    assert sp("MonkeyKing.W").get("st") is True
    assert pa("Annie")["cc"] == ["stun"] and pa("Nautilus")["cc"] == ["root"]
    assert pa("Kennen")["cc"] == ["stun"] and pa("Braum")["cc"] == ["stun"]
    assert all("cc" not in pa(c) for c in ("DrMundo", "Zyra", "Sejuani"))
    assert "slow" in sp("Sion.E")["cc"] and sp("Sion.R")["cc"][0] == "stun" and sp("Zac.E")["cc"][0] == "knockup"
    assert "pull" in sp("Rell.R")["cc"] and "suppress" in sp("Urgot.R")["cc"]
    assert sp("Quinn.Q")["cc"] == ["disarm"]
    assert "slow" in sp("Ekko.W")["cc"] and sp("Leona.E")["cc"] == ["root"]


def group_removal_and_self_context():
    """A status word that is cleansed, resisted, immune-to or about the caster is not a cc on enemies."""
    assert K("Reduces the target's Magic Resistance and <status>Slows</status> them") == ["slow"]
    assert K("Ahri becomes Unstoppable and <status>Stuns</status> nearby enemies") == ["stun"]
    assert K("Removes armor and <status>Slows</status> enemies") == ["slow"]
    assert K("Removes armor, then <status>Slows</status> enemies") == ["slow"]
    assert K("Removes all existing <status>Slows</status> and <status>Stuns</status> on herself") is None
    assert K("Grants immunity to <status>Slows</status>") is None and K("<status>Slow</status> immunity") is None
    assert K("cannot be <status>Slowed</status>") is None and K("Gains <status>Slow</status> resistance") is None
    assert K("Ahri is immune to <status>Stuns</status> and <status>Slows</status> for 2 seconds") is None
    assert K("Cleanses all <status>Disabling</status> and <status>Slowing</status> effects") is None
    # comma-separated lists keep the removal phrase in force
    assert K("Removes all <status>Slows</status>, <status>Roots</status> and <status>Stuns</status>.") is None
    assert K("Grants immunity to <status>Knock Ups</status> and <status>Slows</status>.") is None
    assert K("Has resistance to <status>Slows</status> and <status>Stuns</status>.") is None


def group_knock_direction():
    """Knock up vs knock back is read from the words in the tag and a few words after it."""
    assert K("<status>Knocks</status> enemies <status>back</status> up to 400 units") == ["knockback"]
    assert K("<status>Knocks</status> enemies back up to 400 units") == ["knockback"]
    assert K("<status>Knocks them Up</status> for 1 second") == ["knockup"]
    assert K("<status>Knocked</status> <status>Up</status> for 1 second") == ["knockup"]
    assert K("<status>Knocked Back</status>") == ["knockback"]
    assert K("<status>Knocking</status> them <status>Up</status> and <status>Stunning</status>") == ["knockup", "stun"]
    assert K("<status>Knocks</status> enemies up to 400 units away") == ["knockback"]
    assert K("enemies are <status>Knocked</status> through them") is None
    assert K("The target is <status>Knocked</status> straight <status>Up</status>.") == ["knockup"]
    assert K("<status>Knocks</status> enemies in the area <status>Up</status>.") == ["knockup"]
    assert K("<status>Knocks</status> enemies in the area <status>Back</status>.") == ["knockback"]
    assert K("Enemies are <status>Knocked</status> through them, then it deals damage up.") is None


def group_passive_wording():
    """Passive cc is read from active wording only: no reactions, no ability names, no "immobilizing effects"."""
    assert P("Whenever an enemy is stunned by an ally, she gains a shield.") is None
    assert P("Her next attack will root its target for 1 second.") == ["root"]
    assert P("Annie's next offensive spell will stun the target.", "Annie") == ["stun"]
    assert P("Upon reaching 4 stacks, the target is stunned and takes damage.") == ["stun"]
    assert P("When the target is stunned, she heals.") is None
    assert P("Stunning or displacing enemy champions charges the roar.") is None
    assert P("Grasping Roots grow near seeds") is None
    assert P("Allies' immobilizing effects help stack Plasma.") is None
    assert P("Kennen stuns enemies he hits 3 times.", "Kennen") == ["stun"]
    assert P("deals damage and roots them briefly.") == ["root"]
    assert P("causing her next basic Ability to fear enemies and interrupt dashes.") == ["fear"]
    assert P("Mundo resists the first Immobilizing effect that hits him", "Dr. Mundo") is None
    assert P("Whenever an ally stuns an enemy, she gains a shield.") is None
    assert P("When Ann stuns an enemy, she gains a shield.") == ["stun"]
    assert P("Whenever an enemy champion roots them, she heals.") is None
    # a sentence-initial capital matches, a capital in the middle of a clause is a name
    assert P("Stuns the target for 1 second.") == ["stun"]
    assert P("The target is stunned for 1 second.") == ["stun"]
    assert P("Roots them briefly.") == ["root"]
    assert P("Zyra can cast Deadly Spines or Grasping Roots near seeds.", "Zyra") is None
    assert P("She casts Roots the enemy.") is None
    assert P("Whenever An Ally Stuns an enemy, she gains a shield.") is None
    assert P("When ANN stuns an enemy, she gains a shield.") == ["stun"]


def group_ambiguous_removal_log():
    """Sentences with a cleanse / resist cue and two or more status words are listed for the run log."""
    t = "Cleanses all <status>Slows</status> and <status>Stuns</status> nearby enemies"
    assert len(f.ambiguous_removal_clauses(t)) == 1
    assert f.ambiguous_removal_clauses("<status>Slows</status> and <status>Stuns</status>") == []
    assert f.ambiguous_removal_clauses("Cleanses <status>Slows</status>") == []
    assert f.ambiguous_removal_clauses("Removes all <status>Slows</status>, <status>Roots</status> and <status>Stuns</status>.")
    assert f.ambiguous_removal_clauses("Has resistance to <status>Slows</status> and <status>Stuns</status>.")
    assert f.ambiguous_removal_clauses("Reduces the duration of <status>Slows</status> and <status>Stuns</status>.")


def group_move_tag_from_wording():
    """The dash / teleport tag from Data Dragon wording applies to spells only, never to enemies or passives."""
    assert f.dd_tags("Ekko dashes forward", "Ekko").get("mv") is True
    assert f.dd_tags("Knocks enemies dashing away", "X").get("mv") is None
    assert f.dd_tags("Ekko dashes forward", "Ekko", passive=True).get("mv") is None


def group_cd_targeting_mapping():
    """CommunityDragon targeting types map to unit / skill / either / auto; unknown types give no tg."""
    T = lambda k: f.cd_targeting({"mTargetingTypeData": {"__type": k}})
    assert f.cd_targeting({}) == "unit" and T("Target") == "unit" and T("TargetOrLocation") == "either"
    assert T("Self") == "auto" and T("SelfAoe") == "auto"
    for k in ("Direction", "Cone", "DragDirection", "Location", "LocationClamped", "Area", "AreaClamped",
              "WallDetection", "TerrainLocation", "TerrainType"):
        assert T(k) == "skill", k
    assert f.cd_targeting({"mTargetingTypeData": {"__type": "Location"}, "mLineWidth": 5,
                           "mSpellTags": ["Trait_Target_Area"]}) == "skill"
    assert T("BrandNew") is None and f.cd_targeting({"mTargetingTypeData": "x"}) is None


def group_cd_parse_strictness():
    """cd_parse reads a minimal character file and rejects anything not shaped like the real ones."""
    text = json.dumps(char_dict("Ekko", EKKO_LIKE))
    r = f.cd_parse(text)
    assert r["t"] == {"Q": {"tg": "skill"}, "W": {"tg": "skill"}, "E": {"tg": "skill", "mv": True},
                      "R": {"tg": "auto", "mv": True}}, r
    assert r["m"] == 0 and r["u"] == 0
    for bad in ("{}", '{"Characters/X/CharacterRecords/Root":{"spells":[1]}}'):
        assert raises(f.cd_parse, bad), bad
    base = json.loads(text)
    root = lambda d: d["Characters/Ekko/CharacterRecords/Root"]
    mut = {
        "empty mSpell": lambda d: d[root(d)["spells"][2]].__setitem__("mSpell", {}),
        "stripped mSpell": lambda d: d[root(d)["spells"][1]]["mSpell"].pop("mImgIconName"),
        "duplicate paths": lambda d: root(d).__setitem__("spells", [root(d)["spells"][0]] * 4),
        "few keys": lambda d: d[root(d)["spells"][0]].__setitem__(
            "mSpell", {"mImgIconName": 1, "mClientData": {}, "__type": "SpellObject"}),
        "tags not a list": lambda d: d[root(d)["spells"][0]]["mSpell"].__setitem__("mSpellTags", "x"),
    }
    for name, fn in mut.items():
        d = copy.deepcopy(base)
        fn(d)
        assert raises(f.cd_parse, json.dumps(d)), name
    # an unknown targeting type keeps its slot (empty) and is counted, so the file stays usable
    d = copy.deepcopy(base)
    d[root(d)["spells"][0]]["mSpell"]["mTargetingTypeData"] = {"__type": "Zzz"}
    e = f.cd_parse(json.dumps(d))
    assert e["t"]["Q"] == {} and e["u"] == 1 and f._cd_entry_ok({**e, "patch": "16.24"})


def group_cd_cache_validation():
    """The CommunityDragon cache is checked per entry and per field; a bad entry never empties the rest."""
    good = {**f.cd_parse(BINS[ORDER[0]]), "patch": "16.24"}
    base = {"schema": f.CD_SCHEMA, "c": {cid: copy.deepcopy(good) for cid in ORDER[:20]}, "retry_after": 0, "failed": {}}

    def with_entry(e):
        b = copy.deepcopy(base)
        b["c"][ORDER[0]] = e
        return b

    gt = good["t"]
    bad_entries = [
        {**good, "t": {**gt, "Q": {"tg": []}}}, {**good, "t": {**gt, "Q": {"tg": {"a": 1}}}},
        {**good, "t": {**gt, "Q": {"tg": None}}}, {**good, "t": {"Q": {"tg": "unit"}}},
        {**good, "m": 99}, {**good, "m": 3, "u": 3}, {**good, "m": True}, {**good, "patch": 5},
        {**good, "t": {**gt, "Q": {"mv": 1}}}, "x", None, [],
        {**good, "t": {"Q": {}, "W": {}, "E": {}, "R": {}}},
    ]
    for e in bad_entries:
        cl = f._cd_clean(with_entry(e))
        assert ORDER[0] not in cl["c"] and len(cl["c"]) == 19, e
    assert ORDER[0] in f._cd_clean(with_entry({**good, "t": {**gt, "W": {}}}))["c"]  # an empty slot is fine
    # a validator that raises on one entry does not empty the cache
    orig, calls = f._cd_entry_ok, {"n": 0}

    def flaky(e):
        calls["n"] += 1
        if calls["n"] == 7:
            raise RuntimeError("x")
        return orig(e)

    f._cd_entry_ok = flaky
    try:
        assert len(f._cd_clean(base)["c"]) == 19
    finally:
        f._cd_entry_ok = orig
    # retry_after must be a finite number in [now - 1 year, now + 48 h]
    for ra, keep in ((time.time() + 3600, True), (time.time() + 3 * 86400, False), (time.time() - 2 * 365 * 86400, False),
                     (time.time() - 3600, True), (float("inf"), False), ("x", False), (True, False), (time.time() * 1000, False)):
        b = copy.deepcopy(base)
        b["retry_after"] = ra
        assert (f._cd_clean(b)["retry_after"] == ra) == keep, ra
    # wrong overall shape or an old schema = empty cache
    assert f._cd_clean([]) == f._cd_empty() and f._cd_clean({**base, "schema": f.CD_SCHEMA - 1}) == f._cd_empty()


class Fake:
    """A scripted stand-in for fetch.get: CommunityDragon only, counts and records every request."""

    def __init__(self):
        self.ver, self.reqs, self.fail, self.block_on = "16.24.1.9", [], set(), None
        self.version_fail_after, self.switch_after, self.version_calls = None, None, 0

    def __call__(self, url, **kw):
        self.reqs.append(url)
        if url.endswith("content-metadata.json"):
            self.version_calls += 1
            if self.version_fail_after and self.version_calls > self.version_fail_after:
                raise f.SourceBlocked("HTTP 429 at version")
            if self.switch_after and self.version_calls > self.switch_after:
                return json.dumps({"version": "99.99.1.1"})
            return json.dumps({"version": self.ver})
        if url.endswith("champion-summary.json"):
            return SUMMARY
        alias = url.rsplit("/", 1)[1][:-len(".bin.json")]
        cid = [c for c in CHAMPS if ALIAS[CHAMPS[c]["key"]].lower() == alias][0]
        if self.block_on == cid:
            raise f.SourceBlocked("HTTP 429 at file")
        if cid in self.fail:
            raise ValueError("boom")
        return BINS[cid]

    def bins(self):
        return sum(1 for u in self.reqs if u.endswith(".bin.json"))

    def run(self, only=None):
        self.reqs, self.version_calls = [], 0
        errs = []
        out = f.communitydragon(errs, CHAMPS, set(CHAMPS) if only is None else only)
        return out, errs, json.loads((TMP / "communitydragon.json").read_text())


def group_cd_run_behaviour():
    """The CommunityDragon run: stale-only fetch, block and breaker stop everything, failures accumulate."""
    cf = TMP / "communitydragon.json"
    if cf.exists():
        cf.unlink()
    real_get, fake = f.get, Fake()
    f.get = fake
    try:
        alias_of = lambda cid: ALIAS[CHAMPS[cid]["key"]].lower()
        out, errs, c = fake.run()
        assert len(out) == N_CHAMPS and fake.bins() == N_CHAMPS and errs == []
        out, errs, c = fake.run()
        assert len(fake.reqs) == 1                                    # same patch: only the version request
        # a block: no request after the blocked file, run discarded, retry_after set
        fake.ver, fake.block_on = "16.25.1.1", ORDER[40]
        out, errs, c = fake.run()
        assert fake.reqs[-1].endswith(f"{alias_of(ORDER[40])}.bin.json"), "a request followed the block"
        assert all(e["patch"] == "16.24" for e in c["c"].values())
        assert c["retry_after"] > time.time() + 23 * 3600 and any("discarded" in e for e in errs)
        fake.run()
        assert fake.reqs == [] or fake.bins() == 0                    # honoured: nothing is requested
        c["retry_after"] = time.time() * 1000                         # a millisecond timestamp is ignored
        cf.write_text(json.dumps(c))
        fake.block_on = None
        out, errs, c = fake.run()
        assert fake.bins() == N_CHAMPS and c["retry_after"] == 0 and all(e["patch"] == "16.25" for e in c["c"].values())
        # breaker: 5 consecutive new failures stop the run; failures accumulate; known failures do not starve the rest
        fake.ver, fake.fail = "16.26.1.1", set(ORDER[:10])
        out, errs, c = fake.run()
        assert any("stopped after 5" in e for e in errs) and fake.reqs[-1].endswith(".bin.json") and fake.bins() == 5
        assert set(c["failed"]) == set(ORDER[:5]) and all(e["patch"] == "16.25" for e in c["c"].values())
        out, errs, c = fake.run()
        assert set(c["failed"]) == set(ORDER[:10])
        out, errs, c = fake.run()
        assert not any("stopped after" in e for e in errs)
        assert sum(1 for e in c["c"].values() if e["patch"] == "16.26") == N_CHAMPS - 10
        oldest_first = sorted(c["failed"], key=lambda k: c["failed"][k])
        fake.run()
        order = [u.rsplit("/", 1)[1][:-len(".bin.json")] for u in fake.reqs if u.endswith(".bin.json")]
        assert order == [alias_of(x) for x in oldest_first]
        fake.fail = set()                                              # success clears the failure
        out, errs, c = fake.run()
        assert c["failed"] == {} and all(e["patch"] == "16.26" for e in c["c"].values())
        # the end-of-run version re-read fails: discard + retry_after
        fake.ver, fake.version_fail_after = "16.27.1.1", 1
        out, errs, c = fake.run()
        assert any("could not re-check" in e for e in errs) and c["retry_after"] > time.time() + 23 * 3600
        assert all(e["patch"] == "16.26" for e in c["c"].values())
        fake.version_fail_after, c["retry_after"] = None, 0
        cf.write_text(json.dumps(c))
        # the patch changes during the run: discarded, but no retry delay (not a failure)
        fake.switch_after = 1
        out, errs, c = fake.run()
        assert any("patch changed" in e for e in errs) and c["retry_after"] == 0
        assert all(e["patch"] == "16.26" for e in c["c"].values())
        fake.switch_after = None
        out, errs, c = fake.run()
        assert all(e["patch"] == "16.27" for e in c["c"].values())
        # an unreadable cache file: the source is skipped and the file is not overwritten
        keep, orig = cf.read_text(), f.load_cache

        def ioerr(name, default):
            raise PermissionError("locked")

        f.load_cache = ioerr
        try:
            fake.reqs, errs = [], []
            assert f.communitydragon(errs, CHAMPS, set(CHAMPS)) == {} and fake.reqs == []
            assert any("unreadable" in e for e in errs)
        finally:
            f.load_cache = orig
        assert cf.read_text() == keep
        cf.write_text("{not json")                                     # corrupt JSON counts as an empty cache
        assert len(fake.run()[0]) == N_CHAMPS
    finally:
        f.get = real_get


def group_dd_floors():
    """dd_check_tags fails when tooltips, passive texts or a tag family fall below the floors."""
    def mk_full(tips=4, desc=True):
        return {cid: {"spells": [{"tooltip": "x" if n < tips else None} for n in range(4)],
                      "passive": {"description": "d" if desc else None}} for cid in range(173)}

    def mk_c(**keys):
        t = dict(cc=1, dmg=1, sh=1, hl=1, sp=1, st=1)
        t.update(keys)
        return {cid: {"spells": [{"t": {k: v for k, v in t.items() if v}}] * 4} for cid in range(173)}

    f.dd_check_tags(mk_c(), mk_full())
    for bc, bf in ((mk_c(), mk_full(tips=3)), (mk_c(), mk_full(desc=False)), (mk_c(cc=0), mk_full()),
                   (mk_c(sh=0), mk_full()), (mk_c(hl=0), mk_full()), (mk_c(sp=0), mk_full()),
                   (mk_c(st=0), mk_full()), (mk_c(dmg=0), mk_full())):
        assert raises(f.dd_check_tags, bc, bf)
    fl = mk_full()
    for cid in range(25):                                              # 100 of 692 tooltips missing
        fl[cid]["spells"] = [{"tooltip": None}] * 4
    assert raises(f.dd_check_tags, mk_c(), fl)


def group_cross_lane_records():
    """Cross-lane rows are an extra: a bad one never costs the same-lane record, and old data can be kept."""
    d = lola_page()
    lane, rec, _ = f.lola_record(d, K2I)
    assert lane == "mid" and "crossErr" not in rec and rec["enemy"]
    assert set(rec["cross"]) == {"top", "jungle", "adc", "support"}
    b = copy.deepcopy(d)
    b["enemy"]["top"] = [[r[0], None] + r[2:] for r in b["enemy"]["top"]]
    _, rec, _ = f.lola_record(b, K2I)
    assert rec["crossErr"] and rec["cross"] is None and rec["enemy"]
    errs, old = [], {"cross": {"top": [["Aatrox", 50.0, 500]]}}
    r2 = dict(rec)
    f._keep_cross(r2, old, errs, "Ekko")
    assert r2["cross"] == old["cross"] and len(errs) == 1 and "crossErr" not in r2
    r3 = dict(rec)
    f._keep_cross(r3, None, errs, "Ekko")
    assert "cross" not in r3
    b = copy.deepcopy(d)                                               # short rows
    b["enemy"]["top"] = [r[:4] for r in b["enemy"]["top"]]
    assert "fields" in f.lola_record(b, K2I)[1]["crossErr"]
    b = copy.deepcopy(d)                                               # a lane of unknown ids is a format error
    b["enemy"]["jungle"] = [[999999] + r[1:] for r in b["enemy"]["jungle"]]
    assert "known champion id" in f.lola_record(b, K2I)[1]["crossErr"]
    b = copy.deepcopy(d)                                               # an empty lane is fine
    b["enemy"]["top"] = []
    _, rec, _ = f.lola_record(b, K2I)
    assert "crossErr" not in rec and "top" not in rec["cross"]


def group_cross_row_readability():
    """A cross row counts only with a valid id, win rate and games; 80% of a lane must be readable."""
    d = lola_page()

    def lane(mod):
        return [mod(list(r)) for r in d["enemy"]["top"]]

    for name, mod, should_raise in (
            ("null ids", lambda r: [None] + r[1:], True), ("object ids", lambda r: [{"a": 1}] + r[1:], True),
            ("unknown ids", lambda r: [999999] + r[1:], True), ("digit strings", lambda r: [str(r[0])] + r[1:], False),
            ("float ids", lambda r: [1.5] + r[1:], True), ("bool ids", lambda r: [True] + r[1:], True)):
        b = copy.deepcopy(d)
        b["enemy"]["top"] = lane(mod)
        assert raises(f._cross_rows, b, "top", K2I) == should_raise, name
    b = copy.deepcopy(d)
    b["enemy"]["top"] = lane(lambda r: [None] + r[1:])
    errs = []
    _, rec, _ = f.lola_record(b, K2I)
    f._keep_cross(rec, {"cross": {"top": [["Aatrox", 50, 500]]}}, errs, "Ekko")
    assert rec["cross"] == {"top": [["Aatrox", 50, 500]]}              # old data kept when ids are all null
    b = copy.deepcopy(d)                                               # one unknown id is a legitimate skip
    b["enemy"]["top"][0][0] = 999999
    assert len(f._cross_rows(b, "top", K2I)) == 29
    for bad, ok in ((0, True), (6, True), (7, False), (29, False)):    # 30 rows: at most 6 unreadable
        b = copy.deepcopy(d)
        for n in range(bad):
            b["enemy"]["top"][n][HEAD.index("n")] = None
        assert raises(f._cross_rows, b, "top", K2I) != ok, bad
    b["enemy"]["top"] = []
    assert f._cross_rows(b, "top", K2I) == []


def group_lane_shares():
    """index.json laneShare: validated per role, main lane required, kept in cache/laneshare.json across partial runs."""
    # normal case: our role keys, rounded to 2 decimals, not renormalised (these sum to 99.97)
    d = lola_page()
    d["nav"]["lanes"] = {"top": 3.114, "jungle": 0.4, "middle": 71.949, "bottom": 0.2, "support": 24.3}
    role, rec, lanes = f.lola_record(d, K2I)
    sh, why = f.lane_shares(lanes, f.LOLA[role])
    assert why is None and sh == {"top": 3.11, "jungle": 0.4, "mid": 71.95, "adc": 0.2, "support": 24.3}, sh
    # an int and an explicit zero are kept (zero is present, not absent)
    sh, _ = f.lane_shares({"middle": 100, "top": 0}, "middle")
    assert sh == {"mid": 100, "top": 0} and "jungle" not in sh
    # bool / None / string / NaN / out-of-range / negative shares: that role is omitted, the rest stays
    bad = {"top": True, "jungle": None, "bottom": "5", "support": float("nan"), "middle": 90.0}
    assert f.lane_shares(bad, "middle")[0] == {"mid": 90.0}
    assert f.lane_shares({"middle": 90.0, "top": 100.5, "jungle": -0.1, "bottom": float("inf")}, "middle")[0] == {"mid": 90.0}
    # an unknown lane name is ignored (including a role key that is ours but not lolalytics')
    assert f.lane_shares({"middle": 50, "mid": 7, "utility": 9, "jungle": 5}, "middle")[0] == {"mid": 50, "jungle": 5}
    # values that must never raise: a huge int, nested containers, the int/float edges
    big = 10 ** 400
    assert f.lane_shares({"middle": 90, "top": big, "jungle": -big, "bottom": {"a": 1}, "support": [5]}, "middle")[0] == {"mid": 90}
    sh, why = f.lane_shares({"middle": big}, "middle")
    assert sh is None and "middle" in why
    assert f.lane_shares({"middle": [1], "top": 5}, "middle")[0] is None
    assert f.lane_shares({"middle": 0, "top": 100}, "middle")[0] == {"mid": 0, "top": 100}
    assert raises(f._num, big, 0, 100) and raises(f._num, big) is False           # _num: huge int is in-range-checked, not an OverflowError
    assert raises(f._num, float("nan")) and raises(f._num, float("inf"))
    # main lane unreadable or missing: no entry and a reason for the errors list
    for lanes_bad in ({"middle": True, "top": 5}, {"middle": None}, {"middle": 120}, {"top": 5}, {}):
        sh, why = f.lane_shares(lanes_bad, "middle")
        assert sh is None and "middle" in why, lanes_bad
    # the pieces of one run, as main() uses them: one cache file, loaded, updated per champion, saved
    cf = TMP / "laneshare.json"
    if cf.exists():
        cf.unlink()
    champs = {f"C{n}": {} for n in range(5)}

    def run(pages, errors):
        shares = f.load_cache("laneshare", {})
        for cid, lanes in pages.items():                       # a champion that failed or was skipped is not here
            sh, why = f.lane_shares(lanes, "middle")
            if sh:
                shares[cid] = sh
            else:
                errors.append(f"lolalytics {cid} lane share: {why}")
        f.save_cache("laneshare", shares)
        return f.lane_share_out(shares, champs)

    errs = []
    out = run({"C0": {"middle": 60.5, "support": 39.5}, "C1": {"middle": 80, "top": 20}, "C2": {"middle": None}}, errs)
    assert out == {"C0": {"mid": 60.5, "support": 39.5}, "C1": {"mid": 80, "top": 20}}, out
    assert len(errs) == 1 and errs[0].startswith("lolalytics C2 lane share:")
    # --limit style partial run (only C3 fetched): the others keep their entries
    out = run({"C3": {"middle": 100}}, errs)
    assert set(out) == {"C0", "C1", "C3"} and out["C0"] == {"mid": 60.5, "support": 39.5}
    # C0 fails this run (absent from pages) and C1 comes back unreadable: both keep the earlier entry
    out = run({"C1": {"middle": True}, "C4": {"middle": 55.556, "bottom": 44.444}}, errs)
    assert out["C0"] == {"mid": 60.5, "support": 39.5} and out["C1"] == {"mid": 80, "top": 20}
    assert out["C4"] == {"mid": 55.56, "adc": 44.44}
    # a good new page replaces the old row completely (a role that vanished does not linger)
    assert run({"C1": {"middle": 70, "bottom": 30}}, errs)["C1"] == {"mid": 70, "adc": 30}
    # the cache is re-validated on the way out: unknown champions, bad roles and bad numbers are dropped
    cf.write_text(json.dumps({"C0": {"mid": 50, "xx": 3, "top": True, "adc": 101, "support": "a"}, "ZZ": {"mid": 5},
                              "C1": ["x"], "C2": {"mid": None}}))
    assert f.lane_share_out(f.load_cache("laneshare", {}), champs) == {"C0": {"mid": 50}}
    cf.write_text('{"C0": {"mid": 1' + "0" * 400 + ', "top": 20, "adc": [1], "support": {"x": 1}}, "C1": {"mid": 1' + "0" * 400 + "}}")
    assert f.lane_share_out(f.load_cache("laneshare", {}), champs) == {"C0": {"top": 20}}      # huge int read back from disk
    for junk in ("[1, 2]", "5", "null", '"x"'):                 # a cache that is not a dict
        cf.write_text(junk)
        assert f.lane_share_out(f.load_cache("laneshare", {}), champs) == {}
    cf.write_text("{not json")                                  # a corrupt cache file counts as empty
    assert f.lane_share_out(f.load_cache("laneshare", {}), champs) == {}
    cf.unlink()


def group_teammates():
    """build-team parsing for every lane, filtering, bad input, request URL and cache freshness."""
    head = ["id", "wr", "d1", "d2", "pr", "n"]
    lanes = ("top", "jungle", "middle", "bottom", "support")

    def page(own, **rows):
        return {"team_h": head, "team": {ln: rows.get(ln, []) for ln in lanes if ln != own}, "response": {"valid": True}}

    rows = [[101, 51.234, 0, 0, 5, 300], [100, 49.999, 0, 0, 9, 900], [102, 60.0, 0, 0, 1, 99],   # under 100 games
            [999999, 55.0, 0, 0, 1, 500]]                                                         # unknown key: skipped
    want = [["Champ1", 51.23, 300], ["Champ0", 50.0, 900]]
    assert f.team_parse(page("bottom", support=rows), "bottom", K2I) == ({"top": [], "jungle": [], "mid": [], "support": want}, None)
    assert f.team_parse(page("middle", bottom=rows, top=rows), "middle", K2I) == ({"top": want, "jungle": [], "adc": want, "support": []}, None)
    assert f.team_parse(page("support", bottom=rows), "bottom", K2I)[0] is None                   # a page for another lane
    # malformed input: never raises, always (None, reason)
    good = page("bottom", support=rows)
    sup = lambda r: page("bottom", support=r)
    bads = [None, [], "x", 5, {}, {"team": {}}, {**good, "response": {"valid": False}}, {**good, "response": None},
            {**good, "response": {"valid": "yes"}}, {**good, "team": None}, {**good, "team": {"support": rows}}, page("bottom"),
            sup(None), sup("abc"), {**good, "team_h": None}, {**good, "team_h": ["id", "wr"]}, sup([None, 5, "x"]),
            sup([[101, "51", 0, 0, 5, 300]] * 5), sup([[101, float("nan"), 0, 0, 5, 300]] * 5),
            sup([[101, float("inf"), 0, 0, 5, 300]] * 5), sup([[101, 51, 0, 0, 5, True]] * 5),
            sup([[101, 10 ** 400, 0, 0, 5, 300]] * 5), sup([[True, 51, 0, 0, 5, 300]] * 5), sup([[999999, 51, 0, 0, 5, 300]] * 5),
            sup([{"a": 1}] * 5), sup([[101, 51]] * 5), sup([[101, {"a": 1}, 0, 0, 5, 300]] * 5)]
    for b in bads:
        out, why = f.team_parse(b, "bottom", K2I)
        assert out is None and isinstance(why, str) and why, b
    assert f.team_parse(good, "nope", K2I)[0] is None
    # one unreadable row among many is tolerated (80% rule), a bad column is not
    mixed = [[100 + n, 50.0, 0, 0, 1, 200 + n] for n in range(9)] + [[None, 50.0, 0, 0, 1, 200]]
    assert len(f.team_parse(sup(mixed), "bottom", K2I)[0]["support"]) == 9
    # the patch goes into a URL: only "NN.NN" is accepted
    for p in (None, "", "16.24&x=1", "16", "../x", 16.24):
        assert raises(f.lola_team, "Champ0", "bottom", p)
    seen, real = [], f.get
    f.get = lambda url, *a, **k: seen.append(url) or "{}"
    try:
        f.lola_team("MonkeyKing", "support", "16.24")
    finally:
        f.get = real
    assert seen == ["https://a1.lolalytics.com/mega/?ep=build-team&v=1&patch=16.24&c=wukong&lane=support"
                    f"&tier={f.TIER}&queue=ranked&region=all"], seen
    # cache freshness: same patch and younger than TEAM_TTL only; junk never raises
    t0 = 1_000_000.0
    ent = {"t": t0, "patch": "16.24", "rows": {}}
    assert f.team_fresh(ent, "16.24", t0 + 60) and not f.team_fresh(ent, "16.25", t0 + 60)
    assert not f.team_fresh(ent, "16.24", t0 + f.TEAM_TTL + 1) and not f.team_fresh(ent, "16.24", t0 - 5)
    for junk in (None, [], 5, {}, {**ent, "t": True}, {**ent, "t": 10 ** 400}, {**ent, "t": "x"}, {**ent, "rows": []}):
        assert f.team_fresh(junk, "16.24", t0) is False, junk


def unpack(d):
    """draft.json's packed rows -> {"vs": {"top-jungle": {a: {b: [win rate %, games]}}}, "with": ...}."""
    out = {}
    for g in ("vs", "with"):
        out[g] = {k: {d["ids"][l[0]]: {d["ids"][l[q]]: [l[q + 1] / 100, l[q + 2]] for q in range(1, len(l), 3)} for l in rows} for k, rows in d[g].items()}
    return out


def group_draft_pairs():
    """Both pages of a pair averaged, the lift taken out of a lone page, and the file's shape."""
    near = lambda a, b, e=0.006: abs(a - b) <= e
    assert near(f.unrating(f.rating(.53)), .53, 1e-12) and near(f.rating(.5), 0, 1e-12)
    rec = lambda wr, n, enemy=(): {"wr": wr, "n": n, "enemy": [list(e) for e in enemy]}
    files = {r: {} for r in f.ROLES}
    files["adc"] = {"Jinx": rec(52.0, 3000, [("Kaisa", 53.0, 4000), ("Zed", 55.0, 400), ("Rare", 60.0, 290)]),
                    "Kaisa": rec(50.0, 1000, [("Jinx", 47.4, 4200)])}
    files["support"] = {"Nautilus": rec(50.0, 1000), "Thresh": rec(51.0, 1000)}
    cross = {r: {} for r in f.ROLES}
    cross["adc"] = {"Jinx": {"support": [["Nautilus", 53.6, 30000]]}}
    cross["support"] = {"Nautilus": {"adc": [["Jinx", 48.2, 31000], ["Kaisa", 51.0, 500]]}}
    team = {"adc|Jinx": {"t": 1, "patch": "16.24", "rows": {"support": [["Thresh", 53.4, 6000]], "top": []}},
            "support|Thresh": {"t": 1, "patch": "16.24", "rows": {"adc": [["Jinx", 53.2, 6200], ["Kaisa", 50.0, 700]]}},
            "support|Nautilus": {"t": 1, "patch": "16.23", "rows": {"adc": [["Jinx", 50.0, 700]]}}}      # another patch: ignored
    d = f.draft_pairs(files, cross, team, "16.24")
    assert d["lift"]["adc"] == 51.5 and d["lift"]["support"] == 50.5 and d["lift"]["top"] == 50.0, d["lift"]
    assert set(d["vs"]) == {f"{a}-{b}" for i, a in enumerate(f.ROLES) for b in f.ROLES[i:]} and len(d["with"]) == 10
    assert json.loads(json.dumps(d)) == d and all(v == f.PRIOR_DEFAULT for q in d["prior"].values() for v in q.values())
    d = unpack(d)
    aa = d["vs"]["adc-adc"]
    assert aa["Jinx"]["Kaisa"] == [52.8, 4100] and "Kaisa" not in aa, aa                                 # (53 + 100 - 47.4) / 2
    # a pair on one page only: Jinx's 55% loses the 51.5% lift, and the row is marked
    lone = aa["Jinx"]["Zed"]
    assert near(lone[0], 100 * f.unrating(f.rating(.55) - f.rating(.515))) and lone[1] == -400, lone
    assert "Rare" not in aa["Jinx"]
    x = d["vs"]["adc-support"]
    assert x["Jinx"]["Nautilus"] == [52.7, 30500], x
    assert near(x["Kaisa"]["Nautilus"][0], 100 - 100 * f.unrating(f.rating(.51) - f.rating(.505))) and x["Kaisa"]["Nautilus"][1] == -500
    w = d["with"]["adc-support"]
    assert w == {"Jinx": {"Thresh": [53.3, 6100]}, "Kaisa": {"Thresh": [50.0, -700]}}, w
    empty = f.draft_pairs({r: {} for r in f.ROLES}, {r: {} for r in f.ROLES}, None, "16.24")
    assert empty["vs"]["top-top"] == [] and empty["ids"] == [] and empty["lift"]["mid"] == 50.0


def group_fit_prior():
    """The prior games follow the real spread of a kind of pair, not its sampling noise."""
    import random
    rnd = random.Random(7)

    def pairs(spread, count=2500):  # true effect with that standard deviation (rating points), then real sampling
        out = []
        for _ in range(count):
            n = rnd.randint(400, 6000)
            p = f.unrating(rnd.gauss(0, spread))
            out.append((min(max(rnd.gauss(p, (p * (1 - p) / n) ** .5), .01), .99), 0.0, n))
        return out
    k2 = (400 / 2.302585) ** 2
    for spread in (5, 8, 15):
        got, want = f.fit_prior(pairs(spread)), 4 * k2 / spread ** 2
        assert abs(got / want - 1) < .25, (spread, got, want)
    assert f.fit_prior(pairs(0)) >= 6000                             # nothing but noise: believe the expected rate
    assert f.fit_prior(pairs(60)) == f.PRIOR_RANGE[0]                # huge real effects: the floor
    assert f.fit_prior(pairs(8, 50)) == f.PRIOR_DEFAULT and f.fit_prior([]) == f.PRIOR_DEFAULT
    assert f.fit_prior([(1.0, 0, 5000), (0.0, 0, 5000)] * 200) == f.PRIOR_DEFAULT


def group_cc_fixes():
    """The short table of crowd control that Riot's tooltips leave out or put on minions only."""
    c = f.fix_cc("RekSai", "W", {"mv": True})
    assert c == {"cc": ["knockup"], "mv": True}, c
    assert f.fix_cc("Mordekaiser", "E", None) == {"cc": ["pull"]}
    assert f.fix_cc("Poppy", "W", {"cc": ["ground", "slow"]}) == {"cc": ["knockup", "ground", "slow"]}
    assert f.fix_cc("Aatrox", "R", {"cc": ["fear"], "sp": True}) == {"sp": True}
    assert f.fix_cc("Quinn", "Q", {"cc": ["disarm"]}) is None
    assert f.fix_cc("Gnar", "W", {"cc": ["stun"]}) == {"cc": ["stun"]}     # already tagged: not doubled
    t = {"cc": ["stun"]}
    assert f.fix_cc("Garen", "Q", t) is t                                  # everything else is left alone
    for (cid, slot), (add, drop) in f.CC_FIX.items():
        assert slot in "QWER" and (add or drop) and not set(add) & set(drop), (cid, slot)
    # through champs_json, on the merged tags
    champs = {"RekSai": {"name": "Rek'Sai", "zh": "", "zhName": "", "tags": [], "passive": "x", "passiveT": {},
                         "spells": [{"name": q, "t": {}} for q in "QWER"]}}
    out = f.champs_json(champs, {"RekSai": {"W": {"tg": "auto"}}})
    assert out["RekSai"]["spells"][1]["t"] == {"cc": ["knockup"], "tg": "auto"}, out


def group_data_time():
    """index.json "updated" is the age of the data, not of the run."""
    iso = "2026-12-20T10:00:00+00:00"
    old = f.iso_time(iso)
    assert old == 1797760800 and f.iso_time("junk") is None and f.iso_time(None) is None
    recs = lambda fresh, stale: {**{f"mid|A{n}": {"t": old + 5000} for n in range(fresh)}, **{f"top|B{n}": {} for n in range(stale)}}
    assert f.data_time(recs(100, 0), iso, old + 9000) == old + 5000
    assert f.data_time(recs(98, 2), iso, old + 9000) == old + 5000         # a few failures do not age the whole site
    assert f.data_time(recs(80, 20), iso, old + 9000) == old               # a fifth left over does
    assert f.data_time(recs(0, 10), iso, old + 9000) == old
    assert f.data_time(recs(0, 10), None, old + 9000) == old + 9000        # nothing known about the age: the run's time
    assert f.data_time({"mid|A": {"t": True}, "mid|B": {"t": "x"}}, iso, old + 9000) == old


def run_main(scenario, n=30):
    """f.main() with every source stubbed; returns (exit code, requests per source in order, index.json)."""
    ids = [f"Champ{k:02d}" for k in range(n)]
    champs = {c: {"key": str(k + 1), "name": c, "zh": "", "zhName": "", "tags": [], "passive": "p", "passiveT": {},
                  "spells": [{"name": q, "t": {}} for q in "QWER"]} for k, c in enumerate(ids)}
    row = lambda c: {"patch": "16.24", "wr": 50.0, "avgWr": 50.0, "n": 1000, "pr": 1.0, "tier": "A", "rank": 1, "rankTotal": 2,
                     "time": [[10, 5]] * 7, "enemy": [[ids[1] if c == ids[0] else ids[0], 50.0, 500]], "cross": {}, "build": None}
    calls = []
    folder = Path(tempfile.mkdtemp(dir=TMP))
    old_iso = "2026-12-01T00:00:00+00:00"
    names = ("CACHE", "OUT", "ddragon", "ddragon_icons", "communitydragon", "lola_page", "lola_record", "lola_team",
             "opgg_matchup", "jungleclear", "metabot", "LOLA_PAUSE", "OPGG_PAUSE", "JC_PAUSE", "MB_PAUSE")
    keep, argv = {k: getattr(f, k) for k in names}, sys.argv
    f.CACHE, f.OUT = folder / "cache", folder / "data"
    f.LOLA_PAUSE = f.OPGG_PAUSE = f.JC_PAUSE = f.MB_PAUSE = 0
    f.ddragon = lambda e: {"version": "16.24.1", "champs": champs, "items": {}}
    f.ddragon_icons = lambda dd, e: None
    f.communitydragon = lambda e, c, o: {}
    f.lola_record = lambda d, k: ("adc", row(d), {"bottom": 100.0})

    def lola_page(cid, lane=None):
        calls.append("lola")
        if scenario == "blocked" or (scenario == "block10" and calls.count("lola") > 10):
            raise f.SourceBlocked("HTTP 429")
        return cid

    def team(cid, lane, patch):
        calls.append("team")
        return {"response": {"valid": True}, "team_h": ["id", "wr", "n"],
                "team": {"top": [], "jungle": [], "middle": [], "support": [[1, 50.0, 500]]}}

    def opgg(*a):
        calls.append("opgg")
        if scenario == "opgg down":
            raise TimeoutError("timed out")
        if scenario == "opgg refuses":
            raise ValueError("no such champion")
        return [None] * 4

    def metabot(cid, known):
        raise f.SourceBlocked("skip")
    f.lola_page, f.lola_team, f.opgg_matchup, f.jungleclear, f.metabot = lola_page, team, opgg, lambda c: [], metabot
    sys.argv = ["fetch.py", "--limit", str(n)]
    try:
        f.save_cache("lolalytics", {f"adc|{c}": row(c) for c in ids})
        f.write_json(f.OUT / "index.json", {"updated": old_iso})
        f.write_json(f.OUT / "cross-top.json", {})
        code = f.main()
        ix = f.load_json(f.OUT / "index.json", {})
        ix["draft"] = f.load_json(f.OUT / "draft.json", {})
        ix["files"] = sorted(x.name for x in f.OUT.iterdir())
        return code, calls, ix, old_iso
    finally:
        sys.argv = argv
        for k, v in keep.items():
            setattr(f, k, v)


def group_main_when_sources_fail():
    """A refused or dead source stops for the run, and old data keeps its old date."""
    code, calls, ix, old = run_main("fine")
    assert code == 0 and calls.count("lola") == 30 and calls.count("team") == 30 and f.iso_time(ix["updated"]) > f.iso_time(old)
    assert ix["files"] == sorted(["champs.json", "draft.json", "index.json", "items.json", "jungle.json", *(f"{k}-{r}.json" for k in ("lane", "role") for r in f.ROLES)])
    d = unpack(ix["draft"])
    assert d["with"]["adc-support"]["Champ05"] == {"Champ00": [50.0, -500]} and d["vs"]["adc-adc"]["Champ00"]["Champ01"] == [50.0, 500], d["vs"]["adc-adc"]
    code, calls, ix, old = run_main("blocked")
    assert code == 0 and calls.count("lola") == 1 and "team" not in calls and ix["updated"] == old, (calls[:5], ix["updated"])
    code, calls, ix, old = run_main("block10")
    assert calls.count("lola") == 11 and "team" not in calls and ix["updated"] == old, (calls.count("team"), ix["updated"])
    code, calls, ix, old = run_main("opgg down")
    assert code == 0 and calls.count("opgg") == f.OPGG_MAX_NET_FAILS, calls.count("opgg")
    assert any("opgg stopped" in e for e in ix["errors"]) and f.iso_time(ix["updated"]) > f.iso_time(old)
    code, calls, ix, old = run_main("opgg refuses", n=60)     # the server answers, but never with data
    assert code == 0 and calls.count("opgg") == f.OPGG_MAX_FAILS, calls.count("opgg")


GROUPS = [group_tags_on_real_tooltips, group_removal_and_self_context, group_knock_direction, group_passive_wording,
          group_ambiguous_removal_log, group_move_tag_from_wording, group_cd_targeting_mapping,
          group_cd_parse_strictness, group_cd_cache_validation, group_cd_run_behaviour, group_dd_floors,
          group_cross_lane_records, group_cross_row_readability, group_lane_shares, group_teammates, group_draft_pairs, group_fit_prior,
          group_cc_fixes, group_data_time, group_main_when_sources_fail]


def snapshot():
    """Names, sizes and mtimes of the real cache and data folders, to prove the tests left them alone."""
    out = {}
    for folder in (HERE / "cache", HERE.parent / "site" / "data"):
        if folder.is_dir():
            out[str(folder)] = sorted((p.name, p.stat().st_size, p.stat().st_mtime_ns) for p in folder.iterdir())
    return out


def main():
    before = snapshot()
    for g in GROUPS:
        try:
            g()
        except Exception:
            print(f"FAIL {g.__name__}: {g.__doc__}")
            traceback.print_exc()
            return 1
        print(f"ok   {g.__name__[len('group_'):]}")
    if snapshot() != before:
        print("FAIL the tests changed fetch/cache or site/data")
        return 1
    print("all tests passed")
    return 0


if __name__ == "__main__":
    code = main()
    import shutil
    shutil.rmtree(TMP, ignore_errors=True)
    sys.exit(code)
