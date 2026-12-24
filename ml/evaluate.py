"""Validation harness: train one configuration, score the three validation views
and decide whether it beats the last logged full run of a reference config.

Test rows are never scored here. Only the final test scoring step may do that.
Fit rows are `fold == "fit"`; the cal fold is never trained on and never read here.

How to run (from the ml folder):
    .venv\\Scripts\\python evaluate.py baseline --quick
    .venv\\Scripts\\python evaluate.py features_v2 --against baseline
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
    BASE_FEATURES, CATEGORICAL, EXTRA_V2, EXTRA_V3, EXTRA_V4, TARGET, build_reference, build_training_frame,
    clean, load_raw, log_ppsqm, split,
)
from progress import Progress
from train_models import (
    OUT, app_views, as_categorical, build_models, fit_all, metrics, predict_prices,
    type_weights,
)

VIEWS = ("click", "dropdown", "listing")
PRIMARY = "click"

STEPS = [
    "load + clean", "build fit frame", "build val views",
    "train CatBoost", "train LightGBM", "train XGBoost",
    "pick weights", "score val",
]


@dataclass(frozen=True)
class Config:
    name: str
    extra_features: tuple[str, ...] = ()
    quick: bool = False
    type_weight_power: float = 0.0


CONFIGS: dict[str, Config] = {"baseline": Config("baseline"),
                              "features_v2": Config("features_v2", extra_features=EXTRA_V2),
                              "features_v4": Config("features_v4", extra_features=EXTRA_V2 + EXTRA_V4),
                              "text_v3": Config("text_v3", extra_features=EXTRA_V2 + EXTRA_V3),
                              "text_v3_w03": Config("text_v3_w03", extra_features=EXTRA_V2 + EXTRA_V3,
                                                    type_weight_power=0.3),
                              "text_v3_w05": Config("text_v3_w05", extra_features=EXTRA_V2 + EXTRA_V3,
                                                    type_weight_power=0.5),
                              "features_v2_w03": Config("features_v2_w03", extra_features=EXTRA_V2,
                                                        type_weight_power=0.3),
                              "features_v2_w05": Config("features_v2_w05", extra_features=EXTRA_V2,
                                                        type_weight_power=0.5)}
BEST = "features_v2"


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


def make_models(quick: bool = False) -> dict:
    return build_models(iterations=200 if quick else 2000)


def _silent() -> Progress:
    return Progress(STEPS, stream=io.StringIO())


def load_split(progress: Progress) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Load and clean the raw listings: (train_all, test). train_all carries fit, val and cal folds."""
    progress.start("load + clean")
    df, _ = clean(load_raw())
    train_all, test = split(df)
    progress.done()
    return train_all, test


def prepare(config: Config, progress: Progress | None = None,
            train_all: pd.DataFrame | None = None) -> dict:
    """Build the fit frame and the val views. Only fit and val rows are used:
    cal and test rows never reach the fit frame or the val views.
    Pass `train_all` to reuse a split that is already loaded."""
    progress = progress or _silent()

    if train_all is None:
        train_all, _ = load_split(progress)

    fit_rows = train_all[train_all.fold == "fit"]
    val_rows = train_all[train_all.fold == "val"]

    progress.start("build fit frame")
    fit_frame = build_training_frame(fit_rows, click_rows=True)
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
        "features": BASE_FEATURES + list(config.extra_features),
    }


def _predict(models: dict, frame: pd.DataFrame, features: list[str], categories: dict) -> dict:
    x = frame[features]
    return predict_prices(models, x, as_categorical(x, categories),
                          frame["area_sqm"].to_numpy(dtype=float))


def run(config: Config, progress: Progress | None = None) -> dict:
    progress = progress or _silent()
    started = time.monotonic()
    prep = prepare(config, progress)
    features, categories = prep["features"], prep["categories"]
    fit_frame, views = prep["fit_frame"], prep["val_views"]

    X_fit = fit_frame[features]
    models = make_models(config.quick)
    sample_weight = type_weights(fit_frame["collateral_type"], config.type_weight_power)
    fit_all(models, X_fit, as_categorical(X_fit, categories), log_ppsqm(fit_frame),
            progress=progress, sample_weight=sample_weight)

    progress.start("pick weights")
    click = views[PRIMARY]
    weights = pick_weights(_predict(models, click, features, categories),
                           click[TARGET].to_numpy(dtype=float))
    progress.done()

    progress.start("score val")
    scored = {}
    per_type = {}
    for name in VIEWS:
        frame = views[name]
        y = frame[TARGET].to_numpy(dtype=float)
        pred = _predict(models, frame, features, categories)
        blend = sum(weights[n] * pred[n] for n in weights)
        scored[name] = {"rows": len(frame), **metrics(y, blend)}
        if name == PRIMARY:
            for t, idx in frame.groupby("collateral_type").indices.items():
                per_type[t] = {"rows": len(idx),
                               **{k: v for k, v in metrics(y[idx], blend[idx]).items()
                                  if k in ("MdAPE", "Within_10Pct")}}
    progress.done()

    return {
        "config": asdict(config),
        "views": scored,
        "per_type": {PRIMARY: per_type},
        "weights": weights,
        "features": features,
        "seconds": round(time.monotonic() - started, 1),
        "fit_rows": len(prep["fit_rows"]),
    }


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


def accept_per_type(base: dict, cand: dict, max_type_loss: float = 0.3) -> tuple[bool, str]:
    """Accept only when the mean click MdAPE over the types falls, and no type's
    click MdAPE worsens by more than max_type_loss points.
    base and cand map property type -> {"MdAPE", ...}."""
    types = list(base)
    base_mean = np.mean([base[t]["MdAPE"] for t in types])
    cand_mean = np.mean([cand[t]["MdAPE"] for t in types])
    if not cand_mean < base_mean:
        return False, f"mean type MdAPE not lower ({cand_mean:.2f} vs {base_mean:.2f})"
    for t in types:
        loss = cand[t]["MdAPE"] - base[t]["MdAPE"]
        if loss > max_type_loss + 1e-9:
            return False, (f"{t} MdAPE worse by {loss:.2f} points "
                           f"(limit {max_type_loss:.2f})")
    return True, (f"mean type MdAPE {base_mean:.2f} -> {cand_mean:.2f}, "
                  f"no type worse by more than {max_type_loss:.2f} points")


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
    for v, types in result.get("per_type", {}).items():
        print(f"\n{v} by type:")
        for t, m in types.items():
            print(f"  {t:<12}{m['rows']:>8,}{m['MdAPE']:>10.2f}%{m['Within_10Pct']:>8.1f}%")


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
        ref_types = reference.get("per_type", {}).get(PRIMARY)
        new_types = result.get("per_type", {}).get(PRIMARY)
        if ref_types and new_types:
            accepted, reason = accept_per_type(ref_types, new_types)
        else:
            accepted, reason = accept(reference["views"], result["views"])
        decision = {"against": args.against, "accepted": accepted, "reason": reason}
        print("ACCEPT" if accepted else f"REJECT: {reason}")
        if accepted:
            print(reason)
    log_result(result, decision)


if __name__ == "__main__":
    main()
