"""
Thesis experiment: CatBoost, XGBoost and LightGBM, alone and in every
combination (7 non-empty subsets), combined three ways:
  mean      simple average of member prices (baht)
  weighted  inverse-validation-error weighted average (weights from val MdAPE)
  stacking  Wolpert (1992) stacking: LinearRegression(positive=True) on
            out-of-fold log price-per-sqm predictions
plus a hedonic multiple-linear-regression baseline (Ridge, one-hot categoricals).

Scores use exactly the data, folds and test rows of ml/train_models.py (fit /
validation / test split from prepare_data.split, seed 42), so the numbers are
comparable with the served model. The served model (CatBoost + LightGBM +
XGBoost, models/ensemble.joblib, metrics.json) is NOT changed by this script.
Opening the test fold here is an additional look at the test set; the
significance tests are reported against the best single model on that same
fold, so treat them as descriptive, not as a fresh held-out result.

Outputs: models/combo_metrics.json and models/combo_test_preds.csv.gz
(with --quick: models/combo_metrics.quick.json only).

Full run takes about 40 minutes. --quick (200 iterations, 20,000 fit rows)
is for smoke tests only.
"""

from __future__ import annotations

import argparse
import io
import itertools
import json
import sys
import time
from datetime import date
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from scipy.stats import wilcoxon
from sklearn.compose import ColumnTransformer
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LinearRegression, Ridge
from sklearn.model_selection import KFold
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

from prepare_data import (
    CATEGORICAL, FEATURES, TARGET, build_reference, build_training_frame,
    clean, load_raw, log_ppsqm, split, to_price,
)
from progress import Progress
from train_models import (
    PRIMARY_VIEW, SEED, app_views, as_categorical, build_models, fit_all, metrics,
)

OUT = Path(__file__).parent / "models"
OUT.mkdir(exist_ok=True)

BASE = ["CatBoost", "XGBoost", "LightGBM"]
ABBR = {"CatBoost": "CB", "XGBoost": "XGB", "LightGBM": "LGBM"}
# Which input each base model reads: CatBoost takes the raw frame with string
# categoricals (as train_models.fit_all does), the boosters the category frame.
INPUT_KEY = {"CatBoost": "raw", "XGBoost": "cat", "LightGBM": "cat"}
VIEWS = ("click", "dropdown", "listing")
BOOT_N = 1000
QUICK_ROWS = 20_000
QUICK_ITERATIONS = 200
FULL_ITERATIONS = 2000

STEPS = [
    "load + clean", "build fit frame", "build val/test views",
    "train CatBoost", "train XGBoost", "train LightGBM",
    "out-of-fold predictions", "fit MLR baseline", "score combinations",
    "significance", "write outputs",
]


# --------------------------------------------------------------------------
# inputs and models
# --------------------------------------------------------------------------
def prep_inputs(X_raw: pd.DataFrame, categories: dict) -> dict:
    return {"raw": X_raw, "cat": as_categorical(X_raw, categories)}


def build_base_models(iterations: int = FULL_ITERATIONS) -> dict:
    """CatBoost, XGBoost and LightGBM exactly as train_models.build_models configures them."""
    models = build_models(iterations)
    return {n: models[n] for n in BASE}


def fit_model(name: str, model, inp: dict, y: np.ndarray):
    if name == "LightGBM":
        model.fit(inp["cat"], y, categorical_feature=CATEGORICAL)
    else:
        model.fit(inp[INPUT_KEY[name]], y)
    return model


def build_mlr() -> object:
    numeric = [c for c in FEATURES if c not in CATEGORICAL]
    pre = ColumnTransformer([
        ("cat", OneHotEncoder(handle_unknown="ignore", min_frequency=20), CATEGORICAL),
        ("num", make_pipeline(SimpleImputer(strategy="constant", fill_value=-1.0),
                              StandardScaler()), numeric),
    ])
    return make_pipeline(pre, Ridge(alpha=1.0))


# --------------------------------------------------------------------------
# combinations
# --------------------------------------------------------------------------
def combo_list() -> list[tuple[str, list[str]]]:
    """The seven non-empty subsets of the base models, smallest first."""
    out = []
    for size in (1, 2, 3):
        for members in itertools.combinations(BASE, size):
            out.append(("+".join(ABBR[m] for m in members), list(members)))
    return out


def inverse_error_weights(errors: dict) -> dict:
    inv = {m: 1.0 / e for m, e in errors.items()}
    total = sum(inv.values())
    return {m: v / total for m, v in inv.items()}


def fit_stacker(X: np.ndarray, y: np.ndarray) -> LinearRegression:
    """Non-negative meta-learner: a member can only add to the blend or be ignored."""
    return LinearRegression(positive=True).fit(X, y)


def blend(method: str, members: list[str], log_preds: dict, area: np.ndarray,
          weights: dict | None = None, stacker: LinearRegression | None = None) -> np.ndarray:
    """Baht predictions for one combination. log_preds holds log price per sqm."""
    if method == "single" or method == "ridge":
        return to_price(log_preds[members[0]], area)
    if method == "mean":
        return np.mean([to_price(log_preds[m], area) for m in members], axis=0)
    if method == "weighted":
        return sum(weights[m] * to_price(log_preds[m], area) for m in members)
    if method == "stacking":
        X = np.column_stack([log_preds[m] for m in members])
        return to_price(stacker.predict(X), area)
    raise ValueError(f"unknown method {method!r}")


# --------------------------------------------------------------------------
# scoring helpers
# --------------------------------------------------------------------------
def by_type(types: np.ndarray, y: np.ndarray, pred: np.ndarray) -> dict:
    out = {}
    for t in sorted(pd.unique(types)):
        m = types == t
        mm = metrics(y[m], pred[m])
        out[str(t)] = {"n": int(m.sum()), "MdAPE": mm["MdAPE"],
                       "Within_10Pct": mm["Within_10Pct"], "Within_20Pct": mm["Within_20Pct"]}
    return out


def paired_significance(ape: np.ndarray, ref: np.ndarray, n_boot: int = BOOT_N) -> dict:
    """Wilcoxon signed-rank on paired absolute % errors, and a paired bootstrap of
    the MdAPE difference (candidate minus reference; negative means the candidate is better)."""
    try:
        stat, p = wilcoxon(ape, ref)
        stat, p = float(stat), float(p)
    except ValueError:  # every paired difference is zero
        stat, p = None, None
    rng = np.random.default_rng(SEED)
    n = len(ape)
    diffs = np.empty(n_boot)
    for b in range(n_boot):
        idx = rng.integers(0, n, n)
        diffs[b] = np.median(ape[idx]) - np.median(ref[idx])
    return {"wilcoxon_stat": stat, "wilcoxon_p": p,
            "mdape_diff_mean": float(diffs.mean()),
            "mdape_diff_ci95": [float(np.percentile(diffs, 2.5)), float(np.percentile(diffs, 97.5))]}


def subsample(df: pd.DataFrame, n: int) -> pd.DataFrame:
    return df.sample(n=min(n, len(df)), random_state=SEED).reset_index(drop=True)


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------
def parse_args(argv=None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    p.add_argument("--iterations", type=int, default=FULL_ITERATIONS)
    p.add_argument("--folds", type=int, default=5)
    p.add_argument("--quick", action="store_true",
                   help="smoke test: 200 iterations, 20,000 fit rows; writes combo_metrics.quick.json")
    return p.parse_args(argv)


def main(argv=None) -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    args = parse_args(argv)
    iterations = QUICK_ITERATIONS if args.quick else args.iterations
    K = args.folds
    progress = Progress(STEPS)
    t_start = time.time()

    # --- data, identical to train_models.main ------------------------------
    progress.start("load + clean")
    df, _ = clean(load_raw())
    train_all, test = split(df)
    progress.done()

    progress.start("build fit frame")
    fit_rows = train_all[train_all.fold == "fit"]
    fit_frame = build_training_frame(fit_rows)
    fit_ref = build_reference(fit_rows)
    n_full_fit = len(fit_frame)
    if args.quick:
        fit_frame = subsample(fit_frame, QUICK_ROWS)
    progress.done()

    progress.start("build val/test views")
    val_frame = app_views(train_all[train_all.fold == "val"], fit_ref)[PRIMARY_VIEW]
    test_views = app_views(test, fit_ref)
    progress.done()

    categories = {c: sorted(train_all[c].unique()) for c in CATEGORICAL}
    splits = {"val": val_frame, **{v: test_views[v] for v in VIEWS}}
    areas = {s: f["area_sqm"].to_numpy(dtype=float) for s, f in splits.items()}
    truth = {s: f[TARGET].to_numpy(dtype=float) for s, f in splits.items()}
    inputs = {s: prep_inputs(f[FEATURES], categories) for s, f in splits.items()}
    fit_in = prep_inputs(fit_frame[FEATURES], categories)
    y_fit = log_ppsqm(fit_frame)
    print(f"fit {len(fit_frame):,} | val {len(val_frame):,} | test click {len(test_views['click']):,}"
          f"{'  (quick: fit subsampled from ' + format(n_full_fit, ',') + ')' if args.quick else ''}\n")

    # --- 1. full-fit base models -------------------------------------------
    full = build_base_models(iterations)
    predict_s, size_mb = {}, {}
    train_s = fit_all(full, fit_in["raw"], fit_in["cat"], y_fit, progress=progress)

    # --- 2. out-of-fold predictions for stacking ---------------------------
    oof = {n: np.zeros(len(fit_frame)) for n in BASE}
    progress.start("out-of-fold predictions")
    for k, (tr, te) in enumerate(KFold(n_splits=K, shuffle=True, random_state=SEED).split(fit_frame)):
        f_tr = prep_inputs(fit_frame[FEATURES].iloc[tr], categories)
        f_te = prep_inputs(fit_frame[FEATURES].iloc[te], categories)
        # A fresh, unfitted model per fold. sklearn.clone is not used: it raises on CatBoostRegressor.
        fold_models = build_base_models(iterations)
        for name in BASE:
            m = fit_model(name, fold_models[name], f_tr, y_fit[tr])
            oof[name][te] = m.predict(f_te[INPUT_KEY[name]])
        progress.update((k + 1) / K)
    progress.done()

    # --- 3. predictions, timing, size --------------------------------------
    log_pred = {s: {} for s in splits}
    for name in BASE:
        for s in splits:
            if s == "click":
                t = time.perf_counter()
                p = full[name].predict(inputs[s][INPUT_KEY[name]])
                predict_s[name] = time.perf_counter() - t
            else:
                p = full[name].predict(inputs[s][INPUT_KEY[name]])
            log_pred[s][name] = np.asarray(p, dtype=float)
        buf = io.BytesIO()
        joblib.dump(full[name], buf, compress=3)
        size_mb[name] = buf.getbuffer().nbytes / 1e6

    progress.start("fit MLR baseline")
    mlr = build_mlr().fit(fit_frame[FEATURES], y_fit)
    for s in splits:
        log_pred[s]["MLR"] = np.asarray(mlr.predict(splits[s][FEATURES]), dtype=float)
    progress.done()

    # --- 4. combinations ----------------------------------------------------
    progress.start("score combinations")
    val_mdape = {m: metrics(truth["val"], to_price(log_pred["val"][m], areas["val"]))["MdAPE"]
                 for m in BASE}
    results, click_preds = [], {}
    plan = []
    for name, members in combo_list():
        methods = ["single"] if len(members) == 1 else ["mean", "weighted", "stacking"]
        for method in methods:
            plan.append((name, members, method))
    plan.append(("MLR", ["MLR"], "ridge"))

    for name, members, method in plan:
        weights = stacker = None
        extra = {}
        if method == "weighted":
            weights = inverse_error_weights({m: val_mdape[m] for m in members})
            extra["weights"] = {m: float(w) for m, w in weights.items()}
        if method == "stacking":
            stacker = fit_stacker(np.column_stack([oof[m] for m in members]), y_fit)
            extra["coef"] = {m: float(c) for m, c in zip(members, stacker.coef_)}
            extra["intercept"] = float(stacker.intercept_)
        pred = {s: blend(method, members, log_pred[s], areas[s], weights, stacker) for s in splits}
        label = f"{name}|{method}"
        click_preds[label] = pred["click"]
        results.append({
            "combo": name, "members": members, "method": method, **extra,
            "val_click": metrics(truth["val"], pred["val"]),
            "test": {v: metrics(truth[v], pred[v]) for v in VIEWS},
            "test_click_by_type": by_type(test_views["click"]["collateral_type"].to_numpy(),
                                          truth["click"], pred["click"]),
            "_label": label,
        })
    progress.done()

    singles = [r for r in results if r["method"] in ("single",) and r["combo"] in ABBR.values()]
    ref_row = min(singles, key=lambda r: r["test"]["click"]["MdAPE"])
    ref_label = ref_row["_label"]
    ref_ape = np.abs(click_preds[ref_label] - truth["click"]) / truth["click"] * 100

    # --- 5. significance vs best single ------------------------------------
    progress.start("significance")
    for r in results:
        if r["_label"] == ref_label:
            r["significance"] = None
            continue
        ape = np.abs(click_preds[r["_label"]] - truth["click"]) / truth["click"] * 100
        r["significance"] = {"vs": ref_row["combo"], **paired_significance(ape, ref_ape)}
    progress.done()

    # --- 6. write outputs ---------------------------------------------------
    progress.start("write outputs")
    for r in results:
        r.pop("_label")
    out = {
        "protocol": {
            "date": date.today().isoformat(),
            "rows": {"fit": len(fit_frame), "fit_before_quick_subsample": n_full_fit,
                     "validation": len(val_frame),
                     **{f"test_{v}": len(test_views[v]) for v in VIEWS}},
            "folds": K,
            "iterations": iterations,
            "quick": args.quick,
            "seed": SEED,
            "primary_view": PRIMARY_VIEW,
            "base_models": BASE,
            "bootstrap_resamples": BOOT_N,
            "runtime_seconds": round(time.time() - t_start, 1),
        },
        "base_models": {n: {"train_s": round(train_s[n], 2), "predict_s": round(predict_s[n], 4),
                            "size_mb": round(size_mb[n], 3)} for n in BASE},
        "best_single": {"combo": ref_row["combo"],
                        "test_click_MdAPE": ref_row["test"]["click"]["MdAPE"]},
        "results": results,
    }
    OUT.mkdir(exist_ok=True)
    name_json = "combo_metrics.quick.json" if args.quick else "combo_metrics.json"
    (OUT / name_json).write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
    if not args.quick:
        csv = pd.DataFrame({"collateral_type": test_views["click"]["collateral_type"].to_numpy(),
                            "area_sqm": areas["click"], "actual": truth["click"]})
        for label, p in click_preds.items():
            csv[label] = p
        csv.to_csv(OUT / "combo_test_preds.csv.gz", index=False, compression="gzip", encoding="utf-8")
    progress.done()
    print(f"\nsaved {OUT / name_json}")

    # --- final table, sorted by test-click MdAPE ----------------------------
    print("\n" + "=" * 92)
    print(f"{'combo':<16}{'method':<11}{'R2':>9}{'MAPE':>10}{'MdAPE':>10}{'±10%':>9}{'±20%':>9}")
    print("-" * 92)
    for r in sorted(results, key=lambda r: r["test"]["click"]["MdAPE"]):
        m = r["test"]["click"]
        print(f"{r['combo']:<16}{r['method']:<11}{m['R2']:>9.4f}{m['MAPE']:>9.2f}%"
              f"{m['MdAPE']:>9.2f}%{m['Within_10Pct']:>8.1f}%{m['Within_20Pct']:>8.1f}%")
    print("=" * 92)
    print(f"total runtime {time.time() - t_start:,.0f}s")


if __name__ == "__main__":
    main()
