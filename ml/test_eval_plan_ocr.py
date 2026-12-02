"""Tests for the live AI-only vs AI+OCR comparison in eval_plan_ocr. No network:
read_plan is always a fake or monkeypatched to fail."""
import json

import pytest

import eval_plan_ocr as ev
import plan_reader
from plan_reader import PlanError


def _room(name, w, l):
    return {"name": name, "type": "room", "width_m": w, "length_m": l}


def test_area_error_is_relative_to_truth():
    assert ev.area_error(120.0, 100.0) == pytest.approx(0.2)
    assert ev.area_error(80.0, 100.0) == pytest.approx(0.2)


def test_area_error_is_none_when_truth_is_zero():
    assert ev.area_error(5.0, 0.0) is None


def test_match_rooms_is_greedy_and_one_to_one():
    truth = [_room("Kitchen", 3, 4), _room("Bath", 2, 2)]
    returned = [_room("Bath", 2, 2), _room("Kitchen", 3, 4)]
    assert ev.match_rooms(truth, returned) == [(0, 1), (1, 0)]


def test_match_rooms_never_reuses_a_returned_room():
    truth = [_room("Bed", 3, 3), _room("Bed", 3, 3)]
    returned = [_room("Bed", 3, 3)]
    assert ev.match_rooms(truth, returned) == [(0, 0)]


def test_room_errors_medians_matched_rooms_only():
    truth = [_room("Kitchen", 3, 4), _room("Bath", 2, 2), _room("Hall", 1, 5)]
    returned = [_room("Kitchen", 3, 3), _room("Bath", 2, 4)]  # Hall not returned
    out = ev.room_errors(truth, returned)
    # Kitchen: |9-12|/12 = 0.25, Bath: |8-4|/4 = 1.0, median of two = 0.625
    assert out["matched"] == 2
    assert out["median_err"] == pytest.approx(0.625)


def test_room_errors_without_matches_has_no_median():
    out = ev.room_errors([_room("Kitchen", 3, 4)], [_room("Bath", 2, 2)])
    assert out == {"matched": 0, "median_err": None, "errors": []}


def test_live_above_cap_is_rejected(capsys):
    with pytest.raises(SystemExit):
        ev.main(["--live", "3"])
    assert "must be between 0 and 2" in capsys.readouterr().err


def test_missing_key_exits_before_any_call(monkeypatch):
    monkeypatch.setattr(plan_reader, "load_env", lambda *a, **k: None)
    monkeypatch.delenv("TOKENME_API_KEY", raising=False)

    def boom(*args, **kwargs):
        raise AssertionError("read_plan must not be called without a key")

    monkeypatch.setattr(plan_reader, "read_plan", boom)
    with pytest.raises(SystemExit) as exc:
        ev.main(["--live", "1"])
    assert "TOKENME_API_KEY" in str(exc.value)


def test_run_live_makes_two_calls_per_plan_and_never_retries():
    calls = []

    def fake(image, mime, **kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            raise PlanError("upstream")
        return {"rooms": [], "sources": {"floor_sizes": "ai"}}

    pauses = []
    records = ev.run_live(1, read=fake, pause=pauses.append)
    assert len(calls) == 2
    assert "ocr" in calls[0] and calls[1] == {"ocr": ev.plan_ocr.read_lines}
    first, second = records[0]["runs"]
    assert (first["mode"], first["error"]) == ("ai", "upstream")
    assert (second["mode"], second["error"]) == ("ai+ocr", None)
    assert pauses == [ev.LIVE_SPACING_S]


def test_write_results_keeps_existing_keys(tmp_path):
    path = tmp_path / "eval.json"
    path.write_text(json.dumps({"n": 40, "variants": [1]}), encoding="utf-8")
    ev.write_results(path, {"live": [2]})
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "n": 40, "variants": [1], "live": [2]}


def test_name_hits_pair_strict_match_with_marks_ok():
    truth = {"rooms": [{"name": "ครัว"}, {"name": "โถง"}],
             "labels": [{"kind": "room_name", "room": 0, "marks_ok": False},
                        {"kind": "room_name", "room": 1, "marks_ok": True}]}
    assert ev.name_hits(truth, [{"text": "ครัว"}, {"text": "โถง"}]) == [(True, False), (True, True)]
    assert ev.name_hits(truth, [{"text": "โถง"}]) == [(False, False), (True, True)]


# ---- upload_sim_bytes: the frontend's upload transform ----

def _png_size(w, h, colour=(0, 0, 0)):
    from PIL import Image
    import io as _io

    buf = _io.BytesIO()
    Image.new("RGB", (w, h), colour).save(buf, format="PNG")
    return buf.getvalue()


def test_upload_sim_caps_long_edge_at_1600_and_outputs_jpeg():
    from PIL import Image
    import io as _io

    out = ev.upload_sim_bytes(_png_size(3000, 1000))
    img = Image.open(_io.BytesIO(out))
    assert img.format == "JPEG"
    assert max(img.size) == 1600
    assert img.size == (1600, 533) or img.size == (1600, 534)


def test_upload_sim_leaves_small_images_at_original_size():
    from PIL import Image
    import io as _io

    img = Image.open(_io.BytesIO(ev.upload_sim_bytes(_png_size(800, 600))))
    assert img.size == (800, 600)


def test_upload_sim_flattens_transparency_onto_white():
    from PIL import Image
    import io as _io

    buf = _io.BytesIO()
    Image.new("RGBA", (40, 40), (0, 0, 0, 0)).save(buf, format="PNG")
    img = Image.open(_io.BytesIO(ev.upload_sim_bytes(buf.getvalue()))).convert("RGB")
    r, g, b = img.getpixel((20, 20))
    assert min(r, g, b) > 240  # transparent black becomes white


# ---- --live-hard: no-room-dims plans, AI vs AI+OCR ----

def test_live_hard_above_cap_is_rejected(capsys):
    with pytest.raises(SystemExit):
        ev.main(["--live-hard", "6"])
    assert "must be between 0 and 5" in capsys.readouterr().err


def test_live_hard_missing_key_exits_before_any_call(monkeypatch, capsys):
    monkeypatch.setattr(plan_reader, "load_env", lambda *a, **k: None)
    monkeypatch.delenv("TOKENME_API_KEY", raising=False)

    def boom(*args, **kwargs):
        raise AssertionError("read_plan must not be called without a key")

    monkeypatch.setattr(plan_reader, "read_plan", boom)
    with pytest.raises(SystemExit) as exc:
        ev.main(["--live-hard", "2"])
    assert "TOKENME_API_KEY" in str(exc.value)
    assert "4 calls ~ $0.08" in capsys.readouterr().out


def test_hard_plan_mix_is_deterministic_and_alternates_floors():
    mix = ev.hard_plan_mix(5)
    assert [(p["seed"], p["floors"]) for p in mix] == [
        (2000, 1), (2001, 2), (2002, 1), (2003, 2), (2004, 1)]
    assert all(p["font_px"] == 18 and not p["vertical_dims"]
               and not p["degrade"] and not p["room_dims"] for p in mix)
    assert ev.hard_plan_mix(5) == mix


def test_live_hard_runs_the_mix_and_writes_under_live_hard(monkeypatch, tmp_path):
    monkeypatch.setattr(plan_reader, "load_env", lambda *a, **k: None)
    monkeypatch.setenv("TOKENME_API_KEY", "test-key")
    monkeypatch.setattr(ev.time, "sleep", lambda s: None)
    results = tmp_path / "plan_ocr_eval.json"
    monkeypatch.setattr(ev, "RESULTS_PATH", results)
    calls = []

    def fake(image, mime, **kwargs):
        calls.append(kwargs)
        return {"rooms": [], "sources": {"floor_sizes": "ai", "floor_override": None}}

    monkeypatch.setattr(plan_reader, "read_plan", fake)
    ev.main(["--live-hard", "2"])
    assert len(calls) == 4
    data = json.loads(results.read_text(encoding="utf-8"))
    assert [r["seed"] for r in data["live_hard"]["plans"]] == [2000, 2001]
    assert "live" not in data


def test_live_summary_means_area_and_medians_pooled_room_errors():
    truth = {"rooms": [_room("bedroom", 2, 3), _room("kitchen", 4, 1)]}  # areas 6 and 4

    def run(mode, area_err, rooms):
        metrics = None if area_err is None else {"area_err_pct": area_err}
        return {"mode": mode, "metrics": metrics, "error": None if metrics else "upstream",
                "raw": None if metrics is None else {"rooms": rooms}}

    records = [
        {"seed": 2000, "truth": truth, "runs": [
            run("ai", 20.0, [_room("bedroom", 2, 3), _room("kitchen", 4, 1.5)]),
            run("ai+ocr", 0.0, [_room("bedroom", 2, 3), _room("kitchen", 4, 1)])]},
        {"seed": 2001, "truth": truth, "runs": [
            run("ai", 6.0, [_room("bedroom", 2, 3.3), _room("kitchen", 4, 1)]),
            run("ai+ocr", None, None)]},
    ]
    summary = ev.live_summary(records)
    # AI: mean(20, 6) = 13.0. Pooled matched-room errors [0, 0.5, 0.1, 0]: median 0.05.
    assert summary["ai"]["mean_area_err_pct"] == pytest.approx(13.0)
    assert summary["ai"]["median_room_err_pct"] == pytest.approx(5.0)
    assert summary["ai"]["plans"] == 2 and summary["ai"]["matched_rooms"] == 4
    # AI+OCR: one plan that is exact, the other errored and is left out.
    assert summary["ai+ocr"]["mean_area_err_pct"] == pytest.approx(0.0)
    assert summary["ai+ocr"]["median_room_err_pct"] == pytest.approx(0.0)
    assert summary["ai+ocr"]["plans"] == 1


# ---- unexpected errors: paid results survive, and are written after each plan ----

def test_live_hard_keeps_paid_results_when_a_call_raises_unexpectedly(monkeypatch, tmp_path):
    monkeypatch.setattr(plan_reader, "load_env", lambda *a, **k: None)
    monkeypatch.setenv("TOKENME_API_KEY", "test-key")
    monkeypatch.setattr(ev.time, "sleep", lambda s: None)
    results = tmp_path / "plan_ocr_eval.json"
    monkeypatch.setattr(ev, "RESULTS_PATH", results)
    calls = []

    def fake(image, mime, **kwargs):
        calls.append(kwargs)
        if len(calls) == 2:
            raise RuntimeError("connection reset")
        return {"rooms": [], "sources": {"floor_sizes": "ai", "floor_override": None}}

    monkeypatch.setattr(plan_reader, "read_plan", fake)
    ev.main(["--live-hard", "2"])  # must complete, not propagate the RuntimeError
    assert len(calls) == 4  # never retried, and the second plan still ran
    data = json.loads(results.read_text(encoding="utf-8"))
    plans = data["live_hard"]["plans"]
    assert [r["seed"] for r in plans] == [2000, 2001]
    first_ai, first_ocr = plans[0]["runs"]
    assert first_ai["error"] is None and first_ai["raw"] is not None
    assert first_ocr["error"] == "exception: RuntimeError: connection reset"
    assert first_ocr["metrics"] is None
    assert plans[1]["runs"][0]["error"] is None


def test_run_live_plans_writes_after_each_plan_with_earlier_results(tmp_path):
    seen = []
    calls = []

    def read_then_fail(image, mime, **kwargs):
        calls.append(kwargs)
        if len(calls) == 3:
            raise RuntimeError("boom")
        return {"rooms": [], "sources": {}}

    def snapshot(records):
        seen.append(len(records))

    ev.run_live_plans(ev.hard_plan_mix(2), read=read_then_fail, pause=lambda s: None,
                      on_plan=snapshot)
    assert seen == [1, 2]  # one checkpoint after each plan, growing
