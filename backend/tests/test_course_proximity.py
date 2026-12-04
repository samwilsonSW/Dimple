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
