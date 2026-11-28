"""A bundle trained on prepare_data.FEATURES serves through api._predict_each."""
from __future__ import annotations

import numpy as np
import pytest

import api
from prepare_data import (
    CATEGORICAL, EXTRA_V2, FEATURES, add_features, build_reference, build_training_frame,
    clean, load_raw, log_ppsqm, split,
)
from train_models import as_categorical, build_models, fit_all


@pytest.fixture(scope="module")
def tiny_bundle_and_rows():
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
    assert bundle["features"][-len(EXTRA_V2):] == list(EXTRA_V2)
    monkeypatch.setattr(api, "BUNDLE", bundle)
    featured = add_features(val_rows, bundle["reference"])
    per_model = api._predict_each(featured)
    assert set(per_model) == {"CatBoost", "LightGBM", "XGBoost"}
    values = np.array(list(per_model.values()), dtype=float)
    assert np.isfinite(values).all() and (values > 0).all()
