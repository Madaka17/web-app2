from __future__ import annotations

import json

import numpy as np
import pytest
import pandas as pd

from decision import (
    ACCEPT_CONF,
    ACCEPT_HIT,
    ACCEPT_MDAPE,
    DEPTH_FULL,
    MIN_ACCEPT_ROWS,
    N_BOOT,
    MIN_SHARE,
    REJECT_HIT,
    SPREAD_FULL,
    components,
    confidence_features,
    decide,
    fit_thresholds,
    fit_type_threshold,
    screening,
    wqs,
)
from prepare_data import PROPERTY_TYPES


def _featured(sd=0.0, band=0.0, dt=0.0, n=1) -> pd.DataFrame:
    return pd.DataFrame({
        "sd_n": [float(sd)] * n,
        "band_n": [float(band)] * n,
        "dt_n": [float(dt)] * n,
    })


def test_constants_match_spec():
    assert SPREAD_FULL == 0.30
    assert DEPTH_FULL == 30
    assert ACCEPT_HIT == 80.0
    assert REJECT_HIT == 50.0
    assert MIN_SHARE == 0.05


def test_agreement_is_one_when_models_agree_and_zero_at_full_spread():
    ens = np.array([100.0])
    agree = components({"a": np.array([100.0]), "b": np.array([100.0])}, ens, _featured())
    assert agree["agreement"].iloc[0] == 1.0

    # spread = (130 - 100) / 100 = 0.30 -> full spread -> agreement 0.0
    full = components({"a": np.array([100.0]), "b": np.array([130.0])}, ens, _featured())
    assert full["agreement"].iloc[0] == 0.0

    # spread 0.15 -> halfway -> agreement 0.5
    half = components({"a": np.array([100.0]), "b": np.array([115.0])}, ens, _featured())
    assert abs(half["agreement"].iloc[0] - 0.5) < 1e-9


def test_components_have_expected_columns():
    comp = components({"a": np.array([100.0])}, np.array([100.0]), _featured())
    assert list(comp.columns) == ["agreement", "local", "size", "district"]


def test_depth_components_saturate_at_30_and_are_zero_for_empty():
    ens = np.array([100.0])
    pm = {"a": np.array([100.0])}

    empty = components(pm, ens, _featured(sd=0, band=0, dt=0))
    assert empty["local"].iloc[0] == 0.0
    assert empty["size"].iloc[0] == 0.0
    assert empty["district"].iloc[0] == 0.0

    at_full = components(pm, ens, _featured(sd=30, band=30, dt=30))
    assert at_full["local"].iloc[0] == 1.0
    assert at_full["size"].iloc[0] == 1.0
    assert at_full["district"].iloc[0] == 1.0

    beyond = components(pm, ens, _featured(sd=300, band=300, dt=300))
    assert beyond["local"].iloc[0] == 1.0


def test_wqs_is_mean_of_four_components_in_unit_range():
    comp = pd.DataFrame({
        "agreement": [1.0, 0.0],
        "local": [0.5, 0.0],
        "size": [0.5, 1.0],
        "district": [0.0, 1.0],
    })
    score = wqs(comp)
    assert isinstance(score, np.ndarray)
    assert np.allclose(score, [0.5, 0.5])
    assert np.all((score >= 0.0) & (score <= 1.0))


def test_fit_thresholds_accept_group_meets_target():
    # score uniform 0..1, ape = 40 * (1 - score): within-20 means ape <= 20, i.e. score >= 0.5
    score = np.linspace(0.0, 1.0, 1001)
    ape = 40.0 * (1.0 - score)
    result = fit_thresholds(score, ape)

    assert result["n"] == 1001
    assert result["alpha"] is not None
    # smallest cut where accepted within-20 reaches 80%: 0.38 (0.37 gives 79.4%)
    assert abs(result["alpha"] - 0.38) < 1e-6
    assert np.mean(ape[score >= 0.37] <= 20.0) * 100 < ACCEPT_HIT

    accepted = score >= result["alpha"]
    assert accepted.mean() >= MIN_SHARE
    assert np.mean(ape[accepted] <= 20.0) * 100 >= ACCEPT_HIT

    # largest candidate below alpha that still holds >= 5% of rows
    assert result["beta"] is not None
    assert abs(result["beta"] - 0.37) < 1e-6


def test_fit_thresholds_returns_none_when_target_unreachable():
    score = np.linspace(0.0, 1.0, 200)
    ape = np.full_like(score, 50.0)
    result = fit_thresholds(score, ape)

    assert result["alpha"] is None
    labels = decide(score, result["alpha"], result["beta"])
    assert "accept" not in set(labels)
    assert json.loads(json.dumps(result)) == result


def test_decide_three_way_boundaries():
    assert list(decide(np.array([0.1, 0.5, 0.9]), alpha=0.8, beta=0.3)) == [
        "reject",
        "defer",
        "accept",
    ]
    # boundaries: score == alpha is accept, score == beta is defer
    assert list(decide(np.array([0.8, 0.3]), alpha=0.8, beta=0.3)) == ["accept", "defer"]


def test_decide_with_none_thresholds_defers_everything():
    labels = decide(np.array([0.1, 0.5, 0.9]), alpha=None, beta=None)
    assert list(labels) == ["defer", "defer", "defer"]


def test_screening_reports_each_present_label():
    labels = np.array(["accept", "accept", "defer", "reject"])
    pred = np.array([110.0, 90.0, 150.0, 50.0])
    actual = np.array([100.0, 100.0, 100.0, 100.0])
    # ape = 10, 10, 50, 50

    report = screening(labels, pred, actual)

    assert set(report) == {"accept", "defer", "reject"}
    assert report["accept"]["n"] == 2
    assert report["accept"]["share_pct"] == 50.0
    assert report["accept"]["MdAPE"] == 10.0
    assert report["accept"]["within_20pct"] == 100.0

    assert report["defer"]["share_pct"] == 25.0
    assert report["defer"]["MdAPE"] == 50.0
    assert report["defer"]["within_20pct"] == 0.0

    assert report["reject"]["share_pct"] == 25.0
    assert report["reject"]["within_20pct"] == 0.0

    assert sum(v["share_pct"] for v in report.values()) == 100.0


def test_screening_omits_labels_not_present():
    report = screening(
        np.array(["accept", "accept"]),
        np.array([100.0, 100.0]),
        np.array([100.0, 100.0]),
    )
    assert set(report) == {"accept"}


def test_fit_thresholds_alpha_none_when_only_qualifying_group_is_under_share_gate():
    # only the top 3% of rows are within 20%; any group holding >= 5% of rows
    # has at most 60% within-20, so no candidate reaches 80% with the share gate met
    score = np.linspace(0.0, 1.0, 1000)
    ape = np.where(score >= 0.97, 5.0, 50.0)
    result = fit_thresholds(score, ape)
    assert result["alpha"] is None


def test_fit_thresholds_beta_none_when_low_scores_are_accurate():
    # every row is within 20%, so no low-score group can sit at or below 50% within-20
    score = np.linspace(0.0, 1.0, 1000)
    ape = np.full_like(score, 10.0)
    result = fit_thresholds(score, ape)
    assert result["alpha"] is not None
    assert result["beta"] is None


def test_fit_thresholds_empty_input_returns_none_thresholds():
    result = fit_thresholds(np.array([]), np.array([]))
    assert result == {"alpha": None, "beta": None, "n": 0}


# --- calibrate.fit_decision / score_decision (stubbed per-model prices) ---

import calibrate  # noqa: E402
from prepare_data import TARGET  # noqa: E402


def _cal_frame(n=400) -> pd.DataFrame:
    """Two property types; actual = 100, the single model predicts 100 for the
    first half (accurate, high depth) and 150 for the second (inaccurate, shallow)."""
    half = n // 2
    return pd.DataFrame({
        "collateral_type": ["คอนโด"] * half + ["ที่ดิน"] * (n - half),
        TARGET: [100.0] * n,
        "area_sqm": [50.0] * n,
        "sd_n": [30.0] * half + [0.0] * (n - half),
        "band_n": [30.0] * half + [0.0] * (n - half),
        "dt_n": [30.0] * half + [0.0] * (n - half),
    })


@pytest.fixture
def stub_prices(monkeypatch):
    def fake_each(bundle, featured):
        pred = np.where(featured["sd_n"].to_numpy() > 0, 100.0, 150.0)
        return {"a": pred, "b": pred}
    monkeypatch.setattr(calibrate, "predict_each", fake_each)
    return {"weights": {"a": 0.5, "b": 0.5}}


def test_fit_decision_is_one_pair_for_the_whole_view(stub_prices):
    cal = _cal_frame()
    out = calibrate.fit_decision(stub_prices, cal)
    assert set(out) == {"__default__"}
    seg = out["__default__"]
    assert set(seg) == {"alpha", "beta", "n"}
    assert seg["n"] == len(cal)
    for k in ("alpha", "beta"):
        assert seg[k] is None or 0.0 <= seg[k] <= 1.0


def test_score_decision_screens_global_labels_per_type(stub_prices):
    cal, test = _cal_frame(), _cal_frame()
    decision = calibrate.fit_decision(stub_prices, cal)
    report = calibrate.score_decision(stub_prices, decision, test)
    assert set(report) == set(calibrate._masks(test))
    assert "__default__" in report and "คอนโด" in report
    for seg, labels in report.items():
        assert set(labels) <= {"accept", "defer", "reject"}
        for stats in labels.values():
            assert set(stats) == {"n", "share_pct", "MdAPE", "within_20pct"}


def test_fit_confidence_view_thresholds_per_type_on_half_b(stub_prices):
    # 1,200 rows: each half holds 300 per type, enough for per-type thresholds
    cal = _cal_frame(n=1200)
    pipe, thresholds = calibrate.fit_confidence_view(stub_prices, cal)
    assert set(thresholds) == {"__default__", *PROPERTY_TYPES}
    for seg in thresholds.values():
        assert set(seg) == {"alpha", "beta", "n", "accept_share", "accept_mdape", "accept_mdape_p80"}

    report = calibrate.score_decision_v2(stub_prices, pipe, thresholds, _cal_frame(n=1200))
    assert set(report) == set(calibrate._masks(_cal_frame(n=1200)))
    for labels in report.values():
        assert set(labels) <= {"accept", "defer", "reject"}


def test_fit_confidence_view_small_type_never_falls_back(stub_prices):
    # 1,200 rows, then the last 40 rows are re-labelled as a second type, so
    # half B (odd rows) holds about 20 of it: too few to pass MIN_ACCEPT_ROWS.
    # That type must still get its own threshold with alpha None, not fall
    # back to __default__.
    cal = _cal_frame(n=1200)
    small = PROPERTY_TYPES[1]
    cal.loc[cal.index[-40:], "collateral_type"] = small
    _, thresholds = calibrate.fit_confidence_view(stub_prices, cal)

    assert set(thresholds) == {"__default__", *PROPERTY_TYPES}
    assert thresholds[small]["alpha"] is None
    assert thresholds[small]["accept_share"] == 0.0


def _confidence_frame(n=4) -> pd.DataFrame:
    return pd.DataFrame({
        "collateral_type": [PROPERTY_TYPES[0]] * n,
        "knn_iqr": [0.1] * n,
        "proj_n": [5.0] * n,
        "knn_dist_m": [120.0] * n,
        "comp_n": [3.0] * n,
        "bedrooms": [2.0] * n,
        "building_age": [-1.0] * n,
        "project_key": [None] * n,
        "sd_n": [30.0] * n,
        "band_n": [30.0] * n,
        "dt_n": [30.0] * n,
    })


from score_listings import body_for  # noqa: E402


def _row(**over) -> dict:
    row = {
        "listing_id": "L1",
        "property_type": "คอนโด",
        "bedrooms": 2,
        "bathrooms": None,
        "area_sqm": 50.0,
        "land_sqwa": None,
        "latitude": 13.7,
        "longitude": 100.6,
    }
    row.update(over)
    return row


def test_body_for_skips_unpriceable_rows():
    assert body_for(_row(property_type="สำนักงาน")) is None
    assert body_for(_row(area_sqm=None, land_sqwa=None)) is None
    assert body_for(_row(latitude=15.0)) is None

    body = body_for(_row(area_sqm=5.0))
    assert body is not None
    assert body["propertyType"] == "condo"
    assert body["area"] == 10
    assert body["nUnits"] == 1
    assert body["year"] == 2569
    assert body["bedrooms"] == 2
    assert "bathrooms" not in body
    assert body["lat"] == 13.7
    assert body["lng"] == 100.6


# --- per-type <=10% MdAPE thresholds and the learned P(error <= 10%) ---


def test_accept_constants_match_spec():
    assert ACCEPT_MDAPE == 10.0
    assert MIN_ACCEPT_ROWS == 50
    assert ACCEPT_CONF == 0.8
    assert N_BOOT == 200


def test_fit_type_threshold_hits_target():
    # p uniform on [0, 1]; ape = 30 * (1 - p). The bootstrap margin pushes the
    # cut above the plain-median cut of 1/3, so the accepted share falls a
    # little below 2/3.
    p = np.linspace(0.0, 1.0, 1000)
    ape = 30.0 * (1.0 - p)
    result = fit_type_threshold(p, ape)

    assert result["n"] == 1000
    assert result["alpha"] is not None
    accepted = p >= result["alpha"]
    assert np.median(ape[accepted]) <= ACCEPT_MDAPE
    assert 0.55 <= result["accept_share"] <= 2 / 3 + 0.01
    assert abs(result["accept_mdape"] - np.median(ape[accepted])) < 1e-9
    assert result["accept_mdape"] <= ACCEPT_MDAPE
    assert result["accept_mdape_p80"] <= ACCEPT_MDAPE


def test_fit_type_threshold_margin_rejects_lucky_small_slice():
    # Seed 3 gives 60 rows with ape ~ U(0, 20). On the full slice the plain
    # median is 9.964 (<= 10) but the bootstrap 80th percentile of the median
    # is 11.67 (> 10), so the margin must reject the whole slice. Any sub-slice
    # that still passes must carry a p80 within the target.
    rng = np.random.default_rng(3)
    ape = rng.uniform(0.0, 20.0, 60)
    p = np.linspace(0.0, 1.0, 60)
    assert np.median(ape) <= ACCEPT_MDAPE
    result = fit_type_threshold(p, ape)

    if result["alpha"] is not None:
        assert result["accept_mdape_p80"] <= ACCEPT_MDAPE
    assert result == fit_type_threshold(p, ape)


def test_fit_type_threshold_deterministic():
    rng = np.random.default_rng(7)
    p = rng.uniform(0.0, 1.0, 300)
    ape = rng.uniform(0.0, 25.0, 300)
    assert fit_type_threshold(p, ape) == fit_type_threshold(p, ape)


def test_fit_type_threshold_none_when_unreachable():
    p = np.linspace(0.0, 1.0, 200)
    ape = np.full_like(p, 25.0)
    result = fit_type_threshold(p, ape)

    assert result["alpha"] is None
    assert result["accept_share"] == 0.0
    assert result["accept_mdape"] is None


def test_fit_type_threshold_min_rows():
    p = np.linspace(0.0, 1.0, 20)
    ape = np.zeros(20)
    result = fit_type_threshold(p, ape)
    assert result["alpha"] is None


def _confidence_frame(n=4) -> pd.DataFrame:
    return pd.DataFrame({
        "collateral_type": [PROPERTY_TYPES[0]] * n,
        "knn_iqr": [0.1] * n,
        "proj_n": [5.0] * n,
        "knn_dist_m": [120.0] * n,
        "comp_n": [3.0] * n,
        "bedrooms": [2.0] * n,
        "building_age": [-1.0] * n,
        "project_key": [None] * n,
        "sd_n": [30.0] * n,
        "band_n": [30.0] * n,
        "dt_n": [30.0] * n,
    })


def test_confidence_features_columns():
    featured = _confidence_frame()
    comp = components({"a": np.full(4, 100.0)}, np.full(4, 100.0), featured)
    X = confidence_features(comp, featured)

    expected = [
        "agreement", "local", "size", "district",
        "log1p(proj_n)", "knn_iqr", "log1p(knn_dist_m)", "log1p(comp_n)",
        "n_known_facts",
    ] + [f"collateral_{t}" for t in PROPERTY_TYPES]
    assert list(X.columns) == expected
    assert X.index.equals(featured.index)
    assert X["collateral_" + PROPERTY_TYPES[0]].tolist() == [1, 1, 1, 1]


def test_confidence_features_counts_known_facts_and_tolerates_missing_columns():
    # bedrooms known; building_age -1 and project_key None are unknown;
    # land_sqwa and floors are absent from the frame: 1 known fact in all.
    featured = _confidence_frame(n=1)
    comp = components({"a": np.full(1, 100.0)}, np.full(1, 100.0), featured)
    X = confidence_features(comp, featured)
    assert X["n_known_facts"].iloc[0] == 1

    featured["land_sqwa"] = [50.0]
    featured["floors"] = [np.nan]
    X = confidence_features(comp, featured)
    assert X["n_known_facts"].iloc[0] == 2
