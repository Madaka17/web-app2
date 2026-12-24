"""Request validation at the API boundary: every rejected input gets a 4xx, never a 500.

Run from ml/: .venv/bin/python -m pytest test_api_validation.py
"""
import json

import pytest


@pytest.fixture(scope="module")
def client():
    from api import app
    return app.test_client()


OBJECT_AREA = '"subdistrictId": "103301", "area": 120, "propertyType": "condo"'


def _raw(text: str) -> dict:
    return {"data": text, "content_type": "application/json"}


# (case id, method, path, request kwargs, expected status, expected text in the body)
REJECTED = [
    ("predict-non-object-body", "post", "/api/predict", _raw("[1, 2]"), 400, "error"),
    ("explain-non-object-body", "post", "/api/explain", _raw('"text"'), 400, "error"),
    ("plan-read-non-object-body", "post", "/api/plan/read", _raw("[1]"), 400, "bad_image"),
    ("predict-infinite-nunits", "post", "/api/predict",
     _raw('{%s, "nUnits": Infinity}' % OBJECT_AREA), 400, "nUnits"),
    ("predict-infinite-year", "post", "/api/predict",
     _raw('{%s, "year": Infinity}' % OBJECT_AREA), 400, "year"),
    ("predict-estate-list", "post", "/api/predict",
     {"json": {"subdistrictId": "103301", "area": 120, "propertyType": "condo", "estate": ["in"]}},
     400, "estate"),
    ("plan-read-non-string-mime", "post", "/api/plan/read",
     {"json": {"image": "AAAA", "mime": ["image/png"]}}, 400, "bad_image"),
    ("nearby-nan-lat", "get", "/api/nearby?lat=nan&lng=100.5", {}, 400, "lat"),
    ("nearby-infinite-lng", "get", "/api/nearby?lat=13.7&lng=inf", {}, 400, "lat"),
    ("nearby-lat-out-of-range", "get", "/api/nearby?lat=91&lng=100.5", {}, 400, "lat"),
    ("nearby-lng-out-of-range", "get", "/api/nearby?lat=13.7&lng=181", {}, 400, "lat"),
    ("predict-outside-coverage", "post", "/api/predict",
     {"json": {"lat": 18.79, "lng": 98.98, "area": 120, "propertyType": "condo"}},
     400, "location is outside the covered area"),
    ("explain-outside-coverage", "post", "/api/explain",
     {"json": {"lat": 18.79, "lng": 98.98, "area": 120, "propertyType": "condo"}},
     400, "location is outside the covered area"),
    ("plan-read-body-over-16mb", "post", "/api/plan/read",
     _raw('{"image": "%s"}' % ("A" * (17 * 1024 * 1024))), 413, "bad_image"),
]


@pytest.mark.parametrize(
    "method, path, kwargs, status, text",
    [case[1:] for case in REJECTED],
    ids=[case[0] for case in REJECTED],
)
def test_bad_input_is_rejected_with_a_client_error(client, method, path, kwargs, status, text):
    r = getattr(client, method)(path, **kwargs)
    assert r.status_code == status, r.get_data(as_text=True)[:200]
    assert text in r.get_data(as_text=True)


def test_valid_map_click_inside_coverage_is_priced(client):
    r = client.post("/api/predict", json={
        "lat": 13.7245, "lng": 100.56, "area": 40, "propertyType": "condo", "bedrooms": 1})
    assert r.status_code == 200
    assert json.loads(r.get_data(as_text=True))["predictedPrice"] > 0


def test_map_listing_with_zero_area_is_not_priced_as_a_tiny_one():
    from score_listings import body_for
    row = {"property_type": "ที่ดิน", "area_sqm": 0, "land_sqwa": 75, "latitude": 13.9, "longitude": 100.6}
    assert body_for(row)["area"] == 300
    assert body_for({**row, "land_sqwa": None}) is None
