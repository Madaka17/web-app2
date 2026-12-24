"""Tests for the validation harness (evaluate.py)."""
from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

import evaluate
from evaluate import Config, accept, latest_full, log_result, make_models, pick_weights, prepare, run
from prepare_data import BASE_FEATURES, DATA_DIR, EXTRA_V2, TARGET, clean, load_raw, log_ppsqm, split


def _m(mdape: float, r2: float) -> dict:
    return {"MdAPE": mdape, "R2": r2, "Within_20Pct": 50.0}


def _views(click, dropdown, listing) -> dict:
    return {"click": _m(*click), "dropdown": _m(*dropdown), "listing": _m(*listing)}


# --- acceptance rule -------------------------------------------------------

def test_accept_all_better():
    base = _views((10.0, 0.80), (12.0, 0.70), (9.0, 0.85))
    cand = _views((9.5, 0.81), (11.5, 0.71), (8.9, 0.86))
    ok, reason = accept(base, cand)
    assert ok is True
    assert isinstance(reason, str)


def test_reject_one_view_loses():
    base = _views((10.0, 0.80), (12.0, 0.70), (9.0, 0.85))
    # means improve (MdAPE -0.55 summed) but dropdown worsens by 0.25 > 0.2
    cand = _views((9.5, 0.81), (12.25, 0.71), (8.7, 0.86))
    ok, reason = accept(base, cand)
    assert ok is False
    assert "dropdown" in reason


def test_accept_view_loss_of_exactly_point_two():
    base = _views((10.0, 0.80), (5.0, 0.70), (9.0, 0.85))
    # dropdown worsens by exactly 0.2 points; 5.2 - 5.0 is 0.2000000000000002 in
    # floats, so the comparison must allow for that noise
    cand = _views((9.0, 0.81), (5.2, 0.71), (8.0, 0.86))
    ok, reason = accept(base, cand)
    assert ok is True, reason


def _per_type(click_by_type: dict) -> dict:
    return {t: _m(mdape, 0.8) for t, mdape in click_by_type.items()}


def test_accept_per_type_rejects_type_loss():
    base = _per_type({"คอนโด": 10.0, "บ้านเดี่ยว": 12.0, "ทาวน์เฮ้าส์": 11.0, "ที่ดิน": 20.0})
    # the mean falls (condo and house improve a lot) but land worsens by 0.5 > 0.3
    cand = _per_type({"คอนโด": 8.0, "บ้านเดี่ยว": 9.0, "ทาวน์เฮ้าส์": 10.0, "ที่ดิน": 20.5})
    ok, msg = evaluate.accept_per_type(base, cand)
    assert ok is False
    assert "ที่ดิน" in msg


def test_accept_per_type_accepts():
    base = _per_type({"คอนโด": 10.0, "บ้านเดี่ยว": 12.0, "ทาวน์เฮ้าส์": 11.0, "ที่ดิน": 20.0})
    cand = _per_type({"คอนโด": 9.5, "บ้านเดี่ยว": 11.5, "ทาวน์เฮ้าส์": 10.5, "ที่ดิน": 19.0})
    ok, msg = evaluate.accept_per_type(base, cand)
    assert ok is True
    assert isinstance(msg, str)


def test_type_weights_balances():
    from train_models import type_weights
    types = pd.Series(["คอนโด"] * 90 + ["ที่ดิน"] * 10)
    w = type_weights(types, 1.0)
    assert w[90:].mean() / w[:90].mean() == pytest.approx(9.0)
    assert w.mean() == pytest.approx(1.0)


def test_type_weights_zero_is_none():
    from train_models import type_weights
    assert type_weights(pd.Series(["คอนโด", "ที่ดิน"]), 0.0) is None


def test_reject_r2_down():
    base = _views((10.0, 0.80), (12.0, 0.70), (9.0, 0.85))
    # MdAPE improves everywhere but mean R2 drops
    cand = _views((9.5, 0.70), (11.5, 0.60), (8.5, 0.75))
    ok, reason = accept(base, cand)
    assert ok is False
    assert "R2" in reason


def test_main_unknown_against_exits_before_training(monkeypatch, capsys):
    monkeypatch.setattr(evaluate, "latest_full", lambda name, path=None: None)

    def no_training(*args, **kwargs):
        raise AssertionError("training must not start when --against is unknown")

    monkeypatch.setattr(evaluate, "run", no_training)
    with pytest.raises(SystemExit) as exc:
        evaluate.main(["baseline", "--against", "nonexistent_name"])
    assert exc.value.code == 1
    assert "nonexistent_name" in capsys.readouterr().err


# --- configs and models ----------------------------------------------------

def test_configs_baseline_and_features_v2():
    assert evaluate.BEST == "features_v2"
    assert set(evaluate.CONFIGS) == {"baseline", "features_v2", "features_v4", "text_v3",
                                     "text_v3_w03", "text_v3_w05",
                                     "features_v2_w03", "features_v2_w05"}
    assert evaluate.CONFIGS["text_v3_w03"].type_weight_power == 0.3
    assert evaluate.CONFIGS["text_v3_w05"].type_weight_power == 0.5
    assert evaluate.CONFIGS["text_v3_w05"].extra_features == evaluate.CONFIGS["text_v3"].extra_features
    assert evaluate.CONFIGS["features_v2_w03"].type_weight_power == 0.3
    assert evaluate.CONFIGS["features_v2_w03"].extra_features == EXTRA_V2
    assert evaluate.CONFIGS["features_v2_w05"].type_weight_power == 0.5
    assert evaluate.CONFIGS["features_v2_w05"].extra_features == EXTRA_V2
    assert evaluate.CONFIGS["baseline"].extra_features == ()
    assert evaluate.CONFIGS["features_v2"].extra_features == EXTRA_V2
    assert evaluate.CONFIGS["text_v3"].extra_features == EXTRA_V2 + evaluate.EXTRA_V3


def test_make_models_quick_uses_200_trees_and_full_uses_2000():
    assert make_models(quick=True)["CatBoost"].get_params()["iterations"] == 200
    assert make_models(quick=False)["CatBoost"].get_params()["iterations"] == 2000


# --- ensemble weights ------------------------------------------------------

def test_pick_weights_floor_and_sum():
    y = np.linspace(1.0, 2.0, 50) * 1e6
    # CatBoost is exact, the other two are biased; the best blend leans on CatBoost
    val_pred = {"CatBoost": y.copy(), "LightGBM": y * 1.3, "XGBoost": y * 1.4}
    weights = pick_weights(val_pred, y)
    assert sum(weights.values()) == pytest.approx(1.0)
    assert all(w >= 0.10 - 1e-9 for w in weights.values())
    assert weights["CatBoost"] == max(weights.values())


# --- fold protocol: cal and test rows never reach fit or val ---------------

@pytest.fixture(scope="module")
def raw_sample():
    if not (DATA_DIR / "dotproperty_listings.csv").exists():
        pytest.skip("needs the scraped CSVs in Data/, which are not in the repo")
    # real load_raw() once, then a fixed 3,000-row subsample
    return load_raw().sample(3000, random_state=0).reset_index(drop=True)


def test_prepare_fits_on_fit_rows_only(raw_sample):
    """Cal rows get a NaN target (and test rows are not in train_all at all). If a
    cal row reached the fit frame, its log-ppsqm would be NaN and the check below fails."""
    df, _ = clean(raw_sample)
    train_all, _ = split(df)
    assert (train_all.fold == "cal").sum() > 0, "sample must contain calibration rows"
    keep = train_all.fold.isin(["fit", "val"])
    blind = train_all.assign(**{TARGET: np.where(keep, train_all[TARGET], np.nan)})
    prep = prepare(Config("t"), train_all=blind)
    assert set(prep["fit_rows"]["fold"]) == {"fit"}
    assert len(prep["fit_rows"]) == (train_all.fold == "fit").sum()
    assert np.isfinite(log_ppsqm(prep["fit_frame"])).all()
    val_index = set(train_all.index[train_all.fold == "val"])
    for view in prep["val_views"].values():
        assert len(view) <= (train_all.fold == "val").sum()
        assert set(view.index) <= val_index, "every view must describe val rows only"
    assert np.isfinite(prep["val_views"]["listing"][TARGET].to_numpy(dtype=float)).all()


def test_prepare_features_follow_config(raw_sample):
    df, _ = clean(raw_sample)
    train_all, _ = split(df)
    assert prepare(Config("b"), train_all=train_all)["features"] == BASE_FEATURES
    v2 = prepare(Config("f", extra_features=EXTRA_V2), train_all=train_all)["features"]
    assert v2 == BASE_FEATURES + list(EXTRA_V2)


# --- run on a subsample, test rows blinded ---------------------------------

def test_run_quick_subsample_never_reads_test_rows(monkeypatch, raw_sample):
    """Slow-ish (trains 200-tree models on a subsample). Test-year rows get a
    NaN target, so any scoring of test rows would give non-finite metrics."""
    monkeypatch.setattr(evaluate, "load_raw", lambda: raw_sample.copy())
    real_split = evaluate.split

    def blind_split(df):
        train, test = real_split(df)
        return train, test.assign(**{TARGET: np.nan})

    monkeypatch.setattr(evaluate, "split", blind_split)
    result = run(Config("t", quick=True))
    assert result["fit_rows"] > 0
    for view in ("click", "dropdown", "listing"):
        m = result["views"][view]
        assert m["rows"] > 0
        assert np.isfinite([m["RMSE"], m["MdAPE"], m["R2"]]).all()


# --- logging ---------------------------------------------------------------

def test_log_result_writes_one_json_line(tmp_path):
    path = tmp_path / "experiments.jsonl"
    result = {"config": {"name": "x", "quick": True}, "views": {}}
    decision = {"against": "baseline", "accepted": False, "reason": "r"}
    log_result(result, decision, path)
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    row = json.loads(lines[0])
    assert row["config"] == result["config"]
    assert row["decision"] == decision
    assert "timestamp" in row


def test_latest_full_skips_quick_and_other_names(tmp_path):
    path = tmp_path / "experiments.jsonl"
    rows = [
        {"config": {"name": "baseline", "quick": False}, "tag": "old-full"},
        {"config": {"name": "baseline", "quick": True}, "tag": "quick"},
        {"config": {"name": "other", "quick": False}, "tag": "other"},
    ]
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    assert latest_full("baseline", path)["tag"] == "old-full"
    assert latest_full("missing", path) is None
