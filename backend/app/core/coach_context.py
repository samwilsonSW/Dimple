"""What the coach is told about the player.

Built from the same profile dict as GET /api/v1/profile, so the coach and
the Profile screen quote identical numbers. Pure functions — ``main.py``
loads the data.
"""
from __future__ import annotations

from datetime import date
from typing import Any, Dict, List, Optional

RECENT_ROUNDS = 6
_SG_LABELS = {"driving": "driving", "approach": "approach", "short": "short game", "putting": "putting"}


def _signed(v: float, fmt: str = "{:+.1f}") -> str:
    return fmt.format(v).replace("-", "−")


def _course_name(r: Dict[str, Any]) -> str:
    course = r.get("course")
    if isinstance(course, dict) and course.get("name"):
        return course["name"]
    return "Unknown course"


def round_line(r: Dict[str, Any], holes: List[Dict[str, Any]], stats: Optional[Dict[str, Any]]) -> str:
    """One recent round, with everything needed to read its score correctly."""
    manual = r.get("manual_course") or {}
    if holes:
        numbers = sorted(h["hole_number"] for h in holes)
        n = len(holes)
        par: Optional[int] = sum(h["par"] for h in holes)
        if n == 9:
            nine = "front nine" if numbers[-1] <= 9 else "back nine" if numbers[0] >= 10 else "nine holes"
            size = f"9 holes ({nine})"
        else:
            size = f"{n} holes"
    elif manual.get("holes"):
        n = int(manual["holes"])
        par = sum(manual.get("par_values", [])[:n]) or None
        size = f"{n} holes"
    else:
        par = None
        size = "18 holes (hole-by-hole not recorded)"

    score = (stats or {}).get("total_score") or (sum(h["score"] for h in holes) if holes else None)
    parts = [f"{r['round_date']} — {_course_name(r)}, {size}"]
    if score is not None:
        parts.append(f"score {score}" + (f" ({_signed(score - par, '{:+d}')} vs par {par})" if par else ""))
    if r.get("tee_rating") and r.get("tee_slope"):
        tee = f"{r.get('tee_name') or 'tees'} {float(r['tee_rating']):.1f}/{int(r['tee_slope'])}"
        parts.append(tee + (" (tees assumed)" if r.get("rating_estimated") else ""))
    if r.get("score_differential") is not None:
        parts.append(f"differential {float(r['score_differential']):.1f}")
    if stats:
        if stats.get("gir_count") is not None:
            parts.append(f"GIR {stats['gir_count']}")
        if stats.get("fairways_possible"):
            parts.append(f"fairways {stats.get('fairways_hit', 0)}/{stats['fairways_possible']}")
        if stats.get("total_putts") is not None:
            parts.append(f"putts {stats['total_putts']}")
        if stats.get("total_penalty_strokes") is not None:
            parts.append(f"penalties {stats['total_penalty_strokes']}")
    return "- " + ", ".join(parts)


def format_player_context(profile: Dict[str, Any], data: Dict[str, Any]) -> str:
    """The PLAYER PROFILE and RECENT ROUNDS blocks for the user prompt."""
    lines = ["PLAYER PROFILE (computed by Dimple — quote these numbers, don't recompute them)"]
    h = profile["handicap"]
    if h.get("index") is not None:
        if h["source"] == "computed":
            low = f"; lowest {h['low_index']:.1f}" if h.get("low_index") is not None else ""
            lines.append(f"- Handicap index: {h['index']:.1f} (World Handicap System, from their rounds{low})")
        else:
            lines.append(f"- Handicap index: {h['index']:.1f} (self-reported; not enough rated rounds to compute)")
    t = h.get("next_target")
    if t:
        where = f" at {t['course_name']}" if t.get("course_name") else ""
        where += f" ({t['tee_name']} tees)" if t.get("tee_name") else ""
        lines.append(f"- Next-round target: {t['score']} or better{where} lowers the index to {t['new_index']:.1f}")
    settings = profile.get("settings") or {}
    if settings.get("home_course_name"):
        lines.append(f"- Home course: {settings['home_course_name']}"
                     + (f" ({settings['home_tee_name']} tees)" if settings.get("home_tee_name") else ""))

    sg = profile.get("strokes_gained")
    if sg:
        cats = ", ".join(f"{_SG_LABELS[c]} {_signed(sg[c])}" for c in ("driving", "approach", "short", "putting"))
        lines.append(f"- Strokes gained per 18 holes (last {sg['rounds']} rounds with all four categories): {cats}. "
                     f"Weakest: {_SG_LABELS[sg['weakest']]}.")
    b = profile.get("blow_ups")
    if b:
        line = (f"- Blow-up holes: {round(b['rate'] * 100)}% of holes were double bogey or worse "
                f"({b['double_or_worse']} of {b['holes']}), {b['strokes_beyond_double']} strokes lost beyond double bogey")
        lr = b.get("last_round")
        if lr and lr["capped_score"] < lr["score"]:
            line += f"; their last round ({lr['round_date']}) was {lr['score']} and would have been {lr['capped_score']} capped at double bogey"
        lines.append(line + ".")
    if profile.get("scoring_by_par"):
        par_text = ", ".join(f"par {p['par']} {_signed(p['avg_to_par'], '{:+.2f}')}" for p in profile["scoring_by_par"])
        lines.append(f"- Average score vs par per hole: {par_text}.")
    lines.append(f"- Rounds logged: {profile['rounds_count']}")

    rounds = data["rounds"]
    if rounds:
        stats_by_round = {s["round_id"]: s for s in data["stats"]}
        holes_by_round: Dict[int, List[Dict[str, Any]]] = {}
        for hole in data["holes"]:
            holes_by_round.setdefault(hole["round_id"], []).append(hole)
        recent = list(reversed(rounds))[:RECENT_ROUNDS]
        lines += ["", f"RECENT ROUNDS (newest first, {len(recent)} of {len(rounds)})"]
        lines += [round_line(r, holes_by_round.get(r["id"], []), stats_by_round.get(r["id"])) for r in recent]
    return "\n".join(lines)


def coach_guidance(profile: Optional[Dict[str, Any]], today: date) -> str:
    """System-prompt rules that depend on who the player is."""
    rules = [f"Today is {today.isoformat()}. Use dates to judge how recent a round is."]
    index = (profile or {}).get("handicap", {}).get("index")
    if index is not None:
        rules.append(
            f"The player's handicap index is {index:.1f}. Pitch advice to that level. "
            + ("For a high handicapper, the fastest strokes come from avoiding double bogeys, smarter targets and "
               "course management — favour that over swing rebuilds unless they ask about technique."
               if index >= 18 else
               "At this level, gains come from sharpening the weakest category; be specific and technical where it helps.")
        )
    rules.append(
        "When the player asks where to improve, start from the weakest strokes-gained category and the blow-up "
        "rate in PLAYER PROFILE, and tie advice to their actual numbers."
    )
    rules.append(
        "Never compare a 9-hole score with an 18-hole score as if they were the same; say which you mean."
    )
    if index is not None and index > 25:
        rules.append(
            "Strokes gained here is measured against a 25-handicap baseline, the highest the model covers. "
            "For this player treat the size of each figure as approximate; the ranking of categories is reliable."
        )
    return "\n\n".join(rules)
