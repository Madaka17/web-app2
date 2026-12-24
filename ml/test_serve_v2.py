"""A bundle trained on prepare_data.FEATURES serves through api._predict_each."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

import api
from decision import components, confidence_features, fit_confidence
from prepare_data import (
    CATEGORICAL, DATA_DIR, EXTRA_V2, EXTRA_V4, FEATURES, add_features, build_reference, build_training_frame,
    clean, load_raw, log_ppsqm, split,
)
from train_models import as_categorical, build_models, fit_all


@pytest.fixture(scope="module")
def tiny_bundle_and_rows():
    if not (DATA_DIR / "dotproperty_listings.csv").exists():
        pytest.skip("needs the scraped CSVs in Data/, which are not in the repo")
    df, _ = clean(load_raw().sample(1500, random_state=1).reset_index(drop=True))
    train_all, _ = split(df)
    fit_rows = train_all[train_all.fold == "fit"].head(400)
    val_rows = train_all[train_all.fold == "val"].head(20)
    categories = {c: sorted(train_all[c].unique()) for c in CATEGORICAL}
    fit_frame = build_training_frame(fit_rows)
    ref = build_reference(fit_rows)
    X = fit_frame[FEATURES]
    models = build_models(iterations=20)
    fit_all(models, X, as_categorical(X, categories), log_ppsqm(fit_frame))
    bundle = {
        "models": models,
        "features": list(FEATURES),
        "categories": categories,
        "reference": ref,
        "weights": {"CatBoost": 0.34, "LightGBM": 0.33, "XGBoost": 0.33},
    }
    return bundle, val_rows


def test_bundle_trained_on_features_serves_through_predict_each(tiny_bundle_and_rows, monkeypatch):
    bundle, val_rows = tiny_bundle_and_rows
    assert bundle["features"][-len(EXTRA_V2 + EXTRA_V4):] == list(EXTRA_V2 + EXTRA_V4)
    monkeypatch.setattr(api, "BUNDLE", bundle)
    featured = add_features(val_rows, bundle["reference"])
    per_model = api._predict_each(featured)
    assert set(per_model) == {"CatBoost", "LightGBM", "XGBoost"}
    values = np.array(list(per_model.values()), dtype=float)
    assert np.isfinite(values).all() and (values > 0).all()


# --- /api/predict decision: old WQS bundles and per-type decision_v2 ---

PTYPE_CONDO = "คอนโด"
PTYPE_LAND = "ที่ดิน"
_MODELS = ("CatBoost", "LightGBM", "XGBoost")
_WEIGHTS = {"CatBoost": 0.34, "LightGBM": 0.33, "XGBoost": 0.33}


def _featured(ptypes) -> pd.DataFrame:
    n = len(ptypes)
    return pd.DataFrame({
        "collateral_type": list(ptypes),
        "project_key": [None] * n,
        "estate": [np.nan] * n,
        "dt_ppsqm": [11.5] * n, "dt_n": [40.0] * n,
        "sd_ppsqm": [11.5] * n, "sd_n": [40.0] * n,
        "band_ppsqm": [11.5] * n, "band_n": [40.0] * n,
        "comp_ppsqm": [11.5] * n, "comp_n": [40.0] * n,
        "nn_ppsqm": [11.5] * n, "prov_type_ppsqm": [11.5] * n,
        "knn_iqr": [0.1] * n, "proj_n": [5.0] * n, "knn_dist_m": [100.0] * n,
        "bedrooms": [2.0] * n, "building_age": [5.0] * n,
    })


def _stub_priced(monkeypatch, ptype):
    featured = _featured([ptype])
    per_model = {"CatBoost": 100.0, "LightGBM": 100.0, "XGBoost": 100.0}
    ctx = {
        "area": 50.0, "lat": 13.7, "lng": 100.5,
        "location": {"province": "p", "district": "d", "subdistrict": "s",
                     "in_training_data": True},
        "collateral_type": ptype, "estate_project": None,
        "featured": featured, "per_model": per_model, "weights": _WEIGHTS,
        "price": 100.0, "premium": None, "estate_adjustment": None,
        "estate_unmeasured": False, "body": {},
    }
    monkeypatch.setattr(api, "_priced", lambda body: (None, ctx))


def _calib_entry():
    return {"n": 500, "q10": 0.9, "q90": 1.1, "MdAPE": 8.0, "within_20pct": 90.0}


def _seg(alpha, beta=None, accept_mdape=None):
    return {"alpha": alpha, "beta": beta, "n": 500,
            "accept_share": 0.5, "accept_mdape": accept_mdape}


def _fitted_pipeline():
    frame = _featured([PTYPE_CONDO, PTYPE_LAND, PTYPE_CONDO, PTYPE_LAND])
    ones = np.full(4, 100.0)
    X = confidence_features(components({"CatBoost": ones}, ones, frame), frame)
    return fit_confidence(X, np.array([5.0, 30.0, 5.0, 30.0]))


def test_api_old_bundle_falls_back(monkeypatch):
    bundle = {
        "calibration": {"__default__": _calib_entry()},
        "calibration_dropdown": {"__default__": _calib_entry()},
        "decision": {"calibration": {"__default__": _seg(alpha=0.5, beta=0.2)}},
        "project_names": {},
    }
    _stub_priced(monkeypatch, PTYPE_CONDO)
    monkeypatch.setattr(api, "BUNDLE", bundle)
    body = api.app.test_client().post("/api/predict", json={"area": 50}).get_json()
    assert body["decision"]["label"] in {"accept", "defer", "reject"}
    assert "p_within10" not in body["decision"]


def test_api_land_no_alpha_never_accepts(monkeypatch):
    pipe = _fitted_pipeline()
    bundle = {
        "calibration": {"__default__": _calib_entry(), PTYPE_LAND: _calib_entry()},
        "calibration_dropdown": {"__default__": _calib_entry()},
        "confidence": {"calibration": pipe, "calibration_dropdown": pipe},
        "decision_v2": {
            "calibration": {
                # a permissive default, so condo accepts and the path is really used
                "__default__": _seg(alpha=-1.0, accept_mdape=9.0),
                # land has no candidate whose MdAPE reaches the target
                PTYPE_LAND: _seg(alpha=None),
            },
            "calibration_dropdown": {"__default__": _seg(alpha=None)},
        },
        "project_names": {},
    }
    monkeypatch.setattr(api, "BUNDLE", bundle)

    _stub_priced(monkeypatch, PTYPE_CONDO)
    condo = api.app.test_client().post("/api/predict", json={"area": 50}).get_json()
    assert condo["decision"]["label"] == "accept"
    assert condo["decision"]["accept_mdape"] == 9.0
    assert 0.0 <= condo["decision"]["p_within10"] <= 1.0

    _stub_priced(monkeypatch, PTYPE_LAND)
    land = api.app.test_client().post("/api/predict", json={"area": 50}).get_json()
    assert land["decision"]["label"] != "accept"
