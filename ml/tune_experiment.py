"""Validation-only tuning for the December run.

Three stages, every choice made on the click view of the validation fold:
  1. recency  LightGBM at default params; the newest-snapshot factor with the
              lowest val MdAPE wins (RECENCY_FACTORS).
  2. optuna   one TPE study per model at that factor. Each trial fits with early
              stopping on the val frame (log target, absolute error: CatBoost MAE,
              LightGBM l1, XGBoost mae) and is scored by val MdAPE in baht. The
              best trial's iteration count becomes the model's iterations.
  3. weights  ensemble weights from pick_weights under "R2" and "MdAPE", refit on
              the fit rows with the tuned params; the metric whose blend has the
              lower val MdAPE is recorded.

The test fold is never built (train_models.build_frames with_test=False).
Output: OUT/tuned_params.json (tuned_params.quick.json for --quick), read by
train_models.main() through OPENPLOT_PARAMS. A rerun resumes the Optuna studies
from OUT/optuna.db.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import lightgbm as lgb
import numpy as np
import optuna
import pandas as pd

import train_models as tm
from prepare_data import CATEGORICAL, FEATURES, TARGET, clean, load_raw, log_ppsqm, to_price
from progress import Progress

optuna.logging.set_verbosity(optuna.logging.WARNING)

SEED = 42
PATIENCE = 200
RECENCY_FACTORS = (1.0, 1.5, 2.0, 3.0)
MODELS = ("LightGBM", "XGBoost", "CatBoost")
ITER_KEY = {"CatBoost": "iterations", "LightGBM": "n_estimators", "XGBoost": "n_estimators"}

FULL = {"trials": {"LightGBM": 40, "XGBoost": 15, "CatBoost": 12},
        "recency_iters": 2000, "max_iters": 4000, "fit_rows": None}
QUICK = {"trials": {m: 2 for m in MODELS},
         "recency_iters": 200, "max_iters": 200, "fit_rows": 20_000}

STEPS = ["load + clean", "build fit/val frames",
         *[f"recency f={f:g}" for f in RECENCY_FACTORS],
         "optuna LightGBM", "optuna XGBoost", "optuna CatBoost", "weights", "write params"]


# --- search spaces -------------------------------------------------------------
def _suggest(name: str, t: optuna.Trial) -> dict:
    if name == "CatBoost":
        return {
            "depth": t.suggest_int("depth", 6, 10),
            "learning_rate": t.suggest_float("learning_rate", 0.02, 0.1, log=True),
            "l2_leaf_reg": t.suggest_float("l2_leaf_reg", 1, 10, log=True),
            "random_strength": t.suggest_float("random_strength", 0, 2),
            "bagging_temperature": t.suggest_float("bagging_temperature", 0, 1),
        }
    if name == "LightGBM":
        return {
            "num_leaves": t.suggest_int("num_leaves", 31, 255),
            "learning_rate": t.suggest_float("learning_rate", 0.02, 0.1, log=True),
            "min_child_samples": t.suggest_int("min_child_samples", 10, 100),
            "subsample": t.suggest_float("subsample", 0.6, 1.0),
            "colsample_bytree": t.suggest_float("colsample_bytree", 0.5, 1.0),
            "reg_lambda": t.suggest_float("reg_lambda", 0, 5),
        }
    return {
        "max_depth": t.suggest_int("max_depth", 6, 12),
        "learning_rate": t.suggest_float("learning_rate", 0.02, 0.1, log=True),
        "min_child_weight": t.suggest_int("min_child_weight", 1, 20),
        "subsample": t.suggest_float("subsample", 0.6, 1.0),
        "colsample_bytree": t.suggest_float("colsample_bytree", 0.5, 1.0),
        "reg_lambda": t.suggest_float("reg_lambda", 0, 5),
    }


def _finalise(name: str, params: dict, iterations: int) -> dict:
    """Adds what the search does not suggest: LightGBM needs subsample_freq 1
    for subsample to take effect, and every model needs its iteration count."""
    out = dict(params)
    if name == "LightGBM":
        out["subsample_freq"] = 1 if out["subsample"] < 1 else 0
    out[ITER_KEY[name]] = int(iterations)
    return out


# --- one model, early stopped on validation -----------------------------------
def _early_fit(name: str, params: dict, d: dict, w, max_iters: int):
    """Fits one model with early stopping on the val frame. Returns (model, iterations)."""
    model = tm.build_models(iterations=max_iters, overrides={name: params})[name]
    y_val = d["y_val_log"]
    if name == "CatBoost":
        model.fit(d["X_fit_raw"], d["y_fit"], sample_weight=w,
                  eval_set=(d["X_val_raw"], y_val), early_stopping_rounds=PATIENCE)
        return model, model.get_best_iteration() + 1
    if name == "LightGBM":
        model.fit(d["X_fit_cat"], d["y_fit"], sample_weight=w, categorical_feature=CATEGORICAL,
                  eval_X=d["X_val_cat"], eval_y=y_val, eval_metric="l1",
                  callbacks=[lgb.early_stopping(PATIENCE, verbose=False)])
        return model, model.best_iteration_ or max_iters
    model.set_params(early_stopping_rounds=PATIENCE, eval_metric="mae")
    model.fit(d["X_fit_cat"], d["y_fit"], sample_weight=w,
              eval_set=[(d["X_val_cat"], y_val)], verbose=False)
    return model, model.best_iteration + 1


def _val_mdape(name: str, model, d: dict) -> float:
    X = d["X_val_raw"] if name == "CatBoost" else d["X_val_cat"]
    pred = to_price(model.predict(X), d["area_val"])
    return tm.metrics(d["y_val"], pred)["MdAPE"]


# --- stages ----------------------------------------------------------------------
def _prepare(frames: dict, fit_rows: int | None) -> dict:
    fit = frames["fit_frame"]
    if fit_rows and len(fit) > fit_rows:
        fit = fit.sample(fit_rows, random_state=SEED)
    val = frames["val_frame"]
    categories = {c: sorted(frames["train_all"][c].unique()) for c in CATEGORICAL}
    X_fit_raw, X_val_raw = fit[FEATURES], val[FEATURES]
    return {
        "fit_frame": fit,
        "y_fit": log_ppsqm(fit),
        "y_val_log": log_ppsqm(val),
        "y_val": val[TARGET].to_numpy(dtype=float),
        "area_val": val["area_sqm"].to_numpy(dtype=float),
        "X_fit_raw": X_fit_raw,
        "X_val_raw": X_val_raw,
        "X_fit_cat": tm.as_categorical(X_fit_raw, categories),
        "X_val_cat": tm.as_categorical(X_val_raw, categories),
    }


def _recency(d: dict, iters: int, progress: Progress) -> tuple[float, dict]:
    scores = {}
    for f in RECENCY_FACTORS:
        progress.start(f"recency f={f:g}")
        model = tm.build_models(iterations=iters)["LightGBM"]
        model.fit(d["X_fit_cat"], d["y_fit"], sample_weight=tm.sample_weights(d["fit_frame"], recent=f),
                  categorical_feature=CATEGORICAL)
        scores[f"{f:g}"] = _val_mdape("LightGBM", model, d)
        progress.done(note=f"val MdAPE {scores[f'{f:g}']:.2f}")
        print(f"recency f={f:g}: LightGBM val MdAPE {scores[f'{f:g}']:.2f}%", flush=True)
    best = min(RECENCY_FACTORS, key=lambda f: scores[f"{f:g}"])
    return best, scores


def _optimise(name: str, d: dict, factor: float, cfg: dict, db: Path, progress: Progress) -> dict:
    n_trials = cfg["trials"][name]
    study = optuna.create_study(
        study_name=f"{name}-f{factor:g}", storage=f"sqlite:///{db.as_posix()}",
        direction="minimize", sampler=optuna.samplers.TPESampler(seed=SEED), load_if_exists=True)
    w = tm.sample_weights(d["fit_frame"], recent=factor)

    def objective(trial: optuna.Trial) -> float:
        params = _finalise(name, _suggest(name, trial), cfg["max_iters"])
        model, iterations = _early_fit(name, params, d, w, cfg["max_iters"])
        mdape = _val_mdape(name, model, d)
        trial.set_user_attr("iterations", iterations)
        print(f"  {name} trial {trial.number}: val MdAPE {mdape:.2f}%  iterations {iterations}", flush=True)
        return mdape

    def on_trial(study: optuna.Study, _trial) -> None:
        progress.update(len(study.trials) / n_trials, note=f"best MdAPE {study.best_value:.2f}")

    study.optimize(objective, n_trials=max(0, n_trials - len(study.trials)), callbacks=[on_trial])
    best = study.best_trial
    iterations = int(best.user_attrs["iterations"])
    return {"params": _finalise(name, study.best_params, iterations), "iterations": iterations,
            "val_mdape": float(study.best_value), "trials": len(study.trials)}


def _weights(d: dict, tuned: dict, factor: float, progress: Progress) -> tuple[str, dict]:
    progress.start("weights")
    w = tm.sample_weights(d["fit_frame"], recent=factor)
    models = {}
    for name, t in tuned.items():
        models[name] = tm.build_models(overrides={name: t["params"]})[name]
        tm.fit_all({name: models[name]}, d["X_fit_raw"], d["X_fit_cat"], d["y_fit"], sample_weight=w)
    val_pred = tm.predict_prices(models, d["X_val_raw"], d["X_val_cat"], d["area_val"])
    results = {}
    for metric in ("R2", "MdAPE"):
        weights, score = tm.pick_weights(val_pred, d["y_val"], metric=metric)
        blend = sum(weights[n] * val_pred[n] for n in weights)
        results[metric] = {"weights": weights, "score": float(score),
                           "val_mdape": tm.metrics(d["y_val"], blend)["MdAPE"]}
        print(f"weights by {metric}: {weights}  val MdAPE {results[metric]['val_mdape']:.2f}%", flush=True)
    chosen = min(("R2", "MdAPE"), key=lambda m: results[m]["val_mdape"])
    progress.done(note=f"metric {chosen}")
    return chosen, results


# --- entry points ------------------------------------------------------------------
def run(df: pd.DataFrame, *, quick: bool, out_dir: Path, progress: Progress | None = None) -> dict:
    """Runs the three stages on cleaned listings and writes the tuned params JSON."""
    cfg = QUICK if quick else FULL
    progress = progress or Progress(STEPS)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    progress.start("build fit/val frames")
    d = _prepare(tm.build_frames(df, with_test=False), cfg["fit_rows"])
    progress.done()

    factor, recency = _recency(d, cfg["recency_iters"], progress)

    db = out_dir / ("optuna.quick.db" if quick else "optuna.db")
    if quick:
        db.unlink(missing_ok=True)
    tuned = {}
    for name in ("LightGBM", "XGBoost", "CatBoost"):
        progress.start(f"optuna {name}")
        tuned[name] = _optimise(name, d, factor, cfg, db, progress)
        progress.done(note=f"best val MdAPE {tuned[name]['val_mdape']:.2f}")

    chosen, weight_results = _weights(d, tuned, factor, progress)

    progress.start("write params")
    result = {
        "overrides": {n: t["params"] for n, t in tuned.items()},
        "recent_weight": factor,
        "weight_metric": chosen,
        "val": {
            "recency": recency,
            "optuna": {n: {"val_mdape": t["val_mdape"], "iterations": t["iterations"],
                           "trials": t["trials"]} for n, t in tuned.items()},
            "weights": weight_results,
            "quick": quick,
        },
    }
    path = out_dir / ("tuned_params.quick.json" if quick else "tuned_params.json")
    path.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    progress.done(note=str(path.name))
    print(f"saved {path}", flush=True)
    return result


def main(argv: list[str] | None = None) -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    quick = "--quick" in (sys.argv[1:] if argv is None else argv)
    progress = Progress(STEPS)
    progress.start("load + clean")
    df, _ = clean(load_raw())
    progress.done()
    run(df, quick=quick, out_dir=tm.OUT, progress=progress)


if __name__ == "__main__":
    main()
