# Fit-only Data Cleaning Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Drop dirty rows (price ×10 typos, sqwa/sqm ×4 unit slips, within-project outliers, same-site reposts and fit copies of held-out units) from the **fit fold only**, pick the outlier threshold on validation, and measure once on the locked October test rows.

**Architecture:** New module `ml/fit_clean.py` returns a keep-mask plus a reason report for the fit rows. `train_models.build_frames` applies it right after `split()` when `OPENPLOT_FIT_CLEAN_K` is set; unset keeps today's behaviour exactly. Val, cal and test rows are never touched. A sweep script picks k on validation; a launcher runs the final train; `compare_runs.py` scores it against the baseline.

**Tech Stack:** Python 3 (ml/.venv), pandas, numpy, sklearn BallTree, pytest.

**Spec (agreed with user 2026-12-13):**
- Data: October + December merged (`OPENPLOT_EXTRA_DATA=..\Data\scrape_2026-12|2026-12-12`), folds locked by `models_2026-12/fold_lock_oct.csv.gz`.
- Fixes: price ×10, area unit ×4, within-project outliers (MAD), same-site reposts. Detected rows are **dropped, never corrected**.
- Apply to fit rows only; val/cal/test stay raw.
- Outlier threshold k chosen on validation from {2.5, 3.5, 5}; test scored once at the end.
- Success: overall locked-test MdAPE < 12.05% (baseline `models_baseline_oct`) and condo MdAPE ≤ 10.11%.
- Work stays on branch `feat/data-cleaning` (from `feat/dec-data-tuning`). No merge, no push, no deploy.

## Global Constraints

- Run everything from `D:\web-app2-main\ml` with `.venv\Scripts\python.exe`; set `PYTHONIOENCODING=utf-8`.
- `OPENPLOT_FIT_CLEAN_K` unset or empty → no cleaning, identical output to today.
- Never drop or alter a row whose fold is `val`, `cal` or `test`.
- Same model settings as the December final run: `OPENPLOT_PARAMS=models_2026-12\tuned_params.json`.
- Outputs of this work go in `ml/models_cleaning/` only. Do not overwrite `models/`, `models_2026-12/` or `models_baseline_oct/`.
- Commit messages in English, ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. Project with fewer than 5 fit rows of its type → must fall back to kNN / sub-district reference, never use a 1-2 row median.
2. Row with no pin (lat/lng NaN) → kNN reference skipped, sub-district fallback used; never crashes BallTree.
3. Row with no reference at all (lone type in its sub-district, no pin, no project) → kept, reason `no_reference`, not dropped.
4. A fit row's own price must not be in its own reference (leave-one-out), or a lone ×10 row in a 5-row project hides itself.
5. Two reposts with identical `posted` dates → exactly one survives (deterministic tie-break by row order).

---

### Task 1: `fit_clean.py` – reasons and keep-mask

**Files:**
- Create: `ml/fit_clean.py`
- Test: `ml/test_fit_clean.py`

**Interfaces:**
- Consumes: frames shaped like `prepare_data.clean()` output (columns `collateral_type, district, sub_district, area_sqm, bedrooms, latitude, longitude, project_key, source, posted, appraisal_value` = `prepare_data.TARGET`), plus a `fold` column on the train part.
- Produces:
  - `same_site_reposts(fit: pd.DataFrame, price_tol: float = 0.03) -> pd.Series[bool]` – True for fit rows to drop: within one group (`source, collateral_type, district, round(area_sqm), bedrooms`, project_key compatible as in `prepare_data._same_project`) rows whose price is within `price_tol` of the cluster's first price (same walk as `prepare_data.dedupe_near`, but same-source only); keep the latest `posted`, ties → last row.
  - `heldout_copies(fit: pd.DataFrame, heldout: pd.DataFrame, price_tol: float = 0.03) -> pd.Series[bool]` – True for fit rows whose (`collateral_type, district, round(area_sqm), bedrooms`) matches a held-out row with compatible project_key and price within `price_tol`, any source.
  - `reference_log_ppsqm(fit: pd.DataFrame, min_rows: int = 5, k_nn: int = 15) -> pd.Series[float]` – leave-one-out median log(price/area) per row: same `project_key`+type if that group has ≥ `min_rows` other rows; else median of the `k_nn` nearest pinned same-type fit rows (haversine BallTree, self excluded); else same `sub_district`+type with ≥ `min_rows` other rows; else NaN.
  - `price_flags(fit: pd.DataFrame, k: float) -> pd.Series[str]` – per row one of `ok, no_reference, price_x10, area_unit_x4, outlier`. resid = log ppsqm − reference. `price_x10` if |abs(resid) − ln 10| < 0.15; `area_unit_x4` if type in {บ้านเดี่ยว, ทาวน์เฮ้าส์, ที่ดิน} and |abs(resid) − ln 4| < 0.15; `outlier` if |resid| / (1.4826 · MAD of resid within the type) > k; check order x10, x4, outlier.
  - `fit_keep_mask(train_all: pd.DataFrame, test: pd.DataFrame, k: float) -> tuple[pd.Series[bool], dict]` – mask over `train_all` (True for every non-fit row), report `{"k": k, "fit_in": n, "same_site_repost": n, "heldout_copy": n, "price_x10": n, "area_unit_x4": n, "outlier": n, "no_reference_kept": n, "fit_out": n}`. Order: reposts and held-out copies first, then `price_flags` on what remains.

- [ ] **Step 1: Write failing tests** in `ml/test_fit_clean.py`, using a small synthetic frame helper `_rows(...)`:
  - `test_x10_typo_is_dropped`: project P, 8 condo rows at 100,000 THB/sqm, one at 1,000,000 → that row flagged `price_x10`, others `ok`.
  - `test_x4_unit_slip_house_only`: 8 houses at 50,000/sqm in a sub-district, one at 200,000 → `area_unit_x4`; same set-up as condo → `outlier` (not x4).
  - `test_mad_outlier_threshold`: row at 2× median flagged `outlier` with k=2.5 and `ok` with k=50.
  - `test_reference_is_leave_one_out`: 5-row project with one ×10 row → that row still flagged (Review Focus 4).
  - `test_small_project_falls_back`: project of 2 rows inside a sub-district of 8 → reference equals sub-district median (Review Focus 1).
  - `test_no_pin_no_project_lone_row`: → `no_reference`, kept (Review Focus 2, 3).
  - `test_same_site_reposts_keep_latest`: 3 same-source copies (prices 1.00, 1.01, 1.02 M) → 2 dropped, latest `posted` kept; tie dates → last row kept (Review Focus 5); a different-source copy is **not** dropped.
  - `test_heldout_copy_dropped_from_fit`: fit row matching a test row within 2% → dropped; 10% apart → kept.
  - `test_mask_never_touches_heldout`: `fit_keep_mask` returns True for every `val`/`cal` row, even ×10 ones; report counts add up (`fit_in − drops == fit_out`).
- [ ] **Step 2:** Run `.venv\Scripts\python.exe -m pytest test_fit_clean.py -q` → FAIL (module missing).
- [ ] **Step 3:** Implement `ml/fit_clean.py` with the signatures above. kNN: BallTree(metric="haversine") on radians, per type, query `k_nn+1` and drop self.
- [ ] **Step 4:** Run tests → PASS. Also run `.venv\Scripts\python.exe -m pytest test_pipeline.py -q` → unchanged result.
- [ ] **Step 5:** Commit `feat(ml): fit-only cleaning of typos, unit slips, outliers and reposts`.

### Task 2: Wire into training + validation sweep

**Files:**
- Modify: `ml/train_models.py` (`build_frames`, `main`, metrics output)
- Create: `ml/fit_clean_sweep.py`, `ml/run_clean_sweep.cmd`, `ml/run_clean_final.cmd`
- Test: `ml/test_fit_clean.py` (add)

**Interfaces:**
- Consumes: `fit_keep_mask` from Task 1.
- Produces:
  - `fit_clean_k(environ=None) -> float | None` in `train_models.py`: reads `OPENPLOT_FIT_CLEAN_K`; unset/empty → None; non-number or ≤ 0 → `ValueError`.
  - `build_frames(df, with_test=True, progress=None, clean_k: float | None = None)`: when `clean_k` is set, `train_all = train_all[mask]` right after `split()`, and `out["fit_clean"] = report`. Serve refit inherits the cleaned `train_all`.
  - `main()` passes `fit_clean_k()`, prints the report, and stores it in `metrics.json` under `"fit_clean"`.
  - `fit_clean_sweep.py`: for k in (None, 2.5, 3.5, 5): `build_frames(df, with_test=False, clean_k=k)`, fit the three models with `OPENPLOT_PARAMS` overrides and its recent weight, pick weights with `metric="MdAPE"`, record val MdAPE overall and per type plus the report. Writes `models_cleaning/sweep.json` with `{"runs": [...], "best_k": k}` where best_k = lowest overall val MdAPE (None allowed). Uses `progress.Progress` so `train_watch.pyw` can follow `models_cleaning/sweep.log`.

- [ ] **Step 1: Failing tests:** `test_fit_clean_k_env` (unset → None, "3.5" → 3.5, "abc" and "0" → ValueError); `test_build_frames_clean_k_none_is_unchanged` (tiny synthetic df: same fit_frame rows with and without `clean_k=None`).
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement the changes above. Launchers copy `run_final_2026-12.cmd` env (EXTRA_DATA, FOLD_LOCK, PARAMS) with `OPENPLOT_MODELS_DIR=%~dp0models_cleaning`; sweep → `models_cleaning\sweep.log`; final adds `set OPENPLOT_FIT_CLEAN_K=%1` → `models_cleaning\train.log`.
- [ ] **Step 4:** Run `pytest test_fit_clean.py test_pipeline.py test_tune_experiment.py -q` → PASS.
- [ ] **Step 5:** Commit `feat(ml): OPENPLOT_FIT_CLEAN_K switch and validation sweep`.

### Task 3: Runs, comparison, README (controller does this, not a subagent)

- [ ] Run `run_clean_sweep.cmd` in background; open `train_watch.pyw models_cleaning\sweep.log`. Expected: `sweep.json` with 4 runs.
- [ ] If `best_k` is None → stop, report "cleaning did not help on validation"; test is not scored.
- [ ] Else run `run_clean_final.cmd <best_k>`; then `python compare_runs.py models_baseline_oct\test_preds.csv.gz models_cleaning\test_preds.csv.gz --lock models_2026-12\fold_lock_oct.csv.gz` (it writes `models_cleaning\compare.json`; rename to `compare_vs_oct.json`), and the same against `models_2026-12` → rename to `compare_vs_dec.json`.
- [ ] README: add section "Fit-only data cleaning (not served)" under the December section: drop counts per reason, sweep table, locked-test table vs both runs, pass/fail against 12.05% / condo 10.11%, caveat that the test fold was read before.
- [ ] Commit `docs(ml): fit-only cleaning results on the locked test set`. No merge, no push.
