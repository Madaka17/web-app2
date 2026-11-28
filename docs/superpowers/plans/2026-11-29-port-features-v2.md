# Port features_v2 onto current main — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Bring the only validated win from branch `ml-accuracy` onto `origin/main` and re-validate it under main's new protocol. The win is features_v2, the four size-aware comparable features. It travels with the terminal progress reporter and the validation harness. Then serve it if it still passes.

**Architecture:**
- Branch `ml-accuracy-v2` from `origin/main` (cbcc58a). It has 57 commits that are not on `ml-accuracy`. Among them:
  - a `cal` fold (10% of 2569, carved from fit)
  - SHAP explanations (`explain.py`, `/api/explain`)
  - three-way decisions (`decision.py`)
  - a committed `models/ensemble.joblib`
- Port by reading the `ml-accuracy` commits, not by cherry-picking them blindly. Main's `train_models.py`, `api.py`, `calibrate.py` and `test_pipeline.py` changed underneath.
- Rejected levers are not ported: the label-noise filter, OSM, Optuna and stacking.

**Tech Stack:** Python (ml/.venv), pandas, scikit-learn, CatBoost, LightGBM, XGBoost, Flask, pytest.

**Spec:** The user's decision of 2026-11-29: "ย้าย features_v2 ไปต่อบน main ใหม่ (Recommended)". The decision rules from `docs/superpowers/plans/2026-11-28-ml-accuracy.md` still apply:
- decide on validation only
- open test once
- the acceptance rule as written

## Global Constraints

- Work on branch `ml-accuracy-v2` from `origin/main`. Commit per task. Push only that branch. Never force-push. Never push `main`.
- Touch only `ml/`, `.gitignore` and this plan. Do not touch `src/`: main deleted `src/lib/featureLabels.ts`.
- Use main's fold protocol unchanged:
  - Fit rows are `fold == "fit"`.
  - Val rows are `fold == "val"` (the same rows as before).
  - `cal` is never trained on and is never used for decisions.
  - Test is scored once, by `train_models.main`.
- **Acceptance rule.** Compare val metrics for the click, dropdown and listing views. Accept only when all three hold:
  - mean MdAPE falls
  - mean R² rises
  - no view's MdAPE rises by more than 0.2 points
- Feature constants in `prepare_data.py`:
  - `BASE_FEATURES` is today's `FEATURES` list.
  - `EXTRA_V2 = ("knn_sz_ppsqm", "knn_sz_dist_m", "knn_iqr", "proj_area_ratio")`.
  - `FEATURES` stays equal to `BASE_FEATURES` until Task 3 accepts features_v2.
- Every served-path consumer reads `BUNDLE["features"]`, not the `FEATURES` constant: `api.py`, `explain.py`, `calibrate.py`, `score_listings.py`, `shap_report.py`, `cv.py` and `test_pipeline.py`. An old bundle must keep serving.
- Every feature must be finite. Old references without the new keys degrade as follows:
  - `knn_sz_*` falls back to `knn_*`
  - `knn_iqr` falls back to 0
  - `proj_area_ratio` falls back to 0
- Python runs from `ml/` with `PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe`. Full runs of 15 minutes or more are the controller's job.

## Review Focus

1. Explanations with the new features. SHAP grouping (`explain.group_shap`) must assign the four new features to a factor group, and they must have Thai labels. Pinned in Task 1.
2. Old bundle compatibility. The currently committed `models/ensemble.joblib` must still serve `/api/predict` and `/api/explain` after Task 1. Pinned in Task 1.
3. The cal fold must not leak into the harness. `evaluate.prepare` must fit on `fold == "fit"` only. Pinned in Task 1.
4. `score_listings.py`, `cv.py` and `shap_report.py` must run with the new feature list. Each gets a quick smoke run or a unit test in Task 3.

---

### Task 1: Port progress, harness, features_v2 (not yet served)

**Files:**
- Create: `ml/progress.py`, `ml/test_progress.py`, `ml/evaluate.py`, `ml/test_evaluate.py`
- Modify: `ml/prepare_data.py`, `ml/train_models.py`, `ml/api.py`, `ml/explain.py`, `ml/calibrate.py`, `ml/test_pipeline.py`, `ml/score_listings.py`, `ml/shap_report.py`, `ml/cv.py`, `.gitignore` (add `ml/train_logs/`)
- Sources to port from: commits on `ml-accuracy`:
  - `9794beb` (progress)
  - `1597613` and later `evaluate.py` state (harness), keeping only `Config(name, extra_features, quick)` plus `prepare`, `run`, `accept`, `log_result`, `latest_full`, `pick_weights`, `make_models`, and the CLI
  - `917af7a` (features_v2), plus the `_proj_area_ratio` masking and log(2) test from `47ae2b5`
  - the FEATURE_LABELS entries from `83a25d2`

Steps:
- [ ] Port the tests first and run them to watch them fail. Then port the code and watch them pass.
- [ ] `CONFIGS = {"baseline": Config("baseline"), "features_v2": Config("features_v2", extra_features=EXTRA_V2)}`. `BEST = "baseline"`.
- [ ] `fit_all(..., progress=None, prefix="")` works with main's `build_models(iterations)`.
- [ ] Add FEATURE_LABELS for the four new features in `api.py`. If `explain.py` groups features into factor groups, add the four new features to the matching group: neighbourhood for the knn ones, size/project for `proj_area_ratio`.
- [ ] The full `pytest` suite (every `test_*.py`) passes with `-W error::RuntimeWarning`. The old committed bundle passes `/api/predict` and `/api/explain` through the Flask test client.
- [ ] Smoke-run `python evaluate.py features_v2 --quick` once.
- [ ] Commit `feat(ml): port progress, validation harness and features_v2 (not served yet)`.

### Task 2 (controller): validate on main's protocol
- [ ] Run `python evaluate.py baseline`, then `python evaluate.py features_v2 --against baseline`. Record ACCEPT or REJECT. If rejected, stop: report to the user and do not serve.

### Task 3: Serve features_v2 (only if accepted)
- [ ] `prepare_data.FEATURES = BASE_FEATURES + list(EXTRA_V2)`. In `evaluate.py`, set `BEST = "features_v2"` and keep the baseline config at `BASE_FEATURES`.
- [ ] Controller: back up `models/ensemble.joblib` to `models/ensemble.prev.joblib` (copy only, not committed). Then run main's documented retrain sequence from its README: `train_models.py`, `calibrate.py`, and the shap/score/cv steps README lists. This is the single test opening.
- [ ] Update `ml/README.md` with the new test numbers and a short "features_v2" section. It must say plainly that the validation numbers come from the new protocol.
- [ ] Commit the code and the regenerated model artifacts that main tracks.
- [ ] Push `ml-accuracy-v2`. Open a PR to `main`. Close PR #5 with a comment that points to the new PR.
