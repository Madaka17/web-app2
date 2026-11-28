"""Tests for the OpenStreetMap distance features (osm_features.py, add_features)."""
from __future__ import annotations

import json
from math import pi

import numpy as np
import pandas as pd
import pytest

import osm_features as osm
from prepare_data import (
    EARTH_M, OSM_FEATURES, UNKNOWN, add_features, build_reference,
)

# A fake map: one station, one mall, one road point, all well inside the bbox.
STATION = (13.75, 100.50)
FAKE_RAW = {
    "fetched": "test",
    "rail": [[STATION[0], STATION[1], "Fake station"]],
    "mall": [[13.80, 100.60, "Fake mall"]],
    "hospital": [],
    "school": [],
    "major_road": [[13.76, 100.51]],
}


def _north_m(lat: float, lng: float, metres: float) -> tuple[float, float]:
    """A point `metres` due north of (lat, lng)."""
    return lat + metres / (EARTH_M * pi / 180.0), lng


def _one(features: dict, name: str) -> float:
    return float(features[name][0])


def _write_fake(tmp_path, raw=FAKE_RAW):
    path = tmp_path / "osm_pois.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    return path


# --- osm_features (fake POIs injected directly) -----------------------------

def test_distance_to_known_station():
    pois = osm.build_index(FAKE_RAW)
    lat, lng = _north_m(*STATION, 500.0)
    f = osm.osm_features(np.array([lat]), np.array([lng]), pois=pois)
    assert _one(f, "rail_m") == pytest.approx(500.0, abs=5.0)


def test_far_point_capped():
    pois = osm.build_index(FAKE_RAW)
    f = osm.osm_features(np.array([0.0]), np.array([0.0]), pois=pois)
    assert _one(f, "rail_m") == 50_000
    assert _one(f, "rail_n1k") == 0


def test_nan_pin_unknown():
    pois = osm.build_index(FAKE_RAW)
    f = osm.osm_features(np.array([np.nan]), np.array([np.nan]), pois=pois)
    for name in OSM_FEATURES:
        assert _one(f, name) == -1.0, name


def test_osm_feature_names_and_order():
    pois = osm.build_index(FAKE_RAW)
    f = osm.osm_features(np.array([13.75]), np.array([100.5]), pois=pois)
    assert list(f) == list(OSM_FEATURES)
    assert OSM_FEATURES == (
        "rail_m", "rail_n1k", "mall_m", "hospital_m", "school_n1k",
        "road_m", "cbd_m", "osm_from_pin",
    )


def test_unknown_matches_prepare_data():
    # osm_features cannot import prepare_data (it would be circular), so it keeps
    # its own copy of the sentinel; this keeps the two in step.
    from prepare_data import UNKNOWN as PD_UNKNOWN
    assert osm.UNKNOWN == PD_UNKNOWN


def test_osm_from_pin_flags():
    pois = osm.build_index(FAKE_RAW)
    lat = np.array([13.75, 13.75])
    lng = np.array([100.5, 100.5])
    f = osm.osm_features(lat, lng, pois=pois, from_pin=np.array([1.0, 0.0]))
    assert list(f["osm_from_pin"]) == [1.0, 0.0]


def test_cbd_distance_zero_at_cbd_point():
    pois = osm.build_index(FAKE_RAW)
    f = osm.osm_features(np.array([osm.CBD[0][0]]), np.array([osm.CBD[0][1]]), pois=pois)
    assert _one(f, "cbd_m") == pytest.approx(0.0, abs=1.0)


def test_load_pois_reads_path_and_caches(tmp_path):
    path = _write_fake(tmp_path)
    first = osm.load_pois(path)
    assert osm.load_pois(path) is first
    f = osm.osm_features(np.array([STATION[0]]), np.array([STATION[1]]), pois=first)
    assert _one(f, "rail_m") == pytest.approx(0.0, abs=1.0)


# --- add_features (default POI file, real data) -----------------------------

def _condo_rows(rows):
    """(area_sqm, appraisal_value, latitude, longitude) per listing, one sub-district."""
    area, value, lat, lon = (np.array(col, dtype=float) for col in zip(*rows))
    n = len(rows)
    return pd.DataFrame({
        "collateral_type": ["คอนโด"] * n, "province": ["กรุงเทพมหานคร"] * n,
        "district": ["คลองเตย"] * n, "sub_district": ["คลองเตย"] * n,
        "area_sqm": area, "n_units": [1] * n, "year": [2569] * n,
        "appraisal_value": value, "latitude": lat, "longitude": lon,
    })


def _fit_pinned():
    return _condo_rows([(30.0, 4.5e6, 13.720, 100.56), (40.0, 6e6, 13.721, 100.56)])


def test_add_features_uses_sd_centroid_without_pin():
    ref = build_reference(_fit_pinned())
    probe = _condo_rows([(35.0, 1.0, 13.7205, 100.56)]).drop(
        columns=["appraisal_value", "latitude", "longitude"])
    f = add_features(probe, ref)
    assert f["osm_from_pin"].iloc[0] == 0.0
    assert np.isfinite(f["rail_m"].iloc[0])
    assert f["rail_m"].iloc[0] != UNKNOWN


def test_sd_pins_from_fit_only():
    fit = _fit_pinned()
    val = _condo_rows([(90.0, 9e6, 13.722, 100.56)]).assign(sub_district="อื่นๆ")
    ref = build_reference(pd.concat([fit, val], ignore_index=True))
    fit_only = build_reference(fit)
    assert ("กรุงเทพมหานคร", "คลองเตย", "คลองเตย") in fit_only["sd_pins"].index
    assert ("กรุงเทพมหานคร", "คลองเตย", "อื่นๆ") not in fit_only["sd_pins"].index
    assert ("กรุงเทพมหานคร", "คลองเตย", "อื่นๆ") in ref["sd_pins"].index


def test_old_reference_without_sd_pins_gives_unknown_for_unpinned():
    fit = _fit_pinned()
    ref = build_reference(fit)
    del ref["sd_pins"]
    pinned = fit.head(1).drop(columns="appraisal_value")
    unpinned = pinned.assign(latitude=np.nan, longitude=np.nan)
    f = add_features(pd.concat([pinned, unpinned], ignore_index=True), ref)
    for name in OSM_FEATURES:
        assert f[name].iloc[1] == UNKNOWN, name
    assert f["osm_from_pin"].iloc[0] == 1.0
    assert np.isfinite(f.loc[0, list(OSM_FEATURES)].to_numpy(dtype=float)).all()
