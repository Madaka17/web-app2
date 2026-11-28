"""Tests for per-type stacking of the base models' log-ppsqm predictions."""
from __future__ import annotations

import numpy as np
import pytest

from stacking import apply_stacker, fit_stacker

MODELS = ("CatBoost", "LightGBM", "XGBoost")


def _preds(n: int, seed: int) -> tuple[dict, np.ndarray]:
    rng = np.random.default_rng(seed)
    a = rng.normal(12.0, 0.5, n)
    b = rng.normal(12.0, 0.5, n)
    c = rng.normal(12.0, 0.5, n)
    y = 0.7 * a + 0.3 * b + rng.normal(0, 0.01, n)
    return {"CatBoost": a, "LightGBM": b, "XGBoost": c}, y


def test_weights_nonneg_sum_one():
    pred, y = _preds(1000, seed=1)
    types = np.array(["condo"] * 600 + ["house"] * 400)
    stacker = fit_stacker(pred, y, types)
    for weights in [stacker["global"], *stacker["by_type"].values()]:
        assert set(weights) == set(MODELS)
        assert all(w >= 0 for w in weights.values())
        assert sum(weights.values()) == pytest.approx(1.0)
        assert all(type(w) is float for w in weights.values())


def test_recovers_known_mix():
    pred, y = _preds(5000, seed=2)
    types = np.array(["condo"] * 5000)
    stacker = fit_stacker(pred, y, types)
    w = stacker["global"]
    assert abs(w["CatBoost"] - 0.7) < 0.05
    assert abs(w["LightGBM"] - 0.3) < 0.05
    assert abs(w["XGBoost"] - 0.0) < 0.05


def test_small_type_uses_global():
    pred, y = _preds(1000, seed=3)
    types = np.array(["condo"] * 900 + ["rare"] * 100)  # 'rare' below min_rows=200
    stacker = fit_stacker(pred, y, types)
    assert "rare" not in stacker["by_type"]
    assert "condo" in stacker["by_type"]

    rare_pred = {k: v[types == "rare"] for k, v in pred.items()}
    out = apply_stacker(stacker, rare_pred, types[types == "rare"])
    expected = sum(stacker["global"][m] * rare_pred[m] for m in MODELS)
    np.testing.assert_allclose(out, expected)


def test_degenerate_weights_fall_back_to_equal():
    # all predictions zero: nnls returns zero weights, so equal weights apply
    n = 300
    pred = {m: np.zeros(n) for m in MODELS}
    y = np.ones(n)
    stacker = fit_stacker(pred, y, np.array(["condo"] * n))
    for w in stacker["global"].values():
        assert w == pytest.approx(1 / 3)


def test_blend_weights_only_matches_the_old_sum():
    from stacking import blend_prices
    rng = np.random.default_rng(4)
    area = rng.uniform(30, 200, 50)
    per = {m: rng.uniform(1e6, 9e6, 50) for m in MODELS}
    weights = {"CatBoost": 0.5, "LightGBM": 0.3, "XGBoost": 0.2}
    types = np.array(["condo"] * 50)
    out = blend_prices(per, area, types, weights, None)
    expected = sum(weights[m] * per[m] for m in MODELS)
    np.testing.assert_allclose(out, expected)


def test_blend_stacker_picks_each_rows_type_weights():
    from stacking import blend_prices
    area = np.array([50.0, 50.0])
    types = np.array(["condo", "house"])
    per = {"CatBoost": np.array([5e6, 6e6]),
           "LightGBM": np.array([7e6, 8e6]),
           "XGBoost": np.array([9e6, 1e7])}
    stacker = {
        "global": {"CatBoost": 1 / 3, "LightGBM": 1 / 3, "XGBoost": 1 / 3},
        "by_type": {
            "condo": {"CatBoost": 1.0, "LightGBM": 0.0, "XGBoost": 0.0},
            "house": {"CatBoost": 0.0, "LightGBM": 0.0, "XGBoost": 1.0},
        },
    }
    out = blend_prices(per, area, types, weights={"CatBoost": 0.1, "LightGBM": 0.1, "XGBoost": 0.8},
                       stacker=stacker)
    np.testing.assert_allclose(out, [5e6, 1e7], rtol=1e-9)


def test_blend_stacker_unknown_type_uses_global():
    from stacking import blend_prices
    area = np.array([50.0])
    per = {"CatBoost": np.array([4e6]), "LightGBM": np.array([6e6]), "XGBoost": np.array([8e6])}
    stacker = {"global": {"CatBoost": 0.5, "LightGBM": 0.5, "XGBoost": 0.0},
               "by_type": {}}
    out = blend_prices(per, area, np.array(["never_seen"]), weights={"CatBoost": 1.0, "LightGBM": 0.0, "XGBoost": 0.0},
                       stacker=stacker)
    # geometric mean in log-ppsqm space, not the baht-space weights
    np.testing.assert_allclose(out, [np.sqrt(4e6 * 6e6)], rtol=1e-9)
