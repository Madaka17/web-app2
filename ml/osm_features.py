"""Distances from a point to OpenStreetMap features (rail, malls, hospitals,
schools, major roads) and to the Bangkok CBD.

Data comes from data/osm_pois.json, written once by fetch_osm.py. This module
does not import prepare_data (prepare_data imports it), so the sentinel and
earth radius are repeated here; test_osm.py checks they match.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
from sklearn.neighbors import BallTree

HERE = Path(__file__).parent
DEFAULT_POIS = HERE / "data" / "osm_pois.json"
EARTH_M = 6_371_000.0  # == prepare_data.EARTH_M
UNKNOWN = -1.0  # == prepare_data.UNKNOWN
# Distances past this, and counts with nothing nearby, stand for "far away".
OSM_CAP_M = 50_000.0
NEAR_M = 1_000.0
# Siam, Sala Daeng, Asok.
CBD = [(13.7456, 100.5347), (13.7286, 100.5343), (13.7370, 100.5603)]

_CACHE: dict[Path, dict] = {}


def _tree(points) -> BallTree | None:
    if not len(points):
        return None
    coords = np.array([[p[0], p[1]] for p in points], dtype=float)
    return BallTree(np.radians(coords), metric="haversine")


def build_index(raw: dict) -> dict:
    """BallTree per category from the JSON structure written by fetch_osm.py."""
    index = {name: _tree(raw.get(name, [])) for name in ("rail", "mall", "hospital", "school", "major_road")}
    index["cbd"] = _tree(CBD)
    return index


def load_pois(path: Path = DEFAULT_POIS) -> dict:
    """The index for one POI file, built once per path."""
    if path not in _CACHE:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        _CACHE[path] = build_index(raw)
    return _CACHE[path]


def _nearest_m(tree: BallTree | None, X: np.ndarray) -> np.ndarray:
    if tree is None or not len(X):
        return np.full(len(X), OSM_CAP_M)
    dist, _ = tree.query(X, k=1)
    return np.minimum(dist[:, 0] * EARTH_M, OSM_CAP_M)


def _count_near(tree: BallTree | None, X: np.ndarray) -> np.ndarray:
    if tree is None or not len(X):
        return np.zeros(len(X))
    return tree.query_radius(X, r=NEAR_M / EARTH_M, count_only=True).astype(float)


def osm_features(lat, lng, pois: dict | None = None, from_pin=None) -> dict[str, np.ndarray]:
    """One column per OSM_FEATURES name for each (lat, lng). A missing point
    (NaN) gives UNKNOWN in every column.

    from_pin says where each point came from: 1.0 for a map pin, 0.0 for a
    sub-district centroid. Left unset, every point with coordinates is 1.0.
    """
    if pois is None:
        pois = load_pois()
    lat = np.asarray(lat, dtype=float)
    lng = np.asarray(lng, dtype=float)
    finite = np.isfinite(lat) & np.isfinite(lng)
    X = np.radians(np.column_stack([np.where(finite, lat, 0.0), np.where(finite, lng, 0.0)]))

    out = {
        "rail_m": _nearest_m(pois["rail"], X),
        "rail_n1k": _count_near(pois["rail"], X),
        "mall_m": _nearest_m(pois["mall"], X),
        "hospital_m": _nearest_m(pois["hospital"], X),
        "school_n1k": _count_near(pois["school"], X),
        "road_m": _nearest_m(pois["major_road"], X),
        "cbd_m": _nearest_m(pois["cbd"], X),
    }
    pin = np.where(finite, 1.0, UNKNOWN) if from_pin is None else np.asarray(from_pin, dtype=float)
    out["osm_from_pin"] = np.where(finite, pin, UNKNOWN)
    return {name: np.where(finite, col, UNKNOWN) for name, col in out.items()}
