"""Tests for the terminal step progress reporter (progress.py) and its use in fit_all."""

from __future__ import annotations

import io

import numpy as np
import pandas as pd
import pytest

from progress import Progress, model_callbacks
from prepare_data import CATEGORICAL
from train_models import as_categorical, build_models, fit_all


class FakeClock:
    def __init__(self, t: float = 0.0):
        self.t = t

    def __call__(self) -> float:
        return self.t


def make(steps, clock, min_interval=2.0):
    stream = io.StringIO()
    p = Progress(steps, stream=stream, clock=clock, min_interval=min_interval)
    return p, stream


def test_start_prints_numbered_step():
    clock = FakeClock()
    p, stream = make(["a", "b"], clock)
    p.start("b")
    assert "[2/2] ▶ b" in stream.getvalue()


def test_unknown_step_raises():
    p, _ = make(["a", "b"], FakeClock())
    with pytest.raises(ValueError):
        p.start("zzz")


def test_update_throttled():
    clock = FakeClock(0.0)
    p, stream = make(["a"], clock, min_interval=2)
    p.start("a")  # start line, not an update line
    start_lines = stream.getvalue().count("\n")

    p.update(0.1)          # t=0: first update prints
    clock.t = 0.5
    p.update(0.2)          # within min_interval: suppressed
    clock.t = 1.0
    p.update(0.3)          # still within min_interval: suppressed
    assert stream.getvalue().count("\n") - start_lines == 1

    p.update(1.0)          # frac == 1 always prints
    assert stream.getvalue().count("\n") - start_lines == 2


def test_eta():
    clock = FakeClock(0.0)
    p, stream = make(["a"], clock)
    p.start("a")
    clock.t = 60.0
    p.update(0.5)
    assert "ETA 1m00s" in stream.getvalue()


def test_done_records_seconds():
    clock = FakeClock(0.0)
    p, stream = make(["a"], clock)
    p.start("a")
    clock.t = 90.0
    p.done()
    out = stream.getvalue()
    assert "✓ a (1m30s)" in out
    assert p.records[0]["step"] == "a"
    assert p.records[0]["seconds"] == 90


def test_model_callbacks_shapes():
    p, _ = make(["train CatBoost", "train LightGBM", "train XGBoost"], FakeClock())
    p.start("train CatBoost")
    cb = model_callbacks(p, "CatBoost", 20)
    assert set(cb) == {"callbacks"} and len(cb["callbacks"]) == 1
    lg = model_callbacks(p, "LightGBM", 20)
    assert set(lg) == {"callbacks"} and len(lg["callbacks"]) == 1
    xg = model_callbacks(p, "XGBoost", 20)
    assert set(xg) == {"callbacks"} and len(xg["callbacks"]) == 1


def test_fit_all_reports_each_model():
    rng = np.random.default_rng(0)
    n = 200
    X_raw = pd.DataFrame({
        "collateral_type": rng.choice(["คอนโด", "บ้านเดี่ยว"], n),
        "province": rng.choice(["กรุงเทพมหานคร", "นนทบุรี"], n),
        "district": rng.choice(["บางรัก", "ปากเกร็ด", "จตุจักร"], n),
        "sub_district": rng.choice(["สีลม", "บางรัก", "ปากเกร็ด"], n),
        "x1": rng.normal(size=n),
        "x2": rng.normal(size=n),
    })
    assert set(CATEGORICAL) <= set(X_raw.columns)
    X_cat = as_categorical(X_raw)
    y = rng.normal(size=n)

    models = build_models()
    models["CatBoost"].set_params(iterations=20)
    models["LightGBM"].set_params(n_estimators=20)
    models["XGBoost"].set_params(n_estimators=20)

    stream = io.StringIO()
    p = Progress(
        ["train CatBoost", "train LightGBM", "train XGBoost"],
        stream=stream, clock=FakeClock(), min_interval=0.0,
    )
    timings = fit_all(models, X_raw, X_cat, y, progress=p)

    out = stream.getvalue()
    assert "✓ train CatBoost" in out
    assert "✓ train LightGBM" in out
    assert "✓ train XGBoost" in out
    assert set(timings) == {"CatBoost", "LightGBM", "XGBoost"}


def test_fit_all_leaves_models_picklable():
    import joblib

    rng = np.random.default_rng(1)
    n = 120
    X_raw = pd.DataFrame({
        "collateral_type": rng.choice(["คอนโด", "บ้านเดี่ยว"], n),
        "province": rng.choice(["กรุงเทพมหานคร", "นนทบุรี"], n),
        "district": rng.choice(["บางรัก", "ปากเกร็ด"], n),
        "sub_district": rng.choice(["สีลม", "ปากเกร็ด"], n),
        "x1": rng.normal(size=n),
    })
    X_cat = as_categorical(X_raw)
    y = rng.normal(size=n)

    models = build_models()
    models["CatBoost"].set_params(iterations=10)
    models["LightGBM"].set_params(n_estimators=10)
    models["XGBoost"].set_params(n_estimators=10)

    p = Progress(["train CatBoost", "train LightGBM", "train XGBoost"],
                 stream=io.StringIO(), clock=FakeClock(), min_interval=0.0)
    fit_all(models, X_raw, X_cat, y, progress=p)

    assert models["XGBoost"].get_params()["callbacks"] is None
    import io as _io
    buf = _io.BytesIO()
    joblib.dump(models, buf)
    assert buf.getbuffer().nbytes > 0
