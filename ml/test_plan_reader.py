"""Floor-plan reader: parsing, clamping, error mapping and the job limits.

Never calls the network: urlopen is patched. Runs under pytest, or directly:
    python -X utf8 test_plan_reader.py
"""
from __future__ import annotations

import atexit
import base64
import contextlib
import copy
import http.client
import io
import json
import logging
import math
import shutil
import tempfile
import threading
import time
import urllib.error
from pathlib import Path
from unittest import mock

from PIL import Image

import pytest

import plan_dims as pd
import plan_ocr
import plan_reader as pr
from plan_reader import PlanError, PlanJobs, clean, decode_image, parse, read_plan
from plan_reader import apply_hints, hint_text, ocr_hints, parse_raw

def _png(w, h, mode="RGB") -> bytes:
    buf = io.BytesIO()
    Image.new(mode, (w, h)).save(buf, "PNG")
    return buf.getvalue()


PNG = _png(8, 8)  # a real, decodable image: undecodable bytes are rejected as bad_image
PAGE = _png(1200, 900)  # the page size the OCR fakes were drawn on
GOOD = {
    "floors": 1,
    "rooms": [
        {"name": "ห้องนั่งเล่น", "type": "living", "width_m": 5, "length_m": 5},
        {"name": "ห้องน้ำ", "type": "bathroom", "width_m": 2, "length_m": 3},
    ],
    "doors": 5, "windows": 5, "exterior_wall_m": 36, "interior_wall_m": 21,
}


def raises(code, fn, *args):
    try:
        fn(*args)
    except PlanError as e:
        assert e.code == code, f"expected {code}, got {e.code}"
        return
    raise AssertionError(f"expected PlanError({code})")


def sse(*chunks):
    lines = [f"data: {json.dumps(c)}\n\n" for c in chunks] + ["data: [DONE]\n\n"]
    resp = mock.MagicMock()
    resp.__enter__.return_value = io.BytesIO("".join(lines).encode())
    return resp


def reply(content):
    cut = max(1, len(content) // 3)
    pieces = [content[:cut], content[cut:2 * cut], content[2 * cut:]]
    chunks = [{"choices": [{"delta": {"reasoning_content": "thinking"}}]}]
    chunks += [{"choices": [{"delta": {"content": p}}]} for p in pieces if p]
    return sse(*chunks)


def test_parse_valid_and_wrapped_in_prose():
    assert parse(json.dumps(GOOD))["rooms"][1]["type"] == "bathroom"
    wrapped = "นี่คือผลลัพธ์:\n```json\n" + json.dumps(GOOD) + "\n```\nหวังว่าจะช่วยได้"
    assert parse(wrapped) == parse(json.dumps(GOOD))


def test_clean_clamps_everything():
    raw = {
        "floors": 9,
        "rooms": [{"name": "x" * 99, "type": "garage", "width_m": -4, "length_m": 1e9}] * 50,
        "doors": -3, "windows": 1e6, "exterior_wall_m": "abc", "interior_wall_m": float("nan"),
    }
    out = clean(raw)
    assert out["floors"] == 5
    assert len(out["rooms"]) == 30
    r = out["rooms"][0]
    assert (r["type"], r["width_m"], r["length_m"], len(r["name"])) == ("other", 0.5, 30, 40)
    assert (out["doors"], out["windows"]) == (0, 60)
    assert (out["exterior_wall_m"], out["interior_wall_m"]) == (0, 0)


def test_clean_scales_small_rooms_up_to_floor():
    raw = {"floor_sizes": [{"floor": 1, "width_m": 10, "length_m": 10}],
           "rooms": [{"floor": 1, "name": "a", "type": "other", "width_m": 3, "length_m": 3},
                     {"floor": 1, "name": "b", "type": "other", "width_m": 3, "length_m": 3}]}
    rooms = clean(raw)["rooms"]
    total = sum(r["width_m"] * r["length_m"] for r in rooms)
    assert abs(total - 85) < 0.5
    assert rooms[0]["width_m"] == rooms[1]["width_m"] and rooms[0]["length_m"] == rooms[1]["length_m"]


def test_clean_scaling_leaves_other_rooms_alone():
    sizes = [{"floor": 1, "width_m": 10, "length_m": 10}]
    # A floor already covered to 70% or more is unchanged.
    full = {"floor_sizes": sizes, "rooms": [
        {"floor": 1, "name": "a", "type": "other", "width_m": 9, "length_m": 9}]}
    assert clean(full)["rooms"][0]["width_m"] == 9
    # A room whose floor has no known area is unchanged.
    no_area = {"floor_sizes": sizes, "rooms": [
        {"floor": 2, "name": "a", "type": "other", "width_m": 3, "length_m": 3}]}
    assert clean(no_area)["rooms"][0]["width_m"] == 3
    # A room with no floor is unchanged.
    no_floor = {"floor_sizes": sizes, "rooms": [
        {"name": "a", "type": "other", "width_m": 3, "length_m": 3}]}
    assert clean(no_floor)["rooms"][0]["width_m"] == 3


def test_clean_ignores_bad_floor_sizes():
    rooms = [{"floor": 1, "name": "a", "type": "other", "width_m": 3, "length_m": 3}]
    for bad in ["x", [{"floor": "a"}], [{"floor": 1, "width_m": "x", "length_m": 3}], [None, 5]]:
        out = clean({"floor_sizes": bad, "rooms": rooms})
        assert out["rooms"][0]["width_m"] == 3


def test_clean_room_keys_are_schema_only():
    raw = {"floor_sizes": [{"floor": 1, "width_m": 10, "length_m": 10}],
           "rooms": [{"floor": 1, "name": "a", "type": "other", "width_m": 3, "length_m": 3}]}
    for r in clean(raw)["rooms"]:
        assert set(r) == {"name", "type", "width_m", "length_m"}


def test_unreadable_answers():
    raises("unreadable", parse, "ขออภัย อ่านแปลนไม่ได้")
    raises("unreadable", parse, "{not json}")
    raises("unreadable", parse, json.dumps({"rooms": []}))


def test_decode_image_checks_type_size_and_magic():
    ok = base64.b64encode(PNG).decode()
    assert decode_image(ok, "image/png") == PNG
    raises("bad_image", decode_image, ok, "application/pdf")
    raises("bad_image", decode_image, ok, "image/jpeg")  # PNG bytes labelled JPEG
    raises("bad_image", decode_image, "%%%", "image/png")
    big = base64.b64encode(PNG + b"\x00" * pr.MAX_IMAGE_BYTES).decode()
    raises("bad_image", decode_image, big, "image/png")


def test_read_plan_maps_errors():
    with mock.patch.dict("os.environ", {"TOKENME_API_KEY": ""}):
        raises("config", read_plan, PNG, "image/png")
    with mock.patch.dict("os.environ", {"TOKENME_API_KEY": "k"}):
        with mock.patch("urllib.request.urlopen", return_value=reply(json.dumps(GOOD))) as call:
            assert read_plan(PNG, "image/png")["doors"] == 5
            req = call.call_args[0][0]
            assert req.get_header("User-agent") == pr.USER_AGENT
            assert json.loads(req.data)["max_tokens"] == pr.MAX_TOKENS
            assert json.loads(req.data)["stream"] is True
            assert json.loads(req.data)["chat_template_kwargs"] == {"thinking": False}
        for status, code in [(403, "upstream"), (503, "upstream"), (402, "budget"), (429, "budget")]:
            err = urllib.error.HTTPError(pr.URL, status, "x", {}, io.BytesIO(b""))
            with mock.patch("urllib.request.urlopen", side_effect=err):
                raises(code, read_plan, PNG, "image/png")
        with mock.patch("urllib.request.urlopen", side_effect=TimeoutError()):
            raises("timeout", read_plan, PNG, "image/png")
        with mock.patch("urllib.request.urlopen", return_value=reply("garbage")):
            raises("unreadable", read_plan, PNG, "image/png")
        with mock.patch("urllib.request.urlopen", return_value=sse(
            {"choices": [{"delta": {"reasoning_content": "still thinking"}}]},
        )):
            raises("unreadable", read_plan, PNG, "image/png")


def test_read_plan_total_deadline():
    # -1 rather than 0: the check is "elapsed > TIMEOUT_S", so any elapsed time trips it.
    # The watchdog is stubbed out so this proves the in-loop check on its own.
    with mock.patch.dict("os.environ", {"TOKENME_API_KEY": "k"}):
        with mock.patch.object(pr, "TIMEOUT_S", -1), \
                mock.patch("threading.Timer"), \
                mock.patch("urllib.request.urlopen", return_value=reply(json.dumps(GOOD))):
            raises("timeout", read_plan, PNG, "image/png")


def _read_with(resp):
    with mock.patch.dict("os.environ", {"TOKENME_API_KEY": "k"}), \
            mock.patch("urllib.request.urlopen", return_value=resp):
        return read_plan(PNG, "image/png")


def stream(text):
    """Raw SSE bytes, for shapes sse() cannot produce."""
    resp = mock.MagicMock()
    resp.__enter__.return_value = io.BytesIO(text.encode())
    return resp


class _Stalled:
    """A response whose read blocks like recv() until its socket is shut down."""

    def __init__(self):
        self.woke = threading.Event()
        self.fp = mock.MagicMock()
        self.fp.raw._sock.shutdown.side_effect = lambda how: self.woke.set()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def __iter__(self):
        if not self.woke.wait(5):  # safety: the test must not hang
            raise AssertionError("watchdog never fired")
        raise OSError("socket shut down")


def test_watchdog_cuts_a_stalled_read():
    stalled = _Stalled()
    with mock.patch.dict("os.environ", {"TOKENME_API_KEY": "k"}), \
            mock.patch.object(pr, "TIMEOUT_S", 0.2), \
            mock.patch("urllib.request.urlopen", return_value=stalled):
        t0 = time.monotonic()
        raises("timeout", read_plan, PNG, "image/png")
        assert time.monotonic() - t0 < 2
    assert stalled.woke.is_set()


def test_error_event_in_stream():
    raises("upstream", _read_with, sse({"error": {"message": "boom", "code": 500}}))
    raises("budget", _read_with, sse({"error": {"message": "quota", "code": 429}}))
    raises("budget", _read_with, sse({"error": {"status": "402"}}))
    raises("upstream", _read_with, sse({"error": "plain string"}))


def test_incomplete_read_is_upstream():
    resp = mock.MagicMock()
    resp.__enter__.return_value.__iter__.side_effect = http.client.IncompleteRead(b"")
    raises("upstream", _read_with, resp)


def test_garbage_chunk_shapes_are_skipped():
    answer = json.dumps(GOOD)
    cut = len(answer) // 3
    good = [{"choices": [{"delta": {"content": p}}]}
            for p in (answer[:cut], answer[cut:2 * cut], answer[2 * cut:])]
    junk = ["x", 123, {"choices": ["x"]}, {"choices": [{"delta": {"content": 5}}]}]
    assert _read_with(sse(*junk, *good))["doors"] == 5


def test_keepalive_and_no_space_after_colon():
    chunk = {"choices": [{"delta": {"content": json.dumps(GOOD)}}]}
    text = ": keepalive\n\n" + "data:" + json.dumps(chunk) + "\n\n" + "data:[DONE]\n\n"
    assert _read_with(stream(text))["doors"] == 5


def test_thai_split_across_chunks():
    answer = json.dumps(GOOD, ensure_ascii=False)
    chunks = [{"choices": [{"delta": {"content": ch}}]} for ch in answer]
    assert _read_with(sse(*chunks))["rooms"][0]["name"] == "ห้องนั่งเล่น"


def wait(jobs, job_id):
    for _ in range(200):
        job = jobs.get(job_id)
        if job["status"] != "pending":
            return job
        time.sleep(0.01)
    raise AssertionError("job never finished")


def test_jobs_limit_per_ip_and_cache_is_free():
    calls = []

    def reader(image, mime):
        calls.append(image)
        return _ok_read()

    jobs = PlanJobs(reader=reader, cache_file=None)
    first = jobs.submit(b"img-0", "image/png", "1.1.1.1")
    assert wait(jobs, first["job_id"])["status"] == "done"
    # The same image again comes from the cache and does not count.
    for _ in range(10):
        assert jobs.submit(b"img-0", "image/png", "1.1.1.1")["status"] == "done"
    for i in range(1, pr.PER_IP_PER_DAY):
        wait(jobs, jobs.submit(f"img-{i}".encode(), "image/png", "1.1.1.1")["job_id"])
    raises("limit_ip", jobs.submit, b"img-new", "image/png", "1.1.1.1")
    # Another client still gets through.
    wait(jobs, jobs.submit(b"img-new", "image/png", "2.2.2.2")["job_id"])
    assert len(calls) == pr.PER_IP_PER_DAY + 1


def test_jobs_site_wide_cap_and_errors():
    jobs = PlanJobs(reader=lambda image, mime: (_ for _ in ()).throw(PlanError("budget")), cache_file=None)
    job = wait(jobs, jobs.submit(b"a", "image/png", "1.1.1.1")["job_id"])
    assert job == {"job_id": job["job_id"], "status": "error", "code": "budget"}
    with mock.patch.object(pr, "PER_DAY", 1):
        raises("limit_day", jobs.submit, b"b", "image/png", "3.3.3.3")
    assert jobs.get("nope") is None


def test_jobs_read_that_never_reached_the_ai_is_free():
    for code in ("config", "bad_image"):
        jobs = PlanJobs(reader=lambda image, mime, code=code: (_ for _ in ()).throw(PlanError(code)), cache_file=None)
        for i in range(pr.PER_IP_PER_DAY + 2):
            assert wait(jobs, jobs.submit(b"img-%d" % i, "image/png", "1.1.1.1")["job_id"])["code"] == code
        assert set(jobs._per_day.values()) == {0}


def test_jobs_failed_ai_call_still_counts():
    # The call may have been billed, so it stays under the caps.
    jobs = PlanJobs(reader=lambda image, mime: (_ for _ in ()).throw(PlanError("timeout")), cache_file=None)
    for i in range(pr.PER_IP_PER_DAY):
        wait(jobs, jobs.submit(b"img-%d" % i, "image/png", "1.1.1.1")["job_id"])
    raises("limit_ip", jobs.submit, b"img-new", "image/png", "1.1.1.1")


def test_jobs_daily_total_survives_restart():
    cache_file = _tmpdir() / "plan_reads.json"
    day = [1_800_000_000.0]
    make = lambda: PlanJobs(reader=_counting_reader([]), cache_file=cache_file, now=lambda: day[0])
    first = make()
    wait(first, first.submit(b"a", "image/png", "1.1.1.1")["job_id"])
    with mock.patch.object(pr, "PER_DAY", 1):
        raises("limit_day", make().submit, b"b", "image/png", "2.2.2.2")
        assert "1.1.1.1" not in "".join(f.read_text() for f in cache_file.parent.iterdir())
        day[0] += 86400  # a new day starts at zero
        assert make().submit(b"c", "image/png", "2.2.2.2")["job_id"]


def _ok_read():
    """A read that had OCR (sources.ocr == "ok"), so the cache keeps it."""
    return {**clean(GOOD), "sources": {"floor_sizes": "ai", "ocr_lines": 0, "floor_override": [], "ocr": "ok"}}


def _counting_reader(calls):
    def reader(image, mime):
        calls.append(image)
        return _ok_read()
    return reader


def _tmpdir() -> Path:
    """A temp dir removed when the run ends (pytest does not inject tmp_path into defaulted args)."""
    d = tempfile.mkdtemp()
    atexit.register(shutil.rmtree, d, True)
    return Path(d)


def test_jobs_cache_survives_restart(tmp_path=None):
    tmp_path = tmp_path or _tmpdir()
    cache_file = tmp_path / "plan_reads.json"
    calls = []
    first = PlanJobs(reader=_counting_reader(calls), cache_file=cache_file)
    done = wait(first, first.submit(b"plan", "image/png", "1.1.1.1")["job_id"])
    assert done["status"] == "done"
    # A new instance on the same file, as after an API restart.
    second = PlanJobs(reader=_counting_reader(calls), cache_file=cache_file)
    again = second.submit(b"plan", "image/png", "1.1.1.1")
    assert again["status"] == "done" and again["result"] == done["result"]
    assert len(calls) == 1


def test_jobs_cache_file_bad_or_old_is_ignored(tmp_path=None):
    tmp_path = tmp_path or _tmpdir()
    cache_file = tmp_path / "plan_reads.json"
    for text in ["{not json", json.dumps({"version": 999, "reads": [["abc", GOOD]]})]:
        cache_file.write_text(text, encoding="utf-8")
        calls = []
        jobs = PlanJobs(reader=_counting_reader(calls), cache_file=cache_file)
        assert jobs._cache == {}
        assert wait(jobs, jobs.submit(b"plan", "image/png", "1.1.1.1")["job_id"])["status"] == "done"
        assert len(calls) == 1


def test_jobs_cache_keeps_newest(tmp_path=None):
    tmp_path = tmp_path or _tmpdir()
    cache_file = tmp_path / "plan_reads.json"
    with mock.patch.object(pr, "CACHE_SIZE", 2):
        jobs = PlanJobs(reader=_counting_reader([]), cache_file=cache_file)
        for name in (b"img-0", b"img-1", b"img-2"):
            wait(jobs, jobs.submit(name, "image/png", "1.1.1.1")["job_id"])
        calls = []
        jobs = PlanJobs(reader=_counting_reader(calls), cache_file=cache_file)
        assert len(jobs._cache) == 2
        for name in (b"img-1", b"img-2"):
            assert jobs.submit(name, "image/png", "1.1.1.1")["status"] == "done"
        assert calls == []
        wait(jobs, jobs.submit(b"img-0", "image/png", "1.1.1.1")["job_id"])
        assert len(calls) == 1


# ---- OCR hints -------------------------------------------------------------

FIXTURES = Path(__file__).resolve().parent / "test_data" / "plans_fixture"


def line(text, conf=0.95):
    return {"text": text, "confidence": conf, "box": [[0, 0], [1, 0], [1, 1], [0, 1]]}


def hints_for(*sizes, lines=5):
    """Hints with the given (width, length) floor sizes, already in area order."""
    return {"floor_sizes": [{"width_m": w, "length_m": l, "confidence": 0.95} for w, l in sizes],
            "dims": [], "labels": [], "ocr_lines": lines}


def room(w, l, floor=None):
    r = {"name": "ห้อง", "type": "other", "width_m": w, "length_m": l}
    if floor is not None:
        r["floor"] = floor
    return r


def ai(floors=1, sizes=(), rooms=()):
    """A raw model answer with the given floor sizes given as (floor, width, length)."""
    return {"floors": floors, "doors": 0, "windows": 0, "exterior_wall_m": 0, "interior_wall_m": 0,
            "floor_sizes": [{"floor": f, "width_m": w, "length_m": l} for f, w, l in sizes],
            "rooms": list(rooms)}


def floor_total(raw, floor):
    """Area of the raw rooms on one floor, before clean()."""
    return sum(r["width_m"] * r["length_m"] for r in raw["rooms"] if r.get("floor") == floor)


def room_area(cleaned):
    return sum(r["width_m"] * r["length_m"] for r in cleaned["rooms"])


def sizes_of(raw):
    """(floor, width, length) for each floor_sizes entry, sorted by floor."""
    return sorted((s["floor"], s["width_m"], s["length_m"]) for s in raw["floor_sizes"])


# Rooms totalling 100 m2 with no floor value: within OCR_ROOM_RATIO of a 148.72 m2 floor.
IN_RANGE = dict(GOOD, rooms=[{"name": "ก", "type": "other", "width_m": 10, "length_m": 5},
                             {"name": "ข", "type": "other", "width_m": 10, "length_m": 5}])
_REAL_OCR_AVAILABLE = plan_ocr.available


@pytest.fixture(autouse=True)
def _no_ocr_model(monkeypatch):
    """The OCR model is off unless a test turns it back on, so no test loads it by accident."""
    monkeypatch.setattr(plan_ocr, "available", lambda: False)
    monkeypatch.delenv("PLAN_OCR_HINTS", raising=False)  # OCR is on by default; the model is stubbed unavailable here


def test_parse_raw_returns_the_unclean_dict():
    assert parse_raw(json.dumps(GOOD)) == GOOD
    assert parse(json.dumps(GOOD)) == clean(parse_raw(json.dumps(GOOD)))
    raises("unreadable", parse_raw, "ไม่มี json")


def test_ocr_hints_parses_dim_variants():
    hints = ocr_hints([line("14.30 x 10.40"), line("14,30x10,40"), line("14.30 × 10.40 ม.")])
    assert [(f["width_m"], f["length_m"]) for f in hints["floor_sizes"]] == [(14.3, 10.4)] * 3
    assert hints["ocr_lines"] == 3


def test_ocr_hints_floor_sizes_need_confidence_and_range():
    hints = ocr_hints([line("14.30 x 10.40", 0.89), line("2.00 x 10.00"),
                       line("61.00 x 10.00"), line("14.30 x 10.40", 0.90)])
    assert hints["floor_sizes"] == [{"width_m": 14.3, "length_m": 10.4, "confidence": 0.9}]
    assert {d["text"] for d in hints["dims"]} == {"14.30 x 10.40", "2.00 x 10.00", "61.00 x 10.00"}


def test_ocr_hints_sorts_by_area_and_ignores_noise():
    hints = ocr_hints([line("3.00 x 4.00"), line("14.30 x 10.40"), line("8.00 x 9.00"),
                       line("14.30 x"), line("abc")])
    assert [(f["width_m"], f["length_m"]) for f in hints["floor_sizes"]] == [(14.3, 10.4), (8.0, 9.0), (3.0, 4.0)]
    assert ocr_hints([]) == {"floor_sizes": [], "dims": [], "labels": [], "ocr_lines": 0}


def test_ocr_hints_labels_have_no_newlines_or_double_spaces():
    labels = ocr_hints([line("ห้องนอน\n  1", 0.9)])["labels"]
    assert labels[0]["text"] == "ห้องนอน 1"


def test_ocr_hints_labels_are_thai_at_0_8_and_capped_at_40():
    lines = [line("ห้องนอน 1", 0.8), line("ห้องน้ำ", 0.79), line("14.30 x 10.40 ม.", 0.99), line("12", 0.99)]
    lines += [line(f"ห้อง {i}", 0.95) for i in range(50)]
    labels = [x["text"] for x in ocr_hints(lines)["labels"]]
    assert labels[0] == "ห้องนอน 1"
    assert "ห้องน้ำ" not in labels and "12" not in labels
    assert len(labels) == 40


def test_hint_text_empty_without_hints():
    assert hint_text(ocr_hints([])) == ""
    assert hint_text({"floor_sizes": [], "dims": [], "labels": [], "ocr_lines": 3}) == ""


def test_hint_text_has_the_header_and_confidence_prefix():
    text = hint_text(ocr_hints([line("14.30 x 10.40", 0.97), line("ห้องนอน 1", 0.9)]))
    assert text.startswith("ข้อความที่อ่านได้จากแปลนด้วย OCR (ใช้ตัวเลขเหล่านี้ประกอบการอ่านแปลน)")
    assert "[0.97] 14.30 x 10.40" in text and "[0.90] ห้องนอน 1" in text


def test_hint_text_caps_dims_labels_and_length():
    dims = [line(f"{i % 10 + 3}.00 x 4.00", 0.5) for i in range(30)]
    labels = [line(f"ห้อง {i}", 0.95) for i in range(60)]
    text = hint_text(ocr_hints(dims + labels))
    assert text.count("[0.50]") == 15 and text.count("[0.95]") == 40
    long = [line("ห้องนอน" + "ก" * 150, 0.95) for _ in range(40)]
    text = hint_text(ocr_hints(long))
    assert len(text) <= 2000 and text.startswith("ข้อความที่อ่านได้")


def test_apply_hints_overrides_and_rescales_up():
    raw = ai(sizes=[(1, 14, 10)], rooms=[room(3, 3, 1), room(3, 3, 1)])  # 140 m2, ratio 1.06
    before = copy.deepcopy(raw)
    out, sources = apply_hints(raw, hints_for((14.3, 10.4)))
    assert raw == before  # input is not mutated
    assert sources == {"floor_sizes": "ocr", "ocr_lines": 5,
                       "floor_override": [{"floor": 1, "ai_area": 140.0, "ocr_area": 148.72,
                                           "basis": "floor_size"}]}
    assert sizes_of(out) == [(1, 14.3, 10.4)]
    assert floor_total(out, 1) == pytest.approx(148.72, rel=0.01)
    # clean() must not scale the overridden floor a second time.
    assert room_area(clean(out)) == pytest.approx(148.72, rel=0.01)


def test_floor_below_its_rooms_is_not_overridden_so_rescale_down_is_never_needed():
    # A floor must cover 95% of its rooms, so rooms can exceed the floor by at most ~5%.
    # That keeps every applied override a scale-up: rooms 90 m2, floor 72 m2 (ratio 0.8) does not qualify.
    raw = ai(sizes=[(1, 8.5, 9)], rooms=[room(9, 5, 1), room(9, 5, 1)])
    out, sources = apply_hints(raw, hints_for((8.0, 9.0)))
    assert out == raw
    assert sources["floor_sizes"] == "ai" and sources["floor_override"] == []


def test_apply_hints_leaves_rooms_alone_within_15_percent():
    raw = ai(sizes=[(1, 10, 10)], rooms=[room(10, 10, 1)])
    out, sources = apply_hints(raw, hints_for((11.0, 10.0)))
    assert sources["floor_sizes"] == "ocr"
    assert out["rooms"][0]["width_m"] == 10


def test_apply_hints_ignores_ratio_outside_0_8_to_1_25():
    raw = ai(sizes=[(1, 10, 10)], rooms=[room(3, 3, 1)])
    for size in [(12.6, 10.0), (7.9, 10.0)]:  # ratio 1.26 and 0.79
        out, sources = apply_hints(raw, hints_for(size))
        assert out == raw and sources["floor_sizes"] == "ai" and sources["floor_override"] == []
    # The bounds themselves are accepted.
    for size in [(12.5, 10.0), (8.0, 10.0)]:  # ratio 1.25 and 0.8
        _, sources = apply_hints(raw, hints_for(size))
        assert sources["floor_sizes"] == "ocr"


def test_ai_floor_40_percent_too_small_is_not_overridden():
    raw = ai(floors=1, sizes=[(1, 8.9, 10.0)], rooms=[room(3, 3, 1), room(3, 3, 1)])  # 89 m2, ratio 1.67
    out, sources = apply_hints(raw, hints_for((14.3, 10.4)))
    assert out == raw
    assert sources["floor_sizes"] == "ai" and sources["floor_override"] == []


def test_one_floor_ai_10_percent_too_small_is_overridden_and_rescaled():
    raw = ai(floors=1, sizes=[(1, 12.9, 10.4)], rooms=[room(3, 3, 1), room(3, 3, 1)])  # 134.16 m2
    out, sources = apply_hints(raw, hints_for((14.3, 10.4)))
    assert sources["floor_sizes"] == "ocr"
    assert sources["floor_override"] == [{"floor": 1, "ai_area": 134.16, "ocr_area": 148.72,
                                          "basis": "floor_size"}]
    assert floor_total(out, 1) == pytest.approx(148.72, rel=0.01)
    assert room_area(clean(out)) == pytest.approx(148.72, rel=0.01)


def test_each_ocr_size_is_used_once_by_smallest_relative_difference():
    # 105 is 4.5% from floor 2 (110) and 5% from floor 1 (100), so floor 2 takes it.
    # 60 is outside the band for floor 1, so floor 1 keeps its AI area.
    raw = ai(floors=2, sizes=[(1, 10, 10), (2, 11, 10)],
             rooms=[room(5, 5, 1), room(5, 5, 1), room(5, 5, 2), room(5, 5, 2)])
    out, sources = apply_hints(raw, hints_for((10.5, 10.0), (6.0, 10.0)))
    assert sources["floor_sizes"] == "ocr"
    assert sources["floor_override"] == [{"floor": 2, "ai_area": 110.0, "ocr_area": 105.0,
                                          "basis": "floor_size"}]
    assert floor_total(out, 1) == pytest.approx(50)


def test_repro_room_dim_cannot_replace_the_second_floor():
    # OCR also read a room, 7.66 x 12.66 (97.0 m2). Floor 2 must keep its 71.8 m2 AI area.
    raw = {"floors": 2,
           "floor_sizes": [{"floor": 1, "width_m": 10.04, "length_m": 12.66},
                           {"floor": 2, "width_m": 6.88, "length_m": 10.44}],
           "rooms": [{"floor": 1, "name": "a", "type": "other", "width_m": 10.04, "length_m": 12.66},
                     {"floor": 2, "name": "b", "type": "other", "width_m": 6.88, "length_m": 10.44}]}
    hints = {"floor_sizes": [{"width_m": w, "length_m": l, "confidence": 0.95}
                             for w, l in [(10.04, 12.66), (7.66, 12.66), (6.88, 10.44)]],
             "dims": [], "labels": [], "ocr_lines": 3}
    out, sources = apply_hints(raw, hints)
    assert floor_total(out, 2) == pytest.approx(71.83, rel=0.001)
    assert floor_total(out, 1) == pytest.approx(127.11, rel=0.001)
    # Both OCR sizes equal printed room dims, so they are room labels and never floor candidates.
    assert sources["floor_override"] == []
    assert sources["floor_sizes"] == "ai"


def test_apply_hints_matches_two_floors_by_area_rank():
    # Floor 2 is the bigger one, so the larger OCR size must go to floor 2, not floor 1.
    raw = ai(floors=2, sizes=[(1, 5, 10), (2, 14, 10)],  # 50 and 140 m2
             rooms=[room(2, 5, 1), room(2, 5, 1), room(4, 5, 2), room(4, 5, 2)])
    out, sources = apply_hints(raw, hints_for((14.3, 10.4), (6.0, 8.0)))
    assert sources["floor_sizes"] == "ocr"
    assert floor_total(out, 2) == pytest.approx(148.72, rel=0.01)
    assert floor_total(out, 1) == pytest.approx(48, rel=0.01)
    assert sizes_of(out) == [(1, 6.0, 8.0), (2, 14.3, 10.4)]


def test_apply_hints_without_ai_floor_sizes_uses_ocr_in_rank_order():
    raw = ai(floors=1, rooms=[room(10, 5), room(10, 5)])  # rooms without a floor value, 100 m2
    out, sources = apply_hints(raw, hints_for((14.3, 10.4)))
    assert sources["floor_sizes"] == "ocr"
    assert sizes_of(out) == [(1, 14.3, 10.4)]
    assert room_area(clean(out)) == pytest.approx(148.72, rel=0.01)


def test_apply_hints_without_ai_floor_sizes_needs_one_floor_and_one_size():
    hints = hints_for((14.3, 10.4), (6.0, 8.0))
    _, sources = apply_hints(ai(floors=1, rooms=[room(10, 5, 1), room(10, 5, 1)]), hints)
    assert sources["floor_sizes"] == "ai"  # two sizes, one floor reported
    raw = ai(floors=2, rooms=[room(10, 5, 1), room(10, 5, 1), room(4, 5, 2), room(4, 5, 2)])
    out, sources = apply_hints(raw, hints)
    assert sources["floor_sizes"] == "ai" and sources["floor_override"] == []
    assert out == raw


def test_two_floors_without_ai_floor_sizes_never_overrides():
    raw = ai(floors=2, rooms=[room(10, 5, 1), room(10, 5, 1), room(4, 5, 2), room(4, 5, 2)])
    for hints in (hints_for((14.3, 10.4), (6.0, 8.0)), hints_for((14.3, 10.4))):
        out, sources = apply_hints(raw, hints)
        assert out == raw
        assert sources["floor_sizes"] == "ai" and sources["floor_override"] == []


def test_without_ai_floor_sizes_the_override_only_scales_up():
    raw = ai(floors=1, rooms=[room(10, 5), room(10, 5)])  # 100 m2 of rooms
    _, sources = apply_hints(raw, hints_for((7.5, 10.0)))  # 75 m2: the AI undercounted less than this
    assert sources["floor_sizes"] == "ai"
    _, sources = apply_hints(raw, hints_for((9.0, 10.0)))  # 90 m2: would shrink a correct answer
    assert sources["floor_sizes"] == "ai"
    out, sources = apply_hints(raw, hints_for((11.0, 10.0)))  # 110 m2: scale up
    assert sources["floor_sizes"] == "ocr"
    assert sources["floor_override"][0]["basis"] == "rooms"


def test_apply_hints_room_sized_hint_cannot_stand_in_for_the_floor():
    raw = ai(floors=1, rooms=[room(10, 5), room(10, 5)])  # about 100 m2 of rooms
    out, sources = apply_hints(raw, hints_for((3.5, 4.2)))  # 14.7 m2, a room-sized label
    assert sources["floor_sizes"] == "ai"
    assert out == raw


def test_apply_hints_without_ai_floor_sizes_needs_the_largest_dim():
    raw = ai(floors=1, rooms=[room(10, 5), room(10, 5)])
    hints = hints_for((14.3, 10.4))
    hints["dims"] = [{"text": "16.00 x 12.00", "confidence": 0.5}]  # 192 m2 is bigger than the floor
    _, sources = apply_hints(raw, hints)
    assert sources["floor_sizes"] == "ai"


def test_clean_does_not_rescale_an_overridden_floor_that_hit_the_clamp():
    raw = ai(floors=1, sizes=[(1, 50, 40)], rooms=[room(1, 30, 1), room(1, 1, 1)])  # 31 m2 of rooms
    out, sources = apply_hints(raw, hints_for((50.0, 40.0)))  # 2000 m2, ratio 1.0 to the AI floor
    assert sources["floor_sizes"] == "ocr"
    cleaned = clean(out)["rooms"]
    assert all(0.5 <= r[side] <= 30 for r in cleaned for side in ("width_m", "length_m"))
    # The room sides are rescaled to sqrt(2000 / 31) = 8.03, then A's length hits the 30 m clamp.
    # clean() must not scale again: the clamped total (305 m2) is under 0.7 x 2000 and would trigger it.
    assert [(r["width_m"], r["length_m"]) for r in cleaned] == [(8.03, 30.0), (8.03, 8.03)]


def test_apply_hints_floorless_rooms_count_as_floor_1_only_for_one_floor_houses():
    raw = ai(floors=2, rooms=[room(3, 3)])  # no floor value, two-floor house
    out, _ = apply_hints(raw, hints_for((14.3, 10.4)))
    assert out["rooms"][0]["width_m"] == 3


def _read_ocr(ocr, answer=GOOD):
    with mock.patch.dict("os.environ", {"TOKENME_API_KEY": "k"}), \
            mock.patch("urllib.request.urlopen", return_value=reply(json.dumps(answer))) as call:
        result = read_plan(PAGE, "image/png", ocr=ocr)  # a real page the size of the fake OCR boxes
    return result, call


def _sent_prompt(call) -> str:
    return json.loads(call.call_args[0][0].data)["messages"][0]["content"][0]["text"]


def test_read_plan_with_raising_ocr_gives_the_ai_only_result():
    def boom(image):
        raise RuntimeError("engine broke")

    with mock.patch.object(pr.log, "warning") as warn:
        result, call = _read_ocr(boom)
    assert result["sources"] == {"floor_sizes": "ai", "ocr_lines": 0, "ocr": "error", "floor_override": []}
    assert {k: v for k, v in result.items() if k != "sources"} == clean(GOOD)
    assert _sent_prompt(call) == pr.PROMPT
    assert warn.call_count == 1


def test_read_plan_puts_the_hint_paragraph_in_the_request():
    lines = [line("14.30 x 10.40", 0.97), line("ห้องนอน 1", 0.95)]
    result, call = _read_ocr(lambda image: lines, IN_RANGE)
    text = _sent_prompt(call)
    assert text == pr.PROMPT + "\n\n" + hint_text(ocr_hints(lines))
    assert "[0.97] 14.30 x 10.40" in text and "ห้องนอน 1" in text
    assert result["sources"] == {"floor_sizes": "ocr", "ocr_lines": 2, "ocr": "ok",
                                 "floor_override": [{"floor": 1, "ai_area": 100.0, "ocr_area": 148.72,
                                                 "basis": "rooms"}], "dims": {"x_segments": [], "y_segments": [], "x_total": None, "y_total": None, "labels_kept": 1, "labels_dropped": 0}}


def test_read_plan_with_no_lines_sends_the_plain_prompt():
    result, call = _read_ocr(lambda image: [])
    assert _sent_prompt(call) == pr.PROMPT
    assert result["sources"] == {"floor_sizes": "ai", "ocr_lines": 0, "ocr": "ok", "floor_override": [],
                                 "dims": {"x_segments": [], "y_segments": [], "x_total": None, "y_total": None, "labels_kept": 0, "labels_dropped": 0}}


@pytest.fixture
def ocr_gate():
    """A release switch for a fake OCR that blocks. Teardown releases it and waits
    for any background OCR job, so no thread outlives the test."""
    gate = threading.Event()
    pr._ocr_future = None
    pr._ocr_timed_out = None
    yield gate
    gate.set()
    fut = pr._ocr_future
    if fut is not None:
        fut.result(timeout=5)
    pr._ocr_future = None
    pr._ocr_timed_out = None


def test_slow_ocr_times_out_and_the_ai_is_still_called(ocr_gate):
    def slow(image):
        ocr_gate.wait(timeout=5)
        return [line("14.30 x 10.40")]

    with mock.patch.object(pr, "OCR_BUDGET_S", 0.2):
        start = time.monotonic()
        result, call = _read_ocr(slow)
        elapsed = time.monotonic() - start
    assert elapsed < 1.5
    assert result["sources"] == {"floor_sizes": "ai", "ocr_lines": 0, "ocr": "timeout", "floor_override": []}
    assert _sent_prompt(call) == pr.PROMPT
    assert call.call_count == 1


def test_read_during_a_timed_out_ocr_pass_is_busy_and_does_not_wait(ocr_gate):
    def slow(image):
        ocr_gate.wait(timeout=5)
        return [line("14.30 x 10.40")]

    def must_not_run(image):
        raise AssertionError("OCR ran while a timed-out pass was still running")

    with mock.patch.object(pr, "OCR_BUDGET_S", 0.2):
        first, _ = _read_ocr(slow)
        start = time.monotonic()
        second, call = _read_ocr(must_not_run)
        elapsed = time.monotonic() - start
    assert first["sources"]["ocr"] == "timeout"
    assert second["sources"]["ocr"] == "busy"
    assert elapsed < 0.1
    assert _sent_prompt(call) == pr.PROMPT


def test_fast_ocr_is_ok_within_the_budget(ocr_gate):
    with mock.patch.object(pr, "OCR_BUDGET_S", 1.0):
        result, _ = _read_ocr(lambda image: [line("14.30 x 10.40")], IN_RANGE)
    assert result["sources"]["ocr"] == "ok"


def test_ocr_budget_is_six_seconds():
    assert pr.OCR_BUDGET_S == 6.0


@pytest.mark.parametrize("raw, expected", [
    (None, 6.0), ("", 6.0), ("   ", 6.0), ("25", 25.0), ("0.5", 0.5),
    ("abc", 6.0), ("0", 6.0), ("-3", 6.0), ("nan", 6.0), ("inf", 6.0),
])
def test_env_seconds_reads_a_positive_number_or_falls_back(monkeypatch, raw, expected):
    name = "PLAN_TEST_SECONDS"
    if raw is None:
        monkeypatch.delenv(name, raising=False)
    else:
        monkeypatch.setenv(name, raw)
    assert pr._env_seconds(name, 6.0) == expected


def test_env_seconds_warns_on_a_bad_value(monkeypatch, caplog):
    monkeypatch.setenv("PLAN_TEST_SECONDS", "abc")
    with caplog.at_level(logging.WARNING, logger="plan_reader"):
        pr._env_seconds("PLAN_TEST_SECONDS", 6.0)
    assert "PLAN_TEST_SECONDS" in caplog.text


def test_ocr_read_gets_budget_minus_one_second_as_its_timeout(monkeypatch):
    monkeypatch.setenv("PLAN_OCR_HINTS", "1")
    with mock.patch.object(pr, "OCR_BUDGET_S", 25.0), \
            mock.patch.object(plan_ocr, "available", return_value=True), \
            mock.patch.object(plan_ocr, "read_lines", return_value=[line("14.30 x 10.40")]) as read:
        _read_ocr(None, IN_RANGE)
    assert read.call_args.kwargs["timeout_s"] == 24.0


def test_read_plan_default_ocr_is_skipped_when_unavailable(monkeypatch):
    monkeypatch.setenv("PLAN_OCR_HINTS", "1")
    def must_not_run(image):
        raise AssertionError("OCR ran although it is unavailable")

    with mock.patch.object(plan_ocr, "available", return_value=False), \
            mock.patch.object(plan_ocr, "read_lines", side_effect=must_not_run):
        result, call = _read_ocr(None)
    assert result["sources"] == {"floor_sizes": "ai", "ocr_lines": 0, "ocr": "unavailable", "floor_override": []}
    assert _sent_prompt(call) == pr.PROMPT


def test_read_plan_default_ocr_uses_plan_ocr_when_available(monkeypatch):
    monkeypatch.setenv("PLAN_OCR_HINTS", "1")
    with mock.patch.object(plan_ocr, "available", return_value=True), \
            mock.patch.object(plan_ocr, "read_lines", return_value=[line("14.30 x 10.40")]) as read:
        result, _ = _read_ocr(None, IN_RANGE)
    read.assert_called_once_with(PAGE, max_side=3600, timeout_s=5.0)
    assert result["sources"] == {"floor_sizes": "ocr", "ocr_lines": 1, "ocr": "ok",
                                 "floor_override": [{"floor": 1, "ai_area": 100.0, "ocr_area": 148.72,
                                                 "basis": "rooms"}], "dims": {"x_segments": [], "y_segments": [], "x_total": None, "y_total": None, "labels_kept": 0, "labels_dropped": 0}}


def test_cache_version_is_7_for_the_ocr_flag():
    assert pr.CACHE_VERSION == 7


def test_end_to_end_real_ocr_fixes_a_floor_10_percent_too_small(monkeypatch):
    monkeypatch.setenv("PLAN_OCR_HINTS", "1")
    monkeypatch.setattr(plan_ocr, "available", _REAL_OCR_AVAILABLE)  # undo the autouse off switch
    if not _REAL_OCR_AVAILABLE():
        pytest.skip("OCR model or onnxruntime missing")
    # Ground truth comes from the committed plain_truth.json. The output has no
    # floor_sizes field, so the check uses the room total: the fake AI's rooms
    # cover the whole floor, so once the OCR size overrides the floor, the room
    # total should equal the true floor area.
    truth = json.loads((FIXTURES / "plain_truth.json").read_text(encoding="utf-8"))
    image = (FIXTURES / "plain.png").read_bytes()
    true_area = sum(f["width_m"] * f["length_m"] for f in truth["floor_sizes"])
    k = math.sqrt(0.9)  # AI area is 90% of the truth: 10% too small
    answer = {
        "floors": 1, "doors": 0, "windows": 0, "exterior_wall_m": 0, "interior_wall_m": 0,
        "floor_sizes": [{"floor": f["floor"], "width_m": f["width_m"] * k, "length_m": f["length_m"] * k}
                        for f in truth["floor_sizes"]],
        "rooms": [{"floor": r["floor"], "name": r["name"], "type": "other",
                   "width_m": r["width_m"] * k, "length_m": r["length_m"] * k} for r in truth["rooms"]],
    }
    with mock.patch.dict("os.environ", {"TOKENME_API_KEY": "k"}), \
            mock.patch("urllib.request.urlopen", return_value=reply(json.dumps(answer))):
        result = read_plan(image, "image/png")
    assert result["sources"]["ocr"] == "ok"
    assert result["sources"]["floor_sizes"] == "ocr"
    # The override is the true floor. Rooms 10% under it sit inside RESCALE_TOLERANCE, so they stay as the AI gave them.
    assert result["sources"]["floor_override"][0]["ocr_area"] == pytest.approx(true_area, rel=0.01)
    assert room_area(result) == pytest.approx(true_area, rel=pr.RESCALE_TOLERANCE)


def test_hint_text_no_longer_presents_candidates_as_floor_sizes():
    text = hint_text(ocr_hints([line("14.30 x 10.40", 0.97)]))
    assert "ขนาดชั้น:" not in text
    assert "ขนาด W x L ที่อ่านได้ชัด (อาจเป็นขนาดชั้นหรือขนาดห้อง): [0.97] 14.30 x 10.40." in text
    assert "ใช้ตัวเลขเหล่านี้ประกอบการอ่านแปลน" in text
    assert "เชื่อถือตัวเลขเหล่านี้" not in text


def test_end_to_end_two_floor_synthetic_plan_keeps_room_totals(monkeypatch):
    monkeypatch.setenv("PLAN_OCR_HINTS", "1")
    monkeypatch.setattr(plan_ocr, "available", _REAL_OCR_AVAILABLE)  # undo the autouse off switch
    if not _REAL_OCR_AVAILABLE():
        pytest.skip("OCR model or onnxruntime missing")
    import make_test_plans as mtp
    img, truth = mtp.make_plan(7, floors=2, vertical_dims=True, font_px=16, degrade=False)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    hints = ocr_hints(plan_ocr.read_lines(buf.getvalue()))
    raw = {"floors": 2, "doors": 0, "windows": 0, "exterior_wall_m": 0, "interior_wall_m": 0,
           "floor_sizes": [{"floor": f["floor"], "width_m": f["width_m"], "length_m": f["length_m"]}
                           for f in truth["floor_sizes"]],
           "rooms": [{"floor": r["floor"], "name": r["name"], "type": "other",
                      "width_m": r["width_m"], "length_m": r["length_m"]} for r in truth["rooms"]]}
    out, _ = apply_hints(raw, hints)
    cleaned = clean(out)
    for floor in (1, 2):
        assert floor_total(out, floor) == pytest.approx(floor_total(raw, floor), rel=0.01)
    assert room_area(cleaned) == pytest.approx(sum(floor_total(raw, f) for f in (1, 2)), rel=0.01)


def test_room_dim_is_not_a_floor_candidate_in_either_orientation():
    raw = ai(floors=1, sizes=[(1, 14, 10)], rooms=[room(10.4, 14.3, 1), room(3, 3, 1)])
    out, sources = apply_hints(raw, hints_for((14.3, 10.4)))  # 148.72 would be ratio 1.06 for the floor
    assert out == raw
    assert sources["floor_sizes"] == "ai" and sources["floor_override"] == []


def test_floor_candidate_smaller_than_its_rooms_does_not_qualify():
    raw = ai(floors=1, sizes=[(1, 10, 10)], rooms=[room(12, 5, 1), room(12, 5, 1)])  # 120 m2 of rooms
    out, sources = apply_hints(raw, hints_for((10.5, 10.0)))  # 105 m2: ratio 1.05, but under 0.95 x 120
    assert out == raw
    assert sources["floor_sizes"] == "ai" and sources["floor_override"] == []


def test_two_candidates_in_band_are_ambiguous_and_the_floor_is_skipped():
    raw = ai(floors=1, sizes=[(1, 14, 10)], rooms=[room(3, 3, 1), room(3, 3, 1)])
    out, sources = apply_hints(raw, hints_for((14.3, 10.4), (13.0, 11.5)))
    assert out == raw
    assert sources["floor_sizes"] == "ai"
    assert sources["floor_override"] == [{"floor": 1, "skipped": "ambiguous"}]


def test_17_percent_small_floor_with_a_parking_room_dim_is_not_made_worse():
    # Numbers from the synthetic plain plan: true floor 14.21 x 13.82 = 196.38, parking room
    # 11.25 x 13.82 = 155.47, AI floor 163.01 and its rooms 163.04. Both candidates qualify, so nothing is overridden.
    rooms = [room(2.70, 12.59, 1), room(10.25, 12.59, 1)]
    raw = ai(floors=1, sizes=[(1, 12.95, 12.59)], rooms=rooms)
    out, sources = apply_hints(raw, hints_for((14.21, 13.82), (11.25, 13.82)))
    assert out == raw
    assert sources["floor_override"] == [{"floor": 1, "skipped": "ambiguous"}]
    assert room_area(clean(out)) == pytest.approx(163.04, rel=0.001)


def test_overrides_and_skips_are_listed_by_floor():
    raw = ai(floors=2, sizes=[(1, 10, 10), (2, 14, 10)],
             rooms=[room(5, 5, 1), room(5, 5, 1), room(7, 10, 2), room(7, 10, 2)])
    out, sources = apply_hints(raw, hints_for((10.5, 10.0), (13.0, 11.5), (14.3, 10.4)))
    # Floor 1 (100): 105 qualifies alone. Floor 2 (140): 13.0 x 11.5 and 14.3 x 10.4 both qualify, so it is skipped.
    assert sources["floor_override"] == [
        {"floor": 1, "ai_area": 100.0, "ocr_area": 105.0, "basis": "floor_size"},
        {"floor": 2, "skipped": "ambiguous"}]


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for t in tests:
        t()
    print(f"{len(tests)} tests passed")


def test_rooms_basis_never_shrinks_a_correct_answer():
    # Rooms total 100 m2 and are correct. An OCR read of 8.5 x 10 = 85 m2 must not downscale them.
    raw = ai(floors=1, rooms=[room(10, 5), room(10, 5)])
    out, sources = apply_hints(raw, hints_for((8.5, 10.0)))
    assert out == raw
    assert sources["floor_sizes"] == "ai" and sources["floor_override"] == []
    assert room_area(clean(out)) == pytest.approx(100.0)


def test_candidates_within_2_percent_are_deduped_before_ambiguity():
    # Two equal floors and two reads of the same size: one deduped candidate, not an ambiguous pair.
    raw = ai(floors=2, sizes=[(1, 10, 10), (2, 10, 10)],
             rooms=[room(5, 5, 1), room(5, 5, 1), room(5, 5, 2), room(5, 5, 2)])
    hints = hints_for((10.2, 10.0), (10.2, 10.0))
    first = apply_hints(raw, hints)
    assert first == apply_hints(raw, hints)  # deterministic
    out, sources = first
    assert sources["floor_override"] == [{"floor": 1, "ai_area": 100.0, "ocr_area": 102.0, "basis": "floor_size"}]
    assert floor_total(out, 2) == pytest.approx(50)  # the unmatched floor keeps its AI rooms


def test_floors_over_one_with_a_floorless_room_skip_all_overrides():
    raw = ai(floors=2, sizes=[(1, 14, 10), (2, 6, 8)],
             rooms=[room(3, 3), room(5, 5, 2)])  # the first room has no floor
    out, sources = apply_hints(raw, hints_for((14.3, 10.4), (6.0, 8.0)))
    assert out == raw
    assert sources["floor_sizes"] == "ai"
    assert sources["floor_override"] == [{"skipped": "rooms_without_floor"}]


# ---- only a timed-out OCR job makes later reads skip OCR; overlap queues ----

def _wait_until(cond, limit=5.0):
    end = time.monotonic() + limit
    while not cond():
        assert time.monotonic() < end, "timed out waiting for the test condition"
        time.sleep(0.001)


@contextlib.contextmanager
def _urlopen_always_answers():
    """API key and a fresh streamed answer per call, visible from every thread."""
    with mock.patch.dict("os.environ", {"TOKENME_API_KEY": "k"}), \
            mock.patch("urllib.request.urlopen", side_effect=lambda *a, **k: reply(json.dumps(GOOD))) as call:
        yield call


def test_overlapping_fast_reads_both_get_ocr_and_both_call_the_ai(ocr_gate):
    first_started = threading.Event()

    def slow_first(image):
        first_started.set()
        ocr_gate.wait(timeout=5)
        return [line("14.30 x 10.40")]

    results = {}
    with mock.patch.object(pr, "OCR_BUDGET_S", 3.0), _urlopen_always_answers() as call:
        t1 = threading.Thread(target=lambda: results.__setitem__(
            "a", read_plan(_png(8, 8), "image/png", ocr=slow_first)))
        t1.start()
        assert first_started.wait(5)
        running = pr._ocr_future
        t2 = threading.Thread(target=lambda: results.__setitem__(
            "b", read_plan(_png(8, 9), "image/png", ocr=lambda image: [line("14.30 x 10.40")])))
        t2.start()
        _wait_until(lambda: pr._ocr_future is not running)  # second job is queued behind the first
        ocr_gate.set()
        t1.join(5)
        t2.join(5)
    assert results["a"]["sources"]["ocr"] == "ok"
    assert results["b"]["sources"]["ocr"] == "ok"
    assert call.call_count == 2


def test_read_after_timeout_is_busy_only_while_the_timed_out_job_runs(ocr_gate):
    def slow(image):
        ocr_gate.wait(timeout=5)
        return [line("14.30 x 10.40")]

    with mock.patch.object(pr, "OCR_BUDGET_S", 0.2):
        first, _ = _read_ocr(slow)
    assert first["sources"]["ocr"] == "timeout"
    with mock.patch.object(pr, "OCR_BUDGET_S", 0.2):
        busy, _ = _read_ocr(lambda image: raise_(AssertionError("OCR ran while busy")))
    assert busy["sources"]["ocr"] == "busy"
    ocr_gate.set()
    pr._ocr_future.result(timeout=5)
    with mock.patch.object(pr, "OCR_BUDGET_S", 1.0):
        again, _ = _read_ocr(lambda image: [line("14.30 x 10.40")], IN_RANGE)
    assert again["sources"]["ocr"] == "ok"


def raise_(exc):
    raise exc


def test_concurrent_reads_with_nothing_pending_submit_once_each(ocr_gate):
    class CountingPool:
        def __init__(self, real):
            self.real = real
            self.count = 0
            self.lock = threading.Lock()

        def submit(self, fn, *args, **kwargs):
            with self.lock:
                self.count += 1
            return self.real.submit(fn, *args, **kwargs)

    pool = CountingPool(pr._ocr_pool)
    barrier = threading.Barrier(2)
    seen, statuses = [], []

    def fake(image):
        seen.append(image)
        return [line("14.30 x 10.40")]

    def worker(image):
        barrier.wait(5)
        result = read_plan(image, "image/png", ocr=fake)
        statuses.append(result["sources"]["ocr"])

    with mock.patch.object(pr, "_ocr_pool", pool), mock.patch.object(pr, "OCR_BUDGET_S", 3.0), \
            _urlopen_always_answers() as call:
        threads = [threading.Thread(target=worker, args=(_png(8, 8),)),
                   threading.Thread(target=worker, args=(_png(8, 9),))]
        for t in threads:
            t.start()
        for t in threads:
            t.join(5)
    assert pool.count == 2
    assert sorted(seen) == sorted([_png(8, 8), _png(8, 9)])
    assert statuses == ["ok", "ok"]
    assert call.call_count == 2


# ---- PLAN_OCR_HINTS: OCR is on unless the flag is exactly "0" (or OCR is injected) ----

def test_ocr_enabled_unless_flag_is_exactly_0(monkeypatch):
    for value, expected in [(None, True), ("", True), ("1", True), ("true", True), ("0", False), (" 0 ", False)]:
        if value is None:
            monkeypatch.delenv("PLAN_OCR_HINTS", raising=False)
        else:
            monkeypatch.setenv("PLAN_OCR_HINTS", value)
        assert pr.ocr_enabled() is expected, value


def test_default_on_without_the_model_reads_with_the_ai_only(monkeypatch):
    monkeypatch.delenv("PLAN_OCR_HINTS", raising=False)  # the autouse fixture makes the model unavailable
    result, call = _read_ocr(None, IN_RANGE)
    assert result["sources"]["ocr"] == "unavailable"
    assert pr.HINT_HEADER not in _sent_prompt(call)


def test_flag_0_skips_ocr_entirely(monkeypatch):
    monkeypatch.setenv("PLAN_OCR_HINTS", "0")

    def must_not_run(*args, **kwargs):
        raise AssertionError("OCR ran with PLAN_OCR_HINTS=0")

    with mock.patch.object(plan_ocr, "available", return_value=True), \
            mock.patch.object(plan_ocr, "read_lines", side_effect=must_not_run), \
            mock.patch.object(pr, "_submit_ocr", side_effect=must_not_run):
        result, call = _read_ocr(None, IN_RANGE)
    assert result["sources"] == {"floor_sizes": "ai", "ocr_lines": 0, "ocr": "disabled", "floor_override": []}
    assert _sent_prompt(call) == pr.PROMPT
    assert pr.HINT_HEADER not in _sent_prompt(call)


def test_injected_ocr_runs_even_with_flag_off(monkeypatch):
    monkeypatch.delenv("PLAN_OCR_HINTS", raising=False)
    result, _ = _read_ocr(lambda image: [line("14.30 x 10.40")], IN_RANGE)
    assert result["sources"]["ocr"] == "ok"
    assert result["sources"]["floor_sizes"] == "ocr"


def test_cache_key_differs_between_ocr_on_and_off(monkeypatch):
    monkeypatch.setenv("PLAN_OCR_HINTS", "0")
    off = pr.plan_cache_key(PNG)
    monkeypatch.delenv("PLAN_OCR_HINTS", raising=False)
    on = pr.plan_cache_key(PNG)
    assert off != on
    assert pr.CACHE_VERSION == 7


def test_jobs_cache_does_not_serve_ocr_on_reads_when_off(monkeypatch, tmp_path):
    cache_file = tmp_path / "plan_reads.json"
    calls = []
    first = PlanJobs(reader=_counting_reader(calls), cache_file=cache_file)
    assert wait(first, first.submit(b"plan", "image/png", "1.1.1.1")["job_id"])["status"] == "done"
    monkeypatch.setenv("PLAN_OCR_HINTS", "0")
    second = PlanJobs(reader=_counting_reader(calls), cache_file=cache_file)
    submitted = second.submit(b"plan", "image/png", "1.1.1.1")
    assert wait(second, submitted["job_id"])["status"] == "done"
    assert len(calls) == 2  # a miss: the OCR-on entry is not reused


# --- dimension lines in the OCR path (plan_dims) ---

def boxed(text, cx, cy, w=40, h=20, conf=0.95):
    box = [[cx - w / 2, cy - h / 2], [cx + w / 2, cy - h / 2], [cx + w / 2, cy + h / 2], [cx - w / 2, cy + h / 2]]
    return {"text": text, "confidence": conf, "box": box}


def dim_plan():
    """Horizontal chain 1.50 4.00 4.00 1.50 at y=100, total 8.00 at y=60, vertical chain at x=50,
    title block on the right edge, and two Thai room labels inside the drawing."""
    return [
        boxed("1.50", 150, 100), boxed("4.00", 260, 100), boxed("4.00", 370, 100), boxed("1.50", 480, 100),
        boxed("8.00", 315, 60),
        boxed("1.10", 50, 300, w=20, h=60), boxed("4.30", 50, 380, w=20, h=60), boxed("4.00", 50, 460, w=20, h=60),
        boxed("สถาปนิก", 950, 500, w=100), boxed("A-04", 950, 550), boxed("2558", 950, 600), boxed("21", 950, 650),
        boxed("ห้องนอน 1", 300, 250, w=100), boxed("ห้องน้ำ", 400, 520, w=100, conf=0.9),
    ]


def test_read_plan_ocr_path_sends_the_dimension_paragraph():
    result, call = _read_ocr(lambda image: dim_plan(), IN_RANGE)
    text = _sent_prompt(call)
    assert text.startswith(pr.PROMPT + "\n\n")
    assert "เส้นบอกระยะแนวนอน" in text and "1.50 | 4.00 | 4.00 | 1.50" in text
    assert "1.10 | 4.30 | 4.00" in text
    assert pd.DIMS_INSTRUCTION in text
    assert "ห้องนอน 1" in text and "ห้องน้ำ" in text
    assert "สถาปนิก" not in text and "A-04" not in text
    assert pr.HINT_HEADER not in text


def test_read_plan_fills_sources_dims():
    result, _ = _read_ocr(lambda image: dim_plan(), IN_RANGE)
    assert result["sources"]["dims"] == {
        "x_segments": [1.5, 4.0, 4.0, 1.5], "y_segments": [1.1, 4.3, 4.0],
        "x_total": 8.0, "y_total": 9.4, "labels_kept": 2, "labels_dropped": 1}


def test_read_plan_with_two_dims_uses_the_dimension_paragraph():
    lines = [boxed("1.50", 150, 100), boxed("4.00", 260, 100), boxed("ห้องนอน 1", 300, 300)]
    result, call = _read_ocr(lambda image: lines, IN_RANGE)
    assert "1.50 | 4.00" in _sent_prompt(call)
    assert result["sources"]["dims"]["x_segments"] == [1.5, 4.0]


def test_read_plan_with_one_dim_keeps_the_ocr_hint_text():
    lines = [boxed("14.30 x 10.40", 300, 200, w=120, conf=0.97), boxed("1.50", 150, 100),
             boxed("ห้องนอน 1", 300, 300)]
    result, call = _read_ocr(lambda image: lines, IN_RANGE)
    text = _sent_prompt(call)
    expected_labels = [{"text": "ห้องนอน 1", "confidence": 0.95}]
    assert text == pr.PROMPT + "\n\n" + hint_text({**ocr_hints(lines), "labels": expected_labels})
    assert "เส้นบอกระยะ" not in text
    assert result["sources"]["dims"]["x_segments"] == [1.5]  # a lone number is a chain of one


def test_read_plan_drops_title_block_labels_from_the_prompt():
    lines = [boxed("1.50", 150, 100), boxed("4.00", 260, 100), boxed("4.00", 370, 100),
             boxed("ห้องนอน 1", 300, 130), boxed("สถาปนิก", 950, 700, w=100)]
    result, call = _read_ocr(lambda image: lines, IN_RANGE)
    text = _sent_prompt(call)
    assert "ห้องนอน 1" in text
    # Three numbers give a drawing area, and the title-block label on the right edge is outside it.
    assert "สถาปนิก" not in text
    assert result["sources"]["dims"]["labels_dropped"] == 1


def test_ocr_off_result_has_no_dims_source():
    with mock.patch.dict("os.environ", {"TOKENME_API_KEY": "k"}), \
            mock.patch("urllib.request.urlopen", return_value=reply(json.dumps(GOOD))) as call:
        result = read_plan(PNG, "image/png")
    assert _sent_prompt(call) == pr.PROMPT
    assert "dims" not in result["sources"]


def test_undecodable_bytes_with_a_png_header_are_bad_image():
    fake = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32).decode()
    raises("bad_image", decode_image, fake, "image/png")
    raises("bad_image", pr.ai_image, b"\x89PNG\r\n\x1a\n" + b"\x00" * 32, "image/png")


def test_image_over_40_megapixels_is_bad_image():
    big = base64.b64encode(_png(6400, 6500, "L")).decode()  # 41.6 MP, a few KB as PNG
    raises("bad_image", decode_image, big, "image/png")


def test_decompression_bomb_is_bad_image(monkeypatch):
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 1000)  # 100 x 100 is over twice this: PIL raises
    bomb = _png(100, 100)
    raises("bad_image", decode_image, base64.b64encode(bomb).decode(), "image/png")
    raises("bad_image", pr.ai_image, bomb, "image/png")


def test_corrupt_image_is_rejected_before_any_http_call():
    with mock.patch.dict("os.environ", {"TOKENME_API_KEY": "k"}), \
            mock.patch("urllib.request.urlopen", return_value=reply(json.dumps(GOOD))) as call:
        raises("bad_image", read_plan, b"not an image", "image/jpeg")
    assert call.call_count == 0


def test_fallback_read_is_not_cached(monkeypatch):
    monkeypatch.delenv("PLAN_OCR_HINTS", raising=False)  # OCR on, but the model is missing
    calls = []

    def reader(image, mime):
        calls.append(image)
        return {**clean(GOOD), "sources": {"floor_sizes": "ai", "ocr_lines": 0, "floor_override": [], "ocr": "unavailable"}}

    jobs = PlanJobs(reader=reader, cache_file=None)
    assert wait(jobs, jobs.submit(b"img", "image/png", "1.1.1.1")["job_id"])["status"] == "done"
    assert wait(jobs, jobs.submit(b"img", "image/png", "1.1.1.1")["job_id"])["status"] == "done"
    assert len(calls) == 2  # the second submit ran the reader again


def test_ok_ocr_read_is_cached(monkeypatch):
    monkeypatch.delenv("PLAN_OCR_HINTS", raising=False)
    calls = []

    def reader(image, mime):
        calls.append(image)
        return {**clean(GOOD), "sources": {"floor_sizes": "ai", "ocr_lines": 3, "floor_override": [], "ocr": "ok"}}

    jobs = PlanJobs(reader=reader, cache_file=None)
    wait(jobs, jobs.submit(b"img", "image/png", "1.1.1.1")["job_id"])
    assert jobs.submit(b"img", "image/png", "1.1.1.1")["status"] == "done"
    assert len(calls) == 1


def test_reads_are_cached_as_before_with_the_flag_at_0(monkeypatch):
    monkeypatch.setenv("PLAN_OCR_HINTS", "0")
    calls = []

    def reader(image, mime):
        calls.append(image)
        return {**clean(GOOD), "sources": {"floor_sizes": "ai", "ocr_lines": 0, "floor_override": [], "ocr": "disabled"}}

    jobs = PlanJobs(reader=reader, cache_file=None)
    wait(jobs, jobs.submit(b"img", "image/png", "1.1.1.1")["job_id"])
    assert jobs.submit(b"img", "image/png", "1.1.1.1")["status"] == "done"
    assert len(calls) == 1


def test_degenerate_crop_box_gives_no_crop(monkeypatch):
    for box in ([10.0, 10.0, 10.0, 50.0], [10.0, 10.0, 50.0, 10.0]):
        monkeypatch.setattr(pd, "floor_plan_bbox", lambda lines, w, h, box=box: box)
        assert pr._floor_plan_crop(_noisy_jpeg(400, 300), []) is None


def test_cache_version_is_7_for_the_fallback_fix():
    assert pr.CACHE_VERSION == 7  # drops OCR-fallback reads already stored under the :ocr key


def test_read_plan_survives_malformed_ocr_boxes():
    nan = float("nan")
    lines = [{"text": "1.50", "confidence": 0.95},
             {"text": "4.00", "confidence": 0.95, "box": []},
             {"text": "4.00", "confidence": 0.95, "box": [[nan, 0], [1, 0], [1, 1], [0, 1]]},
             boxed("1.50", 150, 100), boxed("ห้องนอน 1", 300, 130)]
    result, call = _read_ocr(lambda image: lines, IN_RANGE)
    assert result["sources"]["ocr"] == "ok"
    assert result["sources"]["dims"]["x_segments"] == [1.5]


def test_read_plan_with_no_usable_lines_still_reads():
    result, call = _read_ocr(lambda image: [{"text": "1.50", "confidence": 0.95}], IN_RANGE)
    assert result["sources"]["ocr"] == "ok"
    assert _sent_prompt(call) == pr.PROMPT


def test_a_failing_dims_hint_falls_back_to_the_plain_prompt():
    with mock.patch.object(pr, "ocr_paragraph", side_effect=ValueError("boom")), \
            mock.patch.object(pr.log, "warning") as warn:
        result, call = _read_ocr(lambda image: dim_plan(), IN_RANGE)
    assert _sent_prompt(call) == pr.PROMPT
    assert result["sources"]["ocr"] == "error"
    assert "dims" not in result["sources"]
    assert warn.call_count == 1


# --- Part A: full-resolution upload, AI copy at 1600 px ---------------------------------

def _jpeg(w, h, color=(120, 60, 30)):
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, "JPEG", quality=90)
    return buf.getvalue()


def test_ai_image_downscales_a_large_image_to_1600_long_edge():
    src = _jpeg(3200, 2000)
    out, mime = pr.ai_image(src, "image/jpeg")
    assert mime == "image/jpeg"
    with Image.open(io.BytesIO(out)) as im:
        assert im.format == "JPEG"
        assert im.size == (1600, 1000)
    assert len(out) < len(src)


def test_ai_image_passes_a_small_image_through_byte_identical():
    src = _jpeg(1200, 900)
    out, mime = pr.ai_image(src, "image/jpeg")
    assert out == src
    assert mime == "image/jpeg"


def test_ai_image_flattens_a_png_with_alpha_onto_white():
    img = Image.new("RGBA", (2000, 1000), (0, 0, 0, 0))  # fully transparent
    img.paste((0, 0, 0, 255), (900, 400, 1100, 600))     # an opaque black block in the middle
    buf = io.BytesIO()
    img.save(buf, "PNG")
    out, mime = pr.ai_image(buf.getvalue(), "image/png")
    assert mime == "image/jpeg"
    with Image.open(io.BytesIO(out)) as im:
        assert im.mode == "RGB" and max(im.size) == 1600
        r, g, b = im.getpixel((5, 5))
        assert min(r, g, b) >= 250  # transparent corner is white, not black
        cx, cy = im.size[0] // 2, im.size[1] // 2
        assert max(im.getpixel((cx, cy))) <= 20  # the opaque block stays dark


def test_ai_image_passes_undecodable_bytes_through_unchanged():
    out, mime = pr.ai_image(PNG, "image/png")
    assert out == PNG and mime == "image/png"


def test_plan_ocr_full_resolution_budget_and_cache_version_7():
    assert pr.CACHE_VERSION == 7
    assert pr.OCR_MAX_SIDE == 3600


# --- Part B: crop a multi-drawing page to its floor plan before the AI read --------------

def _noisy_jpeg(w, h):
    buf = io.BytesIO()
    Image.effect_noise((w, h), 60).convert("RGB").save(buf, "JPEG", quality=90)
    return buf.getvalue()


def _two_drawings_lines():
    """Fake OCR for a 3200 x 2000 page: a floor plan with two rooms at the left, a second
    drawing with no room labels at the right."""
    return [
        boxed("4.00", 400, 300), boxed("3.00", 520, 300), boxed("1.50", 640, 300),
        boxed("2.00", 220, 500, w=20, h=60), boxed("3.50", 220, 620, w=20, h=60),
        boxed("ห้องนอน 1", 500, 500, w=100), boxed("ห้องน้ำ", 700, 600, w=100),
        boxed("1.30", 2400, 300), boxed("7.00", 2500, 300),
        boxed("9.50", 2300, 700, w=20, h=60), boxed("8.20", 2300, 900, w=20, h=60),
    ]


def _sent_image_bytes(call) -> bytes:
    url = json.loads(call.call_args[0][0].data)["messages"][0]["content"][1]["image_url"]["url"]
    return base64.b64decode(url.split(",", 1)[1])


def _read_with_key(page, mime, ocr):
    with mock.patch.dict("os.environ", {"TOKENME_API_KEY": "k"}), \
            mock.patch("urllib.request.urlopen", return_value=reply(json.dumps(GOOD))) as call:
        result = read_plan(page, mime, ocr=ocr)
    return result, call


def test_multi_drawing_page_is_cropped_to_the_floor_plan_for_the_ai():
    page = _noisy_jpeg(3200, 2000)
    result, call = _read_with_key(page, "image/jpeg", lambda image: _two_drawings_lines())
    assert result["sources"]["crop"] == {"bbox": [18, 170, 852, 770], "reason": "multiple_drawings"}
    sent = _sent_image_bytes(call)
    assert len(sent) < len(page)
    with Image.open(io.BytesIO(sent)) as im:
        assert im.size == (834, 600)  # the crop, under the 1600 px AI edge so it passes through


def test_no_crop_for_a_single_drawing_page_and_the_ai_gets_the_full_upload():
    page = _noisy_jpeg(3200, 2000)
    result, call = _read_with_key(page, "image/jpeg", lambda image: dim_plan())
    assert "crop" not in result["sources"]
    assert _sent_image_bytes(call) == pr.ai_image(page, "image/jpeg")[0]


def test_no_crop_when_the_box_covers_85_percent_or_more_of_the_page():
    page = _noisy_jpeg(3200, 2000)
    with mock.patch.object(pd, "floor_plan_bbox", return_value=(0, 0, 3200, 1900)):
        result, call = _read_with_key(page, "image/jpeg", lambda image: _two_drawings_lines())
    assert "crop" not in result["sources"]
    assert _sent_image_bytes(call) == pr.ai_image(page, "image/jpeg")[0]


def test_crop_failure_gives_the_full_image_and_one_warning():
    page = _noisy_jpeg(3200, 2000)
    with mock.patch.object(pd, "floor_plan_bbox", side_effect=RuntimeError("boom")), \
            mock.patch.object(pr.log, "warning") as warn:
        result, call = _read_with_key(page, "image/jpeg", lambda image: _two_drawings_lines())
    assert "crop" not in result["sources"]
    assert result["sources"]["ocr"] == "ok"
    assert _sent_image_bytes(call) == pr.ai_image(page, "image/jpeg")[0]
    assert warn.call_count == 1


def test_ocr_off_sends_only_the_ai_copy_of_the_full_upload(monkeypatch):
    monkeypatch.setenv("PLAN_OCR_HINTS", "0")
    page = _noisy_jpeg(3200, 2000)
    result, call = _read_with_key(page, "image/jpeg", None)
    assert "crop" not in result["sources"]
    assert result["sources"]["ocr"] == "disabled"
    assert _sent_image_bytes(call) == pr.ai_image(page, "image/jpeg")[0]
