"""Optuna search for structural hyperparameters, scored on an inner holdout.

The holdout is carved out of the FIT frame only (TEST_YEARS rows of it). Val and
test rows are never read here. Results go to models/tuned_params.json, which the
`tuned` config in evaluate.py picks up.

Only dimensions that take effect are searched:
- CatBoost: `subsample` (0.5-1.0), not `bagging_temperature`. CatBoost 1.2.10
  defaults to bootstrap_type=MVS, which silently ignores bagging_temperature;
  MVS uses `subsample`, so the default bootstrap is kept.
- LightGBM: `subsample` only works with `subsample_freq` > 0 (bagging_freq
  defaults to 0), so trials and the emitted params fix `subsample_freq=1`.

How to run (from the ml folder):
    .venv\\Scripts\\python tune.py --trials 40 --timeout 2700
    .venv\\Scripts\\python tune.py --quick      (writes tuned_params_quick.json)
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime

import lightgbm
import numpy as np
import optuna
import pandas as pd
from catboost import CatBoostRegressor
from lightgbm import LGBMRegressor
from xgboost import XGBRegressor

from evaluate import BEST, CONFIGS, prepare
from prepare_data import CATEGORICAL, TEST_YEARS, log_ppsqm
from progress import Progress
from train_models import OUT, SEED, as_categorical

MODELS = ("CatBoost", "LightGBM", "XGBoost")
TRIAL_ROWS = 50_000
TRIAL_LR = 0.1
TRIAL_CAP = 3_000
PATIENCE = 100
# LightGBM ignores `subsample` unless `subsample_freq` > 0 (bagging_freq defaults to 0),
# so it is fixed here, emitted with the tuned params, and carried into final training.
LGBM_SUBSAMPLE_FREQ = 1


def inner_split(fit_frame: pd.DataFrame, frac: float = 0.15,
                seed: int = 7) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Holdout = random `frac` of the fit frame's TEST_YEARS rows. Train = every other fit row."""
    candidates = np.flatnonzero(fit_frame["year"].isin(TEST_YEARS).to_numpy())
    n = round(frac * len(candidates))
    rng = np.random.default_rng(seed)
    chosen = rng.choice(candidates, size=n, replace=False)
    mask = np.zeros(len(fit_frame), dtype=bool)
    mask[chosen] = True
    return fit_frame[~mask], fit_frame[mask]


def _suggest(name: str, trial: optuna.Trial) -> dict:
    if name == "CatBoost":
        return {
            "depth": trial.suggest_int("depth", 6, 10),
            "l2_leaf_reg": trial.suggest_float("l2_leaf_reg", 1, 10, log=True),
            "random_strength": trial.suggest_float("random_strength", 0, 2),
            "subsample": trial.suggest_float("subsample", 0.5, 1.0),
        }
    if name == "LightGBM":
        return {
            "num_leaves": trial.suggest_int("num_leaves", 31, 255),
            "min_child_samples": trial.suggest_int("min_child_samples", 10, 100),
            "subsample": trial.suggest_float("subsample", 0.6, 1.0),
            "colsample_bytree": trial.suggest_float("colsample_bytree", 0.5, 1.0),
            "reg_lambda": trial.suggest_float("reg_lambda", 1e-3, 10, log=True),
        }
    if name == "XGBoost":
        return {
            "max_depth": trial.suggest_int("max_depth", 6, 12),
            "min_child_weight": trial.suggest_float("min_child_weight", 1, 20),
            "subsample": trial.suggest_float("subsample", 0.6, 1.0),
            "colsample_bytree": trial.suggest_float("colsample_bytree", 0.5, 1.0),
            "reg_lambda": trial.suggest_float("reg_lambda", 1e-3, 10, log=True),
        }
    raise ValueError(f"unknown model: {name}")


def _train_and_score(name: str, params: dict, X_tr, y_tr, X_ho, y_ho) -> float:
    """Fit one trial model with early stopping on the holdout; return holdout MAE."""
    if name == "CatBoost":
        model = CatBoostRegressor(
            iterations=TRIAL_CAP, learning_rate=TRIAL_LR, loss_function="MAE",
            random_seed=SEED, verbose=False, cat_features=CATEGORICAL, **params)
        model.fit(X_tr, y_tr, eval_set=(X_ho, y_ho), early_stopping_rounds=PATIENCE)
        pred = model.predict(X_ho)
    elif name == "LightGBM":
        model = LGBMRegressor(
            n_estimators=TRIAL_CAP, learning_rate=TRIAL_LR, objective="regression_l1",
            random_state=SEED, verbose=-1, subsample_freq=LGBM_SUBSAMPLE_FREQ, **params)
        model.fit(X_tr, y_tr, eval_X=X_ho, eval_y=y_ho,
                  callbacks=[lightgbm.early_stopping(PATIENCE, verbose=False)])
        pred = model.predict(X_ho, num_iteration=model.best_iteration_)
    else:
        model = XGBRegressor(
            n_estimators=TRIAL_CAP, learning_rate=TRIAL_LR, objective="reg:absoluteerror",
            random_state=SEED, enable_categorical=True, tree_method="hist", **params)
        model.set_params(early_stopping_rounds=PATIENCE)
        model.fit(X_tr, y_tr, eval_set=[(X_ho, y_ho)], verbose=False)
        pred = model.predict(X_ho, iteration_range=(0, model.best_iteration + 1))
        model.set_params(early_stopping_rounds=None)
    return float(np.mean(np.abs(np.asarray(pred, dtype=float) - np.asarray(y_ho, dtype=float))))


def tune_study(name: str, X_tr, y_tr, X_ho, y_ho, n_trials: int, timeout_s: int,
               progress: Progress | None) -> tuple[dict, float]:
    """Run the Optuna search. Returns (best structural params, best holdout MAE)."""
    optuna.logging.set_verbosity(optuna.logging.WARNING)
    if len(X_tr) > TRIAL_ROWS:
        idx = np.random.default_rng(SEED).choice(len(X_tr), size=TRIAL_ROWS, replace=False)
        X_tr, y_tr = X_tr.iloc[idx], np.asarray(y_tr)[idx]

    def objective(trial: optuna.Trial) -> float:
        return _train_and_score(name, _suggest(name, trial), X_tr, y_tr, X_ho, y_ho)

    def on_trial(study: optuna.Study, trial: optuna.trial.FrozenTrial) -> None:
        if progress is not None:
            done = len(study.trials)
            progress.update(done / n_trials, note=f"best MAE {study.best_value:.4f}")

    study = optuna.create_study(direction="minimize",
                                sampler=optuna.samplers.TPESampler(seed=42))
    study.optimize(objective, n_trials=n_trials, timeout=timeout_s, callbacks=[on_trial])
    params = dict(study.best_params)
    if name == "LightGBM":
        params["subsample_freq"] = LGBM_SUBSAMPLE_FREQ
    return params, float(study.best_value)


def tune_model(name: str, X_tr, y_tr, X_ho, y_ho, n_trials: int, timeout_s: int,
               progress: Progress | None) -> dict:
    """Objective: holdout MAE of log ppsqm. Returns the best structural params only."""
    params, _ = tune_study(name, X_tr, y_tr, X_ho, y_ho, n_trials, timeout_s, progress)
    return params


def main(argv: list[str] | None = None) -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--trials", type=int, default=40)
    parser.add_argument("--timeout", type=int, default=2700, help="seconds per model")
    parser.add_argument("--quick", action="store_true",
                        help="2 trials, 5,000-row sample, 120 s; writes tuned_params_quick.json")
    args = parser.parse_args(argv)

    trials, timeout, sample = args.trials, args.timeout, TRIAL_ROWS
    out_name = "tuned_params.json"
    if args.quick:
        trials, timeout, sample = 2, 120, 5_000
        out_name = "tuned_params_quick.json"

    config = CONFIGS[BEST]
    prep = prepare(config)
    fit_frame, categories, features = prep["fit_frame"], prep["categories"], prep["features"]
    train_part, holdout = inner_split(fit_frame)
    if args.quick:
        train_part = train_part.sample(n=min(sample, len(train_part)), random_state=SEED)

    X_tr_raw, y_tr = train_part[features], log_ppsqm(train_part)
    X_ho_raw, y_ho = holdout[features], log_ppsqm(holdout)
    X_tr_cat = as_categorical(X_tr_raw, categories)
    X_ho_cat = as_categorical(X_ho_raw, categories)

    progress = Progress(list(MODELS), stream=sys.stdout)
    result: dict = {}
    best_mae: dict = {}
    for name in MODELS:
        progress.start(name)
        if name == "CatBoost":
            Xa, Xb = X_tr_raw, X_ho_raw
        else:
            Xa, Xb = X_tr_cat, X_ho_cat
        params, mae = tune_study(name, Xa, y_tr, Xb, y_ho, trials, timeout, progress)
        result[name] = params
        best_mae[name] = mae
        progress.done(f"MAE {mae:.4f}")

    result["_meta"] = {
        "config": BEST,
        "n_trials": trials,
        "best_mae": best_mae,
        "timestamp": datetime.now().isoformat(timespec="seconds"),
    }
    path = OUT / out_name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(f"wrote {path}")


if __name__ == "__main__":
    main()
