"""
Experiment: does one CatBoost+LightGBM+XGBoost ensemble PER PROPERTY TYPE beat the
single global ensemble that the app serves?

Types: collateral_type in คอนโด, บ้านเดี่ยว, ทาวน์เฮ้าส์, ที่ดิน.

Protocol (same as train_models.py, so the numbers are comparable):
  - same clean/split, same fit / validation / test rows, same FEATURES;
  - comparable features are built from ALL types, exactly as train_models does;
    only the rows each ensemble trains on are filtered per type;
  - the baseline arm is retrained here on all fit rows, because the served
    bundle (ensemble.joblib) is refit on fit + validation rows and so cannot be
    scored honestly on the test years;
  - ensemble weights are picked on validation (PRIMARY_VIEW) rows only, with the
    same >= 10% per-model constraint as train_models.main();
  - test rows are scored once per input view (click, dropdown, listing).

--types restricts which types train (smoke tests). The per-type arm then covers
only those types, and the "ALL" row is computed only over rows of the included
types for BOTH arms. The baseline is still trained on every fit row.

Outputs: models/experiment_per_type.json, or models/experiment_per_type_quick.json
with --quick. ensemble.joblib and metrics.json are never touched.

How to run (from the ml folder):
    .venv\\Scripts\\python experiment_per_type.py [--quick] [--types ที่ดิน ทาวน์เฮ้าส์]
Full run is roughly 30 minutes; --quick uses 200 trees per model.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime

import numpy as np

from prepare_data import (
    CATEGORICAL, FEATURES, TARGET, build_reference, build_training_frame,
    clean, load_raw, log_ppsqm, split,
)
from train_models import (
    OUT, PRIMARY_VIEW, app_views, as_categorical, build_models, fit_all,
    metrics, predict_prices,
)


def pick_weights(val_pred: dict, y_val: np.ndarray, min_weight: float = 0.10) -> dict:
    """Constrained grid search for blend weights, maximising validation R2 on baht.
    Every model keeps at least min_weight, as in train_models.main()."""
    grid = np.arange(0, 1.01, 0.05)
    best, best_r2 = None, -np.inf
    for wc in grid:
        for wl in grid:
            wx = 1 - wc - wl
            if wx < -1e-9:
                continue
            wx = max(wx, 0.0)
            if min(wc, wl, wx) < min_weight - 1e-9:
                continue
            blend = wc * val_pred["CatBoost"] + wl * val_pred["LightGBM"] + wx * val_pred["XGBoost"]
            r2 = metrics(y_val, blend)["R2"]
            if r2 > best_r2:
                best_r2, best = r2, (wc, wl, wx)
    if best is None:
        raise ValueError(f"no weight split satisfies min_weight={min_weight}")
    return {"CatBoost": float(round(best[0], 2)),
            "LightGBM": float(round(best[1], 2)),
            "XGBoost": float(round(best[2], 2))}


def make_models(quick: bool) -> dict:
    models = build_models()
    if quick:
        models["CatBoost"].set_params(iterations=200)
        models["LightGBM"].set_params(n_estimators=200)
        models["XGBoost"].set_params(n_estimators=200)
    return models


def fit_arm(fit_frame, val_frame, views: dict, categories: dict, quick: bool) -> dict:
    """Train one fresh ensemble on fit_frame, pick weights on val_frame, and
    predict every frame in views. Returns weights, train seconds and predictions."""
    models = make_models(quick)
    X_fit = fit_frame[FEATURES]
    timings = fit_all(models, X_fit, as_categorical(X_fit, categories), log_ppsqm(fit_frame))

    X_val = val_frame[FEATURES]
    val_pred = predict_prices(models, X_val, as_categorical(X_val, categories),
                              val_frame["area_sqm"].to_numpy(dtype=float))
    weights = pick_weights(val_pred, val_frame[TARGET].to_numpy(dtype=float))

    preds = {}
    for name, frame in views.items():
        if frame.empty:
            preds[name] = np.empty(0)
            continue
        x = frame[FEATURES]
        p = predict_prices(models, x, as_categorical(x, categories),
                           frame["area_sqm"].to_numpy(dtype=float))
        preds[name] = sum(weights[n] * p[n] for n in weights)
    return {"weights": weights,
            "train_seconds": {n: round(t, 1) for n, t in timings.items()},
            "preds": preds}


def compare(y: np.ndarray, base: np.ndarray, pt: np.ndarray) -> dict:
    if len(y) == 0:
        return {"n": 0, "base": None, "per_type": None, "delta": None}
    b, p = metrics(y, base), metrics(y, pt)
    return {"n": int(len(y)), "base": b, "per_type": p,
            "delta": {k: p[k] - b[k] for k in ("MdAPE", "Within_20Pct", "R2")}}


def recommend(delta: dict | None) -> str:
    if delta is None:
        return "n/a (no rows)"
    if delta["MdAPE"] < 0 and delta["Within_20Pct"] > 0:
        return "per-type better"
    if delta["MdAPE"] > 0 and delta["Within_20Pct"] < 0:
        return "global better"
    return "mixed"


def print_view(name: str, scores: dict) -> None:
    print(f"\n[{name}]")
    print(f"{'type':<12}{'n':>7}{'base_MdAPE':>12}{'pt_MdAPE':>10}{'dMdAPE':>9}"
          f"{'base_±20':>10}{'pt_±20':>9}{'d±20':>8}{'base_R2':>9}{'pt_R2':>9}")
    print("-" * 94)
    for t, s in scores.items():
        if s["n"] == 0:
            print(f"{t:<12}{0:>7}  (no rows)")
            continue
        b, p, d = s["base"], s["per_type"], s["delta"]
        print(f"{t:<12}{s['n']:>7,}{b['MdAPE']:>11.2f}%{p['MdAPE']:>9.2f}%{d['MdAPE']:>+9.2f}"
              f"{b['Within_20Pct']:>9.1f}%{p['Within_20Pct']:>8.1f}%{d['Within_20Pct']:>+8.1f}"
              f"{b['R2']:>9.4f}{p['R2']:>9.4f}")


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--quick", action="store_true",
                        help="200 trees per model, for a smoke run")
    parser.add_argument("--types", nargs="+", default=None,
                        help="restrict the per-type arm to these collateral_type values")
    args = parser.parse_args()
    started = time.time()

    df, _ = clean(load_raw())
    train_all, test = split(df)

    fit_rows = train_all[train_all.fold == "fit"]
    fit_frame = build_training_frame(fit_rows)
    fit_ref = build_reference(fit_rows)
    val_views = app_views(train_all[train_all.fold == "val"], fit_ref)
    test_views = app_views(test, fit_ref)
    categories = {c: sorted(train_all[c].unique()) for c in CATEGORICAL}

    available = sorted(fit_frame.collateral_type.unique())
    if args.types:
        unknown = [t for t in args.types if t not in available]
        if unknown:
            raise SystemExit(f"unknown types {unknown}; available {available}")
        types = [t for t in available if t in args.types]
    else:
        types = available

    print(f"mode: {'quick' if args.quick else 'full'} | types: {types}")
    print(f"fit {len(fit_frame):,} | val {len(val_views[PRIMARY_VIEW]):,} "
          f"| test {len(test_views[PRIMARY_VIEW]):,}\n")

    # --- baseline: one global ensemble --------------------------------------
    print("== baseline (global) ==", flush=True)
    baseline = fit_arm(fit_frame, val_views[PRIMARY_VIEW], test_views, categories, args.quick)
    print(f"weights {baseline['weights']}")

    # --- per-type arm -------------------------------------------------------
    per_type = {}
    pt_preds = {v: np.full(len(f), np.nan) for v, f in test_views.items()}
    for t in types:
        print(f"\n== per-type: {t} ==", flush=True)
        fit_t = fit_frame[fit_frame.collateral_type == t]
        val_t = val_views[PRIMARY_VIEW][val_views[PRIMARY_VIEW].collateral_type == t]
        views_t = {v: f[f.collateral_type == t] for v, f in test_views.items()}
        res = fit_arm(fit_t, val_t, views_t, categories, args.quick)
        per_type[t] = {"weights": res["weights"], "train_seconds": res["train_seconds"],
                       "rows_fit": len(fit_t), "rows_val": len(val_t)}
        print(f"weights {res['weights']}")
        for v, f in test_views.items():
            pt_preds[v][(f.collateral_type == t).to_numpy()] = res["preds"][v]

    # --- scoring ------------------------------------------------------------
    scores = {}
    for v, f in test_views.items():
        y = f[TARGET].to_numpy(dtype=float)
        base = baseline["preds"][v]
        pt = pt_preds[v]
        scores[v] = {}
        for t in types:
            m = (f.collateral_type == t).to_numpy()
            scores[v][t] = compare(y[m], base[m], pt[m])
        incl = f.collateral_type.isin(types).to_numpy()
        scores[v]["ALL"] = compare(y[incl], base[incl], pt[incl])

    print("\n" + "=" * 94)
    print("scores by input view (per-type minus global in d-columns)")
    for v in test_views:
        print_view(v, scores[v])
    print("=" * 94)

    recommendations = {t: recommend(scores[PRIMARY_VIEW][t]["delta"]) for t in types}
    print(f"\nrecommendation per type (click view):")
    for t, r in recommendations.items():
        print(f"  {t:<12} {r}")

    # --- save ---------------------------------------------------------------
    out = {
        "quick": args.quick,
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "types": types,
        "primary_view": PRIMARY_VIEW,
        "rows": {"fit": len(fit_frame), "validation": len(val_views[PRIMARY_VIEW]),
                 "test": len(test_views[PRIMARY_VIEW])},
        "baseline": {"weights": baseline["weights"], "train_seconds": baseline["train_seconds"]},
        "per_type": per_type,
        "scores": scores,
        "recommendation": recommendations,
        "total_seconds": round(time.time() - started, 1),
    }
    path = OUT / ("experiment_per_type_quick.json" if args.quick else "experiment_per_type.json")
    path.write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nsaved {path}")


if __name__ == "__main__":
    main()
