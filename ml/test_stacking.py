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
