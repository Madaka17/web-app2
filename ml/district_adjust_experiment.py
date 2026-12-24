"""Evaluation-only experiment: a post-hoc per-district multiplicative correction of the
served ensemble's price, fitted on the calibration fold ("cal") and scored once on the
test fold. No model is retrained.

The served model (models/ensemble.joblib) is refit on fit+val, so only "cal" and "test"
are out of sample for it. Factors are chosen by cross-fitting on "cal" only (the
shrinkage strength K is picked per view), then fitted on all of "cal" and applied to
"test". Conformal bounds for the adjusted prices are built from out-of-fold adjusted
predictions, so no row's bounds ever see a factor fitted on that row.

Writes only models/district_adjust_metrics.json and models/district_factors.json (or
the .quick.json names with --quick). These are candidates and are not wired into the
app. It never writes models/ensemble.joblib or models/metrics.json.

How to run (from the ml folder):
    .venv\\Scripts\\python district_adjust_experiment.py --quick
    .venv\\Scripts\\python district_adjust_experiment.py
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

import joblib
import numpy as np

from calibrate import MIN_ROWS as TYPE_MIN_ROWS, _masks, predict
from combo_experiment import paired_significance, subsample
from evaluation import conformal_ratio_bounds, coverage
from prepare_data import TARGET, clean, load_raw, split
from progress import Progress
from segment_experiment import district_bias, district_key
from train_models import app_views, metrics

BUNDLE = Path("models/ensemble.joblib")
MODELS_DIR = Path(__file__).parent / "models"
SEED = 42
N_FOLDS = 5
K_GRID = (0, 10, 30, 100, 300)
MIN_ROWS = 20  # district rows in cal needed before a factor is fitted
CLIP = (0.85, 1.15)
QUICK_ROWS = 3000
NOMINAL_PCT = 80.0

# Which app view each bundle calibration key is measured on (as in calibrate.VIEWS).
VIEW_KEY = {"click": "calibration", "dropdown": "calibration_dropdown"}
OUT_STEMS = ("district_adjust_metrics", "district_factors")
PROTECTED_FILES = frozenset({"ensemble.joblib", "metrics.json", "cv_metrics.json",
                             "experiments.jsonl"})


# --------------------------------------------------------------------------
# pure functions
# --------------------------------------------------------------------------
def fit_factors(log_ratio: np.ndarray, keys: list, k: float, min_rows: int,
                clip: tuple[float, float]) -> dict:
    """Per district: median log(actual/pred), shrunk by n/(n+k), exponentiated and clipped.
    Districts with fewer than min_rows rows, and rows with no key, get no entry."""
    log_ratio = np.asarray(log_ratio, dtype=float)
    groups: dict = {}
    for i, key in enumerate(keys):
        if key is not None:
            groups.setdefault(key, []).append(i)
    factors = {}
    for key, idx in groups.items():
        n = len(idx)
        if n < min_rows:
            continue
        r = float(np.median(log_ratio[idx]))
        shrunk = r * n / (n + k)
        factors[key] = float(np.clip(np.exp(shrunk), clip[0], clip[1]))
    return factors


def apply_factors(pred: np.ndarray, keys: list, factors: dict) -> np.ndarray:
    """pred times the factor of each row's district; 1.0 when the district has none."""
    pred = np.asarray(pred, dtype=float)
    mult = np.array([factors.get(key, 1.0) if key is not None else 1.0 for key in keys],
                    dtype=float)
    return pred * mult


def cross_fit_adjusted(pred: np.ndarray, actual: np.ndarray, keys: list, k: float,
                       min_rows: int, clip: tuple[float, float], n_folds: int = N_FOLDS,
                       seed: int = SEED) -> np.ndarray:
    """Out-of-fold adjusted predictions. Each fold is adjusted with factors fitted on the
    other folds only, so no row is adjusted by a factor it helped fit."""
    pred = np.asarray(pred, dtype=float)
    actual = np.asarray(actual, dtype=float)
    log_ratio = np.log(actual / pred)
    n = len(pred)
    perm = np.random.default_rng(seed).permutation(n)
    out = np.empty(n, dtype=float)
    for fold in np.array_split(perm, n_folds):
        if len(fold) == 0:
            continue
        train = np.setdiff1d(perm, fold, assume_unique=True)
        factors = fit_factors(log_ratio[train], [keys[i] for i in train], k, min_rows, clip)
        out[fold] = apply_factors(pred[fold], [keys[i] for i in fold], factors)
    return out


def _mdape(pred: np.ndarray, actual: np.ndarray) -> float:
    return float(np.median(np.abs(pred - actual) / actual * 100))


def choose_k(pred: np.ndarray, actual: np.ndarray, keys: list, grid=K_GRID,
             min_rows: int = MIN_ROWS, clip: tuple[float, float] = CLIP,
             n_folds: int = N_FOLDS, seed: int = SEED) -> tuple[int, list[dict]]:
    """Cross-fit each K on cal and pick the lowest out-of-fold MdAPE. Ties go to the larger K."""
    table = []
    for k in grid:
        adj = cross_fit_adjusted(pred, actual, keys, k, min_rows, clip, n_folds, seed)
        table.append({"K": int(k), "MdAPE": _mdape(adj, actual)})
    best = min(table, key=lambda row: (row["MdAPE"], -row["K"]))
    return best["K"], table


def guard_output_path(path: Path) -> Path:
    """Refuse any output whose name is a protected served artifact."""
    if path.name in PROTECTED_FILES:
        raise RuntimeError(f"refusing to write protected file {path.name}")
    return path


def output_name(stem: str, quick: bool) -> str:
    return stem + (".quick.json" if quick else ".json")


def _jsonable(obj):
    if isinstance(obj, np.integer):
        return int(obj)
    if isinstance(obj, np.floating):
        return float(obj)
    if isinstance(obj, np.ndarray):
        return obj.tolist()
    raise TypeError(f"not JSON serialisable: {type(obj).__name__}")


def write_json(stem: str, obj: dict, quick: bool) -> Path:
    path = guard_output_path(MODELS_DIR / output_name(stem, quick))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2, default=_jsonable),
                    encoding="utf-8")
    return path


# --------------------------------------------------------------------------
# per-view run
# --------------------------------------------------------------------------
def _keys(frame) -> list:
    return [district_key(p, d) for p, d in zip(frame["province"], frame["district"])]


def _bounds(cal, adj_oof: np.ndarray, actual: np.ndarray) -> dict:
    ratio = actual / np.clip(adj_oof, 1, None)
    out = {}
    for key, mask in _masks(cal).items():
        lo, hi = conformal_ratio_bounds(ratio[mask])
        out[key] = {"n": int(mask.sum()), "q10": lo, "q90": hi}
    return out


def run_view(bundle: dict, view: str, cal, test, progress: Progress) -> dict:
    cal_pred = predict(bundle, cal)
    cal_act = cal[TARGET].to_numpy(dtype=float)
    cal_keys = _keys(cal)
    test_pred = predict(bundle, test)
    test_act = test[TARGET].to_numpy(dtype=float)
    test_keys = _keys(test)

    progress.update(0.1, f"{view}: choose K")
    k, table = choose_k(cal_pred, cal_act, cal_keys)
    cal_oof = cross_fit_adjusted(cal_pred, cal_act, cal_keys, k, MIN_ROWS, CLIP)
    progress.update(0.4, f"{view}: fit factors on all cal")

    cal_log = np.log(cal_act / cal_pred)
    factors = fit_factors(cal_log, cal_keys, k, MIN_ROWS, CLIP)
    new_bounds = _bounds(cal, cal_oof, cal_act)
    cal_keys_counts: dict = {}
    for key in cal_keys:
        if key is not None:
            cal_keys_counts[key] = cal_keys_counts.get(key, 0) + 1
    factor_rows = [{"province": key[0], "district": key[1], "n_cal": cal_keys_counts[key],
                    "factor": f} for key, f in factors.items()]

    progress.update(0.7, f"{view}: score test")
    adj_test = apply_factors(test_pred, test_keys, factors)
    ape_u = np.abs(test_pred - test_act) / test_act * 100
    ape_a = np.abs(adj_test - test_act) / test_act * 100

    test_types = test.collateral_type.to_numpy()
    per_type = {}
    for ptype in np.unique(test_types):
        m = test_types == ptype
        per_type[str(ptype)] = {
            "n": int(m.sum()),
            "unadjusted": {"MdAPE": float(np.median(ape_u[m])),
                           "Within_20Pct": float(np.mean(ape_u[m] <= 20) * 100)},
            "adjusted": {"MdAPE": float(np.median(ape_a[m])),
                         "Within_20Pct": float(np.mean(ape_a[m] <= 20) * 100)},
        }

    coverage_out = {}
    served_bounds = bundle[VIEW_KEY[view]]
    for key in new_bounds:
        m = np.ones(len(test_types), dtype=bool) if key == "__default__" else test_types == key
        if not m.any() or key not in served_bounds:
            continue
        served = served_bounds[key]
        new = new_bounds[key]
        coverage_out[key] = {
            "n": int(m.sum()),
            "served": {
                "coverage_pct": coverage(test_act[m], test_pred[m] * served["q10"],
                                         test_pred[m] * served["q90"]),
                "width_pct_of_pred": 100 * (served["q90"] - served["q10"]),
            },
            "adjusted": {
                "coverage_pct": coverage(test_act[m], adj_test[m] * new["q10"],
                                         adj_test[m] * new["q90"]),
                "width_pct_of_pred": 100 * (new["q90"] - new["q10"]),
            },
            "nominal_pct": NOMINAL_PCT,
        }

    significance = paired_significance(ape_a, ape_u)
    return {
        "cal_rows": int(len(cal)),
        "test_rows": int(len(test)),
        "chosen_k": int(k),
        "cal_cv": table,
        "cal_mdape_unadjusted": _mdape(cal_pred, cal_act),
        "cal_mdape_oof_adjusted": _mdape(cal_oof, cal_act),
        "test": {
            "unadjusted": metrics(test_act, test_pred),
            "adjusted": metrics(test_act, adj_test),
            "per_type": per_type,
            "significance_adjusted_vs_unadjusted": significance,
            "district_bias": {
                "unadjusted": district_bias(test_act, test_pred, test_keys),
                "adjusted": district_bias(test_act, adj_test, test_keys),
            },
            "coverage": coverage_out,
            "rows_without_district_factor": int(sum(
                1 for key in test_keys if key is None or key not in factors)),
        },
        "factors_count": len(factors),
        "_factor_rows": factor_rows,
    }


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------
def _print_summary(result: dict) -> None:
    print(f"\n{'view':<10}{'K':>5}{'cal MdAPE':>11}{'test MdAPE':>12}{'adj MdAPE':>11}"
          f"{'p':>9}{'bias p50':>10}{'bias p50 adj':>14}{'nofac':>8}")
    print("-" * 90)
    for view, r in result["views"].items():
        t = r["test"]
        sig = t["significance_adjusted_vs_unadjusted"]
        p = "-" if sig["wilcoxon_p"] is None else f"{sig['wilcoxon_p']:.4f}"
        bu = t["district_bias"]["unadjusted"].get("median_ratio_q", {}).get("p50", float("nan"))
        ba = t["district_bias"]["adjusted"].get("median_ratio_q", {}).get("p50", float("nan"))
        print(f"{view:<10}{r['chosen_k']:>5}{r['cal_mdape_unadjusted']:>10.2f}%"
              f"{t['unadjusted']['MdAPE']:>11.2f}%{t['adjusted']['MdAPE']:>10.2f}%"
              f"{p:>9}{bu:>10.3f}{ba:>14.3f}{t['rows_without_district_factor']:>8,}")
    print("\ncoverage on test (nominal 80%), __default__ per view:")
    for view, r in result["views"].items():
        c = r["test"]["coverage"]["__default__"]
        print(f"  {view:<10} served {c['served']['coverage_pct']:.1f}% "
              f"(width {c['served']['width_pct_of_pred']:.1f}%)   "
              f"adjusted {c['adjusted']['coverage_pct']:.1f}% "
              f"(width {c['adjusted']['width_pct_of_pred']:.1f}%)")
    print(f"\ntotal runtime: {result['total_seconds']:.1f}s")


def main(argv: list[str] | None = None) -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--quick", action="store_true",
                        help="subsample cal and test to 3000 rows each; writes *.quick.json")
    args = parser.parse_args(argv)

    started = time.monotonic()
    progress = Progress(["load + clean", "fit views", "write outputs"])
    progress.start("load + clean")
    bundle = joblib.load(BUNDLE)
    df, _ = clean(load_raw())
    train_all, test_df = split(df)
    cal_views = app_views(train_all[train_all.fold == "cal"], bundle["reference"])
    test_views = app_views(test_df, bundle["reference"])
    views = {}
    for view in VIEW_KEY:
        cal, test = cal_views[view], test_views[view]
        if args.quick:
            cal = subsample(cal, QUICK_ROWS)
            test = subsample(test, QUICK_ROWS)
        views[view] = (cal, test)
    progress.done()

    progress.start("fit views")
    results = {}
    for i, (view, (cal, test)) in enumerate(views.items()):
        results[view] = run_view(bundle, view, cal, test, progress)
        progress.update((i + 1) / len(views), f"{view} done")
    progress.done()

    progress.start("write outputs")
    factor_out = {"quick": args.quick, "candidate_only": True,
                  "note": "Not wired into the app. Factors fitted on all cal rows.",
                  "views": {v: r.pop("_factor_rows") for v, r in results.items()}}
    protocol = {
        "date": datetime.now().date().isoformat(),
        "K_grid": list(K_GRID), "min_rows": MIN_ROWS, "clip": list(CLIP),
        "n_folds": N_FOLDS, "seed": SEED, "type_min_rows": TYPE_MIN_ROWS,
        "shrinkage": "factor = clip(exp(median(log(actual/pred)) * n/(n+K)))",
        "quick": args.quick,
        "rows": {v: {"cal": r["cal_rows"], "test": r["test_rows"]} for v, r in results.items()},
    }
    metrics_out = {"protocol": protocol, "views": results}
    m_path = write_json("district_adjust_metrics", metrics_out, args.quick)
    f_path = write_json("district_factors", factor_out, args.quick)
    progress.done()

    metrics_out["total_seconds"] = time.monotonic() - started
    _print_summary(metrics_out)
    print(f"\nwrote {m_path}\nwrote {f_path}")


if __name__ == "__main__":
    main()
