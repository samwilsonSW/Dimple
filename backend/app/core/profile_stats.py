"""Profile analytics: what the Profile screen (and the coach) show a player.

Pure functions over already-loaded rows — ``main.py`` does the querying. Each
function takes plain dicts shaped like the Supabase rows so tests can feed
fabricated data.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence

from app.core.handicap import handicap_index, score_differential

SG_CATEGORIES = ("driving", "approach", "short", "putting")
SG_WINDOW = 5


def index_history(rounds: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Index after each round, oldest first. ``rounds`` sorted by date.

    A round without a differential leaves the index where it was.
    """
    diffs: List[float] = []
    out = []
    for r in rounds:
        if r.get("score_differential") is not None:
            diffs.append(float(r["score_differential"]))
        result = handicap_index(diffs)
        out.append({
            "round_id": r["id"],
            "round_date": r["round_date"],
            "index": result.value if result else None,
        })
    return out


def next_target(
    differentials: Sequence[float], current: Optional[float], rating: Optional[float], slope: Optional[int]
) -> Optional[Dict[str, Any]]:
    """Highest whole score at these tees that would lower ``current``.

    Assumes no hole exceeds net double bogey, so the gross is the adjusted gross.
    """
    if current is None or not rating or not slope:
        return None
    best = None
    for score in range(int(rating) - 15, int(rating) + 60):
        result = handicap_index(list(differentials) + [score_differential(score, rating, slope)])
        if result and result.value < current:
            best = {"score": score, "new_index": result.value}
        else:
            break
    return best


def strokes_gained_summary(stats: Sequence[Dict[str, Any]], holes_by_round: Dict[Any, int]) -> Optional[Dict[str, Any]]:
    """Mean of each SG category over the last 5 complete rounds, per 18 holes.

    ``stats`` are round_stats rows (newest first) carrying ``round_id`` and
    ``sg_driving``/``sg_approach``/``sg_short``/``sg_putting``.
    """
    complete = [s for s in stats if all(s.get(f"sg_{c}") is not None for c in SG_CATEGORIES)][:SG_WINDOW]
    if not complete:
        return None
    totals = {c: 0.0 for c in SG_CATEGORIES}
    for s in complete:
        holes = holes_by_round.get(s["round_id"]) or 18
        scale = 18 / holes
        for c in SG_CATEGORIES:
            totals[c] += float(s[f"sg_{c}"]) * scale
    means = {c: round(totals[c] / len(complete), 1) for c in SG_CATEGORIES}
    return {"rounds": len(complete), "per_18": True, **means, "weakest": min(SG_CATEGORIES, key=lambda c: means[c])}


def blow_ups(holes: Sequence[Dict[str, Any]], latest_round: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Holes at double bogey or worse, and what they cost beyond double."""
    if not holes:
        return None
    bad = [h for h in holes if h["score"] >= h["par"] + 2]
    out: Dict[str, Any] = {
        "holes": len(holes),
        "double_or_worse": len(bad),
        "rate": round(len(bad) / len(holes), 2),
        "strokes_beyond_double": sum(h["score"] - (h["par"] + 2) for h in bad),
        "last_round": None,
    }
    if latest_round:
        rh = [h for h in holes if h["round_id"] == latest_round["id"]]
        if rh:
            out["last_round"] = {
                "round_id": latest_round["id"],
                "round_date": latest_round["round_date"],
                "score": sum(h["score"] for h in rh),
                "capped_score": sum(min(h["score"], h["par"] + 2) for h in rh),
            }
    return out


def scoring_by_par(holes: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out = []
    for par in (3, 4, 5):
        ph = [h for h in holes if h["par"] == par]
        if ph:
            out.append({
                "par": par,
                "holes": len(ph),
                "avg_to_par": round(sum(h["score"] - par for h in ph) / len(ph), 2),
            })
    return out
