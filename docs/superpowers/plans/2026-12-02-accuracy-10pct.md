# Per-type ≤10% accuracy Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** For every property type, the estimates shown as a single price have a median absolute percentage error (MdAPE) of 10% or less on held-out data. Every other estimate is shown as a price range first. The model also improves for houses, townhouses and land.

**Architecture:** There are two parts.
- **(1) Selective prediction.** A confidence model gives each estimate P(error ≤ 10%). Per-type thresholds, fitted on the calibration fold, decide which estimates count as "accept" (single price). The rest show a range first.
- **(2) Model improvement.** Three changes, each decided on the validation fold: cross-site near-duplicate removal, plot size, floors and corner facts parsed from listing text, and per-type sample weights.

The test fold is opened once, at the end.

**Tech Stack:** Python 3.12 (ml/.venv), pandas, scikit-learn, CatBoost/LightGBM/XGBoost, Flask. React + Vite + vitest on the frontend.

**Spec:** This conversation (2026-12-02). The user chose "MdAPE ≤10% ทุกประเภท", approach 1 (selective prediction) and approach 2 (dedupe, type weights, text features). The UI choice is "ช่วงราคาเด่น" (price range shown first) for estimates that are not confident. Git: branch `feat/accuracy-10pct`, commit per task, no push.

**Measured starting point:** The calibration fold, map-click view, gives these MdAPE values: condo 9.6%, house 19.3%, townhouse 16.4%, land 33.6%. The noise floor is the MdAPE between asking prices for the same unit: condo 8.0%, house 9.5–11.5%, townhouse 10.4–12.1%, land 20.0%. Measured with scratchpad `noise_floor.py`.

## Global Constraints

- Run every Python command from `E:\web-app2-main\ml` with `.venv/Scripts/python.exe`. Run tests with `.venv/Scripts/python.exe -m pytest -q <file>`.
- The test fold (`fold == "test"` from `prepare_data.split`) is not scored, read or used until Task 8. The calibration fold is never trained on.
- No row is dropped from evaluation to improve a score. A dedupe is a data rule applied to all rows before the split. It is not a filter on the test rows.
- The accept criterion is MdAPE ≤ 10.0% per property type (`คอนโด`, `บ้านเดี่ยว`, `ทาวน์เฮ้าส์`, `ที่ดิน`). Every report states the share of estimates that are accepted ("coverage") next to the MdAPE.
- The primary view is `click`. Per-type figures are reported on it.
- An old `ensemble.joblib` (without the new keys) must still load and serve.
- Commit messages are conventional (`feat(ml): …`) and end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Write README text in plain, honest English, in the existing style. Mark superseded numbers as "earlier data snapshot".

## Review Focus

1. A type with no threshold that reaches MdAPE ≤10% (likely land): `alpha` is `None`. Every estimate of that type is non-accept and shows the range. Nothing crashes. Tested in Task 6.
2. Thai land-size text in mixed units ("1 ไร่ 2 งาน 50 ตร.ว.", "100 ตารางวา", "1,200 ตร.ว.") parses to square wa: 1 ไร่ = 400 wa, 1 งาน = 100 wa. A value outside 5–20,000 wa is unknown. Tested in Task 2.
3. An old bundle without `confidence` or `decision_v2` loads in the API. The API then falls back to the old WQS decision. Tested in Task 6.
4. `landSqwa`, `floors` or `corner` sent for a condo is ignored, not an error. A non-numeric value returns a 400 error with a field message, like the existing optional fields. Tested in Task 7.
5. Two listings of the same unit differ by under 1.5% in price and are on different sites: only one is kept. Two different units with the same area in one district, priced 5% apart, are both kept. Tested in Task 1.

---

### Task 1: Branch and cross-site near-duplicate removal

**Files:**
- Modify: `ml/prepare_data.py` (`load_raw`, near line 260, after the existing `drop_duplicates`)
- Test: `ml/test_pipeline.py`

**Interfaces:**
- Produces: `dedupe_near(df: pd.DataFrame, price_tol: float = NEAR_DUP_PRICE_TOL) -> pd.DataFrame` with `NEAR_DUP_PRICE_TOL = 0.015`. The input frame has load_raw's internal columns (`property_type`, `district`, `area_sqm`, `bedrooms`, `price_thb`, `source`, `date_posted`).

- [ ] **Step 1:** `git checkout -b feat/accuracy-10pct`.
- [ ] **Step 2: Write failing tests** in `test_pipeline.py`:
  - `test_dedupe_near_drops_cross_site_copy`: two rows, same type, district, `area_sqm` 35.0 and 35.4, bedrooms 1, prices 2_000_000 and 2_020_000, sources dotproperty and hipflat. Result: `len == 1`.
  - `test_dedupe_near_keeps_distinct_units`: same as above, but prices 2_000_000 and 2_100_000 (5% apart). Result: `len == 2`.
  - `test_dedupe_near_keeps_same_site_pair`: both rows from dotproperty, prices 1% apart. Result: `len == 2`. Same-site exact duplicates are already handled. Near prices on one site are separate units in one project.
  - `test_dedupe_near_chain_not_transitive`: three cross-site rows at 2.00M, 2.025M and 2.05M. Each step is 1.25%, but the ends are 2.5% apart. Result: `len == 2`. A cluster is anchored on its first price, not chained.
- [ ] **Step 3:** Run `pytest -q test_pipeline.py -k dedupe_near`. Expected: FAIL, NameError.
- [ ] **Step 4: Implement `dedupe_near`.**
  1. Group by `property_type`, `district`, `round(area_sqm)` and `bedrooms` (NaN bedrooms is its own group value).
  2. Inside each group, sort by price and walk the rows. A row joins the current cluster when its price is ≤ anchor × (1 + price_tol) and its source is not yet in the cluster. Otherwise it starts a new cluster.
  3. Keep the cluster row with the latest `date_posted`.
  4. Call it in `load_raw` after the existing `drop_duplicates`.
  5. Add `dropped_near_dup` to the `clean` report. Count it in `load_raw` and store it on `df.attrs["dropped_near_dup"]`. In `clean`, copy it into the report when present.
- [ ] **Step 5:** Run `pytest -q test_pipeline.py`. Expected: all pass.
- [ ] **Step 6:** Run `python prepare_data.py`. Record rows before and after, and test-fold size, in the commit message body.
- [ ] **Step 7:** Commit `feat(ml): drop cross-site near-duplicate listings`.

### Task 2: Plot size, floors and corner from listing text

**Files:**
- Create: `ml/text_facts.py`
- Create: `ml/test_text_facts.py`
- Modify: `ml/prepare_data.py` (`load_raw` columns and returned frame, `NUMERIC` stays, new `EXTRA_V3`, `OPTIONAL`, `MASK_GROUPS`, `FORM_HIDDEN`), `ml/evaluate.py` (`CONFIGS`)

**Interfaces:**
- Produces:
  - `text_facts(text: pd.Series, property_type: pd.Series, land_sqwa: pd.Series) -> pd.DataFrame` with columns `land_sqwa` (float, NaN unknown), `floors` (float 1–5, NaN unknown) and `corner` (float 1.0 / NaN).
  - `prepare_data.EXTRA_V3 = ("land_sqwa", "floors", "corner")`.
  - Config `"text_v3"`, with `extra_features = EXTRA_V2 + EXTRA_V3`.

- [ ] **Step 1: Write failing tests** in `test_text_facts.py`. Each test calls `text_facts` on a one-row Series and asserts the cell value:
  - `"บ้านเดี่ยว 2 ชั้น 50 ตร.ว."` gives land_sqwa 50, floors 2.
  - `"ที่ดิน 1 ไร่ 2 งาน 50 ตารางวา"` gives land_sqwa 650.
  - `"land 1,200 sq.wa"` gives 1200.
  - `"3 ไร่"` gives 1200.
  - `"บ้าน 3 ชั้นครึ่ง"` gives floors 3. `"ชั้น 25"` (a condo floor) gives floors NaN, because a type of คอนโด always gives NaN floors.
  - `"หลังมุม"` or `"corner unit"` gives corner 1.0. No mention gives NaN.
  - `land_sqwa` column 40 and text "60 ตร.ว." gives 40, because the scraped column wins.
  - `"2 ตร.ว."` (below 5) and `"50000 ตร.ว."` (above 20,000) give NaN.
- [ ] **Step 2:** Run `pytest -q test_text_facts.py`. Expected: FAIL, ModuleNotFoundError.
- [ ] **Step 3: Implement `text_facts`.**
  - Use regexes over the lowercased text. Strip commas from numbers.
  - Land size: ไร่ × 400 + งาน × 100 + (ตร.ว. | ตรว | ตารางวา | sq.wa | sqw) × 1. Sum the units of the first land-size phrase only. Keep 5–20,000.
  - Floors: `(\d)\s*ชั้น` or `(\d)[- ]?(storey|story)`, for บ้านเดี่ยว and ทาวน์เฮ้าส์ only. Keep 1–5.
  - Corner: `หลังมุม|แปลงมุม|corner`.
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5: Wire into the pipeline.**
  - `load_raw` already reads `land_sqwa`. Keep it for all types. Today it is used only to fill land area.
  - Call `text_facts` and add the three columns to the returned frame.
  - Add `"land_sqwa"`, `"floors"` and `"corner"` to `OPTIONAL` and `FORM_HIDDEN`, and add `["land_sqwa", "floors", "corner"]` as one `MASK_GROUPS` entry.
  - The missing → `UNKNOWN` fill must cover them. Follow how `bedrooms` reaches the frame in `add_features`.
  - Add `EXTRA_V3` and the `"text_v3"` config. `FEATURES` stays `BASE_FEATURES + EXTRA_V2` until Task 5 decides.
- [ ] **Step 6:** Run `pytest -q test_pipeline.py test_text_facts.py`. Expected: all pass.
- [ ] **Step 7:** Commit `feat(ml): plot size, floors and corner facts from listing text`.

### Task 3: Per-type sample weights and per-type validation scores

**Files:**
- Modify: `ml/train_models.py` (`fit_all`), `ml/evaluate.py` (`Config`, `run`, new acceptance rule, `CONFIGS`, `print_table`)
- Test: `ml/test_evaluate.py`, `ml/test_pipeline.py`

**Interfaces:**
- Produces:
  - `train_models.type_weights(types: pd.Series, power: float) -> np.ndarray | None`. Each row's weight is `(n_largest_type / n_its_type) ** power`, normalised to mean 1. It returns `None` when `power == 0`.
  - `fit_all(..., sample_weight: np.ndarray | None = None)` passes `sample_weight` to all three `.fit` calls.
  - `Config.type_weight_power: float = 0.0`.
  - `run()` result gains `"per_type": {view: {type: {"rows", "MdAPE", "Within_10Pct"}}}` for the `click` view.
  - `accept_per_type(base: dict, cand: dict, max_type_loss: float = 0.3) -> tuple[bool, str]`. It accepts when the mean click MdAPE over the four types falls, and no type's click MdAPE worsens by more than `max_type_loss` points.
  - Configs: `"text_v3_w03"` (text_v3 with power 0.3) and `"text_v3_w05"` (power 0.5).
  - `main` uses `accept_per_type` when both results carry `per_type`. Otherwise it uses `accept`.
- [ ] **Step 1: Write failing tests.**
  - `test_type_weights_balances`: 90 condo and 10 land rows with power 1.0 give `w[land]/w[condo] == pytest.approx(9.0)` and `w.mean() == pytest.approx(1.0)`.
  - `test_type_weights_zero_is_none`: power 0 returns `None`.
  - `test_accept_per_type_rejects_type_loss`: the mean falls but land worsens by 0.5, so the result is `(False, msg)` and `"ที่ดิน"` is in `msg`.
  - `test_accept_per_type_accepts`: every type improves, so the result is `True`.
- [ ] **Step 2:** Run `pytest -q test_evaluate.py test_pipeline.py -k "type_weights or per_type"`. Expected: FAIL.
- [ ] **Step 3: Implement** the interfaces above. `run` computes `type_weights(fit_frame["collateral_type"], config.type_weight_power)`.
- [ ] **Step 4:** Run `pytest -q`. Expected: all pass.
- [ ] **Step 5:** Commit `feat(ml): per-type sample weights and per-type validation acceptance`.

### Task 4: Validation experiments (controller runs these, about 15 min each)

Data changed in Task 1, so every comparison is re-run on the new data. Old `experiments.jsonl` rows are not comparable.

- [ ] **Step 1:** In `ml`, run these one after another in the background. Each appends to `models/experiments.jsonl`.
  - `python evaluate.py baseline`
  - `python evaluate.py features_v2 --against baseline`
  - `python evaluate.py text_v3 --against features_v2`
  - `python evaluate.py text_v3_w03 --against text_v3`
  - `python evaluate.py text_v3_w05 --against text_v3`
- [ ] **Step 2:** Pick the winner. It is the config accepted by `accept_per_type` against its predecessor with the lowest mean per-type click MdAPE. If nothing beats `features_v2`, the served config stays `features_v2`. Record the table (config × type MdAPE) for the README.

### Task 5: Serve the winning config and retrain

**Files:**
- Modify: `ml/prepare_data.py` (`FEATURES`), `ml/train_models.py` (`main`: pass `type_weights(..., TYPE_WEIGHT_POWER)`), `ml/evaluate.py` (`BEST`)

**Interfaces:**
- Produces: `train_models.TYPE_WEIGHT_POWER: float` (the winner's power, or 0.0). The bundle records `"type_weight_power"`.

- [ ] **Step 1:** Set `FEATURES`, `TYPE_WEIGHT_POWER` and `BEST` from the Task 4 winner. Run `pytest -q`. Expected: all pass.
- [ ] **Step 2:** Run `python train_models.py`, then `python build_location_map.py` and `python projects.py`, in the order of the "Retraining" section in `ml/README.md`. Do not run `calibrate.py` yet. Task 6 changes it.
- [ ] **Step 3:** Commit `feat(ml): serve <winner> (per-type validation)`. Include `models/*.json` changes as main does. `ensemble.joblib` is gitignored, so check with `git check-ignore`.

### Task 6: Confidence model and per-type ≤10% thresholds

**Files:**
- Modify: `ml/decision.py`, `ml/calibrate.py` (`fit_decision`, `score_decision`, `main`), `ml/api.py` (decision block near line 463)
- Test: `ml/test_decision.py`, `ml/test_serve_v2.py`

**Interfaces:**
- Consumes: `decision.components(...)` (existing). It also uses featured columns `knn_iqr`, `proj_n`, `knn_dist_m`, `comp_n`, `land_sqwa`, `floors`, `bedrooms` and `building_age`. Absent columns count as unknown (-1).
- Produces:
  - `decision.confidence_features(comp: pd.DataFrame, featured: pd.DataFrame) -> pd.DataFrame`, with columns `agreement`, `local`, `size`, `district`, `log1p(proj_n)`, `knn_iqr`, `log1p(knn_dist_m)`, `log1p(comp_n)`, `n_known_facts`, plus a one-hot of `collateral_type` over `PROPERTY_TYPES`.
  - `decision.fit_confidence(X: pd.DataFrame, ape: np.ndarray) -> sklearn Pipeline` (StandardScaler + LogisticRegression(C=1.0, max_iter=1000)). The target is `ape <= ACCEPT_MDAPE`.
  - `decision.ACCEPT_MDAPE = 10.0`, `MIN_ACCEPT_ROWS = 30`.
  - `decision.fit_type_threshold(p: np.ndarray, ape: np.ndarray) -> dict` returns `{"alpha": float | None, "beta": float | None, "n": int, "accept_share": float, "accept_mdape": float | None}`.
    - `alpha` is the lowest candidate (quantiles 0.01–0.99 of p) where rows with `p >= alpha` number at least `MIN_ACCEPT_ROWS` and have MdAPE ≤ `ACCEPT_MDAPE`.
    - `beta` keeps the old rule: within-20 ≤ `REJECT_HIT`, at least `MIN_SHARE` of rows, below alpha.
  - Bundle keys: `bundle["confidence"][view_key] = Pipeline` and `bundle["decision_v2"][view_key] = {type: threshold dict}`. The view keys are the existing `"calibration"` and `"calibration_dropdown"`.
  - API `decision` JSON keeps `label`, `score` and `components`, and adds `"p_within10"` (the score now is P(error ≤10%)) and `"accept_mdape"`.

- [ ] **Step 1: Write failing tests** in `test_decision.py`:
  - `test_fit_type_threshold_hits_target`: synthetic data, 1,000 rows, p uniform, ape = 30·(1−p). The returned alpha selects rows with `median(ape[p>=alpha]) <= 10`, and `accept_share` is about 0.33 (±0.05).
  - `test_fit_type_threshold_none_when_unreachable`: ape is a constant 25. Then `alpha is None` and `accept_share == 0.0`.
  - `test_fit_type_threshold_min_rows`: 20 rows. Then `alpha is None`.
  - `test_confidence_features_columns`: column order as listed in Interfaces. A missing `land_sqwa` column gives no error.
- [ ] **Step 2:** Run `pytest -q test_decision.py`. Expected: FAIL.
- [ ] **Step 3:** Implement the `decision.py` interfaces.
- [ ] **Step 4: Change `calibrate.py`.**
  - Split each cal view by a stable hash of the row index: `np.arange(len(cal)) % 2`, after sorting by the frame's original index.
  - Half A fits `fit_confidence`. Half B fits `fit_type_threshold` per type and `__default__`.
  - `score_decision` labels test rows with the per-type thresholds and screens per type. Keep the old WQS keys in the bundle so an old API still works.
  - `metrics.json` gains `decision_v2` and `decision_v2_test`. Do not run on test yet. Task 8 runs `calibrate.py`.
- [ ] **Step 5: Change `api.py`.**
  - When `bundle.get("confidence")` and `bundle.get("decision_v2")` exist, use the new path: per-type thresholds, with `__default__` as fallback.
  - Otherwise use the existing WQS path unchanged.
  - Add test `test_api_old_bundle_falls_back` to `test_serve_v2.py`. It uses a bundle dict without the new keys and expects the response `decision.label` in {accept, defer, reject}.
  - Add test `test_api_land_no_alpha_never_accepts`. It uses `decision_v2` with land `alpha=None` and expects a label other than `"accept"`.
- [ ] **Step 6:** Run `pytest -q`. Expected: all pass.
- [ ] **Step 7:** Commit `feat(ml): per-type confidence thresholds targeting MdAPE <= 10%`.

### Task 7: API inputs and price panel (range first when not accepted)

**Files:**
- Modify: `ml/api.py` (optional inputs near line 324), `src/lib/priceForm.ts`, `src/lib/api.ts`, `src/components/PricePanel.jsx`, `src/i18n.jsx`
- Test: `ml/test_pipeline.py` (API section), `src/lib/__tests__/priceForm.test.ts` (or the existing priceForm test file)

**Interfaces:**
- Produces:
  - The request body accepts optional `landSqwa` (5–20,000), `floors` (1–5, integer) and `corner` (boolean). They go to features `land_sqwa`, `floors` and `corner`.
  - They are used only for `บ้านเดี่ยว`, `ทาวน์เฮ้าส์` and `ที่ดิน` (`floors` and `corner` not for land: floors only house/townhouse, corner all three). For any other type they are silently dropped.
  - `PriceForm` gains `landSqwa: number | null`, `floors: number | null` and `corner: boolean | null`.
- [ ] **Step 1: Write failing tests.**
  - Python: a POST with `landSqwa: 50, floors: 2` for a house gives 200. `landSqwa: "abc"` gives 400 with the field named in the error. `landSqwa: 50` for a condo gives 200, and the featured `land_sqwa` is unknown.
  - vitest: `toRequest` (or the existing builder in `priceForm.ts`) sends `landSqwa` and `floors` for a house and omits them for a condo.
- [ ] **Step 2:** Run `pytest -q test_pipeline.py -k api` and `npm test`. Expected: FAIL.
- [ ] **Step 3: Implement the inputs** with `_optional_float` and `fitOptional`, following `bedrooms` and `buildingAge`. In `PricePanel.jsx`, add three optional fields after `buildingAge`, shown only for house, townhouse and land.
- [ ] **Step 4: Change the price display.**
  - When `result.decision?.label === "accept"`, the current layout stays: the big single price, then the range.
  - Otherwise, the range `fmtBaht(lowerBound) – fmtBaht(upperBound)` is the big text (`text-3xl`). The point estimate is small text below it, labelled `t('midEstimate')`. A note `t('lowAccuracyNote')` says the estimate may be off by more than 10%.
  - Add i18n keys `midEstimate`, `lowAccuracyNote`, `landSqwa`, `floors` and `corner`, in Thai and English, in the existing i18n structure.
- [ ] **Step 5:** Run `npm test`, `npm run typecheck`, `npm run lint` and `pytest -q`. Expected: all pass.
- [ ] **Step 6:** Commit `feat: land size, floors and corner inputs; range first for low-confidence estimates`.

### Task 8: Open the test fold once, CV, README

- [ ] **Step 1:** Run `python calibrate.py`, then `python shap_report.py` and `python score_listings.py` (rebuilds `public/decisions.json`), then `python cv.py` in the background (about 1 h).
- [ ] **Step 2: Report from `metrics.json`**, map-click view, per type:
  - all-row MdAPE
  - accept share
  - accept MdAPE (target ≤10%)
  - non-accept range coverage

  Do this for the test fold and the CV runs. Compare with the starting point. State plainly any type whose accept share is 0% or whose accept MdAPE is above 10%.
- [ ] **Step 3: Update `ml/README.md`.**
  - In "Accuracy, measured honestly", put the new data snapshot figures and a new "Accuracy target: ≤10% per type" section. That section gives the noise-floor table, the per-type accept share and MdAPE, and how thresholds are fitted.
  - Add a "features_v3" section in the same format as features_v2: validation table, decision, and test opened once.
  - Update the "Three-way decision" section and the roll-back notes.
  - Update the README.md headline R² sentence.
- [ ] **Step 4:** Run `pytest -q` and `npm test`. Expected: all pass. Commit `docs(ml): per-type 10% accuracy results`.
