"""Kernel comparables and the map-click rows of the training frame."""
import numpy as np
import pytest

import prepare_data as pdata
from prepare_data import EXTRA_V4, FORM_HIDDEN, add_features, build_reference, build_training_frame
from test_pipeline import _condo_history, _twenty_condos_nearby


def _probe(area, lat=13.720, lon=100.56):
    return _condo_history([(area, 1.0, lat, lon)]).drop(columns="appraisal_value")


def _features(probe, hist):
    return add_features(probe, build_reference(hist)).iloc[0]


def test_same_size_neighbours_set_the_price():
    f = _features(_probe(30.0), _twenty_condos_nearby())
    assert np.exp(f["kern_unit_ppsqm"]) == pytest.approx(150_000, rel=0.01)
    f = _features(_probe(120.0), _twenty_condos_nearby())
    assert np.exp(f["kern_unit_ppsqm"]) == pytest.approx(80_000, rel=0.01)


def test_nearer_neighbours_weigh_more():
    near = [(30.0, 150_000 * 30.0, 13.7200, 100.56)] * 5
    far = [(30.0, 100_000 * 30.0, 13.7300, 100.56)] * 10  # 1.1 km away
    f = _features(_probe(30.0), _condo_history(near + far))
    assert np.exp(f["kern_unit_ppsqm"]) > 140_000 > np.exp(f["knn_sz_ppsqm"])
    assert f["kern_unit_n"] == pytest.approx(5.0, abs=0.01)


def test_one_mistyped_price_is_clipped():
    rows = [(30.0, 150_000 * 30.0, 13.72, 100.56)] * 9 + [(30.0, 150_000 * 30.0 * 1000, 13.72, 100.56)]
    f = _features(_probe(30.0), _condo_history(rows))
    assert np.exp(f["kern_unit_ppsqm"]) < 150_000 * 1.15


@pytest.mark.parametrize("case", ["no pin", "index without areas"])
def test_falls_back_to_size_knn(case):
    ref = build_reference(_twenty_condos_nearby())
    probe = _probe(30.0)
    if case == "no pin":
        probe = probe.assign(latitude=np.nan, longitude=np.nan)
    else:
        for entry in ref["geo"].values():
            del entry["area"]
    f = add_features(probe, ref).iloc[0]
    assert np.isfinite(f[list(EXTRA_V4)].to_numpy(dtype=float)).all()
    assert f["kern_unit_ppsqm"] == f["knn_sz_ppsqm"] and f["kern_unit_n"] == 0


def test_click_rows_add_pinned_rows_as_the_form_sees_them():
    hist = _twenty_condos_nearby().assign(bedrooms=2.0)
    hist.loc[:4, ["latitude", "longitude"]] = np.nan
    assert len(build_training_frame(hist)) == 20
    frame = build_training_frame(hist, click_rows=True)
    clicked = frame.iloc[20:]
    assert len(clicked) == 15
    assert (clicked["latitude"] != pdata.UNKNOWN).all()
    assert (clicked["bedrooms"] == pdata.UNKNOWN).all() and "bedrooms" in FORM_HIDDEN


def test_a_row_never_sees_its_own_price():
    # One listing at a wild price: every fold that describes it must exclude it.
    hist = _twenty_condos_nearby()
    hist.loc[0, "appraisal_value"] *= 2.5
    frame = build_training_frame(hist, click_rows=True)
    odd = frame[frame["appraisal_value"] == hist.loc[0, "appraisal_value"]]
    assert len(odd) == 2
    # Only the row's own price is above 150,000, so any excess would be a leak.
    assert (np.exp(odd["kern_unit_ppsqm"]) <= 150_000 * 1.001).all()
