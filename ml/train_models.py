"""
Train CatBoost, LightGBM and XGBoost on the scraped listings and blend them.

Protocol, chosen so the reported numbers mean something (prepare_data.assign_folds):
  fit    every year before 2569 plus 70% of 2569
  weight 10% of 2569          (validation - picks the ensemble weights)
  score  20% of 2569          (test - touched only once, at the end)

The target is log price per sqm (see prepare_data.log_ppsqm) and the loss is
absolute error, not squared. Squared error fits the conditional mean, which the
few enormous appraisals drag upward; MAPE and MdAPE are median-shaped measures
and absolute error is their match. All reported metrics are computed back on
baht.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import asdict, replace
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from catboost import CatBoostRegressor
from lightgbm import LGBMRegressor
from xgboost import XGBRegressor

from sklearn.neighbors import BallTree

from prepare_data import (
    CATEGORICAL, FOLD_FRACTIONS, FOLD_SEED, TARGET, TEST_YEARS, UNKNOWN,
    add_features, build_reference, form_view,
    build_training_frame, log_ppsqm, to_price,
)
from estate import ESTATE_TYPES, estate_premium
from progress import Progress, model_callbacks
from stacking import blend_prices, fit_stacker

STEPS = [
    "load + clean", "noise filter", "build fit frame", "build val views",
    "train CatBoost", "train LightGBM", "train XGBoost",
    "pick weights", "fit stacker", "build test views", "score test",
    "refit serve: build frame", "refit serve: train CatBoost",
    "refit serve: train LightGBM", "refit serve: train XGBoost", "write bundle",
]

OUT = Path(__file__).parent / "models"
OUT.mkdir(exist_ok=True)

SEED = 42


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


def build_models() -> dict:
    return {
        "CatBoost": CatBoostRegressor(
            iterations=2000, learning_rate=0.04, depth=10, l2_leaf_reg=3.0,
            loss_function="MAE", random_seed=SEED, verbose=False,
            cat_features=CATEGORICAL,
        ),
        "LightGBM": LGBMRegressor(
            n_estimators=2000, learning_rate=0.04, num_leaves=127,
            min_child_samples=30, subsample=0.9, colsample_bytree=0.9,
            objective="regression_l1", random_state=SEED, verbose=-1,
        ),
        "XGBoost": XGBRegressor(
            n_estimators=2000, learning_rate=0.04, max_depth=10,
            subsample=0.9, colsample_bytree=0.9, min_child_weight=5,
            objective="reg:absoluteerror", random_state=SEED,
            enable_categorical=True, tree_method="hist",
        ),
    }


def fit_all(models: dict, X_raw: pd.DataFrame, X_cat: pd.DataFrame,
            y: np.ndarray, progress: Progress | None = None, prefix: str = "") -> dict:
    timings = {}
    for name, model in models.items():
        if progress is not None:
            progress.start(f"{prefix}train {name}")
        t = time.time()
        params = model.get_params()
        total = params.get("iterations") or params.get("n_estimators") or 1
        kw = model_callbacks(progress, name, total)
        if name == "CatBoost":
            model.fit(X_raw, y, **kw)
        elif name == "LightGBM":
            model.fit(X_cat, y, categorical_feature=CATEGORICAL, **kw)
        else:
            if kw:
                model.set_params(**kw)
            model.fit(X_cat, y)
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
                       categories: dict, features: list[str], stacker: dict | None = None) -> dict:
    """Houses whose listing says in or out of an estate, priced from a map
    click with and without the user telling the form which it is."""
    known = rows[rows["collateral_type"].isin(ESTATE_TYPES) & rows["estate"].notna()
                 & rows["latitude"].notna()]
    scores = {}
    for name, frame in [("click", form_view(known)),
                        ("click_estate", form_view(known).assign(estate=known["estate"]))]:
        f = add_features(frame, ref)
        x = f[features]
        area = f["area_sqm"].to_numpy(dtype=float)
        p = predict_prices(models, x, as_categorical(x, categories), area)
        ens = blend_prices(p, area, f["collateral_type"].to_numpy(), weights, stacker)
        scores[name] = {"rows": len(f), **metrics(f[TARGET].to_numpy(dtype=float), ens)}
    return scores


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


def main(config_name: str | None = None, quick: bool = False,
         out_dir: Path | None = None) -> None:
    """Train one config, score the held-out test years once, then refit on every
    training year and write the bundle the API serves.

    config_name defaults to evaluate.BEST. evaluate imports this module, so it is
    imported here, not at the top of the file.
    """
    import evaluate
    from evaluate import noise_drop

    sys.stdout.reconfigure(encoding="utf-8")
    config = evaluate.CONFIGS[config_name or evaluate.BEST]
    if quick:
        config = replace(config, quick=True)
    out = Path(out_dir) if out_dir is not None else OUT
    out.mkdir(parents=True, exist_ok=True)
    progress = Progress(STEPS)

    # --- fit-only models, exactly as evaluate.run builds them ---------------
    df, report, train_all, test = evaluate.load_split(progress)
    prep = evaluate.prepare(config, progress, train_all=train_all)
    features, categories = prep["features"], prep["categories"]
    fit_frame, fit_ref = prep["fit_frame"], build_reference(prep["fit_rows"])
    val_frame = prep["val_views"][PRIMARY_VIEW]
    print(f"config {config.name}{' (quick)' if config.quick else ''}: {len(features)} features")
    print(f"fit {len(fit_frame):,} | val {len(val_frame):,}")

    y_fit = log_ppsqm(fit_frame)
    X_fit_raw = fit_frame[features]
    models = evaluate.make_models(config.quick, config.params)
    timings = fit_all(models, X_fit_raw, as_categorical(X_fit_raw, categories), y_fit,
                      progress=progress)

    # --- blend weights (and stacker) from validation click rows only --------
    progress.start("pick weights")
    val_area = val_frame["area_sqm"].to_numpy(dtype=float)
    val_types = val_frame["collateral_type"].to_numpy()
    y_val = val_frame[TARGET].to_numpy(dtype=float)
    X_val_raw = val_frame[features]
    val_pred = predict_prices(models, X_val_raw, as_categorical(X_val_raw, categories), val_area)
    weights = evaluate.pick_weights(val_pred, y_val)
    print(f"\nensemble weights (from validation, min 10% each): {weights}")
    print(f"  val R2 weighted blend {metrics(y_val, blend_prices(val_pred, val_area, val_types, weights))['R2']:.4f}")
    progress.done()

    stacker = None
    if config.stacking:
        progress.start("fit stacker")
        val_log = {n: np.log(p / val_area) for n, p in val_pred.items()}
        stacker = fit_stacker(val_log, log_ppsqm(val_frame), val_types)
        print(f"stacker fit on {len(val_frame):,} validation click rows "
              f"({len(stacker['by_type'])} types with their own weights)")
        progress.done()

    # --- test views: the single test opening --------------------------------
    progress.start("build test views")
    test_views = app_views(test, fit_ref)
    test_frame = test_views[PRIMARY_VIEW]
    progress.done()
    print(f"test {len(test_frame):,}")
    print(f"exact comparable present: fit {(fit_frame.comp_n > 0).mean():.1%}  "
          f"val {(val_frame.comp_n > 0).mean():.1%}  "
          f"test {(test_frame.comp_n > 0).mean():.1%}\n")

    def served_blend(frame):
        x = frame[features]
        area = frame["area_sqm"].to_numpy(dtype=float)
        per = predict_prices(models, x, as_categorical(x, categories), area)
        return per, blend_prices(per, area, frame["collateral_type"].to_numpy(), weights, stacker)

    progress.start("score test")
    y_test = test_frame[TARGET].to_numpy(dtype=float)
    test_pred, ens_test = served_blend(test_frame)
    results = {n: {"test": metrics(y_test, p), "weight": weights[n],
                   "train_seconds": round(timings[n], 1)} for n, p in test_pred.items()}
    results["Ensemble"] = {"test": metrics(y_test, ens_test), "weight": 1.0}

    view_scores = {}
    for vname, vf in test_views.items():
        _, ens = served_blend(vf)
        view_scores[vname] = {"rows": len(vf), **metrics(vf[TARGET].to_numpy(dtype=float), ens)}
    print(f"\ntest R2 by input view (ensemble; headline = {PRIMARY_VIEW}):")
    for vname, m in view_scores.items():
        print(f"  {vname:<9} n={m['rows']:>6,}  R2 {m['R2']:.4f}  MdAPE {m['MdAPE']:.2f}%  ±20% {m['Within_20Pct']:.1f}%")

    estate_scores = estate_view_scores(models, weights, test, fit_ref, categories, features, stacker)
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
    print("\nrefitting on fit + validation rows for serving...", flush=True)
    progress.start("refit serve: build frame")
    serve_rows = train_all[~noise_drop(train_all, config)]
    serve_frame = build_training_frame(serve_rows)
    serve_ref = build_reference(serve_rows)
    y_all = log_ppsqm(serve_frame)
    X_all_raw = serve_frame[features]
    X_all_cat = as_categorical(X_all_raw, categories)
    progress.done()
    serve_models = evaluate.make_models(config.quick, config.params)
    fit_all(serve_models, X_all_raw, X_all_cat, y_all, progress=progress,
            prefix="refit serve: ")

    progress.start("write bundle")
    importance = dict(zip(features, serve_models["CatBoost"].get_feature_importance()))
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
        "stacker": stacker,
        "features": features,
        "config": asdict(config),
        "categorical": CATEGORICAL,
        "categories": categories,
        "reference": serve_ref,
        "log_target": "log_ppsqm",
    }, out / "ensemble.joblib", compress=3)

    (out / "metrics.json").write_text(json.dumps({
        "config": asdict(config),
        "protocol": {
            "fit_years": sorted(int(y) for y in fit_frame.year.unique()),
            "validation": f"{FOLD_FRACTIONS['val']:.0%} of {TEST_YEARS} rows, seed {FOLD_SEED}",
            "test": f"{FOLD_FRACTIONS['test']:.0%} of {TEST_YEARS} rows, seed {FOLD_SEED}",
            "test_years": sorted(int(y) for y in test.year.unique()),
            "served_model_fit_years": sorted(int(y) for y in train_all.year.unique()),
        },
        "rows": {"fit": len(fit_frame), "validation": len(val_frame), "test": len(test_frame)},
        "views": view_scores,
        "estate_views": estate_scores,
        "estate_premium": premium,
        "primary_view": PRIMARY_VIEW,
        "cleaning": report,
        "features": features,
        "feature_importance": importance,
        "results": results,
    }, indent=2, ensure_ascii=False), encoding="utf-8")

    print(f"\nsaved {out/'ensemble.joblib'}")
    print(f"saved {out/'metrics.json'}")
    print("\nfeature importance (CatBoost):")
    for k, v in importance.items():
        print(f"  {k:20s} {v:6.1%}")
    progress.done()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Train the served ensemble.")
    parser.add_argument("config", nargs="?", default=None,
                        help="config name from evaluate.CONFIGS (default: evaluate.BEST)")
    parser.add_argument("--quick", action="store_true", help="200 trees per model (smoke test only)")
    parser.add_argument("--out", metavar="DIR", help="write ensemble.joblib and metrics.json here (default models/)")
    args = parser.parse_args()
    main(args.config, quick=args.quick, out_dir=Path(args.out) if args.out else None)
