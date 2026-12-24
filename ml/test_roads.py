"""Tests for the OpenStreetMap road index (build_roads.py + roads.py).

All data here is synthetic and written to tmp_path; the real pbf is never read.
"""
import math
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import build_roads
import roads

R = 6_371_000.0
ML_DIR = Path(__file__).resolve().parent


def _haversine_m(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R * math.asin(math.sqrt(a))


def _write_index(tmp_path, ways):
    """ways: list of (lat_array, lon_array, cls). Densified, saved as the build step would."""
    lats, lons, clss = [], [], []
    for lat, lon, cls in ways:
        dl, dn = build_roads.densify(np.asarray(lat, float), np.asarray(lon, float))
        lats.append(dl)
        lons.append(dn)
        clss.append(np.full(len(dl), cls, dtype=np.int8))
    path = tmp_path / "roads.npz"
    np.savez_compressed(
        path,
        lat=np.concatenate(lats).astype(np.float32),
        lon=np.concatenate(lons).astype(np.float32),
        cls=np.concatenate(clss).astype(np.int8),
    )
    return str(path)


# --- classification -------------------------------------------------------

def test_road_class_table():
    assert build_roads.road_class({"highway": "motorway"}) == 6
    assert build_roads.road_class({"highway": "primary_link"}) == 4
    assert build_roads.road_class({"highway": "residential"}) == 1
    assert build_roads.road_class({"highway": "living_street"}) == 0
    assert build_roads.road_class({"highway": "service"}) is None
    assert build_roads.road_class({"highway": "footway"}) is None
    assert build_roads.road_class({"name": "no highway tag"}) is None


# --- geometry -------------------------------------------------------------

def test_densify_spacing():
    lat = np.array([13.75, 13.75 + 100 / 111_195])  # ~100 m apart, due north
    lon = np.array([100.5, 100.5])
    dl, dn = build_roads.densify(lat, lon, max_m=25.0)
    assert len(dl) >= 5
    assert dl[0] == lat[0] and dn[0] == lon[0]
    assert dl[-1] == lat[-1] and dn[-1] == lon[-1]
    gaps = [_haversine_m(dl[i], dn[i], dl[i + 1], dn[i + 1]) for i in range(len(dl) - 1)]
    assert max(gaps) <= 25.0 + 0.01


def test_densify_uniform_on_dense_nodes():
    # 500 m way made of 5 m segments: must come back resampled at 25 m, not kept dense
    n = 101
    lat = np.full(n, 13.75)
    lon = np.linspace(100.5, 100.5 + 500 / (R * math.pi / 180 * math.cos(math.radians(13.75))), n)
    dl, dn = build_roads.densify(lat, lon, max_m=25.0)
    assert 20 <= len(dl) <= 22  # 21 points ±1
    assert dl[0] == lat[0] and dn[0] == lon[0]
    assert dl[-1] == lat[-1] and dn[-1] == lon[-1]
    gaps = [_haversine_m(dl[i], dn[i], dl[i + 1], dn[i + 1]) for i in range(len(dl) - 1)]
    assert max(gaps) <= 25.0 + 0.01
    assert abs(np.mean(gaps[:-1]) - 25.0) <= 2.5  # within 10 % of 25 m, last gap excluded


def test_way_entering_box_is_kept():
    # first node 0.5 deg west of the box, last node inside: inside points must survive
    lon = np.array([99.5, 100.5])
    lat = np.array([13.75, 13.75])
    res = build_roads.way_to_arrays({"highway": "motorway"}, lat, lon)
    assert res is not None
    wl, wn, wc = res
    assert len(wn) > 0
    assert np.all(wn >= 100.00) and np.all(wn <= 101.10)
    assert set(wc.tolist()) == {6}


def test_clip_to_box_keeps_inside_points():
    lon = np.linspace(100.9, 101.2, 61)  # crosses the 101.10 east edge
    lat = np.full_like(lon, 13.75)
    dl, dn = build_roads.densify(lat, lon)
    cl, cn = build_roads.clip_to_box(dl, dn)
    assert len(cl) > 0
    assert len(cl) < len(dl)
    assert np.all(cn >= 100.00) and np.all(cn <= 101.10)
    assert np.all(cl >= 13.40) and np.all(cl <= 14.40)


def test_way_handling_with_plain_lists():
    lats = [13.75, 13.75]
    lons = [100.5, 100.5 + 0.01]
    res = build_roads.way_to_arrays({"highway": "primary_link"}, lats, lons)
    assert res is not None
    wl, wn, wc = res
    assert len(wl) == len(wn) == len(wc) >= 5
    assert set(wc.tolist()) == {4}
    assert build_roads.way_to_arrays({"highway": "footway"}, lats, lons) is None
    assert build_roads.way_to_arrays({"highway": "primary"}, [13.75], [100.5]) is None


# --- lookup ---------------------------------------------------------------

def test_features_distances(tmp_path):
    primary = (np.full(41, 13.75), np.linspace(100.50, 100.52, 41), 4)
    residential = (np.full(41, 13.80), np.linspace(100.50, 100.52, 41), 1)
    p = _write_index(tmp_path, [primary, residential])
    idx = roads.load_index(p)
    df = idx.features(np.array([13.76]), np.array([100.51]))
    assert abs(df.loc[0, "road_major_m"] - 1112) / 1112 < 0.05
    assert df.loc[0, "road_any_class"] == 4


def test_distance_capped_at_20km(tmp_path):
    # only class-4 road at lat 13.75; pin ~50 km north
    p = _write_index(tmp_path, [(np.full(41, 13.75), np.linspace(100.50, 100.52, 41), 4)])
    df = roads.load_index(p).features(np.array([13.75 + 0.45]), np.array([100.51]))
    assert df.loc[0, "road_major_m"] == 20000
    assert df.loc[0, "road_any_m"] == 20000
    assert df.loc[0, "road_secondary_m"] == 20000


def test_chunked_lookup_matches_single_pass(tmp_path, monkeypatch):
    p = _write_index(tmp_path, [(np.full(41, 13.75), np.linspace(100.50, 100.52, 41), 4)])
    idx = roads.load_index(p)
    lat = np.linspace(13.70, 13.80, 7)
    lon = np.linspace(100.49, 100.53, 7)
    whole = idx.features(lat, lon)
    monkeypatch.setattr(roads, "CHUNK", 2)
    chunked = idx.features(lat, lon)
    pd.testing.assert_frame_equal(whole, chunked)


def test_nan_pin_gives_minus_one(tmp_path):
    p = _write_index(tmp_path, [(np.full(3, 13.75), np.array([100.5, 100.51, 100.52]), 4)])
    df = roads.load_index(p).features(np.array([np.nan]), np.array([100.51]))
    for col in roads.ROAD_FEATURES:
        assert df.loc[0, col] == -1


def test_km_within_500m(tmp_path):
    lat0 = 13.75
    span_deg = 2000 / (R * math.pi / 180 * math.cos(math.radians(lat0)))
    lon_a, lon_b = 100.5, 100.5 + span_deg
    p = _write_index(tmp_path, [(np.array([lat0, lat0]), np.array([lon_a, lon_b]), 3)])
    mid = (lon_a + lon_b) / 2
    df = roads.load_index(p).features(np.array([lat0]), np.array([mid]))
    assert abs(df.loc[0, "road_km_500m"] - 1.0) <= 0.1


def test_index_cached(tmp_path):
    p = _write_index(tmp_path, [(np.array([13.75, 13.76]), np.array([100.5, 100.5]), 2)])
    assert roads.load_index(p) is roads.load_index(p)


# --- OPENPLOT_ROADS switch (prepare_data) ----------------------------------
# FEATURES is fixed at import, so the env-dependent checks run in a fresh
# interpreter. The pytest process never reloads prepare_data.

def _run_py(code, roads_path=None):
    env = {k: v for k, v in os.environ.items() if k != "OPENPLOT_ROADS"}
    env["PYTHONIOENCODING"] = "utf-8"
    if roads_path is not None:
        env["OPENPLOT_ROADS"] = str(roads_path)
    return subprocess.run([sys.executable, "-c", code], cwd=ML_DIR, env=env,
                          capture_output=True, text=True, encoding="utf-8", timeout=300)


def test_features_unchanged_without_roads():
    code = (
        "import sys\n"
        "import prepare_data as p\n"
        "print(p.ROADS_PATH)\n"
        "print(p.FEATURES == p.BASE_FEATURES + list(p.EXTRA_V2) + list(p.EXTRA_V4))\n"
        "print('roads' in sys.modules)\n"
    )
    r = _run_py(code)
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["None", "True", "False"]


def test_features_include_roads_with_env(tmp_path):
    p = _write_index(tmp_path, [(np.full(41, 13.75), np.linspace(100.50, 100.52, 41), 4)])
    code = (
        "import sys\n"
        "import prepare_data as p\n"
        "print('roads' in sys.modules)\n"
        "print(p.FEATURES[-6:] == list(p.roads.ROAD_FEATURES))\n"
        "print(p.ROADS_PATH is not None)\n"
    )
    r = _run_py(code, roads_path=p)
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["True", "True", "True"]


def test_attach_road_features_unpinned_row_is_minus_one(tmp_path):
    import prepare_data
    p = _write_index(tmp_path, [(np.full(41, 13.75), np.linspace(100.50, 100.52, 41), 4)])
    out = pd.DataFrame({"area_sqm": [50.0, 60.0]}, index=[7, 9])
    lat = np.array([13.75, np.nan])
    lon = np.array([100.51, np.nan])
    res = prepare_data.attach_road_features(out, lat, lon, p)
    assert list(res.index) == [7, 9]
    assert res.loc[7, "road_any_class"] == 4
    assert res.loc[7, "road_major_m"] < 50
    for col in roads.ROAD_FEATURES:
        assert res.loc[9, col] == -1


# --- roads sweep (fit_clean_sweep) ------------------------------------------

def test_sweep_config_roads():
    import fit_clean_sweep as fcs
    assert fcs.sweep_config([])["roads"] is False
    cfg = fcs.sweep_config(["--roads"])
    assert cfg["roads"] is True
    assert cfg["ks"] == () and cfg["denoise"] == ()
    assert cfg["out_name"] == "sweep_roads.json"
    assert fcs.sweep_steps((), (), roads=True) == [
        "load + clean", "roads: build frames", "roads: train", "roads: score val"]


def test_roads_sweep_refuses_without_env():
    env = {k: v for k, v in os.environ.items() if k != "OPENPLOT_ROADS"}
    r = subprocess.run([sys.executable, "fit_clean_sweep.py", "--roads"], cwd=ML_DIR,
                       env=env, capture_output=True, text=True, encoding="utf-8", timeout=300)
    assert r.returncode == 2
    assert "OPENPLOT_ROADS" in r.stderr
