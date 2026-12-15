import numpy as np
import pandas as pd
import pytest

import score_fresh as sf


def _write(path, df):
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(path, index=False, encoding="utf-8-sig")


def test_filter_new_drops_seen_ids(tmp_path):
    old1 = tmp_path / "old1"
    old2 = tmp_path / "old2"
    fresh = tmp_path / "fresh"
    out = tmp_path / "out"
    cols = ["listing_id", "price"]
    _write(old1 / "dotproperty_listings.csv", pd.DataFrame({"listing_id": ["a", "b"], "price": [1, 2]}))
    _write(old2 / "dotproperty_listings.csv", pd.DataFrame({"listing_id": ["c"], "price": [3]}))
    _write(fresh / "dotproperty_listings.csv", pd.DataFrame(
        {"listing_id": ["a", "c", "d", "e", "e"], "price": [1, 3, 4, 5, 6]}))
    for src in ("ddproperty", "hipflat", "baania"):
        _write(old1 / f"{src}_listings.csv", pd.DataFrame(columns=cols))
        _write(fresh / f"{src}_listings.csv", pd.DataFrame(columns=cols))

    report = sf.filter_new(fresh, [old1, old2], out)

    assert report["dotproperty"] == {"fresh": 5, "new": 2}
    written = pd.read_csv(out / "dotproperty_listings.csv", dtype={"listing_id": str},
                          encoding="utf-8-sig")
    assert list(written["listing_id"]) == ["d", "e"]
    assert written["price"].tolist() == [4, 6]  # duplicate 'e' keeps the last row


def test_filter_new_missing_source_writes_header(tmp_path):
    old = tmp_path / "old"
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    out = tmp_path / "out"
    _write(old / "hipflat_listings.csv", pd.DataFrame({"listing_id": ["x"], "price": [1], "url": ["u"]}))
    for src in ("dotproperty", "ddproperty", "baania"):
        _write(old / f"{src}_listings.csv", pd.DataFrame(columns=["listing_id"]))
        _write(fresh / f"{src}_listings.csv", pd.DataFrame(columns=["listing_id"]))

    report = sf.filter_new(fresh, [old], out)

    assert report["hipflat"] == {"fresh": 0, "new": 0}
    written = pd.read_csv(out / "hipflat_listings.csv", encoding="utf-8-sig")
    assert list(written.columns) == ["listing_id", "price", "url"]
    assert len(written) == 0


def test_filter_new_missing_source_everywhere_raises(tmp_path):
    old = tmp_path / "old"
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    for src in ("dotproperty", "ddproperty", "baania"):
        _write(old / f"{src}_listings.csv", pd.DataFrame(columns=["listing_id"]))
        _write(fresh / f"{src}_listings.csv", pd.DataFrame(columns=["listing_id"]))

    with pytest.raises(FileNotFoundError, match="hipflat"):
        sf.filter_new(fresh, [old], tmp_path / "out")


def test_nan_to_none_is_recursive():
    obj = {"a": float("nan"), "b": [1.0, float("nan"), {"c": np.float64("nan")}],
           "d": 2.5, "e": "x"}
    assert sf._nan_to_none(obj) == {"a": None, "b": [1.0, None, {"c": None}],
                                    "d": 2.5, "e": "x"}


def test_check_fresh_date_rejects_existing_scrape_dates():
    with pytest.raises(SystemExit, match="2026-12-12"):
        sf._check_fresh_date("2026-12-12", ["dir|2026-12-12"], "2026-09-18")
    with pytest.raises(SystemExit, match="2026-09-18"):
        sf._check_fresh_date("2026-09-18", [], "2026-09-18")
    sf._check_fresh_date("2026-12-15", ["dir|2026-12-12"], "2026-09-18")


def test_hybrid_pick_by_type():
    types = pd.Series(["คอนโด", "ที่ดิน", "บ้านเดี่ยว"])
    preds = {"oct": np.array([1.0, 2.0, 3.0]), "roads": np.array([10.0, 20.0, 30.0])}
    out = sf.hybrid_pick(types, preds, {"คอนโด": "oct"}, "roads")
    assert out.tolist() == [1.0, 20.0, 30.0]


def test_hybrid_pick_missing_bundle_raises():
    types = pd.Series(["คอนโด"])
    preds = {"roads": np.array([10.0])}
    with pytest.raises(KeyError, match="oct"):
        sf.hybrid_pick(types, preds, {"คอนโด": "oct"}, "roads")


def test_mdape_and_ci():
    actual = np.array([100.0] * 4)
    pred = np.array([110.0, 90.0, 120.0, 100.0])
    assert sf.mdape(actual, pred) == pytest.approx(10.0)
    lo, hi = sf.bootstrap_ci(actual, pred, n_boot=200, seed=1)
    assert lo <= 10.0 <= hi
    assert sf.bootstrap_ci(actual, pred, n_boot=200, seed=1) == (lo, hi)


def test_paired_diff_zero_when_identical():
    actual = np.array([100.0, 200.0, 300.0, 400.0])
    pred = np.array([110.0, 190.0, 330.0, 380.0])
    d, lo, hi = sf.paired_diff_ci(actual, pred, pred, n_boot=200, seed=0)
    assert d == 0.0
    assert lo == 0.0
    assert hi == 0.0


def test_summarize_groups():
    frame = pd.DataFrame({
        "collateral_type": ["คอนโด", "คอนโด", "ที่ดิน", "ที่ดิน"],
        "actual": [100.0, 200.0, 100.0, 100.0],
        "pred_oct": [110.0, 180.0, 100.0, 150.0],
        "pred_roads": [120.0, 200.0, 90.0, 100.0],
    })
    res = sf.summarize(frame, ["oct", "roads"], ref="oct")
    assert set(res) == {"diff_note", "overall", "คอนโด", "ที่ดิน"}
    assert "positive means" in res["diff_note"]
    assert res["overall"]["n"] == 4
    assert res["คอนโด"]["n"] == 2
    assert "diff_vs_oct" in res["ที่ดิน"]
    assert set(res["ที่ดิน"]["diff_vs_oct"]) == {"roads"}
    assert "oct" not in res["ที่ดิน"]["diff_vs_oct"]
    assert set(res["overall"]["oct"]) >= {"MdAPE", "ci"}
