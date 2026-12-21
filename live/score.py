"""Per-game performance review: role inference, features, reference handling and scoring.

Pure functions, Python standard library only, no I/O, no network, deterministic.
A review of ONE game ("given the role, the matchup and the state of the game, how did each player
do"), not a skill rating: there is no cross-game number here and winning is never an input.

  parse_duration(game)                            -> game length in seconds
  infer_roles(game, timeline)                     -> {participantId: {"role", "conf", "why"}}
  features(game, timeline, roles, champ_info, me) -> per-player raw metrics (no names, no ids)
  metric_rows(feats, game_key)                    -> derived rows for the local reference store
  build_reference(rows, queue, exclude)           -> layer B (median / MAD by role, n per metric)
  score(feats, reference, lane_expect)            -> result dict (see SPEC.md "Interfaces")

`game` and `timeline` are the League client's match-history shapes
(/lol-match-history/v1/games/<id> and /lol-match-history/v1/game-timelines/<id>).
Players are only ever identified by team, role and champion in anything returned here.
Missing is never zero: a metric whose inputs are missing is absent and lowers the coverage.
"""
import itertools
import math
import re

# =====================================================================================
# CONSTANTS. Every tunable number lives here. Source tags:
#   [spec]   SPEC.md (2026-12-20)            [astra]  astra_plan.md
#   [review] the coordinator's decisions on the code review (2026-12-20)
#   [audit]  measured on the local audit sample (22 scored games, patch 16.23, normal draft,
#            aggregate medians / MADs only, see reports/rating-system/audit.md; private folder)
#   [judge]  my judgement, untested
# =====================================================================================

MIN_SECONDS = 900                 # [spec] games under 15:00 (and remakes) are not scored
MS_IF_OVER = 14400                # [judge] a gameDuration above 4 hours must be milliseconds
Z_CLIP = 2.5                      # [spec] every normalised metric is clipped to +-2.5
SUB_SCALE = 20                    # [spec] sub-score = 50 + 20 * z, clipped to 0-100
SHRINK_K = 30                     # [spec] w = n / (n + 30) on layer B, n = games with that metric
TRIAL_N = 10                      # [spec] n < 10 local games for the role: trial; a metric with
                                  #        fewer than 10 games of its own uses layer A only
LANE_MIN_GAMES = 300              # [spec] same floor as the site for using a matchup expectation
LANE10_FROM_15 = 10 / 15          # [judge] expected lead at 10:00 = 2/3 of the 15:00 expectation
LOW_CONF = 0.6                    # [judge] role confidence below this drops laning metrics for the pair
MIN_COVERAGE = 0.5                # [judge] under half the weighted evidence: total withheld
MIN_SUB_METRICS = 1               # [review] a sub-score with no usable metric is dropped (flagged)
SINGLE_METRIC_SHARE = 0.5         # [review] a sub-score with exactly one usable metric keeps this share of its
                                  #          role weight (flagged "half:<sub>"); the rest goes to the other sub-scores
METRIC_CAP = 0.12                 # [review] no metric may carry more than 12 % of the total, i.e. move it
                                  #          by more than 12 points from one clip to the other
CAP_ORDER = "sub_first"           # [review D2] excess over the cap goes to the same sub-score first
                                  #          ("global": straight to all other metrics, the earlier rule)
MAD_K = 1.4826                    # [astra 7.2] MAD -> standard-deviation scale
MEANDEV_K = 1.2533                # [judge] mean absolute deviation -> sd scale, when the MAD is 0
SPREAD_FLOOR = 0.5                # [judge] layer-B spread never below half the prior spread
MIN_REF_ROWS = 10                 # [judge] fewer rows than this: no layer-B value for that metric
TIMELINE_SLACK_MS = 90000         # [review] frames must reach game length - 90 s

ROLES = ("top", "jungle", "mid", "adc", "support")
SUBS = ("farm", "fight", "map", "surv", "vis", "util")

# [spec, from astra 6] role weights for the total, in points out of 100
ROLE_WEIGHTS = {
    "top":     {"farm": 25, "fight": 25, "map": 20, "surv": 15, "vis": 5,  "util": 10},
    "jungle":  {"farm": 18, "fight": 23, "map": 27, "surv": 12, "vis": 10, "util": 10},
    "mid":     {"farm": 23, "fight": 28, "map": 17, "surv": 14, "vis": 7,  "util": 11},
    "adc":     {"farm": 28, "fight": 32, "map": 13, "surv": 17, "vis": 4,  "util": 6},
    "support": {"farm": 5,  "fight": 18, "map": 18, "surv": 12, "vis": 23, "util": 24},
}

# Metrics. sub: which sub-score; a: weight inside the sub [judge, after astra 9.1/9.3 and review];
# kind: "diff" = this player minus the direct opponent (centre 0 by symmetry),
#       "level" = this player's own value, compared with the role reference;
# sign: -1 when lower is better; lane: laning metric (dropped when the lane pair is not valid);
# event: needs a complete timeline (dropped when frames or kill events are incomplete);
# only: restricted to these roles; cls: Data Dragon tags that may use it.
METRICS = {
    "gd10":      {"sub": "farm",  "a": 0.15,  "kind": "diff",  "lane": True},
    "gdinc":     {"sub": "farm",  "a": 0.20,  "kind": "diff",  "lane": True},   # gold lead change 10:00 -> 15:00
    "xpd10":     {"sub": "farm",  "a": 0.10,  "kind": "diff",  "lane": True},
    "xpinc":     {"sub": "farm",  "a": 0.10,  "kind": "diff",  "lane": True},   # XP lead change 10:00 -> 15:00
    "cspm":      {"sub": "farm",  "a": 0.20,  "kind": "level"},
    "gold_sh":   {"sub": "farm",  "a": 0.075, "kind": "level"},                 # [review] half its old weight
    "kp":        {"sub": "fight", "a": 0.35,  "kind": "level"},
    "dmg_sh":    {"sub": "fight", "a": 0.30,  "kind": "level"},
    "fight_net": {"sub": "fight", "a": 0.20,  "kind": "level", "event": True},
    "solo_net":  {"sub": "fight", "a": 0.15,  "kind": "diff",  "lane": True, "event": True},
    "obj_part":  {"sub": "map",   "a": 0.50,  "kind": "level", "event": True},
    "obj_dmg":   {"sub": "map",   "a": 0.30,  "kind": "level"},
    "epic_part": {"sub": "map",   "a": 0.20,  "kind": "level", "event": True, "only": ("jungle",)},
    "epic_team": {"sub": "map",   "a": 0.05,  "kind": "level", "event": True, "only": ("jungle",)},  # [review] background
    "trade":     {"sub": "map",   "a": 0.10,  "kind": "level", "event": True, "only": ("jungle",)},
    # [review] survival mix 30 % absolute / 70 % team-relative. Measured on the 24 audit games: the
    # winner-loser gap of the survival sub-score (11.0 at 50/50) came only from the absolute term;
    # the absolute part is kept so that a whole team dying a lot is not blameless.
    # Exactly one metric of each "alt" group is present per player (the others are "not applicable"):
    #  death_abs: death_cost (cost-weighted deaths per 10 min, complete timeline) or
    #             death_rate (plain deaths per 10 min, the fallback; its own prior and reference) [review #10]
    #  death_rel: death_sh (deaths share, (own + 2) / (team + 10)) or
    #             death_shc (weighted death-cost share, (own cost + 2) / (team cost + 10)) [review D3];
    #             which one is used is DEATH_SH_MODE; death_sh is also the fallback without a timeline
    "death_cost": {"sub": "surv", "a": 0.30,  "kind": "level", "sign": -1, "alt": "death_abs"},
    "death_rate": {"sub": "surv", "a": 0.30,  "kind": "level", "sign": -1, "alt": "death_abs"},
    "death_sh":  {"sub": "surv",  "a": 0.70,  "kind": "level", "sign": -1, "alt": "death_rel"},
    "death_shc": {"sub": "surv",  "a": 0.70,  "kind": "level", "sign": -1, "alt": "death_rel"},
    "vspm":      {"sub": "vis",   "a": 0.75,  "kind": "level"},
    "wkpm":      {"sub": "vis",   "a": 0.25,  "kind": "level"},
    "cc_pm":     {"sub": "util",  "a": 0.30,  "kind": "level", "cls": ("Tank", "Fighter", "Support", "Mage")},
    "tank_sh":   {"sub": "util",  "a": 0.30,  "kind": "level", "cls": ("Tank", "Fighter")},
    "heal_pm":   {"sub": "util",  "a": 0.20,  "kind": "level", "cls": ("Support",)},
    "ast_sh":    {"sub": "util",  "a": 0.20,  "kind": "level", "cls": ("Support", "Tank")},  # [review] only where assisting is the job
}
LANE_METRICS = tuple(k for k, m in METRICS.items() if m.get("lane"))
ALT_GROUPS = {}
for _k, _m in METRICS.items():
    if _m.get("alt"):
        ALT_GROUPS.setdefault(_m["alt"], []).append(_k)
EVENT_METRICS = tuple(k for k, m in METRICS.items() if m.get("event"))
# metrics that can be "not applicable" in a game (nothing to measure: no team kills, no objectives);
# features() lists them per player in "na", only then is an absent value not counted as missing
NOT_APPLICABLE_WHEN_ABSENT = ("kp", "ast_sh", "trade", "obj_part", "epic_part", "epic_team")
# when Data Dragon tags are unknown, the class-gated utility parts use these role defaults [judge]
ROLE_DEFAULT_TAGS = {"top": ("Fighter",), "jungle": ("Fighter",), "mid": ("Mage",),
                     "adc": ("Marksman",), "support": ("Support",)}

# Layer-A prior: per metric and role, (centre, spread, diff_spread).
#  "diff" metrics: centre 0, spread = typical size of the lead (1.4826 * median |lead|).
#  "level" metrics: layer A compares with the direct opponent, (x - x_opp) / diff_spread; when there
#  is no valid opponent it falls back to (x - centre) / spread.
# Source [audit]: medians and 1.4826*MAD by role on the audit sample (44 players per role, two
# significant figures). [judge] where the sample MAD is 0 (solo_net, wkpm top/mid) or the metric is
# team-level with few events (epic_team, trade), or a class-gated metric has under ~10 players.
PRIOR = {
    "gd10":       {"top": (0, 1300, 1300), "jungle": (0, 790, 790), "mid": (0, 1100, 1100), "adc": (0, 720, 720), "support": (0, 570, 570)},
    "gdinc":      {"top": (0, 1300, 1300), "jungle": (0, 800, 800), "mid": (0, 800, 800), "adc": (0, 800, 800), "support": (0, 400, 400)},
    "xpd10":      {"top": (0, 1300, 1300), "jungle": (0, 520, 520), "mid": (0, 1200, 1200), "adc": (0, 390, 390), "support": (0, 600, 600)},
    "xpinc":      {"top": (0, 1300, 1300), "jungle": (0, 500, 500), "mid": (0, 700, 700), "adc": (0, 400, 400), "support": (0, 400, 400)},
    "solo_net":   {"top": (0, 1.0, 1.0), "jungle": (0, 1.0, 1.0), "mid": (0, 1.0, 1.0), "adc": (0, 1.0, 1.0), "support": (0, 1.0, 1.0)},
    "cspm":       {"top": (6.1, 1.5, 1.5), "jungle": (6.3, 0.92, 1.3), "mid": (5.7, 1.4, 2.3), "adc": (6.0, 1.4, 2.2), "support": (1.2, 0.6, 0.94)},
    "gold_sh":    {"top": (0.20, 0.043, 0.067), "jungle": (0.22, 0.033, 0.054), "mid": (0.21, 0.035, 0.070), "adc": (0.22, 0.036, 0.063), "support": (0.16, 0.020, 0.024)},
    "kp":         {"top": (0.32, 0.23, 0.32), "jungle": (0.40, 0.17, 0.35), "mid": (0.43, 0.15, 0.28), "adc": (0.45, 0.16, 0.28), "support": (0.47, 0.18, 0.22)},
    "dmg_sh":     {"top": (0.24, 0.10, 0.20), "jungle": (0.13, 0.050, 0.098), "mid": (0.26, 0.080, 0.17), "adc": (0.21, 0.081, 0.14), "support": (0.13, 0.074, 0.064)},
    "fight_net":  {"top": (0.0, 0.19, 0.44), "jungle": (0.07, 0.17, 0.27), "mid": (0.08, 0.22, 0.38), "adc": (0.04, 0.17, 0.36), "support": (0.02, 0.21, 0.40)},
    "obj_part":   {"top": (0.41, 0.18, 0.38), "jungle": (0.64, 0.21, 0.26), "mid": (0.38, 0.21, 0.28), "adc": (0.46, 0.18, 0.41), "support": (0.41, 0.19, 0.45)},
    "obj_dmg":    {"top": (0.20, 0.079, 0.21), "jungle": (0.37, 0.18, 0.36), "mid": (0.15, 0.078, 0.10), "adc": (0.17, 0.12, 0.20), "support": (0.049, 0.041, 0.057)},
    "epic_part":  {"jungle": (0.35, 0.25, 0.35)},
    "epic_team":  {"jungle": (0.5, 0.35, 0.7)},
    "trade":      {"jungle": (0.3, 0.35, 0.5)},
    "death_cost": {"top": (2.0, 1.4, 1.8), "jungle": (1.7, 1.0, 1.4), "mid": (2.0, 1.3, 2.4), "adc": (2.0, 1.1, 2.4), "support": (2.1, 1.4, 2.7)},
    "death_rate": {"top": (1.8, 1.1, 1.3), "jungle": (1.4, 0.90, 1.2), "mid": (1.8, 1.1, 2.1), "adc": (1.9, 0.84, 1.9), "support": (2.0, 1.2, 2.1)},
    "death_shc":  {"top": (0.20, 0.075, 0.097), "jungle": (0.18, 0.068, 0.052), "mid": (0.18, 0.067, 0.13), "adc": (0.22, 0.054, 0.10), "support": (0.20, 0.074, 0.097)},
    "death_sh":   {"top": (0.20, 0.06, 0.09), "jungle": (0.18, 0.05, 0.08), "mid": (0.20, 0.06, 0.10), "adc": (0.19, 0.05, 0.09), "support": (0.20, 0.06, 0.10)},
    "vspm":       {"top": (0.65, 0.30, 0.34), "jungle": (0.73, 0.25, 0.54), "mid": (0.51, 0.34, 0.54), "adc": (0.62, 0.24, 0.38), "support": (1.5, 0.68, 1.1)},
    "wkpm":       {"top": (0.0, 0.04, 0.04), "jungle": (0.065, 0.070, 0.077), "mid": (0.011, 0.04, 0.045), "adc": (0.039, 0.058, 0.065), "support": (0.068, 0.10, 0.11)},
    "cc_pm":      {"top": (0.57, 0.53, 0.72), "jungle": (0.53, 0.27, 0.53), "mid": (0.82, 0.62, 0.74), "adc": (0.35, 0.46, 0.9), "support": (1.4, 0.62, 0.82)},
    "tank_sh":    {"top": (0.28, 0.091, 0.10), "jungle": (0.25, 0.077, 0.09), "mid": (0.26, 0.05, 0.07), "adc": (0.16, 0.04, 0.06), "support": (0.22, 0.05, 0.096)},
    "heal_pm":    {"top": (300, 160, 200), "jungle": (300, 170, 200), "mid": (80, 60, 100), "adc": (80, 66, 110), "support": (140, 126, 230)},
    "ast_sh":     {"top": (0.13, 0.12, 0.19), "jungle": (0.20, 0.11, 0.20), "mid": (0.17, 0.11, 0.16), "adc": (0.18, 0.12, 0.15), "support": (0.38, 0.15, 0.23)},
}

# Uncertainty band (half-width in z units, combined in quadrature, then x SUB_SCALE) [judge]
U_LAYER_A = 0.5                   # one game's opponent as the only reference is noisy
U_LAYER_B = 0.8                   # divided by sqrt(n + 1)
U_COVERAGE = 0.6                  # times the share of the sub-score's evidence that is missing
U_ROLE = 0.5                      # times (1 - role confidence)
U_SHORT = {20: 0.3, 25: 0.15}     # games shorter than 20 / 25 minutes
U_NO_LANE = 0.3                   # farm / fight without laning metrics
TOTAL_BAND_CORR = 0.6             # total half-width = 0.6 x weighted sum of sub half-widths (partly correlated)

# Map geometry (Summoner's Rift units; blue base bottom-left) [judge, from turret coordinates]
MAP_MAX = 14870
BASE_CORNER = 4000                # x and y both under / over this from a corner: in base
LANE_PATHS = {
    "top": ((1100, 3600), (1300, 13400), (11300, 13800)),
    "mid": ((3600, 3600), (11200, 11200)),
    "bot": ((3600, 1100), (13400, 1300), (13800, 11300)),
}
LANE_RADIUS = 1800                # a frame within this distance of a lane path counts as in that lane
POS_MINUTES = range(2, 11)        # [spec] average map position in minutes 2-10
SMITE = 11

# Role inference [judge]
JG_SMITE = 1.0                    # jungle evidence: smite
JG_ITEM = 1.2                     # jungle evidence: jungle role-quest item
JG_CS = 1.0                       # jungle evidence: most jungle CS at 10:00 in the team (>= JG_CS_MIN)
JG_CS_MIN = 15
JG_POS = 0.5                      # jungle evidence: times the share of minutes 2-10 in the jungle
JG_NEED = 1.5                     # with fewer than five players, a jungler needs this much evidence
LOWCS_PENALTY = 0.8               # a laner with under half the top lane CS of the team is unlikely
SUP_BOT_BIAS = 0.3                # a support usually starts bot
ITEM_BONUS = 1.2                  # role-quest item agreeing with the role; outweighs one lane of position (astra 4 ranks it first)
MARGIN_FULL = 0.8                 # assignment margin that counts as full confidence
LANE_SWAP_CAP = 0.45              # confidence cap for a lane swap (laning metrics then dropped)
LANE_SWAP_SHARE = 0.4             # the support's main lane holds at least this share of its frames
# [audit, patch 16.23; patch-specific, astra 4] role-quest item ids seen in the sample
# (1200-1202 only appeared in two remakes, read from the champions holding them)
ROLE_ITEMS = {1200: "top", 1220: "top", 1221: "top", 1204: "jungle", 1209: "jungle",
              1201: "mid", 1206: "mid", 1202: "adc",
              1203: "support", 1208: "support", 2055: "support"}
BOOTS = {1001, 2422, 3005, 3006, 3008, 3009, 3010, 3013, 3020, 3047, 3111, 3117, 3158}  # [audit] adc quest slot holds boots

# Fights and objectives [astra 10.1, 9.3; judge]
FIGHT_GAP_MS = 15000
FIGHT_DIST = 3000
PRESENT_RADIUS = 2500             # interpolated position this close to an objective: "present" (half credit)
PRESENT_CREDIT = 0.5
OBJ_WEIGHT = {"DRAGON": 1.0, "ELDER_DRAGON": 1.5, "RIFTHERALD": 1.0, "HORDE": 1.0, "BARON_NASHOR": 1.5,
              "TOWER_BUILDING": 0.5, "INHIBITOR_BUILDING": 0.5}
HORDE_BATCH_MS = 90000            # [astra 9.3] void grubs taken by one team within 90 s are one objective
TRADE_WINDOW = (-30000, 90000)    # [astra 9.4] own tower / epic in this window around an enemy epic
SOLO_BEFORE_MS = 15 * 60000       # [spec] "solo kills/deaths in lane": before 15:00

# Death cost [astra 10.2; review; judge]
DEATH_OBJ_MS = 90000              # the enemy takes an objective within 90 s after the death ...
DEATH_OBJ_NEAR = 4000             # ... and the death was this close to it, or in the fight around the take
FIGHT_OBJ_MS = (15000, 30000)     # an objective taken 15 s before to 30 s after a fight belongs to it ...
FIGHT_OBJ_DIST = 5000             # ... if it is this close to the fight
DEATH_OBJ_X = 1.5
DEATH_BOUNTY_KILLS = 3            # dying on a 3+ kill streak gives a shutdown
DEATH_BOUNTY_X = 1.2
DEATH_STREAK = (3, 300000)        # third death within 5 minutes
DEATH_STREAK_X = 1.2
DEATH_TRADE_X = 0.5               # [review] death in a fight where the team's kills >= its deaths, any time
DEATH_X_RANGE = (0.5, 2.0)
DEATH_SH_SMOOTH = (2, 10)         # [review] team-relative burden (own + 2) / (team + 10)
DEATH_SHC_SMOOTH = (2, 10)        # same for the weighted death-cost share (death_shc)
DEATH_SH_MODE = "cost"            # [review D3] "cost": share of weighted death cost (chosen on the audit:
                                  #   survival win gap 6.0 vs 6.6, teammate-death sensitivity +10.9 vs +11.8
                                  #   points for +10 teammate deaths, engage-and-win vs pointless deaths
                                  #   7.6 vs 0.9 points apart); "count": share of deaths

CANNOT_JUDGE = ("ward_placement", "skillshot_accuracy", "summoner_spells_and_smite",
                "pressure_without_kills", "shotcalling")                  # [spec]


# =====================================================================================
# small helpers
# =====================================================================================

def _num(v, default=None):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return default
    if isinstance(v, float) and not math.isfinite(v):
        return default
    return v


def _median(xs):
    s = sorted(xs)
    n = len(s)
    if not n:
        return None
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2


def _clip(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


def _mmss(ms):
    s = int(ms // 1000)
    return "%d:%02d" % (s // 60, s % 60)


def _seg_dist(p, a, b):
    ax, ay = a
    bx, by = b
    px, py = p
    dx, dy = bx - ax, by - ay
    L = dx * dx + dy * dy
    t = 0.0 if L == 0 else _clip(((px - ax) * dx + (py - ay) * dy) / L, 0.0, 1.0)
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _path_dist(p, path):
    return min(_seg_dist(p, path[i], path[i + 1]) for i in range(len(path) - 1))


def _dist(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])


def zone_of(x, y):
    """'base', 'top', 'mid', 'bot' or 'jungle' (jungle includes river)."""
    if (x < BASE_CORNER and y < BASE_CORNER) or (x > MAP_MAX - BASE_CORNER and y > MAP_MAX - BASE_CORNER):
        return "base"
    best, bd = None, None
    for lane, path in LANE_PATHS.items():
        d = _path_dist((x, y), path)
        if bd is None or d < bd:
            best, bd = lane, d
    return best if bd <= LANE_RADIUS else "jungle"


def parse_duration(game):
    """Game length in seconds from gameDuration (seconds, or milliseconds when over 4 hours)."""
    d = _num(game.get("gameDuration")) if isinstance(game, dict) else None
    if d is None or d < 0:
        return 0
    return d / 1000 if d > MS_IF_OVER else d


def _participants(game):
    """-> ({participantId: participant}, bad_shape: bool). Valid = int id and team 100/200."""
    out, bad = {}, False
    for p in (game.get("participants") or []) if isinstance(game, dict) else []:
        if not isinstance(p, dict):
            continue
        pid = p.get("participantId")
        if isinstance(pid, int) and not isinstance(pid, bool) and p.get("teamId") in (100, 200):
            if pid in out:
                bad = True
            out[pid] = p
    for t in (100, 200):
        if sum(1 for p in out.values() if p["teamId"] == t) > 5:
            bad = True
    return out, bad


def _frames(timeline):
    fr = timeline.get("frames") if isinstance(timeline, dict) else None
    return [f for f in fr if isinstance(f, dict)] if isinstance(fr, list) else []


def _frame_at(frames, minute):
    """The frame for minute m (timestamp within 5 s of m:00), or None."""
    target = minute * 60000
    for f in frames:
        ts = _num(f.get("timestamp"))
        if ts is not None and abs(ts - target) <= 5000:
            return f
    return None


def _pf(frame, pid):
    if not frame or pid is None:
        return None
    pfs = frame.get("participantFrames")
    if not isinstance(pfs, dict):
        return None
    v = pfs.get(str(pid))
    return v if isinstance(v, dict) else None


def _pos(pf):
    p = pf.get("position") if pf else None
    if isinstance(p, dict) and _num(p.get("x")) is not None and _num(p.get("y")) is not None:
        return p["x"], p["y"]
    return None


def _events(frames):
    ev = []
    for f in frames:
        for e in f.get("events") or []:
            if isinstance(e, dict) and _num(e.get("timestamp")) is not None:
                ev.append(e)
    ev.sort(key=lambda e: (e["timestamp"], str(e.get("type"))))
    return ev


def _stat(p, key):
    """A numeric end-of-game stat, or None when it is missing (missing is never zero)."""
    st = p.get("stats") if isinstance(p.get("stats"), dict) else {}
    return _num(st.get(key))


def _epos(e):
    p = e.get("position")
    if isinstance(p, dict) and _num(p.get("x")) is not None and _num(p.get("y")) is not None:
        return p["x"], p["y"]
    return None


def _who(e, parts):
    out = []
    k = e.get("killerId")
    if k in parts:
        out.append(k)
    for a in e.get("assistingParticipantIds") or []:
        if a in parts and a not in out:
            out.append(a)
    return out


# =====================================================================================
# Step 0: role inference
# =====================================================================================

def _role_evidence(parts, frames):
    f10 = _frame_at(frames, 10)
    if f10 is None:                       # shorter timeline: last frame at or before 10:00
        cands = [f for f in frames if (_num(f.get("timestamp")) or 0) <= 10 * 60000 + 5000]
        f10 = cands[-1] if cands else None
    ev = {}
    for pid, p in parts.items():
        spells = (p.get("spell1Id"), p.get("spell2Id"))
        zones = {"top": 0, "mid": 0, "bot": 0, "jungle": 0}
        n = 0
        for m in POS_MINUTES:
            pos = _pos(_pf(_frame_at(frames, m), pid))
            if pos is None:
                continue
            z = zone_of(*pos)
            if z == "base":
                continue
            zones[z] += 1
            n += 1
        share = {k: (v / n if n else 0.0) for k, v in zones.items()}
        pf10 = _pf(f10, pid)
        lane_cs = _num(pf10.get("minionsKilled")) if pf10 else None
        jcs = _num(pf10.get("jungleMinionsKilled")) if pf10 else None
        if lane_cs is None:               # no frames: end-of-game totals as a fallback
            lane_cs = _stat(p, "totalMinionsKilled")
            jcs = _stat(p, "neutralMinionsKilled")
        item = _stat(p, "roleBoundItem")
        item_role = ROLE_ITEMS.get(item) or ("adc" if item in BOOTS else None)
        ev[pid] = {"team": p["teamId"], "smite": SMITE in spells, "share": share, "nframes": n,
                   "lane_cs": lane_cs or 0, "jcs": jcs or 0, "item_role": item_role}
    return ev


def infer_roles(game, timeline):
    """-> {participantId: {"role": str, "conf": float 0-1, "why": [codes]}}.
    Jungle from smite, jungle CS, the jungle role-quest item and position together; the other
    players of a team are solved as one assignment over top / mid / adc / support from minutes
    2-10 map position, lane CS and the role-quest item. With fewer than five players a role may
    stay empty. A team with more than five players gets no roles (the game is refused later).
    Never uses the client's lane/role fields (often NONE or wrong). Never raises on odd input."""
    parts, _ = _participants(game)
    ev = _role_evidence(parts, _frames(timeline))
    out = {}
    for team in (100, 200):
        pids = sorted(p for p, e in ev.items() if e["team"] == team)
        if not pids or len(pids) > 5:
            continue
        # jungle: evidence score per player
        top_jcs = max(ev[p]["jcs"] for p in pids)

        def jscore(p):
            e = ev[p]
            s = JG_SMITE * e["smite"] + JG_ITEM * (e["item_role"] == "jungle") + JG_POS * e["share"]["jungle"]
            if e["jcs"] >= JG_CS_MIN and e["jcs"] == top_jcs:
                s += JG_CS
            if e["item_role"] not in (None, "jungle"):
                s -= JG_ITEM / 2
            return s

        ranked = sorted(pids, key=lambda p: (-jscore(p), -ev[p]["jcs"], p))
        best = jscore(ranked[0])
        second = jscore(ranked[1]) if len(ranked) > 1 else 0.0
        jg = ranked[0] if (len(pids) == 5 or best >= JG_NEED) else None
        if jg is not None:
            why = []
            n_smite = sum(ev[p]["smite"] for p in pids)
            if n_smite == 0:
                why.append("no_smite")
            elif n_smite > 1:
                why.append("two_smite")
            if ev[jg]["item_role"] not in (None, "jungle"):
                why.append("item_conflict")
            conf = 0.3 + 0.67 * min(1.0, max(0.0, best - second) / 2.0)
            if best >= 3.0 and best - second >= 1.5:
                conf = 0.97
            out[jg] = {"role": "jungle", "conf": round(conf, 2), "why": why}
        rest = [p for p in pids if p != jg]
        if not rest:
            continue
        maxcs = max(max(ev[p]["lane_cs"] for p in rest), 1)

        def cost(p, role):
            e = ev[p]
            r = e["lane_cs"] / maxcs
            sh = e["share"]
            if role == "support":
                c = r + SUP_BOT_BIAS * (1 - sh["bot"])
            else:
                c = (1 - sh["bot" if role == "adc" else role]) + LOWCS_PENALTY * max(0.0, 0.5 - r) / 0.5
            if e["item_role"] == role:
                c -= ITEM_BONUS
            return c

        lane_roles = ("top", "mid", "adc", "support")
        options = sorted(((sum(cost(p, r) for p, r in zip(rest, perm)), perm)
                          for perm in itertools.permutations(lane_roles, len(rest))), key=lambda o: (o[0], o[1]))
        best_cost, best_perm = options[0]
        assign = dict(zip(rest, best_perm))
        for i, p in enumerate(rest):
            alt = [c for c, perm in options if perm[i] != best_perm[i]]
            margin = (min(alt) - best_cost) if alt else MARGIN_FULL
            conf = 0.3 + 0.68 * min(1.0, max(0.0, margin) / MARGIN_FULL)
            w = []
            if ev[p]["item_role"] and ev[p]["item_role"] != assign[p]:
                w.append("item_conflict")
            if ev[p]["nframes"] == 0:
                w.append("no_positions")
                conf = min(conf, 0.5)
            out[p] = {"role": assign[p], "conf": conf, "why": w}
        # lane swap: the support spent most of minutes 2-10 in one lane, and not in the adc's lane
        # (a roaming support is spread over the map and does not trigger this)
        sup = next((p for p in rest if assign[p] == "support"), None)
        adc = next((p for p in rest if assign[p] == "adc"), None)
        if sup is not None and adc is not None and ev[sup]["nframes"] and ev[adc]["nframes"]:
            ss, sa = ev[sup]["share"], ev[adc]["share"]
            dom_s = max(("top", "mid", "bot"), key=lambda z: (ss[z], z))
            dom_a = max(("top", "mid", "bot"), key=lambda z: (sa[z], z))
            if ss[dom_s] >= LANE_SWAP_SHARE and (dom_s != dom_a or dom_s != "bot"):
                for p in rest:
                    if assign[p] in ("top", "adc", "support"):
                        out[p]["conf"] = min(out[p]["conf"], LANE_SWAP_CAP)
                        out[p]["why"].append("lane_swap")
        for p in rest:
            out[p]["conf"] = round(out[p]["conf"], 2)
    return out


# =====================================================================================
# features
# =====================================================================================

def _interp_pos(frames, pid, t):
    """Linear interpolation of a player's position between the minute frames around t (weak)."""
    i = int(t // 60000)
    a = _pos(_pf(_frame_at(frames, i), pid))
    b = _pos(_pf(_frame_at(frames, i + 1), pid))
    if a and b:
        f = (t - i * 60000) / 60000
        return a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f
    return a or b


def _fights(kills):
    """Group champion kills into fights: <= 15 s after the previous kill and within 3000 units of it."""
    fights, cur, last = [], [], None
    for e in kills:
        p = _epos(e)
        if cur and last is not None and e["timestamp"] - last[0] <= FIGHT_GAP_MS and (
                p is None or last[1] is None or _dist(p, last[1]) <= FIGHT_DIST):
            cur.append(e)
        else:
            if cur:
                fights.append(cur)
            cur = [e]
        last = (e["timestamp"], p)
    if cur:
        fights.append(cur)
    return fights


def _team_total(parts, team, key):
    """Sum of a stat over a team, or None unless the team has five players who all have it."""
    vals = [_stat(p, key) for p in parts.values() if p["teamId"] == team]
    if len(vals) != 5 or any(v is None for v in vals):
        return None
    return sum(vals)


def _match_trades(enemy_epics, own_objs):
    """One-to-one: each enemy epic may be answered by one own objective in its window and each own
    objective answers at most one enemy epic. The number of answered epics is maximised (bipartite
    matching with augmenting paths); candidates are tried most valuable first, then closest in time,
    which decides which pairs are used but never lowers the count. -> number answered."""
    enemy = sorted(enemy_epics, key=lambda o: o["t"])
    cands = []
    for o in enemy:
        lo, hi = o["t"] + TRADE_WINDOW[0], o["t"] + TRADE_WINDOW[1]
        c = [i for i, x in enumerate(own_objs) if lo <= x["t"] <= hi]
        c.sort(key=lambda i: (-own_objs[i]["w"], abs(own_objs[i]["t"] - o["t"]), i))
        cands.append(c)
    match_own = {}

    def augment(e, seen):
        for i in cands[e]:
            if i in seen:
                continue
            seen.add(i)
            if i not in match_own or augment(match_own[i], seen):
                match_own[i] = e
                return True
        return False
    return sum(1 for e in range(len(enemy)) if augment(e, set()))


def features(game, timeline, roles, champ_info=None, me=None):
    """Raw per-player metrics. `roles` from infer_roles. `champ_info`: numeric champion id ->
    {"id": Data Dragon id, "tags": [...]} (optional). `me`: participantId of the local player
    (optional; only a boolean flag is kept). Reads no identity fields at all."""
    champ_info = champ_info or {}
    parts, bad_shape = _participants(game)
    frames = _frames(timeline)
    events = _events(frames)
    dur = parse_duration(game)
    minutes = dur / 60 if dur else 0
    remake = any(isinstance(p.get("stats"), dict) and p["stats"].get("gameEndedInEarlySurrender") is True
                 for p in parts.values())
    ver = game.get("gameVersion") if isinstance(game.get("gameVersion"), str) else ""
    meta = {"minutes": round(minutes, 2), "queue": _num(game.get("queueId")), "patch": ".".join(ver.split(".")[:2]),
            "remake": bool(remake), "bad_shape": bool(bad_shape), "frames": len(frames), "notes": []}
    team_of = {pid: p["teamId"] for pid, p in parts.items()}
    role_of = {pid: (roles.get(pid) or {}).get("role") for pid in parts}
    by_team_role = {}
    for pid, r in role_of.items():
        if r:
            by_team_role.setdefault((team_of[pid], r), []).append(pid)

    def opponent(pid):
        lst = by_team_role.get((300 - team_of[pid], role_of.get(pid))) or []
        return lst[0] if len(lst) == 1 and role_of.get(pid) else None

    kills = [e for e in events if e.get("type") == "CHAMPION_KILL" and e.get("victimId") in parts]
    # timeline completeness: frames reach the end and kill events agree with end-of-game K/D
    last_ts = max((_num(f.get("timestamp"), 0) for f in frames), default=0)
    frames_ok = bool(frames) and last_ts >= dur * 1000 - TIMELINE_SLACK_MS
    events_ok = True
    for pid, p in parts.items():
        k, d = _stat(p, "kills"), _stat(p, "deaths")
        ek = sum(1 for e in kills if e.get("killerId") == pid)
        ed = sum(1 for e in kills if e.get("victimId") == pid)
        if (k is not None and k != ek) or (d is not None and d != ed):
            events_ok = False
    timeline_ok = frames_ok and events_ok
    meta["timeline_ok"] = timeline_ok
    if not timeline_ok and frames is not None:
        meta["notes"].append({"k": "timeline_incomplete"})
    # a missing participant list is "unknown", not "nobody" [review #9]
    assists_known = all(isinstance(e.get("assistingParticipantIds"), list) for e in kills)
    obj_events = [e for e in events if e.get("type") in ("ELITE_MONSTER_KILL", "BUILDING_KILL")]
    obj_who_known = all(isinstance(e.get("assistingParticipantIds"), list) for e in obj_events)
    meta["assists_known"], meta["obj_who_known"] = assists_known, obj_who_known
    if timeline_ok and not assists_known:
        meta["notes"].append({"k": "assists_unknown"})
    if timeline_ok and not obj_who_known:
        meta["notes"].append({"k": "objective_participants_unknown"})

    fights = _fights(kills)
    fight_of = {}
    for i, f in enumerate(fights):
        for e in f:
            fight_of[id(e)] = i
    fight_result, fight_span = [], []
    for f in fights:
        c = {100: 0, 200: 0}
        for e in f:
            vt = team_of.get(e.get("victimId"))
            if vt in c:
                c[300 - vt] += 1
        fight_result.append(c)
        pos = [q for q in (_epos(e) for e in f) if q]
        cen = (sum(q[0] for q in pos) / len(pos), sum(q[1] for q in pos) / len(pos)) if pos else None
        fight_span.append((f[0]["timestamp"], f[-1]["timestamp"], cen))

    # objectives: each with the taking team, weight, time, position, participants
    objectives, unknown_monsters, last_horde = [], 0, {}
    for e in events:
        t = e.get("type")
        if t == "ELITE_MONSTER_KILL":
            kind = "ELDER_DRAGON" if e.get("monsterSubType") == "ELDER_DRAGON" else e.get("monsterType")
            if kind not in OBJ_WEIGHT:
                continue
            team = team_of.get(e.get("killerId"))
            if team is None:
                unknown_monsters += 1
                continue
            if kind == "HORDE":
                prev = last_horde.get(team)
                if prev is not None and e["timestamp"] - prev["t"] <= HORDE_BATCH_MS:
                    prev["who"].update(_who(e, parts))
                    prev["t"] = e["timestamp"]
                    continue
            o = {"team": team, "kind": kind, "w": OBJ_WEIGHT[kind], "t": e["timestamp"],
                 "pos": _epos(e), "who": set(_who(e, parts)), "epic": True}
            if kind == "HORDE":
                last_horde[team] = o
            objectives.append(o)
        elif t == "BUILDING_KILL":
            kind, owner = e.get("buildingType"), e.get("teamId")
            if kind not in OBJ_WEIGHT or owner not in (100, 200):
                continue
            objectives.append({"team": 300 - owner, "kind": kind, "w": OBJ_WEIGHT[kind], "t": e["timestamp"],
                               "pos": _epos(e), "who": set(_who(e, parts)), "epic": False})
    if unknown_monsters:
        meta["notes"].append({"k": "monster_no_killer", "n": unknown_monsters})

    def present(pid, o):
        if pid in o["who"]:
            return 1.0
        if o["pos"] is not None:
            q = _interp_pos(frames, pid, o["t"])
            if q and _dist(q, o["pos"]) <= PRESENT_RADIUS:
                return PRESENT_CREDIT
        return 0.0

    def death_cost_of(pid, team):
        """-> (cost-weighted number of deaths, (worst multiplier, time) or None)."""
        cost, worst = 0.0, None
        my_deaths = [e for e in kills if e.get("victimId") == pid]
        for j, e in enumerate(my_deaths):
            t, where = e["timestamp"], _epos(e)
            fi = fight_of.get(id(e))
            x = 1.0
            for o in objectives:
                if o["team"] == team or not (t <= o["t"] <= t + DEATH_OBJ_MS):
                    continue
                near = where is not None and o["pos"] is not None and _dist(where, o["pos"]) <= DEATH_OBJ_NEAR
                same_fight = False
                if fi is not None and o["pos"] is not None:
                    t0, t1, cen = fight_span[fi]
                    same_fight = (t0 - FIGHT_OBJ_MS[0] <= o["t"] <= t1 + FIGHT_OBJ_MS[1]
                                  and cen is not None and _dist(cen, o["pos"]) <= FIGHT_OBJ_DIST)
                if near or same_fight:
                    x *= DEATH_OBJ_X
                    break
            last_death = my_deaths[j - 1]["timestamp"] if j else -1
            if sum(1 for q in kills if q.get("killerId") == pid and last_death < q["timestamp"] < t) >= DEATH_BOUNTY_KILLS:
                x *= DEATH_BOUNTY_X
            if sum(1 for q in my_deaths[:j + 1] if t - q["timestamp"] <= DEATH_STREAK[1]) >= DEATH_STREAK[0]:
                x *= DEATH_STREAK_X
            if fi is not None and fight_result[fi][team] >= fight_result[fi][300 - team]:
                x *= DEATH_TRADE_X
            x = _clip(x, *DEATH_X_RANGE)
            cost += x
            if worst is None or x > worst[0]:
                worst = (x, t)
        return cost, worst

    dcost = {}
    if timeline_ok:
        for pid, p in parts.items():
            if _stat(p, "deaths") is not None:
                dcost[pid] = death_cost_of(pid, p["teamId"])
    team_cost = {}
    for t in (100, 200):
        members = [pid for pid, p in parts.items() if p["teamId"] == t]
        team_cost[t] = sum(dcost[q][0] for q in members) if len(members) == 5 and all(q in dcost for q in members) else None

    tt = {key: {t: _team_total(parts, t, key) for t in (100, 200)}
          for key in ("kills", "deaths", "goldEarned", "totalDamageDealtToChampions", "damageDealtToObjectives",
                      "damageSelfMitigated", "totalDamageTaken")}

    players = {}
    for pid in sorted(parts):
        p = parts[pid]
        team = p["teamId"]
        opp = opponent(pid)
        rinfo = roles.get(pid) or {}
        cnum = _num(p.get("championId"))
        info = champ_info.get(cnum) or {}
        tags = info.get("tags")
        m = {}
        na = set()                       # metrics with nothing to measure this game (not missing)
        # farming: lead at 10:00 and the change of the lead from 10:00 to 15:00
        a10, b10 = _pf(_frame_at(frames, 10), pid), _pf(_frame_at(frames, 10), opp)
        a15, b15 = _pf(_frame_at(frames, 15), pid), _pf(_frame_at(frames, 15), opp)
        for key, fld in (("gd", "totalGold"), ("xpd", "xp")):
            d10 = d15 = None
            if a10 and b10 and _num(a10.get(fld)) is not None and _num(b10.get(fld)) is not None:
                d10 = a10[fld] - b10[fld]
                m[key + "10"] = d10
            if a15 and b15 and _num(a15.get(fld)) is not None and _num(b15.get(fld)) is not None:
                d15 = a15[fld] - b15[fld]
            if d10 is not None and d15 is not None:
                m["gdinc" if key == "gd" else "xpinc"] = d15 - d10
        lane_cs, jg_cs = _stat(p, "totalMinionsKilled"), _stat(p, "neutralMinionsKilled")
        if minutes and lane_cs is not None and jg_cs is not None:
            m["cspm"] = (lane_cs + jg_cs) / minutes
        g = _stat(p, "goldEarned")
        if g is not None and tt["goldEarned"][team]:
            m["gold_sh"] = g / tt["goldEarned"][team]
        # fighting
        k, d, a_ = _stat(p, "kills"), _stat(p, "deaths"), _stat(p, "assists")
        tk = tt["kills"][team]
        if k is not None and a_ is not None and tk:
            m["kp"] = min(1.0, (k + a_) / tk)
        if a_ is not None and tk:
            m["ast_sh"] = min(1.0, a_ / tk)
        if tk == 0:
            na.update(("kp", "ast_sh"))
        dm = _stat(p, "totalDamageDealtToChampions")
        if dm is not None and tt["totalDamageDealtToChampions"][team]:
            m["dmg_sh"] = dm / tt["totalDamageDealtToChampions"][team]
        if timeline_ok and assists_known:
            won = lost = 0
            for i, f in enumerate(fights):
                if not any(e.get("killerId") == pid or e.get("victimId") == pid
                           or pid in (e.get("assistingParticipantIds") or []) for e in f):
                    continue
                c = fight_result[i]
                won += c[team] > c[300 - team]
                lost += c[team] < c[300 - team]
            if fights:
                m["fight_net"] = (won - lost) / max(5, len(fights))
            if opp:
                sk = sum(1 for e in kills if e["timestamp"] < SOLO_BEFORE_MS and e.get("killerId") == pid
                         and e.get("victimId") == opp and not e.get("assistingParticipantIds"))
                sd = sum(1 for e in kills if e["timestamp"] < SOLO_BEFORE_MS and e.get("killerId") == opp
                         and e.get("victimId") == pid and not e.get("assistingParticipantIds"))
                m["solo_net"] = sk - sd
        # map
        if timeline_ok:
            mine = [o for o in objectives if o["team"] == team]
            if not mine:
                na.add("obj_part")
            elif obj_who_known:
                m["obj_part"] = sum(o["w"] * present(pid, o) for o in mine) / sum(o["w"] for o in mine)
            epics = [o for o in objectives if o["epic"]]
            if epics:
                tot = sum(o["w"] for o in epics)
                if obj_who_known:
                    m["epic_part"] = sum(o["w"] * present(pid, o) for o in epics if o["team"] == team) / tot
                m["epic_team"] = sum(o["w"] for o in epics if o["team"] == team) / tot
            else:
                na.update(("epic_part", "epic_team"))
            enemy_epics = [o for o in epics if o["team"] != team]
            if enemy_epics:
                m["trade"] = _match_trades(enemy_epics, mine) / len(enemy_epics)
            else:
                na.add("trade")
        od = _stat(p, "damageDealtToObjectives")
        if od is not None and tt["damageDealtToObjectives"][team]:
            m["obj_dmg"] = od / tt["damageDealtToObjectives"][team]
        # survival: absolute (cost-weighted deaths per 10 min) and team-relative burden
        worst = None
        if minutes and pid in dcost:
            cost, worst = dcost[pid]
            m["death_cost"] = cost / minutes * 10
            na.add("death_rate")
        elif minutes and d is not None:
            m["death_rate"] = d / minutes * 10             # timeline incomplete: plain deaths, own key [review #10]
            na.add("death_cost")
        td = tt["deaths"][team]
        if DEATH_SH_MODE == "cost" and pid in dcost and team_cost[team] is not None:
            m["death_shc"] = (dcost[pid][0] + DEATH_SHC_SMOOTH[0]) / (team_cost[team] + DEATH_SHC_SMOOTH[1])
            na.add("death_sh")
        else:
            if d is not None and td is not None:
                m["death_sh"] = (d + DEATH_SH_SMOOTH[0]) / (td + DEATH_SH_SMOOTH[1])
            na.add("death_shc")
        # vision and utility
        if minutes:
            for key, fld in (("vspm", "visionScore"), ("wkpm", "wardsKilled"), ("cc_pm", "timeCCingOthers"),
                             ("heal_pm", "totalHeal")):
                v = _stat(p, fld)
                if v is not None:
                    m[key] = v / minutes
        mit, taken = _stat(p, "damageSelfMitigated"), _stat(p, "totalDamageTaken")
        if mit is not None and taken is not None and tt["damageSelfMitigated"][team] is not None \
                and tt["totalDamageTaken"][team] is not None:
            den = tt["damageSelfMitigated"][team] + tt["totalDamageTaken"][team]
            if den:
                m["tank_sh"] = (mit + taken) / den
        stats = p.get("stats") if isinstance(p.get("stats"), dict) else {}
        players[pid] = {
            "team": team, "cnum": cnum, "cid": info.get("id"), "tags": list(tags) if isinstance(tags, (list, tuple)) else None,
            "role": rinfo.get("role"), "roleConf": rinfo.get("conf", 0.0), "opp": opp, "me": pid == me,
            "win": stats.get("win") is True, "m": m, "na": sorted(na),
            "ctx": {"worst_death_t": worst[1] if worst and worst[0] > 1.0 else None},
        }
    return {"meta": meta, "players": players}


# =====================================================================================
# layer M: the site's lane data (same sign convention as laneFor in site/index.html)
# =====================================================================================

CID_RE = re.compile(r"[A-Za-z0-9]{1,40}")       # a Data Dragon champion id, as used in MetaBot links


def lane_for(lane_json, a, b):
    """MetaBot lane stats at 15:00 from champion a's side against b, or None.
    MetaBot prints every row from the OPPONENT's side: row b on a's page is b's lead over a.
    So b's page (row a) is already a's lead; a's own page (row b) needs the sign flipped.
    -> {"gd", "cs", "xp", "n"} (a minus b)."""
    if not isinstance(lane_json, dict) or not a or not b:
        return None

    def row(x, y):
        e = lane_json.get(x)
        r = e.get("r") if isinstance(e, dict) else None
        v = r.get(y) if isinstance(r, dict) else None
        return v if isinstance(v, list) and len(v) >= 4 else None

    fb, fa = row(b, a), row(a, b)
    neg = lambda v: None if _num(v) is None else -v
    # Source of the figures, for the page's link: "page" is the champion whose MetaBot page (table)
    # holds the row, "vs" the champion of the row, "raw_gd"/"raw_xp" the stored figures untouched.
    # As on MetaBot: raw is positive when "vs" (the row's champion) is ahead of "page" at 15:00.
    raw = lambda v: v if isinstance(v, (int, float)) and not isinstance(v, bool) else None
    if fb:
        return {"gd": _num(fb[0]), "cs": _num(fb[1]), "xp": _num(fb[2]), "n": _num(fb[3], 0),
                "page": b, "vs": a, "raw_gd": raw(fb[0]), "raw_xp": raw(fb[2])}
    if fa:
        return {"gd": neg(fa[0]), "cs": neg(fa[1]), "xp": neg(fa[2]), "n": _num(fa[3], 0),
                "page": a, "vs": b, "raw_gd": raw(fa[0]), "raw_xp": raw(fa[2])}
    return None


# =====================================================================================
# layer B: local reference
# =====================================================================================

def lane_pair_ok(pl, players):
    """The one test of whether a player's lane pair is valid: a single direct opponent and both
    role confidences >= LOW_CONF. Used by scoring and by the rows that enter the reference."""
    opp = players.get(pl["opp"]) if pl.get("opp") is not None else None
    return opp is not None and pl["roleConf"] >= LOW_CONF and opp["roleConf"] >= LOW_CONF


def scoreable(feats):
    meta = feats["meta"]
    return not meta["remake"] and not meta.get("bad_shape") and meta["minutes"] * 60 >= MIN_SECONDS


def metric_rows(feats, game_key):
    """Derived rows for the local store: one per scored player, keyed by a (salted) game hash.
    Only role, queue, patch, a 'me' flag and metric values rounded to 3 decimals; no champion,
    team side, name or id. Laning metrics only from valid lane pairs; class-gated metrics only for
    champions the gate admits (so e.g. tank_sh in mid is compared among tanky mids)."""
    if not scoreable(feats):
        return []
    meta, players = feats["meta"], feats["players"]
    rows = []
    for pid in sorted(players):
        pl = players[pid]
        if pl["role"] not in ROLES:
            continue
        ok_lane = lane_pair_ok(pl, players)
        m = {k: round(v, 3) for k, v in sorted(pl["m"].items())
             if k in METRICS and _applies(k, pl["role"], pl["tags"]) and (ok_lane or k not in LANE_METRICS)}
        rows.append({"g": game_key, "q": meta["queue"], "p": meta["patch"], "r": pl["role"], "me": bool(pl["me"]), "m": m})
    return rows


def build_reference(rows, queue, exclude=None):
    """Layer B from stored rows: same queue only, the game being scored excluded, and the local
    player's own rows excluded for their main role (the role they have most rows in).
    -> {"queue", "mainRole", "roles": {role: {"n": games, "m": {metric: {"med", "spread", "n": games}}}}}"""
    rows = [r for r in rows if isinstance(r, dict) and r.get("q") == queue and r.get("g") != exclude
            and r.get("r") in ROLES and isinstance(r.get("m"), dict)]
    mine = {}
    for r in rows:
        if r.get("me"):
            mine[r["r"]] = mine.get(r["r"], 0) + 1
    main = sorted(mine.items(), key=lambda kv: (-kv[1], kv[0]))[0][0] if mine else None
    out = {"queue": queue, "mainRole": main, "roles": {}}
    for role in ROLES:
        rr = [r for r in rows if r["r"] == role and not (role == main and r.get("me"))]
        mets = {}
        for key, spec in METRICS.items():
            have = [r for r in rr if _num(r["m"].get(key)) is not None]
            xs = [r["m"][key] for r in have]
            if len(xs) < MIN_REF_ROWS:
                continue
            med = 0.0 if spec["kind"] == "diff" else _median(xs)     # leads: centre 0 by symmetry
            spread = MAD_K * _median([abs(x - med) for x in xs])
            if spread <= 0:
                spread = MEANDEV_K * sum(abs(x - med) for x in xs) / len(xs)
            prior = PRIOR.get(key, {}).get(role)
            if prior:
                spread = max(spread, SPREAD_FLOOR * prior[1])
            if spread > 0:
                mets[key] = {"med": med, "spread": spread, "n": len({r["g"] for r in have})}
        out["roles"][role] = {"n": len({r["g"] for r in rr}), "m": mets}
    return out


# =====================================================================================
# scoring
# =====================================================================================

def shrink_weight(n):
    """[spec] w = n / (n + 30) on layer B, n = games that have this metric; n < 10: layer A only."""
    return 0.0 if n < TRIAL_N else n / (n + SHRINK_K)


def _applies(key, role, tags):
    spec = METRICS[key]
    if "only" in spec and role not in spec["only"]:
        return False
    if "cls" in spec:
        t = tags if tags else ROLE_DEFAULT_TAGS.get(role, ())
        return any(x in spec["cls"] for x in t)
    return True


def base_weights(role, usable):
    """Weights before the cap: (shared) role weight x weight inside the sub, renormalised over the
    kept sub-scores. A sub-score with no metric is dropped, one with exactly one metric counts at
    SINGLE_METRIC_SHARE of its role weight. -> {metric: weight} or None."""
    wts = ROLE_WEIGHTS[role]
    kept = [s for s in SUBS if usable.get(s)]
    if not kept:
        return None
    share = {s: wts[s] * (SINGLE_METRIC_SHARE if len(usable[s]) == 1 else 1.0) for s in kept}
    tot_w = sum(share.values())
    if tot_w <= 0:
        return None
    w = {}
    for s in kept:
        a_sum = sum(METRICS[k]["a"] for k in usable[s])
        for k in usable[s]:
            w[k] = share[s] / tot_w * METRICS[k]["a"] / a_sum
    return w


def _spread(w, keys, amount, capped):
    """Give `amount` to the uncapped metrics among keys in proportion to their weight. -> rest."""
    free = [k for k in keys if k not in capped and w[k] > 0]
    tot = sum(w[k] for k in free)
    if not free or tot <= 0:
        return amount
    for k in free:
        w[k] += amount * w[k] / tot
    return 0.0


def effective_weights(role, usable, cap_order=None):
    """Final metric weights in the total: base_weights, then no metric above METRIC_CAP. The excess
    of a capped metric goes first to the uncapped metrics of the SAME sub-score, and only what that
    sub-score cannot take goes to all other uncapped metrics (CAP_ORDER "sub_first"; "global" is the
    earlier rule: straight to all). Repeated until no metric is above the cap.
    -> {metric: weight} summing to 1, or None if the cap cannot be met (too few metrics)."""
    order = cap_order or CAP_ORDER
    w = base_weights(role, usable)
    if w is None or len(w) * METRIC_CAP < 1 - 1e-12:
        return None
    sub_of = {k: METRICS[k]["sub"] for k in w}
    capped = set()
    for _ in range(4 * len(w) + 4):
        over = [k for k in w if w[k] > METRIC_CAP + 1e-12]
        if not over:
            break
        rest = 0.0
        for k in over:
            excess = w[k] - METRIC_CAP
            w[k] = METRIC_CAP
            capped.add(k)
            if order == "sub_first":
                rest += _spread(w, [q for q in w if sub_of[q] == sub_of[k]], excess, capped)
            else:
                rest += excess
        if rest > 0 and _spread(w, list(w), rest, capped) > 1e-12:
            return None
    else:
        return None
    return w


def compose(weights, usable, zs):
    """Total and sub-scores from the same final weights. A sub-score is the weighted mean of its
    metrics with the final weights renormalised inside it, and reports its share of the total w;
    so total == sum over sub-scores of w x sub-score (no clipping can bite: |z| <= Z_CLIP).
    -> (total, {sub: (score, w)})."""
    total = 50 + SUB_SCALE * sum(weights[k] * zs[k] for k in weights)
    subs = {}
    for s in SUBS:
        keys = [k for k in usable.get(s, []) if k in weights]
        if not keys:
            continue
        W = sum(weights[k] for k in keys)
        if W > 0:
            sc = 50 + SUB_SCALE * sum(weights[k] / W * zs[k] for k in keys)
        else:                                          # role weight 0: show it with the weights inside the sub
            a_sum = sum(METRICS[k]["a"] for k in keys)
            sc = 50 + SUB_SCALE * sum(METRICS[k]["a"] / a_sum * zs[k] for k in keys)
        subs[s] = (sc, W)
    return total, subs


def _prior(key, role):
    return PRIOR.get(key, {}).get(role)


def refusal(meta):
    """-> why a game cannot be reviewed ("bad_shape", "remake", "short") or None."""
    if meta.get("bad_shape"):
        return "bad_shape"
    if meta.get("remake"):
        return "remake"
    if (meta.get("minutes") or 0) * 60 < MIN_SECONDS:
        return "short"
    return None


def score(feats, reference=None, lane_expect=None, debug=False):
    """-> {"v", "minutes", "queue", "patch", "refused", "winner", "teams": [[p x5], [p x5]],
    "notes", "cannot"}. Players are ordered top, jungle, mid, adc, support within each team.
    `reference` from build_reference (None: layer A only); `lane_expect`: {role: lane-<role>.json}.
    debug=True keeps the unrounded total ("_raw"), the metric z values ("_z") and the effective
    metric weights ("_w") for the audit."""
    meta = feats["meta"]
    lane_expect = lane_expect or {}
    reference = reference or {"roles": {}}
    players = feats["players"]
    notes = list(meta.get("notes") or [])
    res = {"v": 1, "minutes": meta["minutes"], "queue": meta["queue"], "patch": meta["patch"],
           "refused": None, "winner": None, "teams": [[], []], "notes": notes, "cannot": list(CANNOT_JUDGE)}
    for pl in players.values():
        if pl["win"]:
            res["winner"] = 0 if pl["team"] == 100 else 1
    # teams[0] is always teamId 100 (blue), teams[1] teamId 200 (red); said explicitly for the page
    res["sides"] = [{"side": "blue", "win": res["winner"] == 0}, {"side": "red", "win": res["winner"] == 1}]
    res["refused"] = refusal(meta)
    tier_note = False
    lane_why = {}
    order = lambda q: (players[q]["team"], ROLES.index(players[q]["role"]) if players[q]["role"] in ROLES else 9, q)
    for pid in sorted(players, key=order):
        pl = players[pid]
        out = {"cid": pl["cid"] if pl["cid"] else pl["cnum"], "role": pl["role"], "roleConf": pl["roleConf"],
               "me": bool(pl["me"]), "total": None, "sub": None, "plus": [], "minus": [], "flags": []}
        if res["refused"] is None and pl["role"] in ROLES:
            r, applied = _score_player(pl, players, reference, lane_expect, meta)
            lane_why[pid] = r["_lane_why"]
            if not debug:
                for k in ("_raw", "_z", "_w", "_sub", "_lane_why"):
                    r.pop(k, None)
            out.update(r)
            tier_note = tier_note or applied
        res["teams"][0 if pl["team"] == 100 else 1].append(out)
    if tier_note:
        notes.append({"k": "lane_expect_tier", "tier": "Emerald+", "src": "MetaBot.GG"})
    # "compared with" note for the local player: layer B counts once the role has TRIAL_N local games
    me_pid = next((q for q in players if players[q]["me"] and q in lane_why), None)
    mine = next((p for t in res["teams"] for p in t if p["me"] and p["total"] is not None), None)
    n_me = mine["total"]["n"] if mine else 0
    res["ref"] = {"layer": "A+B" if n_me >= TRIAL_N else "A", "n": n_me, "trial_n": TRIAL_N, "lane": None,
                  "lane_tier": "Emerald+"}
    if me_pid is not None:
        # "adjusted" only when an expectation was applied to at least one of my lane metrics
        res["ref"]["lane"] = "unadjusted" if lane_why[me_pid] else "adjusted"
        if lane_why[me_pid]:
            res["ref"]["lane_why"] = lane_why[me_pid]
    return res


def _lane_expectation(pl, opp, lane_expect, has_frames):
    """-> (expectation dict or None, reason code when not used)."""
    if not has_frames:
        return None, "lane_unadjusted:no_frames"
    if not pl["cid"] or not opp["cid"]:
        return None, "lane_unadjusted:no_champion_id"
    if pl["role"] not in lane_expect:
        return None, "lane_unadjusted:no_lane_data"
    e = lane_for(lane_expect.get(pl["role"]), pl["cid"], opp["cid"])
    if e is None:
        return None, "lane_unadjusted:no_pair"
    if (e["n"] or 0) < LANE_MIN_GAMES:
        return None, "lane_unadjusted:few_games"
    if e["gd"] is None and e["xp"] is None:
        return None, "lane_unadjusted:no_values"
    return e, None


def _score_player(pl, players, reference, lane_expect, meta):
    role = pl["role"]
    opp = players.get(pl["opp"]) if pl["opp"] is not None else None
    ok_lane = lane_pair_ok(pl, players)
    flags = []
    if opp is None:
        flags.append("no_opponent")
    elif not ok_lane:
        flags.append("low_role_conf")
    if not meta.get("timeline_ok", True):
        flags.append("timeline_incomplete")
    ref_role = (reference.get("roles") or {}).get(role) or {"n": 0, "m": {}}
    n_role = ref_role.get("n", 0)
    trial = n_role < TRIAL_N
    # layer M
    exp, applied = None, False
    lane_why = "no_opponent" if opp is None else (None if ok_lane else "low_role_conf")
    if ok_lane:
        has = any(k in pl["m"] for k in ("gd10", "gdinc", "xpd10", "xpinc"))
        exp, why = _lane_expectation(pl, opp, lane_expect, has)
        if why:
            flags.append(why)
            lane_why = why.split(":", 1)[1]
    src_ok = exp is not None and all(isinstance(exp.get(k), str) and CID_RE.fullmatch(exp[k]) for k in ("page", "vs")) \
        and {exp.get("page"), exp.get("vs")} == {pl["cid"], opp["cid"]}
    if exp is not None and not src_ok:
        flags.append("lane_source_unknown")           # adjustment may apply; no source to show, so no exp item
    # z per usable metric
    zs, detail, applicable = {}, {}, {s: 0.0 for s in SUBS}
    usable = {s: [] for s in SUBS}
    for key, spec in METRICS.items():
        if not _applies(key, role, pl["tags"]):
            continue
        x = pl["m"].get(key)
        if x is None and key in pl.get("na", ()):
            continue                                       # nothing to measure this game, not missing
        if spec.get("lane") and opp is None:
            continue                                       # no lane pair at all: laning does not apply
        applicable[spec["sub"]] += spec["a"]
        if x is None or (spec.get("lane") and not ok_lane):
            continue
        prior = _prior(key, role)
        if prior is None:
            continue
        ref_val = {}
        xa = x
        if exp is not None and key in ("gd10", "gdinc", "xpd10", "xpinc"):
            e15 = exp["gd" if key.startswith("gd") else "xp"]
            if e15 is not None:
                e = e15 * (LANE10_FROM_15 if key.endswith("10") else 1 - LANE10_FROM_15)
                xa = x - e
                # Only MetaBot's own figure and its page travel with the item (its terms: every shown
                # figure links to its source page and is not altered). The derived per-window
                # expectation `e` stays internal. raw > 0 means "vs" leads "page" at 15:00.
                if src_ok:
                    gdk = key.startswith("gd")
                    rv = exp.get("raw_gd" if gdk else "raw_xp")
                    if rv is not None:
                        ref_val["exp"] = {"src": "metabot", "page": exp["page"], "vs": exp["vs"], "role": role,
                                          "n": int(exp.get("n") or 0), "metric": "gd15" if gdk else "xp15", "raw": rv}
                applied = True
        if spec["kind"] == "diff":
            za = xa / prior[1]
        else:
            ox = opp["m"].get(key) if (opp is not None and ok_lane) else None
            if ox is not None and "cls" in spec and not _applies(key, opp["role"], opp["tags"]):
                ox = None                                  # a tank is not compared with a squishy opponent
            if ox is not None:
                za = (x - ox) / prior[2]
                ref_val["opp"] = round(ox, 4)
            else:
                za = (x - prior[0]) / prior[1]
                ref_val["prior"] = prior[0]
        rb = ref_role["m"].get(key)
        wk = shrink_weight(rb["n"]) if rb else 0.0
        zb = (xa - rb["med"]) / rb["spread"] if rb else 0.0
        if rb and spec["kind"] == "level" and wk > 0:
            ref_val["local"] = round(rb["med"], 4)
        z = _clip(spec.get("sign", 1) * (wk * zb + (1 - wk) * za), -Z_CLIP, Z_CLIP)
        zs[key] = z
        detail[key] = (x, ref_val, wk, rb["n"] if rb else 0)
        usable[spec["sub"]].append(key)
    if exp is not None and not applied:
        flags.append("lane_unadjusted:no_values")
    dropped = [s for s in SUBS if not usable[s] and applicable[s] > 0]
    for s in dropped:
        flags.append("dropped:" + s)
    for s in SUBS:
        if len(usable[s]) == 1:
            flags.append("half:" + s)
    weights = effective_weights(role, usable)
    wts = ROLE_WEIGHTS[role]
    # coverage: role-weighted share of applicable evidence actually used
    cov_num = sum(wts[s] * (sum(METRICS[k]["a"] for k in usable[s]) / applicable[s]) for s in SUBS if applicable[s] > 0)
    cov_den = sum(wts[s] for s in SUBS if applicable[s] > 0)
    coverage = cov_num / cov_den if cov_den else 0.0
    subs, sub_w = {}, {}
    total, composed = compose(weights, usable, zs) if weights is not None else (50.0, {})
    for s in SUBS:
        basis = {"n": len(usable[s]), "m": list(usable[s]), "half": len(usable[s]) == 1}
        if s not in composed:
            subs[s] = {"s": None, "lo": None, "hi": None, "w": 0.0, "basis": basis}
            continue
        sc, W = composed[s]
        sub_w[s] = W
        inner = {k: (weights[k] / W if W > 0 else METRICS[k]["a"] / sum(METRICS[q]["a"] for q in usable[s]))
                 for k in usable[s]}
        # band: reference size per metric, coverage, role confidence, game length
        u_ref = sum(inner[k] * math.hypot(U_LAYER_A * (1 - detail[k][2]),
                                          detail[k][2] * U_LAYER_B / math.sqrt(detail[k][3] + 1)) for k in usable[s])
        cov_s = sum(METRICS[k]["a"] for k in usable[s]) / applicable[s] if applicable[s] else 1.0
        lane_dep = s in ("farm", "fight")
        u2 = u_ref ** 2 + (U_COVERAGE * (1 - cov_s)) ** 2
        u2 += (U_ROLE * (1 - pl["roleConf"]) * (1.0 if lane_dep else 0.6)) ** 2 + _short_u(meta["minutes"]) ** 2
        if lane_dep and not ok_lane:
            u2 += U_NO_LANE ** 2
        half = SUB_SCALE * math.sqrt(u2)
        sc = _clip(sc, 0, 100)
        subs[s] = {"s": round(sc), "lo": round(_clip(sc - half, 0, 100)), "hi": round(_clip(sc + half, 0, 100)),
                   "w": round(W, 3), "basis": basis, "_s": sc, "_half": half}
    if weights is None:
        half = SUB_SCALE
    else:
        total = _clip(total, 0, 100)
        half = TOTAL_BAND_CORR * sum(sub_w[s] * subs[s]["_half"] for s in sub_w)
    withheld = coverage < MIN_COVERAGE or weights is None
    if withheld:
        flags.append("thin_evidence")
    tot = {"s": None if withheld else round(total), "lo": round(_clip(total - half, 0, 100)),
           "hi": round(_clip(total + half, 0, 100)), "trial": trial, "n": n_role, "cov": round(coverage, 2)}
    if withheld:
        tot["withheld"] = "thin_evidence"
    contribs = []
    for k in (weights or {}):
        x, ref_val, _, _ = detail[k]
        c = {"m": k, "sub": METRICS[k]["sub"], "v": round(x, 4), "pts": round(SUB_SCALE * weights[k] * zs[k], 2)}
        c.update(ref_val)
        if k == "death_cost" and pl["ctx"].get("worst_death_t") is not None:
            c["t"] = _mmss(pl["ctx"]["worst_death_t"])
        contribs.append(c)
    plus = sorted([c for c in contribs if c["pts"] > 0], key=lambda c: (-c["pts"], c["m"]))[:3]
    minus = sorted([c for c in contribs if c["pts"] < 0], key=lambda c: (c["pts"], c["m"]))[:3]
    sub_out = {k: {x: v[x] for x in ("s", "lo", "hi", "w", "basis")} for k, v in subs.items()}
    if not applied and lane_why is None:
        lane_why = "not_applied"
    return ({"total": tot, "sub": sub_out, "plus": plus, "minus": minus, "flags": flags,
             "_lane_why": lane_why, "_raw": total, "_z": zs, "_w": weights or {},
             "_sub": {k: (v["_s"], sub_w[k]) for k, v in subs.items() if "_s" in v}}, applied)


def _short_u(minutes):
    for limit in sorted(U_SHORT):
        if minutes < limit:
            return U_SHORT[limit]
    return 0.0


def metric_swing_bound(weights):
    """[spec fairness 5] Total points one metric can move the total from one clip to the other:
    100 x its effective weight (SUB_SCALE x 2 x Z_CLIP = 100). Never above 100 x METRIC_CAP."""
    return max(weights.values()) * SUB_SCALE * 2 * Z_CLIP if weights else 0.0
