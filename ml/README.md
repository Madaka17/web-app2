# Model service

CatBoost + LightGBM + XGBoost ensemble that prices a property for the web app.

## What it is trained on

Asking prices scraped from four listing sites (`Data/*_listings.csv`, Bangkok +
ปริมณฑล, re-scraped 2026-11-04; see `Data/scrape_dotproperty.py` and
`Data/scrape_sites.py`): dotproperty, ddproperty, hipflat and baania.
Livinginsider was scraped too but its list pages carry no district, so it cannot
feed a district-keyed model. The target is the **asking price**, not a recorded
appraisal.

Besides price, size and location the listings carry:

| fact | source | how it reaches other listings |
|---|---|---|
| map pin (lat/lng) | dotproperty, baania | copied to every listing of the same project |
| project | ddproperty (id + name), dotproperty (name) | hipflat/baania titles and descriptions are searched for a known project name (`_match_projects`) |
| completion year → `building_age` | ddproperty badge "ปีที่สร้างเสร็จ" | copied by project |
| walk to rail → `transit_m` | ddproperty "400 ม. ถึง BL22 ..." | copied by project |
| bedrooms, bathrooms | all four | — |

## What the model can see

| Web form field | Feature |
|---|---|
| ประเภทอสังหาริมทรัพย์ | `collateral_type` |
| ขนาดพื้นที่ | `area_sqm` |
| จำนวนหน่วย | `n_units` |
| ปีที่ประเมิน | `year` |
| ทำเล (ตำบล) | `district` + `province` + `sub_district` |
| คลิกบนแผนที่ | `latitude`/`longitude` and every radius feature below |
| ห้องนอน / ห้องน้ำ (optional) | `bedrooms` / `bathrooms` |
| อายุอาคาร (optional) | `building_age` |
| หมู่บ้านจัดสรร ใน / นอก / ไม่ระบุ (houses, townhouses) | `estate` (1 / 0 / -1) |
| ค้นหาหมู่บ้าน (optional) | `project_key` of the chosen village; its pin when no click |

An optional field left blank is sent as unknown (-1), exactly how the many
listings that did not state it were seen in training.

## Comparables

An appraiser finds what comparable properties nearby go for and adjusts.
`prepare_data.py` does the same, at every width it can:

| feature | comparable |
|---|---|
| `proj_ppsqm` | same project (the strongest single feature) |
| `knn_ppsqm`, `knn_dist_m` | the 15 nearest pinned listings of the same type |
| `geo1_ppsqm`, `geo2_ppsqm` | same type within 1 km / 2 km |
| `comp_ppsqm`, `comp2_ppsqm`, `nn_ppsqm` | same district, type and (nearest) size |
| `band_ppsqm`, `sd_ppsqm`, `dt_ppsqm`, … | size band, sub-district, district, province, type |

Each level is shrunk toward the wider one by its row count, so a project with
two listings cannot outvote its sub-district while one with forty can.

A training row must not look **itself** up, or the models learn to copy an
answer that will not exist at serve time. Fit rows are dealt into 5 folds and
each fold is described by the other four (`build_training_frame`) - the same
position a new listing is in when priced against everything on record.
Validation and test rows are described by the fit rows only.

The target is log **price per sqm** and the loss is absolute error.

## Served model since 2026-12-24

`models/ensemble.joblib` is trained on the October data plus the 2026-12-12 scrape,
with two additions: distance- and size-weighted comparables (`EXTRA_V4`), and every
pinned training row added a second time as a map click sees it (`click_rows`). Tables
further down that do not name this model describe earlier ones.

Map click, on the 14,075 October test rows both models scored (`fold_lock_oct`):

| type | rows | MdAPE before | MdAPE now | within ±10% before | now |
|---|---|---|---|---|---|
| all | 14,075 | 12.05% | **11.58%** | 42.7% | 44.4% |
| condo | 9,474 | 10.11% | 9.89% | 49.5% | 50.5% |
| townhouse | 1,580 | 17.03% | 15.70% | 30.8% | 35.4% |
| house | 2,551 | 18.47% | 17.10% | 29.6% | 31.9% |
| land | 470 | 34.37% | 30.21% | 16.6% | 19.1% |

"Before" is the October baseline (`models_baseline_oct`). On 553 listings first seen on
2026-12-15, MdAPE went from 14.57% to 12.73%. Without reposts (235 rows) it went from
19.54% to 17.60%, but those intervals overlap, and condos did not improve (16.92% to
16.97%). Part of the gain therefore comes from units that were advertised before.

- `metrics.json` reports 12.59% because its test fold also holds December rows (32,678
  in all), among them older-year listings that the fold lock moves to test because they
  match a locked test unit. It is not comparable with the 11.96% of the previous file.
- Price ranges cover 80.0% of test rows overall and 76.9% for land (nominal 80%).
- Accepted condo estimates have MdAPE 9.99% on test, right at the 10% limit.
- The October test rows had been read in earlier experiments, so they are not untouched.
- `cv.py` was not rerun: `cv_metrics.json` and the cross-validation tables are from the
  previous model.

**Retrain with the recovered land rows: not adopted.** `load_raw` used to drop baania
land whose `area_sqm` is 0. Reading its square wa instead adds 3,898 fit rows after
deduplication. The model trained on them (`models_land`) ties with the served one on the
14,842 shared test rows (11.71% against 11.70%). Land improved there (470 rows, 30.21% to
28.31%) but got worse on the 2026-12-15 listings (42 rows, 21.16% to 26.01%). The fix
stays in `load_raw`, so the next retrain uses those rows.

To retrain, set these and run `train_models.py`, then `calibrate.py` and
`score_listings.py`:

```
OPENPLOT_EXTRA_DATA="<repo>/Data/scrape_2026-12|2026-12-12"
OPENPLOT_FOLD_LOCK=<repo>/ml/models_2026-12/fold_lock_oct.csv.gz
OPENPLOT_PARAMS=<repo>/ml/models_2026-12/tuned_params.json
```

## Accuracy, measured honestly

Almost every listing is a 2569 snapshot of one market, so the newest year is
dealt out at random with a fixed seed, 42 (`prepare_data.assign_folds`): 60% of
2569 plus all older years go to fit; 10% go to validation, which picks the
ensemble weights (by R²); 10% go to calibration, which sets the price range
only and is never trained on; 20% go to test, scored once at the end. The
served model is refit on fit + validation; calibration and test stay out of it.

The same held-out rows are scored the three ways a price can be asked for
(`train_models.app_views`), because a listing states facts the web form does
not know:

| input | what the model gets | rows | R² | MdAPE | within ±20% |
|---|---|---|---|---|---|
| **map click** (headline) | pin, type, size; project snapped from the pin | 14,924 | **0.8651** | **11.91%** | **70.9%** |
| sub-district dropdown | type, size, sub-district - no pin | 21,408 | 0.7351 | 23.47% | 43.5% |
| full listing | everything the listing states | 21,408 | 0.8313 | 13.81% | 64.2% |

These are the test-fold figures of the current run. The map-click view scores
14,924 test rows; the dropdown and full-listing views score 21,408 rows each.

**Data snapshot (2026-12).** Before the split, cross-site near-duplicate removal
(`prepare_data.dedupe_near`) drops listings that are the same unit posted on
different sites: price within 1.5%, same type, district, rounded area and
bedrooms, and never across two known different projects. It dropped 22,016
rows. Rows per part of the split: fit 141,604, validation 7,528, calibration
10,662, test 14,924.

The earlier figures (map click R² 0.873, MdAPE 11.46%, both earlier data
snapshot) were likely helped by copies of the same listing sitting in both the
fit and the test fold. The dedupe above is cross-site only, so same-site
relistings can still sit in both fit and test. The new figures are lower-bias,
not a worse model.

Earlier data snapshot, map click: R² 0.873, MdAPE 11.5%, within ±20% 72.1%
(16,071 rows); dropdown R² 0.751, MdAPE 22.4%; full listing R² 0.836, MdAPE 13.3%.

Per model on the map-click view (earlier data snapshot): CatBoost R² 0.872, LightGBM 0.869, XGBoost
0.862, ensemble (0.55 / 0.15 / 0.30, picked on validation) 0.873. (The previous
main model, before features_v2, gave 0.857 (earlier data snapshot); see the features_v2 section below.)

R² is measured on baht, so it is dominated by a handful of expensive rows, and
some of them look like listing typos (a 1,200 sqm condo at a tenth of its
project's rate). No row is dropped from the test set to raise it; MdAPE and the
±20% share are the steadier figures.

The dropdown alone cannot reach the same accuracy: within one sub-district a
condo can ask twice what the next one does, and only a pin says which.

Two data problems were found and fixed on the way: rentals posted into the
sale feed ("13,000 บาทต่อเดือน", rent typed as price; `clean` drops them as
`dropped_rent`), and "unknown" being read as "cheap" because the listings that
leave rooms/project blank were mostly the cheapest site's. Fit rows now have
those facts blanked at random (`mask_optional`) so blank means "not told".

### Test fold by property type (map click) (earlier data snapshot)

`calibrate.py` scores the test fold (`test_coverage` in `metrics.json`). Per-type
R², MdAPE and ±20% on the test fold were not produced by the run, so they are
marked —. The table is from the earlier data snapshot; the per-type accuracy of
the current run is in the section "Accuracy target: ≤10% per property type".

| segment | n | R² | MdAPE | within ±20% | median ratio | COD | PRD |
|---|---|---|---|---|---|---|---|
| all (map click) | 16,071 | 0.873 | 11.5% | 72.1% | 0.994 | 17.7 | 1.071 |
| คอนโด | 11,267 | — | — | — | 0.993 | 13.7 | 1.041 |
| ทาวน์เฮ้าส์ | 1,704 | — | — | — | 0.997 | 21.3 | 1.113 |
| ที่ดิน | 444 | — | — | — | 1.011 | 54.0 | 1.359 |
| บ้านเดี่ยว | 2,656 | — | — | — | 0.993 | 26.3 | 1.123 |

### Price range coverage on the test fold

The price range is split conformal: its bounds are set from the calibration
fold (the 10% never trained on), and then the same bounds are checked on the
untouched test fold. A well-calibrated range should contain about 80% of the
test listings.

Current run (map click, test fold). The dropdown column is dropped: this run did
not produce dropdown coverage. The per-type row counts were not produced either.

| segment | map click coverage |
|---|---|
| คอนโด | 79.9% |
| ทาวน์เฮ้าส์ | 79.4% |
| ที่ดิน | 79.6% |
| บ้านเดี่ยว | 80.4% |
| all | 79.8% |

Nominal coverage is 80%. Earlier data snapshot: map click coverage was 79.3% to
80.9% by type, and the dropdown was 79.1% to 80.7%.

### Spatial and temporal checks

Both are cross-validation runs (`cv.py`, written to `models/cv_metrics.json`).
Spatial CV is GroupKFold by sub-district with 5 folds, scores pooled across the
folds, and asks how the model does at a sub-district it has never seen in
training. The temporal holdout trains on listings posted before a cutoff date and
scores listings posted on or after it (hipflat excluded, since its listings carry no
posting date) and asks how it does on listings posted after training. (The cutoff
was 2026-07-10 in an earlier data snapshot and 2026-08-05 in the run before that.)

CV rows are map-click rows only: listings without a pin are dropped. Current run
(`ml/models/cv_metrics.json`, the `spatial` and `temporal` entries). Median ratio,
COD and PRD were not produced by this run.

| test | rows | MdAPE | within ±20% | R² | coverage |
|---|---|---|---|---|---|
| spatial CV, pooled | 129,375 | 19.60% | 50.8% | 0.664 | 59.5% |
| temporal holdout | 27,985 | 15.56% | 60.2% | 0.712 | 68.5% |

Per property type (`by_type` in the same file; the four types sum to the pooled
rows):

| segment | spatial rows | spatial MdAPE | spatial within ±20% | temporal rows | temporal MdAPE | temporal within ±20% |
|---|---|---|---|---|---|---|
| คอนโด | 88,893 | 17.42% | 55.7% | 19,562 | 13.04% | 68.1% |
| ทาวน์เฮ้าส์ | 15,309 | 21.49% | 47.4% | 3,142 | 20.44% | 49.0% |
| ที่ดิน | 6,713 | 51.55% | 22.3% | 693 | 33.08% | 34.5% |
| บ้านเดี่ยว | 18,460 | 25.82% | 40.2% | 4,588 | 27.91% | 37.8% |

Even condos are above 10% MdAPE on unseen sub-districts (spatial, 17.42%) and on
later listings (temporal, 13.04%). The 9.6% accepted-condo figure in the accuracy
target section below holds for the random split at listing pins, not for every situation.

Earlier data snapshot: spatial pooled MdAPE 18.4% (coverage 60.3%), temporal
holdout MdAPE 14.5% (coverage 70.7%).

Spatial is much worse than the random test fold, likely because same-project and nearby
comparables, the strongest features, are missing for an unseen sub-district (no ablation was run to confirm this). The
served range under-covers there (59.5% against 80%), likely because it was calibrated on
known locations. On listings posted after training, coverage is also below 80%
(68.5%).

### IAAO reference ranges (earlier data snapshot)

The IAAO reference ranges for residential assessment are a median ratio of 0.90
to 1.10, a COD of 15 or less and a PRD of 0.98 to 1.03. The figures below are
from the earlier data snapshot. On the map-click test
fold every segment's median ratio is inside 0.90 to 1.10 (0.993 to 1.011), but no
segment's PRD is inside 0.98 to 1.03 (condos come closest at 1.041), and only
condos meet the COD range (13.7); townhouses (21.3), detached houses (26.3), land
(54.0) and the all-type figure (17.7) do not. The spatial pooled median ratio
(0.956) is now inside its range, while the temporal holdout's COD (21.4) and PRD
(1.158) are outside theirs.

Asking prices are noisier than appraisals: the same unit is listed at very
different prices by different agents, which likely limits how well any model can do.

## Accuracy target: ≤10% per property type (2026-12)

**Goal.** An estimate is shown as a single price only when its measured error is
at most 10% (MdAPE ≤ 10%) for that property type. Other estimates are shown as a
range.

### Noise floor

The MdAPE between asking prices of the same unit is the best any model could do
on this label, because the label itself is noisy.

| type | same project + area + bedrooms | same pin (11 m) + area |
|---|---|---|
| condo | 8.0% | 7.9% |
| house | 9.5% | 11.5% |
| townhouse | 10.4% | 12.1% |
| land | n/a | 20.0% |

### Model changes tried

Each change was decided on validation only, with the new rule
`evaluate.accept_per_type`: the mean of the four types' click MdAPE must fall, and
no type may worsen by more than 0.3 points. Validation click MdAPE by type:

| config | condo | townhouse | house | land | mean | decision |
|---|---|---|---|---|---|---|
| baseline | 10.33 | 17.67 | 19.47 | 28.50 | 18.99 | reference |
| features_v2 | 10.17 | 16.37 | 19.14 | 28.22 | 18.47 | accepted, served |
| text_v3 (plot size, floors, corner from text) | 10.27 | 16.29 | 19.05 | 29.04 | 18.66 | rejected |
| text_v3_w03 | 10.35 | 16.51 | 18.85 | 29.55 | 18.81 | rejected |
| text_v3_w05 | 10.35 | 16.65 | 18.99 | 26.70 | — | rejected (townhouse +0.36) |
| features_v2_w03 | 10.28 | 16.69 | 19.15 | 27.88 | 18.50 | rejected |
| features_v2_w05 | 10.27 | 16.02 | 19.44 | 29.83 | 18.89 | rejected |

Neither the text facts nor the per-type weights helped. The served model is
features_v2 with `TYPE_WEIGHT_POWER = 0`. The land-size, floors and corner inputs
exist in the API but are hidden in the panel (`SHOW_PLOT_FACTS = false`), because
the served model ignores them.

### Selective prediction

Single prices are gated by a per-type confidence rule:

- `decision.confidence_features` builds the inputs for the confidence model from
  each listing's comparables.
- `fit_confidence` is a logistic model of P(error ≤ 10%) for each estimate.
- The calibration fold is split in two. Half A fits the confidence model; half B
  sets the thresholds.
- `fit_type_threshold` sets the lowest alpha at which at least 50 accepted rows
  have a bootstrap 80th-percentile MdAPE ≤ 10% (200 resamples, seed 42).
- Every property type gets its own threshold. A type with no such alpha never
  accepts.

Thresholds from calibration half B:

| type | alpha (accept ≥) | half B rows | share accepted |
|---|---|---|---|
| condo | 0.3586 | 2,506 | 95.0% |
| house | none | 651 | 0.0% |
| townhouse | none | 424 | 0.0% |
| land | none | 122 | 0.0% |
| all types (fallback key) | 0.3859 | 3,703 | 69.0% |

### Test results (map click)

Scored on the test fold with the `calibration` thresholds. Share is the label's
share of that type's test rows. MdAPE is the error of those rows.

| type | accept share | accept MdAPE | defer share | defer MdAPE | reject share | reject MdAPE |
|---|---|---|---|---|---|---|
| condo | 95.0% | 9.62% | 5.0% | 21.98% | 0.0% | — |
| townhouse | 0.0% | — | 81.1% | 15.85% | 18.9% | 19.68% |
| land | 0.0% | — | 3.4% | 6.58% | 96.6% | 36.66% |
| house | 0.0% | — | 30.3% | 13.22% | 69.7% | 20.32% |
| all types | 65.0% | 9.62% | 17.7% | 15.83% | 17.4% | 22.48% |

Townhouse, land and house have no accepted rows, so all of their estimates are
shown as ranges. Range coverage is about 80% for every type (79.4% to 80.4%).
Dropdown view: no type is accepted.

**Coverage caveat.** The 95% condo accept share is measured at listing pins, where
a project and comparables are usually found. A click on an arbitrary spot with few
comparables is usually not accepted. Without a pin (sub-district list only), no
type is accepted (dropdown MdAPE about 23%). The condo bootstrap p80 on
calibration was 9.99 against the 10.0 limit, a thin margin.

### Disclosure

The test fold was scored three times, not once:

1. After retraining with the first thresholds: townhouses were accepted at 16.8%
   share with MdAPE 12.22%, and land at 7.4% share with MdAPE 11.68%, both above
   the 10% target.
2. After adding the bootstrap margin: land was still accepted, because small
   types fell back to the condo-dominated default.
3. After giving every type its own threshold: the final figures in the table
   above.

Both design changes (the bootstrap margin, and per-type thresholds for every type)
were prompted by what the test fold showed. They are generic rules, not tuned to
specific numbers, but the final figures are optimistic for that reason.

### Honest summary

Only condos meet the target with a single price. For houses, townhouses and land,
asking-price noise (above) and the data rule out ≤ 10% at useful coverage. They
are shown as ranges.

### How to roll back

To roll back to the earlier snapshot, restore `ml/models/*` from commit `e4a5d1b`.

## features_v2 (2026-11)

Four comparable features were added to `prepare_data.py`, validated, and are now
served. The retrain ran main's full sequence; the numbers in this README are from
that run.

### What was added

- `knn_sz_ppsqm` / `knn_sz_dist_m`: the 15 nearest same-type listings within ×0.7–×1.43 of the size, taken from a pool of 100.
- `knn_iqr`: the price spread among the 15 nearest.
- `proj_area_ratio`: log size versus the project's median size.

### How it was decided

Decided on validation only, with `evaluate.py`; the test fold was not opened for
this step. Acceptance rule: the mean MdAPE over the three views must fall, the
mean R² must rise, and no view's MdAPE may worsen by more than 0.2 points.

| config | mean R² | mean MdAPE | click R²/MdAPE | dropdown | listing |
|---|---|---|---|---|---|
| baseline | 0.8342 | 16.33% | 0.8926 / 12.25% | 0.7595 / 22.81% | 0.8503 / 13.93% |
| features_v2 | 0.8368 | 16.20% | 0.8963 / 12.03% | 0.7595 / 22.84% | 0.8545 / 13.72% |

Decision: accepted.

### Test, opened once (baseline → features_v2)

The test fold was opened once, for both models under the same protocol. The
baseline is commit `e18fdae` (BASE_FEATURES only), trained on the same local data
with the same code and split. The two columns differ only in the features.

| view | R² | MdAPE |
|---|---|---|
| click | 0.8731 → 0.8728 | 11.66% → 11.46% |
| dropdown | 0.7516 → 0.7507 | 22.38% → 22.43% |
| listing | 0.8354 → 0.8357 | 13.43% → 13.28% |

### Cross-validation (baseline → features_v2, pooled)

| CV | R² | MdAPE |
|---|---|---|
| spatial | 0.6512 → 0.6751 | 18.97% → 18.41% |
| temporal | 0.7708 → 0.7736 | 14.58% → 14.50% |

MdAPE per property type (temporal | spatial, baseline → features_v2):

| type | temporal | spatial |
|---|---|---|
| คอนโด | 12.17% → 12.11% | 16.70% → 16.32% |
| ทาวน์เฮ้าส์ | 20.32% → 19.77% | 23.84% → 21.71% |
| ที่ดิน | 34.67% → 33.40% | 66.15% → 60.24% |
| บ้านเดี่ยว | 26.95% → 26.50% | 25.06% → 23.88% |

### An honest summary

Test MdAPE improved on the click and listing views. Dropdown moved by +0.05
points, which is within noise. R² was flat on all three views.

Cross-validation improved on every pooled metric and for every property type, in
both spatial and temporal CV. The largest gains were in spatial: land,
townhouses and houses.

The gains are modest.

### Data snapshot

The numbers earlier in this README, and the metrics previously committed on main
(`train_logs/*.main-cbcc58a.json`), came from a smaller listings snapshot (fit
99,086 / test 13,928). Those are not comparable with the current run. Every
number in this README is now from the current snapshot (fit 160,020 / test
16,071), except passages marked "earlier data snapshot", which are kept as history.

### How to roll back

Restore `models/ensemble.joblib`, `models/metrics.json` and
`models/cv_metrics.json` from commit `cbcc58a`, then set
`prepare_data.FEATURES = BASE_FEATURES`. The comparison baseline for this section
is commit `e18fdae`, trained on the current data.

## Three-way decision (WQS-lite)

A price range says how wide the uncertainty is; the decision says whether a
listing's asking price can be relied on. Each prediction gets one label:
`accept`, `defer` or `reject` (the same strings in the API, the JSON and the
UI). Labels are computed by `ml/decision.py` and written with every prediction
(`/api/predict`) and, for listing pins, to `public/decisions.json`.

Bundles that carry `confidence` and `decision_v2` use the per-type rule in
[Accuracy target: ≤10% per property type (2026-12)](#accuracy-target-10-per-property-type-2026-12).
The WQS-lite score and the thresholds below are kept for older bundles that lack
those keys.

### Score

Four components, each in [0, 1], averaged with equal weight:

| component | formula |
|---|---|
| agreement | `clip(1 - spread / 0.30, 0, 1)`, where `spread = (max p_i - min p_i) / ensemble` over the three models |
| local | `min(1, log1p(sd_n) / log1p(30))`: rows in the sub-district |
| size | `min(1, log1p(band_n) / log1p(30))`: rows in the size band |
| district | `min(1, log1p(dt_n) / log1p(30))`: rows in the district |

`score = mean of the four`. A high score means the three models agree and the
comparables are deep; it does not measure the model's own error directly.

### Thresholds

Two thresholds per view, fitted on the calibration fold (never trained on):
accept when `score >= alpha`, reject when `score < beta`, defer otherwise. The
targets are: the accept group holds within ±20% of the actual price at least
80.0% of the time, the reject group at most 50.0%, and each group at least 5%
of the segment's rows. A null `alpha` means that nothing is accepted.

Thresholds are fitted once per app view, on all calibration rows of that view,
not per property type. In an earlier run (earlier data snapshot) with per-type thresholds (not kept in
`metrics.json`), about 99% of condos were accepted and about 98% of land
rejected: each type's thresholds just re-labelled the type average, so per-type
fitting did not screen within a type.

The thresholds were fitted on unadjusted predictions. The API's estate
"outside" adjustment scales every model's price by the same factor, so the score
(a spread ratio) is unchanged; label accuracy for estate-adjusted prices is not
separately measured.

| view | alpha (accept ≥) | beta (reject <) | calibration n | source |
|---|---|---|---|---|
| map click (`calibration`) | 0.941 | 0.913 | 8,003 | `decision.calibration.__default__` |
| sub-district dropdown (`calibration_dropdown`) | none | 0.994 | 11,410 | `decision.calibration_dropdown.__default__` |

Dropdown: no group reaches 80% within ±20% on the calibration fold, so alpha is
null and the dropdown never accepts; almost every listing is rejected. This is
the honest result: without a map pin the estimate is too imprecise to rely on.

### Test-fold screening

The thresholds were set on the calibration fold; the table scores each label on
the untouched test fold (`decision_test` in `metrics.json`). Share is the label's
share of that segment's test rows.

**Map click**

| segment | label | n | share % | MdAPE % | within ±20% % |
|---|---|---|---|---|---|
| all (`__default__`) | accept | 10,131 | 63.0 | 9.5 | 80.2 |
| all (`__default__`) | defer | 2,550 | 15.9 | 11.9 | 72.5 |
| all (`__default__`) | reject | 3,390 | 21.1 | 19.2 | 51.8 |
| คอนโด | accept | 8,529 | 75.7 | 8.8 | 83.6 |
| คอนโด | defer | 1,599 | 14.2 | 10.6 | 79.9 |
| คอนโด | reject | 1,139 | 10.1 | 14.7 | 64.1 |
| ทาวน์เฮ้าส์ | accept | 638 | 37.4 | 15.0 | 62.1 |
| ทาวน์เฮ้าส์ | defer | 366 | 21.5 | 14.9 | 63.4 |
| ทาวน์เฮ้าส์ | reject | 700 | 41.1 | 17.8 | 55.1 |
| ที่ดิน | accept | 13 | 2.9 | 4.1 | 76.9 |
| ที่ดิน | defer | 12 | 2.7 | 26.6 | 33.3 |
| ที่ดิน | reject | 419 | 94.4 | 36.0 | 28.6 |
| บ้านเดี่ยว | accept | 951 | 35.8 | 14.9 | 62.6 |
| บ้านเดี่ยว | defer | 573 | 21.6 | 15.5 | 58.6 |
| บ้านเดี่ยว | reject | 1,132 | 42.6 | 22.5 | 45.8 |

The per-type rows use the one pair above, so they show how the shared
thresholds behave inside each type. The land accept group (13 rows) is too
small to read.

**Sub-district dropdown**

| segment | label | n | share % | MdAPE % | within ±20% % |
|---|---|---|---|---|---|
| all (`__default__`) | defer | 219 | 1.0 | 20.6 | 48.4 |
| all (`__default__`) | reject | 22,707 | 99.0 | 22.4 | 45.7 |

There is no accept row because alpha is null. The dropdown's defer group (219
rows, 19 of them in detached houses) is too small to read.

On the map-click test fold the accept group is the most accurate (80.2% within
±20%, against 51.8% for reject), which suggests the score separates the listings
the model prices well from those it prices poorly. The accept group sits just
above the 80% target: this is consistent with the threshold being selected on
the calibration fold (the lowest cut reaching 80% there) plus sampling variation
on one test fold.

**Limitation:** pins in `public/listings.json` are current listings, and some
may overlap the training data. A pin's decision uses only model agreement and
comparable depth, not the pin's own error, so a pin that was in training can
look more reliable than an unseen one.

### Pin decisions

`ml/score_listings.py` scores every pin in `public/listings.json` through the
API in-process and writes `public/decisions.json`. It currently holds 1,624 decisions:
accept 389, defer 470, reject 765. A house or townhouse whose listing gives only the plot
size is left out, because a plot size is not a floor area.
Re-run it after retraining or refreshing the listings.

## Explaining each estimate (SHAP)

`ml/shap_report.py` explains the served blend on the test fold's click view
(16,071 rows, the app's map-click input) and writes `models/shap_metrics.json`
and `metrics.json["shap"]`.

**Method.** Each of the three models (CatBoost, LightGBM, XGBoost) gives its
native SHAP values, in log price-per-sqm (the model target), so
base + Σφ reproduces each model's prediction exactly. The served ensemble
blends them with the bundle weights 0.55 / 0.15 / 0.30 in log price-per-sqm.
The 47 features fall into six groups:

| group | features |
|---|---|
| location | province, district, sub_district, province_ppsqm, district_ppsqm, dt_ppsqm, dt_n, dt_iqr, sd_ppsqm, sd_n, latitude, longitude, transit_m, geo1_ppsqm, geo1_n, geo2_ppsqm, geo2_n, knn_ppsqm, knn_sz_ppsqm, knn_sz_dist_m, knn_iqr, knn_dist_m |
| comparables | band_ppsqm, band_n, comp_ppsqm, comp_n, comp_age, comp_gap, comp2_ppsqm, comp2_n, nn_ppsqm, nn_dist |
| size | area_sqm, log_area, area_per_unit, n_units, proj_area_ratio |
| unit | bedrooms, bathrooms, building_age |
| type_project | collateral_type, type_ppsqm, prov_type_ppsqm, estate, proj_ppsqm, proj_n |
| time | year |

A group's effect is its φ summed over members. The mean |φ_g| is in log
units; `pct_equiv = (exp(mean |φ_g|) - 1) · 100` is the typical size of the
group's contribution to the model's estimate, as a percentage.

`pct_equiv` is a per-group typical magnitude, **not a share of the price**. Each
group is measured on its own, so values are not capped at 100% and do not sum to
anything meaningful. Land's location (105.2%) and type_project (158.0%) are above 100 for that reason.
The `__default__` row sums to 91.0 (15.2 + 11.8 + 6.9 + 1.0 + 54.5 + 1.6), which is
close to 100 only by coincidence.

**Importance per segment.** Mean |φ_g| (log units, 3 dp) and pct_equiv (1 dp), on the
test fold. Segments are `__default__` (all 16,071 rows) plus each property type
with at least 200 rows.

| segment | n | location | comparables | size | unit | type_project | time |
|---|---|---|---|---|---|---|---|
| __default__ | 16,071 | 0.142 (15.2%) | 0.112 (11.8%) | 0.067 (6.9%) | 0.010 (1.0%) | 0.435 (54.5%) | 0.016 (1.6%) |
| คอนโด | 11,267 | 0.121 (12.9%) | 0.077 (8.1%) | 0.044 (4.5%) | 0.008 (0.9%) | 0.394 (48.3%) | 0.016 (1.6%) |
| ทาวน์เฮ้าส์ | 1,704 | 0.182 (19.9%) | 0.218 (24.3%) | 0.096 (10.1%) | 0.015 (1.5%) | 0.634 (88.5%) | 0.007 (0.7%) |
| ที่ดิน | 444 | 0.719 (105.2%) | 0.457 (57.9%) | 0.293 (34.0%) | 0.026 (2.6%) | 0.948 (158.0%) | 0.016 (1.6%) |
| บ้านเดี่ยว | 2,656 | 0.107 (11.3%) | 0.132 (14.2%) | 0.108 (11.4%) | 0.010 (1.0%) | 0.394 (48.4%) | 0.022 (2.2%) |

The n column is the test-fold row count per segment (the click view, with the
200-row minimum used by `shap_report.py`).

Type_project dominates everywhere. Land (ที่ดิน) has the largest effects of
any segment, which may reflect its thin comparables and its sensitivity to
location and size. That is a hypothesis about the model, not a tested result.

**Model agreement.** Spearman rank correlation of the six `__default__` group
importances, computed per model:

| pair | ρ |
|---|---|
| CatBoost – LightGBM | 0.943 |
| CatBoost – XGBoost | 1.000 |
| LightGBM – XGBoost | 0.943 |

With six groups, a single adjacent swap moves ρ to 0.943, so these values mark
one rank change at most.

**Bootstrap stability.** 200 resamples of the test rows with replacement
(seed 42). `rank` is the group's position on the full sample (1 = largest mean |φ|).
`share same rank` is the share of resamples in which the group keeps that rank.
`p05`–`p95` is its rank's 5th to 95th percentile.

| group | rank | share same rank | p05 | p95 |
|---|---|---|---|---|
| type_project | 1 | 1.000 | 1 | 1 |
| location | 2 | 1.000 | 2 | 2 |
| comparables | 3 | 1.000 | 3 | 3 |
| size | 4 | 1.000 | 4 | 4 |
| time | 5 | 1.000 | 5 | 5 |
| unit | 6 | 1.000 | 6 | 6 |

**What the bootstrap does and does not show.** It resamples the test rows with
the three models held fixed, so it measures only the sampling noise of the mean
|φ_g| over about 16.1k rows. It says nothing about variance from refitting (other
training data, seeds, CV folds). The 1.000 retention values are therefore weak
evidence of stability. The three models were also trained on the same data with
correlated learners, so their agreement (ρ 0.943 to 1.000) is not independent
evidence either.

**Stability ruling.** Stability is measured as agreement across the three
models and bootstrap rank stability on the test fold. It is not measured across
refitted CV folds, because re-running `cv.py` costs about 45 minutes.

**Serving the explanation.** The panel's explanation comes from `POST /api/explain`,
which runs CatBoost SHAP on the single property (about 2 s). The batch numbers above
use the same per-model SHAP, computed once for all rows.

**Reading it.** SHAP shows what the model used to reach its estimate, and how
much each factor moved it relative to the average. It does not show cause and
effect: a large location term means the model leaned on location for that
listing, not that location caused the price.

## ค่าเสื่อม (building age)

`train_models.depreciation_curve` measures it instead of assuming a rate: each
listing with a known completion year is compared with its own sub-district's
going rate, and the median gap per age bucket, relative to a 0-2 year building,
is the factor (6-10 yrs ≈ ×0.84, 16-20 ≈ ×0.64, 31+ ≈ ×0.41). The map's
"หลังค่าเสื่อม" column brings each nearby listing back to a new-building
equivalent with its own age factor, then ages it to the requested building.

## หมู่บ้านจัดสรร (housing estates)

`estate.py` flags each house and townhouse listing: **in** an estate when it
names a project or its text mentions หมู่บ้าน / โครงการ / ค่าส่วนกลาง / รปภ. /
คลับเฮ้าส์; **out** only when the text says so (บ้านสร้างเอง, ปลูกสร้างเอง,
นอกโครงการ, ไม่มีค่าส่วนกลาง, …); unknown otherwise - most listings do not
say, and silence is not evidence either way. "Out" wins over "in": a self-built
house on an estate road is not priced like an estate home.

`estate_premium` measures the gap the way depreciation is measured - against
comparables, never as a raw average: median baht/sqm inside vs outside an
estate within the same type, sub-district (district for "out") and size band,
weighted by the smaller side of each cell, with a bootstrap interval over
cells.

| | in vs no estate named | in vs stated outside |
|---|---|---|
| houses + townhouses | +16.8% [+14.1..+19.4] | +26.8% [-25.0..+106.9] (n out 68) |
| บ้านเดี่ยว | +22.9% [+18.7..+27.5] | n/a - too few matched cells (n out 58) |
| ทาวน์เฮ้าส์ | +11.6% [+9.2..+14.1] | n/a - too few matched cells (n out 10) |

The 2026-11-04 scrape has far fewer listings that say "outside" (68, against
278 in the 2026-10-08 scrape), too few for `_matched_gap` to measure the
per-type gap. Until a scrape yields enough, choosing **outside** on the form
applies no discount (`meta.estate_adjustment` is null).

"No estate named" mixes estate homes whose listing just does not say so, so
that column is a lower bound.

`estate` is a model feature (blanked at random in fit rows like the other
optional facts, so "not told" stays neutral) but the models barely use it
(0.5% importance; held-out houses priced from a click with and without the
flag: MdAPE 18.27% vs 18.28%). A house's comparables are mostly estate
listings, so a prediction already sits at estate level - held-out estate
houses come in at actual/predicted 1.00, stated-outside ones at 0.82 (2026-10-08
scrape) - and the few "outside" rows are too few for a tree to learn the gap.
The API therefore applies the measured gap itself when the form says
**outside**: price ÷ (1 + in-vs-outside premium) for that type, when that
premium could be measured (see above), reported as `meta.estate_adjustment`. "In" and "not told" are the model as is.

## Grades

`projects.py` writes `models/projects.json`: every village and condo project
on record, graded, for the village search and the grade page.

| villages (median asking price) | condos (median baht/sqm) |
|---|---|
| Super Luxury 50M+ | Ultimate Class 500k+ |
| Luxury 20-50M | Super Luxury 200-500k |
| Upper Medium 6-20M | High Class 120-200k |
| Economy 3-6M | Main Class 80-120k |
| below 3M: ต่ำกว่า Economy | Economy 50-80k, below: ต่ำกว่า Economy |

Each grade also reports what its listings say about the criteria for a good
village: median distance to rail, share mentioning security (รปภ., CCTV, key
cards, 24h) and share mentioning a juristic person / common fee / clubhouse.
Construction quality is not in the data and is not scored. Grading keeps the
top 1% of baht/sqm that model training trims (`PPSQM_TRIM`): that 1% is
exactly the Ultimate Class condos (Ritz-Carlton, Four Seasons, Scope at
550-750k/sqm).

## API

| | |
|---|---|
| `GET /api/health` | what is loaded, weights, row counts |
| `GET /api/metrics` | the full metrics.json |
| `POST /api/predict` | `{subdistrictId \| lat+lng, area, propertyType, nUnits?, year?, bedrooms?, bathrooms?, buildingAge?, estate?: "in"\|"out", project?}` |
| `GET /api/projects` | `?q&kind=village\|condo&grade?&limit?` - project search, with grade and quality signals |
| `GET /api/grades` | village and condo grades compared |
| `GET /api/estate` | measured in-estate premium per type |
| `GET /api/nearby` | `?lat&lng&radius=1000\|2000&type?&buildingAge?` - median, 25-75% range and age-adjusted price per sqm of listings in the radius |

`npm run dev` starts the API too (Vite plugin in `vite.config.ts`), once
`models/ensemble.joblib` exists.

## Retraining

```bash
.venv/bin/python train_models.py      # ~15 min, writes models/ensemble.joblib
.venv/bin/python calibrate.py         # price range from the calibration fold
.venv/bin/python cv.py                # ~45 min, spatial + temporal CV
.venv/bin/python build_location_map.py
.venv/bin/python projects.py          # village/condo index and grades
.venv/bin/python evaluate.py <config> [--quick] [--against <config>]   # validation-only experiment, logs to models/experiments.jsonl
.venv/bin/python -m pytest test_pipeline.py test_evaluation.py -q
```

## Floor-plan OCR

The plan reader can also read the plan's printed text with OCR and give the
readings to the vision AI as hints. The OCR pass is optional.

**Status: on by default since 2026-12-01.** OCR hints run unless the API starts with
`PLAN_OCR_HINTS=0`. Any other value, or unset, leaves OCR on. If the OCR model is missing,
reads use the AI only. The 2026-12 live test on 4 real plans is in
[Full-resolution OCR and floor-plan crop (2026-12)](#full-resolution-ocr-and-floor-plan-crop-2026-12).
Earlier results (2026-11-30 and the dimension-line work) are kept below as history.

`PLAN_OCR_BUDGET_S` sets how many seconds OCR gets before the read goes on without hints (default `6`). A value that is not a positive number is ignored with a warning. The Pi sets it to `25`, since its CPU needs about 10-15 s per plan.

### Full-resolution OCR and floor-plan crop (2026-12)

**Pipeline**
1. The browser uploads the plan at 3,200 px.
2. The vision AI gets a 1,600 px copy of the upload.
3. OCR reads the full-resolution upload (max_side 3600, about 2 s per page).
4. The dimension chains and labels from OCR go into the prompt as hints (`plan_dims.py`).
5. A page with two drawings, such as a floor plan beside a roof plan, is cropped to the floor-plan drawing before the AI read.

**Live test** (4 DPT plans, 2 runs × 2 modes = 16 tokenme calls, on 2026-12-01). The truth
is room sizes read by hand from the drawings, accurate to about ±5%. Rooms are split into
indoor and outdoor (carport, porch, laundry). Uploads were 3,200 px. The AI got a 1,600 px
copy, and OCR read the full image.

| plan | total err % ai → ai+dims | indoor err % | median room err % |
|---|---|---|---|
| บ้านห่วงใยไทยประชาสุขใจ 1 | 7.6 → 3.6 | 21.1 → 34.0 | 34.1 → 30.4 |
| บ้านห่วงใยไทยประชาสุขใจ 2 | 14.1 → 3.8 | 65.7 → 17.3 | 51.0 → 25.0 |
| บ้านครอบครัวไทยร่วมสมัย (2 นอน; floor+roof page, cropped) | 48.4 → 13.7 | 93.0 → 16.5 | 42.1 → 35.0 |
| บ้านครอบครัวไทยร่วมสมัย 4 ชั้น 1 | 23.8 → 25.6 | 5.0 → 4.5 | 43.8 → 8.7 |
| **all** | **23.5 → 11.7** | **46.2 → 18.1** | **42.0 → 26.1** |

Run-to-run spread of total error: AI 1.4 points, AI+dims 2.8 points.

**Reading**
- The agreed rule was: total and room-size errors fall, and no plan gets much worse. In aggregate it passed. Total and room errors fell overall.
- Plan 4's total error rose by 1.8 points (23.8 → 25.6).
- Plan 1's indoor error rose from 21.1 to 34.0 while its total and room errors fell.

**Caveats**
- Only 4 plans were tested, with 2 runs each.
- The indoor metric classifies rooms by keyword and is rough.
- The AI-only baseline moved a lot compared with the previous run (for example, plan 3 went from 8.1 to 48.4), because the image pipeline changed. Run-to-run variance in the AI is therefore real.
- The truth is hand-read, accurate to about ±5%.

**Cache.** The default path's cache key is now `:ocr` (it was `:no-ocr`). Old `:no-ocr` entries were made with OCR off, which is what `PLAN_OCR_HINTS=0` gives now, so they stay correct and are never served for default reads. `CACHE_VERSION` is now 7: the earlier default-on code also cached reads whose OCR fell back (model missing, timed out, busy, error) under `:ocr`. The bump drops those.

A read is cached only if OCR did its job, or OCR is off. With OCR on, a read whose `sources.ocr` is not `ok` is returned to the caller but not stored, so it is retried on the next submit. This keeps a fresh machine, where the model may still be downloading, from pinning AI-only reads.

**Images sent to the model.** Even with `PLAN_OCR_HINTS=0`, the AI image is now the server's 1,600 px copy of the 3,200 px upload, not the browser's own 1,600 px JPEG. The two have the same content, and the prompt is byte-identical. The browser's copy is no longer sent. Input that does not decode, or is over 40 megapixels, is refused as `bad_image` and is never forwarded.

**Crop quality.** A floor-plan crop whose long edge is at most 1,600 px is sent at JPEG quality 95 and is not re-encoded. A larger crop is downscaled and re-encoded at quality 85, like any upload.

### Setup

OpenThai 2.1 OCR Text (iApp, `iapp/OpenThai2.1-OCR-Text-20261118`, revision
v2.1.4, Apache-2.0, about 6.6 MB), run with ONNX Runtime on CPU.

Install the OCR dependencies (onnxruntime, opencv, and the rest of the ml requirements) from the repo root:

```bash
pip install -r ml/requirements.txt
```

Auto-fetch is on by default. `npm run dev` downloads the model once when the ml venv exists
and the model is missing, and `deploy/start-public.cmd` does the same before it starts the
API. It lands in `ml/models/ocr/` (gitignored). If the download fails (offline, for
example), the app still starts and the reader works exactly as before (AI only). To
fetch it by hand, run `python fetch_ocr.py` from `ml/`.

To turn off the download and OCR, set `PLAN_OCR_HINTS=0`. To turn off only the automatic
download and keep OCR on, set `PLAN_OCR_AUTOFETCH=0`. The auto-fetch reads only the real
process environment, not `ml/.env` or the repo-root `.env`. So if `PLAN_OCR_HINTS=0` is set
only in `.env`, the API turns OCR off but the model is still downloaded (harmless).

When the API starts it logs exactly one line saying whether OCR is on:

```
INFO plan OCR disabled (PLAN_OCR_HINTS=0)
INFO plan OCR ready (OpenThai 2.1, <dir>)
WARNING plan OCR unavailable: model missing; floor-plan reads use the AI only. Run: python fetch_ocr.py
```

The reason is either `model missing` or `onnxruntime not installed`.

### What it does

| step | what happens |
|---|---|
| read | the plan's text is read twice, at 0° and 90°, so vertical labels are caught |
| hints | the readings go into the vision-AI prompt: high-confidence floor sizes, other `W x L` dims and Thai labels, each with its confidence, capped at 2,000 characters |
| candidates | a `W x L` read at confidence ≥ 0.90 with sides of 3–60 m is a candidate floor size. A candidate that matches a printed room's `W x L` within 2% (either orientation) is a room label and is dropped. Candidates within 2% of each other (dims and area) count once |
| floor size | for each AI floor size, the candidates whose area is within [0.8, 1.25] of the AI floor area and at least 0.95 × that floor's AI room total qualify. Each candidate is used at most once, closest area first. The rooms on an overridden floor are rescaled to the OCR area |
| ambiguous | if two or more candidates qualify for one floor, that floor is not overridden |
| no AI floor size | one-floor houses only, and only the largest dimension read. It must be within 0.4–2.5× the AI room total and not below it (upscale only). Multi-floor houses are never overridden without AI floor sizes |
| floors without a floor field | if the house has more than one floor and any AI room has no floor, no override is made |

The response gains `sources` = {floor_sizes: ocr|ai, ocr_lines, ocr:
ok|disabled|unavailable|error|timeout|busy, floor_override}. `disabled` means
`PLAN_OCR_HINTS` is `0`: no OCR ran, no hints were sent and no override was made. `floor_override` lists each
applied override as `{floor, ai_area, ocr_area, basis}`, where basis is
`floor_size` (the AI gave a floor size) or `rooms` (ai_area is the AI room total).
Ambiguous floors appear as `{floor, skipped: "ambiguous"}`, and a skipped house
as `{skipped: "rooms_without_floor"}`. It is `[]` when nothing happened. The
cache version is 7, and the OCR flag is part of the cache key, so OCR-on and
OCR-off reads of the same image never share an entry. Reads cached under older
versions are dropped. OCR
text is sent only inside the existing tokenme request.

Floor-size overrides are rare by design. In the controller's check on a 2-floor
plan where the AI was 10% small, nothing was overridden: floor 1's overall
dimension was not read, and floor 2 was ambiguous with a floor-1 room dimension.
The main contribution of OCR is therefore the text hints in the prompt, and their
value is not yet measured.

### Read rates on synthetic plans (superseded)

Measured with `make_test_plans.py` and `eval_plan_ocr.py --n 40` (320 images), after
room labels were fitted inside their rooms (smaller font down to 10 px, or a second
layout). The collision column counts labels that still spill out of their room or
overlap another label; it is 0 everywhere now.
Degraded = JPEG q60 + noise + 0.6× downscale. Layout variants: horizontal and
vertical room dimensions, 14 and 22 px fonts.

| variant | floor dim | floor dim ≥0.90 | room dim | name strict (all) | name strict (mark-free) | name tolerant | label collisions | s/img |
|---|---|---|---|---|---|---|---|---|
| horizontal, 14px, clean | 100.0 | 96.7 | 99.5 | 67.3 | 94.1 | 99.0 | 0 | 1.90 |
| horizontal, 14px, degraded | 100.0 | 71.7 | 93.0 | 59.8 | 79.2 | 86.4 | 0 | 1.77 |
| horizontal, 22px, clean | 100.0 | 88.3 | 94.5 | 69.3 | 99.0 | 97.5 | 0 | 0.90 |
| horizontal, 22px, degraded | 100.0 | 96.7 | 98.0 | 68.3 | 98.0 | 96.5 | 0 | 1.83 |
| vertical, 14px, clean | 100.0 | 95.0 | 97.5 | 67.8 | 94.1 | 97.5 | 0 | 1.57 |
| vertical, 14px, degraded | 98.3 | 66.7 | 93.0 | 54.3 | 74.3 | 77.9 | 0 | 1.49 |
| vertical, 22px, clean | 100.0 | 95.0 | 95.0 | 68.3 | 98.0 | 95.5 | 0 | 0.89 |
| vertical, 22px, degraded | 100.0 | 91.7 | 98.0 | 67.3 | 98.0 | 94.5 | 0 | 1.61 |

The table is for the default `preproc="upscale"`: a 2x re-read when the first
pass finds no text or its median line box is under 22 px. Before this, the
default read the raw image (`preproc="none"`, baseline in the same run). Denoise
and denoise+upscale were tried and rejected: each lost more than 2 points on
some variant's hi-conf floor dim. With `--upload-sim` (the frontend's 1600 px,
JPEG q85 transform; measured before the label fitting, n=20), the upscale gains
on degraded 14 px plans are smaller
(horizontal hi-conf 46.7%, mark-free 78.8%; vertical degraded floor dim 96.7%).

- Synthetic plans are drawn with Pillow's BASIC layout, because this machine's
  Pillow has no raqm. BASIC drops stacked Thai marks (a tone mark or sara am on the
  same consonant), so ที่จอดรถ is drawn as ทีจอดรถ. The plans are wrong, not the OCR.
  An earlier reading that the OCR drops tone and vowel marks was mostly this artefact.
- "name strict (mark-free)" counts only names that BASIC draws correctly (no
  tone mark or sara am), so it is the trustworthy OCR fidelity figure. The room
  names are now บันได, โถง, ครัว, ระเบียง and others that BASIC draws; the
  generator flags each label with `marks_ok`. Installing raqm makes every name
  count.
- Room-dim rates are no longer pulled down by layout collisions. Before the label
  fitting, the vertical 22 px variant had 35 colliding labels at n=20 (26 of 40 plans
  at seeds 0-39) and a clean room-dim read of 67.3%; now it is 0 and 95.0%.

### Live comparison (superseded)

`eval_plan_ocr.py --live 2`: 2 synthetic plans, 4 tokenme calls, run on
2026-11-29. AI-only and AI+OCR were both exact (0.00% area error, all rooms
found and matched). AI+OCR took its floor sizes from OCR.

This test cannot show an OCR benefit. The synthetic plans print every room's
`W x L`, so the vision AI already reads them perfectly. The benefit is
unproven. It is expected on plans where the AI misjudges sizes (the reason for
the existing scale-up), but that is untested. Real plans have not been tested.

### Live check on plans without per-room dims (superseded)

`eval_plan_ocr.py --live-hard 5`, run on 2026-11-29: 10 real tokenme calls, about
$0.20. The plans are synthetic, with room names and the floor's overall dims but
no room `W x L`. Seeds 2000–2004, with 1 floor for even seeds and 2 for odd;
font 18.

| plan | floors | area err % ai → ai+ocr | median matched-room err % ai → ai+ocr |
|---|---|---|---|
| 2000 | 1 | 10.89 → 10.06 | 6.54 → 6.32 |
| 2001 | 2 | 1.74 → 0.07 | 12.11 → 2.10 |
| 2002 | 1 | 0.00 → 0.00 | 6.52 → 1.69 |
| 2003 | 2 | 1.03 → 2.51 | 18.39 → 22.20 |
| 2004 | 1 | 0.00 → 0.00 | 8.71 → 8.71 |

- Mean area error: 2.73% → 2.53%.
- Median matched-room error across 25 rooms: 12.11% → 6.43%.
- Rooms found: all of them in both modes.

Room sizes improved on 3 plans, stayed the same on 1 and got worse on 1. Every
floor-size override was a no-op (OCR area equal to AI area), because the AI already
read the printed overall dims correctly, so the likely source of any gain is the OCR
text hints in the prompt. The sample is small (5 plans, 25 rooms), and the AI's own
run-to-run variance was not measured, so part of the difference may be noise.

### Real plans (superseded)

Superseded by the 2026-12 full-resolution test above. Its findings are kept as history.

Tested on 2026-11-30 with 4 real house plans from the Department of Public Works and
Town and Country Planning (แบบบ้านเพื่อประชาชน). Ground-floor page of each, uploaded the
way the browser does (1600 px JPEG). That was 8 live calls, and each plan was run once.

| plan | stated | AI only | AI + OCR |
|---|---|---|---|
| บ้านห่วงใยไทยประชาสุขใจ 1 | 80 m² | 98.0 m² (+22.5%) | 143.5 m² (+79.4%) |
| บ้านห่วงใยไทยประชาสุขใจ 2 | 90 m² | 109.2 m² (+21.3%) | 108.9 m² (+21.0%) |
| บ้านครอบครัวไทยร่วมสมัย (2 นอน 1 น้ำ) | — | 126.3 m² | 126.4 m² |
| บ้านครอบครัวไทยร่วมสมัย 4, ground floor | — | 61.2 m² | 62.4 m² |

- Real drawings give sizes as chained single numbers on dimension lines (4.00, 1.50),
  not as `W x L`. The OCR hints therefore held no dimensions, only Thai labels, and most
  of those were title-block text (architect and office names).
- No floor override fired on any plan.
- On plan 1 the AI+OCR read came out very different from the AI-only read. The
  scale-up in `clean()` then grew every room from 4.0 to 4.89 m.
- On plan 1 the AI-only +22% is mostly the 20 m² carport. Indoor area was 70 m².
- Each plan was run once. The AI's run-to-run variance was not measured, so some of
  the difference may be noise.

The gains on synthetic plans (room error 12.1% → 6.4%) did not carry over to real
drawings. Before OCR is enabled again, these are needed:

1. Read the dimension-line numbers (chained single values such as 4.00 and 1.50), not only `W x L`.
2. Drop title-block text: anything outside the drawing frame.
3. Test on more real plans, with repeated runs per plan to measure the AI's variance.

The PDFs come from yotathai.com (DPT house plans). They are not committed to this
repo because no licence is stated.

`eval_plan_ocr.py` still runs OCR in its AI+OCR mode with the flag off, because it
passes OCR in explicitly. Its `--live` and `--live-hard` modes therefore keep
measuring OCR.

### Dimension lines and title-block filter (2026-12) (superseded)

Its live test is superseded by [Full-resolution OCR and floor-plan crop (2026-12)](#full-resolution-ocr-and-floor-plan-crop-2026-12). Its offline notes are still accurate.

**What it does**
- `plan_dims.py` reads the single numbers on dimension lines (`d.dd`) and groups them into chains per axis, splitting a chain at large gaps.
- When the page holds two drawings, such as a floor plan beside a roof plan, it picks the drawing that contains the room labels.
- It drops title-block and sheet-note text, keeping only text inside the drawing area.
- It sends every chain to the AI, up to 4 per axis.
- At the time it was behind `PLAN_OCR_HINTS=1` and off by default. It is now on by default (see above).

**Offline reading quality** (OCR on the same 1600 px JPEG the browser uploads)
- x axes mostly right: qry533 `1.50|4.00|4.00|1.50`, e72gbs `4.00|4.00|1.50|0.50`, yeds9c `4.00|3.00`, juad4t `5.00|3.50` + `2.30|2.70`.
- y axes miss numbers. The OCR does not return some rotated numbers at 1600 px. For example, qry533's `1.10` and the two `4.00`. On a 3,573 px render of the same page, the two `4.00` are read, so a higher-resolution OCR input is a likely next step.
- Title-block filter: 42–50 text lines dropped per page.

**Live test** (4 DPT plans, 2 runs × 2 modes, 16 tokenme calls, about $0.32, on 2026-12-01). The truth is room sizes read by hand from each drawing's grid and dimension lines, accurate to about ±5%. Rooms are split into indoor and outdoor (carport, porch, laundry).

Per-plan means:

| plan | total err % ai → ai+dims | indoor err % | median room err % |
|---|---|---|---|
| บ้านห่วงใยไทยประชาสุขใจ 1 | 31.3 → 1.9 | 75.7 → 49.8 | 48.3 → 27.3 |
| บ้านห่วงใยไทยประชาสุขใจ 2 | 14.4 → 19.1 | 65.3 → 29.3 | 46.0 → 47.8 |
| บ้านครอบครัวไทยร่วมสมัย (2 นอน) | 8.1 → 16.1 | 10.6 → 16.8 | 22.9 → 42.7 |
| บ้านครอบครัวไทยร่วมสมัย 4 ชั้น 1 | 33.5 → 25.9 | 16.0 → 2.6 | 36.4 → 0.0 |
| **all** | **21.8 → 15.8** | **41.9 → 24.6** | **43.2 → 27.3** |

Run-to-run spread of total error: AI-only 4.1 points, AI+dims 1.4.

Reading:
- Overall better on every summary metric.
- Not good enough to enable at the time. The 2-bedroom plan (floor plan and roof plan on one page) got worse on all three measures (median room error 22.9 → 42.7), so the agreed rule of "no plan much worse" failed. (Superseded: the two-drawing crop and full-resolution OCR fixed this, and OCR is now on by default.)
- The indoor metric classifies the AI's room names by keyword, so it is rough. For example, it gives 75.7% for AI-only on plan 1.
- Sample size is 4 plans with 2 runs each.

**Next steps**
1. Run OCR on a higher-resolution image than the 1600 px upload, for example by sending a second full-resolution image for OCR only.
2. Fix the two-drawing page.
3. Test more plans.

### Limits

- Printed text only.
- Small text on degraded images reads about 75–78%, and only half of it is
  high-confidence.
- Engine reads are serialised behind a lock (about 0.3–1.4 s per image).
- OCR runs on one background thread with a 6 s budget (`OCR_BUDGET_S`), counted
  from when the job is queued, so time spent waiting behind another read counts.
  If the budget runs out the read continues with AI only (`ocr: timeout`). The OCR
  job is not cancelled: it finishes in the background and its result is dropped.
  Only while that timed-out job is still running do later reads skip OCR at once
  (`ocr: busy`); they still make the AI call. Overlapping reads without a timeout
  queue on the OCR thread and keep their hints (`ocr: ok`).

## Files

| | |
|---|---|
| `prepare_data.py` | load four sources, clean, `dedupe_near` (cross-site near-duplicates, dropped before the split), fold split, comparable features |
| `text_facts.py` | plot size, floors and corner read from listing text (`text_v3`); the served model ignores them, and the panel hides them (`SHOW_PLOT_FACTS = false`) |
| `train_models.py` | trains the three models, picks weights, scores on test |
| `calibrate.py` | price range (split conformal) from the calibration fold, coverage on test |
| `evaluation.py` | IAAO ratios (median ratio, COD, PRD), coverage, split-conformal bounds, CV splits |
| `cv.py` | spatial (GroupKFold by sub-district) and temporal cross-validation → models/cv_metrics.json |
| `build_location_map.py` | TIS-1099 subdistrict id → district/province |
| `eval_breakdown.py` | accuracy by type, province, area, value band |
| `estate.py` | in/out of a housing estate, premium, grade bands |
| `projects.py` | project index and grades → models/projects.json |
| `evaluate.py` | validation harness and acceptance rule for a feature config; logs to models/experiments.jsonl |
| `progress.py` | terminal step progress `[n/N] ▶ / ✓` with % and ETA |
| `api.py` | Flask serving layer |
| `test_pipeline.py` | tests over cleaning, rent filter, splitting, features, project snap, estates, grades, bundle, API (the full `pytest -q` run: 496 passed) |
| `plan_ocr.py` | floor-plan OCR pass: 0°/90° reads, AI hints, floor-size override, cache version 3 |
| `fetch_ocr.py` | downloads the OpenThai OCR model to `ml/models/ocr/` |
| `plan_text.py` | OCR text helpers, including `loose_match` (ignores Thai tone and vowel marks) |
| `make_test_plans.py` | synthetic floor-plan images with known sizes (horizontal/vertical, 14/22 px, clean/degraded) |
| `eval_plan_ocr.py` | OCR read-rate evaluation (`--n`) and the live AI-only vs AI+OCR check (`--live`) |
| `test_plan_ocr.py` | tests for `plan_ocr.py` |
| `test_eval_plan_ocr.py` | tests for `eval_plan_ocr.py` |
| `test_make_test_plans.py` | tests for `make_test_plans.py` |
| `plan_dims.py` | reads dimension-line numbers into per-axis chains; picks the floor-plan cluster; drops title-block text |
| `test_plan_dims.py` | tests for `plan_dims.py` |
| `eval_real_plans.py` | live AI-only vs AI+dims comparison on real plans (scored against hand-read room sizes) |
| `test_eval_real_plans.py` | tests for `eval_real_plans.py` |

## Limits worth repeating

- Predictions are a starting figure, not an official appraisal.
- Appraisal value is not market price.
- Listings from before 2568 are thin; 2569 dominates.
- A property with no comparable on record — an unusual size in a thin district —
  falls back to district and province statistics and is predicted worse. The
  `comp_n` and `nn_dist` features tell the model when it is in that position.
- Hipflat listings carry no posting date and are dated at the scrape.

## December 2026 snapshot (not served)

An experiment on the December 2026 scrape. The served model in `models/` is
unchanged. Nothing here is deployed.

### What was done

- October 2026 and December 2026 scrapes were merged. The December folder was
  read with `OPENPLOT_EXTRA_DATA` set to the value form
  `Data\scrape_2026-12|2026-12-12` (`<dir>|<YYYY-MM-DD>`).
- Folds are locked to the October snapshot with `fold_lock.py`, so re-posted
  listings of held-out units cannot enter the fit.
- Levers were chosen on validation only:
  - recency weight for December rows, grid 1 / 1.5 / 2 / 3;
  - Optuna tuning with early stopping on validation: LightGBM 40 trials,
    XGBoost 15, CatBoost 12;
  - ensemble weights chosen by validation MdAPE versus R2.

### Validation picks

These are in `models_2026-12/tuned_params.json` (`val` block).

- Recency weight, validation MdAPE: 1 → 13.156, 1.5 → 13.162, 2 → 13.214,
  3 → 13.146. The differences are within noise, so the pick of 3 is not
  meaningful on its own.
- Optuna validation MdAPE: LightGBM 12.948, XGBoost 13.142, CatBoost 13.032.
- Ensemble weights: the R2 pick (CatBoost 0.55, LightGBM 0.35, XGBoost 0.10)
  scored 12.943; the MdAPE pick (LightGBM 0.55, CatBoost 0.30, XGBoost 0.15)
  scored 12.879. The MdAPE pick was used.

Validation is optimistic. The same validation fold was used for early
stopping and for selection, so these figures overstate what the model will do
on new data.

### Locked-test comparison

Both models are scored on the same October test rows: 14,075 rows that remain
after the merged-data dedupe (14,924 in the baseline). A = `models_baseline_oct`
(served-equivalent), B = `models_2026-12`. Source: `models_2026-12/compare.json`.
The 14,075 shared rows exclude 849 of the 14,924 October test units that were
deduped or re-posted with changed attributes in the merged data; the selection
is identical for A and B.

| Slice | Rows | MdAPE A | MdAPE B | Within_10Pct A | Within_10Pct B |
|---|---:|---:|---:|---:|---:|
| Overall | 14,075 | 12.05 | 12.08 | 42.68 | 42.61 |
| Condo (คอนโด) | 9,474 | 10.11 | 10.32 | 49.49 | 48.66 |
| Townhouse (ทาวน์เฮ้าส์) | 1,580 | 17.03 | 16.03 | 30.76 | 33.42 |
| Land (ที่ดิน) | 470 | 34.37 | 31.23 | 16.60 | 19.79 |
| House (บ้านเดี่ยว) | 2,551 | 18.47 | 18.13 | 29.56 | 30.03 |

For reference only, not comparable to the row above: the new model's full test
set (`models_2026-12/metrics.json`, which includes December rows) gives click
MdAPE 13.23 and Within_10Pct 39.59 on 32,678 rows. The 13.23% figure is not
leak-controlled: December rows whose loose key matches only October fit rows
keep their random fold, unlike the locked comparison above. The baseline's full test set
gives click MdAPE 11.91 and Within_10Pct 43.0 on 14,924 rows. The two sets
differ, so the 13.23 and 11.91 figures must not be compared.

### Verdict

The target was: overall MdAPE below the baseline, with Within_10Pct not lower.
It was missed. Overall MdAPE is 12.08 against 12.05, and Within_10Pct is 42.61
against 42.68. Condos got slightly worse. Townhouses, land and houses improved.
This is reported as a miss. The test fold has been read once, so the numbers
were not re-scored after any change.

### How to reproduce

From `ml/`, in this order:

```
python fold_lock.py --out models_2026-12/fold_lock_oct.csv.gz
run_baseline_oct.cmd
run_tune.cmd
run_final_2026-12.cmd
python compare_runs.py models_baseline_oct/test_preds.csv.gz models_2026-12/test_preds.csv.gz --lock models_2026-12/fold_lock_oct.csv.gz
```

## Fit-only data cleaning (not served)

An experiment on top of the December 2026 snapshot. The served model in
`models/` is unchanged. Nothing here is deployed. Results are in
`models_cleaning/`.

### What was done

`fit_clean.py` flags dirty rows in the **fit fold only**. Validation,
calibration and test rows are never dropped, so the locked test rows are the
same as in the December comparison. Flagged rows are dropped, never corrected.

| reason | rule |
|---|---|
| `price_x10` | log price/sqm is within 0.15 of ±ln 10 away from its reference |
| `area_unit_x4` | house, townhouse or land, within 0.15 of ±ln 4 (sqwa typed as sqm) |
| `outlier` | robust z above k: residual / (1.4826 · MAD of residuals per type, floor 0.05) |
| `same_site_repost` | same site, type, district, rounded area, bedrooms, price within 3%; latest kept |
| `heldout_copy` | fit row within 3% of a val/cal/test row with the same type, district, rounded area, bedrooms |

The reference is a leave-one-out median of log price/sqm. It is the same
project when the project has 5 or more other rows, else the 15 nearest pinned
rows of the same type, else the same sub-district and type with 5 or more other
rows. Rows with no reference are kept.

Switches: `OPENPLOT_FIT_CLEAN_K` (unset means no cleaning) and
`OPENPLOT_FIT_CLEAN_DEDUPE` (`0` keeps reposts and held-out copies, the
"label-only" variant). Model settings are the December ones
(`models_2026-12/tuned_params.json`).

### Validation sweep

Source: `models_cleaning/sweep.json` and `models_cleaning/sweep_label.json`.
Validation MdAPE in %, click view.

| variant | k | fit rows | overall | condo | townhouse | land | house |
|---|---|---:|---:|---:|---:|---:|---:|
| no cleaning | – | 182,686 | 12.879 | 10.87 | 15.75 | 30.29 | 18.90 |
| with dedupe | 2.5 | 123,465 | 14.143 | 11.94 | 17.31 | 32.56 | 20.15 |
| with dedupe | 3.5 | 128,126 | 13.890 | 11.74 | 17.20 | 30.40 | 20.46 |
| with dedupe | 5 | 130,846 | 13.857 | 11.74 | 16.86 | 30.23 | 19.99 |
| label-only | 2.5 | 165,700 | 12.872 | 10.91 | 16.35 | 31.06 | 18.92 |
| label-only | 3.5 | 172,736 | 12.893 | 10.87 | 16.40 | 29.90 | 19.29 |
| label-only | 5 | 176,543 | 12.932 | 10.79 | 16.11 | 32.14 | 18.95 |

The dedupe variant drops 24,201 same-site reposts and 23,458 held-out copies at
every k. It is worse overall at every k, and worse for condo, townhouse and
house at every k (land is mixed: 32.56, 30.40 and 30.23 against 30.29). A
possible explanation, not tested: copies of the same unit are the strongest
comparable the model has, and re-listed units also have them at serve time.

Label-only at k=2.5 drops 165 `price_x10`, 1,702 `area_unit_x4` and 15,119
`outlier` rows. It had the lowest validation MdAPE, by 0.007 points, which is
within noise. It was still taken to the test set, because the rule agreed
before the runs was "lowest validation MdAPE".

### Locked-test comparison

Same October test rows as the December comparison. A = `models_baseline_oct`,
B = `models_cleaning` (label-only, k=2.5). Source:
`models_cleaning/compare_vs_oct.json`.

| Slice | Rows | MdAPE A | MdAPE B | Within_10Pct A | Within_10Pct B |
|---|---:|---:|---:|---:|---:|
| Overall | 14,075 | 12.05 | 12.17 | 42.7 | 42.7 |
| Condo (คอนโด) | 9,474 | 10.11 | 10.12 | 49.5 | 49.5 |
| Townhouse (ทาวน์เฮ้าส์) | 1,580 | 17.03 | 16.66 | 30.8 | 31.4 |
| Land (ที่ดิน) | 470 | 34.37 | 30.80 | 16.6 | 20.4 |
| House (บ้านเดี่ยว) | 2,551 | 18.47 | 18.86 | 29.6 | 28.9 |

Against the December model (`models_cleaning/compare_vs_dec.json`, 14,910
shared rows): overall 12.27 for December against 12.38 cleaned. Condo is 10.37
against 10.20, townhouse 16.10 against 16.61, land 31.23 against 30.80, and house
18.28 against 18.91.

### Verdict

The target was overall MdAPE below 12.05% with condo no worse than 10.11%. It
was **missed**: overall MdAPE is 12.17% and condo is 10.12%. Land and townhouse
improved over the October baseline and house got worse, but these are small
samples (470 land and 1,580 townhouse rows) and within noise. Cleaning the labels
does not move the error. This is consistent with the remaining error being the
asking-price noise between listings of the same unit (see "Accuracy target")
rather than typos. The test fold had
already been read in the December experiment, so even these figures are
slightly optimistic.

### How to reproduce

From `ml/`:

```
run_clean_sweep.cmd
run_clean_sweep_label.cmd
run_clean_final.cmd 2.5 label
python compare_runs.py models_baseline_oct/test_preds.csv.gz models_cleaning/test_preds.csv.gz --lock models_2026-12/fold_lock_oct.csv.gz
python compare_runs.py models_2026-12/test_preds.csv.gz models_cleaning/test_preds.csv.gz --lock models_2026-12/fold_lock_oct.csv.gz
```

`compare_runs.py` writes `compare.json` next to the second file. After each
command it was renamed by hand to `compare_vs_oct.json` and `compare_vs_dec.json`.

## Fit-label denoising (not served)

A follow-up to the cleaning experiment above. Copies of one unit were kept
instead of dropped. The price used for training was replaced by the price of
the unit's copy cluster. The served model is unchanged and nothing is deployed.
Results are in `models_denoise/`.

### What was done

`fit_clean.unit_clusters` groups fit rows from any site by type, district,
rounded area and bedrooms. Inside a group the prices are walked in ascending
order, and a row joins the open cluster while its price is within `price_tol`
of the cluster's first price and the project keys do not contradict.
`fit_clean.apply_denoise` then rewrites the price of fit rows only:

- `median`: the cluster's median price;
- `latest`: the price of the latest posting, so an October-to-December price
  cut wins.

Single rows keep their price. No row is dropped. Validation, calibration and
test prices stay the raw asking price. The switch is `OPENPLOT_FIT_DENOISE`
(`<how>:<tol>`, for example `median:0.05`). Model settings are the December ones.

### Validation sweep

Source: `models_denoise/sweep_denoise.json`. Validation MdAPE in %, click view,
182,686 fit rows in every run. The no-cleaning row is from
`models_cleaning/sweep.json` (same code path and settings; ensemble weights
are re-picked on validation in every run).

| variant | rows in copy clusters | clusters | median absolute price change | overall | condo | townhouse | land | house |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| no denoising | – | – | – | **12.879** | 10.87 | 15.75 | 30.29 | 18.90 |
| median, 5% | 62,832 | 25,597 | 1.00% | 12.949 | 10.99 | 15.84 | 29.70 | 19.07 |
| median, 10% | 78,615 | 30,236 | 1.55% | 12.967 | 10.94 | 15.88 | 30.16 | 18.91 |
| median, 20% | 91,009 | 32,920 | 2.17% | 13.013 | 10.99 | 16.66 | 29.75 | 18.98 |
| latest, 10% | 78,615 | 30,236 | 0.89% | 12.976 | 10.94 | 16.13 | 30.56 | 18.94 |

### Verdict

No variant beat the no-denoising baseline on validation. Overall MdAPE rose as
the clusters got wider (12.949, 12.967, 13.013). Following the rule agreed
before the run, the test set was **not** scored and no final model was trained.

Copies of one unit were already close in price: the median absolute change to
a clustered row's price was 0.9 to 2.2%. Averaging them therefore removes little
noise. A possible explanation for the small loss, not tested, is that the
models already average copies through the project and nearest-neighbour
comparables, and the smoothing removes real differences between similar units
(floor, view, condition) that the comparables were using.

### How to reproduce

From `ml/`: `run_denoise_sweep.cmd`. The final launcher
`run_denoise_final.cmd <how> <tol>` exists but was not run.

## Road access features (not served)

Road facts at every map pin, from OpenStreetMap. Road data © OpenStreetMap
contributors, ODbL (Geofabrik Thailand extract of 2026-12-13). The served model
is unchanged and nothing is deployed. Results are in `models_roads/`.

### What was done

`build_roads.py` keeps drivable `highway` ways inside lat 13.40–14.40 and lon
100.00–101.10. Each way is resampled every 25 m along its length and saved to
`Data/osm/roads_bkk.npz` (358,643 ways, 3,487,969 points; git-ignored). The
classes are motorway 6, trunk 5, primary 4, secondary 3, tertiary 2,
unclassified or residential 1, and living street 0; links take their parent's
class. `roads.py` adds six features per pin; a row without a pin gets -1:

| feature | meaning |
|---|---|
| `road_major_m` | metres to the nearest motorway, trunk or primary road (capped at 20 km) |
| `road_secondary_m` | metres to the nearest road of class secondary or above |
| `road_tertiary_m` | metres to the nearest road of class tertiary or above |
| `road_any_m` | metres to the nearest drivable road |
| `road_any_class` | class of that nearest road |
| `road_km_500m` | km of road within 500 m (how built-up the area is) |

The switch is `OPENPLOT_ROADS` (path to the index). Unset leaves the features as
before. Model settings are the December ones.

### Validation

Source: `models_roads/sweep_roads.json`; the baseline row is the no-cleaning run
in `models_cleaning/sweep.json`. Validation MdAPE in %.

| run | overall | condo | townhouse | land | house |
|---|---:|---:|---:|---:|---:|
| no roads | 12.879 | 10.87 | 15.75 | 30.29 | 18.90 |
| with roads | 12.880 | 10.83 | 15.91 | 29.18 | 18.69 |

The go rule agreed before the run was: overall better, or land better with
overall no worse than +0.05 points. Land improved by 1.1 points and overall
moved by +0.001, so the final model was trained and the test set was scored once.

### Locked-test comparison

A = `models_baseline_oct` (October data, served-equivalent), B = `models_roads`.
Source: `models_roads/compare_vs_oct.json`.

| Slice | Rows | MdAPE A | MdAPE B | Within_10Pct A | Within_10Pct B |
|---|---:|---:|---:|---:|---:|
| Overall | 14,075 | 12.05 | 12.04 | 42.7 | 42.9 |
| Condo (คอนโด) | 9,474 | 10.11 | 10.20 | 49.5 | 49.2 |
| Townhouse (ทาวน์เฮ้าส์) | 1,580 | 17.03 | 16.04 | 30.8 | 32.5 |
| Land (ที่ดิน) | 470 | 34.37 | 30.30 | 16.6 | 18.5 |
| House (บ้านเดี่ยว) | 2,551 | 18.47 | 18.14 | 29.6 | 30.2 |

Against the December model, which has the same data and settings and only lacks
the road features (`models_roads/compare_vs_dec.json`, 14,910 shared rows): overall
12.27 against 12.18, condo 10.37 against 10.29, townhouse 16.10 against 16.10,
land 31.23 against 30.30, and house 18.28 against 18.40.

### Verdict

The target was overall MdAPE below 12.05% with condo no worse than 10.11%. Overall
is 12.04%, which is below the target but only by noise. Condo is 10.20%, so the
target is **missed** on condo.

Most of the gap to the October baseline comes from the December model, which has
new data and new tuning, not from the roads. On the same 14,075 locked rows
(`models_2026-12/compare.json` and the table above), the result is:

| type | October | December | December + roads |
|---|---:|---:|---:|
| condo | 10.11 | 10.32 | 10.20 |
| townhouse | 17.03 | 16.03 | 16.04 |
| land | 34.37 | 31.23 | 30.30 |

So the December model already loses 0.21 points on condo, and the roads recover
about 0.12 of it. The roads' own gain on land is about 0.9 points, not the 4.1 in
the table above. On the 14,910-row comparison against December, the roads help
overall (12.27 to 12.18) and land (31.23 to 30.30). Condo is about flat (10.37 to
10.29), townhouse is unchanged, and house is slightly worse (18.28 to 18.40). Land
and townhouse are small samples (470 and 1,580 rows). The test fold had been read
in earlier experiments, so all these figures are slightly optimistic.

A possible next step is to keep the October model for condos and use this model
for the other types. It was chosen after looking at test figures, so it would have
to be measured on a fresh scrape before it is trusted.

Serving is not wired. `api.py` would need `OPENPLOT_ROADS` set and the index file
shipped with the bundle. Without them, a roads bundle fails with a `KeyError` on
the missing columns. The reverse is also a hazard: do not set `OPENPLOT_ROADS` when serving a bundle
trained without roads, because it changes `FEATURES` at import.

Known gaps: the `add_features` call site of the road features has no end-to-end
test (a typo there would crash the first sweep stage), and `run_roads_sweep.cmd`
does not blank `OPENPLOT_FIT_DENOISE` (harmless, the sweep passes no denoise).

### How to reproduce

From `ml/`:

```
pip install osmium==4.4.0
python build_roads.py
run_roads_sweep.cmd
run_roads_final.cmd
python compare_runs.py models_baseline_oct/test_preds.csv.gz models_roads/test_preds.csv.gz --lock models_2026-12/fold_lock_oct.csv.gz
python compare_runs.py models_2026-12/test_preds.csv.gz models_roads/test_preds.csv.gz --lock models_2026-12/fold_lock_oct.csv.gz
```

`compare_runs.py` writes `compare.json` next to the second file. After each command
it was renamed by hand to `compare_vs_oct.json` and `compare_vs_dec.json`.

## Fresh-scrape check and stale listings (not served)

### Fresh scrape, 2026-12-15

`score_fresh.py` (launcher `run_score_fresh.cmd <folder> <date>`) scores served bundles on
listing ids that appear in neither the October nor the December data. A scrape of the top
pages of every job (`Data/scrape_2026-12-15`, 74k listings) gave only 1,258 unseen ids.
After cleaning, 553 of them have a pin. MdAPE on the click view, with 95% bootstrap intervals:

| subset | October | December | roads | hybrid (condo from October, rest from roads) |
|---|---|---|---|---|
| all 553 | 14.57 [12.87-16.50] | 13.71 [12.41-15.44] | 13.87 [12.32-15.29] | 13.87 [12.14-15.46] |
| 235 that are not reposts of older units | 19.54 [17.92-22.56] | 18.87 [16.43-21.22] | 18.26 [16.25-20.97] | 18.62 [16.25-20.81] |

The hybrid beats October by 0.70 points, with a paired interval of -0.18 to +1.96.
No difference between the models is significant at this sample size. The second row matters
more. On units the models have never seen in any form, the error is about 18-19%. The
roughly 12% on the locked test is helped by reposts of training units. Results:
`models_fresh/fresh_score.json`.

### Stale listings

An error breakdown of the roads model's test predictions (`models_roads/error_analysis.json`)
found baania rows much worse than the other sites (condo 15.0% against 10.0% on
ddproperty, with a median bias of -7%). Same-unit groups across sites show baania prices in
line with the others (median ratio 0.96-1.06). What differs is age. 93% of baania rows, and
about half of dotproperty rows, were created more than a year before their scrape. The two
other sites date a listing by its last bump (ddproperty) or not at all (hipflat). On the
locked test, rows created more than a year earlier score 17.54% against 12.03% for the rest.

Two switches were tried on validation, both with the road features (reference: roads, 12.88).

| variant | switch | fit rows | val MdAPE | condo | townhouse | land | house |
|---|---|---|---|---|---|---|---|
| roads (reference) | none | 182,686 | 12.88 | 10.83 | 15.91 | 29.18 | 18.69 |
| drop fit rows older than 365 days | `OPENPLOT_STALE_DROP=365` | 72,810 | 13.58 | 11.25 | 17.69 | 29.98 | 19.79 |
| drop fit rows older than 730 days | `OPENPLOT_STALE_DROP=730` | 83,995 | 13.41 | 11.17 | 16.59 | 28.30 | 20.33 |
| listing age and source as features, served as a fresh ddproperty listing | `OPENPLOT_STALE_FEATURE=1` | 182,686 | 12.93 | 10.91 | 16.14 | 31.08 | 18.70 |

None beat the reference, so the test was not scored. Dropping the old rows removes 55-60% of
the fit rows, and the lost volume costs more than their noise. The feature variant is within
0.05 points overall but worse for condos. Judged on the full validation fold, which still
contains old listings, pricing everything as fresh cannot win. Serving the feature variant
would also need `api.py` to add `listing_age_d` and `source` to the request frame and to read
categories from the bundle.

From `ml/`: `run_stale_sweep.cmd`, then `run_stale_final.cmd drop <days>` or
`run_stale_final.cmd feature` (outputs `models_stale_drop/` or `models_stale_feature/`).
