"""Tests for the fit-row label noise filter (label_noise.py) and its wiring in evaluate.py."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

import evaluate
from evaluate import CONFIGS, prepare
from label_noise import noise_mask
from prepare_data import TARGET, load_raw

CONDO = "คอนโด"
PROVINCE = "กรุงเทพมหานคร"
PROJECT = "sample-project-sukhumvit"


def _rows(n: int, ppsqm: float, *, district: str, sub: str, project: str | None,
          lat: float = np.nan, lon: float = np.nan, start_area: float = 40.0) -> pd.DataFrame:
    areas = start_area + np.arange(n, dtype=float)
    return pd.DataFrame({
        "collateral_type": CONDO,
        "province": PROVINCE,
        "district": district,
        "sub_district": sub,
        "appraisal_value": ppsqm * areas,
        "area_sqm": areas,
        "n_units": 1,
        "year": 2569,
        "project_key": project,
        "latitude": lat,
        "longitude": lon,
    })


@pytest.fixture(scope="module")
def project_frame() -> pd.DataFrame:
    """30 listings of one project at 100k THB/sqm, plus one listing at 300k."""
    common = dict(district="วัฒนา", sub="คลองตันเหนือ", project=PROJECT, lat=13.73, lon=100.56)
    good = _rows(30, 100_000.0, **common)
    outlier = _rows(1, 300_000.0, start_area=60.0, **common)
    return pd.concat([good, outlier], ignore_index=True)


def test_flags_price_far_from_project(project_frame):
    mask = noise_mask(project_frame, max_log_gap=0.7)
    assert mask.dtype == bool
    assert len(mask) == len(project_frame)
    # only the 300k listing (|ln 3| = 1.10 > 0.7) is dropped
    assert mask[-1]
    assert not mask[:-1].any()


def test_keeps_rows_without_anchor():
    # one listing with no project, no pin, and a sub-district of its own:
    # nothing on record anchors it, so it must never be dropped
    lonely = _rows(1, 1_000_000.0, district="ลาดกระบัง", sub="ทับยาว", project=None)
    crowd = _rows(30, 100_000.0, district="วัฒนา", sub="คลองตันเหนือ", project=PROJECT,
                  lat=13.73, lon=100.56)
    frame = pd.concat([lonely, crowd], ignore_index=True)
    mask = noise_mask(frame, max_log_gap=0.5)
    assert not mask[0]


def test_val_rows_untouched(monkeypatch):
    """A noise-filtered config drops fit rows only; the val views stay the same
    size as baseline's. Test rows are blinded so any test-row use would show up."""
    raw = load_raw().sample(3000, random_state=0).reset_index(drop=True)
    real_split = evaluate.split

    def blind_split(df):
        train, test = real_split(df)
        return train, test.assign(**{TARGET: np.nan})

    monkeypatch.setattr(evaluate, "load_raw", lambda: raw.copy())
    monkeypatch.setattr(evaluate, "split", blind_split)
    base = prepare(CONFIGS["baseline"])
    filtered = prepare(CONFIGS["noise_0.7"])

    for view in base["val_views"]:
        assert len(filtered["val_views"][view]) == len(base["val_views"][view])
    dropped = sum(filtered["noise_dropped"].values())
    assert dropped == len(base["fit_rows"]) - len(filtered["fit_rows"])


def test_noise_configs_are_baseline_plus_gap():
    base = CONFIGS["baseline"]
    for name, gap in (("noise_0.7", 0.7), ("noise_0.5", 0.5)):
        cfg = CONFIGS[name]
        assert cfg.name == name
        assert cfg.noise_max_gap == gap
        assert cfg.params == base.params
        assert cfg.extra_features == base.extra_features
        assert cfg.stacking == base.stacking
