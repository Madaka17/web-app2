"""Tests for the validation-only tuning experiment. Synthetic data only."""
from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

import tune_experiment as te
import train_models
from prepare_data import clean


def _synthetic(n: int = 2000, seed: int = 0) -> pd.DataFrame:
    """Condo listings across 2564-2569 with two snapshots and a pin each, so every
    fold (fit, val, cal, test) is populated and the recency stage has two snapshots."""
    rng = np.random.default_rng(seed)
    area = rng.uniform(30, 150, n)
    ppsqm = 120_000 * np.exp(rng.normal(0, 0.2, n))
    years = rng.choice([2564, 2565, 2566, 2567, 2568, 2569], n, p=[.1, .15, .15, .15, .2, .25])
    districts = rng.choice(["คลองเตย", "สวนหลวง", "อ่อนนุช"], n)
    return pd.DataFrame({
        "collateral_type": ["ห้องชุด (คอนโดมิเนียม)"] * n,
        "province": ["กรุงเทพมหานคร"] * n,
        "district": districts,
        "sub_district": districts,
        "appraisal_value": area * ppsqm,
        "area_sqm": area,
        "n_units": [1] * n,
        "year": years,
        "parent_case_id": [str(i) for i in range(n)],
        "latitude": 13.72 + rng.normal(0, 0.02, n),
        "longitude": 100.56 + rng.normal(0, 0.02, n),
        "snapshot": np.where(years == 2569, "2026-12-12", "2026-09-18"),
    })


@pytest.fixture(scope="module")
def df():
    out, _ = clean(_synthetic())
    return out


def test_tune_never_builds_test(df, monkeypatch, tmp_path):
    """The tuning run may score validation rows only: every frame handed to
    app_views must be a validation slice, and no test row may ever reach it."""
    seen = []
    real = train_models.app_views

    def spy(rows, ref):
        seen.append(rows)
        return real(rows, ref)

    monkeypatch.setattr(train_models, "app_views", spy)
    te.run(df, quick=True, out_dir=tmp_path)
    assert seen, "tuning should score the validation view"
    for rows in seen:
        # test rows come out of split() without a fold column; val rows carry fold == "val"
        assert "fold" in rows.columns
        assert set(rows["fold"]) == {"val"}


def test_quick_run_writes_tuned_params(df, tmp_path):
    result = te.run(df, quick=True, out_dir=tmp_path)
    written = json.loads((tmp_path / "tuned_params.quick.json").read_text(encoding="utf-8"))
    assert written == result
    assert set(written) >= {"overrides", "recent_weight", "weight_metric", "val"}
    assert set(written["overrides"]) == {"CatBoost", "LightGBM", "XGBoost"}
    assert written["weight_metric"] in {"R2", "MdAPE"}
    assert written["recent_weight"] in te.RECENCY_FACTORS
    # Every tuned parameter set must build a model the trainer accepts.
    train_models.build_models(overrides=written["overrides"])
