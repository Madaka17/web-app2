from __future__ import annotations

import numpy as np
import pytest
import pandas as pd

from fit_clean import fit_keep_mask, heldout_copies, price_flags, reference_log_ppsqm, same_site_reposts


def _rows(ppsqm, *, posted=None, source="ddproperty", project=None, ctype="คอนโด",
          district="D1", sub="S1", bedrooms=1.0, area=50.0, fold="fit"):
    """One row per price-per-sqm value, shaped like prepare_data.clean() output."""
    n = len(ppsqm)
    if posted is None:
        posted = ["2026-11-01"] * n
    elif isinstance(posted, str):
        posted = [posted] * n
    return pd.DataFrame({
        "collateral_type": [ctype] * n,
        "district": [district] * n,
        "sub_district": [sub] * n,
        "area_sqm": [area] * n,
        "bedrooms": [bedrooms] * n,
        "latitude": [np.nan] * n,
        "longitude": [np.nan] * n,
        "project_key": [project] * n,
        "source": [source] * n,
        "posted": pd.to_datetime(posted, utc=True),
        "appraisal_value": [p * area for p in ppsqm],
        "fold": [fold] * n,
    })


def test_x10_typo_is_dropped():
    fit = _rows([100_000] * 8 + [1_000_000], project="P")
    flags = price_flags(fit, k=2.5)
    assert flags.iloc[8] == "price_x10"
    assert (flags.iloc[:8] == "ok").all()


def test_x4_unit_slip_house_only():
    houses = _rows([50_000] * 8 + [200_000], ctype="บ้านเดี่ยว")
    flags = price_flags(houses, k=2.5)
    assert flags.iloc[8] == "area_unit_x4"
    assert (flags.iloc[:8] == "ok").all()

    condos = _rows([50_000] * 8 + [200_000], ctype="คอนโด")
    assert price_flags(condos, k=2.5).iloc[8] == "outlier"


def test_mad_outlier_threshold():
    fit = _rows([100_000, 102_000, 98_000, 101_000, 99_000, 100_000, 103_000, 97_000, 200_000],
                project="P")
    assert price_flags(fit, k=2.5).iloc[8] == "outlier"
    assert price_flags(fit, k=50).iloc[8] == "ok"


def test_reference_is_leave_one_out():
    # Others are 100..140k (median 120k). Counting the row itself would give 125k.
    fit = _rows([100_000, 110_000, 120_000, 130_000, 140_000, 1_200_000], project="P")
    ref = reference_log_ppsqm(fit)
    assert ref.iloc[5] == pytest.approx(np.log(120_000))
    assert price_flags(fit, k=2.5).iloc[5] == "price_x10"


def test_small_project_falls_back():
    project_rows = _rows([100_000, 150_000], project="P")
    others = _rows([110_000, 120_000, 130_000, 140_000, 160_000, 170_000])
    fit = pd.concat([project_rows, others], ignore_index=True)
    ref = reference_log_ppsqm(fit)
    # Project has one other row (< 5), so the reference is the sub-district median of the 7 others.
    expected = np.median(np.log([150_000, 110_000, 120_000, 130_000, 140_000, 160_000, 170_000]))
    assert ref.iloc[0] == pytest.approx(expected)


def test_no_pin_no_project_lone_row():
    fit = _rows([100_000], sub="S9")
    assert price_flags(fit, k=2.5).iloc[0] == "no_reference"

    test = fit.drop(columns="fold").iloc[0:0]
    keep, report = fit_keep_mask(fit, test, k=2.5)
    assert keep.all()
    assert report["no_reference_kept"] == 1


def test_same_site_reposts_keep_latest():
    fit = pd.concat([
        _rows([20_000], posted="2026-11-01"),
        _rows([20_200], posted="2026-11-05"),
        _rows([20_400], posted="2026-11-03"),
        _rows([20_000], source="dotproperty", posted="2026-11-01"),
    ], ignore_index=True)
    drop = same_site_reposts(fit)
    assert drop.tolist() == [True, False, True, False]


def test_same_site_reposts_tie_keeps_last_row():
    fit = _rows([20_000, 20_200, 20_400], posted="2026-11-01")
    drop = same_site_reposts(fit)
    assert drop.tolist() == [True, True, False]


def test_heldout_copy_dropped_from_fit():
    fit = _rows([102_000, 110_000])
    test = _rows([100_000]).drop(columns="fold")
    copies = heldout_copies(fit, test)
    assert copies.tolist() == [True, False]


def test_mask_never_touches_heldout():
    fit_rows = _rows([100_000, 101_000, 99_000, 102_000, 98_000, 103_000, 97_000, 104_000,
                      1_000_000]).assign(bedrooms=range(1, 10))
    val_rows = _rows([100_000, 1_000_000], fold="val").assign(bedrooms=[11, 12])
    cal_rows = _rows([100_000], fold="cal").assign(bedrooms=13)
    train_all = pd.concat([fit_rows, val_rows, cal_rows], ignore_index=True)
    test = _rows([100_000]).drop(columns="fold").assign(bedrooms=14)

    keep, report = fit_keep_mask(train_all, test, k=2.5)

    assert keep.iloc[9:].all()
    assert not keep.iloc[8]
    assert report["fit_in"] == 9
    assert report["price_x10"] == 1
    drops = sum(report[key] for key in (
        "same_site_repost", "heldout_copy", "price_x10", "area_unit_x4", "outlier"))
    assert report["fit_in"] - drops == report["fit_out"]
    assert keep[train_all["fold"] == "fit"].sum() == report["fit_out"]
