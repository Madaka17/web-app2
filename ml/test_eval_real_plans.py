"""Metrics, live-call gating and the offline path of eval_real_plans. Model-free: no network, no paid calls.

Run: cd ml && PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe -m pytest -q test_eval_real_plans.py
"""
from __future__ import annotations

import json
import re

import pytest

import eval_real_plans as ev
import plan_reader as pr
from plan_reader import PlanError


def rm(name, w, length, kind="indoor"):
    return {"name": name, "width_m": w, "length_m": length, "kind": kind}


# Truth: indoor 16 + 6 = 22 m2; outdoor 15 m2; total 37 m2.
TRUTH = [rm("ห้องนอน 1", 4, 4), rm("ห้องน้ำ", 2, 3), rm("ที่จอดรถ", 3, 5, "outdoor")]
# Returned: bedroom 18 m2 (+12.5%), bathroom exact, carport exact; total 39 m2.
RETURNED = [rm("ห้องนอน 1", 4, 4.5), rm("ห้องน้ำ", 2, 3), rm("ที่จอดรถ", 3, 5)]


def test_outdoor_keywords_mark_carport_porch_terrace_and_yard():
    for name in ("ที่จอดรถ", "เฉลียงหน้า", "ระเบียง", "ลานหน้าบ้าน", "ซักล้าง", "โรงจอดรถ"):
        assert ev.is_outdoor(name), name
    for name in ("ห้องนอน 1", "ห้องน้ำ", "ทางเดิน"):
        assert not ev.is_outdoor(name), name


def test_total_error_uses_all_truth_rooms():
    assert ev.total_error_pct(RETURNED, TRUTH) == pytest.approx(2 / 37 * 100)


def test_indoor_error_drops_outdoor_from_both_sides():
    assert ev.indoor_error_pct(RETURNED, TRUTH) == pytest.approx(2 / 22 * 100)


def test_room_errors_match_by_loose_name_and_score_each_room():
    errors = ev.room_errors(RETURNED, TRUTH)
    assert sorted(errors) == pytest.approx([0.0, 0.0, 12.5])


def test_room_errors_skip_truth_rooms_with_no_match():
    assert ev.room_errors([rm("ห้องนั่งเล่น", 5, 5)], TRUTH) == []


def test_summary_per_mode_and_run_to_run_spread():
    results = [
        {"plan": "a", "mode": "ai", "run": 1, "total_err": 10.0, "indoor_err": 4.0, "room_errors": [5.0]},
        {"plan": "a", "mode": "ai", "run": 2, "total_err": 14.0, "indoor_err": 6.0, "room_errors": [7.0]},
        {"plan": "b", "mode": "ai", "run": 1, "total_err": 2.0, "indoor_err": 1.0, "room_errors": [1.0, 3.0]},
        {"plan": "a", "mode": "ai+dims", "run": 1, "total_err": 6.0, "indoor_err": 2.0, "room_errors": [2.0]},
        {"plan": "b", "mode": "ai+dims", "run": 1, "error": "upstream"},
    ]
    s = ev.summarize(results)
    assert s["ai"]["mean_total_err"] == pytest.approx((10 + 14 + 2) / 3)
    assert s["ai"]["mean_indoor_err"] == pytest.approx((4 + 6 + 1) / 3)
    assert s["ai"]["median_room_err"] == pytest.approx(4.0)  # pooled 1, 3, 5, 7: median is (3 + 5) / 2
    assert s["ai"]["per_plan_mean_total_err"] == {"a": pytest.approx(12.0), "b": pytest.approx(2.0)}
    assert s["ai"]["run_spread_total_err"] == pytest.approx(4.0)  # |10 - 14| for plan a; plan b has one run
    assert s["ai+dims"]["mean_total_err"] == pytest.approx(6.0)     # the error row is not counted
    assert s["ai+dims"]["errors"] == 1


def test_budget_cap_is_sixteen_calls():
    ev.check_budget(plans=4, runs=2)  # 4 * 2 * 2 = 16: allowed
    with pytest.raises(SystemExit):
        ev.check_budget(plans=5, runs=2)  # 20 calls
    with pytest.raises(SystemExit):
        ev.check_budget(plans=1, runs=3)  # runs above 2 is refused outright


GOOD_ANSWER = {"rooms": [{"name": "ห้องนอน 1", "width_m": 4, "length_m": 4}], "floors": 1}


def _fake_reader(calls, fail_on=None):
    def reader(image, mime, *, ocr=None):
        calls.append(ocr)
        if fail_on is not None and len(calls) == fail_on:
            raise PlanError("upstream")
        return dict(GOOD_ANSWER)
    return reader


def test_live_refuses_to_call_without_a_key(monkeypatch, tmp_path):
    monkeypatch.delenv("TOKENME_API_KEY", raising=False)
    monkeypatch.setattr(pr, "load_env", lambda *a, **k: None)
    calls = []
    with pytest.raises(SystemExit):
        ev.run_live([("a", b"img")], {"a": TRUTH}, runs=1, out=tmp_path / "r.json", reader=_fake_reader(calls))
    assert calls == []


def test_live_makes_both_modes_per_run_and_writes_after_each_plan(monkeypatch, tmp_path):
    monkeypatch.setenv("TOKENME_API_KEY", "k")
    monkeypatch.setattr(pr, "load_env", lambda *a, **k: None)
    calls = []
    out = tmp_path / "r.json"
    results = ev.run_live([("a", b"img1"), ("b", b"img2")], {"a": TRUTH, "b": TRUTH}, runs=2, out=out,
                          reader=_fake_reader(calls), ocr=lambda b: [])
    assert len(calls) == 2 * 2 * 2
    assert len(results) == 8
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert len(saved["results"]) == 8 and "summary" in saved


def test_live_catches_a_failed_call_and_never_retries(monkeypatch, tmp_path):
    monkeypatch.setenv("TOKENME_API_KEY", "k")
    monkeypatch.setattr(pr, "load_env", lambda *a, **k: None)
    calls = []
    results = ev.run_live([("a", b"img")], {"a": TRUTH}, runs=1, out=tmp_path / "r.json",
                          reader=_fake_reader(calls, fail_on=1), ocr=lambda b: [])
    assert len(calls) == 2                       # the failed call is not retried
    assert results[0]["error"] == "upstream"
    assert results[1].get("error") is None


def test_offline_prints_segments_totals_and_labels_without_calling_a_model(capsys, tmp_path):
    def fake_ocr(image):
        from test_plan_dims import synthetic_plan  # the same synthetic plan as the unit tests
        return synthetic_plan()

    plan = tmp_path / "upload_x.jpg"
    plan.write_bytes(b"not really a jpeg")
    ev.run_offline([("x", plan)], ocr=fake_ocr)
    out = capsys.readouterr().out
    assert re.search(r"== x: 14 OCR lines, 8 dimension numbers, OCR [0-9]+.[0-9]+ s", out)
    assert "x (left to right): total 8.0  outer 11.0  segments 1.50 | 4.00 | 4.00 | 1.50" in out
    assert "chain 1 at 60.0: 8.00  (sum 8.00)" in out
    assert "labels kept 2, dropped 1" in out
    assert "hint: " in out
    assert re.search(r"OCR [0-9]+\.[0-9]+ s", out)
    assert "crop: none" in out  # the synthetic plan is one drawing


# --- --make-uploads: the same bytes the new browser sends -------------------------------

def _one_page_pdf(path, w_pt, h_pt):
    from PIL import Image, ImageDraw
    page = Image.new("RGB", (w_pt, h_pt), (255, 255, 255))
    ImageDraw.Draw(page).rectangle((w_pt // 4, h_pt // 4, w_pt // 2, h_pt // 2), outline=(0, 0, 0), width=4)
    page.save(path, "PDF", resolution=72.0)


def test_make_uploads_renders_at_scale_3_as_a_jpeg_under_3200(tmp_path):
    from PIL import Image
    _one_page_pdf(tmp_path / "small.pdf", 400, 600)
    out = ev.make_uploads(tmp_path, tmp_path / "out", pages={"small": 0})
    assert [p.name for p in out] == ["upload_small.jpg"]
    with Image.open(out[0]) as im:
        assert im.format == "JPEG"
        assert im.size == (1200, 1800)  # 3.0 x the 400 x 600 pt page, under the 3200 px edge


def test_make_uploads_caps_the_long_edge_at_3200_on_a_large_page(tmp_path):
    from PIL import Image
    _one_page_pdf(tmp_path / "big.pdf", 2000, 1500)
    (out,) = ev.make_uploads(tmp_path, tmp_path / "out", pages={"big": 0})
    with Image.open(out) as im:
        assert im.size == (3200, 2400)


def test_make_uploads_defaults_match_the_real_plan_pages():
    assert ev.MAKE_UPLOAD_PAGES == {"qry533": 10, "e72gbs": 10, "yeds9c": 10, "juad4t": 10}
