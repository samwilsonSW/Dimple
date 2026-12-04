"""Profile analytics (app/core/profile_stats.py). Offline, fabricated rows."""
from app.core.handicap import handicap_index, score_differential
from app.core.profile_stats import blow_ups, index_history, next_target, scoring_by_par, strokes_gained_summary

DIFFS = [31.1, 30.5, 32.1, 35.9, 26.0, 30.7]  # the Dec 2026 back-fill: index 27.3


def test_index_history_is_null_until_three_differentials():
    rounds = [{"id": i, "round_date": f"2026-0{i}-01", "score_differential": d} for i, d in enumerate(DIFFS, 1)]
    hist = [h["index"] for h in index_history(rounds)]
    assert hist[:2] == [None, None]
    assert hist[-1] == 27.3


def test_round_without_differential_carries_index_forward():
    rounds = [{"id": i, "round_date": "x", "score_differential": d} for i, d in enumerate([30.0, 28.0, 29.0, None], 1)]
    hist = [h["index"] for h in index_history(rounds)]
    assert hist[2] == hist[3] == 26.0


def test_next_target_is_the_highest_score_that_lowers_the_index():
    current = handicap_index(DIFFS).value
    t = next_target(DIFFS, current, 71.4, 120)
    assert t["new_index"] < current
    # one stroke worse must not lower it
    worse = handicap_index(DIFFS + [score_differential(t["score"] + 1, 71.4, 120)]).value
    assert worse >= current


def test_next_target_needs_an_index_and_tees():
    assert next_target(DIFFS, None, 71.4, 120) is None
    assert next_target(DIFFS, 27.3, None, 120) is None


def test_strokes_gained_scales_nine_holes_to_eighteen_and_names_the_weakest():
    stats = [
        {"round_id": 1, "sg_driving": 1.0, "sg_approach": -10.0, "sg_short": 0.0, "sg_putting": -2.0},
        {"round_id": 2, "sg_driving": 1.0, "sg_approach": -5.0, "sg_short": -1.0, "sg_putting": -2.0},  # 9 holes
        {"round_id": 3, "sg_driving": None, "sg_approach": -20.0, "sg_short": None, "sg_putting": -9.0},  # pre-split: skipped
    ]
    s = strokes_gained_summary(stats, {1: 18, 2: 9})
    assert s["rounds"] == 2
    assert s["approach"] == -10.0 and s["driving"] == 1.5
    assert s["weakest"] == "approach"


def test_no_complete_rounds_means_no_summary():
    assert strokes_gained_summary([{"round_id": 1, "sg_driving": None, "sg_approach": -1, "sg_short": None, "sg_putting": 0}], {}) is None


def test_blow_ups_and_capped_last_round():
    holes = [
        {"round_id": 1, "par": 4, "score": 8},   # +2 beyond double
        {"round_id": 1, "par": 3, "score": 5},   # exactly double: counts, costs 0
        {"round_id": 1, "par": 5, "score": 6},
        {"round_id": 0, "par": 4, "score": 4},
    ]
    b = blow_ups(holes, {"id": 1, "round_date": "2026-10-18"})
    assert (b["double_or_worse"], b["strokes_beyond_double"], b["holes"]) == (2, 2, 4)
    assert b["last_round"]["score"] == 19 and b["last_round"]["capped_score"] == 17


def test_scoring_by_par():
    holes = [{"par": 3, "score": 4}, {"par": 3, "score": 5}, {"par": 5, "score": 7}]
    assert scoring_by_par(holes) == [
        {"par": 3, "holes": 2, "avg_to_par": 1.5},
        {"par": 5, "holes": 1, "avg_to_par": 2.0},
    ]
