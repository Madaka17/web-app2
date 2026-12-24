import sys
from pathlib import Path

import numpy as np
import pandas as pd

ML = Path(__file__).resolve().parent
sys.path.insert(0, str(ML))

import combo_experiment as ce  # noqa: E402
import train_models  # noqa: E402
from prepare_data import CATEGORICAL, FEATURES  # noqa: E402

CATS = {"collateral_type": ["คอนโด", "บ้านเดี่ยว"], "province": ["A", "B"],
        "district": ["D1", "D2", "D3"], "sub_district": ["S1", "S2"]}


def test_random_forest_helpers_are_gone():
    assert not hasattr(ce, "rf_matrix")
    assert not hasattr(ce, "build_random_forest")
    assert not hasattr(ce, "RF_TREES")
    assert not hasattr(ce, "QUICK_RF_TREES")


def test_base_models_abbreviations_and_input_keys():
    assert ce.BASE == ["CatBoost", "XGBoost", "LightGBM"]
    assert ce.ABBR == {"CatBoost": "CB", "XGBoost": "XGB", "LightGBM": "LGBM"}
    assert ce.INPUT_KEY == {"CatBoost": "raw", "XGBoost": "cat", "LightGBM": "cat"}


def test_prep_inputs_gives_raw_and_category_frames_only():
    rng = np.random.default_rng(4)
    X = pd.DataFrame({c: rng.normal(size=4) for c in FEATURES})
    for c in CATEGORICAL:
        X[c] = [CATS[c][0]] * 4
    inp = ce.prep_inputs(X, CATS)
    assert set(inp) == {"raw", "cat"}
    assert inp["raw"] is X
    assert str(inp["cat"]["collateral_type"].dtype) == "category"


def test_combo_list_is_the_seven_non_empty_subsets_in_order():
    names = [name for name, _ in ce.combo_list()]
    assert names == ["CB", "XGB", "LGBM", "CB+XGB", "CB+LGBM", "XGB+LGBM", "CB+XGB+LGBM"]


def test_inverse_error_weights_are_normalised_and_favour_lower_error():
    w = ce.inverse_error_weights({"CatBoost": 10.0, "XGBoost": 5.0})
    assert abs(w["CatBoost"] - 1 / 3) < 1e-12
    assert abs(w["XGBoost"] - 2 / 3) < 1e-12
    assert abs(sum(w.values()) - 1.0) < 1e-12


def test_paired_significance_detects_a_constant_worse_error():
    rng = np.random.default_rng(0)
    ref = rng.uniform(5, 30, 200)
    ape = ref + 5.0
    s = ce.paired_significance(ape, ref, n_boot=200)
    assert s["wilcoxon_p"] < 0.001
    assert abs(s["mdape_diff_mean"] - 5.0) < 1e-9
    assert s["mdape_diff_ci95"] == [5.0, 5.0]


def test_stacker_recovers_positive_weights_and_zeroes_a_negative_one():
    rng = np.random.default_rng(1)
    X = rng.normal(size=(500, 2))
    y = 0.7 * X[:, 0] + 0.3 * X[:, 1] + 0.1
    m = ce.fit_stacker(X, y)
    assert np.allclose(m.coef_, [0.7, 0.3], atol=1e-8)
    assert abs(m.intercept_ - 0.1) < 1e-8

    y2 = X[:, 0] - 2 * X[:, 1]
    m2 = ce.fit_stacker(X, y2)
    assert m2.coef_[1] == 0.0
    assert (m2.coef_ >= 0).all()


def test_catboost_base_model_is_the_train_models_served_config():
    base = ce.build_base_models(iterations=200)
    assert list(base) == ["CatBoost", "XGBoost", "LightGBM"]
    cb = base["CatBoost"]
    served = train_models.build_models(200)["CatBoost"]
    assert cb.get_params() == served.get_params()
    p = cb.get_params()
    assert p["iterations"] == 200
    assert p["learning_rate"] == 0.04
    assert p["depth"] == 10
    assert p["l2_leaf_reg"] == 3.0
    assert p["loss_function"] == "MAE"
    assert p["random_seed"] == 42
    assert list(p["cat_features"]) == CATEGORICAL
    assert base["XGBoost"].n_estimators == 200
    assert base["LightGBM"].n_estimators == 200


def test_each_call_gives_a_fresh_unfitted_catboost():
    # sklearn.clone raises on CatBoostRegressor (cat_features is copied), so the
    # out-of-fold loop builds a new unfitted model per fold instead.
    with_clone = ce.build_base_models(iterations=200)["CatBoost"]
    a = ce.build_base_models(iterations=200)["CatBoost"]
    b = ce.build_base_models(iterations=200)["CatBoost"]
    assert a is not b and a is not with_clone
    assert a.get_params() == b.get_params()
    assert not a.is_fitted()


def test_catboost_fold_fit_and_predict_use_the_raw_string_frame():
    rng = np.random.default_rng(3)
    n = 120
    X = pd.DataFrame({c: rng.normal(size=n) for c in FEATURES})
    for c in CATEGORICAL:
        X[c] = rng.choice(CATS[c], size=n)
    y = rng.normal(size=n)
    inp = ce.prep_inputs(X, CATS)
    m = ce.fit_model("CatBoost", ce.build_base_models(iterations=20)["CatBoost"], inp, y)
    assert m.is_fitted()
    p = m.predict(inp[ce.INPUT_KEY["CatBoost"]])
    assert len(p) == n and np.isfinite(p).all()


def test_mlr_fits_and_predicts_unseen_category_without_error():
    rng = np.random.default_rng(2)
    n = 300
    X = pd.DataFrame({c: rng.normal(size=n) for c in FEATURES})
    for c in CATEGORICAL:
        X[c] = rng.choice(CATS[c], size=n)
    y = rng.normal(size=n)
    mlr = ce.build_mlr().fit(X, y)
    Xn = X.head(2).copy()
    Xn["district"] = "ไม่รู้จัก"
    p = mlr.predict(Xn)
    assert np.isfinite(p).all() and len(p) == 2


def test_subsample_is_deterministic_and_capped():
    df = pd.DataFrame({"a": range(50)})
    assert len(ce.subsample(df, 20)) == 20
    assert len(ce.subsample(df, 500)) == 50
    assert ce.subsample(df, 20).index.tolist() == ce.subsample(df, 20).index.tolist()
