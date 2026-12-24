"""
Train CatBoost, LightGBM and XGBoost on the scraped listings and blend them.

Protocol, chosen so the reported numbers mean something (prepare_data.assign_folds):
  fit    every year before 2569 plus 60% of 2569
  weight 10% of 2569          (validation - picks the ensemble weights)
  cal    10% of 2569          (calibration - never trained on; calibrate.py sets the price range)
  score  20% of 2569          (test - touched only once, at the end)

The target is log price per sqm (see prepare_data.log_ppsqm) and the loss is
absolute error, not squared. Squared error fits the conditional mean, which the
few enormous appraisals drag upward; MAPE and MdAPE are median-shaped measures
and absolute error is their match. All reported metrics are computed back on
baht.
"""

from __future__ import annotations

import inspect
import json
import os
import sys
import time
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from catboost import CatBoostRegressor
from lightgbm import LGBMRegressor
from xgboost import XGBRegressor

from sklearn.neighbors import BallTree

from prepare_data import (
    CATEGORICAL, FEATURES, FOLD_FRACTIONS, FOLD_SEED, STALE_FEATURE, TARGET, TEST_YEARS, UNKNOWN,
    add_features, build_reference, form_view,
    build_training_frame, clean, load_raw, log_ppsqm, split, to_price,
)
from estate import ESTATE_TYPES, estate_premium
from fit_clean import HOW_OPTIONS, apply_denoise, fit_keep_mask
from progress import Progress, model_callbacks

STEPS = [
    "load + clean", "build fit frame", "build val/test views", "train CatBoost",
    "train LightGBM", "train XGBoost", "pick weights", "score test",
    "refit serve: build frame", "refit serve: train CatBoost",
    "refit serve: train LightGBM", "refit serve: train XGBoost", "write bundle",
]

OUT = Path(os.environ.get("OPENPLOT_MODELS_DIR") or Path(__file__).parent / "models")

SEED = 42

# Chosen on validation 2026-12-02: per-type sample weighting power 0 (none) won.
# Powers 0.3 and 0.5 were rejected per type, so the served models are unweighted.
TYPE_WEIGHT_POWER: float = 0.0


def as_categorical(df: pd.DataFrame, categories: dict | None = None) -> pd.DataFrame:
    """LightGBM and XGBoost need pandas `category` dtype, with the SAME category
    list at train and predict time or the codes silently mean different things."""
    out = df.copy()
    for c in CATEGORICAL:
        if categories is None:
            out[c] = out[c].astype("category")
        else:
            out[c] = pd.Categorical(out[c], categories=categories[c])
    return out


def metrics(y_true: np.ndarray, y_pred: np.ndarray) -> dict:
    err = y_pred - y_true
    ape = np.abs(err) / y_true * 100
    return {
        "RMSE": float(np.sqrt(np.mean(err**2))),
        "MAE": float(np.mean(np.abs(err))),
        "R2": float(1 - np.sum(err**2) / np.sum((y_true - y_true.mean()) ** 2)),
        "MAPE": float(np.mean(ape)),
        "MdAPE": float(np.median(ape)),
        "Within_10Pct": float(np.mean(ape <= 10) * 100),
        "Within_20Pct": float(np.mean(ape <= 20) * 100),
    }


def _accepts(model, key: str) -> bool:
    """A key is valid if it is a current parameter or an explicit constructor
    argument. CatBoost only reports parameters that were set, so the signature
    is checked too; LightGBM takes **kwargs, so its unknown keys stay rejected."""
    return key in model.get_params() or key in inspect.signature(type(model).__init__).parameters


def build_models(iterations: int = 2000, overrides: dict[str, dict] | None = None) -> dict:
    """The three ensemble members. `overrides` maps a model name to constructor
    kwargs that replace its defaults; models not named keep their defaults."""
    models = _default_models(iterations)
    for name, kw in (overrides or {}).items():
        if name not in models:
            raise ValueError(f"unknown model {name!r} in overrides (expected one of {', '.join(models)})")
        for key in kw:
            if not _accepts(models[name], key):
                raise ValueError(f"{name}: unknown parameter {key!r}")
        models[name].set_params(**kw)
    return models


def _default_models(iterations: int) -> dict:
    return {
        "CatBoost": CatBoostRegressor(
            iterations=iterations, learning_rate=0.04, depth=10, l2_leaf_reg=3.0,
            loss_function="MAE", random_seed=SEED, verbose=False,
            cat_features=CATEGORICAL,
        ),
        "LightGBM": LGBMRegressor(
            n_estimators=iterations, learning_rate=0.04, num_leaves=127,
            min_child_samples=30, subsample=0.9, colsample_bytree=0.9,
            objective="regression_l1", random_state=SEED, verbose=-1,
        ),
        "XGBoost": XGBRegressor(
            n_estimators=iterations, learning_rate=0.04, max_depth=10,
            subsample=0.9, colsample_bytree=0.9, min_child_weight=5,
            objective="reg:absoluteerror", random_state=SEED,
            enable_categorical=True, tree_method="hist",
        ),
    }


def type_weights(types: pd.Series, power: float) -> np.ndarray | None:
    """Per-row sample weights that lift rare property types.

    Each row gets (n_largest_type / n_its_type) ** power, normalised to mean 1,
    so a type with 1/9 of the largest type's rows weighs 9**power times as much.
    Returns None when power is 0, meaning no weighting."""
    if power == 0:
        return None
    counts = types.map(types.value_counts()).to_numpy(dtype=float)
    w = (types.value_counts().max() / counts) ** power
    return w / w.mean()


def recency_weights(snapshot: pd.Series, factor: float) -> np.ndarray | None:
    """Per-row weights that lift the newest scrape snapshot.

    Rows from the newest snapshot (ISO dates sort lexically) get `factor`, the
    rest get 1, normalised to mean 1. Returns None when factor is 1 or only one
    snapshot is present, meaning no weighting."""
    if factor == 1:
        return None
    snaps = snapshot.to_numpy()
    if len(set(snaps)) < 2:
        return None
    w = np.where(snaps == snaps.max(), factor, 1.0).astype(float)
    return w / w.mean()


def _grid_search(val_pred: dict[str, np.ndarray], y_val: np.ndarray, metric: str,
                 min_weight: float) -> tuple[tuple, float, tuple, float]:
    """Walk the 0.05 weight grid. Returns (constrained best, its score,
    unconstrained best, its score). Ties keep the first in grid order."""
    maximise = metric == "R2"
    sign = 1.0 if maximise else -1.0
    best, best_score = None, -np.inf
    unconstrained, unconstrained_score = None, -np.inf
    grid = np.arange(0, 1.01, 0.05)
    for wc in grid:
        for wl in grid:
            wx = 1 - wc - wl
            if wx < -1e-9:
                continue
            wx = max(wx, 0.0)
            blend = wc * val_pred["CatBoost"] + wl * val_pred["LightGBM"] + wx * val_pred["XGBoost"]
            score = sign * metrics(y_val, blend)[metric]
            if score > unconstrained_score:
                unconstrained_score, unconstrained = score, (wc, wl, wx)
            if min(wc, wl, wx) < min_weight - 1e-9:
                continue
            if score > best_score:
                best_score = score
                best = (float(round(wc, 2)), float(round(wl, 2)), float(round(wx, 2)))
    return best, sign * best_score, unconstrained, sign * unconstrained_score


def pick_weights(val_pred: dict[str, np.ndarray], y_val: np.ndarray, metric: str = "R2",
                 min_weight: float = 0.10) -> tuple[dict[str, float], float]:
    """Blend weights for CatBoost/LightGBM/XGBoost, chosen on validation only.

    metric "R2" is maximised; "MdAPE" (same definition as metrics()) is minimised.
    Every model keeps at least min_weight. Returns (weights, score of the pick)."""
    best, best_score, _, _ = _grid_search(val_pred, y_val, metric, min_weight)
    return {"CatBoost": best[0], "LightGBM": best[1], "XGBoost": best[2]}, best_score


def sample_weights(frame: pd.DataFrame, recent: float | None = None) -> np.ndarray | None:
    """Type weighting times recency weighting; None when neither is active.
    `recent` overrides OPENPLOT_RECENT_WEIGHT when given."""
    tw = type_weights(frame["collateral_type"], TYPE_WEIGHT_POWER)
    if recent is None:
        recent = float(os.environ.get("OPENPLOT_RECENT_WEIGHT", "1"))
    rw = recency_weights(frame["snapshot"], recent)
    if tw is None and rw is None:
        return None
    return (1.0 if tw is None else tw) * (1.0 if rw is None else rw)


def fit_all(models: dict, X_raw: pd.DataFrame, X_cat: pd.DataFrame,
            y: np.ndarray, progress: Progress | None = None, prefix: str = "",
            sample_weight: np.ndarray | None = None) -> dict:
    timings = {}
    for name, model in models.items():
        if progress is not None:
            progress.start(f"{prefix}train {name}")
        t = time.time()
        params = model.get_params()
        total = params.get("iterations") or params.get("n_estimators") or 1
        kw = model_callbacks(progress, name, total)
        if name == "CatBoost":
            model.fit(X_raw, y, sample_weight=sample_weight, **kw)
        elif name == "LightGBM":
            model.fit(X_cat, y, sample_weight=sample_weight,
                      categorical_feature=CATEGORICAL, **kw)
        else:
            if kw:
                model.set_params(**kw)
            model.fit(X_cat, y, sample_weight=sample_weight)
            if kw:
                model.set_params(callbacks=None)
        timings[name] = time.time() - t
        if progress is not None:
            progress.done()
        print(f"{name} trained in {timings[name]:.1f}s", flush=True)
    return timings


def predict_prices(models: dict, X_raw: pd.DataFrame, X_cat: pd.DataFrame,
                   area: np.ndarray) -> dict:
    return {n: to_price(m.predict(X_raw if n == "CatBoost" else X_cat), area)
            for n, m in models.items()}


# Building-age buckets (years) for the depreciation curve.
AGE_BUCKETS = [(0, 2), (3, 5), (6, 10), (11, 15), (16, 20), (21, 30), (31, 80)]


def depreciation_curve(frame: pd.DataFrame) -> list[dict]:
    """How much a building's age takes off its price, measured, not assumed.

    Each listing with a known completion year is compared with its own
    sub-district's going rate (sd_ppsqm, built from other rows), so location is
    held fixed; the median gap per age bucket, relative to a new building, is
    the depreciation factor.
    """
    known = frame[frame["building_age"] != UNKNOWN]
    gap = log_ppsqm(known) - known["sd_ppsqm"].to_numpy(dtype=float)
    age = known["building_age"].to_numpy(dtype=float)
    rows = []
    for lo, hi in AGE_BUCKETS:
        mask = (age >= lo) & (age <= hi)
        if mask.sum() >= 30:
            rows.append({"age_lo": lo, "age_hi": hi, "n": int(mask.sum()),
                         "gap": float(np.median(gap[mask]))})
    base = rows[0]["gap"] if rows else 0.0
    for r in rows:
        r["factor"] = round(float(np.exp(r.pop("gap") - base)), 4)
    return rows


def map_points(df: pd.DataFrame) -> pd.DataFrame:
    """Every pinned listing, for the map's radius summaries."""
    pinned = df.dropna(subset=["latitude", "longitude"])
    return pd.DataFrame({
        "lat": pinned["latitude"].to_numpy(dtype=float),
        "lng": pinned["longitude"].to_numpy(dtype=float),
        "type": pinned["collateral_type"].to_numpy(),
        "price": pinned[TARGET].to_numpy(dtype=float),
        "area": pinned["area_sqm"].to_numpy(dtype=float),
        "age": pinned["building_age"].to_numpy(dtype=float),
        "province": pinned["province"].to_numpy(),
        "district": pinned["district"].to_numpy(),
        "sub_district": pinned["sub_district"].to_numpy(),
    })


def estate_view_scores(models: dict, weights: dict, rows: pd.DataFrame, ref: dict,
                       categories: dict) -> dict:
    """Houses whose listing says in or out of an estate, priced from a map
    click with and without the user telling the form which it is."""
    known = rows[rows["collateral_type"].isin(ESTATE_TYPES) & rows["estate"].notna()
                 & rows["latitude"].notna()]
    scores = {}
    for name, frame in [("click", form_view(known)),
                        ("click_estate", form_view(known).assign(estate=known["estate"]))]:
        f = add_features(frame, ref)
        x = f[FEATURES]
        p = predict_prices(models, x, as_categorical(x, categories), f["area_sqm"].to_numpy(dtype=float))
        ens = sum(weights[n] * v for n, v in p.items())
        scores[name] = {"rows": len(f), **metrics(f[TARGET].to_numpy(dtype=float), ens)}
    return scores


def serve_rows(train: pd.DataFrame) -> pd.DataFrame:
    """The rows the served model is fitted and referenced on: every training row
    except the calibration fold, which is kept back to set the price range."""
    return train[train.fold != "cal"]


def app_views(rows: pd.DataFrame, ref: dict) -> dict[str, pd.DataFrame]:
    """The same held-out rows described three ways:
      click     what the app sends after a map click: pin, type, size, place -
                no project, rooms or age (the project is snapped from the pin)
      dropdown  sub-district from the list, no pin
      listing   every fact the listing itself states
    "click" is scored only on rows that really have a pin; a click always has one."""
    pinned = rows["latitude"].notna()
    return {
        "click": add_features(form_view(rows[pinned]), ref),
        "dropdown": add_features(form_view(rows).assign(latitude=np.nan, longitude=np.nan), ref),
        "listing": add_features(rows, ref),
    }


# Weights are picked, and the headline "test" figures reported, on this view.
PRIMARY_VIEW = "click"


def fit_clean_k(environ=None) -> float | None:
    """OPENPLOT_FIT_CLEAN_K: the fit-only cleaning threshold, or None (no cleaning).
    Unset or empty means off; anything that is not a number > 0 is an error."""
    env = os.environ if environ is None else environ
    raw = (env.get("OPENPLOT_FIT_CLEAN_K") or "").strip()
    if not raw:
        return None
    try:
        k = float(raw)
    except ValueError:
        k = float("nan")
    if not k > 0:
        raise ValueError(f"OPENPLOT_FIT_CLEAN_K must be a number > 0, got {raw!r}")
    return k


def fit_clean_dedupe(environ=None) -> bool:
    """OPENPLOT_FIT_CLEAN_DEDUPE: True (default) also drops same-site reposts and
    held-out copies; "0" keeps them (label-only). Unset or empty means True."""
    env = os.environ if environ is None else environ
    raw = (env.get("OPENPLOT_FIT_CLEAN_DEDUPE") or "").strip()
    if raw in ("", "1"):
        return True
    if raw == "0":
        return False
    raise ValueError(f"OPENPLOT_FIT_CLEAN_DEDUPE must be 0 or 1, got {raw!r}")


def fit_denoise(environ=None) -> tuple[str, float] | None:
    """OPENPLOT_FIT_DENOISE: "<how>:<tol>" (e.g. median:0.10) for fit-label denoising, or None.
    Unset or empty means off; a bad how, a non-number tol or tol <= 0 is an error."""
    env = os.environ if environ is None else environ
    raw = (env.get("OPENPLOT_FIT_DENOISE") or "").strip()
    if not raw:
        return None
    how, _, tol_raw = raw.partition(":")
    if how not in HOW_OPTIONS:
        raise ValueError(f"OPENPLOT_FIT_DENOISE how must be one of {HOW_OPTIONS}, got {raw!r}")
    try:
        tol = float(tol_raw)
    except ValueError:
        tol = float("nan")
    if not tol > 0:
        raise ValueError(f"OPENPLOT_FIT_DENOISE tol must be a number > 0, got {raw!r}")
    return how, tol


def fit_stale_drop(environ=None) -> int | None:
    """OPENPLOT_STALE_DROP: drop fit rows listed more than this many days before their scrape.
    Unset or empty means off; anything that is not a whole number > 0 is an error."""
    env = os.environ if environ is None else environ
    raw = (env.get("OPENPLOT_STALE_DROP") or "").strip()
    if not raw:
        return None
    try:
        days = int(raw)
    except ValueError:
        days = 0
    if days <= 0:
        raise ValueError(f"OPENPLOT_STALE_DROP must be a whole number of days > 0, got {raw!r}")
    return days


def apply_stale_drop(train_all: pd.DataFrame, days: int) -> tuple[pd.DataFrame, dict]:
    """Drop fit rows whose listing is older than `days` at scrape time. Rows with no age
    (NaN) are kept; val, cal and test rows are never touched."""
    stale = (train_all["fold"] == "fit") & (train_all["listing_age_d"] > days)
    dropped = train_all[stale]
    report = {
        "days": days,
        "dropped": int(len(dropped)),
        "dropped_by_source": {str(s): int(n) for s, n in dropped["source"].value_counts().items()},
        "fit_rows_left": int(((train_all["fold"] == "fit") & ~stale).sum()),
    }
    return train_all[~stale], report


def apply_fit_clean(train_all: pd.DataFrame, test: pd.DataFrame,
                    clean_k: float | None, clean_dedupe: bool = True) -> tuple[pd.DataFrame, dict | None]:
    """Drop the flagged fit rows from train_all. None leaves train_all untouched."""
    if clean_k is None:
        return train_all, None
    keep, report = fit_keep_mask(train_all, test, clean_k, dedupe=clean_dedupe)
    return train_all[keep], report


def build_frames(df: pd.DataFrame, with_test: bool = True,
                 progress: Progress | None = None, clean_k: float | None = None,
                 clean_dedupe: bool = True,
                 denoise: tuple[str, float] | None = None,
                 stale_days: int | None = None) -> dict:
    """Split the cleaned listings and build the fit, validation and (optionally)
    test frames. The shared path for main() and tune_experiment.

    With with_test=False the test view is never built; the test rows are still
    split out but nothing downstream sees them. `progress`, when given, reports
    the two STEPS entries "build fit frame" and "build val/test views".
    `denoise` = (how, price_tol) rewrites fit labels after fit-only cleaning; None leaves them.
    `stale_days` drops fit rows listed more than that many days before their scrape."""
    train_all, test = split(df)
    train_all, fit_clean_report = apply_fit_clean(train_all, test, clean_k, clean_dedupe)
    denoise_report = None
    if denoise is not None:
        train_all, denoise_report = apply_denoise(train_all, denoise[0], denoise[1])
    stale_report = None
    if stale_days is not None:
        train_all, stale_report = apply_stale_drop(train_all, stale_days)
    # Comparables for a fit row come from the years before it; for validation
    # and test they come from every year the model was allowed to see. That is
    # what serving does, so it is what the score has to be measured under.
    if progress is not None:
        progress.start("build fit frame")
    fit_rows = train_all[train_all.fold == "fit"]
    fit_frame = build_training_frame(fit_rows, click_rows=True)
    fit_ref = build_reference(fit_rows)
    if progress is not None:
        progress.done()

    if progress is not None:
        progress.start("build val/test views")
    out = {
        "train_all": train_all,
        "fit_frame": fit_frame,
        "fit_ref": fit_ref,
        "val_frame": app_views(train_all[train_all.fold == "val"], fit_ref)[PRIMARY_VIEW],
        "fit_clean": fit_clean_report,
        "denoise": denoise_report,
        "stale": stale_report,
    }
    if with_test:
        out["test"] = test
        out["test_views"] = app_views(test, fit_ref)
    if progress is not None:
        progress.done()
    return out


def run_settings(environ=None) -> dict:
    """Run-time settings for main(). OPENPLOT_PARAMS (JSON path) supplies defaults
    for recent_weight, weight_metric and overrides; an explicitly set
    OPENPLOT_RECENT_WEIGHT / OPENPLOT_WEIGHT_METRIC wins over the file."""
    env = os.environ if environ is None else environ
    params: dict = {}
    if env.get("OPENPLOT_PARAMS"):
        params = json.loads(Path(env["OPENPLOT_PARAMS"]).read_text(encoding="utf-8"))
    raw_recent = env.get("OPENPLOT_RECENT_WEIGHT") or params.get("recent_weight", 1.0)
    try:
        recent = float(raw_recent)
    except (TypeError, ValueError):
        recent = float("nan")
    if not recent > 0:
        raise ValueError(f"recent weight must be a number > 0, got {raw_recent!r}")
    metric = env.get("OPENPLOT_WEIGHT_METRIC") or params.get("weight_metric", "R2")
    if metric not in ("R2", "MdAPE"):
        raise ValueError(f'OPENPLOT_WEIGHT_METRIC must be "R2" or "MdAPE", got {metric!r}')
    return {"recent_weight": recent, "weight_metric": metric,
            "overrides": params.get("overrides") or {}}


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    OUT.mkdir(parents=True, exist_ok=True)
    progress = Progress(STEPS)

    settings = run_settings()
    metric = settings["weight_metric"]
    overrides = settings["overrides"]
    # Validates the overrides before any data is loaded or fitted.
    models = build_models(overrides=overrides)
    if overrides or settings["recent_weight"] != 1.0 or metric != "R2":
        print(f"tuned settings: recent_weight {settings['recent_weight']:g}, "
              f"weight_metric {metric}, overrides for {', '.join(overrides) or 'none'}")

    progress.start("load + clean")
    df, report = clean(load_raw())
    progress.done()

    clean_k = fit_clean_k()
    denoise = fit_denoise()
    stale_days = fit_stale_drop()
    frames = build_frames(df, progress=progress, clean_k=clean_k,
                          clean_dedupe=fit_clean_dedupe(), denoise=denoise,
                          stale_days=stale_days)
    fit_clean_report = frames["fit_clean"]
    if fit_clean_report is not None:
        print(f"fit-only cleaning k={clean_k:g}: {fit_clean_report}")
    denoise_report = frames["denoise"]
    if denoise_report is not None:
        print(f"fit-label denoising {denoise[0]}:{denoise[1]}: {denoise_report}")
    stale_report = frames["stale"]
    if stale_report is not None:
        print(f"stale drop over {stale_days} days: {stale_report}")
    train_all, test = frames["train_all"], frames["test"]
    fit_frame, fit_ref, val_frame = frames["fit_frame"], frames["fit_ref"], frames["val_frame"]
    test_views = frames["test_views"]
    test_frame = test_views[PRIMARY_VIEW]

    print(f"fit {len(fit_frame):,} (with map-click copies) | val {len(val_frame):,} | test {len(test_frame):,}")
    print(f"exact comparable present: fit {(fit_frame.comp_n > 0).mean():.1%}  "
          f"val {(val_frame.comp_n > 0).mean():.1%}  "
          f"test {(test_frame.comp_n > 0).mean():.1%}\n")

    categories = {c: sorted(train_all[c].unique()) for c in CATEGORICAL}
    y_fit = log_ppsqm(fit_frame)

    X_fit_raw = fit_frame[FEATURES]
    X_val_raw = val_frame[FEATURES]
    X_test_raw = test_frame[FEATURES]
    X_fit_cat = as_categorical(X_fit_raw, categories)
    X_val_cat = as_categorical(X_val_raw, categories)
    X_test_cat = as_categorical(X_test_raw, categories)

    timings = fit_all(models, X_fit_raw, X_fit_cat, y_fit, progress=progress,
                       sample_weight=sample_weights(fit_frame, recent=settings["recent_weight"]))

    # --- ensemble weights, chosen on validation only -----------------------
    progress.start("pick weights")
    val_area = val_frame["area_sqm"].to_numpy(dtype=float)
    val_pred = predict_prices(models, X_val_raw, X_val_cat, val_area)
    y_val = val_frame[TARGET].to_numpy(dtype=float)

    # Every model must carry at least MIN_WEIGHT. Left unconstrained the search
    # zeroes members out entirely; a three-model ensemble where one model is
    # switched off is not a three-model ensemble, and the accuracy it buys is
    # within noise (printed below as the cost).
    MIN_WEIGHT = 0.10
    weights, best_score = pick_weights(val_pred, y_val, metric=metric, min_weight=MIN_WEIGHT)
    _, _, unc, unc_score = _grid_search(val_pred, y_val, metric, MIN_WEIGHT)
    print(f"\nensemble weights (from validation {metric}, min {MIN_WEIGHT:.0%} each): {weights}")
    print(f"  val {metric} constrained   {best_score:.4f}")
    print(f"  val {metric} unconstrained {unc_score:.4f}  "
          f"(weights {tuple(round(float(w), 2) for w in unc)})")
    cost = (unc_score - best_score) if metric == "R2" else (best_score - unc_score)
    print(f"  cost of keeping all three: {cost:+.4f}")
    progress.done()

    # --- final scoring on the untouched test years -------------------------
    progress.start("score test")
    y_test = test_frame[TARGET].to_numpy(dtype=float)
    test_area = test_frame["area_sqm"].to_numpy(dtype=float)
    test_pred = predict_prices(models, X_test_raw, X_test_cat, test_area)
    ens_test = sum(weights[n] * p for n, p in test_pred.items())

    # Keyed predictions for compare_runs. The key comes from the original test
    # rows, not test_frame: form_view blanks bedrooms, which exact_key needs.
    # add_features keeps the index and split resets it, so reindex lines up.
    from fold_lock import exact_key  # lazy: fold_lock imports prepare_data
    preds = pd.DataFrame({
        "exact": exact_key(test).reindex(test_frame.index).to_numpy(),
        "collateral_type": test_frame["collateral_type"].to_numpy(),
        "actual": y_test,
        "ensemble": ens_test,
        **{n: p for n, p in test_pred.items()},
        # Taken from the raw test rows, not test_frame: form_view overwrites both when
        # STALE_FEATURE is on.
        "source": test.loc[test_frame.index, "source"].to_numpy(),
        "listing_age_d": test.loc[test_frame.index, "listing_age_d"].to_numpy(dtype=float),
    })
    preds.to_csv(OUT / "test_preds.csv.gz", index=False, compression="gzip")

    results = {n: {"test": metrics(y_test, p), "weight": weights[n],
                   "train_seconds": round(timings[n], 1)} for n, p in test_pred.items()}
    results["Ensemble"] = {"test": metrics(y_test, ens_test), "weight": 1.0}

    view_scores = {}
    for vname, vf in test_views.items():
        vx = vf[FEATURES]
        vp = predict_prices(models, vx, as_categorical(vx, categories), vf["area_sqm"].to_numpy(dtype=float))
        ens = sum(weights[n] * p for n, p in vp.items())
        view_scores[vname] = {"rows": len(vf), **metrics(vf[TARGET].to_numpy(dtype=float), ens)}
    print(f"\ntest R2 by input view (ensemble; headline = {PRIMARY_VIEW}):")
    for vname, m in view_scores.items():
        print(f"  {vname:<9} n={m['rows']:>6,}  R2 {m['R2']:.4f}  MdAPE {m['MdAPE']:.2f}%  ±20% {m['Within_20Pct']:.1f}%")

    estate_scores = estate_view_scores(models, weights, test, fit_ref, categories)
    print("\nhouses with a stated estate status, map click without / with it:")
    for vname, m in estate_scores.items():
        print(f"  {vname:<13} n={m['rows']:>6,}  R2 {m['R2']:.4f}  MdAPE {m['MdAPE']:.2f}%  ±20% {m['Within_20Pct']:.1f}%")

    print("\n" + "=" * 78)
    print(f"{'model':<12}{'MAPE':>9}{'MdAPE':>9}{'R2':>9}{'MAE':>14}{'±10%':>9}{'±20%':>9}")
    print("-" * 78)
    for n in ["CatBoost", "LightGBM", "XGBoost", "Ensemble"]:
        m = results[n]["test"]
        print(f"{n:<12}{m['MAPE']:>8.2f}%{m['MdAPE']:>8.2f}%{m['R2']:>9.4f}"
              f"{m['MAE']:>14,.0f}{m['Within_10Pct']:>8.1f}%{m['Within_20Pct']:>8.1f}%")
    print("=" * 78)
    progress.done()

    # --- refit on every training year for the artifact we actually serve ---
    print("\nrefitting on fit + validation rows (cal and test held out)...", flush=True)
    progress.start("refit serve: build frame")
    served = serve_rows(train_all)
    serve_frame = build_training_frame(served, click_rows=True)
    serve_ref = build_reference(served)
    y_all = log_ppsqm(serve_frame)
    X_all_raw = serve_frame[FEATURES]
    X_all_cat = as_categorical(X_all_raw, categories)
    progress.done()
    serve_models = build_models(overrides=overrides)
    fit_all(serve_models, X_all_raw, X_all_cat, y_all, progress=progress,
            prefix="refit serve: ",
            sample_weight=sample_weights(serve_frame, recent=settings["recent_weight"]))

    progress.start("write bundle")
    importance = dict(zip(FEATURES, serve_models["CatBoost"].get_feature_importance()))
    total = sum(importance.values()) or 1.0
    importance = {k: round(v / total, 4) for k, v in sorted(
        importance.items(), key=lambda kv: -kv[1])}

    depreciation = depreciation_curve(serve_frame)
    print("\ndepreciation (price vs a new building, same sub-district):")
    for r in depreciation:
        print(f"  {r['age_lo']:>2}-{r['age_hi']:<2} yrs  x{r['factor']:.3f}  (n={r['n']:,})")
    points = map_points(df)
    project_names = (df.dropna(subset=["project_key", "project_name"])
                     .groupby("project_key")["project_name"].first().to_dict())
    premium = estate_premium(df, TARGET)
    print("\nestate premium (in vs unnamed / in vs stated outside):")
    for ctype, r in premium.items():
        fmt = lambda x: "n/a" if x is None else f"{x['pct']:+.1f}% [{x['lo']:+.1f}..{x['hi']:+.1f}]"
        print(f"  {ctype:<12} {fmt(r['vs_unnamed'])}  /  {fmt(r['vs_out'])}  (in {r['n_in']:,}, out {r['n_out']:,})")

    joblib.dump({
        "models": serve_models,
        "depreciation": depreciation,
        "points": points,
        "locator": BallTree(np.radians(points[["lat", "lng"]].to_numpy()), metric="haversine"),
        # Display name per project key, for telling the user which building a click snapped to.
        "project_names": project_names,
        "weights": weights,
        "features": FEATURES,
        "categorical": CATEGORICAL,
        "categories": categories,
        "reference": serve_ref,
        "log_target": "log_ppsqm",
        "type_weight_power": TYPE_WEIGHT_POWER,
    }, OUT / "ensemble.joblib", compress=3)

    metrics_doc = {
        "fit_clean": fit_clean_report,
        "protocol": {
            "fit_years": sorted(int(y) for y in fit_frame.year.unique()),
            "validation": f"{FOLD_FRACTIONS['val']:.0%} of {TEST_YEARS} rows, seed {FOLD_SEED}",
            "test": f"{FOLD_FRACTIONS['test']:.0%} of {TEST_YEARS} rows, seed {FOLD_SEED}",
            "test_years": sorted(int(y) for y in test.year.unique()),
            "served_model_fit_years": sorted(int(y) for y in served.year.unique()),
            "calibration": f"{FOLD_FRACTIONS['cal']:.0%} of {TEST_YEARS} rows, seed {FOLD_SEED}, never trained on; sets the price range",
        },
        "rows": {"fit": int((train_all.fold == "fit").sum()), "validation": len(val_frame), "calibration": int((train_all.fold == "cal").sum()), "test": len(test_frame)},
        "views": view_scores,
        "estate_views": estate_scores,
        "estate_premium": premium,
        "primary_view": PRIMARY_VIEW,
        "cleaning": report,
        "features": FEATURES,
        "feature_importance": importance,
        "results": results,
    }
    if denoise_report is not None:
        metrics_doc["denoise"] = denoise_report
    if stale_days is not None:
        metrics_doc["stale_drop"] = stale_report
    if STALE_FEATURE:
        metrics_doc["stale_feature"] = True
    (OUT / "metrics.json").write_text(json.dumps(metrics_doc, indent=2, ensure_ascii=False),
                                      encoding="utf-8")

    print(f"\nsaved {OUT/'ensemble.joblib'}")
    print(f"saved {OUT/'metrics.json'}")
    print("\nfeature importance (CatBoost):")
    for k, v in importance.items():
        print(f"  {k:20s} {v:6.1%}")
    progress.done()


if __name__ == "__main__":
    main()
