from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
from dataclasses import dataclass
from typing import List, Dict, Any, Optional
import json
from datetime import date, datetime, timezone
import queue
import threading

from app.core.config import get_settings
from app.core.baselines import get_baseline_for_handicap
from app.core.scorecard_stats import calculate_round_stats
from app.core.handicap import WINDOW, Hole, handicap_index, round_differential
from app.core.profile_stats import blow_ups, index_history, next_target, scoring_by_par, strokes_gained_summary
from app.core.coach_context import coach_guidance, format_player_context
from app.models.profile import ProfileSettingsUpdate
from app.models.round import (
    RoundPayload, CoachQuery, CoachResponse, CoachChatRequest, CoachChatResponse,
    Message, ConversationSummary, ShotModel, DrillRecommendation, LIE_CODES, CLUB_CODES
)
from app.services.supabase_client import get_supabase
from app.services.embeddings import embed_text, embed_texts
from app.services.llm import generate_coach_answer, stream_coach_response
from app.services.coach_format import CoachStreamParser, Delta, Insight, Drill
from app.services.title_generator import generate_title
from app.routers import courses

settings = get_settings()

app = FastAPI(
    title="Dimple API",
    description="Golf Intelligence Backend — Local Embeddings + Moonshot LLM",
    version="1.2.0",
)

app.include_router(courses.router)


@app.on_event("startup")
def warm_embedding_model():
    """Warm the embedding model in the background when the server boots.

    The model loads lazily at module level so that importing the app stays free
    — CI, schema export and the smoke test never need it. But a long-lived
    server wants it warm, or the first coach request after a restart pays the
    load on top of already-slow coach latency.

    Runs on a daemon thread so boot never blocks: if huggingface.co is slow or
    unreachable, `HF_HUB_DOWNLOAD_TIMEOUT` is 300s and we must not hold /health
    hostage to it. A request arriving mid-warmup just waits on the same lock.
    """
    def _warm():
        from app.services.embeddings import get_model

        try:
            get_model()
        except Exception as exc:  # noqa: BLE001 — never take the server down
            print(f"[startup] embedding model warmup failed, will retry on demand: {exc}")

    threading.Thread(target=_warm, name="embed-warmup", daemon=True).start()


app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
def health_check():
    return {"status": "ok"}


# ──────────────────────────────────────────────────────────────────────────────
# NARRATIVE GENERATOR
# ──────────────────────────────────────────────────────────────────────────────

def generate_shot_narrative(shot: ShotModel) -> str:
    """Auto-generate narrative from structured shot data for embedding.
    
    Format emphasizes distance TO the pin (not distance OF the shot)
    to avoid LLM confusion about shot length vs. remaining distance.
    """
    club_name = shot.club_full()
    
    # Before-state: distance to pin + lie
    before_lie_name = {
        "T": "tee",
        "F": "fairway",
        "R": "rough",
        "B": "bunker",
        "G": "green",
    }.get(shot.before_lie, shot.before_lie)
    
    if shot.before_lie == "T":
        before_phrase = f"{shot.before_distance_yards} yards to pin, tee shot"
    elif shot.before_lie == "G":
        before_phrase = "putt"
    else:
        before_phrase = f"{shot.before_distance_yards} yards to pin, in {before_lie_name}"

    # After-state: where the ball ended up
    if shot.after_lie == "HOLE":
        after_phrase = "holed"
    elif shot.after_lie == "T":
        after_phrase = "out of bounds, re-tee"
    elif shot.after_lie == "G" and shot.before_lie == "G":
        after_phrase = "missed"
    elif shot.after_lie == "G":
        after_phrase = "on green"
    elif shot.after_distance_yards is not None and shot.after_lie is not None:
        after_lie_name = LIE_CODES.get(shot.after_lie, shot.after_lie.lower())
        after_phrase = f"to {shot.after_distance_yards} yards to pin, in {after_lie_name}"
    else:
        after_phrase = "result pending"

    # Build narrative: "Club: [before] → [after]"
    narrative = f"{club_name}: {before_phrase} → {after_phrase}"

    if shot.strokes_taken > 1 and shot.before_lie != "G":
        narrative += f" (penalty: {shot.strokes_taken} strokes)"

    return narrative


# ──────────────────────────────────────────────────────────────────────────────
# INGESTION ENDPOINT
# ──────────────────────────────────────────────────────────────────────────────

def _differential_history(supabase, user_id: str, before_date: Optional[str] = None) -> Optional[List[Dict[str, Any]]]:
    """A player's rounds with a stored score differential, oldest first.

    None (not []) when the columns don't exist yet — migration 022 is applied by
    hand, and a missing migration must not stop a round from posting.
    """
    try:
        query = (
            supabase.table("rounds")
            .select("id,round_date,score_differential,rating_estimated,handicap_index")
            .eq("user_id", user_id)
        )
        if before_date:
            query = query.lt("round_date", before_date)
        rows = query.order("round_date").order("id").execute().data or []
    except Exception as e:  # noqa: BLE001
        print(f"Warning: handicap history unavailable (is migration 022 applied?): {e}")
        return None
    return [r for r in rows if r.get("score_differential") is not None]


@app.post("/api/v1/rounds")
def ingest_round(payload: RoundPayload):
    """
    Accept a round payload with structured shot data.
    Auto-generates narratives, calculates SG, embeds, and stores.
    """
    supabase = get_supabase()

    # 0) The index this round is played off: computed from the player's earlier
    #    rounds, or the payload's seed until there are 3 differentials.
    history = _differential_history(supabase, payload.user_id, before_date=payload.round_date)
    computed = handicap_index([float(r["score_differential"]) for r in history]) if history else None
    played_off = computed.value if computed else payload.handicap_index
    handicap_source = "computed" if computed else "provided"

    rating = (payload.tee_box.rating if payload.tee_box else None) or (
        payload.manual_course.rating if payload.manual_course else None
    )
    slope = (payload.tee_box.slope if payload.tee_box else None) or (
        payload.manual_course.slope if payload.manual_course else None
    )

    # 1) Insert round metadata (including reflection and manual_course if provided)
    round_insert = {
        "user_id": payload.user_id,
        "round_date": payload.round_date,
        "course": payload.course,
        "handicap_index": played_off,
        "reflection": payload.reflection,
    }
    # Add manual_course JSONB if present (mutually exclusive with course_id)
    if payload.manual_course:
        round_insert["manual_course"] = payload.manual_course.model_dump()
    result = supabase.table("rounds").insert(round_insert).execute()
    if not result.data:
        raise HTTPException(status_code=500, detail="Failed to insert round")

    round_id = result.data[0]["id"]

    # 2) Auto-generate narratives for all shots
    # `shots` is optional — scorecard-only submissions (hole_data) omit it.
    shots_with_narrative: List[ShotModel] = []
    for shot in (payload.shots or []):
        narrative = generate_shot_narrative(shot)
        shots_with_narrative.append(
            ShotModel(
                **shot.model_dump(exclude={"narrative"}),
                narrative=narrative,
            )
        )

    # 3) Batch embed all narratives locally (skip entirely in scorecard-only mode)
    narratives = [shot.narrative for shot in shots_with_narrative]
    vectors = []
    if narratives:
        try:
            vectors = embed_texts(narratives)
        except Exception as e:
            raise HTTPException(
                status_code=500,
                detail=f"Local embedding failed: {str(e)}"
            )

    # 4) Calculate SG and build rows
    baseline = get_baseline_for_handicap(played_off)
    embeddings_rows: List[Dict[str, Any]] = []

    # Pre-compute putting SG per hole
    # Group putts by hole, calculate hole-level putting SG
    putts_by_hole: Dict[int, List[ShotModel]] = {}
    for shot in shots_with_narrative:
        if shot.club == "P":
            putts_by_hole.setdefault(shot.hole_number, []).append(shot)
    
    putting_sg_by_hole: Dict[int, float] = {}
    for hole_num, putts in putts_by_hole.items():
        total_putts = len(putts)
        expected_putts = baseline.putts_per_hole()
        putting_sg_by_hole[hole_num] = expected_putts - total_putts

    for shot, vector in zip(shots_with_narrative, vectors):
        row: Dict[str, Any] = {
            "shot_id": shot.shot_id,
            "round_id": round_id,
            "user_id": payload.user_id,
            "hole_number": shot.hole_number,
            "shot_number": shot.shot_number,
            "before_distance_yards": shot.before_distance_yards,
            "before_lie_code": shot.before_lie,
            "before_lie": shot.before_lie_full(),
            "club_code": shot.club,
            "club": shot.club_full(),
            "after_distance_yards": shot.after_distance_yards,
            "after_lie_code": shot.after_lie,
            "after_lie": shot.after_lie_full(),
            "strokes_taken": shot.strokes_taken,
            "narrative": shot.narrative,
            "embedding": vector,
        }

        # Calculate SG if after-state is known
        after_lie_full = shot.after_lie_full()
        
        # Putting: hole-level SG assigned ONLY to the "holed" putt
        # Missed putts show no SG to avoid confusing the LLM
        if shot.club == "P":
            if shot.after_lie == "HOLE":
                sg = putting_sg_by_hole.get(shot.hole_number)
                if sg is not None:
                    row["sg_value"] = round(sg, 2)
            # Missed putts: no SG shown
        elif after_lie_full is not None and after_lie_full != "hole":
            # Non-putting, non-holed shot
            if shot.after_distance_yards is not None:
                try:
                    sg = baseline.sg(
                        before_distance=shot.before_distance_yards,
                        before_lie=shot.before_lie_full(),
                        after_distance=shot.after_distance_yards,
                        after_lie=after_lie_full,
                        strokes_taken=shot.strokes_taken,
                    )
                    row["sg_value"] = round(sg, 2)
                except Exception:
                    pass
        elif after_lie_full == "hole":
            # Non-putt holed out (chip-in, etc.)
            try:
                before = baseline.strokes(shot.before_distance_yards, shot.before_lie_full())
                sg = before - shot.strokes_taken
                row["sg_value"] = round(sg, 2)
            except Exception:
                pass

        embeddings_rows.append(row)

    # 5) Bulk insert into shot_embeddings
    if embeddings_rows:
        embed_result = supabase.table("shot_embeddings").insert(embeddings_rows).execute()
        if not embed_result.data:
            raise HTTPException(status_code=500, detail="Failed to insert shot embeddings")

    shots_with_sg = sum(1 for r in embeddings_rows if r.get("sg_value") is not None)

    # Persist the raw per-hole entries.
    #
    # These used to be consumed for stats and thrown away, which meant no round
    # could ever be recomputed — every model improvement applied only to future
    # rounds while history stayed wrong. Storing them is what makes the
    # strokes-gained rebuild retroactive. Failure here must not lose the round.
    holes_stored = 0
    if payload.hole_data:
        try:
            supabase.table("hole_scores").insert([
                {
                    "round_id": round_id,
                    "user_id": payload.user_id,
                    "hole_number": h.hole_number,
                    "par": h.par,
                    "yardage": h.yardage,
                    "score": h.score,
                    "putts": h.putts,
                    "fairway": h.fairway,
                    "gir": h.gir,
                    "first_putt": h.first_putt,
                    "penalty_strokes": h.penalty_strokes,
                }
                for h in payload.hole_data
            ]).execute()
            holes_stored = len(payload.hole_data)
        except Exception as e:
            print(f"Warning: Failed to store hole scores: {e}")

    # Calculate scorecard stats if hole_data provided
    round_stats = None
    if payload.hole_data:
        try:
            # For manual courses, use provided par_values for strokes_over_under
            manual_par_values = None
            if payload.manual_course:
                manual_par_values = payload.manual_course.par_values
            
            stats = calculate_round_stats(
                hole_data=payload.hole_data,
                handicap=played_off,
                course_rating=rating,
                course_slope=slope,
                manual_par_values=manual_par_values,
            )
            stats_row = {
                "round_id": str(round_id),
                "user_id": payload.user_id,
                **stats,
            }
            supabase.table("round_stats").insert(stats_row).execute()
            round_stats = stats
        except Exception as e:
            # Don't fail ingestion if stats calc fails
            print(f"Warning: Failed to calculate round stats: {e}")

    # Score differential — what the next round's index is built from. Stored in
    # a separate update so a database without migration 022 still takes the round.
    score_diff = None
    if rating and slope:
        if payload.hole_data:
            score_diff = round_differential(
                [Hole(par=h.par, score=h.score, stroke_index=h.stroke_index) for h in payload.hole_data],
                rating, slope, played_off,
            )
        elif payload.total_score:
            score_diff = round_differential([], rating, slope, played_off, total_score=payload.total_score)
        try:
            supabase.table("rounds").update({
                "tee_name": payload.tee_box.tee_name if payload.tee_box else None,
                "tee_rating": rating,
                "tee_slope": slope,
                "score_differential": score_diff,
            }).eq("id", round_id).execute()
        except Exception as e:  # noqa: BLE001
            print(f"Warning: Failed to store tee/differential (is migration 022 applied?): {e}")

    response = {
        "round_id": round_id,
        "shots_ingested": len(embeddings_rows),
        "shots_with_sg": shots_with_sg,
        "handicap_index": played_off,
        "handicap_source": handicap_source,
        "score_differential": score_diff,
        "reflection_saved": payload.reflection is not None,
        "holes_stored": holes_stored,
        "status": "success",
    }
    if round_stats:
        response["round_stats"] = round_stats
    
    return response


@app.get("/api/v1/handicap")
def get_handicap(user_id: str):
    """The player's current WHS index and the differentials behind it."""
    supabase = get_supabase()
    user_id = user_id.strip().lower()
    history = _differential_history(supabase, user_id)
    if history is None:
        raise HTTPException(status_code=503, detail="Handicap data unavailable — migration 022 not applied.")

    window = history[-WINDOW:]
    result = handicap_index([float(r["score_differential"]) for r in window])
    if result:
        value, source = result.value, "computed"
    else:
        # Not enough differentials yet: fall back to the latest index on a round.
        latest = (
            supabase.table("rounds").select("handicap_index").eq("user_id", user_id)
            .order("round_date", desc=True).order("id", desc=True).limit(1).execute().data
        )
        value = float(latest[0]["handicap_index"]) if latest and latest[0].get("handicap_index") is not None else None
        source = "provided"

    used = set(result.used) if result else set()
    return {
        "user_id": user_id,
        "handicap_index": value,
        "source": source,
        "differentials_count": len(window),
        "differentials_used": len(used),
        "adjustment": result.adjustment if result else None,
        "differentials": [
            {
                "round_id": r["id"],
                "round_date": r["round_date"],
                "differential": float(r["score_differential"]),
                "used": i in used,
                "estimated": bool(r.get("rating_estimated")),
            }
            for i, r in enumerate(window)
        ],
    }


# ──────────────────────────────────────────────────────────────────────────────
# PROFILE
# ──────────────────────────────────────────────────────────────────────────────

_PROFILE_FIELDS = (
    "home_course_id", "home_course_name", "home_tee_name",
    "home_tee_rating", "home_tee_slope", "home_course_par",
)


def _profile_settings(supabase, user_id: str) -> Optional[Dict[str, Any]]:
    """Saved settings, or None if there are none (or migration 023 is missing)."""
    try:
        rows = (
            supabase.table("user_profiles").select(",".join(_PROFILE_FIELDS))
            .eq("user_id", user_id).limit(1).execute().data
        )
    except Exception as e:  # noqa: BLE001
        print(f"Warning: profile settings unavailable (is migration 023 applied?): {e}")
        return None
    return rows[0] if rows else None


def load_player_data(supabase, user_id: str) -> Dict[str, Any]:
    """Everything profile analytics and the coach read, in four queries."""
    rounds = (
        supabase.table("rounds")
        .select("id,round_date,course,manual_course,tee_name,tee_rating,tee_slope,rating_estimated,score_differential,handicap_index")
        .eq("user_id", user_id).order("round_date").order("id").execute().data or []
    )
    stats = (
        supabase.table("round_stats")
        .select("round_id,total_score,total_putts,gir_count,fairways_hit,fairways_possible,"
                "total_penalty_strokes,sg_driving,sg_approach,sg_short,sg_putting")
        .eq("user_id", user_id).execute().data or []
    )
    holes = (
        supabase.table("hole_scores").select("round_id,hole_number,par,score")
        .eq("user_id", user_id).execute().data or []
    )
    for row in stats:
        row["round_id"] = int(row["round_id"])
    for h in holes:
        h["round_id"] = int(h["round_id"])
    return {
        "settings": _profile_settings(supabase, user_id),
        "rounds": rounds,
        "stats": stats,
        "holes": holes,
    }


def build_player_profile(user_id: str, data: Dict[str, Any]) -> Dict[str, Any]:
    """The GET /profile body. The coach reads the same dict, so the phone and
    the coach never disagree about a number."""
    settings, rounds, holes = data["settings"], data["rounds"], data["holes"]
    stats = list(data["stats"])

    # Handicap: trend, low point, and the score that would move it.
    history = index_history(rounds)
    computed = [h["index"] for h in history if h["index"] is not None]
    if computed:
        current, source = computed[-1], "computed"
    else:
        seeded = [r["handicap_index"] for r in rounds if r.get("handicap_index") is not None]
        current, source = (float(seeded[-1]) if seeded else None), "provided"

    tees = None
    if settings and settings.get("home_tee_rating") and settings.get("home_tee_slope"):
        tees = (settings.get("home_course_name"), settings.get("home_tee_name"),
                float(settings["home_tee_rating"]), int(settings["home_tee_slope"]))
    else:
        last = next((r for r in reversed(rounds) if r.get("tee_rating") and r.get("tee_slope")), None)
        if last:
            course = last.get("course") or {}
            tees = (course.get("name") if isinstance(course, dict) else None, last.get("tee_name"),
                    float(last["tee_rating"]), int(last["tee_slope"]))
    target = None
    if source == "computed" and tees:
        diffs = [float(r["score_differential"]) for r in rounds if r.get("score_differential") is not None]
        found = next_target(diffs, current, tees[2], tees[3])
        if found:
            target = {"course_name": tees[0], "tee_name": tees[1], **found}

    # Strokes gained, newest rounds first.
    date_of = {r["id"]: r["round_date"] for r in rounds}
    stats.sort(key=lambda s: (date_of.get(s["round_id"], ""), s["round_id"]), reverse=True)
    holes_by_round: Dict[int, int] = {}
    for h in holes:
        holes_by_round[h["round_id"]] = holes_by_round.get(h["round_id"], 0) + 1

    with_holes = [r for r in rounds if r["id"] in holes_by_round]
    return {
        "user_id": user_id,
        "settings": settings,
        "handicap": {
            "index": current,
            "source": source,
            "low_index": min(computed) if computed else None,
            "history": history,
            "next_target": target,
        },
        "rounds_count": len(rounds),
        "strokes_gained": strokes_gained_summary(stats, holes_by_round),
        "blow_ups": blow_ups(holes, with_holes[-1] if with_holes else None),
        "scoring_by_par": scoring_by_par(holes),
    }


@app.get("/api/v1/profile")
def get_profile(user_id: str):
    """Everything the Profile screen shows, computed from the player's rounds."""
    supabase = get_supabase()
    user_id = user_id.strip().lower()
    return build_player_profile(user_id, load_player_data(supabase, user_id))


@app.put("/api/v1/profile")
def put_profile(payload: ProfileSettingsUpdate):
    """Upsert profile settings. Omitted fields keep their value."""
    supabase = get_supabase()
    user_id = payload.user_id.strip().lower()
    changes = payload.model_dump(exclude_unset=True, exclude={"user_id"})
    try:
        supabase.table("user_profiles").upsert(
            {"user_id": user_id, **changes, "updated_at": datetime.now(timezone.utc).isoformat()},
            on_conflict="user_id",
        ).execute()
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=f"Profile settings unavailable — is migration 023 applied? ({e})")
    return {"settings": _profile_settings(supabase, user_id)}


# ──────────────────────────────────────────────────────────────────────────────
# DATA INVENTORY
# ──────────────────────────────────────────────────────────────────────────────

def build_data_inventory(supabase, user_id: str) -> Dict[str, Any]:
    """Query what data exists for a player before building the coach prompt."""
    inventory = {
        "round_stats_count": 0,
        "shot_embeddings_count": 0,
        "reflections_count": 0,
        "has_round_stats": False,
        "has_trends": False,
        "has_shots": False,
        "has_reflections": False,
    }
    
    try:
        # Count round_stats
        result = supabase.table("round_stats").select("id", count="exact").eq("user_id", user_id).execute()
        inventory["round_stats_count"] = result.count or 0
        inventory["has_round_stats"] = inventory["round_stats_count"] > 0
        inventory["has_trends"] = inventory["round_stats_count"] >= 3
    except Exception:
        pass
    
    try:
        # Count shot_embeddings
        result = supabase.table("shot_embeddings").select("id", count="exact").eq("user_id", user_id).execute()
        inventory["shot_embeddings_count"] = result.count or 0
        inventory["has_shots"] = inventory["shot_embeddings_count"] > 0
    except Exception:
        pass
    
    try:
        # Count reflections
        result = supabase.table("rounds").select("id", count="exact").eq("user_id", user_id).not_.is_("reflection", "null").execute()
        inventory["reflections_count"] = result.count or 0
        inventory["has_reflections"] = inventory["reflections_count"] > 0
    except Exception:
        pass
    
    return inventory


def _num(value: Any, spec: str = "", unknown: str = "n/a") -> str:
    """Format a stat that may be NULL in the database.

    Migration 021 added `sg_short` and `sg_driving` as nullable, so any round
    logged before it has NULL there. `dict.get(key, 0)` does not save you — the
    key exists, its value is None — and `f"{None:+.1f}"` raises
    "unsupported format string passed to NoneType.__format__".

    Renders unknown rather than 0.0 on purpose: telling the coach a player is
    +0.0 in a category it has no data for invites advice built on a number they
    never shot.
    """
    if value is None:
        return unknown
    try:
        return format(value, spec)
    except (TypeError, ValueError):
        return str(value)


def _safe(label: str, fn, default):
    """Run a context fetch, or give up on just that piece of context.

    Context is an optimisation, not a requirement: the coach can answer with
    less of it. Letting one bad row take down the whole turn is how a single
    NULL column turned into "Failed to prepare coach turn" and no reply at all.
    """
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001 — never lose a reply over context
        logger.warning(f"Coach context: {label} failed, continuing without it: {exc}")
        return default


def fetch_round_stats_summary(supabase, user_id: str, limit: int = 3) -> str:
    """Fetch recent round stats for the prompt."""
    try:
        result = supabase.table("round_stats").select("*").eq("user_id", user_id).order("created_at", desc=True).limit(limit).execute()
        stats = result.data or []
    except Exception:
        return ""
    
    if not stats:
        return ""
    
    lines = [f"Recent Round Stats (last {len(stats)} rounds):"]
    for i, s in enumerate(stats, 1):
        lines.append(
            f"Round {i}: Score {_num(s.get('total_score'))}, "
            f"GIR {_num(s.get('gir_percentage'), '.0%')}, "
            f"Fairway {_num(s.get('fairway_percentage'), '.0%')}, "
            f"Putts {_num(s.get('total_putts'))}, "
            f"SG Putting {_num(s.get('sg_putting'), '+.1f')}, "
            f"SG Short {_num(s.get('sg_short'), '+.1f')}, "
            f"SG Driving {_num(s.get('sg_driving'), '+.1f')}, "
            f"SG Approach {_num(s.get('sg_approach'), '+.1f')}"
        )
    return "\n".join(lines)


def fetch_trend_summary(supabase, user_id: str) -> str:
    """Fetch trend summary using get_trend_summary from scorecard_stats."""
    try:
        result = supabase.table("round_stats").select("*").eq("user_id", user_id).order("created_at", desc=True).limit(5).execute()
        stats = result.data or []
    except Exception:
        return ""
    
    if len(stats) < 3:
        return ""
    
    from app.core.scorecard_stats import get_trend_summary
    trends = get_trend_summary(stats, num_rounds=5)
    
    if not trends:
        return ""
    
    lines = [
        f"Trends (last {trends['rounds_analyzed']} rounds):",
        f"  Avg GIR: {_num(trends.get('avg_gir_percentage'), '.0%')}",
        f"  Avg Fairway: {_num(trends.get('avg_fairway_percentage'), '.0%')}",
        f"  Avg Putts: {_num(trends.get('avg_putts_per_round'), '.1f')}",
        f"  Avg SG Putting: {_num(trends.get('avg_sg_putting'), '+.2f')}",
        f"  Avg SG Approach: {_num(trends.get('avg_sg_approach'), '+.2f')}",
        f"  Trend: {trends.get('trend_direction', 'unknown')}",
    ]
    return "\n".join(lines)


def fetch_shot_history(supabase, user_id: str, question: str) -> tuple:
    """Fetch similar shots via RAG. Returns (shots, sg_summary)."""
    try:
        query_vector = embed_text(question)
    except Exception:
        return [], "No SG data available."
    
    try:
        rpc_result = supabase.rpc(
            "match_shots",
            {
                "query_embedding": query_vector,
                "match_user_id": user_id,
                "match_count": 5,
            }
        ).execute()
        similar_shots = rpc_result.data or []
    except Exception:
        return [], "No SG data available."
    
    # Calculate SG categories
    sg_categories = {"driving": 0.0, "approach": 0.0, "short_game": 0.0, "putting": 0.0}
    category_counts = {"driving": 0, "approach": 0, "short_game": 0, "putting": 0}

    for shot in similar_shots:
        sg = shot.get("sg_value")
        if sg is None:
            continue
        lie = shot.get("before_lie", "")
        distance = shot.get("before_distance_yards")
        hole_num = shot.get("hole_number")
        
        if lie == "green":
            cat = "putting"
        elif distance is not None and distance < 50:
            cat = "short_game"
        elif lie == "tee":
            from app.core.baselines import is_par3
            cat = "approach" if is_par3(hole_num) else "driving"
        elif lie in ("fairway", "rough", "sand", "hazard"):
            cat = "approach"
        else:
            cat = "approach"
        sg_categories[cat] += float(sg)
        category_counts[cat] += 1

    sg_summary_lines = []
    for cat, total in sg_categories.items():
        count = category_counts[cat]
        if count > 0:
            sg_summary_lines.append(f"{cat}: {total:+.2f} SG ({count} shots)")
    sg_summary = "\n".join(sg_summary_lines) if sg_summary_lines else "No SG data available."
    
    return similar_shots, sg_summary


def fetch_reflections(supabase, user_id: str, limit: int = 3) -> str:
    """Fetch recent round reflections."""
    try:
        result = supabase.table("rounds").select("round_date, reflection").eq("user_id", user_id).not_.is_("reflection", "null").order("round_date", desc=True).limit(limit).execute()
        reflections = result.data or []
    except Exception:
        return ""
    
    if not reflections:
        return ""
    
    blocks = []
    for r in reflections:
        blocks.append(f"Round ({r['round_date']}): {r['reflection']}")
    return "\n".join(blocks)


def build_system_prompt(inventory: Dict[str, Any], guidance: str = "") -> str:
    """Build adaptive system prompt based on data inventory."""
    parts = ["You are Dimple Coach, an expert golf coach."]
    if guidance:
        parts.append(guidance)
    
    # Data disclaimer
    if inventory["has_round_stats"] and inventory["has_shots"]:
        parts.append(
            f"This player has {inventory['round_stats_count']} rounds of scorecard data "
            f"(scores, GIR, fairways, putts) and {inventory['shot_embeddings_count']} shots with detailed tracking."
        )
    elif inventory["has_round_stats"]:
        parts.append(
            f"This player has {inventory['round_stats_count']} rounds of scorecard data "
            f"(scores, GIR, fairways, putts). No detailed shot tracking yet."
        )
    elif inventory["has_shots"]:
        parts.append(
            f"This player has {inventory['shot_embeddings_count']} shots with detailed tracking. "
            f"No scorecard rounds logged yet."
        )
    else:
        parts.append("This player has no rounds logged yet.")
    
    if inventory["has_shots"]:
        parts.append("You have access to historical shot data with Strokes Gained values.")
    
    parts.append(
        "You are conversational and direct. When you don't have enough data for a definitive "
        "answer, ask the player one focused follow-up question to fill the gap. Use their "
        "answer along with any available stats to give actionable advice. Never give generic "
        "fundamentals advice unless the player explicitly asks for it."
    )
    
    parts.append(
        "Be data-driven and actionable. Ground every insight in the provided context. "
        "If you don't have enough data, say so and suggest what to track."
    )
    
    return "\n\n".join(parts)


def build_user_prompt(
    question: str,
    inventory: Dict[str, Any],
    round_stats_text: str,
    trend_text: str,
    shot_history_text: str,
    sg_summary: str,
    reflection_text: str,
    conversation_history: List[Dict[str, str]] = None,
    player_context: str = "",
) -> str:
    """Build user prompt with conditional sections."""
    parts = [f"Player Question: {question}", ""]
    
    # Conversation history
    if conversation_history:
        parts.append("Previous messages in this conversation:")
        for msg in conversation_history:
            role = "Player" if msg["role"] == "user" else "Coach"
            parts.append(f"{role}: {msg['content']}")
        parts.append("")
    
    # Player profile + recent rounds supersede the older summaries: they carry
    # dates, courses, holes played and the handicap the old lines lacked.
    if player_context:
        parts.extend([player_context, ""])
    else:
        # Scorecard summary
        if round_stats_text and inventory["has_round_stats"]:
            parts.extend([round_stats_text, ""])

        # Trends
        if trend_text and inventory["has_trends"]:
            parts.extend([trend_text, ""])
    
    # Shot history and SG (only if shots exist)
    if inventory["has_shots"]:
        parts.extend([
            "Strokes Gained Summary (from retrieved shots):",
            sg_summary,
            "",
            "Relevant Shot History:",
            shot_history_text,
            "",
        ])
    
    # Reflections
    if reflection_text and inventory["has_reflections"]:
        parts.extend([
            "Player's Recent Round Reflections:",
            reflection_text,
            "",
        ])
    
    # Instruction
    parts.append(
        "Based on the available data above, provide a helpful coaching response. "
        "Prioritize trend-based insights from the round stats when available. "
        "Connect quantitative data with qualitative observations. "
        "If data is limited, ask one focused follow-up question to better understand the player's situation."
    )
    
    return "\n".join(parts)


def determine_confidence(inventory: Dict[str, Any]) -> int:
    """Determine confidence level based on data richness."""
    if inventory["has_shots"] and inventory["has_trends"]:
        return 5  # Rich shot + trend data
    elif inventory["has_shots"]:
        return 4  # With shot data
    elif inventory["has_trends"]:
        return 3  # 5+ rounds, no shots
    elif inventory["has_round_stats"]:
        return 2  # 1-2 rounds
    else:
        return 1  # No data


# ──────────────────────────────────────────────────────────────────────────────
# CONVERSATIONAL COACH ENDPOINT
# ──────────────────────────────────────────────────────────────────────────────

import time
import logging

logger = logging.getLogger(__name__)


@dataclass
class CoachTurn:
    """Everything the LLM call needs, plus what the client is told up front."""
    conversation_id: int
    system_prompt: str
    user_prompt: str
    confidence: int
    inventory: Dict[str, Any]


def prepare_coach_turn(supabase, request: CoachChatRequest) -> CoachTurn:
    """Resolve the conversation, gather context, and build the prompts.

    Everything here is blocking and happens before the first token can be
    produced, so it is the part of coach latency that streaming cannot hide.
    """
    # 1) Get or create conversation
    conversation_id = request.conversation_id
    if conversation_id:
        # Verify conversation exists and belongs to user
        # NOTE: Made non-fatal — transient Supabase timeouts shouldn't kill the chat
        verify_start = time.time()
        try:
            conv_result = supabase.table("conversations").select("*").eq("id", conversation_id).eq("user_id", request.user_id).single().execute()
            if not conv_result.data:
                raise HTTPException(status_code=404, detail="Conversation not found")
        except HTTPException:
            raise
        except Exception as e:
            verify_elapsed = time.time() - verify_start
            logger.warning(
                f"Conversation verify timeout/Error for conv_id={conversation_id} "
                f"after {verify_elapsed:.2f}s: {str(e)}. "
                f"Continuing without strict verification — user_id match is sufficient."
            )
            # Non-fatal: assume the conversation exists and belongs to the user
            # The frontend only sends conversation_ids it already knows about
            pass
    else:
        # Create new conversation
        title = "Coach Chat"
        if request.round_id:
            # Get round info for title — non-fatal if this fails
            try:
                round_result = supabase.table("rounds").select("course, round_date").eq("id", request.round_id).single().execute()
                if round_result.data:
                    course_name = round_result.data.get("course", {}).get("name", "Unknown Course")
                    round_date = round_result.data.get("round_date", "")
                    title = f"Round at {course_name} — {round_date}"
            except Exception as e:
                logger.warning(f"Round lookup failed for round_id={request.round_id}: {e}. Using default title.")

        try:
            conv_result = supabase.table("conversations").insert({
                "user_id": request.user_id,
                "round_id": request.round_id,
                "title": title,
            }).execute()
            conversation_id = conv_result.data[0]["id"]
        except Exception as e:
            # If the round_id FK constraint fails, retry with round_id=NULL
            # so the user can still chat even if the round was deleted.
            if request.round_id and "23503" in str(e):
                logger.warning(
                    f"FK violation on conversations.round_id={request.round_id}: {e}. "
                    f"Retrying with round_id=NULL."
                )
                try:
                    conv_result = supabase.table("conversations").insert({
                        "user_id": request.user_id,
                        "round_id": None,
                        "title": title,
                    }).execute()
                    conversation_id = conv_result.data[0]["id"]
                except Exception as e2:
                    raise HTTPException(status_code=500, detail=f"Failed to create conversation: {str(e2)}")
            else:
                raise HTTPException(status_code=500, detail=f"Failed to create conversation: {str(e)}")

    # 2) Fetch conversation history (last 6 messages)
    conversation_history = []
    try:
        msgs_result = supabase.table("messages").select("*").eq("conversation_id", conversation_id).order("created_at", desc=True).limit(6).execute()
        if msgs_result.data:
            # Reverse to get chronological order
            conversation_history = [
                {"role": m["role"], "content": m["content"]}
                for m in reversed(msgs_result.data)
            ]
    except Exception:
        pass

    # 3) Save user message
    try:
        supabase.table("messages").insert({
            "conversation_id": conversation_id,
            "role": "user",
            "content": request.message,
        }).execute()
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to save message: {str(e)}")

    # 3b) Title a brand-new conversation off the request path. This is a second
    # LLM call; running it inline used to add its whole latency to the first
    # message of every conversation, for a string the chat screen never shows.
    if request.conversation_id is None:
        _generate_title_in_background(conversation_id, request.message)

    # 4) Build data inventory
    inventory = build_data_inventory(supabase, request.user_id)

    # 5) Fetch conditional data. Each piece is optional — see `_safe`.
    round_stats_text = _safe(
        "round stats",
        lambda: fetch_round_stats_summary(supabase, request.user_id),
        "",
    ) if inventory["has_round_stats"] else ""

    trend_text = _safe(
        "trends",
        lambda: fetch_trend_summary(supabase, request.user_id),
        "",
    ) if inventory["has_trends"] else ""

    # 5a) The player as the Profile screen sees them — same numbers, same code.
    player_data = _safe("player profile", lambda: load_player_data(supabase, request.user_id), None)
    profile = _safe(
        "player profile", lambda: build_player_profile(request.user_id, player_data), None,
    ) if player_data else None
    player_context = _safe(
        "player context", lambda: format_player_context(profile, player_data), "",
    ) if profile else ""

    sg_summary = "No SG data available."
    shot_history_text = "No relevant shot history found."

    if inventory["has_shots"]:
        similar_shots, sg_summary = _safe(
            "shot history",
            lambda: fetch_shot_history(supabase, request.user_id, request.message),
            ([], "No SG data available."),
        )
        context_blocks = []
        for i, shot in enumerate(similar_shots, 1):
            sg_value = shot.get("sg_value")
            sg_note = f" (SG: {_num(sg_value, '+.2f')})" if sg_value is not None else ""
            context_blocks.append(f"Shot {i}: {shot.get('narrative', '')}{sg_note}")
        shot_history_text = "\n".join(context_blocks) if context_blocks else "No relevant shot history found."

    reflection_text = _safe(
        "reflections",
        lambda: fetch_reflections(supabase, request.user_id),
        "",
    ) if inventory["has_reflections"] else ""

    # 6) Build prompts
    return CoachTurn(
        conversation_id=conversation_id,
        system_prompt=build_system_prompt(inventory, coach_guidance(profile, date.today())),
        user_prompt=build_user_prompt(
            question=request.message,
            inventory=inventory,
            round_stats_text=round_stats_text,
            trend_text=trend_text,
            shot_history_text=shot_history_text,
            sg_summary=sg_summary,
            reflection_text=reflection_text,
            conversation_history=conversation_history,
            player_context=player_context,
        ),
        # Confidence reflects how much data backs the answer, so we can compute
        # it here rather than asking the model to rate its own certainty.
        confidence=determine_confidence(inventory),
        inventory=inventory,
    )


def _generate_title_in_background(conversation_id: int, first_message: str) -> None:
    """Title a new conversation on a daemon thread. Never blocks the reply."""
    def _run():
        try:
            generated_title = generate_title(first_message)
            if generated_title:
                get_supabase().table("conversations").update({
                    "title": generated_title
                }).eq("id", conversation_id).execute()
                logger.info(f"Generated title for conv {conversation_id}: '{generated_title}'")
        except Exception as e:  # noqa: BLE001 — a missing title must never break chat
            logger.warning(f"Title generation failed for conv {conversation_id}: {e}")

    threading.Thread(target=_run, name=f"title-{conversation_id}", daemon=True).start()


def _save_assistant_message(supabase, conversation_id: int, answer: str) -> None:
    try:
        supabase.table("messages").insert({
            "conversation_id": conversation_id,
            "role": "assistant",
            "content": answer,
        }).execute()
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to save assistant message: {str(e)}")


def _drill_models(drills: List[Drill]) -> List[DrillRecommendation]:
    return [
        DrillRecommendation(
            priority=d.priority,
            focus_area=d.focus_area,
            drill_name=d.drill_name,
            steps=d.steps,
            instructions=d.instructions,
            expected_outcome=d.expected_outcome,
        )
        for d in drills
    ]


@app.post("/api/v1/coach/chat", response_model=CoachChatResponse)
def coach_chat(request: CoachChatRequest):
    """
    Conversational AI Coach (buffered).

    Same contract as always. Internally it now runs the streaming generator to
    completion and parses the line-tagged format, so there is one code path and
    one output format shared with `/coach/chat/stream`.

    New clients should prefer the streaming endpoint: this one cannot answer
    before the model has finished, which for a long reply exceeds the 100s
    Cloudflare allows the origin and comes back to the app as a 524.
    """
    request_start = time.time()
    supabase = get_supabase()

    turn = prepare_coach_turn(supabase, request)

    llm_start = time.time()
    try:
        result = generate_coach_answer(turn.system_prompt, turn.user_prompt, conversation_id=turn.conversation_id)
    except Exception as e:
        llm_elapsed = time.time() - llm_start
        logger.error(f"LLM generation failed after {llm_elapsed:.2f}s: {str(e)}")
        raise HTTPException(status_code=502, detail=f"LLM generation failed: {str(e)}")
    llm_elapsed = time.time() - llm_start

    _save_assistant_message(supabase, turn.conversation_id, result.answer)

    total_elapsed = time.time() - request_start
    logger.info(
        f"Coach chat completed: conv_id={turn.conversation_id}, "
        f"llm_time={llm_elapsed:.2f}s, total_time={total_elapsed:.2f}s, "
        f"data_inventory={turn.inventory}"
    )

    return CoachChatResponse(
        conversation_id=turn.conversation_id,
        message=Message(role="assistant", content=result.answer),
        answer=result.answer,
        confidence=turn.confidence,
        key_insights=result.key_insights,
        drill_recommendations=_drill_models(result.drills),
    )


# ──────────────────────────────────────────────────────────────────────────────
# STREAMING COACH ENDPOINT
# ──────────────────────────────────────────────────────────────────────────────

# How long to go without sending anything before emitting an SSE keepalive.
# Cloudflare gives the origin 100s to start responding and will drop a stream
# that then goes quiet, so we make sure it never does.
_HEARTBEAT_SECONDS = 15.0


def _with_heartbeat(iterator, interval: float):
    """Yield from a blocking iterator, or ``None`` whenever ``interval`` passes with nothing.

    Reasoning models think silently before their first token — over a minute on
    Grok — and a quiet pipe that long gets cut by Cloudflare. Pulling the
    iterator on a worker thread lets the caller send a keepalive meanwhile.
    """
    items: "queue.Queue[tuple[str, Any]]" = queue.Queue()

    def pump():
        try:
            for item in iterator:
                items.put(("item", item))
        except BaseException as e:  # noqa: BLE001 — re-raised on the caller's side
            items.put(("error", e))
        else:
            items.put(("done", None))

    threading.Thread(target=pump, daemon=True).start()
    while True:
        try:
            kind, value = items.get(timeout=interval)
        except queue.Empty:
            yield None
            continue
        if kind == "item":
            yield value
        elif kind == "error":
            raise value
        else:
            return


def _sse(event: str, data: Dict[str, Any]) -> str:
    """One Server-Sent Event. JSON here is a wire detail — the model never sees it."""
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _drill_event(drill: Drill) -> Dict[str, Any]:
    return {
        "index": drill.index,
        "priority": drill.priority,
        "drill_name": drill.drill_name,
        "focus_area": drill.focus_area,
        "steps": drill.steps,
        "instructions": drill.instructions,
        "expected_outcome": drill.expected_outcome,
    }


@app.post("/api/v1/coach/chat/stream")
def coach_chat_stream(request: CoachChatRequest):
    """
    Conversational AI Coach (streaming, Server-Sent Events).

    Events, in order:
      `meta`    {conversation_id, confidence}  — as soon as the conversation exists
      `delta`   {text}                         — prose to append, many of these
      `insight` {text}                         — one completed @insight
      `drill`   {index, priority, drill_name, focus_area, steps, instructions,
                 expected_outcome}             — re-sent as fields arrive; upsert on `index`
      `done`    {answer}                       — the full prose, already saved
      `error`   {detail}                       — terminal; nothing follows

    The first bytes go out before any database work, which is what keeps
    Cloudflare from timing the request out at 100s.
    """
    request_start = time.time()
    supabase = get_supabase()

    def event_stream():
        # Flush immediately. This is the whole point: Cloudflare's 100s budget is
        # time-to-first-byte, so responding now means a slow reply can never 524.
        yield ": connected\n\n"

        # Prep is blocking, so run it off-thread and keep the pipe warm.
        try:
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(prepare_coach_turn, supabase, request)
                while True:
                    try:
                        turn = future.result(timeout=_HEARTBEAT_SECONDS)
                        break
                    except FuturesTimeout:
                        yield ": ping\n\n"
        except HTTPException as e:
            yield _sse("error", {"detail": e.detail})
            return
        except Exception as e:  # noqa: BLE001
            logger.error(f"Coach prep failed: {e}")
            yield _sse("error", {"detail": f"Failed to prepare coach turn: {e}"})
            return

        yield _sse("meta", {
            "conversation_id": turn.conversation_id,
            "confidence": turn.confidence,
        })

        parser = CoachStreamParser()
        prose: List[str] = []
        llm_start = time.time()

        def render(event) -> str | None:
            if isinstance(event, Delta):
                prose.append(event.text)
                return _sse("delta", {"text": event.text})
            if isinstance(event, Insight):
                return _sse("insight", {"text": event.text})
            if isinstance(event, Drill):
                return _sse("drill", _drill_event(event))
            return None

        try:
            for chunk in _with_heartbeat(
                stream_coach_response(
                    turn.system_prompt, turn.user_prompt, conversation_id=turn.conversation_id
                ),
                _HEARTBEAT_SECONDS,
            ):
                if chunk is None:
                    yield ": ping\n\n"
                    continue
                for event in parser.feed(chunk):
                    payload = render(event)
                    if payload:
                        yield payload
            for event in parser.finish():
                payload = render(event)
                if payload:
                    yield payload
        except Exception as e:  # noqa: BLE001
            llm_elapsed = time.time() - llm_start
            logger.error(f"LLM streaming failed after {llm_elapsed:.2f}s: {e}")
            # Headers are long gone, so the failure has to travel as an event.
            # Anything already streamed stays on screen and is saved below.
            yield _sse("error", {"detail": f"LLM generation failed: {e}"})
            answer = "".join(prose).strip()
            if answer:
                try:
                    _save_assistant_message(supabase, turn.conversation_id, answer)
                except Exception:
                    pass
            return

        llm_elapsed = time.time() - llm_start
        answer = "".join(prose).strip()

        try:
            _save_assistant_message(supabase, turn.conversation_id, answer)
        except HTTPException as e:
            yield _sse("error", {"detail": e.detail})
            return

        total_elapsed = time.time() - request_start
        logger.info(
            f"Coach stream completed: conv_id={turn.conversation_id}, "
            f"llm_time={llm_elapsed:.2f}s, total_time={total_elapsed:.2f}s, "
            f"data_inventory={turn.inventory}"
        )
        yield _sse("done", {"answer": answer})

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            # Tell nginx-style proxies not to buffer; without it a reverse proxy
            # can hold the whole stream and hand back one blob at the end.
            "X-Accel-Buffering": "no",
        },
    )


# ──────────────────────────────────────────────────────────────────────────────
# CONVERSATION LIST ENDPOINTS
# ──────────────────────────────────────────────────────────────────────────────

@app.get("/api/v1/coach/conversations")
def get_conversations(user_id: str, limit: int = 10):
    """List conversations for a user."""
    supabase = get_supabase()
    
    try:
        result = supabase.table("conversations").select("*").eq("user_id", user_id).order("updated_at", desc=True).limit(limit).execute()
        conversations = result.data or []
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Failed to fetch conversations: {str(e)}")
    
    # Get message counts and previews
    summaries = []
    for conv in conversations:
        conv_id = conv["id"]
        try:
            msgs_result = supabase.table("messages").select("*").eq("conversation_id", conv_id).order("created_at", desc=True).limit(2).execute()
            msgs = msgs_result.data or []
            msg_count = len(msgs)
            preview = msgs[-1]["content"][:50] + "..." if msgs else ""
        except Exception:
            msg_count = 0
            preview = ""
        
        summaries.append(ConversationSummary(
            id=conv_id,
            title=conv.get("title"),
            round_id=conv.get("round_id"),
            message_count=msg_count,
            last_message_at=conv.get("updated_at"),
            preview=preview,
        ))
    
    return {"conversations": summaries}


@app.get("/api/v1/coach/conversations/{conversation_id}/messages")
def get_conversation_messages(conversation_id: int, user_id: str):
    """Get messages for a conversation."""
    supabase = get_supabase()
    
    # Verify conversation belongs to user
    try:
        conv_result = supabase.table("conversations").select("*").eq("id", conversation_id).eq("user_id", user_id).single().execute()
        if not conv_result.data:
            raise HTTPException(status_code=404, detail="Conversation not found")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to verify conversation: {str(e)}")
    
    try:
        result = supabase.table("messages").select("*").eq("conversation_id", conversation_id).order("created_at").execute()
        messages = result.data or []
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Failed to fetch messages: {str(e)}")
    
    return {
        "conversation_id": conversation_id,
        "messages": [
            Message(
                role=m["role"],
                content=m["content"],
                created_at=m.get("created_at"),
            ) for m in messages
        ],
    }


# ──────────────────────────────────────────────────────────────────────────────
# ROUND HISTORY ENDPOINT
# ──────────────────────────────────────────────────────────────────────────────

@app.get("/api/v1/rounds")
def get_rounds(user_id: str, limit: int = 10):
    """
    Retrieve round history with stats for a player.
    """
    supabase = get_supabase()
    
    try:
        result = supabase.table("rounds").select("*, round_stats(*)").eq("user_id", user_id).order("round_date", desc=True).limit(limit).execute()
        rounds = result.data or []
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Failed to fetch rounds: {str(e)}")
    
    return {
        "user_id": user_id,
        "count": len(rounds),
        "rounds": rounds,
    }
