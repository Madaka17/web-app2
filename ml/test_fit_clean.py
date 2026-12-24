from __future__ import annotations

import numpy as np
import pytest
import pandas as pd

from prepare_data import TARGET
from fit_clean import (
    apply_denoise,
    denoise_targets,
    unit_clusters,
    _loo_median,
    fit_keep_mask,
    heldout_copies,
    price_flags,
    reference_log_ppsqm,
    same_site_reposts,
)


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


def _haversine_km(lat1, lon1, lat2, lon2):
    lat1, lon1, lat2, lon2 = map(np.radians, (lat1, lon1, lat2, lon2))
    a = np.sin((lat2 - lat1) / 2) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371.0 * np.arcsin(np.sqrt(a))


def test_knn_reference_pinned():
    rng = np.random.default_rng(7)
    n = 20
    lat = rng.uniform(13.6, 14.1, n)
    lon = rng.uniform(100.4, 100.8, n)
    ppsqm = 100_000 * (1 + 0.01 * np.arange(n))
    ppsqm[0] = 1_000_000  # the x10 row
    fit = _rows(list(ppsqm))
    fit["latitude"] = lat
    fit["longitude"] = lon

    ref = reference_log_ppsqm(fit)

    dist = _haversine_km(lat[0], lon[0], lat[1:], lon[1:])
    nearest = 1 + np.argsort(dist)[:15]
    expected = np.median(np.log(ppsqm[nearest]))
    assert ref.iloc[0] == pytest.approx(expected)
    assert price_flags(fit, k=2.5).iloc[0] == "price_x10"


def test_loo_median_matches_naive():
    rng = np.random.default_rng(11)

    def naive(v, min_rows):
        out = np.full(len(v), np.nan)
        if len(v) - 1 < min_rows:
            return out
        for i in range(len(v)):
            out[i] = np.median(np.delete(v, i))
        return out

    for size in [1, 2, 3, 4, 5, 6, 7, 10, 11, 40, 41]:
        values = rng.integers(0, 5, size).astype(float)  # heavy ties
        got = _loo_median(values, min_rows=1)
        np.testing.assert_allclose(got, naive(values, 1), equal_nan=True)
    values = rng.normal(size=13)
    np.testing.assert_allclose(_loo_median(values, min_rows=5), naive(values, 5), equal_nan=True)



# --- Task 2: env switch, train_all masking, sweep helpers -------------------------

import train_models as tm  # noqa: E402
import fit_clean_sweep as sweep  # noqa: E402


def test_fit_clean_k_env():
    assert tm.fit_clean_k(environ={}) is None
    assert tm.fit_clean_k(environ={"OPENPLOT_FIT_CLEAN_K": ""}) is None
    assert tm.fit_clean_k(environ={"OPENPLOT_FIT_CLEAN_K": "3.5"}) == 3.5
    for bad in ("abc", "0", "-1", "nan"):
        with pytest.raises(ValueError):
            tm.fit_clean_k(environ={"OPENPLOT_FIT_CLEAN_K": bad})


def _fit_block(ppsqm_list, **kw):
    """One fit project; each row in its own district so same-site repost logic does not fire."""
    return pd.concat([_rows([p], district=f"D{i}", project="P", **kw)
                      for i, p in enumerate(ppsqm_list)], ignore_index=True)


def test_apply_fit_clean_none_is_unchanged():
    train_all = pd.concat([_fit_block([100_000] * 8 + [1_000_000], fold="fit"),
                           _rows([100_000], district="V1", project="Q", fold="val")],
                          ignore_index=True)
    test = _rows([100_000], district="T1", project="R", fold="test")
    out, report = tm.apply_fit_clean(train_all, test, None)
    pd.testing.assert_frame_equal(out, train_all)
    assert report is None


def test_apply_fit_clean_drops_only_fit_rows():
    train_all = pd.concat([_fit_block([100_000] * 8 + [1_000_000], fold="fit"),
                           _rows([100_000], district="V1", project="Q", fold="val")],
                          ignore_index=True)
    test = _rows([100_000], district="T1", project="R", fold="test")
    out, report = tm.apply_fit_clean(train_all, test, 2.5)
    assert len(out) == len(train_all) - 1
    assert 8 not in out.index  # the x10 typo row
    assert (out["fold"] == "val").sum() == 1
    assert report["k"] == 2.5
    assert report["price_x10"] == 1
    assert report["fit_in"] == 9
    assert report["fit_out"] == 8


def test_sweep_steps_and_labels():
    assert sweep.k_label(None) == "k=none"
    assert sweep.k_label(2.5) == "k=2.5"
    assert sweep.k_label(5.0) == "k=5"
    assert sweep.sweep_steps((None, 2.5)) == [
        "load + clean",
        "k=none: build frames", "k=none: train", "k=none: score val",
        "k=2.5: build frames", "k=2.5: train", "k=2.5: score val",
    ]


def test_best_k_lowest_val_mdape_none_allowed():
    runs = [{"k": None, "val_mdape": 12.0}, {"k": 2.5, "val_mdape": 11.0},
            {"k": 5.0, "val_mdape": 11.5}]
    assert sweep.best_k(runs) == 2.5
    runs[1]["val_mdape"] = 13.0
    runs[2]["val_mdape"] = 13.0
    assert sweep.best_k(runs) is None


def test_score_by_type_uses_mdape_per_type():
    types = np.array(["a", "a", "b"])
    out = sweep.score_by_type(types, np.array([100.0, 100.0, 100.0]),
                              np.array([110.0, 90.0, 150.0]))
    assert out == {"a": pytest.approx(10.0), "b": pytest.approx(50.0)}


# --- Label-only variant: keep reposts and held-out copies, drop only price flags ---

def test_fit_keep_mask_label_only_keeps_reposts():
    # Eight identical same-site listings that also match the held-out row, plus one x10 typo.
    fit = _rows([100_000] * 8 + [1_000_000], project="P", fold="fit")
    fit = fit.assign(bedrooms=1.0)
    test = _rows([100_000], district="D1", project=None).drop(columns="fold")

    keep, report = fit_keep_mask(fit, test, k=2.5, dedupe=False)

    assert keep.iloc[:8].all()
    assert not keep.iloc[8]
    assert report["same_site_repost"] == 0
    assert report["heldout_copy"] == 0
    assert report["price_x10"] == 1
    assert report["dedupe"] is False
    assert report["fit_out"] == 8

    # The default (dedupe=True) still drops the reposts and copies.
    _, default_report = fit_keep_mask(fit, test, k=2.5)
    assert default_report["dedupe"] is True
    assert default_report["same_site_repost"] + default_report["heldout_copy"] > 0


# --- Label-only switch: env parsing and sweep arguments ---

def test_fit_clean_dedupe_env():
    assert tm.fit_clean_dedupe(environ={}) is True
    assert tm.fit_clean_dedupe(environ={"OPENPLOT_FIT_CLEAN_DEDUPE": ""}) is True
    assert tm.fit_clean_dedupe(environ={"OPENPLOT_FIT_CLEAN_DEDUPE": "1"}) is True
    assert tm.fit_clean_dedupe(environ={"OPENPLOT_FIT_CLEAN_DEDUPE": "0"}) is False
    with pytest.raises(ValueError):
        tm.fit_clean_dedupe(environ={"OPENPLOT_FIT_CLEAN_DEDUPE": "x"})


def test_sweep_config_label_only_selects_ks_and_output():
    label = sweep.sweep_config(["--label-only"])
    assert label["ks"] == (2.5, 3.5, 5.0)
    assert label["dedupe"] is False
    assert label["out_name"] == "sweep_label.json"

    full = sweep.sweep_config([])
    assert full["ks"] == (None, 2.5, 3.5, 5.0)
    assert full["dedupe"] is True
    assert full["out_name"] == "sweep.json"


def test_clusters_join_copies_any_source():
    fit = pd.concat([
        _rows([20_000]),
        _rows([20_800], source="dotproperty"),
        _rows([21_600]),
    ], ignore_index=True)
    assert unit_clusters(fit, price_tol=0.10).nunique() == 1
    assert unit_clusters(fit, price_tol=0.03).nunique() == 3


def test_clusters_never_merge_known_projects():
    fit = pd.concat([_rows([20_000], project="A"), _rows([20_000], project="B")],
                    ignore_index=True)
    assert unit_clusters(fit, price_tol=0.10).nunique() == 2
    missing = pd.concat([_rows([20_000], project="A"), _rows([20_000], project=None)],
                        ignore_index=True)
    assert unit_clusters(missing, price_tol=0.10).nunique() == 1


def test_unusable_rows_are_singletons():
    fit = _rows([20_000] * 4).assign(district=[np.nan, "D1", "D1", "D1"],
                                     area_sqm=[50.0, np.nan, 50.0, 50.0])
    clusters = unit_clusters(fit, price_tol=0.10)
    assert clusters.iloc[2] == clusters.iloc[3]
    assert len(set(clusters.tolist())) == 3


def test_median_label():
    fit = _rows([1.0e6 / 50, 1.1e6 / 50, 1.5e6 / 50])
    new, report = denoise_targets(fit, price_tol=0.6, how="median")
    assert (new == 1_100_000).all()
    assert report["clusters"] == 1
    assert report["clustered_rows"] == 3


def test_latest_label_and_tie():
    fit = pd.concat([
        _rows([20_000], posted="2026-11-01"),
        _rows([22_000], posted="2026-11-05"),
        _rows([21_000], posted="2026-11-03"),
    ], ignore_index=True)
    new, _ = denoise_targets(fit, price_tol=0.6, how="latest")
    assert (new == 1_100_000).all()
    tie = _rows([20_000, 22_000], posted="2026-11-01")
    new_tie, _ = denoise_targets(tie, price_tol=0.6, how="latest")
    assert (new_tie == 1_100_000).all()


@pytest.mark.parametrize("how", ["median", "latest"])
def test_singleton_price_exact(how):
    fit = _rows([1]).assign(appraisal_value=[1_234_567.891])
    new, report = denoise_targets(fit, price_tol=0.1, how=how)
    assert new.iloc[0] == 1_234_567.891
    assert report["clustered_rows"] == 0
    assert report["median_abs_change_pct"] == 0.0


def test_apply_denoise_touches_fit_only():
    fit_rows = _rows([20_000, 22_000, 24_000], posted="2026-11-01")
    val_rows = _rows([20_000], fold="val").assign(bedrooms=5.0)
    cal_rows = _rows([30_000], fold="cal").assign(bedrooms=6.0)
    train_all = pd.concat([fit_rows, val_rows, cal_rows], ignore_index=True)

    out, report = apply_denoise(train_all, how="median", price_tol=0.6)

    fit_mask = train_all["fold"].eq("fit")
    assert len(out) == len(train_all)
    assert (out.loc[fit_mask, TARGET] == 1_100_000).all()
    assert report["fit_rows"] == 3
    pd.testing.assert_frame_equal(out.loc[~fit_mask], train_all.loc[~fit_mask])
    assert (out["area_sqm"] == train_all["area_sqm"]).all()


def test_bad_how_raises():
    with pytest.raises(ValueError):
        denoise_targets(_rows([20_000]), price_tol=0.1, how="mean")


def test_apply_denoise_int_target_no_warning():
    import warnings
    fit_rows = _rows([20_000, 22_000, 24_000], posted="2026-11-01")
    val_rows = _rows([20_000], fold="val").assign(bedrooms=5.0)
    train_all = pd.concat([fit_rows, val_rows], ignore_index=True)
    train_all[TARGET] = train_all[TARGET].astype("int64")
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        out, _ = apply_denoise(train_all, how="median", price_tol=0.6)
    assert out[TARGET].dtype == np.float64
    fit_mask = train_all["fold"].eq("fit")
    assert (out.loc[fit_mask, TARGET] == 1_100_000).all()


def test_apply_denoise_does_not_mutate_input():
    fit_rows = _rows([20_000, 22_000, 24_000], posted="2026-11-01")
    val_rows = _rows([20_000], fold="val").assign(bedrooms=5.0)
    train_all = pd.concat([fit_rows, val_rows], ignore_index=True)
    before = train_all.copy(deep=True)
    apply_denoise(train_all, how="median", price_tol=0.6)
    pd.testing.assert_frame_equal(train_all, before)


# --- Denoise switch: env parsing, sweep config, wiring in build_frames ---

def test_fit_denoise_env():
    assert tm.fit_denoise(environ={}) is None
    assert tm.fit_denoise(environ={"OPENPLOT_FIT_DENOISE": ""}) is None
    assert tm.fit_denoise(environ={"OPENPLOT_FIT_DENOISE": "median:0.1"}) == ("median", 0.1)
    assert tm.fit_denoise(environ={"OPENPLOT_FIT_DENOISE": "latest:0.2"}) == ("latest", 0.2)
    for bad in ("mean:0.1", "median:x", "median:0", "median:-1", "median", "median:nan"):
        with pytest.raises(ValueError):
            tm.fit_denoise(environ={"OPENPLOT_FIT_DENOISE": bad})


def test_sweep_config_denoise():
    cfg = sweep.sweep_config(["--denoise"])
    assert cfg["denoise"] == (("median", 0.05), ("median", 0.10), ("median", 0.20), ("latest", 0.10))
    assert cfg["ks"] == ()
    assert cfg["dedupe"] is True
    assert cfg["out_name"] == "sweep_denoise.json"


def test_denoise_label_and_steps():
    assert sweep.denoise_label("median", 0.1) == "median:0.1"
    assert sweep.denoise_label("median", 0.05) == "median:0.05"
    assert sweep.denoise_label("latest", 0.1) == "latest:0.1"
    assert sweep.sweep_steps((), denoise=(("median", 0.1),)) == [
        "load + clean",
        "median:0.1: build frames", "median:0.1: train", "median:0.1: score val",
    ]


def test_best_run_lowest_val_mdape():
    runs = [{"how": "median", "val_mdape": 12.0}, {"how": "latest", "val_mdape": 11.2},
            {"how": "median", "val_mdape": 11.9}]
    assert sweep.best_run(runs)["how"] == "latest"


def _stub_split(monkeypatch, train_all, test_frame):
    monkeypatch.setattr(tm, "split", lambda df: (train_all, test_frame))
    monkeypatch.setattr(tm, "build_training_frame", lambda rows, click_rows: rows)
    monkeypatch.setattr(tm, "build_reference", lambda rows: None)
    monkeypatch.setattr(tm, "app_views", lambda rows, ref: {tm.PRIMARY_VIEW: rows})


def test_build_frames_denoise_wiring(monkeypatch):
    fit_rows = _rows([20_000, 22_000, 24_000], posted="2026-11-01")
    val_rows = _rows([20_000], fold="val").assign(bedrooms=5.0)
    train_all = pd.concat([fit_rows, val_rows], ignore_index=True)
    _stub_split(monkeypatch, train_all, train_all.iloc[0:0].drop(columns="fold"))

    out = tm.build_frames(train_all, with_test=False, denoise=("median", 0.6))

    assert out["denoise"]["how"] == "median"
    assert out["denoise"]["fit_rows"] == 3
    assert (out["fit_frame"][TARGET] == 1_100_000).all()
    assert out["val_frame"][TARGET].iloc[0] == 1_000_000  # validation is never denoised


def test_build_frames_denoise_off_by_default(monkeypatch):
    fit_rows = _rows([20_000, 22_000, 24_000], posted="2026-11-01")
    train_all = fit_rows.copy()
    _stub_split(monkeypatch, train_all, train_all.iloc[0:0].drop(columns="fold"))

    out = tm.build_frames(train_all, with_test=False)

    assert out["denoise"] is None
    assert out["fit_clean"] is None
    assert out["fit_frame"][TARGET].tolist() == [1_000_000, 1_100_000, 1_200_000]
