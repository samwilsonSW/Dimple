"""Back-fill tee rating/slope and score differentials onto existing rounds.

Rounds posted before migration 022 threw their rating and slope away, so they
have no differential and the index can't see them. Give each one its tees,
then this walks the player's rounds oldest first — each round's index is
computed from the rounds before it, exactly as POST /rounds now does — and
stores tee data, the differential, and the index the round was played off.

  uv run python scripts/backfill_handicap.py --user <uuid> \\
      --tees '{"102": ["White", 70.5, 118, true], "110": ["Middle", 64.8, 110, false]}'

Each value is [tee_name, rating, slope, estimated]; `estimated` means the tees
were assumed, not known. Rounds without an entry keep whatever they have.
Dry run unless --apply.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.handicap import Hole, handicap_index, round_differential  # noqa: E402
from app.services.supabase_client import get_supabase  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--user", required=True)
    ap.add_argument("--tees", default="{}", help="JSON: round_id -> [tee_name, rating, slope, estimated]")
    ap.add_argument("--seed", type=float, help="Index to play the earliest rounds off (default: the round's stored value)")
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    user = args.user.strip().lower()
    tees = {int(k): v for k, v in json.loads(args.tees).items()}
    sb = get_supabase()

    rounds = (
        sb.table("rounds")
        .select("id,round_date,handicap_index,tee_name,tee_rating,tee_slope,rating_estimated")
        .eq("user_id", user).order("round_date").order("id").execute().data
    )
    differentials: list[float] = []
    print(f"{'round':>6} {'date':10} {'tees':>18} {'played off':>10} {'diff':>6}")
    for r in rounds:
        name, rating, slope, estimated = tees.get(
            r["id"], [r.get("tee_name"), r.get("tee_rating"), r.get("tee_slope"), r.get("rating_estimated")]
        )
        computed = handicap_index(differentials)
        seed = args.seed if args.seed is not None else r.get("handicap_index")
        played_off = computed.value if computed else (float(seed) if seed is not None else None)

        holes = sb.table("hole_scores").select("hole_number,par,score").eq("round_id", r["id"]).execute().data
        holes = [Hole(par=h["par"], score=h["score"]) for h in sorted(holes, key=lambda h: h["hole_number"])]
        total = None
        if not holes:
            stats = sb.table("round_stats").select("total_score").eq("round_id", r["id"]).execute().data
            total = stats[0]["total_score"] if stats else None

        diff = round_differential(holes, float(rating), int(slope), played_off, total_score=total) if rating and slope else None
        if diff is not None:
            differentials.append(diff)

        tee_label = f"{name or '?'} {rating}/{slope}{'*' if estimated else ''}" if rating else "—"
        print(f"{r['id']:>6} {r['round_date']:10} {tee_label:>18} {played_off if played_off is not None else '—':>10} {diff if diff is not None else '—':>6}"
              + ("" if holes else "  (no per-hole data: raw total, no cap)"))

        if args.apply:
            sb.table("rounds").update({
                "tee_name": name, "tee_rating": rating, "tee_slope": slope,
                "rating_estimated": bool(estimated),
                "score_differential": diff, "handicap_index": played_off,
            }).eq("id", r["id"]).execute()

    final = handicap_index(differentials)
    print(f"\nindex now: {final.value if final else 'not enough differentials'}"
          + (f"  (lowest {len(final.used)} of {final.count}, adjustment {final.adjustment:+.1f})" if final else ""))
    print("* tees assumed, not known" + ("" if args.apply else "\nDry run — nothing written. Re-run with --apply."))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
