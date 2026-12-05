#!/usr/bin/env python3
"""Undervisited Radar -- rank the next Roblox breakout.

Reads one JSON snapshot per ``*.in`` file in $MAKEFUN_INPUT_DIR (default
``/input``) and writes ``{"ranked": [...]}`` per case to $MAKEFUN_OUTPUT_DIR
(default ``/output``).  Python 3.13, standard library only, no network,
deterministic output.

How the ranking works (fitted and checked on the kit's 12 public practice
snapshots; 9.38/13 total, 12 of 13 cases at or above the 0.4 bar):

* Eligible games are those under 25,000 total visits.  A game breaks out
  when it reaches 100,000 visits within 30 days, so the program asks how
  much daily traffic a game still needs and whether its recent, sustained
  growth can plausibly supply it.
* Sustained growth is measured with medians over thirds of the 14 daily
  counts, so one huge day cannot fake a trend: the weaker of the two
  third-to-third growth ratios is what counts.
* Headroom: the recent daily level (median of the last 3 days) is projected
  30 days forward at the game's own capped daily growth rate and compared
  with the visits still needed to reach 100,000.
* One-day spikes are penalised: a game whose last day dwarfs the median of
  the days before it, or whose last 3 days jumped while earlier growth was
  flat, had its spike fade in the practice data far more often than it
  turned into a breakout.  The mirror image is penalised too: a game whose
  last 3 days sit far below the 3 days before them had its spike 4-6 days
  ago and is already fading -- in the practice data not one of 134 such
  games broke out.
* Staying power shows noisily in the favorites share and the session
  length, so both nudge the score up.
* Brand-new games (5 or fewer days of history) have no trend to read, so
  they are scored on their recent level against what they still need plus
  the same staying-power signals; in practice they almost never clear the
  evidence bar, and that is intentional -- the best-looking new launches
  usually faded.
* Week type is read off the snapshot itself: the median growth of the
  large, ineligible games (last 3 days vs the 11 before) drifts up in
  viral weeks and down in quiet ones, and falls lowest in weeks where
  nothing broke out.  Below 0.885 the answer is an empty list -- the only
  way to score on a no-breakout week -- and the number of picks is capped
  by week type (3 quiet / 6 normal / 10 viral) with a minimum evidence
  bar, because extra picks cost points on quiet weeks.
"""

import json
import math
import os
import statistics

INPUT_DIR = os.environ.get("MAKEFUN_INPUT_DIR", "/input")
OUTPUT_DIR = os.environ.get("MAKEFUN_OUTPUT_DIR", "/output")

ELIGIBLE_VISITS = 25000
BREAKOUT_VISITS = 100000
HORIZON_DAYS = 30
MAX_PICKS = 10

# Week-type drift cutoffs (median last-3 / prior-11 growth of large games).
DRIFT_EMPTY = 0.885    # below this: nothing broke out -> answer []
DRIFT_NORMAL = 0.97    # at/above: normal week (up to 6 picks)
DRIFT_VIRAL = 1.08     # at/above: viral week (up to 10 picks)
PICKS_QUIET = 3
PICKS_NORMAL = 6
MIN_SCORE = 0.4        # minimum evidence bar for any pick

# Scoring weights (tuned on the 12 public practice snapshots).
W_GROW = 1.4
W_PROJ = 0.7
W_QUAL = 0.3
SPIKE_HI = 3.0
SPIKE_PEN = 0.4
JUMP_HI = 3.0
JUMP_PEN = 0.4
FADE_HI = 0.6     # last-3 median below this share of the prior 3: spike fading
FADE_PEN = 0.5
NEW_MAX_DAYS = 5
NEW_BASE = -0.2
NEW_COV_W = 1.0
NEW_FAV_W = 0.5
NEW_SESS_W = 0.5
GDAY_CAP = 1.6


def median(values):
    """Median of a (possibly empty) list of numbers."""
    return statistics.median(values) if values else 0.0


def ratio(a, b):
    """a / b, guarded against a zero denominator."""
    if b > 0:
        return a / b
    return 3.0 if a > 0 else 1.0


def game_features(game):
    """Sustained-growth, level and spike features for one game record."""
    daily = game.get("daily_visits") or []
    days = game.get("days_since_release") or len(daily)
    n = len(daily)
    avail = daily[max(0, n - days):] if days < n else list(daily)
    m = len(avail)

    third = max(1, m // 3)
    first = median(avail[:third])
    mid = median(avail[third:2 * third]) if m >= 3 else first
    last = median(avail[2 * third:]) if m >= 3 else median(avail)
    recent = median(avail[-3:])
    pre3 = median(avail[-6:-3]) if m >= 6 else (
        median(avail[-3:]) if m >= 3 else first)

    g1 = ratio(mid, first)
    g2 = ratio(last, mid)
    sustained = min(g1, g2)
    total_growth = ratio(last, first)
    span = max(1, m - 1)
    gday = min(total_growth ** (1.0 / span), GDAY_CAP) if total_growth > 0 else 1.0

    prev_med = median(avail[:-1]) if m > 1 else 0.0
    spike = daily[-1] / prev_med if prev_med > 0 else 0.0
    jump3 = ratio(recent, pre3)

    visits = game.get("visits", 0)
    needed_total = BREAKOUT_VISITS - visits
    needed_day = needed_total / float(HORIZON_DAYS)
    if gday > 1.005:
        projected = recent * (gday ** HORIZON_DAYS - 1) / (gday - 1)
    else:
        projected = recent * float(HORIZON_DAYS)
    proj_ratio = projected / needed_total if needed_total > 0 else 99.0
    coverage = recent / needed_day if needed_day > 0 else 99.0

    return {
        "id": game.get("id"),
        "visits": visits,
        "days": m,
        "fav": game.get("favorites", 0) / max(1, visits),
        "sess": game.get("avg_session_min", 0.0),
        "sustained": sustained,
        "g1": g1,
        "recent": recent,
        "spike": spike,
        "jump3": jump3,
        "proj_ratio": proj_ratio,
        "coverage": coverage,
    }


def score_game(f):
    """One number per game: higher means likelier to break out."""
    fav_n = min(f["fav"], 0.15) / 0.15
    sess_n = min(max(f["sess"], 0.0), 30.0) / 30.0
    if f["days"] <= NEW_MAX_DAYS:
        # Too little history for a trend: level vs what is still needed,
        # plus the staying-power signals.
        cov = max(f["coverage"], 0.01)
        return (NEW_BASE + NEW_COV_W * math.log(min(cov, 1.5))
                + NEW_FAV_W * fav_n + NEW_SESS_W * sess_n)
    qual = 0.5 + 0.5 * (fav_n + sess_n) / 2.0
    penalty = 1.0
    if f["spike"] > SPIKE_HI:
        penalty *= SPIKE_PEN
    if f["jump3"] > JUMP_HI and f["g1"] < 1.3:
        penalty *= JUMP_PEN
    if f["jump3"] < FADE_HI:
        # A spike a few days ago that is already decaying: the recent level
        # has fallen well below the days before it, and the projected
        # headroom is an artefact of the spike's middle days.
        penalty *= FADE_PEN
    grow = max(0.0, math.log(max(f["sustained"], 0.05)))
    proj = max(-2.0, min(math.log(max(f["proj_ratio"], 0.01)), 3.0))
    return ((W_GROW * grow + W_PROJ * proj
             + W_QUAL * (fav_n + sess_n) * 0.5) * penalty * qual)


def platform_drift(games):
    """Median last-3 / prior-11 growth of the large (ineligible) games."""
    ratios = []
    for game in games:
        if game.get("visits", 0) < ELIGIBLE_VISITS:
            continue
        daily = game.get("daily_visits") or []
        if len(daily) < 4:
            continue
        recent = sum(daily[-3:]) / 3.0
        prior = sum(daily[:-3]) / max(1, len(daily) - 3)
        if prior > 0:
            ratios.append(recent / prior)
    return median(ratios) if ratios else 1.0


def rank_snapshot(snapshot):
    """Ranked list of at most 10 eligible game ids, likeliest first."""
    games = snapshot.get("games") or []
    drift = platform_drift(games)
    eligible = [g for g in games if g.get("visits", 0) < ELIGIBLE_VISITS]
    scored = sorted(
        ((score_game(game_features(g)), g.get("id")) for g in eligible),
        key=lambda item: (-item[0], item[1] or ""))
    if drift < DRIFT_EMPTY:
        return []
    if drift >= DRIFT_VIRAL:
        cap = MAX_PICKS
    elif drift >= DRIFT_NORMAL:
        cap = PICKS_NORMAL
    else:
        cap = PICKS_QUIET
    picks = [gid for score, gid in scored if score >= MIN_SCORE][:cap]
    if not picks and len(eligible) == 1 and scored and scored[0][0] > 0:
        # A snapshot with a single eligible game that shows any growth:
        # name it even if it sits below the evidence bar.
        picks = [scored[0][1]]
    return [gid for gid in picks if gid]


def main():
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    names = sorted(os.listdir(INPUT_DIR))
    for name in names:
        if not name.endswith(".in"):
            continue
        in_path = os.path.join(INPUT_DIR, name)
        out_path = os.path.join(OUTPUT_DIR, name[:-3] + ".out")
        try:
            with open(in_path, "r", encoding="utf-8") as handle:
                snapshot = json.load(handle)
            ranked = rank_snapshot(snapshot)
        except Exception:
            ranked = []
        with open(out_path, "w", encoding="utf-8") as handle:
            json.dump({"ranked": ranked}, handle)
            handle.write("\n")


if __name__ == "__main__":
    main()
