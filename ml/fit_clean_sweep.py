"""Validation-only sweep of the fit-only cleaning threshold.

For each k in CLEAN_KS (None = no cleaning) the frames are rebuilt with
build_frames(clean_k=k), the three models are fitted with the OPENPLOT_PARAMS
overrides and recent weight, ensemble weights are picked on validation by MdAPE,
and validation MdAPE is recorded overall and per collateral type. The test fold
is never built. The cleaned/uncleaned choice is made on validation only.

Output: OUT/sweep.json = {"runs": [...], "best_k": k-or-null}.
With --label-only: label-only variant (dedupe off, ks 2.5/3.5/5.0) to OUT/sweep_label.json.
The data is loaded and cleaned once and reused for every k.
"""
from __future__ import annotations

import json
import sys

import numpy as np
import pandas as pd

import train_models as tm
from prepare_data import CATEGORICAL, FEATURES, TARGET, clean, load_raw, log_ppsqm
from progress import Progress

CLEAN_KS = (None, 2.5, 3.5, 5.0)
MIN_WEIGHT = 0.10
OUT = tm.OUT


def k_label(k: float | None) -> str:
    return "k=none" if k is None else f"k={k:g}"


def sweep_steps(ks=CLEAN_KS) -> list[str]:
    steps = ["load + clean"]
    for k in ks:
        label = k_label(k)
        steps += [f"{label}: build frames", f"{label}: train", f"{label}: score val"]
    return steps


LABEL_KS = (2.5, 3.5, 5.0)


def sweep_config(argv: list[str]) -> dict:
    """--label-only: the three fit-only k values with dedupe off (no-clean baseline is in
    sweep.json already), written to sweep_label.json. Otherwise the full sweep to sweep.json."""
    if "--label-only" in argv:
        return {"ks": LABEL_KS, "dedupe": False, "out_name": "sweep_label.json"}
    return {"ks": CLEAN_KS, "dedupe": True, "out_name": "sweep.json"}


def best_k(runs: list[dict]):
    """k of the run with the lowest overall validation MdAPE (None when no-clean wins)."""
    return min(runs, key=lambda r: r["val_mdape"])["k"]


def score_by_type(types, y_true: np.ndarray, y_pred: np.ndarray) -> dict:
    """Validation MdAPE (metrics() definition) for each collateral type."""
    types = np.asarray(types)
    out = {}
    for t in sorted(set(types.tolist())):
        m = types == t
        out[t] = tm.metrics(y_true[m], y_pred[m])["MdAPE"]
    return out


def run_one(df: pd.DataFrame, k: float | None, settings: dict, progress: Progress,
            dedupe: bool = True) -> dict:
    label = k_label(k)
    progress.start(f"{label}: build frames")
    frames = tm.build_frames(df, with_test=False, clean_k=k, clean_dedupe=dedupe)
    progress.done()
    train_all, fit_frame, val_frame = frames["train_all"], frames["fit_frame"], frames["val_frame"]
    categories = {c: sorted(train_all[c].unique()) for c in CATEGORICAL}
    X_fit_raw = fit_frame[FEATURES]
    X_fit_cat = tm.as_categorical(X_fit_raw, categories)
    X_val_raw = val_frame[FEATURES]
    X_val_cat = tm.as_categorical(X_val_raw, categories)
    y_fit = log_ppsqm(fit_frame)

    progress.start(f"{label}: train")
    models = tm.build_models(overrides=settings["overrides"])
    tm.fit_all(models, X_fit_raw, X_fit_cat, y_fit,
               sample_weight=tm.sample_weights(fit_frame, recent=settings["recent_weight"]))
    progress.done()

    progress.start(f"{label}: score val")
    y_val = val_frame[TARGET].to_numpy(dtype=float)
    val_pred = tm.predict_prices(models, X_val_raw, X_val_cat,
                                 val_frame["area_sqm"].to_numpy(dtype=float))
    weights, _ = tm.pick_weights(val_pred, y_val, metric="MdAPE", min_weight=MIN_WEIGHT)
    ens = sum(weights[n] * p for n, p in val_pred.items())
    run = {
        "k": k,
        "val_mdape": tm.metrics(y_val, ens)["MdAPE"],
        "val_mdape_by_type": score_by_type(val_frame["collateral_type"].to_numpy(), y_val, ens),
        "weights": {n: float(w) for n, w in weights.items()},
        "fit_clean": frames["fit_clean"],
        "fit_rows": int(len(fit_frame)),
        "dedupe": dedupe,
    }
    progress.done()
    print(f"{label}: val MdAPE {run['val_mdape']:.2f}%  fit rows {run['fit_rows']:,}", flush=True)
    return run


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    OUT.mkdir(parents=True, exist_ok=True)
    cfg = sweep_config(sys.argv[1:])
    progress = Progress(sweep_steps(cfg["ks"]))
    settings = tm.run_settings()
    tm.build_models(overrides=settings["overrides"])  # validates overrides before loading data

    progress.start("load + clean")
    df, _ = clean(load_raw())
    progress.done()

    runs = [run_one(df, k, settings, progress, dedupe=cfg["dedupe"]) for k in cfg["ks"]]
    result = {"runs": runs, "best_k": best_k(runs)}
    out_path = OUT / cfg["out_name"]
    out_path.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nbest_k: {result['best_k']}   saved {out_path}")


if __name__ == "__main__":
    main()
