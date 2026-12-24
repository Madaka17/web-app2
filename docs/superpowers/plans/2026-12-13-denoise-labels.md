# Fit-label Denoising Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Instead of dropping copies of the same unit (which cost ~1 point on validation), keep every fit row but replace its price with the median (or latest) price of its copy cluster, choose the variant on validation, and score the locked test once.

**Architecture:** New functions in `ml/fit_clean.py` cluster fit rows that are copies of one unit (any source) and return a denoised target. `train_models.build_frames` rewrites `TARGET` on fit rows only when `OPENPLOT_FIT_DENOISE` is set. `fit_clean_sweep.py --denoise` compares variants on validation. Reuses everything from branch `feat/data-cleaning`.

**Tech Stack:** Python 3 (ml/.venv), pandas, numpy, pytest.

**Spec (agreed with user 2026-12-13, "ได้เลย" to option 1):**
- Copies of one unit are kept, not dropped; their fit labels become the cluster's median price (variant `median`) or the price of the latest posting (variant `latest`, so October→December price cuts win).
- Fit rows only. Val, cal and test labels stay the raw asking price.
- Variant chosen on validation against the no-cleaning baseline 12.879% (`models_cleaning/sweep.json`); test scored once; success = locked-test MdAPE < 12.05% overall and condo ≤ 10.11%.
- Branch `feat/denoise-labels` (from `feat/data-cleaning`). No merge, push or deploy.

## Global Constraints

- Run from `D:\web-app2-main\ml` with `.venv\Scripts\python.exe`, `PYTHONIOENCODING=utf-8`.
- `OPENPLOT_FIT_DENOISE` unset or empty → behaviour identical to today.
- Never change a row whose fold is not `fit`; never change the row count.
- Same model settings as the December final run (`OPENPLOT_PARAMS=models_2026-12\tuned_params.json`, EXTRA_DATA, FOLD_LOCK).
- Outputs only under `ml/models_denoise/`.
- Commit trailer `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. Two different known project keys must never share a cluster.
2. Rows with NaN type, district or area are singletons (label unchanged).
3. A cluster of one keeps its exact price (no float drift: compare with `==`).
4. `latest` ties on `posted` → last row by position, as in `same_site_reposts`.
5. Area is unchanged; only `TARGET` (price) is rewritten, so price/sqm moves with it.

---

### Task 1: Copy clusters and denoised labels

**Files:** Modify `ml/fit_clean.py`; Test `ml/test_fit_clean.py`

**Interfaces – Produces:**
- `unit_clusters(fit: pd.DataFrame, price_tol: float) -> pd.Series[int]`: cluster id per fit row. Group by (`collateral_type, district, round(area_sqm), bedrooms`), **any source**; inside a group walk prices ascending and join the open cluster while price ≤ anchor·(1+price_tol) and `_same_project` holds with the cluster key (same walk as `same_site_reposts`, without the source key). Unusable rows (NaN type/district/area) get their own id.
- `denoise_targets(fit: pd.DataFrame, price_tol: float, how: str) -> tuple[pd.Series[float], dict]`: new price per row. `how="median"` → cluster median of `TARGET`; `how="latest"` → `TARGET` of the row with the latest `posted` (ties → last position); singletons keep their price; other `how` → ValueError. Report `{"how", "price_tol", "fit_rows", "clustered_rows", "clusters", "median_abs_change_pct"}` (clustered = rows in clusters of size ≥ 2; change = |new−old|/old·100 over clustered rows, 0.0 if none).
- `apply_denoise(train_all: pd.DataFrame, how: str, price_tol: float) -> tuple[pd.DataFrame, dict]`: copy of train_all with `TARGET` replaced on `fold == "fit"` rows only.

- [ ] **Step 1: Failing tests:** `test_clusters_join_copies_any_source` (3 copies of one unit from 2 sources at 1.00/1.04/1.08 M, tol 0.10 → one cluster; tol 0.03 → not all one); `test_clusters_never_merge_known_projects` (Focus 1); `test_unusable_rows_are_singletons` (Focus 2); `test_median_label` (prices 1.0/1.1/1.5 M within tol 0.6 → all 1.1 M); `test_latest_label_and_tie` (latest posted wins; equal dates → last row, Focus 4); `test_singleton_price_exact` (Focus 3); `test_apply_denoise_touches_fit_only` (val/cal rows byte-identical, row count and area unchanged, Focus 5); `test_bad_how_raises`.
- [ ] **Step 2:** Run `.venv\Scripts\python.exe -m pytest test_fit_clean.py -q` → new tests FAIL.
- [ ] **Step 3:** Implement. Vectorise like `same_site_reposts` (one lexsort, one flat pass); median/latest via groupby on cluster id. Must run on 180k rows in seconds.
- [ ] **Step 4:** Tests PASS; `test_pipeline.py` unchanged.
- [ ] **Step 5:** Commit `feat(ml): denoise fit labels by copy-cluster median or latest price`.

### Task 2: Wiring, sweep, launcher

**Files:** Modify `ml/train_models.py`, `ml/fit_clean_sweep.py`; Create `ml/run_denoise_sweep.cmd`, `ml/run_denoise_final.cmd`; Test `ml/test_fit_clean.py`

**Interfaces:**
- `fit_denoise(environ=None) -> tuple[str, float] | None` in train_models: `OPENPLOT_FIT_DENOISE` = `"<how>:<tol>"` (e.g. `median:0.10`); unset/empty → None; bad how, non-number or tol ≤ 0 → ValueError.
- `build_frames(..., denoise: tuple[str, float] | None = None)`: after `apply_fit_clean`, if set, `train_all, report = apply_denoise(train_all, how, tol)`; `out["denoise"] = report` (None when off). `main()` passes `fit_denoise()`, prints the report and writes `"denoise"` to metrics.json **only when not None**.
- `fit_clean_sweep.py --denoise`: runs variants `("median", 0.05), ("median", 0.10), ("median", 0.20), ("latest", 0.10)` with no cleaning (`clean_k=None`), writes `OUT / "sweep_denoise.json"` with runs `{"how", "price_tol", "val_mdape", "val_mdape_by_type", "weights", "denoise", "fit_rows"}` and `best` = the lowest-val run. Progress labels like `median:0.1`.
- `run_denoise_sweep.cmd`: env block of `run_clean_sweep.cmd`, `OPENPLOT_MODELS_DIR=%~dp0models_denoise`, runs `fit_clean_sweep.py --denoise`, log `models_denoise\sweep_denoise.log`.
- `run_denoise_final.cmd <how> <tol>`: refuses without both args; sets `OPENPLOT_FIT_DENOISE=%~1:%~2`, blanks `OPENPLOT_FIT_CLEAN_K`; `models_denoise\train.log`.

- [ ] **Step 1: Failing tests:** `test_fit_denoise_env` (unset→None, `median:0.1`→("median", 0.1), `mean:0.1`/`median:x`/`median:0`→ValueError); `test_sweep_config_denoise` (variants and output name).
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** `pytest test_fit_clean.py test_pipeline.py test_tune_experiment.py -q` → PASS.
- [ ] **Step 5:** Commit `feat(ml): OPENPLOT_FIT_DENOISE switch and denoise sweep`.

### Task 3: Runs and README (controller)

- [ ] `run_denoise_sweep.cmd` (~50 min). If no variant beats 12.879 → stop, test not scored.
- [ ] Else `run_denoise_final.cmd <how> <tol>`; `compare_runs.py` vs `models_baseline_oct` (→ `compare_vs_oct.json`) and vs `models_2026-12` (→ `compare_vs_dec.json`), with `--lock models_2026-12\fold_lock_oct.csv.gz`.
- [ ] README section "Fit-label denoising (not served)" with sweep table, test table, verdict, caveat that the test fold has been read before. Commit.
