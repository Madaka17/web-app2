"""Tests for the validation harness (evaluate.py)."""
from __future__ import annotations

import json

import numpy as np
import pytest

import evaluate
from evaluate import Config, accept, latest_full, log_result, pick_weights, run
from prepare_data import TARGET, load_raw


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


def test_main_unknown_against_exits_before_training(monkeypatch, capsys):
    import evaluate as ev

    monkeypatch.setattr(ev, "latest_full", lambda name, path=None: None)

    def no_training(*args, **kwargs):
        raise AssertionError("training must not start when --against is unknown")

    monkeypatch.setattr(ev, "run", no_training)
    with pytest.raises(SystemExit) as exc:
        ev.main(["baseline", "--against", "nonexistent_name"])
    assert exc.value.code == 1
    assert "nonexistent_name" in capsys.readouterr().err


def test_reject_r2_down():
    base = _views((10.0, 0.80), (12.0, 0.70), (9.0, 0.85))
    # MdAPE improves everywhere but mean R2 drops
    cand = _views((9.5, 0.70), (11.5, 0.60), (8.5, 0.75))
    ok, reason = accept(base, cand)
    assert ok is False
    assert "R2" in reason


# --- ensemble weights ------------------------------------------------------

def test_pick_weights_floor_and_sum():
    y = np.linspace(1.0, 2.0, 50) * 1e6
    # CatBoost is exact, the other two are biased; the best blend leans on CatBoost
    val_pred = {"CatBoost": y.copy(), "LightGBM": y * 1.3, "XGBoost": y * 1.4}
    weights = pick_weights(val_pred, y)
    assert sum(weights.values()) == pytest.approx(1.0)
    assert all(w >= 0.10 - 1e-9 for w in weights.values())
    assert weights["CatBoost"] == max(weights.values())


# --- run on a subsample, test rows blinded ---------------------------------

@pytest.fixture(scope="module")
def raw_sample():
    # real load_raw() once, then a fixed 3,000-row subsample
    return load_raw().sample(3000, random_state=0).reset_index(drop=True)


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


# --- stacked config --------------------------------------------------------

def test_stacked_config_is_best_plus_stacking():
    base = evaluate.CONFIGS[evaluate.BEST]
    stacked = evaluate.CONFIGS["stacked"]
    assert stacked.name == "stacked"
    assert stacked.stacking is True
    assert stacked.noise_max_gap == base.noise_max_gap
    assert stacked.extra_features == base.extra_features
    assert stacked.params == base.params


def test_run_quick_stacked_reports_stacker(monkeypatch, raw_sample):
    monkeypatch.setattr(evaluate, "load_raw", lambda: raw_sample.copy())
    result = run(Config("s", quick=True, stacking=True))
    assert result["stacking_note"] == "click score is 2-fold cross-fitted on val click rows"
    assert set(result["stacker"]["global"]) == {"CatBoost", "LightGBM", "XGBoost"}
    assert sum(result["stacker"]["global"].values()) == pytest.approx(1.0)
    for view in ("click", "dropdown", "listing"):
        assert np.isfinite(result["views"][view]["MdAPE"])
    import json as _json
    _json.dumps(result["stacker"])  # must be JSON-serialisable
