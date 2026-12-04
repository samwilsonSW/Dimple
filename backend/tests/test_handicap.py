"""WHS handicap arithmetic (app/core/handicap.py). Offline, no database."""
from app.core.handicap import (
    Hole,
    adjusted_gross,
    course_handicap,
    handicap_index,
    round_differential,
    score_differential,
)

PARS = [5, 4, 3, 4, 5, 3, 4, 4, 4, 4, 5, 4, 3, 5, 4, 4, 3, 4]  # Shadow Hills, par 72


def card(scores, pars=PARS):
    return [Hole(par=p, score=s) for p, s in zip(pars, scores)]


def test_score_differential_matches_hand_calculation():
    # 99 on Shadow Hills whites (71.4 / 120): 113/120 × 27.6 = 25.99
    assert score_differential(99, 71.4, 120) == 26.0


def test_course_handicap():
    # 29.0 × 120/113 + (71.4 − 72) = 30.2 → 30
    assert course_handicap(29.0, 120, 71.4, 72) == 30


def test_net_double_bogey_caps_a_blow_up_hole():
    scores = [5] * 18
    scores[0] = 12  # par 5 → cap is par + 2 + strokes received
    holes = card(scores)
    # 18 strokes over 18 holes → 1 per hole → cap 8 on the par 5
    assert adjusted_gross(holes, 18) == sum(scores) - 12 + 8
    # scratch: cap is double bogey, 7
    assert adjusted_gross(holes, 0) == sum(scores) - 12 + 7


def test_stroke_index_decides_who_gets_the_extra_strokes():
    holes = [Hole(par=4, score=9, stroke_index=si) for si in range(1, 19)]
    # 20 strokes: everyone gets 1, the two hardest holes (SI 1, 2) get 2
    capped = [min(9, 4 + 2 + s) for s in [2, 2] + [1] * 16]
    assert adjusted_gross(holes, 20) == sum(capped)


def test_nine_hole_round_adds_expected_back_nine():
    front = [Hole(par=p, score=s) for p, s in zip([5, 4, 3, 4, 3, 4, 4, 5, 4], [7, 6, 4, 6, 4, 7, 6, 9, 7])]
    d = round_differential(front, rating=70.5, slope=118, index=29.0)
    # 9-hole diff: 113/118 × (56 − 35.25) = 19.87; expected other nine: 0.52×29 + 1.2 = 16.28
    assert d == 36.2


def test_round_without_rating_does_not_count():
    assert round_differential(card([5] * 18), rating=None, slope=120, index=20.0) is None


def test_old_round_without_hole_data_uses_raw_total():
    # 113/115 × (101 − 70) = 30.46
    assert round_differential([], rating=70.0, slope=115, index=29.0, total_score=101) == 30.5


def test_fewer_than_three_differentials_is_no_index():
    assert handicap_index([25.0, 30.0]) is None


def test_small_sample_table():
    assert handicap_index([30.0, 26.0, 28.0]).value == 24.0          # lowest 1, −2.0
    assert handicap_index([30.0, 26.0, 28.0, 27.0]).value == 25.0    # lowest 1, −1.0
    six = handicap_index([30.0, 26.0, 28.0, 27.0, 29.0, 31.0])
    assert six.value == 25.5 and six.used == [1, 3]                  # mean(26, 27) − 1.0


def test_only_the_latest_twenty_count():
    old_great = [5.0] * 5
    recent = [20.0] * 20
    assert handicap_index(old_great + recent).value == 20.0


def test_capped_at_54():
    assert handicap_index([80.0] * 20).value == 54.0


def test_improving_player_walks_the_index_down():
    """The spec's done-when: a fabricated improving sequence lowers the index."""
    rating, slope = 71.4, 120
    differentials, indexes = [], []
    seed = 29.0
    for week in range(30):
        total = 104 - week // 2          # one stroke better every other round
        scores = [total // 18] * 18
        for i in range(total % 18):
            scores[i] += 1
        played_off = handicap_index(differentials)
        index = played_off.value if played_off else seed
        differentials.append(round_differential(card(scores), rating, slope, index))
        if played_off:
            indexes.append((played_off.count, played_off.value))
    values = [v for _, v in indexes]
    assert values[-1] < values[0] - 5
    # The small-sample adjustment (−2.0 → −1.0 → 0) can nudge the index up while
    # it fills; once 20 differentials are in, steady improvement never raises it.
    full = [v for n, v in indexes if n == 20]
    assert full and all(b <= a for a, b in zip(full, full[1:]))
