"""Validation harness: train one configuration, score the three validation views
and decide whether it beats the last logged full run of a reference config.

Test rows are never scored here. Only the final test scoring step may do that.

How to run (from the ml folder):
    .venv\\Scripts\\python evaluate.py baseline --quick
    .venv\\Scripts\\python evaluate.py baseline --against baseline
Results are appended to models/experiments.jsonl.
"""

from __future__ import annotations

import argparse
import io
import json
import sys
import time
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from prepare_data import (
    CATEGORICAL, EXTRA_V2, FEATURES, OSM_FEATURES, TARGET, build_reference, build_training_frame,
    clean, load_raw, log_ppsqm, split, to_price,
)
from progress import Progress
from stacking import apply_stacker, fit_stacker
from train_models import (
    OUT, app_views, as_categorical, build_models, fit_all, metrics, predict_prices,
)

VIEWS = ("click", "dropdown", "listing")
PRIMARY = "click"

STEPS = [
    "load + clean", "noise filter", "build fit frame", "build val views",
    "train CatBoost", "train LightGBM", "train XGBoost",
    "pick weights", "score val",
]


@dataclass(frozen=True)
class Config:
    name: str
    noise_max_gap: float | None = None
    extra_features: tuple[str, ...] = ()
    params: dict[str, dict] | None = None  # per-model set_params overrides
    stacking: bool = False
    quick: bool = False


CONFIGS: dict[str, Config] = {"baseline": Config("baseline")}
BEST = "baseline"
CONFIGS["noise_0.7"] = replace(CONFIGS[BEST], name="noise_0.7", noise_max_gap=0.7)
CONFIGS["noise_0.5"] = replace(CONFIGS[BEST], name="noise_0.5", noise_max_gap=0.5)
CONFIGS["features_v2"] = replace(CONFIGS[BEST], name="features_v2",
                                 extra_features=CONFIGS[BEST].extra_features + EXTRA_V2)
# One column at a time, for when the full set is rejected and a single one may pass.
for _col in EXTRA_V2:
    CONFIGS[f"features_v2_{_col}"] = replace(
        CONFIGS[BEST], name=f"features_v2_{_col}",
        extra_features=CONFIGS[BEST].extra_features + (_col,))
# Noise filter rejected on validation (noise_0.7, noise_0.5); features_v2 accepted.
BEST = "features_v2"
CONFIGS["osm"] = replace(CONFIGS[BEST], name="osm",
                         extra_features=CONFIGS[BEST].extra_features + OSM_FEATURES)


def tuned_params_from(path: Path) -> dict | None:
    """Per-model structural params from tune.py's JSON, without its `_meta` block."""
    if not path.exists():
        return None
    raw = json.loads(path.read_text(encoding="utf-8"))
    return {k: v for k, v in raw.items() if k != "_meta"}


_tuned = tuned_params_from(OUT / "tuned_params.json")
if _tuned is not None:
    CONFIGS["tuned"] = replace(CONFIGS[BEST], name="tuned", params=_tuned)
CONFIGS["stacked"] = replace(CONFIGS[BEST], name="stacked", stacking=True)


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


def make_models(quick: bool = False, params: dict | None = None) -> dict:
    models = build_models()
    if quick:
        models["CatBoost"].set_params(iterations=200)
        models["LightGBM"].set_params(n_estimators=200)
        models["XGBoost"].set_params(n_estimators=200)
    for name, overrides in (params or {}).items():
        models[name].set_params(**overrides)
    return models


def _silent() -> Progress:
    return Progress(STEPS, stream=io.StringIO())


def load_split(progress: Progress) -> tuple[pd.DataFrame, dict, pd.DataFrame, pd.DataFrame]:
    """Load and clean the raw listings: (df, cleaning report, train_all, test)."""
    progress.start("load + clean")
    df, report = clean(load_raw())
    train_all, test = split(df)
    progress.done()
    return df, report, train_all, test


def noise_drop(rows: pd.DataFrame, config: Config) -> np.ndarray:
    """True for each row the config's noise filter drops; all False when it has none."""
    if config.noise_max_gap is None:
        return np.zeros(len(rows), dtype=bool)
    from label_noise import noise_mask
    return np.asarray(noise_mask(rows, config.noise_max_gap), dtype=bool)


def prepare(config: Config, progress: Progress | None = None,
            train_all: pd.DataFrame | None = None) -> dict:
    """Split, drop noisy fit rows, and build the fit frame and val views.
    Only train and val rows leave this function; test rows are discarded.
    Pass `train_all` to reuse a split that is already loaded."""
    progress = progress or _silent()

    if train_all is None:
        _, _, train_all, _ = load_split(progress)

    fit_rows = train_all[train_all.fold == "fit"]
    val_rows = train_all[train_all.fold == "val"]

    progress.start("noise filter")
    noise_dropped: dict[str, int] = {}
    if config.noise_max_gap is not None:
        drop = noise_drop(fit_rows, config)
        noise_dropped, note = _noise_summary(fit_rows, drop)
        fit_rows = fit_rows[~drop]
        progress.done(note)
    else:
        progress.done()

    progress.start("build fit frame")
    fit_frame = build_training_frame(fit_rows)
    fit_ref = build_reference(fit_rows)
    progress.done()

    progress.start("build val views")
    val_views = app_views(val_rows, fit_ref)
    progress.done()

    return {
        "fit_rows": fit_rows,
        "fit_frame": fit_frame,
        "val_views": val_views,
        "categories": {c: sorted(train_all[c].unique()) for c in CATEGORICAL},
        "features": FEATURES + list(config.extra_features),
        "noise_dropped": noise_dropped,
    }


def _noise_summary(fit_rows, drop: np.ndarray) -> tuple[dict[str, int], str]:
    """Dropped rows per collateral_type, and a one-line note with each type's drop share."""
    types = fit_rows["collateral_type"].to_numpy()
    counts: dict[str, int] = {}
    parts = []
    for t in sorted(set(types)):
        total = int((types == t).sum())
        gone = int((drop & (types == t)).sum())
        if gone:
            counts[str(t)] = gone
        parts.append(f"{t} {gone}/{total} ({gone / total:.2%})")
    note = f"dropped {int(drop.sum())} of {len(drop)}: " + "; ".join(parts)
    return counts, note


def _log_preds(models: dict, frame, features: list[str], categories: dict) -> dict:
    """Each base model's log-ppsqm prediction for the rows of `frame`."""
    x = frame[features]
    area = frame["area_sqm"].to_numpy(dtype=float)
    pred = predict_prices(models, x, as_categorical(x, categories), area)
    return {n: np.log(p / area) for n, p in pred.items()}


def _cross_fit(pred_log: dict, y_log: np.ndarray, types: np.ndarray,
               seed: int = 11) -> np.ndarray:
    """2-fold out-of-fold stacked log-ppsqm: each half is predicted by a stacker fit on the other."""
    n = len(y_log)
    fold = np.random.default_rng(seed).integers(0, 2, size=n)
    out = np.empty(n, dtype=float)
    for k in (0, 1):
        train, test = fold != k, fold == k
        stacker = fit_stacker({m: v[train] for m, v in pred_log.items()}, y_log[train], types[train])
        out[test] = apply_stacker(stacker, {m: v[test] for m, v in pred_log.items()}, types[test])
    return out


def run(config: Config, progress: Progress | None = None) -> dict:
    progress = progress or _silent()
    started = time.monotonic()
    prep = prepare(config, progress)
    features, categories = prep["features"], prep["categories"]
    fit_frame, views = prep["fit_frame"], prep["val_views"]

    X_fit = fit_frame[features]
    models = make_models(config.quick, config.params)
    fit_all(models, X_fit, as_categorical(X_fit, categories), log_ppsqm(fit_frame),
            progress=progress)

    def ensemble_pred(frame, weights):
        x = frame[features]
        pred = predict_prices(models, x, as_categorical(x, categories),
                              frame["area_sqm"].to_numpy(dtype=float))
        return sum(weights[n] * pred[n] for n in weights)

    progress.start("pick weights")
    click = views[PRIMARY]
    click_pred = predict_prices(models, click[features], as_categorical(click[features], categories),
                                click["area_sqm"].to_numpy(dtype=float))
    weights = pick_weights(click_pred, click[TARGET].to_numpy(dtype=float))
    progress.done()

    progress.start("score val")
    stacker = None
    if config.stacking:
        click_area = click["area_sqm"].to_numpy(dtype=float)
        click_log = _log_preds(models, click, features, categories)
        click_types = click["collateral_type"].to_numpy()
        click_cross = to_price(_cross_fit(click_log, log_ppsqm(click), click_types), click_area)
        stacker = fit_stacker(click_log, log_ppsqm(click), click_types)
    scored = {}
    for name in VIEWS:
        frame = views[name]
        y = frame[TARGET].to_numpy(dtype=float)
        if not config.stacking:
            pred = ensemble_pred(frame, weights)
        elif name == PRIMARY:
            pred = click_cross
        else:
            pred = to_price(
                apply_stacker(stacker, _log_preds(models, frame, features, categories),
                              frame["collateral_type"].to_numpy()),
                frame["area_sqm"].to_numpy(dtype=float))
        scored[name] = {"rows": len(frame), **metrics(y, pred)}
    progress.done()

    result = {
        "config": asdict(config),
        "views": scored,
        "weights": weights,
        "features": features,
        "seconds": round(time.monotonic() - started, 1),
        "fit_rows": len(prep["fit_rows"]),
        "noise_dropped": prep["noise_dropped"],
    }
    if config.stacking:
        result["stacker"] = stacker
        result["stacking_note"] = "click score is 2-fold cross-fitted on val click rows"
    return result


def accept(base: dict, cand: dict, max_view_loss: float = 0.2) -> tuple[bool, str]:
    """Accept only when mean MdAPE falls, mean R2 rises, and no view's MdAPE
    worsens by more than max_view_loss points. base and cand map view -> metrics."""
    base_mdape = np.mean([base[v]["MdAPE"] for v in VIEWS])
    cand_mdape = np.mean([cand[v]["MdAPE"] for v in VIEWS])
    if not cand_mdape < base_mdape:
        return False, f"mean MdAPE not lower ({cand_mdape:.2f} vs {base_mdape:.2f})"
    base_r2 = np.mean([base[v]["R2"] for v in VIEWS])
    cand_r2 = np.mean([cand[v]["R2"] for v in VIEWS])
    if not cand_r2 > base_r2:
        return False, f"mean R2 not higher ({cand_r2:.4f} vs {base_r2:.4f})"
    for v in VIEWS:
        loss = cand[v]["MdAPE"] - base[v]["MdAPE"]
        if loss > max_view_loss + 1e-9:
            return False, (f"{v} MdAPE worse by {loss:.2f} points "
                           f"(limit {max_view_loss:.2f})")
    return True, (f"mean MdAPE {base_mdape:.2f} -> {cand_mdape:.2f}, "
                  f"mean R2 {base_r2:.4f} -> {cand_r2:.4f}, no view worse by more than "
                  f"{max_view_loss:.2f} points")


def log_result(result: dict, decision: dict | None,
               path: Path = OUT / "experiments.jsonl") -> None:
    row = {**result, "decision": decision,
           "timestamp": datetime.now().isoformat(timespec="seconds")}
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def latest_full(name: str, path: Path = OUT / "experiments.jsonl") -> dict | None:
    """Most recent logged non-quick result whose config name is `name`."""
    if not path.exists():
        return None
    found = None
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        cfg = row.get("config", {})
        if cfg.get("name") == name and not cfg.get("quick", False):
            found = row
    return found


def print_table(result: dict) -> None:
    print(f"\n{'view':<10}{'rows':>8}{'R2':>10}{'MdAPE':>10}{'±20%':>9}")
    for v in VIEWS:
        m = result["views"][v]
        print(f"{v:<10}{m['rows']:>8,}{m['R2']:>10.4f}{m['MdAPE']:>9.2f}%{m['Within_20Pct']:>8.1f}%")
    r2 = np.mean([result["views"][v]["R2"] for v in VIEWS])
    mdape = np.mean([result["views"][v]["MdAPE"] for v in VIEWS])
    print(f"{'mean':<10}{'':>8}{r2:>10.4f}{mdape:>9.2f}%")


def main(argv: list[str] | None = None) -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("config", choices=sorted(CONFIGS))
    parser.add_argument("--quick", action="store_true", help="200 trees per model")
    parser.add_argument("--against", metavar="NAME",
                        help="compare with the latest logged full run of NAME")
    args = parser.parse_args(argv)

    config = CONFIGS[args.config]
    if args.quick:
        config = replace(config, quick=True)

    reference = None
    if args.against:
        reference = latest_full(args.against)
        if reference is None:
            print(f"no logged full (non-quick) run named {args.against!r} in models/experiments.jsonl; "
                  f"nothing compared, nothing logged", file=sys.stderr)
            sys.exit(1)

    result = run(config, Progress(STEPS, stream=sys.stdout))
    print_table(result)

    decision = None
    if reference is not None:
        accepted, reason = accept(reference["views"], result["views"])
        decision = {"against": args.against, "accepted": accepted, "reason": reason}
        print("ACCEPT" if accepted else f"REJECT: {reason}")
        if accepted:
            print(reason)
    log_result(result, decision)


if __name__ == "__main__":
    main()
