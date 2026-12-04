"""Coach player context (app/core/coach_context.py). Offline, fabricated rows."""
from datetime import date

from app.core.coach_context import coach_guidance, format_player_context, round_line

FRONT_NINE = [{"round_id": 1, "hole_number": n, "par": 4, "score": 6} for n in range(1, 10)]


def profile(index=27.3, source="computed"):
    return {
        "settings": None,
        "handicap": {"index": index, "source": source, "low_index": 26.0, "history": [],
                     "next_target": {"course_name": "Shadow Hills", "tee_name": "White", "score": 101, "new_index": 27.0}},
        "rounds_count": 2,
        "strokes_gained": {"rounds": 1, "per_18": True, "driving": 1.2, "approach": -12.1, "short": -0.6,
                           "putting": -4.5, "weakest": "approach"},
        "blow_ups": {"holes": 9, "double_or_worse": 9, "rate": 1.0, "strokes_beyond_double": 0,
                     "last_round": {"round_id": 1, "round_date": "2026-08-28", "score": 54, "capped_score": 54}},
        "scoring_by_par": [{"par": 4, "holes": 9, "avg_to_par": 2.0}],
    }


def test_nine_hole_round_is_labelled_as_nine_holes():
    line = round_line({"round_date": "2026-08-28", "course": {"name": "Canyon"}}, FRONT_NINE, {"total_score": 54})
    assert "9 holes (front nine)" in line and "+18 vs par 36" in line


def test_round_without_hole_data_says_so():
    line = round_line({"round_date": "2026-07-12", "course": {"name": "Canyon"}, "tee_rating": 70.5,
                       "tee_slope": 118, "tee_name": "White", "rating_estimated": True}, [], {"total_score": 103})
    assert "hole-by-hole not recorded" in line and "(tees assumed)" in line and "vs par" not in line


def test_context_carries_handicap_target_and_weakest():
    data = {"rounds": [{"id": 1, "round_date": "2026-08-28", "course": {"name": "Canyon"}}],
            "stats": [{"round_id": 1, "total_score": 54}], "holes": FRONT_NINE}
    ctx = format_player_context(profile(), data)
    assert "Handicap index: 27.3" in ctx
    assert "101 or better at Shadow Hills (White tees)" in ctx
    assert "Weakest: approach" in ctx
    assert "RECENT ROUNDS" in ctx and "9 holes (front nine)" in ctx


def test_self_reported_index_is_labelled():
    ctx = format_player_context(profile(source="provided"), {"rounds": [], "stats": [], "holes": []})
    assert "self-reported" in ctx


def test_guidance_dates_and_levels_advice():
    g = coach_guidance(profile(), date(2026, 12, 4))
    assert "Today is 2026-12-04" in g
    assert "avoiding double bogeys" in g          # high handicapper
    assert "25-handicap baseline" in g            # SG caveat above 25
    low = coach_guidance(profile(index=8.0), date(2026, 12, 4))
    assert "avoiding double bogeys" not in low and "25-handicap baseline" not in low


def test_guidance_without_profile_still_has_date():
    assert coach_guidance(None, date(2026, 12, 4)).startswith("Today is 2026-12-04")
