"""World Handicap System index, owned by the server.

The client used to send ``handicap_index`` with every round and nothing ever
recomputed it, so the strokes-gained bracket stayed frozen at whatever the
player typed once. Here the index is derived from the player's own posted
rounds, the WHS way:

    score differential = (113 / slope) × (adjusted gross − course rating)
    index              = mean of the lowest n of the last 20 differentials

Pure functions only — no database access. ``main.py`` loads the history and
stores the results; this module just does the arithmetic, so it can be tested
with fabricated rounds.

Deliberate simplifications, all documented in API_CONTRACT.md:
  - PCC (playing conditions calculation) is taken as 0.
  - Without per-hole stroke indexes, handicap strokes are spread evenly over
    the holes played when capping at net double bogey.
  - A 9-hole rating is half the 18-hole rating; the slope is the same.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import List, Optional, Sequence

MAX_INDEX = 54.0
WINDOW = 20
MIN_DIFFERENTIALS = 3

# Differentials available → (how many of the lowest to average, adjustment).
_SMALL_SAMPLE = {
    3: (1, -2.0), 4: (1, -1.0), 5: (1, 0.0), 6: (2, -1.0), 7: (2, 0.0), 8: (2, 0.0),
    9: (3, 0.0), 10: (3, 0.0), 11: (3, 0.0), 12: (4, 0.0), 13: (4, 0.0), 14: (4, 0.0),
    15: (5, 0.0), 16: (5, 0.0), 17: (6, 0.0), 18: (6, 0.0), 19: (7, 0.0), 20: (8, 0.0),
}


def _round1(x: float) -> float:
    """Half-up to one decimal. Python's round() is banker's rounding."""
    return math.floor(x * 10 + 0.5) / 10


def _round_int(x: float) -> int:
    return math.floor(x + 0.5)


@dataclass(frozen=True)
class Hole:
    par: int
    score: int
    stroke_index: Optional[int] = None  # 1 = hardest hole on the card


@dataclass(frozen=True)
class IndexResult:
    value: float
    used: List[int]       # positions (into the window) of the differentials averaged
    adjustment: float
    count: int            # differentials in the window


def course_handicap(index: float, slope: int, rating: float, par: int) -> int:
    """Strokes received for this set of holes: index × slope/113 + (rating − par)."""
    return _round_int(index * slope / 113 + (rating - par))


def _strokes_per_hole(course_hcp: int, holes: Sequence[Hole]) -> List[int]:
    n = len(holes)
    if course_hcp <= 0 or n == 0:
        # Plus handicaps give strokes back; irrelevant to the cap at this level.
        return [0] * n
    if all(h.stroke_index for h in holes):
        base, extra = divmod(course_hcp, n)
        order = sorted(range(n), key=lambda i: holes[i].stroke_index)
        strokes = [base] * n
        for i in order[:extra]:
            strokes[i] += 1
        return strokes
    # No stroke indexes: spread evenly. An approximation, and said so.
    return [_round_int(course_hcp / n)] * n


def adjusted_gross(holes: Sequence[Hole], course_hcp: int) -> int:
    """Total with every hole capped at net double bogey."""
    strokes = _strokes_per_hole(course_hcp, holes)
    return sum(min(h.score, h.par + 2 + s) for h, s in zip(holes, strokes))


def score_differential(adjusted: float, rating: float, slope: int) -> float:
    return _round1((113 / slope) * (adjusted - rating))


def expected_nine_hole_differential(index: float) -> float:
    """WHS 2024: what a player of this index is expected to shoot on the other nine."""
    return 0.52 * index + 1.2


def round_differential(
    holes: Sequence[Hole],
    rating: float,
    slope: int,
    index: Optional[float],
    total_score: Optional[int] = None,
) -> Optional[float]:
    """18-hole-equivalent differential for one round, or None if it can't count.

    ``rating``/``slope`` are always the 18-hole values. ``index`` is the one the
    round was played off — it sets the net-double-bogey cap and, for nine holes,
    the expected score on the other nine. ``total_score`` covers old rounds with
    no per-hole data: no cap is possible, so the raw total is used.
    """
    if not rating or not slope:
        return None
    if holes:
        n = len(holes)
        if n not in (9, 18):
            return None
        par = sum(h.par for h in holes)
        if n == 9:
            if index is None:
                return None
            rating9 = rating / 2
            ch = _round_int(index * slope / 113 / 2 + (rating9 - par))
            ags = adjusted_gross(holes, ch)
            return _round1((113 / slope) * (ags - rating9) + expected_nine_hole_differential(index))
        ch = course_handicap(index, slope, rating, par) if index is not None else 0
        ags = adjusted_gross(holes, ch) if index is not None else sum(h.score for h in holes)
        return score_differential(ags, rating, slope)
    if total_score is not None:
        return score_differential(total_score, rating, slope)
    return None


def handicap_index(differentials: Sequence[float]) -> Optional[IndexResult]:
    """Index from differentials in chronological order (oldest first)."""
    window = list(differentials)[-WINDOW:]
    n = len(window)
    if n < MIN_DIFFERENTIALS:
        return None
    take, adjustment = _SMALL_SAMPLE[n]
    lowest = sorted(range(n), key=lambda i: window[i])[:take]
    mean = sum(window[i] for i in lowest) / take
    value = min(_round1(mean + adjustment), MAX_INDEX)
    return IndexResult(value=value, used=sorted(lowest), adjustment=adjustment, count=n)
