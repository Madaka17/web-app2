# ML Accuracy Improvement Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Raise R² and lower MdAPE of the served price ensemble across the three input views (click, dropdown, listing). Accept a change only when validation shows it helps. Show training progress in the terminal as numbered steps, in real time.

**Architecture:** A validation harness (`ml/evaluate.py`) trains the ensemble under a named `Config` and scores the three val views. It then applies the acceptance rule and appends the result to `ml/models/experiments.jsonl`. The harness tries the levers one at a time, each on top of the current best config. Levers that pass are wired into `train_models.py` / `api.py`. Test is opened once, at the end. A small `ml/progress.py` prints numbered steps, % and ETA for every stage and every model's iterations.

**Tech Stack:** Python 3 (ml/.venv), pandas, numpy, scikit-learn BallTree, CatBoost 1.2.10, LightGBM 4.7.0, XGBoost 3.4.1, Optuna (new), Flask, pytest. Overpass API (OpenStreetMap), called once to build a committed data file.

**Spec:** Decisions settled with the user in conversation on 2026-11-28 (no separate spec file):
- All three views count equally.
- Allowed levers: label-noise cleaning, features from existing data, OSM open data (rail + POIs), Optuna tuning, stacking.
- Decide on validation only. Open test once at the end.
- Acceptance rule: see Global Constraints.
- Machine-time budget: about 6 h.
- If a lever wins, replace the served model.
- Work on a new branch, commit each accepted step, no push.
- Progress shows in the terminal only. No frontend change.

## Global Constraints

- Branch: `ml-accuracy` from `main`. Commit per task. Never push.
- Touch only `ml/`, `.gitignore` and this plan. Never touch `web-app2/` or `src/`.
- Protocol is unchanged: `prepare_data.split` gives the fit/val/test folds.
  - Val and test rows are described by references built from fit rows only.
  - Fit rows are described out-of-fold (`build_training_frame`).
- **Acceptance rule** (`evaluate.accept`). `base` and `cand` are val metrics for views `click`, `dropdown` and `listing`. Accept only when all of these hold:
  - `mean(cand.MdAPE) < mean(base.MdAPE)`
  - `mean(cand.R2) > mean(base.R2)`
  - for every view: `cand.MdAPE - base.MdAPE <= 0.2`
- **Test rows are never scored by `evaluate.py`.** Only Task 8 scores test, once.
- Ensemble weights: the same constrained grid as `train_models.main` (step 0.05, min weight 0.10), picked on val `click` R².
- Full experiment runs take about 15–20 min each, longer than a subagent's 10-min shell limit. The implementer verifies with `--quick` (200 trees). The **controller** runs full configs in the background and records the accept/reject decision.
- Python commands run from `ml/` with `PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe ...` (Git Bash).
- Every new feature must be finite for every row: no NaN, and `UNKNOWN = -1.0` where the feature is not knowable.

## Review Focus

1. **Leakage through new references.** The OSM sub-district centroids, `proj_area`, and the noise anchors must be built from fit rows only, never from val or test rows. Task 3 and Task 4 each pin this with a test.
2. **A request with no pin (dropdown).** OSM features fall back to the sub-district centroid, or to `UNKNOWN` when no centroid exists. They are never NaN and never crash. Task 5 pins this.
3. **A pin far from any POI or outside the bbox.** Distances are finite and capped at `OSM_CAP_M = 50_000.0`, and counts are 0. Task 5 pins this.
4. **Bundle and feature drift.** `api.py`, `calibrate.py` and the tests must read `BUNDLE["features"]`, not `prepare_data.FEATURES`. An old bundle then still serves after FEATURES grows. Task 8 pins this.
5. **Tuning peeks at val.** `tune.py` must tune on an inner holdout carved from fit rows only. Task 6 pins this.

---

### Task 1: Branch + terminal progress reporter

**Files:**
- Create: `ml/progress.py`
- Modify: `ml/train_models.py` (`fit_all`, `main`)
- Test: `ml/test_progress.py`

**Interfaces:**
- Produces:
  - `Progress(steps: list[str], stream: TextIO = sys.stdout, clock: Callable[[], float] = time.monotonic, min_interval: float = 2.0)`
  - `.start(step: str) -> None`: raises `ValueError` for a step not in `steps`.
  - `.update(frac: float, note: str = "") -> None`: `frac` is clamped to [0, 1]. Prints at most once per `min_interval` seconds, except when `frac == 1`.
  - `.done(note: str = "") -> None`
  - `.records -> list[dict]`: one dict per finished step, with `step` and `seconds`.
  - `model_callbacks(progress: Progress | None, name: str, total: int) -> dict`: kwargs for `fit()` (CatBoost and LightGBM: `{"callbacks": [...]}`). For XGBoost, a `set_params` dict (`{"callbacks": [...]}`).
  - `fit_all(models, X_raw, X_cat, y, progress: Progress | None = None) -> dict`: same return as today.

Line formats (exact):
- start: `[2/8] ▶ train CatBoost`
- update: `[2/8]   train CatBoost  45% |█████████░░░░░░░░░░░| ETA 3m12s  <note>` (20-char bar)
- done: `[2/8] ✓ train CatBoost (4m10s)  <note>`

When `stream.isatty()`, update lines overwrite each other with `\r`. Otherwise each update is a new line, so log files stay readable.

- [ ] **Step 1:** `git checkout -b ml-accuracy`
- [ ] **Step 2: Write failing tests** in `ml/test_progress.py`. Use a fake clock and `io.StringIO`.
  - `test_start_prints_numbered_step`: `Progress(["a","b"])`, `start("b")`. Output contains `[2/2] ▶ b`.
  - `test_unknown_step_raises`: `start("zzz")` raises `ValueError`.
  - `test_update_throttled`: three updates at t = 0, 0.5, 1.0 with `min_interval = 2`. One line is printed. An update with `frac = 1.0` always prints.
  - `test_eta`: start at t = 0, `update(0.5)` at t = 60. Output contains `ETA 1m00s`.
  - `test_done_records_seconds`: start at t = 0, `done()` at t = 90. Output contains `✓ a (1m30s)` and `records[0]["seconds"] == 90`.
  - `test_fit_all_reports_each_model`: run `fit_all` on 200 random rows with `build_models()` set to 20 iterations. The progress output contains `✓ train CatBoost`, `✓ train LightGBM` and `✓ train XGBoost`.
- [ ] **Step 3:** Run `.venv/Scripts/python.exe -m pytest test_progress.py -q`. Expected: FAIL (`ModuleNotFoundError: progress`).
- [ ] **Step 4: Implement `progress.py`** and wire it into `fit_all`.
  - For each model: `progress.start(f"train {name}")`, then fit with `model_callbacks`, then `done()`.
  - CatBoost callback: an object with `after_iteration(self, info) -> bool`, where `info.iteration` drives the update. Return `True`.
  - LightGBM callback: `lambda env: progress.update((env.iteration + 1) / env.end_iteration)`.
  - XGBoost callback: a `xgboost.callback.TrainingCallback` subclass. `after_iteration` updates and returns `False`.
  - Call `sys.stdout.reconfigure(encoding="utf-8")` once in `train_models.main()`.
- [ ] **Step 5: Use `Progress` in `train_models.main()`.** Steps:
  `["load + clean", "build fit frame", "build val/test views", "train CatBoost", "train LightGBM", "train XGBoost", "pick weights", "score test", "refit serve: build frame", "refit serve: train CatBoost", "refit serve: train LightGBM", "refit serve: train XGBoost", "write bundle"]`
  - The serve refit uses step names prefixed `refit serve: `. Add `fit_all(..., prefix: str = "")` to support this.
  - Keep every existing print.
- [ ] **Step 6:** Run `.venv/Scripts/python.exe -m pytest test_progress.py test_pipeline.py -q`. Expected: all pass.
- [ ] **Step 7:** Commit with message `feat(ml): terminal step progress for training`.

---

### Task 2: Validation harness + baseline

**Files:**
- Create: `ml/evaluate.py`
- Modify: `.gitignore` (nothing needed: `experiments.jsonl` is committed on purpose)
- Test: `ml/test_evaluate.py`

**Interfaces:**
- Consumes:
  - From `train_models`: `build_models`, `fit_all`, `predict_prices`, `as_categorical`, `metrics`, `app_views`, `OUT`
  - From `prepare_data`: `clean`, `load_raw`, `split`, `build_training_frame`, `build_reference`, `log_ppsqm`, `FEATURES`, `CATEGORICAL`, `TARGET`
  - From Task 1: `Progress`
- Produces:
  - `@dataclass(frozen=True) class Config`, with fields:
    - `name: str`
    - `noise_max_gap: float | None = None`
    - `extra_features: tuple[str, ...] = ()`
    - `params: dict[str, dict] | None = None`: per-model `set_params` overrides
    - `stacking: bool = False`
    - `quick: bool = False`
  - `pick_weights(val_pred: dict, y_val: np.ndarray, min_weight: float = 0.10) -> dict[str, float]`: move it here from `experiment_per_type.py` and import it there.
  - `run(config: Config, progress: Progress | None = None) -> dict`. Returns:
    - `{"config": asdict(config), "views": {"click"|"dropdown"|"listing": {"rows": int, **metrics}}, "weights": dict, "features": list[str], "seconds": float, "fit_rows": int}`
  - `accept(base: dict, cand: dict, max_view_loss: float = 0.2) -> tuple[bool, str]`: the rule in Global Constraints. The reason string names the failing clause.
  - `log_result(result: dict, decision: dict | None, path: Path = OUT / "experiments.jsonl") -> None`
  - `CONFIGS: dict[str, Config]`, starting with `{"baseline": Config("baseline")}`
  - `BEST: str = "baseline"`
  - CLI: `python evaluate.py <config> [--quick] [--against <config>]`
    - Prints a per-view table.
    - With `--against`, compares with the latest logged full (non-quick) result of that name and prints `ACCEPT` / `REJECT: <reason>`.
    - Logs the run.

How `run` works:
- Clean, split, then `fit_rows`.
- If `noise_max_gap` is set, drop `label_noise.noise_mask(fit_rows, gap)` rows from fit rows (Task 3 adds the module).
- Then call `build_training_frame(fit_rows)`, `build_reference(fit_rows)`, and `app_views(val_rows, ref)`.
- Features are `FEATURES + list(extra_features)`.
- Train, pick weights on the val click view, and score all three val views.
- Never touch test.

- [ ] **Step 1: Write failing tests**:
  - `test_accept_all_better`: both means improve and no view loses. Returns `(True, _)`.
  - `test_reject_one_view_loses`: click MdAPE −0.5 and listing −0.3, but dropdown +0.25. Means improve, but the result is `False` and the reason mentions `dropdown`.
  - `test_reject_r2_down`: MdAPE improves but mean R² drops. Returns `False`.
  - `test_pick_weights_floor_and_sum`: weights sum to 1, each is ≥ 0.10, and the best model gets the largest weight.
  - `test_run_never_reads_test_rows`: monkeypatch `split` to return a test frame whose `TARGET` is all NaN. `run(Config("t", quick=True))` on a 3,000-row subsample (monkeypatched `load_raw`) still returns finite metrics.
- [ ] **Step 2:** Run `pytest test_evaluate.py -q`. Expected: FAIL (no module).
- [ ] **Step 3: Implement `evaluate.py`.** Wrap `run` in a `Progress` with steps `["load + clean", "noise filter", "build fit frame", "build val views", "train CatBoost", "train LightGBM", "train XGBoost", "pick weights", "score val"]`. `noise filter` finishes instantly when the field is unset.
- [ ] **Step 4:** Run `pytest test_evaluate.py test_progress.py -q`. Expected: PASS. Then smoke-run `python evaluate.py baseline --quick`. Expected: three view rows and a line in `models/experiments.jsonl`.
- [ ] **Step 5 (controller):** Run `python evaluate.py baseline` in the background, tee'd to `ml/train_logs/baseline.log`. Add `ml/train_logs/` to `.gitignore`. This gives the reference val numbers.
- [ ] **Step 6:** Commit `evaluate.py`, the tests, `experiments.jsonl` and `.gitignore` with message `feat(ml): validation harness with acceptance rule`.

---

### Task 3: Lever 1 — label-noise cleaning (fit rows only)

**Files:**
- Create: `ml/label_noise.py`
- Modify: `ml/evaluate.py` (add configs)
- Test: `ml/test_label_noise.py`

**Interfaces:**
- Produces: `noise_mask(fit_rows: pd.DataFrame, max_log_gap: float, min_n: int = 5) -> np.ndarray`. Returns a bool array of `len(fit_rows)`, where True means drop.

Algorithm:
- Split into 5 folds with `np.random.default_rng(FOLD_SEED)`.
- Describe each fold with `add_features(fold, build_reference(other_folds))`. Do **not** call `mask_optional`.
- `anchor` is the first one that applies:
  - `proj_ppsqm` where `proj_n >= min_n`
  - else `geo1_ppsqm` where `geo1_n >= min_n`
  - else `sd_ppsqm` where `sd_n >= min_n`
  - else none, and the row is never dropped.
- Drop the row when `|log_ppsqm(row) - anchor| > max_log_gap`.

Configs to add (on top of `CONFIGS[BEST]`, via `dataclasses.replace`):
- `noise_0.7` with `noise_max_gap=0.7`
- `noise_0.5` with `noise_max_gap=0.5`

- [ ] **Step 1: Write failing tests:**
  - `test_flags_price_far_from_project`: 10 rows of one project at 100k/sqm and one at 300k/sqm. With gap 0.7, only the 300k row is flagged (|ln 3| = 1.10).
  - `test_keeps_rows_without_anchor`: an isolated row (no project, no neighbours, a thin sub-district) is never flagged.
  - `test_val_rows_untouched`: `evaluate.run` with `noise_max_gap` set keeps `len(val views)` the same as baseline. Use a quick subsample.
- [ ] **Step 2:** Run the tests. Expected: FAIL.
- [ ] **Step 3:** Implement and add the configs. Print the drop count and drop share per type.
- [ ] **Step 4:** Run the tests. Expected: PASS. Smoke-run `python evaluate.py noise_0.7 --quick`.
- [ ] **Step 5 (controller):** Run `noise_0.7` and `noise_0.5` with `--against <BEST>`. If either passes, set `BEST` to the better passing one.
- [ ] **Step 6:** Commit with message `feat(ml): fit-row label noise filter (accepted|rejected: <numbers>)`.

---

### Task 4: Lever 2 — features from existing data

**Files:**
- Modify: `ml/prepare_data.py` (`build_reference`, `add_features`, new constant `EXTRA_V2`)
- Modify: `ml/evaluate.py` (config `features_v2`)
- Test: `ml/test_pipeline.py` (new class `TestFeaturesV2`)

**Interfaces:**
- Produces new columns, always computed by `add_features` but not yet in `FEATURES`:
  - `EXTRA_V2 = ("knn_sz_ppsqm", "knn_sz_dist_m", "knn_iqr", "proj_area_ratio")`
  - `knn_sz_ppsqm` / `knn_sz_dist_m`: median log ppsqm of, and distance to the farthest of, the `KNN_K` nearest pinned same-type listings whose area is within ×0.7–×1.43 of the row's area.
    - Query `KNN_SZ_POOL = 100` nearest, then filter by size.
    - Fewer than 3 survive: fall back to `knn_ppsqm` / `knn_dist_m`.
  - `knn_iqr`: IQR of log ppsqm among the `KNN_K` nearest. `0.0` when unpinned.
  - `proj_area_ratio`: `log_area - log(median area of the project)`. The new reference table is `ref["proj_area"]`, keyed `["collateral_type", "project_key"]`. `0.0` when there is no project.
- Config: `features_v2 = replace(CONFIGS[BEST], name="features_v2", extra_features=CONFIGS[BEST].extra_features + EXTRA_V2)`

- [ ] **Step 1: Write failing tests:**
  - `test_v2_columns_finite`: `add_features` on the `sample`-style frame with and without pins. All four columns are finite.
  - `test_proj_area_ratio_zero_without_project`.
  - `test_knn_sz_prefers_similar_size`: 20 pinned condos nearby, ten of 30 sqm at 150k/sqm and ten of 120 sqm at 80k/sqm. A 32-sqm query row gets `exp(knn_sz_ppsqm) ≈ 150k` (rel 1%).
  - `test_proj_area_from_fit_only`: `build_reference(fit)` contains no project that appears only in val rows.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement. Reuse `_geo_index` trees: they need the per-listing area array, so add `"area"` to the index dict.
- [ ] **Step 4:** Run all of `test_pipeline.py`. Expected: PASS. Existing tests stay green because `FEATURES` is unchanged. Smoke `--quick`.
- [ ] **Step 5 (controller):** Run full `features_v2 --against <BEST>`. If it is rejected, run single-feature configs `features_v2_<col>`, one per column, and accept the best single one that passes. That adds at most 4 runs.
- [ ] **Step 6:** Commit with message `feat(ml): size-aware knn, knn spread, project size ratio (<decision>)`.

---

### Task 5: Lever 3 — OpenStreetMap features

**Files:**
- Create: `ml/fetch_osm.py` (one-off, network), `ml/data/osm_pois.json` (committed output), `ml/osm_features.py`
- Modify: `ml/prepare_data.py`
  - `build_reference`: adds `ref["sd_pins"]`, the median pin per `SD_KEY[:3]`
  - `add_features`: calls `osm_features`
  - new constant `OSM_FEATURES`
- Modify: `ml/evaluate.py` (config `osm`)
- Test: `ml/test_osm.py`

**Interfaces:**
- `fetch_osm.py`: one Overpass query over bbox `LAT_RANGE × LON_RANGE` from `prepare_data`.
  - It writes `{"fetched": iso_date, "rail": [[lat,lng,name]...], "mall": [...], "hospital": [...], "school": [...], "major_road": [[lat,lng]...]}`.
  - rail: `railway=station`, `station=subway|light_rail|monorail`, and `public_transport=station` with a `railway` tag
  - mall: `shop=mall`
  - hospital: `amenity=hospital`
  - school: `amenity=school|university`
  - major_road: the geometry nodes of `highway=motorway|trunk|primary`, thinned to one point per ~100 m
  - Send a generic User-Agent `web-app2-ml/1.0`, with no personal data.
- `osm_features.py`:
  - `load_pois(path: Path = HERE / "data/osm_pois.json") -> dict`: cached at module level. Builds one haversine `BallTree` per category.
  - `osm_features(lat: np.ndarray, lng: np.ndarray) -> dict[str, np.ndarray]`. NaN in, then `UNKNOWN` out.
  - Columns, as `OSM_FEATURES` (all distances capped at `OSM_CAP_M = 50_000.0`):
    - `rail_m`
    - `rail_n1k`: count within 1 km
    - `mall_m`
    - `hospital_m`
    - `school_n1k`
    - `road_m`
    - `cbd_m`: minimum distance to the fixed CBD points `CBD = [(13.7456, 100.5347), (13.7286, 100.5343), (13.7370, 100.5603)]` (Siam, Sala Daeng, Asok)
    - `osm_from_pin`: 1.0 for a pin, 0.0 for the sub-district centroid, `UNKNOWN` for none
- `add_features` uses the row's pin. Without a pin it uses `ref["sd_pins"]` for that sub-district, and with neither every column is `UNKNOWN`.
- Config: `osm = replace(CONFIGS[BEST], name="osm", extra_features=CONFIGS[BEST].extra_features + OSM_FEATURES)`

- [ ] **Step 1:** Write `fetch_osm.py` and run it once. Expected: a JSON with rail ≥ 100 stations and major_road ≥ 10,000 points. Print the counts. Commit the JSON (expected < 5 MB; if larger, thin roads to 200 m).
- [ ] **Step 2: Write failing tests** in `test_osm.py`, using a tiny fake POI dict injected through `load_pois`'s path argument:
  - `test_distance_to_known_station`: a point 500 m north of a fake station gives `rail_m ≈ 500` (abs 5).
  - `test_far_point_capped`: a point at (0, 0) gives `rail_m == 50_000` and `rail_n1k == 0`.
  - `test_nan_pin_unknown`: NaN lat/lng gives every column `== -1.0`.
  - `test_add_features_uses_sd_centroid_without_pin`: a dropdown row in a sub-district with fit pins gets `osm_from_pin == 0.0` and a finite `rail_m`.
  - `test_sd_pins_from_fit_only`: a sub-district pinned only by val rows is absent from `ref["sd_pins"]`.
- [ ] **Step 3:** Run. Expected: FAIL.
- [ ] **Step 4:** Implement.
- [ ] **Step 5:** Run `test_osm.py` and `test_pipeline.py`. Expected: PASS. Smoke `evaluate.py osm --quick`.
- [ ] **Step 6 (controller):** Run full `osm --against <BEST>`. Accept or reject.
- [ ] **Step 7:** Commit with message `feat(ml): OpenStreetMap rail/POI/CBD distance features (<decision>)`.

---

### Task 6: Lever 4 — Optuna hyperparameter tuning

**Files:**
- Create: `ml/tune.py`, output `ml/models/tuned_params.json` (committed)
- Modify: `ml/evaluate.py` (config `tuned` reads the JSON)
- Test: `ml/test_tune.py`

**Interfaces:**
- `inner_split(fit_frame: pd.DataFrame, frac: float = 0.15, seed: int = 7) -> tuple[pd.DataFrame, pd.DataFrame]`: a random 15% of the fit frame's TEST_YEARS rows is the inner holdout.
- `tune_model(name: str, X_tr, y_tr, X_ho, y_ho, n_trials: int, timeout_s: int, progress: Progress | None) -> dict`
  - Objective: MAE in log ppsqm on the holdout.
  - Each trial trains on a 50,000-row sample of `X_tr` at `learning_rate=0.1` with early stopping (patience 100, cap 3,000 iterations).
  - Returns the best structural params. Final training keeps `learning_rate=0.04` and `n_estimators/iterations=2000`, as today.
- Search spaces:
  - CatBoost: `depth` 6–10, `l2_leaf_reg` 1–10 (log), `random_strength` 0–2, `bagging_temperature` 0–1
  - LightGBM: `num_leaves` 31–255, `min_child_samples` 10–100, `subsample` 0.6–1, `colsample_bytree` 0.5–1, `reg_lambda` 1e-3–10 (log)
  - XGBoost: `max_depth` 6–12, `min_child_weight` 1–20, `subsample` 0.6–1, `colsample_bytree` 0.5–1, `reg_lambda` 1e-3–10 (log)
- CLI: `python tune.py [--trials 40] [--timeout 2700] [--quick]`. It builds the fit frame for `CONFIGS[BEST]` (same noise and features) and writes `tuned_params.json` as `{model: params}`.
- Progress: one step per model, and `update(trial / n_trials, note=f"best MAE {v:.4f}")` after each trial.
- Config: `tuned = replace(CONFIGS[BEST], name="tuned", params=json.load(tuned_params.json))`

- [ ] **Step 1:** `.venv/Scripts/python.exe -m pip install optuna`. Record the version in the commit message.
- [ ] **Step 2: Write failing tests:**
  - `test_inner_split_disjoint_and_fit_only`: the holdout ∩ train is empty, and every holdout row comes from the input fit frame.
  - `test_tune_returns_space_keys`: `tune_model("LightGBM", tiny, n_trials=2, timeout_s=60)` returns keys within the LightGBM space.
- [ ] **Step 3:** Run. Expected: FAIL. Then implement, and run again. Expected: PASS. Smoke `tune.py --quick` (2 trials per model).
- [ ] **Step 4 (controller):** Run `tune.py --trials 40 --timeout 2700` in the background (≤ 2 h 15 min). Then run full `tuned --against <BEST>`.
- [ ] **Step 5:** Commit with message `feat(ml): optuna-tuned model params on inner fit holdout (<decision>)`.

---

### Task 7: Lever 5 — stacking (per-type blend weights)

**Files:**
- Create: `ml/stacking.py`
- Modify: `ml/evaluate.py` (`run` honours `config.stacking`; config `stacked`)
- Test: `ml/test_stacking.py`

**Interfaces:**
- `fit_stacker(pred_log: dict[str, np.ndarray], y_log: np.ndarray, types: np.ndarray, min_rows: int = 200) -> dict`
  - Fits non-negative least squares (`scipy.optimize.nnls`) per type on the log-ppsqm base predictions, with weights normalised to sum to 1.
  - A type with fewer than `min_rows` rows uses the global weights.
  - Returns `{"global": {model: w}, "by_type": {type: {model: w}}}`.
- `apply_stacker(stacker: dict, pred_log: dict[str, np.ndarray], types: np.ndarray) -> np.ndarray`
- Honest val score in `run` when `stacking=True`:
  - Split the val click rows 2-fold with seed 11, fit on one half and predict the other.
  - The dropdown and listing views use the stacker fit on all val click rows.
  - Note in the JSON that the click score is cross-fitted.
- Config: `stacked = replace(CONFIGS[BEST], name="stacked", stacking=True)`

- [ ] **Step 1: Write failing tests:**
  - `test_weights_nonneg_sum_one`.
  - `test_recovers_known_mix`: y = 0.7·a + 0.3·b plus small noise gives weights ≈ (0.7, 0.3, 0) (abs 0.05).
  - `test_small_type_uses_global`.
- [ ] **Step 2:** Run. Expected: FAIL. Implement, then run. Expected: PASS. Smoke `--quick`.
- [ ] **Step 3 (controller):** Run full `stacked --against <BEST>`.
- [ ] **Step 4:** Commit with message `feat(ml): per-type stacked blend weights (<decision>)`.

---

### Task 8: Ship the best config, open test once

**Files:**
- Modify: `ml/train_models.py`: `main(config_name: str = BEST)` builds from `evaluate.CONFIGS[BEST]`, so noise, features, params and stacker apply. The bundle gains `"features"` (already there), `"stacker"` (or None) and `"config"`.
- Modify: `ml/api.py` (`_predict_each`): use `BUNDLE["features"]`, and apply `BUNDLE["stacker"]` when present, else the weights.
- Modify: `ml/calibrate.py`: use `bundle["features"]` and the same blend.
- Modify: `ml/test_pipeline.py` (`_ensemble_members`): use `bundle["features"]`.
- Modify: `ml/README.md`: accuracy tables, a new "What changed" section listing accepted and rejected levers with val numbers, and the retrain commands (add `fetch_osm.py` and `tune.py`).

**Interfaces:**
- Consumes: everything above, plus `BEST` from `evaluate.py`.

- [ ] **Step 1: Write failing tests** in `test_pipeline.py`:
  - `test_api_uses_bundle_features`: monkeypatch `prepare_data.FEATURES` to an extra bogus name. `/api/predict` still returns 200.
  - `test_predict_dropdown_no_pin_ok`: POST with `subdistrictId` only gives 200 and a finite price.
  - `test_predict_far_pin_ok`: a pin at the bbox corner gives 200.
- [ ] **Step 2:** Run. Expected: the first test FAILs.
- [ ] **Step 3:** Implement the changes above.
- [ ] **Step 4 (controller):** Back up `models/ensemble.joblib` to `models/ensemble.prev.joblib`. Then run `train_models.py` (with progress), `calibrate.py`, `build_location_map.py`, `projects.py`. **This is the one test opening.** Record the test table next to the old numbers: click R² 0.866 / MdAPE 11.4%, dropdown 0.750 / 22.3%, listing 0.833 / 13.2%.
- [ ] **Step 5:** Run `pytest -q` over all test files. Expected: PASS. Start the API, then `curl` `/api/health` and one `/api/predict`.
- [ ] **Step 6:** Commit with message `feat(ml): serve <BEST> ensemble; test R² ..., MdAPE ...`.
- [ ] **Step 7:** Report to the user, in Thai, a val table per lever and the final test table. If the test is worse than the old numbers on any view, say so plainly and offer `ensemble.prev.joblib` rollback.

---

## Compute budget (controller)

| run | est. |
|---|---|
| baseline | 20 min |
| noise ×2 | 40 min |
| features_v2 (+≤4 ablations) | 20–100 min |
| osm | 20 min |
| tune 3×45 min + tuned run | 2 h 35 min |
| stacked | 20 min |
| final retrain + calibrate | 40 min |
| **total** | **≈ 5 h – 6 h 15 min** |

If the run is behind schedule after Task 5, cut Optuna to `--trials 25 --timeout 1800`.
