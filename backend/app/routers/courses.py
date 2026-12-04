"""
Course search and caching endpoints.
"""

import copy
import math
import time

from fastapi import APIRouter, HTTPException, Query
from typing import List, Dict, Any, Optional, Tuple

import requests

from app.services.course_api import search_courses, get_course_details
from app.services.supabase_client import get_supabase

router = APIRouter(prefix="/api/v1/courses", tags=["courses"])


# GolfCourseAPI allows 50 requests a day, and the app searches as the player
# types. Course names don't change, so identical queries are served from
# memory for a day. Per-process: a restart empties it, which is fine.
SEARCH_CACHE_SECONDS = 24 * 3600
_SEARCH_CACHE: Dict[Tuple[str, int], Tuple[float, List[Dict[str, Any]]]] = {}


def distance_miles(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in miles (haversine)."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 3958.8 * 2 * math.asin(math.sqrt(a))


def sort_by_proximity(courses: List[Dict[str, Any]], lat: float, lon: float) -> List[Dict[str, Any]]:
    """Nearest first; courses without coordinates keep their order at the end."""
    for c in courses:
        if c.get("latitude") is not None and c.get("longitude") is not None:
            c["distance_miles"] = round(distance_miles(lat, lon, float(c["latitude"]), float(c["longitude"])), 1)
        else:
            c["distance_miles"] = None
    return sorted(courses, key=lambda c: (c["distance_miles"] is None, c["distance_miles"] or 0))


@router.get("/search")
def search_course_by_name(
    q: str = Query(..., min_length=2, description="Course name search query"),
    limit: int = Query(10, ge=1, le=20),
    lat: Optional[float] = Query(None, ge=-90, le=90, description="Player latitude — sorts results nearest first"),
    lon: Optional[float] = Query(None, ge=-180, le=180, description="Player longitude"),
):
    """
    Search for golf courses by name.
    Queries GolfCourseAPI.com and returns matching courses, nearest first
    when the player's location is given.
    """
    key = (" ".join(q.lower().split()), limit)
    cached = _SEARCH_CACHE.get(key)
    if cached and time.time() - cached[0] < SEARCH_CACHE_SECONDS:
        results = copy.deepcopy(cached[1])
    else:
        try:
            results = search_courses(q, limit=limit)
        except requests.HTTPError as e:
            if e.response is not None and e.response.status_code == 429:
                raise HTTPException(
                    status_code=429,
                    detail="Course search has hit its daily limit. Try again tomorrow, or enter the course manually.",
                )
            raise HTTPException(status_code=502, detail=f"Course API error: {str(e)}")
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"Course API error: {str(e)}")
        _SEARCH_CACHE[key] = (time.time(), copy.deepcopy(results))
    if lat is not None and lon is not None:
        results = sort_by_proximity(results, lat, lon)

    return {
        "query": q,
        "count": len(results),
        "courses": results,
    }


@router.get("/{course_id}")
def get_course(course_id: str):
    """
    Get full course details including tee boxes and hole data.
    Checks cache first, falls back to API.
    """
    supabase = get_supabase()

    # 1) Check cache
    try:
        cached = (
            supabase.table("courses")
            .select("*")
            .eq("external_id", course_id)
            .execute()
        )
        if cached.data and len(cached.data) > 0:
            return {
                "source": "cache",
                "course": cached.data[0],
            }
    except Exception:
        pass  # Not in cache or error, fetch from API

    # 2) Fetch from API
    try:
        course_data = get_course_details(course_id)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Course API error: {str(e)}")

    # 3) Cache in Supabase
    try:
        cache_row = {
            "external_id": course_data["id"],
            "name": course_data["name"],
            "club_name": course_data.get("club_name", ""),
            "city": course_data.get("city", ""),
            "state": course_data.get("state", ""),
            "country": course_data.get("country", ""),
            "holes_count": course_data.get("holes_count", 18),
            "tee_data": course_data.get("tees", []),
            "hole_data": course_data.get("holes", []),
        }
        supabase.table("courses").insert(cache_row).execute()
    except Exception:
        pass  # Don't fail if cache insert fails

    return {
        "source": "api",
        "course": course_data,
    }
