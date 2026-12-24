"""Tests for the data pipeline and the served ensemble."""
from __future__ import annotations

import json
import os
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import pytest

import prepare_data as pdata
from prepare_data import (
    CATEGORICAL, FEATURES, FOLD_SEED, MAX_VALUE, MIN_VALUE, TARGET, TEST_YEARS,
    add_features, assign_folds, build_reference, build_training_frame, clean, split, to_price,
)
from prepare_data import BASE_FEATURES, EXTRA_V2, EXTRA_V4
from train_models import serve_rows


def test_served_features_include_every_extra_v2_feature():
    """FEATURES is the list the served models train and predict on: it must carry the
    validated EXTRA_V2 features on top of BASE_FEATURES, with no duplicates."""
    assert set(EXTRA_V2) <= set(FEATURES)
    assert FEATURES == BASE_FEATURES + list(EXTRA_V2) + list(EXTRA_V4)
    assert len(FEATURES) == len(set(FEATURES))

HERE = Path(__file__).parent


def _ensemble_members(bundle: dict, frame: pd.DataFrame) -> dict[str, float]:
    """Run one row through the served bundle, the way api.py does."""
    featured = add_features(frame, bundle["reference"])
    area = featured["area_sqm"].to_numpy(dtype=float)
    X_raw = featured[bundle["features"]]
    X_cat = X_raw.copy()
    for c in CATEGORICAL:
        X_cat[c] = pd.Categorical(X_cat[c], categories=bundle["categories"][c])
    return {n: float(to_price(m.predict(X_raw if n == "CatBoost" else X_cat), area)[0])
            for n, m in bundle["models"].items()}


@pytest.fixture(scope="module")
def bundle():
    return joblib.load(HERE / "models/ensemble.joblib")


@pytest.fixture(scope="module")
def sample():
    """A small hand-made frame - the tests must not depend on the 300k file."""
    return pd.DataFrame({
        "collateral_type": ["ห้องชุด (คอนโดมิเนียม)"] * 4 + ["ที่ดิน/สิ่งปลูกสร้าง/ที่ดินพร้อมสิ่งปลูกสร้าง"] * 4,
        "province": ["กรุงเทพมหานคร"] * 8,
        "district": ["คลองเตย"] * 4 + ["สวนหลวง"] * 4,
        "sub_district": ["คลองเตย"] * 4 + ["สวนหลวง"] * 2 + ["อ่อนนุช"] * 2,
        "appraisal_value": [3e6, 5e6, 0.01, 9e9, 8e6, 12e6, 4e6, 6e6],
        "area_sqm": [45.0, 70.0, 60.0, 80.0, 200.0, 300.0, 1.0, 250.0],
        "n_units": [1, 1, 1, 1, 1, 2, 1, 1],
        "year": [2561, 2565, 2563, 2564, 2566, 2567, 2568, 2569],
        "parent_case_id": ["a", "b", "c", "d", "e", "f", "g", "h"],
    })


@pytest.fixture(scope="module")
def sample_years():
    """1,000 rows across the two newest years; only `year` matters to assign_folds."""
    years = [2569] * 900 + [2568] * 100
    return pd.DataFrame({
        "collateral_type": ["คอนโด"] * 1000,
        "province": ["กรุงเทพมหานคร"] * 1000,
        "district": ["คลองเตย"] * 1000,
        "sub_district": ["คลองเตย"] * 1000,
        "appraisal_value": [5e6] * 1000,
        "area_sqm": [50.0] * 1000,
        "n_units": [1] * 1000,
        "year": years,
        "parent_case_id": [str(i) for i in range(1000)],
    })


def test_cal_fold_leaves_test_rows_unchanged(sample_years):
    fold = assign_folds(sample_years)
    in_test_years = sample_years.year.isin(TEST_YEARS)
    u = np.random.default_rng(FOLD_SEED).random(in_test_years.sum())
    assert (fold[in_test_years].to_numpy() == "test").sum() == (u < 0.20).sum()
    assert set(fold.unique()) <= {"fit", "val", "cal", "test"}
    assert (fold == "cal").sum() == ((u >= 0.30) & (u < 0.40)).sum()


def test_serve_rows_exclude_cal_and_test(sample_years):
    train, test = split(sample_years)
    served = serve_rows(train)
    assert "cal" not in set(served.fold) and len(served) + (train.fold == "cal").sum() == len(train)


class TestClean:
    def test_drops_values_outside_the_sane_range(self, sample):
        out, report = clean(sample)
        assert out[TARGET].min() >= MIN_VALUE
        assert out[TARGET].max() <= MAX_VALUE
        assert report["dropped_value_range"] == 2  # 0.01 and 9e9

    def test_drops_implausible_areas(self, sample):
        out, _ = clean(sample)
        assert (out.area_sqm >= 10).all()

    def test_reports_row_counts_that_add_up(self, sample):
        out, report = clean(sample)
        assert report["rows_out"] == len(out)
        assert report["rows_in"] == len(sample)


class TestRentFilter:
    def test_drops_rentals_posted_as_sales(self):
        frame = pd.DataFrame({
            "collateral_type": ["คอนโด"] * 3, "province": ["กรุงเทพมหานคร"] * 3,
            "district": ["คลองเตย"] * 3, "sub_district": ["คลองเตย"] * 3,
            "area_sqm": [34.0, 34.0, 34.0], "n_units": [1] * 3, "year": [2569] * 3,
            # monthly rent in the title; rent typed into the price box; a real sale
            "appraisal_value": [13_000.0 * 300, 25_000.0 * 10, 5_200_000.0],
            "rent_like": [True, False, False],
        })
        out, report = clean(frame)
        assert len(out) == 1 and out[TARGET].iloc[0] == 5_200_000.0
        # 250k for 34 sqm is 7,353 baht/sqm - under the condo floor, so rent too.
        assert report["dropped_rent"] == 2

    def test_rent_title_detection(self):
        from prepare_data import _rent_like
        titles = pd.Series(["Diamond สุขุมวิท ราคา 13,000 บาทต่อเดือน", "1 bed condo for rent BTS",
                            "ขาย - ให้เช่า คอนโด Aspire", "ขายคอนโด Noble Ploenchit"])
        assert _rent_like(titles).tolist() == [True, True, False, False]


class TestProjectSnap:
    def test_a_click_on_a_tower_takes_its_project(self):
        from prepare_data import snap_to_project
        hist = pd.DataFrame({
            "collateral_type": ["คอนโด"] * 2, "province": ["กรุงเทพมหานคร"] * 2,
            "district": ["คลองเตย"] * 2, "sub_district": ["คลองเตย"] * 2,
            "area_sqm": [40.0, 40.0], "n_units": [1, 1], "year": [2569, 2569],
            "appraisal_value": [6e6, 6.2e6], "project_key": ["tower", "tower"],
            "latitude": [13.7300, 13.7300], "longitude": [100.5600, 100.5600],
        })
        ref = build_reference(hist)
        clicks = pd.DataFrame({"latitude": [13.7303, 13.7400], "longitude": [100.5600, 100.5600],
                               "project_key": [np.nan, np.nan]})
        assert snap_to_project(clicks, ref).tolist() == ["tower", None]  # ~33 m vs ~1.1 km


class TestSplit:
    def test_test_set_holds_only_the_held_out_years(self, sample):
        out, _ = clean(sample)
        train, test = split(out)
        assert set(test.year).issubset(set(TEST_YEARS))
        assert (train.fold != "test").all()

    def test_no_row_is_in_both_halves(self, sample):
        out, _ = clean(sample)
        train, test = split(out)
        assert len(train) + len(test) == len(out)


class TestDerivedFeatures:
    def test_produces_every_declared_feature(self, sample):
        out, _ = clean(sample)
        ref = build_reference(out)
        assert set(FEATURES).issubset(add_features(out, ref).columns)

    def test_no_feature_is_ever_nan(self, sample):
        out, _ = clean(sample)
        featured = add_features(out, build_reference(out))
        assert featured[FEATURES].notna().all().all()

    def test_unknown_location_falls_back_instead_of_nan(self, sample):
        out, _ = clean(sample)
        ref = build_reference(out)
        unknown = out.head(1).copy()
        unknown["district"] = "ไม่มีเขตนี้"
        unknown["province"] = "ไม่มีจังหวัดนี้"
        derived = add_features(unknown, ref)
        assert derived[FEATURES].notna().all().all()
        assert derived["province_ppsqm"].iloc[0] == pytest.approx(ref["global"])
        # Nothing comparable has ever been valued there, and the row says so.
        assert derived["comp_n"].iloc[0] == 0
        assert derived["nn_dist"].iloc[0] == 9.0

    def test_area_per_unit_never_divides_by_zero(self, sample):
        out, _ = clean(sample)
        out.loc[:, "n_units"] = 0
        derived = add_features(out, build_reference(out))
        assert np.isfinite(derived["area_per_unit"]).all()

    def test_text_facts_are_numeric_and_unknown_when_absent(self, sample):
        out, _ = clean(sample)
        derived = add_features(out, build_reference(out))
        for col in pdata.EXTRA_V3:
            assert (derived[col] == pdata.UNKNOWN).all()
        stated = out.assign(floors=2.0)
        assert (add_features(stated, build_reference(out))["floors"] == 2.0).all()


class TestTrainingFrame:
    def test_keeps_every_training_row(self, sample):
        out, _ = clean(sample)
        train, _ = split(out)
        assert len(build_training_frame(train)) == len(train)

    def test_a_fit_row_never_sees_itself(self, sample):
        """Out-of-fold: a row's comparables come from the other folds, so a
        row alone in its project finds no project comparable at all."""
        out, _ = clean(sample)
        out["project_key"] = [f"p{i}" for i in range(len(out))]
        train, _ = split(out)
        frame = build_training_frame(train)
        assert (frame["proj_n"] == 0).all()


class TestGeoFeatures:
    def test_counts_listings_within_each_radius(self):
        # Three condos ~0.5 km apart on a line, one 30 km away.
        hist = pd.DataFrame({
            "collateral_type": ["คอนโด"] * 4, "province": ["กรุงเทพมหานคร"] * 4,
            "district": ["คลองเตย"] * 4, "sub_district": ["คลองเตย"] * 4,
            "area_sqm": [40.0] * 4, "n_units": [1] * 4, "year": [2569] * 4,
            "appraisal_value": [4e6, 4.4e6, 4.8e6, 2e6],
            "latitude": [13.720, 13.7245, 13.729, 14.0], "longitude": [100.56] * 4,
        })
        ref = build_reference(hist)
        probe = hist.head(1).drop(columns="appraisal_value")
        f = add_features(probe, ref)
        assert f["geo1_n"].iloc[0] == 2  # itself + 0.5 km; 1.0 km is just outside
        assert f["geo2_n"].iloc[0] == 3
        assert f[FEATURES].notna().all().all()

    def test_a_row_without_a_pin_falls_back(self, sample):
        out, _ = clean(sample)
        f = add_features(out, build_reference(out))
        assert (f["geo1_n"] == 0).all()
        assert (f["latitude"] == -1).all()


class TestServedBundle:
    def test_carries_all_three_models(self, bundle):
        assert set(bundle["models"]) == {"CatBoost", "LightGBM", "XGBoost"}

    def test_every_model_has_a_non_zero_weight(self, bundle):
        # A three-model ensemble with a zeroed member is a two-model ensemble.
        assert all(w > 0 for w in bundle["weights"].values())
        assert sum(bundle["weights"].values()) == pytest.approx(1.0)

    def test_calibration_covers_both_property_types(self, bundle):
        calib = bundle["calibration"]
        assert "__default__" in calib
        for v in calib.values():
            assert 0 < v["q10"] < 1 < v["q90"]

    def test_predicts_a_positive_price_for_a_normal_condo(self, bundle):
        frame = pd.DataFrame([{
            "collateral_type": "คอนโด",
            "province": "กรุงเทพมหานคร", "district": "คลองเตย", "sub_district": "คลองเตย",
            "area_sqm": 65.0, "n_units": 1, "year": 2569,
        }])
        preds = _ensemble_members(bundle, frame)
        assert all(p > 0 for p in preds.values())
        blend = sum(bundle["weights"][n] * p for n, p in preds.items())
        assert 1e6 < blend < 1e8

    def test_price_rises_with_area(self, bundle):
        def price(area: float) -> float:
            frame = pd.DataFrame([{
                "collateral_type": "คอนโด",
                "province": "กรุงเทพมหานคร", "district": "คลองเตย", "sub_district": "คลองเตย",
                "area_sqm": area, "n_units": 1, "year": 2569,
            }])
            preds = _ensemble_members(bundle, frame)
            return sum(bundle["weights"][n] * p for n, p in preds.items())
        assert price(120) > price(40)

    def test_depreciation_starts_at_one_for_a_new_building(self, bundle):
        curve = bundle["depreciation"]
        assert curve and curve[0]["age_lo"] == 0
        assert curve[0]["factor"] == pytest.approx(1.0)


@pytest.fixture(scope="module")
def client():
    from api import app
    return app.test_client()


class TestApi:
    def test_nearby_reports_listings_in_the_radius(self, client):
        r = client.get("/api/nearby?lat=13.7245&lng=100.5600&radius=1000&type=condo&buildingAge=10")
        assert r.status_code == 200
        body = r.get_json()
        assert body["total"] > 0
        g = body["groups"][0]
        assert g["p25_ppsqm"] <= g["median_ppsqm"] <= g["p75_ppsqm"]
        assert "adjusted_ppsqm" in g

    def test_nearby_averages_every_type_in_the_radius(self, client):
        r = client.get("/api/nearby?lat=13.7245&lng=100.5600&radius=1000")
        groups = r.get_json()["groups"]
        assert len({g["label"] for g in groups}) > 1
        for g in groups:
            assert g["mean_price"] > 0 and g["mean_ppsqm"] > 0 and g["mean_area"] > 0

    def test_trimmed_mean_drops_the_tails(self):
        from api import trimmed_mean
        assert trimmed_mean(np.array([1.0] * 9 + [1000.0]), 0.1) == 1.0

    def test_nearby_rejects_an_odd_radius(self, client):
        assert client.get("/api/nearby?lat=13.7&lng=100.5&radius=1500").status_code == 400

    def test_explain_from_a_map_click_returns_200(self, client):
        r = client.post("/api/explain", json={
            "lat": 13.7245, "lng": 100.56, "area": 40, "propertyType": "condo",
            "bedrooms": 1, "buildingAge": 5})
        assert r.status_code == 200
        assert r.get_json()["groups"]

    def test_predict_from_a_map_click(self, client):
        r = client.post("/api/predict", json={
            "lat": 13.7245, "lng": 100.56, "area": 40, "propertyType": "condo",
            "bedrooms": 1, "buildingAge": 5})
        assert r.status_code == 200
        assert r.get_json()["predictedPrice"] > 0

    def test_house_accepts_land_size_and_floors(self, client):
        r = client.post("/api/predict", json={
            "subdistrictId": "103301", "area": 120, "propertyType": "house",
            "landSqwa": 50, "floors": 2})
        assert r.status_code == 200

    def test_bad_land_size_is_named_in_the_error(self, client):
        r = client.post("/api/predict", json={
            "subdistrictId": "103301", "area": 120, "propertyType": "house", "landSqwa": "abc"})
        assert r.status_code == 400
        assert "landSqwa" in r.get_json()["error"]

    def test_out_of_range_or_fractional_floors_is_named_in_the_error(self, client):
        for floors in (9, 2.5):
            r = client.post("/api/predict", json={
                "subdistrictId": "103301", "area": 120, "propertyType": "house", "floors": floors})
            assert r.status_code == 400
            assert "floors" in r.get_json()["error"]

    def test_land_size_floors_and_corner_reach_the_features_for_a_house(self):
        from api import _priced
        err, p = _priced({"subdistrictId": "103301", "area": 120, "propertyType": "house",
                          "landSqwa": 50, "floors": 2, "corner": True})
        assert err is None
        f = p["featured"].iloc[0]
        assert f["land_sqwa"] == 50 and f["floors"] == 2 and f["corner"] == 1.0

    def test_floors_are_dropped_for_land_but_corner_and_size_are_kept(self):
        from api import _priced
        err, p = _priced({"subdistrictId": "103301", "area": 400, "propertyType": "land",
                          "landSqwa": 50, "floors": 2, "corner": True})
        assert err is None
        f = p["featured"].iloc[0]
        assert f["land_sqwa"] == 50 and f["corner"] == 1.0
        assert f["floors"] == -1

    def test_condo_drops_land_fields_to_unknown(self):
        from api import _priced
        err, p = _priced({"lat": 13.7245, "lng": 100.56, "area": 40, "propertyType": "condo",
                          "landSqwa": 50, "floors": 2, "corner": True})
        assert err is None
        f = p["featured"].iloc[0]
        assert f["land_sqwa"] == -1 and f["floors"] == -1 and f["corner"] == -1

    def test_village_search_finds_an_estate_by_name(self, client):
        body = client.get("/api/projects?q=พฤกษา").get_json()
        assert body["total"] > 0
        assert all("พฤกษา" in p["name"].replace(" ", "") or "pruksa" in p["name"].lower()
                   for p in body["results"][:3])

    def test_predict_in_a_named_village(self, client):
        village = client.get("/api/projects?q=พฤกษา").get_json()["results"][0]
        r = client.post("/api/predict", json={
            "area": 120, "propertyType": "house" if "บ้านเดี่ยว" in village["types"] else "townhome",
            "project": village["key"]})
        assert r.status_code == 200
        meta = r.get_json()["meta"]
        assert meta["estate"] == "in" and meta["location_from"] == "project"

    def test_outside_an_estate_takes_the_measured_discount(self, client):
        base = {"lat": 13.86, "lng": 100.67, "area": 160, "propertyType": "house"}
        plain = client.post("/api/predict", json=base).get_json()
        out = client.post("/api/predict", json={**base, "estate": "out"}).get_json()
        adj = out["meta"]["estate_adjustment"]
        from api import METRICS
        if adj is None and not (METRICS.get("estate_premium", {}).get("บ้านเดี่ยว") or {}).get("vs_out"):
            pytest.skip("this scrape has too few 'outside' houses to measure the gap")
        assert adj["factor"] < 1 and plain["meta"]["estate_adjustment"] is None
        # The model's own response to the flag is small; the discount dominates.
        assert out["predictedPrice"] / plain["predictedPrice"] == pytest.approx(adj["factor"], abs=0.05)

    def test_estate_out_without_measured_gap_is_flagged(self, client, monkeypatch):
        import api
        # Pin the data to "no measured gap for a single house" so the test does not
        # depend on whichever scrape is currently served.
        monkeypatch.setitem(api.METRICS, "estate_premium", {})
        base = {"lat": 13.80, "lng": 100.70, "area": 150, "propertyType": "house"}
        out = client.post("/api/predict", json={**base, "estate": "out"}).get_json()
        assert out["meta"]["estate_adjustment"] is None
        assert out["meta"]["estate_unmeasured"] is True
        plain = client.post("/api/predict", json=base).get_json()
        assert plain["meta"]["estate_unmeasured"] is False

    def test_estate_is_ignored_for_a_condo(self, client):
        r = client.post("/api/predict", json={
            "lat": 13.7245, "lng": 100.56, "area": 40, "propertyType": "condo", "estate": "in"})
        assert r.get_json()["meta"]["estate"] is None

    def test_estate_out_is_not_flagged_unmeasured_for_a_condo(self, client):
        # A condo has no estate flag, so "out" is dropped and nothing is unmeasured.
        r = client.post("/api/predict", json={
            "lat": 13.7245, "lng": 100.56, "area": 40, "propertyType": "condo", "estate": "out"})
        meta = r.get_json()["meta"]
        assert meta["estate"] is None
        assert meta["estate_unmeasured"] is False

    def test_rejects_an_unknown_village(self, client):
        r = client.post("/api/predict", json={"area": 120, "propertyType": "house", "project": "nope"})
        assert r.status_code == 400

    def test_predict_returns_a_decision(self, client):
        r = client.post("/api/predict", json={
            "lat": 13.7245, "lng": 100.56, "area": 40, "propertyType": "condo",
            "bedrooms": 1, "buildingAge": 5})
        d = r.get_json()["decision"]
        assert d["label"] in {"accept", "defer", "reject"}
        assert 0.0 <= d["score"] <= 1.0
        assert set(d["components"]) == {"agreement", "local", "size", "district"}

    def test_dropdown_uses_dropdown_thresholds(self, client, bundle):
        r = client.post("/api/predict", json={
            "subdistrictId": "103301", "area": 120, "propertyType": "house"})
        assert r.status_code == 200
        body = r.get_json()
        seg = body["meta"]["collateral_type"]
        # The API serves the v2 learned-confidence table when the bundle has it,
        # and the v1 WQS table otherwise. Either way the dropdown table is used.
        if "decision_v2" in bundle and "confidence" in bundle:
            table = bundle["decision_v2"]["calibration_dropdown"]
        else:
            table = bundle["decision"]["calibration_dropdown"]
        expected = table.get(seg, table["__default__"])
        assert body["decision"]["alpha"] == expected["alpha"]
        assert body["decision"]["beta"] == expected["beta"]

    def test_missing_decision_table_gives_null(self, client, monkeypatch):
        import api
        no_tables = {"decision", "decision_v2", "confidence"}
        slim = {k: v for k, v in api.BUNDLE.items() if k not in no_tables}
        monkeypatch.setattr(api, "BUNDLE", slim)
        r = client.post("/api/predict", json={
            "lat": 13.7245, "lng": 100.56, "area": 40, "propertyType": "condo"})
        assert r.status_code == 200
        assert r.get_json()["decision"] is None

    def test_predict_has_no_explanation(self, client):
        body = client.post("/api/predict", json={
            "lat": 13.7245, "lng": 100.56, "area": 40, "propertyType": "condo"}).get_json()
        assert "explanation" not in body

    def test_explain_rejects_bad_input(self, client):
        assert client.post("/api/explain", json={
            "area": 120, "propertyType": "spaceship"}).status_code == 400
        assert client.post("/api/explain", json={
            "area": 5, "propertyType": "house", "subdistrictId": "103301"}).status_code == 400

    def test_explain_explains_the_price(self, client):
        import math
        req = {"lat": 13.7245, "lng": 100.56, "area": 40, "propertyType": "condo",
               "bedrooms": 1, "buildingAge": 5}
        price = client.post("/api/predict", json=req).get_json()["predictedPrice"]
        ex = client.post("/api/explain", json=req).get_json()
        groups = ex["groups"]
        assert {g["key"] for g in groups} == {
            "location", "comparables", "size", "unit", "type_project", "time"}
        assert len(groups) == 6
        logs = [abs(g["log"]) for g in groups]
        assert logs == sorted(logs, reverse=True)
        assert len(ex["top_features"]) == 5
        for g in groups:
            assert all(math.isfinite(g[k]) for k in ("log", "pct"))
        for f in ex["top_features"]:
            assert f["label"] and f["icon"] and math.isfinite(f["pct"])
        assert math.isfinite(ex["base_price"]) and math.isfinite(ex["other_pct"])
        # base * the group effects * the unexplained rest rebuilds the price
        rebuilt = ex["base_price"]
        for g in groups:
            rebuilt *= 1 + g["pct"] / 100
        rebuilt *= 1 + ex["other_pct"] / 100
        assert rebuilt == pytest.approx(price, rel=0.02)

    def test_dropdown_explanation_is_finite(self, client):
        import math
        ex = client.post("/api/explain", json={
            "subdistrictId": "103301", "area": 120, "propertyType": "house"}).get_json()
        assert all(math.isfinite(g["log"]) and math.isfinite(g["pct"]) for g in ex["groups"])
        assert all(math.isfinite(f["pct"]) for f in ex["top_features"])
        assert math.isfinite(ex["other_pct"]) and math.isfinite(ex["base_price"])

    def test_estate_out_with_measured_gap_is_not_unmeasured(self, client, monkeypatch):
        import api
        premiums = {**api.METRICS.get("estate_premium", {}), "บ้านเดี่ยว": {"vs_out": {"pct": 25.0}}}
        monkeypatch.setitem(api.METRICS, "estate_premium", premiums)
        base = {"lat": 13.86, "lng": 100.67, "area": 160, "propertyType": "house"}
        out = client.post("/api/predict", json={**base, "estate": "out"}).get_json()
        assert out["meta"]["estate_adjustment"] is not None
        assert out["meta"]["estate_unmeasured"] is False

    def test_estate_out_lands_in_other(self, client, monkeypatch):
        import api
        # The scrape has no measured out-of-estate gap for a single house yet,
        # so inject one to exercise the estate-adjustment path.
        premiums = {**api.METRICS.get("estate_premium", {}), "บ้านเดี่ยว": {"vs_out": {"pct": 25.0}}}
        monkeypatch.setitem(api.METRICS, "estate_premium", premiums)
        base = {"lat": 13.86, "lng": 100.67, "area": 160, "propertyType": "house"}
        plain = client.post("/api/explain", json=base).get_json()
        out = client.post("/api/explain", json={**base, "estate": "out"}).get_json()
        # The model reads the estate flag, so each group moves a little (about
        # 0.012 log at most); the 20% discount itself must land in other_pct.
        by_key = lambda ex: {g["key"]: g["log"] for g in ex["groups"]}
        for k, v in by_key(plain).items():
            assert by_key(out)[k] == pytest.approx(v, abs=0.02)
        factor = client.post(
            "/api/predict", json={**base, "estate": "out"}).get_json()["meta"]["estate_adjustment"]["factor"]
        ratio = (1 + out["other_pct"] / 100) / (1 + plain["other_pct"] / 100)
        assert ratio == pytest.approx(factor, rel=0.01)


    def test_condo_search_and_grade_filter(self, client):
        body = client.get("/api/projects?kind=condo&grade=ultimate").get_json()
        assert body["total"] > 0
        assert all(p["kind"] == "condo" and p["grade"] == "ultimate" for p in body["results"])

    def test_grades_rise_with_price(self, client):
        body = client.get("/api/grades").get_json()
        for kind in ("village", "condo"):
            prices = [r["ppsqm_median"] for r in body[kind] if "ppsqm_median" in r]
            assert prices == sorted(prices, reverse=True)


class TestEstate:
    def test_grade_bands(self):
        from estate import CONDO_GRADES, VILLAGE_GRADES, grade
        assert grade(70e6, VILLAGE_GRADES) == "super_luxury"
        assert grade(150e6, VILLAGE_GRADES) == "super_luxury"
        assert grade(20e6, VILLAGE_GRADES) == "luxury"
        assert grade(4e6, VILLAGE_GRADES) == "economy"
        assert grade(2e6, VILLAGE_GRADES) == "entry"
        assert grade(600e3, CONDO_GRADES) == "ultimate"
        assert grade(100e3, CONDO_GRADES) == "main"
        assert grade(40e3, CONDO_GRADES) == "entry"

    def test_flag_prefers_a_stated_outside(self):
        from estate import estate_flag
        flag = estate_flag(pd.Series(["บ้านเดี่ยว", "บ้านเดี่ยว", "บ้านเดี่ยว", "คอนโด"]),
                           pd.Series([None, "x", None, "y"]),
                           pd.Series(["หมู่บ้าน ... บ้านสร้างเอง", "", "ขายบ้าน", "โครงการ"]))
        assert flag.iloc[0] == 0 and flag.iloc[1] == 1
        assert np.isnan(flag.iloc[2]) and np.isnan(flag.iloc[3])

    def test_premium_is_reported_for_both_house_types(self):
        m = json.loads((HERE / "models/metrics.json").read_text(encoding="utf-8"))
        for t in ("บ้านเดี่ยว", "ทาวน์เฮ้าส์"):
            assert m["estate_premium"][t]["vs_unnamed"]["cells"] >= 5


class TestMetricsFile:
    def test_reports_the_honest_test_years(self):
        m = json.loads((HERE / "models/metrics.json").read_text(encoding="utf-8"))
        # A model trained with OPENPLOT_FOLD_LOCK also tests on older-year rows: every
        # listing that matches a locked test unit goes to test, so it cannot leak into fit.
        years = m["protocol"]["test_years"]
        assert set(TEST_YEARS) <= set(years) and max(years) == max(TEST_YEARS)
        assert m["protocol"]["validation"] != m["protocol"]["test"]

    def test_feature_importance_sums_to_one(self):
        m = json.loads((HERE / "models/metrics.json").read_text(encoding="utf-8"))
        assert sum(m["feature_importance"].values()) == pytest.approx(1.0, abs=1e-3)


def test_bundle_carries_decision_thresholds_for_both_views(bundle):
    for view in ("calibration", "calibration_dropdown"):
        segments = bundle["decision"][view]
        assert "__default__" in segments
        for seg in segments.values():
            for k in ("alpha", "beta"):
                assert seg[k] is None or 0.0 <= seg[k] <= 1.0


def _condo_history(rows: list[tuple[float, float, float, float]]) -> pd.DataFrame:
    """(area_sqm, appraisal_value, latitude, longitude) per listing, one district."""
    area, value, lat, lon = (np.array(col, dtype=float) for col in zip(*rows))
    n = len(rows)
    return pd.DataFrame({
        "collateral_type": ["คอนโด"] * n, "province": ["กรุงเทพมหานคร"] * n,
        "district": ["คลองเตย"] * n, "sub_district": ["คลองเตย"] * n,
        "area_sqm": area, "n_units": [1] * n, "year": [2569] * n,
        "appraisal_value": value, "latitude": lat, "longitude": lon,
    })


def _twenty_condos_nearby() -> pd.DataFrame:
    """Ten 30 sqm condos at 150k/sqm and ten 120 sqm at 80k/sqm, all within ~1 km."""
    rows = []
    for i in range(10):
        lat = 13.720 + i * 0.0001
        rows.append((30.0, 150_000.0 * 30.0, lat, 100.56))
        rows.append((120.0, 80_000.0 * 120.0, lat + 0.00005, 100.56))
    return _condo_history(rows)


class TestFeaturesV2:
    def test_v2_columns_finite(self, sample):
        out, _ = clean(sample)
        f = add_features(out, build_reference(out))
        assert np.isfinite(f[list(pdata.EXTRA_V2)].to_numpy()).all()

    def test_v2_columns_finite_with_and_without_pins(self):
        hist = _twenty_condos_nearby()
        ref = build_reference(hist)
        pinned = hist.head(3).drop(columns="appraisal_value")
        unpinned = pinned.assign(latitude=np.nan, longitude=np.nan)
        f = add_features(pd.concat([pinned, unpinned], ignore_index=True), ref)
        assert np.isfinite(f[list(pdata.EXTRA_V2)].to_numpy()).all()
        assert (f.loc[3:, "knn_iqr"] == 0.0).all()

    def test_proj_area_ratio_zero_without_project(self, sample):
        out, _ = clean(sample)
        f = add_features(out, build_reference(out))
        assert (f["proj_area_ratio"] == 0.0).all()

    def test_knn_sz_prefers_similar_size(self):
        ref = build_reference(_twenty_condos_nearby())
        probe = _condo_history([(32.0, 1.0, 13.720, 100.56)]).drop(columns="appraisal_value")
        f = add_features(probe, ref)
        assert np.exp(f["knn_sz_ppsqm"].iloc[0]) == pytest.approx(150_000.0, rel=0.01)

    def test_knn_sz_falls_back_when_fewer_than_three_similar(self):
        hist = _condo_history([(120.0, 80_000.0 * 120.0, 13.720 + i * 0.0001, 100.56)
                               for i in range(10)])
        f = add_features(hist.head(1).drop(columns="appraisal_value"), build_reference(hist))
        assert f["knn_sz_ppsqm"].iloc[0] == f["knn_ppsqm"].iloc[0]
        assert f["knn_sz_dist_m"].iloc[0] == f["knn_dist_m"].iloc[0]

    def test_proj_area_from_fit_only(self):
        fit = _condo_history([(30.0, 4.5e6, 13.720, 100.56), (40.0, 6e6, 13.721, 100.56)])
        fit["project_key"] = "projectalpha"
        val = _condo_history([(90.0, 9e6, 13.722, 100.56)])
        val["project_key"] = "projectbeta"
        ref = build_reference(fit)
        assert "projectbeta" not in ref["proj_area"].index.get_level_values("project_key")
        probe = val.drop(columns="appraisal_value")
        assert add_features(probe, ref)["proj_area_ratio"].iloc[0] == 0.0

    def test_old_reference_without_size_columns_still_works(self):
        # The served bundle was built before "area" and "proj_area" existed.
        hist = _twenty_condos_nearby()
        hist["project_key"] = "projectalpha"
        ref = build_reference(hist)
        for entry in ref["geo"].values():
            del entry["area"]
        del ref["proj_area"]
        probe = hist.head(1).drop(columns="appraisal_value")
        f = add_features(probe, ref)
        assert np.isfinite(f[list(pdata.EXTRA_V2)].to_numpy()).all()
        assert f["knn_sz_ppsqm"].iloc[0] == f["knn_ppsqm"].iloc[0]
        assert f["knn_sz_dist_m"].iloc[0] == f["knn_dist_m"].iloc[0]
        assert (f["proj_area_ratio"] == 0.0).all()

    def test_proj_area_ratio_is_log_of_area_over_project_median(self):
        fit = _condo_history([(30.0, 4.5e6, 13.720, 100.56), (30.0, 4.5e6, 13.721, 100.56),
                              (30.0, 4.5e6, 13.722, 100.56)])
        fit["project_key"] = "projectalpha"
        probe = _condo_history([(60.0, 9e6, 13.720, 100.56)]).drop(columns="appraisal_value")
        probe["project_key"] = "projectalpha"
        f = add_features(probe, build_reference(fit))
        assert f["proj_area_ratio"].iloc[0] == pytest.approx(np.log(2.0), abs=1e-9)

    def test_proj_area_ratio_zero_median_is_no_project_and_no_warning(self):
        import warnings
        fit = _condo_history([(30.0, 4.5e6, 13.720, 100.56)])
        fit["project_key"] = "projectalpha"
        ref = build_reference(fit)
        ref["proj_area"] = ref["proj_area"] * 0.0
        probe = _condo_history([(60.0, 9e6, 13.720, 100.56)]).drop(columns="appraisal_value")
        probe["project_key"] = "projectalpha"
        with warnings.catch_warnings():
            warnings.simplefilter("error", RuntimeWarning)
            f = add_features(probe, ref)
        assert f["proj_area_ratio"].iloc[0] == 0.0


def _listing(source, price, area=35.0, bedrooms=1.0, posted="2026-11-01T00:00:00+00:00",
             district="วัฒนา", ptype="ห้องชุด (คอนโดมิเนียม)", project_key="towerA"):
    return {"property_type": ptype, "district": district, "area_sqm": area,
            "bedrooms": bedrooms, "price_thb": price, "source": source, "date_posted": posted,
            "project_key": project_key}


def test_dedupe_near_drops_cross_site_copy():
    df = pd.DataFrame([
        _listing("dotproperty", 2_000_000, area=35.0),
        _listing("hipflat", 2_020_000, area=35.4),
    ])
    assert len(pdata.dedupe_near(df)) == 1


def test_dedupe_near_keeps_distinct_units():
    df = pd.DataFrame([
        _listing("dotproperty", 2_000_000, area=35.0),
        _listing("hipflat", 2_100_000, area=35.4),
    ])
    assert len(pdata.dedupe_near(df)) == 2


def test_dedupe_near_keeps_same_site_pair():
    df = pd.DataFrame([
        _listing("dotproperty", 2_000_000),
        _listing("dotproperty", 2_020_000),
    ])
    assert len(pdata.dedupe_near(df)) == 2


def test_dedupe_near_chain_not_transitive():
    df = pd.DataFrame([
        _listing("dotproperty", 2_000_000),
        _listing("hipflat", 2_025_000),
        _listing("ddproperty", 2_050_000),
    ])
    assert len(pdata.dedupe_near(df)) == 2


def test_clean_reports_near_dup_count(sample):
    df = sample.copy()
    df.attrs["dropped_near_dup"] = 3
    _, report = clean(df)
    assert report["dropped_near_dup"] == 3


def test_clean_report_omits_near_dup_when_not_recorded(sample):
    _, report = clean(sample.copy())
    assert "dropped_near_dup" not in report


def test_dedupe_near_nan_bedrooms_group():
    merged = pd.DataFrame([
        _listing("dotproperty", 2_000_000, bedrooms=np.nan),
        _listing("hipflat", 2_020_000, bedrooms=np.nan),
    ])
    assert len(pdata.dedupe_near(merged)) == 1
    # A NaN-bedroom row and a 1-bed row are different groups: both stay.
    apart = pd.DataFrame([
        _listing("dotproperty", 2_000_000, bedrooms=np.nan),
        _listing("hipflat", 2_020_000, bedrooms=1.0),
    ])
    assert len(pdata.dedupe_near(apart)) == 2


def test_dedupe_near_keeps_latest():
    df = pd.DataFrame([
        _listing("dotproperty", 2_000_000, posted="2026-11-01T00:00:00+00:00"),
        _listing("hipflat", 2_010_000, posted="2026-11-05T00:00:00+00:00"),
    ])
    out = pdata.dedupe_near(df)
    assert len(out) == 1
    assert out["source"].iloc[0] == "hipflat"


def test_dedupe_near_same_source_in_cluster():
    # Sorted by price: dotproperty 2.000M opens a cluster, hipflat 2.010M joins it (within
    # 1.5% and a new source). The second dotproperty at 2.020M is within tolerance of the
    # anchor but its source is already in the cluster, so it opens a new cluster.
    # Clusters: {dotproperty 2.000M, hipflat 2.010M} -> 1 row kept; {dotproperty 2.020M} -> 1 row.
    # Total: 2.
    df = pd.DataFrame([
        _listing("dotproperty", 2_000_000),
        _listing("hipflat", 2_010_000),
        _listing("dotproperty", 2_020_000),
    ])
    assert len(pdata.dedupe_near(df)) == 2


def test_dedupe_near_different_projects_kept():
    df = pd.DataFrame([
        _listing("dotproperty", 2_000_000, project_key="towerA"),
        _listing("hipflat", 2_000_000, project_key="towerB"),
    ])
    assert len(pdata.dedupe_near(df)) == 2
    # An unknown project does not block a merge.
    unknown = pd.DataFrame([
        _listing("dotproperty", 2_000_000, project_key=None),
        _listing("hipflat", 2_000_000, project_key="towerB"),
    ])
    assert len(pdata.dedupe_near(unknown)) == 1


def test_dedupe_near_leaves_unkeyed_rows_untouched():
    df = pd.DataFrame([
        _listing("dotproperty", 2_000_000, area=np.nan),
        _listing("hipflat", 2_000_000, area=np.nan),
        _listing("dotproperty", 2_000_000, ptype=np.nan),
        _listing("hipflat", 2_000_000, district=None),
    ])
    out = pdata.dedupe_near(df)
    assert len(out) == 4


def test_type_weight_power_default_zero():
    """The served model is trained without type weighting: per-type validation rejected
    power 0.3 and 0.5, so the winner is power 0, which makes type_weights return None."""
    import train_models
    assert train_models.TYPE_WEIGHT_POWER == 0.0


# --- ensemble weight pick (MdAPE option) and recency weights ----------------

def _old_inline_r2_pick(val_pred, y_val, min_weight=0.10):
    """Reference copy of the inline grid loop that main() ran before Task 3.
    Kept as the oracle: metric="R2" must reproduce it exactly."""
    from train_models import metrics
    best, best_r2 = None, -np.inf
    grid = np.arange(0, 1.01, 0.05)
    for wc in grid:
        for wl in grid:
            wx = 1 - wc - wl
            if wx < -1e-9:
                continue
            wx = max(wx, 0.0)
            blend = wc * val_pred["CatBoost"] + wl * val_pred["LightGBM"] + wx * val_pred["XGBoost"]
            r2 = metrics(y_val, blend)["R2"]
            if min(wc, wl, wx) < min_weight - 1e-9:
                continue
            if r2 > best_r2:
                best_r2, best = r2, (float(round(wc, 2)), float(round(wl, 2)), float(round(wx, 2)))
    return {"CatBoost": best[0], "LightGBM": best[1], "XGBoost": best[2]}


def test_pick_weights_r2_matches_old():
    from train_models import pick_weights
    rng = np.random.default_rng(7)
    y_val = rng.uniform(1e6, 9e6, 300)
    val_pred = {
        "CatBoost": y_val * rng.normal(1.0, 0.10, 300),
        "LightGBM": y_val * rng.normal(1.05, 0.15, 300),
        "XGBoost": y_val * rng.normal(0.95, 0.20, 300),
    }
    weights, _ = pick_weights(val_pred, y_val, metric="R2")
    assert weights == _old_inline_r2_pick(val_pred, y_val)


def test_pick_weights_mdape():
    from train_models import pick_weights
    rng = np.random.default_rng(3)
    y_val = rng.uniform(1e6, 9e6, 200)
    val_pred = {"CatBoost": y_val.copy(), "LightGBM": 1.3 * y_val, "XGBoost": 1.3 * y_val}
    weights, _ = pick_weights(val_pred, y_val, metric="MdAPE")
    assert weights["CatBoost"] == max(weights.values())
    assert weights["CatBoost"] == pytest.approx(0.80)
    assert all(w >= 0.10 - 1e-9 for w in weights.values())
    assert pick_weights(val_pred, y_val, metric="MdAPE") == (weights, _)


def test_recency_weights():
    from train_models import recency_weights
    snap = pd.Series(["2026-09-18"] * 3 + ["2026-12-12"])
    w = recency_weights(snap, 3.0)
    assert np.allclose(w, np.array([1, 1, 1, 3]) / 1.5)
    assert w.mean() == pytest.approx(1.0)
    assert recency_weights(snap, 1.0) is None
    assert recency_weights(pd.Series(["2026-09-18"] * 4), 3.0) is None


def test_snapshot_survives_training_frame(sample):
    out, _ = clean(sample.assign(snapshot=["2026-09-18"] * 4 + ["2026-12-12"] * 4))
    train, _ = split(out)
    frame = build_training_frame(train)
    assert "snapshot" in frame.columns
    # build_training_frame reorders rows by fold, so compare as a multiset of
    # (area, snapshot) pairs: each row must keep its own snapshot.
    assert sorted(zip(frame.area_sqm, frame.snapshot)) == sorted(zip(train.area_sqm, train.snapshot))


def test_load_raw_tags_each_folder_with_its_scrape_date(tmp_path, monkeypatch):
    """Default folder gets SCRAPE_DATE; an OPENPLOT_EXTRA_DATA folder gets its own date."""
    def write(directory, price):
        directory.mkdir(parents=True, exist_ok=True)
        pd.DataFrame([{
            "project_name": "P", "property_type": "คอนโด", "bedrooms": 1, "bathrooms": 1,
            "area_sqm": 40.0, "price_thb": price, "sub_district": "คลองเตย",
            "district": "คลองเตย", "province": "กรุงเทพมหานคร",
            "date_posted": "2026-11-01T00:00:00+00:00", "latitude": 13.7, "longitude": 100.5,
            "built_year": 2560, "transit_m": 300, "title": "t", "description": "d",
        }]).to_csv(directory / "baania_listings.csv", index=False)
    default, extra = tmp_path / "default", tmp_path / "extra"
    write(default, 3_000_000)
    write(extra, 3_100_000)
    monkeypatch.setattr(pdata, "DATA_DIR", default)
    monkeypatch.setattr(pdata, "SOURCES", ("baania",))
    monkeypatch.setattr(pdata, "EXTRA_DATA", ((extra, "2026-12-12"),))
    raw = pdata.load_raw()
    assert list(raw["snapshot"]) == [pdata.SCRAPE_DATE, "2026-12-12"]


@pytest.mark.parametrize("area", [0, None])
def test_land_without_an_area_uses_its_square_wa(tmp_path, monkeypatch, area):
    """Baania writes 0 as often as blank; both mean the plot is only given in wa."""
    row = {"project_name": "Project Alpha", "bedrooms": None, "bathrooms": None, "area_sqm": area,
           "land_sqwa": 100, "price_thb": 4_000_000, "sub_district": "คลองเตย",
           "district": "คลองเตย", "province": "กรุงเทพมหานคร",
           "date_posted": "2026-11-01T00:00:00+00:00", "latitude": 13.7, "longitude": 100.5,
           "built_year": None, "transit_m": None, "title": "t", "description": "d"}
    pd.DataFrame([{**row, "property_type": "ที่ดิน"}, {**row, "property_type": "บ้าน"}]
                 ).to_csv(tmp_path / "baania_listings.csv", index=False)
    monkeypatch.setattr(pdata, "DATA_DIR", tmp_path)
    monkeypatch.setattr(pdata, "SOURCES", ("baania",))
    monkeypatch.setattr(pdata, "EXTRA_DATA", ())
    areas = pdata.load_raw().set_index("collateral_type")["area_sqm"]
    assert areas["ที่ดิน"] == 400
    assert not areas["บ้านเดี่ยว"] > 0  # a plot size is not a floor area


# --- tuned params: per-model overrides and run settings ----------------------

def test_build_models_overrides():
    from train_models import build_models
    base = build_models()
    tuned = build_models(overrides={"LightGBM": {"num_leaves": 63}})
    assert tuned["LightGBM"].get_params()["num_leaves"] == 63
    assert tuned["LightGBM"].get_params()["learning_rate"] == base["LightGBM"].get_params()["learning_rate"]
    assert tuned["CatBoost"].get_params() == base["CatBoost"].get_params()
    assert tuned["XGBoost"].get_params() == base["XGBoost"].get_params()
    with pytest.raises(ValueError) as err:
        build_models(overrides={"LightGBM": {"bogus": 1}})
    assert "LightGBM" in str(err.value) and "bogus" in str(err.value)
    with pytest.raises(ValueError, match="Ridge"):
        build_models(overrides={"Ridge": {"alpha": 1.0}})


def test_build_models_accepts_catboost_tuned_keys():
    from train_models import build_models
    m = build_models(overrides={"CatBoost": {"random_strength": 1.5, "bagging_temperature": 0.3}})
    assert m["CatBoost"].get_params()["random_strength"] == 1.5


def test_run_settings_reads_params_file(tmp_path):
    from train_models import run_settings
    p = tmp_path / "params.json"
    p.write_text(json.dumps({"recent_weight": 2.0, "weight_metric": "MdAPE",
                             "overrides": {"LightGBM": {"num_leaves": 63}}}), encoding="utf-8")
    assert run_settings({"OPENPLOT_PARAMS": str(p)}) == {
        "recent_weight": 2.0, "weight_metric": "MdAPE", "overrides": {"LightGBM": {"num_leaves": 63}}}


def test_run_settings_defaults_without_env():
    from train_models import run_settings
    assert run_settings({}) == {"recent_weight": 1.0, "weight_metric": "R2", "overrides": {}}


def test_run_settings_explicit_env_wins_over_params_file(tmp_path):
    from train_models import run_settings
    p = tmp_path / "params.json"
    p.write_text(json.dumps({"recent_weight": 2.0, "weight_metric": "MdAPE"}), encoding="utf-8")
    env = {"OPENPLOT_PARAMS": str(p), "OPENPLOT_RECENT_WEIGHT": "1.5", "OPENPLOT_WEIGHT_METRIC": "R2"}
    s = run_settings(env)
    assert s["recent_weight"] == 1.5 and s["weight_metric"] == "R2"


@pytest.mark.parametrize("env", [
    {"OPENPLOT_WEIGHT_METRIC": "RMSE"},
    {"OPENPLOT_RECENT_WEIGHT": "0"},
    {"OPENPLOT_RECENT_WEIGHT": "-2"},
    {"OPENPLOT_RECENT_WEIGHT": "abc"},
])
def test_run_settings_rejects_bad_values(env):
    from train_models import run_settings
    with pytest.raises(ValueError):
        run_settings(env)


# --- progress reporting for the full training run ----------------------------

class _RecordingProgress:
    def __init__(self):
        self.events = []

    def start(self, step):
        self.events.append(("start", step))

    def done(self, note=""):
        self.events.append(("done", None))


def test_build_frames_reports_fit_and_val_test_steps():
    """build_frames must start and finish both STEPS entries it covers, in order,
    so main() reports every training step and train_watch sees the run finish."""
    import train_models
    from test_tune_experiment import _synthetic
    rec = _RecordingProgress()
    frames = train_models.build_frames(clean(_synthetic())[0], progress=rec)
    assert "test_views" in frames
    assert rec.events == [("start", "build fit frame"), ("done", None),
                          ("start", "build val/test views"), ("done", None)]


def test_train_watch_marks_a_full_run_done():
    """A log written by the real Progress class for every STEPS entry, in main()
    order, must parse as status "done" with all steps done."""
    import importlib.machinery
    import importlib.util
    import io
    import train_models
    from progress import Progress
    pytest.importorskip("tkinter")  # the venv Python may be built without Tk
    spec = importlib.util.spec_from_file_location("train_watch", HERE / "train_watch.pyw",
                                                  loader=importlib.machinery.SourceFileLoader("train_watch", str(HERE / "train_watch.pyw")))  # .pyw has no loader on Linux
    watch = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(watch)

    buf = io.StringIO()
    ticks = iter(range(10_000))
    prog = Progress(train_models.STEPS, stream=buf, clock=lambda: float(next(ticks)))
    for step in train_models.STEPS:
        prog.start(step)
        prog.done()
    state = watch.parse_log(buf.getvalue())
    assert state["total"] == len(train_models.STEPS) == 13
    assert state["status"] == "done"
    assert sorted(i for i, s in state["steps"].items() if s["status"] == "done") == list(range(1, 14))
    assert state["steps"][3]["name"] == "build val/test views"


def test_main_does_not_write_recent_weight_to_environ(monkeypatch, tmp_path):
    """main() passes the recency weight explicitly; it must not leave it in os.environ."""
    import train_models as tm
    monkeypatch.delenv("OPENPLOT_RECENT_WEIGHT", raising=False)
    monkeypatch.setattr(tm, "OUT", tmp_path)

    class _Stop(Exception):
        pass

    def _stop(*_a, **_k):
        raise _Stop

    monkeypatch.setattr(tm, "load_raw", _stop)
    try:
        with pytest.raises(_Stop):
            tm.main()
        assert "OPENPLOT_RECENT_WEIGHT" not in os.environ
    finally:
        os.environ.pop("OPENPLOT_RECENT_WEIGHT", None)


def test_malformed_extra_data_entry_names_entry_and_format():
    """An entry without '|' must fail at import with a message naming it and the format."""
    import subprocess
    import sys
    here = Path(__file__).parent
    env = dict(os.environ, OPENPLOT_EXTRA_DATA="Data/no_separator_here")
    proc = subprocess.run([sys.executable, "-c", "import prepare_data"],
                          cwd=str(here), env=env, capture_output=True, text=True, timeout=120)
    assert proc.returncode != 0
    msg = proc.stderr
    assert "Data/no_separator_here" in msg
    assert "<dir>|<YYYY-MM-DD>" in msg
