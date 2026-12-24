"""Validation-only sweep of the fit-only cleaning threshold.

For each k in CLEAN_KS (None = no cleaning) the frames are rebuilt with
build_frames(clean_k=k), the three models are fitted with the OPENPLOT_PARAMS
overrides and recent weight, ensemble weights are picked on validation by MdAPE,
and validation MdAPE is recorded overall and per collateral type. The test fold
is never built. The cleaned/uncleaned choice is made on validation only.

Output: OUT/sweep.json = {"runs": [...], "best_k": k-or-null}.
With --label-only: label-only variant (dedupe off, ks 2.5/3.5/5.0) to OUT/sweep_label.json.
With --denoise: fit-label denoising variants (no cleaning) to OUT/sweep_denoise.json,
{"runs": [...], "best": the run with the lowest validation MdAPE}.
With --roads: one run with the road features (OPENPLOT_ROADS must be set; exit 2 otherwise),
no cleaning, no denoise, written to sweep_roads.json as {"runs": [run], "best": run}.
Roads and stale runs also save OUT/val_preds_<slug>.csv.gz (read by stale_judge.py).
The data is loaded and cleaned once and reused for every k.
"""
from __future__ import annotations

import json
import sys

import numpy as np
import pandas as pd

import train_models as tm
from prepare_data import (CATEGORICAL, FEATURES, ROADS_PATH, STALE_FEATURE, TARGET, clean,
                          load_raw, log_ppsqm)
from progress import Progress

CLEAN_KS = (None, 2.5, 3.5, 5.0)
MIN_WEIGHT = 0.10
OUT = tm.OUT


def k_label(k: float | None) -> str:
    return "k=none" if k is None else f"k={k:g}"


DENOISE_VARIANTS = (("median", 0.05), ("median", 0.10), ("median", 0.20), ("latest", 0.10))


def denoise_label(how: str, tol: float) -> str:
    return f"{how}:{tol}"


def sweep_steps(ks=CLEAN_KS, denoise=(), roads=False, stale=(), stale_feature=False) -> list[str]:
    if roads:
        labels = ["roads"]
    elif stale_feature:
        labels = ["stale-feature"]
    else:
        labels = ([k_label(k) for k in ks] + [denoise_label(how, tol) for how, tol in denoise]
                  + [stale_label(d) for d in stale])
    steps = ["load + clean"]
    for label in labels:
        steps += [f"{label}: build frames", f"{label}: train", f"{label}: score val"]
    return steps


LABEL_KS = (2.5, 3.5, 5.0)
STALE_DAYS = (365, 730)


def stale_label(days: int) -> str:
    return f"stale>{days}d"


def sweep_config(argv: list[str]) -> dict:
    """--label-only: the three fit-only k values with dedupe off (no-clean baseline is in
    sweep.json already), written to sweep_label.json. --denoise: the denoise variants with
    no cleaning, written to sweep_denoise.json. --stale: fit-only drops of listings older
    than STALE_DAYS, to sweep_stale.json. --stale-feature: listing age and source as features,
    to sweep_stale_feature.json. Otherwise the full sweep to sweep.json."""
    base = {"ks": (), "dedupe": True, "denoise": (), "roads": False, "stale": (),
            "stale_feature": False}
    if "--roads" in argv:
        return {**base, "roads": True, "out_name": "sweep_roads.json"}
    if "--stale" in argv:
        return {**base, "stale": STALE_DAYS, "out_name": "sweep_stale.json"}
    if "--stale-feature" in argv:
        return {**base, "stale_feature": True, "out_name": "sweep_stale_feature.json"}
    if "--label-only" in argv:
        return {**base, "ks": LABEL_KS, "dedupe": False, "out_name": "sweep_label.json"}
    if "--denoise" in argv:
        return {**base, "denoise": DENOISE_VARIANTS, "out_name": "sweep_denoise.json"}
    return {**base, "ks": CLEAN_KS, "out_name": "sweep.json"}


def best_k(runs: list[dict]):
    """k of the run with the lowest overall validation MdAPE (None when no-clean wins)."""
    return min(runs, key=lambda r: r["val_mdape"])["k"]


def best_run(runs: list[dict]) -> dict:
    """The run with the lowest overall validation MdAPE."""
    return min(runs, key=lambda r: r["val_mdape"])


def score_by_type(types, y_true: np.ndarray, y_pred: np.ndarray) -> dict:
    """Validation MdAPE (metrics() definition) for each collateral type."""
    types = np.asarray(types)
    out = {}
    for t in sorted(set(types.tolist())):
        m = types == t
        out[t] = tm.metrics(y_true[m], y_pred[m])["MdAPE"]
    return out


def val_pred_rows(train_all: pd.DataFrame, val_frame: pd.DataFrame, y_val: np.ndarray,
                  pred: np.ndarray) -> pd.DataFrame:
    """One row per validation prediction. source and listing_age_d come from train_all,
    not val_frame: form_view overwrites both in val_frame when STALE_FEATURE is on."""
    raw = train_all.loc[val_frame.index]
    out = pd.DataFrame({
        "row": val_frame.index,
        "collateral_type": val_frame["collateral_type"].to_numpy(),
        "source": raw["source"].to_numpy(),
        "listing_age_d": raw["listing_age_d"].to_numpy(dtype=float),
        "actual": np.asarray(y_val, dtype=float),
        "pred": np.asarray(pred, dtype=float),
    })
    return out.reset_index(drop=True)


def run_one(df: pd.DataFrame, k: float | None, settings: dict, progress: Progress,
            dedupe: bool = True, denoise: tuple[str, float] | None = None,
            label: str | None = None, stale_days: int | None = None,
            preds_slug: str | None = None) -> dict:
    """Train and score one variant. denoise=(how, tol) runs with no cleaning (k must be None)
    and records the denoise report instead of the fit_clean report. stale_days drops fit
    rows listed more than that many days before their scrape. preds_slug, when given, writes
    the per-row validation predictions to OUT/val_preds_{preds_slug}.csv.gz."""
    if label is None:
        label = k_label(k) if denoise is None else denoise_label(*denoise)
    progress.start(f"{label}: build frames")
    frames = tm.build_frames(df, with_test=False, clean_k=k, clean_dedupe=dedupe, denoise=denoise,
                             stale_days=stale_days)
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
    if preds_slug is not None:
        val_pred_rows(train_all, val_frame, y_val, ens).to_csv(
            OUT / f"val_preds_{preds_slug}.csv.gz", index=False, compression="gzip")
    common = {
        "val_mdape": tm.metrics(y_val, ens)["MdAPE"],
        "val_mdape_by_type": score_by_type(val_frame["collateral_type"].to_numpy(), y_val, ens),
        "weights": {n: float(w) for n, w in weights.items()},
        "fit_rows": int(len(fit_frame)),
        "stale_days": stale_days,
        "stale": frames["stale"],
    }
    if denoise is None:
        run = {"k": k, **common, "fit_clean": frames["fit_clean"], "dedupe": dedupe}
    else:
        run = {"how": denoise[0], "price_tol": denoise[1], **common,
               "denoise": frames["denoise"]}
    progress.done()
    print(f"{label}: val MdAPE {run['val_mdape']:.2f}%  fit rows {run['fit_rows']:,}", flush=True)
    return run


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    cfg = sweep_config(sys.argv[1:])
    if cfg["roads"] and not ROADS_PATH:
        print("--roads needs OPENPLOT_ROADS set to the road index .npz "
              "(run_roads_sweep.cmd sets it)", file=sys.stderr)
        sys.exit(2)
    if (cfg["stale"] or cfg["stale_feature"]) and not ROADS_PATH:
        print("--stale and --stale-feature need OPENPLOT_ROADS set to the road index .npz "
              "(run_stale_sweep.cmd sets it)", file=sys.stderr)
        sys.exit(2)
    if cfg["stale"] and STALE_FEATURE:
        print("--stale must run without OPENPLOT_STALE_FEATURE (the drop sweep would also get "
              "the age and source features)", file=sys.stderr)
        sys.exit(2)
    if cfg["stale_feature"] and not STALE_FEATURE:
        print("--stale-feature needs OPENPLOT_STALE_FEATURE=1 (run_stale_sweep.cmd sets it "
              "for this step)", file=sys.stderr)
        sys.exit(2)
    OUT.mkdir(parents=True, exist_ok=True)
    progress = Progress(sweep_steps(cfg["ks"], cfg["denoise"], cfg["roads"],
                                    stale=cfg["stale"], stale_feature=cfg["stale_feature"]))
    settings = tm.run_settings()
    tm.build_models(overrides=settings["overrides"])  # validates overrides before loading data

    progress.start("load + clean")
    df, _ = clean(load_raw())
    progress.done()

    runs = [run_one(df, k, settings, progress, dedupe=cfg["dedupe"]) for k in cfg["ks"]]
    runs += [run_one(df, None, settings, progress, dedupe=cfg["dedupe"], denoise=v)
             for v in cfg["denoise"]]
    if cfg["roads"]:
        run = run_one(df, None, settings, progress, dedupe=cfg["dedupe"], label="roads",
                      preds_slug="roads")
        run["roads"] = ROADS_PATH
        result = {"runs": [run], "best": run}
        summary = "best: roads"
    elif cfg["stale_feature"]:
        run = run_one(df, None, settings, progress, dedupe=cfg["dedupe"], label="stale-feature",
                      preds_slug="feature")
        result = {"runs": [run], "best": run}
        summary = "best: stale-feature"
    elif cfg["stale"]:
        runs = [run_one(df, None, settings, progress, dedupe=cfg["dedupe"], stale_days=d,
                        label=stale_label(d), preds_slug=f"drop{d}") for d in cfg["stale"]]
        result = {"runs": runs, "best": best_run(runs)}
        summary = f"best: {stale_label(result['best']['stale_days'])}"
    elif cfg["denoise"]:
        result = {"runs": runs, "best": best_run(runs)}
        summary = f"best: {denoise_label(result['best']['how'], result['best']['price_tol'])}"
    else:
        result = {"runs": runs, "best_k": best_k(runs)}
        summary = f"best_k: {result['best_k']}"
    out_path = OUT / cfg["out_name"]
    out_path.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\n{summary}   saved {out_path}")


if __name__ == "__main__":
    main()
