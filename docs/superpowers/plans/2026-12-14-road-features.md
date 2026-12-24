# Road Access Features Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give the model road-access facts at every map pin (distance to main roads, class of the nearest road, road density) from OpenStreetMap, aimed at land (validation MdAPE ~30%), and measure it with the usual protocol.

**Architecture:** `ml/build_roads.py` downloads the Geofabrik Thailand extract once, keeps drivable `highway` ways inside the Bangkok-metro box, densifies them to ≤ 25 m and saves one `.npz` index. `ml/roads.py` loads it into per-class BallTrees and returns six numeric columns for any lat/lon. `prepare_data.add_features` attaches them when `OPENPLOT_ROADS` names the index; unset keeps today's features exactly. A sweep run compares one with-roads training against the no-roads baseline on validation.

**Tech Stack:** Python 3.14 (ml/.venv), pyosmium 4.4 (build only), numpy, sklearn BallTree, pytest.

**Spec (agreed 2026-12-14, user: "ทำต่อได้เลย" to OSM road features for land):**
- Source: Geofabrik `https://download.geofabrik.de/asia/thailand-latest.osm.pbf` (332 MB, ODbL; credit "© OpenStreetMap contributors" in README).
- Features for every type (the model learns per type); unknown pin → -1.
- Validation first against the no-cleaning baseline 12.879% (`models_cleaning/sweep.json`); if overall val improves **or** land val improves with overall no worse than +0.05 pt, train final and score locked test once. Success: test overall < 12.05% and condo ≤ 10.11%; land reported separately.
- Serving (`api.py`) is NOT wired in this plan; only if the test passes, as a later step.
- Branch `feat/road-features` (from `feat/denoise-labels`). No merge, push or deploy.

## Global Constraints

- Run from `D:\web-app2-main\ml` with `.venv\Scripts\python.exe`, `PYTHONIOENCODING=utf-8`.
- `OPENPLOT_ROADS` unset/empty → FEATURES and every frame identical to today.
- Raw OSM file and index live in `Data/osm/` and are git-ignored (add `Data/osm/` to `.gitignore`).
- Box: lat 13.40–14.40, lon 100.00–101.10.
- Drivable classes and ordinal: motorway 6, trunk 5, primary 4, secondary 3, tertiary 2, unclassified / residential 1, living_street 0; `*_link` takes its parent's value. Everything else (service, track, footway, path, cycleway, construction, proposed …) is ignored.
- Outputs of runs only under `ml/models_roads/`.
- Commit trailer `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. Pin with NaN lat/lon → all six features -1, no BallTree call on NaN.
2. Distances in metres via haversine on radians (earth radius 6,371,000 m), not degrees.
3. A way crossing the box edge keeps only the inside segment points (no points outside the box).
4. Densify: consecutive points of one way never more than 25 m apart; ways are not joined to each other.
5. Index loaded once per process (module cache), not once per `add_features` call.

---

### Task 1: Road index builder and lookup

**Files:** Create `ml/build_roads.py`, `ml/roads.py`, `ml/test_roads.py`; Modify `ml/requirements.txt` (add `osmium==4.4.0` under a "# build-only" comment), `.gitignore`.

**Interfaces – Produces:**
- `build_roads.densify(lat: np.ndarray, lon: np.ndarray, max_m: float = 25.0) -> tuple[np.ndarray, np.ndarray]` (one way's polyline → densified points, endpoints kept).
- `build_roads.road_class(tags: dict) -> int | None` (ordinal above, None if ignored).
- `build_roads.main(argv)`: `--pbf Data/osm/thailand-latest.osm.pbf` (downloaded with `requests` streaming if missing), `--out Data/osm/roads_bkk.npz`; saves arrays `lat` (float32), `lon` (float32), `cls` (int8); prints way and point counts.
- `roads.ROAD_FEATURES = ("road_major_m", "road_secondary_m", "road_tertiary_m", "road_any_m", "road_any_class", "road_km_500m")`.
- `roads.load_index(path: str) -> RoadIndex` (cached by path). `RoadIndex.features(lat: np.ndarray, lon: np.ndarray) -> pd.DataFrame` with those columns:
  - `road_major_m`: distance to nearest class ≥ 4; `road_secondary_m`: class ≥ 3; `road_tertiary_m`: class ≥ 2; `road_any_m`: any class (all metres, capped at 20,000);
  - `road_any_class`: class of the nearest road point;
  - `road_km_500m`: count of road points (any class) within 500 m × 25 / 1000 (≈ km of road).
  - NaN pin → -1 in every column.

- [ ] **Step 1: Failing tests** in `ml/test_roads.py` (synthetic index written to `tmp_path`, never the real file): `test_road_class_table` (motorway→6, primary_link→4, residential→1, living_street→0, service→None, footway→None); `test_densify_spacing` (two points 100 m apart → ≥ 5 points, every gap ≤ 25 m, endpoints equal input; Focus 4); `test_features_distances` (a primary road along lat 13.75 and a residential road along lat 13.80; pin at 13.76 → `road_major_m` ≈ 1,112 m ± 5 %, `road_any_class` 4; Focus 2); `test_nan_pin_gives_minus_one` (Focus 1); `test_km_within_500m` (straight 2 km road densified, pin on it → ≈ 1.0 km ± 0.1); `test_index_cached` (`load_index(p) is load_index(p)`; Focus 5); `test_clip_to_box` (a way half outside the box keeps only inside points; Focus 3 — test the clip helper directly).
- [ ] **Step 2:** `.venv\Scripts\python.exe -m pip install osmium==4.4.0`; run `pytest test_roads.py -q` → FAIL.
- [ ] **Step 3:** Implement. One BallTree (haversine) per threshold set (≥4, ≥3, ≥2, all), built lazily on first use.
- [ ] **Step 4:** Tests PASS; `pytest test_pipeline.py -q` unchanged.
- [ ] **Step 5:** Commit `feat(ml): OpenStreetMap road index builder and lookup`.

### Task 2: Wire into features + sweep

**Files:** Modify `ml/prepare_data.py`, `ml/fit_clean_sweep.py`; Create `ml/run_roads_sweep.cmd`, `ml/run_roads_final.cmd`; Test `ml/test_roads.py`.

**Interfaces:**
- `prepare_data.ROADS_PATH` = `os.environ.get("OPENPLOT_ROADS") or None`, read at import like `EXTRA_DATA`. When set: `FEATURES = BASE_FEATURES + list(EXTRA_V2) + list(roads.ROAD_FEATURES)` and `add_features` attaches `load_index(ROADS_PATH).features(lat, lon)` columns (lat/lon read before they are filled with UNKNOWN). When unset: no import of `roads`, FEATURES unchanged.
- `fit_clean_sweep.py --roads`: one run, `clean_k=None`, no denoise, label `roads`, output `OUT / "sweep_roads.json"` (`{"runs": [run], "best": run}`; run dict as the default sweep plus `"roads": ROADS_PATH`). Refuse (exit 2 with a message) if `OPENPLOT_ROADS` is unset.
- `run_roads_sweep.cmd`: env block of `run_clean_sweep.cmd`, `OPENPLOT_ROADS=%~dp0..\Data\osm\roads_bkk.npz`, `OPENPLOT_MODELS_DIR=%~dp0models_roads`, runs `fit_clean_sweep.py --roads`, log `models_roads\sweep_roads.log`.
- `run_roads_final.cmd`: same env (blank CLEAN_K and DENOISE), runs `train_models.py`, log `models_roads\train.log`.

- [ ] **Step 1: Failing tests:** `test_features_unchanged_without_roads` (subprocess or importlib reload with env unset → `ROAD_FEATURES` not in `FEATURES`); `test_features_include_roads_with_env` (env set to a synthetic index → all six in FEATURES, and `add_features` on a two-row frame yields them, -1 for the unpinned row); `test_sweep_config_roads`.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** `pytest test_roads.py test_fit_clean.py test_pipeline.py test_tune_experiment.py -q` → PASS.
- [ ] **Step 5:** Commit `feat(ml): OPENPLOT_ROADS switch and roads sweep`.

### Task 3: Build, runs, README (controller)

- [ ] `python build_roads.py` → `Data/osm/roads_bkk.npz`; spot-check: a known main-road pin (Sukhumvit, 13.7370, 100.5600) → `road_major_m` < 100.
- [ ] `run_roads_sweep.cmd` (~13 min). Apply the spec's go/no-go rule.
- [ ] If go: `run_roads_final.cmd`; `compare_runs.py` vs `models_baseline_oct` and `models_2026-12` with the October lock; rename outputs.
- [ ] README section "Road access features (not served)" with OSM credit, numbers, verdict. Commit.
