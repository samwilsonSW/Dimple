"""Course search proximity sort (app/routers/courses.py). Offline."""
from app.routers.courses import distance_miles, sort_by_proximity

LUBBOCK = (33.5779, -101.8552)


def test_distance_lubbock_to_indio_is_about_850_miles():
    assert 800 < distance_miles(*LUBBOCK, 33.7574, -116.2526) < 900


def test_nearest_first_and_missing_coordinates_last():
    courses = [
        {"id": "indio", "latitude": 33.7574, "longitude": -116.2526},
        {"id": "nocoords", "latitude": None, "longitude": None},
        {"id": "lubbock", "latitude": 33.53, "longitude": -101.94},
    ]
    out = sort_by_proximity(courses, *LUBBOCK)
    assert [c["id"] for c in out] == ["lubbock", "indio", "nocoords"]
    assert out[0]["distance_miles"] < 10 and out[-1]["distance_miles"] is None


def test_search_is_cached_and_sorting_does_not_leak_into_the_cache(monkeypatch):
    import app.routers.courses as courses

    calls = []

    def fake_search(q, limit=10):
        calls.append(q)
        return [{"id": "far", "latitude": 40.0, "longitude": -80.0}, {"id": "near", "latitude": 33.5, "longitude": -101.9}]

    monkeypatch.setattr(courses, "search_courses", fake_search)
    courses._SEARCH_CACHE.clear()
    first = courses.search_course_by_name(q="Shadow  Hills", limit=10, lat=33.58, lon=-101.86)
    second = courses.search_course_by_name(q="shadow hills", limit=10, lat=None, lon=None)
    assert calls == ["Shadow  Hills"]                       # second query served from cache
    assert first["courses"][0]["id"] == "near"
    assert second["courses"][0]["id"] == "far"              # unsorted: cache kept API order
    assert "distance_miles" not in second["courses"][0]


def test_rate_limit_becomes_a_clear_429(monkeypatch):
    import pytest
    import requests
    from fastapi import HTTPException
    import app.routers.courses as courses

    def limited(q, limit=10):
        resp = requests.Response()
        resp.status_code = 429
        raise requests.HTTPError(response=resp)

    monkeypatch.setattr(courses, "search_courses", limited)
    courses._SEARCH_CACHE.clear()
    with pytest.raises(HTTPException) as exc:
        courses.search_course_by_name(q="Hillcrest", limit=10, lat=None, lon=None)
    assert exc.value.status_code == 429 and "daily limit" in exc.value.detail
