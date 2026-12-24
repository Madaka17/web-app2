"""Unit tests for district_adjust_experiment. No data is loaded and no bundle is read."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

import district_adjust_experiment as dae
from district_adjust_experiment import (
    CLIP, K_GRID, MIN_ROWS, PROTECTED_FILES, apply_factors, choose_k,
    cross_fit_adjusted, fit_factors, guard_output_path, output_name,
)


# --------------------------------------------------------------------------
# fit_factors
# --------------------------------------------------------------------------
def test_fit_factors_shrinks_median_log_ratio_by_n_over_n_plus_k():
    # 30 rows, every log(actual/pred) = log(1.10). With k=10 the shrink weight is
    # 30 / 40 = 0.75, so the factor is 1.10 ** 0.75 (independent literal check).
    log_ratio = np.full(30, np.log(1.10))
    keys = [("P", "D")] * 30
    factors = fit_factors(log_ratio, keys, k=10, min_rows=20, clip=(0.5, 2.0))
    assert factors[("P", "D")] == pytest.approx(1.10 ** 0.75, rel=1e-12)


def test_fit_factors_uses_median_not_mean():
    # Median of [0, 0, 0, 10] is 0 -> factor 1.0. The mean (2.5) would give e**2.5.
    log_ratio = np.array([0.0, 0.0, 0.0, 10.0])
    keys = [("P", "D")] * 4
    factors = fit_factors(log_ratio, keys, k=0, min_rows=1, clip=(0.5, 2.0))
    assert factors[("P", "D")] == pytest.approx(1.0)


def test_fit_factors_excludes_keys_below_min_rows():
    log_ratio = np.concatenate([np.full(30, np.log(1.05)), np.full(5, np.log(1.05))])
    keys = [("P", "BIG")] * 30 + [("P", "SMALL")] * 5
    factors = fit_factors(log_ratio, keys, k=0, min_rows=20, clip=(0.5, 2.0))
    assert ("P", "BIG") in factors
    assert ("P", "SMALL") not in factors


def test_fit_factors_excludes_none_key():
    log_ratio = np.full(50, np.log(1.05))
    keys = [None] * 50
    assert fit_factors(log_ratio, keys, k=0, min_rows=20, clip=(0.5, 2.0)) == {}


def test_fit_factors_clips_to_range():
    high = fit_factors(np.full(100, np.log(2.0)), [("P", "UP")] * 100,
                       k=0, min_rows=20, clip=(0.85, 1.15))
    low = fit_factors(np.full(100, np.log(0.5)), [("P", "DOWN")] * 100,
                      k=0, min_rows=20, clip=(0.85, 1.15))
    assert high[("P", "UP")] == pytest.approx(1.15)
    assert low[("P", "DOWN")] == pytest.approx(0.85)


def test_fit_factors_default_clip_constant_is_the_spec_range():
    assert CLIP == (0.85, 1.15)
    assert MIN_ROWS == 20
    assert K_GRID == (0, 10, 30, 100, 300)


# --------------------------------------------------------------------------
# apply_factors
# --------------------------------------------------------------------------
def test_apply_factors_multiplies_known_keys_and_defaults_others_to_one():
    pred = np.array([100.0, 200.0, 300.0, 400.0])
    keys = [("P", "A"), ("P", "B"), None, ("P", "UNSEEN")]
    out = apply_factors(pred, keys, {("P", "A"): 1.1, ("P", "B"): 0.9})
    np.testing.assert_allclose(out, [110.0, 180.0, 300.0, 400.0])


# --------------------------------------------------------------------------
# cross_fit_adjusted
# --------------------------------------------------------------------------
def test_cross_fit_row_is_independent_of_its_own_actual():
    # A row's out-of-fold adjustment is built from the other folds only, so changing
    # that row's own actual price must not change its adjusted prediction.
    rng = np.random.default_rng(0)
    n = 120
    pred = rng.uniform(100, 200, n)
    actual = pred * rng.uniform(0.9, 1.2, n)
    keys = [("P", f"D{i % 3}") for i in range(n)]
    base = cross_fit_adjusted(pred, actual, keys, k=0, min_rows=5,
                              clip=(0.5, 2.0), n_folds=5, seed=42)
    for i in (0, 37, 119):
        changed = actual.copy()
        changed[i] *= 1000.0
        out = cross_fit_adjusted(pred, changed, keys, k=0, min_rows=5,
                                 clip=(0.5, 2.0), n_folds=5, seed=42)
        assert out[i] == pytest.approx(base[i], rel=1e-12)


def test_cross_fit_applies_factor_fitted_on_other_folds_only():
    # All rows share one key. Every row's ratio is exactly 1.2, so any fold's factor
    # is 1.2 with k=0 and wide clip; the output must equal pred * 1.2 everywhere.
    n = 40
    pred = np.linspace(100, 200, n)
    actual = pred * 1.2
    keys = [("P", "ONE")] * n
    out = cross_fit_adjusted(pred, actual, keys, k=0, min_rows=5,
                             clip=(0.5, 2.0), n_folds=5, seed=42)
    np.testing.assert_allclose(out, pred * 1.2, rtol=1e-12)


def test_cross_fit_keeps_row_order_and_returns_unadjusted_when_no_key_qualifies():
    pred = np.array([10.0, 20.0, 30.0, 40.0, 50.0, 60.0])
    actual = pred * np.array([1.1, 0.9, 1.0, 1.3, 0.8, 1.0])
    keys = [("P", "A")] * 3 + [("P", "B")] * 3
    out = cross_fit_adjusted(pred, actual, keys, k=0, min_rows=100,
                             clip=(0.5, 2.0), n_folds=3, seed=42)
    np.testing.assert_allclose(out, pred)


# --------------------------------------------------------------------------
# choose_k
# --------------------------------------------------------------------------
def test_choose_k_tie_break_picks_larger_k():
    # No key reaches min_rows, so every K gives identical (unadjusted) predictions:
    # all MdAPEs tie and the larger K must win.
    rng = np.random.default_rng(1)
    pred = rng.uniform(100, 200, 60)
    actual = pred * rng.uniform(0.9, 1.1, 60)
    keys = [("P", "ONLY")] * 60
    k, table = choose_k(pred, actual, keys, grid=(0, 10, 30), min_rows=1000,
                        clip=CLIP, n_folds=5, seed=42)
    assert k == 30
    assert [row["K"] for row in table] == [0, 10, 30]


# --------------------------------------------------------------------------
# output path guard
# --------------------------------------------------------------------------
@pytest.mark.parametrize("name", ["ensemble.joblib", "metrics.json"])
def test_guard_refuses_protected_files(name):
    assert name in PROTECTED_FILES
    with pytest.raises(RuntimeError):
        guard_output_path(Path("models") / name)


def test_guard_allows_candidate_outputs():
    p = Path("models") / "district_adjust_metrics.quick.json"
    assert guard_output_path(p) == p


def test_output_name_uses_quick_suffix():
    assert output_name("district_factors", quick=False) == "district_factors.json"
    assert output_name("district_factors", quick=True) == "district_factors.quick.json"


def test_module_never_uses_protected_output_names():
    names = {output_name(s, q) for s in ("district_adjust_metrics", "district_factors")
             for q in (False, True)}
    assert not names & PROTECTED_FILES
    assert dae.OUT_STEMS == ("district_adjust_metrics", "district_factors")
