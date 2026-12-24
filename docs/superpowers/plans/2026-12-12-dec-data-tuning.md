# December data + tuning Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A model trained on the October + December 2026 scrapes that beats the served model on the same held-out rows: click-view MdAPE below 11.91% with Within_10Pct not lower than 43.0%.

**Architecture:** First lock the folds. Rows that already existed in the October snapshot keep their October fold. Re-posts of October val/cal/test units cannot then leak into fit. Every run writes keyed test predictions, and one compare script scores two runs on the shared rows. Three levers are then chosen on the validation fold only: ensemble weights by MdAPE, a recency weight for December rows, and Optuna hyperparameters. The test fold is opened once, in the last task.

**Tech Stack:** Python 3.12 (`ml/.venv`), pandas, CatBoost/LightGBM/XGBoost, Optuna 5.1.0, pytest.

**Spec:** This conversation (2026-12-12). The user chose the following:
- Headline: "MdAPE click รวม" on the locked original test set.
- Levers: "เลือกน้ำหนัก ensemble จาก MdAPE", "จูน hyperparameter" and "ถ่วงน้ำหนักข้อมูลใหม่".
- Deployment: "เก็บแยกไว้ก่อน", so results stay in `ml/models_2026-12`.

Background: `ml/models/metrics.json` is the served model, with click MdAPE 11.91% and Within_10Pct 43.0%. The first Oct+Dec run (`ml/models_2026-12/metrics.json`) scored 12.18%, but on a different test set.

## Global Constraints

- Run Python from `E:\web-app2-main\ml` with `.venv/Scripts/python.exe`. Run tests with `.venv/Scripts/python.exe -m pytest -q <file>`.
- Do not write to or overwrite anything in `ml/models/`. All new outputs go to `ml/models_2026-12/` or `ml/models_baseline_oct/`.
- With no new env var set, `train_models.py` and `prepare_data.py` behave exactly as now: same folds, same weights rule (R2) and same params. `test_pipeline.py` keeps passing (83 tests today).
- Tasks 1–4 never score, read or print anything from the December run's test fold. Task 5 opens it once. The one exception is the Oct-only baseline rerun in Task 2. It re-scores the October test fold, which the served model already reported, so no new rows are opened.
- The calibration fold is never trained on.
- New env vars: `OPENPLOT_FOLD_LOCK`, `OPENPLOT_WEIGHT_METRIC`, `OPENPLOT_RECENT_WEIGHT`, `OPENPLOT_PARAMS`. The existing ones are `OPENPLOT_EXTRA_DATA` and `OPENPLOT_MODELS_DIR`.
- Long runs log through `progress.Progress`, so `ml/train_watch.pyw` can show a bar. Each long run gets a `ml/run_*.cmd` launcher in the style of `ml/run_train_2026-12.cmd`.
- Work on branch `feat/dec-data-tuning`, created from the current HEAD. Commit messages are conventional and end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Commit only the files a task names. The tree holds unrelated untracked scraper and experiment files: leave them alone.

## Review Focus

1. **A December re-post of an October test unit at a new price.** It must not land in fit. The loose key match sends it to that unit's test fold. Tested in Task 1 (`test_lock_loose_match_inherits_test`).
2. **A December row whose snapshot column is lost in `build_training_frame`.** Its recency weight would then silently stay 1. Tested in Task 3 (`test_snapshot_survives_training_frame`).
3. **A tuned-params JSON with a key a model does not accept, or a missing model.** Missing models keep the defaults. An unknown key raises a clear error before a 25-minute fit. Tested in Task 4 (`test_build_models_overrides`).
4. **Two runs whose test predictions share few rows.** `compare_runs` prints the shared row count next to every figure and refuses to report under 5,000 shared rows. Tested in Task 2 (`test_compare_requires_overlap`).
5. **Ties in the MdAPE weight grid.** The pick is deterministic: the first best in grid order, with the same MIN_WEIGHT 0.10 rule as R2. Tested in Task 3 (`test_pick_weights_mdape`).

---

### Task 0: Branch and commit the December loader

**Files:**
- Commit as-is: `ml/prepare_data.py`, `ml/train_models.py`, `ml/run_train_2026-12.cmd`, `ml/train_watch.pyw`

- [ ] **Step 1:** `git checkout -b feat/dec-data-tuning`
- [ ] **Step 2:** Run `pytest -q test_pipeline.py`. Expected: 83 passed.
- [ ] **Step 3:** Commit those four files with the message `feat(ml): load extra scrape snapshots and choose the models dir by env`.

### Task 1: Fold lock

**Files:**
- Create: `ml/fold_lock.py`
- Modify: `ml/prepare_data.py` (`split`, line ~451)
- Test: `ml/test_fold_lock.py`

**Interfaces:**
- Produces:
  - `exact_key(df: pd.DataFrame) -> pd.Series[str]`: `collateral_type|district|round(area_sqm, 2)|int(TARGET)|bedrooms`, with NaN written as `"na"`. Use the column names `clean()` returns.
  - `loose_key(df) -> pd.Series[str]`: `collateral_type|district|round(area_sqm)|bedrooms|project_key`.
  - `export_lock(df: pd.DataFrame, fold: pd.Series, path: Path) -> None`: writes a CSV (gzip) with columns `exact`, `loose` and `fold`.
  - `apply_lock(df: pd.DataFrame, base_fold: pd.Series, lock: pd.DataFrame) -> pd.Series`. It returns the fold per row:
    1. An exact-key hit takes the locked fold.
    2. Otherwise, a loose-key hit whose locked folds include a non-fit fold takes it, with priority test > cal > val.
    3. Otherwise the row keeps `base_fold`.
  - `locked_test_keys(lock: pd.DataFrame) -> set[str]`: the exact keys with fold `test`.
  - `python fold_lock.py --out PATH`: runs `clean(load_raw())` and `assign_folds` and calls `export_lock`. It must run with `OPENPLOT_EXTRA_DATA` unset, and it exits with an error if the variable is set.
- `prepare_data.split`: when `OPENPLOT_FOLD_LOCK` is set to a lock file path, the folds become `apply_lock(df, assign_folds(df), lock)`.

- [ ] **Step 1: Write the failing tests** in `test_fold_lock.py`, using small frames:
  - `test_lock_exact_match_keeps_fold`: a row whose exact key is locked as `val` gets `val`, even when the base fold is `fit`.
  - `test_lock_loose_match_inherits_test`: same type, district, area and project as a locked test row, but the price differs by 7%. The row gets `test`.
  - `test_lock_loose_fit_only_keeps_base`: the loose key matches only locked `fit` rows. The row keeps its base fold.
  - `test_lock_new_row_keeps_base`: no match. The row keeps its base fold.
  - `test_export_roundtrip`: `export_lock` writes a file, and reading it back gives the same `exact`/`fold` pairs.
  - `test_split_default_unchanged`: with `OPENPLOT_FOLD_LOCK` unset, `split` gives the same folds as `assign_folds`.
- [ ] **Step 2:** Run `pytest -q test_fold_lock.py`. Expected: FAIL, ModuleNotFoundError.
- [ ] **Step 3:** Implement `fold_lock.py` and the `split` hook.
- [ ] **Step 4:** Run `pytest -q test_fold_lock.py test_pipeline.py`. Expected: all pass.
- [ ] **Step 5:** Run `python fold_lock.py --out models_2026-12/fold_lock_oct.csv.gz`. Expected: the printed fold counts are fit 141,604, val 7,528, cal 10,662 and test 14,924 (the `rows` block of `ml/models/metrics.json`).
- [ ] **Step 6:** Commit `fold_lock.py`, `test_fold_lock.py` and `prepare_data.py` with the message `feat(ml): lock folds to the October snapshot`.

### Task 2: Keyed test predictions and run comparison

**Files:**
- Modify: `ml/train_models.py` (after "score test", line ~320)
- Create: `ml/compare_runs.py`
- Test: `ml/test_compare_runs.py`

**Interfaces:**
- Consumes: `fold_lock.exact_key`, `fold_lock.locked_test_keys`.
- Produces:
  - `train_models.py` writes `OUT / "test_preds.csv.gz"` for the click view, with columns `exact`, `collateral_type`, `actual`, `ensemble`, `CatBoost`, `LightGBM` and `XGBoost`. It writes nothing else new.
  - `compare_runs.summarize(a: pd.DataFrame, b: pd.DataFrame, keys: set[str] | None = None, min_rows: int = 5000) -> dict`. It inner-joins on `exact`, optionally restricted to `keys`. For runs `a` and `b`, overall and per `collateral_type`, it returns `rows`, `MdAPE` and `Within_10Pct` on the `ensemble` column, computed with the same definitions as `train_models.metrics`. It raises `ValueError` when fewer than `min_rows` rows are shared.
  - CLI: `python compare_runs.py A.csv.gz B.csv.gz [--lock lock.csv.gz]`. It prints a table and writes `compare.json` next to B.

- [ ] **Step 1: Write the failing tests:**
  - `test_summarize_shared_rows_only`: A has keys {1,2,3} and B has {2,3,4}, so both are scored on rows 2 and 3 (`min_rows=1`).
  - `test_summarize_values`: actual 100 with predictions 105 and 120 gives MdAPE 12.5 and Within_10Pct 50.0.
  - `test_compare_requires_overlap`: with 3 shared rows and `min_rows=5000`, it raises ValueError.
- [ ] **Step 2:** Run `pytest -q test_compare_runs.py`. Expected: FAIL.
- [ ] **Step 3:** Implement `compare_runs.py` and the `test_preds.csv.gz` write.
- [ ] **Step 4:** Run `pytest -q test_compare_runs.py test_pipeline.py`. Expected: all pass.
- [ ] **Step 5: Baseline run.** Run `train_models.py` with `OPENPLOT_MODELS_DIR=models_baseline_oct` and no other env vars, through a new `run_baseline_oct.cmd` (~20 min). Expected: the click test MdAPE in its `metrics.json` is within 0.1 of 11.91. This run writes `models_baseline_oct/test_preds.csv.gz`. It reproduces the served model's test score, and it opens no new test rows.
- [ ] **Step 6:** Commit `train_models.py`, `compare_runs.py`, `test_compare_runs.py` and `run_baseline_oct.cmd` with the message `feat(ml): write keyed test predictions and compare runs`.

### Task 3: MdAPE weight pick and recency weight

**Files:**
- Modify: `ml/train_models.py` (move the weight-grid loop at lines ~283–317 into a function; also `fit_all` call sites)
- Modify: `ml/prepare_data.py` (`load_raw` adds a `snapshot` column, carried through `clean` and `build_training_frame`)
- Test: `ml/test_pipeline.py`

**Interfaces:**
- Produces:
  - `pick_weights(val_pred: dict[str, np.ndarray], y_val: np.ndarray, metric: str = "R2", min_weight: float = 0.10) -> tuple[dict[str, float], float]`. It uses the same 0.05 grid as now. `"R2"` maximises and `"MdAPE"` minimises. Ties go to the first in grid order. `main()` passes `os.environ.get("OPENPLOT_WEIGHT_METRIC", "R2")`.
  - The `snapshot` column (str, ISO date) is the directory's scrape date: `SCRAPE_DATE` for `DATA_DIR`, or the date given in `OPENPLOT_EXTRA_DATA`.
  - `recency_weights(snapshot: pd.Series, factor: float) -> np.ndarray | None`. Rows from the newest snapshot get `factor` and the others get 1, normalised to mean 1. It returns None when factor == 1 or only one snapshot is present. `main()` reads `float(os.environ.get("OPENPLOT_RECENT_WEIGHT", "1"))` and multiplies it with `type_weights`, where None means 1.
  - In refit/serve the same weights apply to the serve frame.

- [ ] **Step 1: Write the failing tests:**
  - `test_pick_weights_r2_matches_old`: on a fixed random `val_pred`, `metric="R2"` returns the same weights as the current inline loop. Copy the current loop into the test as a reference.
  - `test_pick_weights_mdape`: one model is exact, the others are biased +30%. The pick puts the maximum weight on the exact model, every weight is ≥ 0.10, and two calls give equal results.
  - `test_recency_weights`: snapshots ["2026-09-18"]*3 + ["2026-12-12"] with factor 3 give weights proportional to [1,1,1,3] with mean 1. Factor 1 gives None.
  - `test_snapshot_survives_training_frame`: `build_training_frame` on a frame with a `snapshot` column returns that column, aligned row for row.
- [ ] **Step 2:** Run `pytest -q test_pipeline.py -k "pick_weights or recency or snapshot"`. Expected: FAIL.
- [ ] **Step 3:** Implement the changes.
- [ ] **Step 4:** Run `pytest -q test_pipeline.py`. Expected: all pass.
- [ ] **Step 5:** Commit `train_models.py`, `prepare_data.py` and `test_pipeline.py` with the message `feat(ml): pick ensemble weights by MdAPE and weight recent snapshots`.

### Task 4: Tuning experiment (validation only)

**Files:**
- Modify: `ml/train_models.py` (`build_models`)
- Create: `ml/tune_experiment.py`, `ml/run_tune.cmd`
- Test: `ml/test_tune_experiment.py`, `ml/test_pipeline.py`

**Interfaces:**
- Consumes: `pick_weights`, `recency_weights` and `OPENPLOT_FOLD_LOCK` from Tasks 1 and 3.
- Produces:
  - `build_models(iterations: int = 2000, overrides: dict[str, dict] | None = None) -> dict`. `overrides["CatBoost"]` and the others update that model's constructor kwargs. A model that is missing keeps its defaults. An unknown kwarg raises ValueError and names the model and the key. Check it against `get_params()`. `main()` loads `OPENPLOT_PARAMS` (a JSON path) when set.
  - `tune_experiment.py` builds the fit and val frames exactly as `train_models.main()` does, through a shared helper `train_models.build_frames(df) -> dict` that `main()` also uses. It never builds the test view. It then runs three stages, logging through `Progress`:
    1. **recency:** LightGBM with default params, factor in [1, 1.5, 2, 3]. It picks the lowest click-view val MdAPE.
    2. **optuna:** one TPE study per model (seed 42) on val MdAPE, using the chosen factor. Storage is `sqlite:///models_2026-12/optuna.db`, so a rerun resumes. Each trial uses early stopping on val (patience 200, max 4000 iterations), and the best iteration count is stored as the params' iterations/n_estimators. Trial counts: LightGBM 40, XGBoost 15, CatBoost 12. Search spaces:
       - CatBoost: depth 6–10, learning_rate 0.02–0.1 (log), l2_leaf_reg 1–10 (log), random_strength 0–2, bagging_temperature 0–1.
       - LightGBM: num_leaves 31–255, learning_rate 0.02–0.1 (log), min_child_samples 10–100, subsample 0.6–1, colsample_bytree 0.5–1, reg_lambda 0–5. When subsample < 1, set subsample_freq 1.
       - XGBoost: max_depth 6–12, learning_rate 0.02–0.1 (log), min_child_weight 1–20, subsample 0.6–1, colsample_bytree 0.5–1, reg_lambda 0–5.
    3. **weights:** it compares val MdAPE of the ensemble with tuned params under `pick_weights` "R2" and "MdAPE", and records the better metric.
  - Output: `models_2026-12/tuned_params.json` = `{"overrides": {...}, "recent_weight": f, "weight_metric": "R2"|"MdAPE", "val": {stage results}}`. `--quick` (2 trials per model, 200 iterations, 20k fit rows) is for a smoke test.

- [ ] **Step 1: Write the failing tests:**
  - `test_build_models_overrides`: `{"LightGBM": {"num_leaves": 63}}` changes only LightGBM. `{"LightGBM": {"bogus": 1}}` raises ValueError mentioning "LightGBM" and "bogus".
  - `test_tune_never_builds_test`: monkeypatch `train_models.app_views` to record the rows it receives. A `--quick` run on a 2k-row fixture never passes rows with fold `test`. Use the existing small fixtures or synthetic frames in `test_pipeline.py` as the model.
- [ ] **Step 2:** Run `pytest -q test_tune_experiment.py test_pipeline.py -k "overrides or never_builds"`. Expected: FAIL.
- [ ] **Step 3:** Implement the changes.
- [ ] **Step 4:** Run `pytest -q test_tune_experiment.py test_pipeline.py`. Expected: all pass.
- [ ] **Step 5:** Run the smoke test: `OPENPLOT_EXTRA_DATA=... OPENPLOT_FOLD_LOCK=models_2026-12/fold_lock_oct.csv.gz python tune_experiment.py --quick`. Expected: it writes `tuned_params.json` without error.
- [ ] **Step 6:** Commit `train_models.py`, `tune_experiment.py`, `run_tune.cmd` and both test files with the message `feat(ml): tune params, recency weight and weight metric on validation`.
- [ ] **Step 7:** Start the full `run_tune.cmd` in the background, overnight (estimated 4–6 h). The controller watches for completion.

### Task 5: Final run and the one test-fold read

**Files:**
- Create: `ml/run_final_2026-12.cmd`
- Modify: `ml/README.md` (add a short "December 2026 snapshot" section)

- [ ] **Step 1:** Write `run_final_2026-12.cmd`. It sets `OPENPLOT_EXTRA_DATA`, `OPENPLOT_FOLD_LOCK` and `OPENPLOT_MODELS_DIR=models_2026-12`. It sets `OPENPLOT_PARAMS=models_2026-12/tuned_params.json`, plus `OPENPLOT_RECENT_WEIGHT` and `OPENPLOT_WEIGHT_METRIC` from that JSON. Then it runs `train_models.py` with output to `models_2026-12/train_final.log`.
- [ ] **Step 2:** Run it (~30–40 min).
- [ ] **Step 3:** Run `python compare_runs.py models_baseline_oct/test_preds.csv.gz models_2026-12/test_preds.csv.gz --lock models_2026-12/fold_lock_oct.csv.gz`. This prints the headline: both models on the locked October test rows, overall and per type.
- [ ] **Step 4:** Report honestly. Success means overall MdAPE below the baseline and Within_10Pct not lower. If the run misses, report it as a miss. Do not change anything and re-score: the test fold has been read.
- [ ] **Step 5:** Add a README section with what was tried, the validation picks, and the locked-test comparison, labelled "December 2026 snapshot, not served".
- [ ] **Step 6:** Commit `run_final_2026-12.cmd`, `README.md` and `models_2026-12/compare.json` with the message `docs(ml): December snapshot results on the locked test set`.
