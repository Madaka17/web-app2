"""Tests for the Optuna tuning step (tune.py) and the `tuned` config loader."""
from __future__ import annotations

import json

import numpy as np
import pandas as pd

from prepare_data import CATEGORICAL, FEATURES, TEST_YEARS
from train_models import as_categorical

CATBOOST_KEYS = {"depth", "l2_leaf_reg", "random_strength", "subsample"}
LIGHTGBM_KEYS = {"num_leaves", "min_child_samples", "subsample", "colsample_bytree", "reg_lambda"}
# subsample_freq is fixed (not searched) so LightGBM's subsample actually takes effect.
LIGHTGBM_OUT_KEYS = LIGHTGBM_KEYS | {"subsample_freq"}


def _fit_frame(n_other: int = 200, n_test: int = 100) -> pd.DataFrame:
    rng = np.random.default_rng(0)
    other = pd.DataFrame({"year": rng.choice([2566, 2567, 2568], size=n_other)})
    recent = pd.DataFrame({"year": np.full(n_test, TEST_YEARS[0])})
    df = pd.concat([other, recent], ignore_index=True)
    df["x"] = rng.normal(size=len(df))
    return df


def _tiny(n: int = 300, seed: int = 1):
    rng = np.random.default_rng(seed)
    categories = {c: ["a", "b", "c"] for c in CATEGORICAL}
    df = pd.DataFrame({f: rng.normal(size=n) for f in FEATURES if f not in CATEGORICAL})
    for c in CATEGORICAL:
        df[c] = rng.choice(categories[c], size=n)
    X = as_categorical(df[FEATURES], categories)
    y = rng.normal(size=n)
    return X, y


def test_inner_split_disjoint_and_fit_only():
    from tune import inner_split

    fit = _fit_frame()
    train, holdout = inner_split(fit, frac=0.15, seed=7)

    assert set(train.index).isdisjoint(set(holdout.index))
    assert set(holdout.index) <= set(fit.index)
    assert set(train.index) <= set(fit.index)
    assert len(train) + len(holdout) == len(fit)
    assert holdout["year"].isin(TEST_YEARS).all()
    assert len(holdout) == round(0.15 * (fit["year"].isin(TEST_YEARS)).sum())


def test_tune_returns_space_keys():
    from tune import tune_model

    X, y = _tiny()
    Xtr, ytr, Xho, yho = X.iloc[:200], y[:200], X.iloc[200:], y[200:]
    params = tune_model("LightGBM", Xtr, ytr, Xho, yho, n_trials=2, timeout_s=60, progress=None)

    assert set(params) == LIGHTGBM_OUT_KEYS
    assert params["subsample_freq"] == 1


def test_catboost_returns_space_keys():
    from tune import tune_model

    X, y = _tiny()
    Xtr, ytr, Xho, yho = X.iloc[:200], y[:200], X.iloc[200:], y[200:]
    params = tune_model("CatBoost", Xtr, ytr, Xho, yho, n_trials=2, timeout_s=60, progress=None)

    assert set(params) == CATBOOST_KEYS


def test_tuned_params_loader_ignores_meta(tmp_path):
    from evaluate import tuned_params_from

    path = tmp_path / "tuned_params.json"
    path.write_text(json.dumps({
        "CatBoost": {"depth": 8},
        "LightGBM": {"num_leaves": 63},
        "XGBoost": {"max_depth": 7},
        "_meta": {"config": "features_v2", "n_trials": 40, "best_mae": {}, "timestamp": "t"},
    }), encoding="utf-8")

    assert tuned_params_from(path) == {
        "CatBoost": {"depth": 8},
        "LightGBM": {"num_leaves": 63},
        "XGBoost": {"max_depth": 7},
    }
    assert tuned_params_from(tmp_path / "missing.json") is None
