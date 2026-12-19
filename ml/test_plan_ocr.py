"""Tests for plan_ocr. Pure helpers are tested directly; the model-dependent
test is skipped when onnxruntime or the downloaded model is missing."""
import io
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

import plan_ocr
from make_test_plans import FONT_DIR, FONT_FILES


class FakeEngine:
    """Stands in for LineOCR: returns a scripted reply per call, records shapes."""

    def __init__(self, replies, on_call=None):
        self.replies = list(replies)
        self.shapes = []
        self.on_call = on_call

    def read(self, src):
        self.shapes.append(src.shape)
        if self.on_call:
            self.on_call()
        return {"lines": self.replies[len(self.shapes) - 1]}


def _png(height, width):
    import cv2

    arr = np.full((height, width, 3), 255, np.uint8)
    return cv2.imencode(".png", arr)[1].tobytes()


def _line(text, box):
    return {"text": text, "confidence": 0.95, "box": box, "row": 0}


# ---- _unrotate_box: a point in the 90-degree clockwise copy maps back ----

def test_unrotate_box_identity_at_0_degrees():
    box = [[10, 20], [30, 20], [30, 40], [10, 40]]
    assert plan_ocr._unrotate_box(box, 0, 100, 50) == box


def test_unrotate_box_maps_90_clockwise_back_to_original():
    # Original image is 100 wide x 50 high. Clockwise rotation sends an
    # original point (x, y) to (h - y, x) = (50 - y, x) in the rotated copy.
    # The original point (10, 20) therefore lands at (30, 10).
    original = [[10, 20], [10, 20], [10, 20], [10, 20]]
    rotated = [[30, 10], [30, 10], [30, 10], [30, 10]]
    assert plan_ocr._unrotate_box(rotated, 90, 100, 50) == original


def test_unrotate_box_round_trips_a_90_degree_rotation():
    # Rotating a known box clockwise and mapping it back must recover it.
    w, h = 100, 50
    box = [[5, 7], [60, 7], [60, 30], [5, 30]]
    rotated = [[h - y, x] for x, y in box]
    back = plan_ocr._unrotate_box(rotated, 90, w, h)
    assert sorted(map(tuple, back)) == sorted(map(tuple, box))


# ---- _scale_box ----

def test_scale_box_multiplies_every_coordinate():
    box = [[10, 20], [30, 20], [30, 40], [10, 40]]
    assert plan_ocr._scale_box(box, 2.0) == [[20, 40], [60, 40], [60, 80], [20, 80]]


# ---- _dedup ----

def _line(text, box, conf=0.95):
    return {"text": text, "confidence": conf, "box": box}


def test_dedup_drops_identical_hit_from_other_rotation():
    box = [[10, 10], [50, 10], [50, 30], [10, 30]]
    lines = [_line("14.30 x 10.40", box), _line("14.30 x 10.40", box)]
    assert len(plan_ocr._dedup(lines)) == 1


def test_dedup_matches_text_ignoring_whitespace():
    a = [[10, 10], [50, 10], [50, 30], [10, 30]]
    b = [[12, 11], [52, 11], [52, 31], [12, 31]]  # centre moved by 2 px
    lines = [_line("14.30 x 10.40", a), _line("14.30x10.40", b)]
    assert len(plan_ocr._dedup(lines)) == 1


def test_dedup_keeps_same_text_far_apart():
    a = [[10, 10], [50, 10], [50, 30], [10, 30]]
    b = [[300, 300], [340, 300], [340, 320], [300, 320]]
    lines = [_line("ห้องนอน", a), _line("ห้องนอน", b)]
    assert len(plan_ocr._dedup(lines)) == 2


def test_dedup_keeps_different_text_in_same_place():
    box = [[10, 10], [50, 10], [50, 30], [10, 30]]
    lines = [_line("14.30 x 10.40", box), _line("10.40 x 14.30", box)]
    assert len(plan_ocr._dedup(lines)) == 2


# ---- available() ----

def test_available_false_when_model_dir_missing(monkeypatch, tmp_path):
    pytest.importorskip("onnxruntime")
    monkeypatch.setattr(plan_ocr, "OCR_DIR", tmp_path / "missing")
    assert plan_ocr.available() is False


def test_available_false_when_det_onnx_absent(monkeypatch, tmp_path):
    pytest.importorskip("onnxruntime")
    monkeypatch.setattr(plan_ocr, "OCR_DIR", tmp_path)
    assert plan_ocr.available() is False


def test_available_true_when_det_onnx_present(monkeypatch, tmp_path):
    pytest.importorskip("onnxruntime")
    (tmp_path / "det.onnx").write_bytes(b"not a real model")
    monkeypatch.setattr(plan_ocr, "OCR_DIR", tmp_path)
    assert plan_ocr.available() is True


# ---- model-dependent: rendered dimension text is read ----

MODEL_PRESENT = (Path(plan_ocr.__file__).resolve().parent / "models" / "ocr"
                 / "OpenThai2.1-OCR-Text" / "det.onnx").exists()
TAHOMA = str(FONT_DIR / FONT_FILES[0])  # Tahoma on Windows, IBM Plex Sans Thai Looped on Linux


def _render(text: str, rotate: bool = False) -> bytes:
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (800, 200), "white")
    draw = ImageDraw.Draw(img)
    draw.text((40, 60), text, fill="black", font=ImageFont.truetype(TAHOMA, 40))
    if rotate:
        # Text reads bottom-to-top. The 90-degree clockwise pass makes it upright.
        img = img.transpose(Image.Transpose.ROTATE_90)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


@pytest.mark.skipif(not MODEL_PRESENT, reason="OCR model not downloaded")
def test_reads_rendered_dimension_text():
    pytest.importorskip("onnxruntime")
    lines = plan_ocr.read_lines(_render("14.30 x 10.40"))
    texts = " ".join(line["text"] for line in lines)
    assert "14.30" in texts and "10.40" in texts


@pytest.mark.skipif(not MODEL_PRESENT, reason="OCR model not downloaded")
def test_reads_rotated_dimension_text_via_90_degree_pass():
    pytest.importorskip("onnxruntime")
    lines = plan_ocr.read_lines(_render("14.30 x 10.40", rotate=True))
    texts = " ".join(line["text"] for line in lines)
    assert "14.30" in texts and "10.40" in texts


# ---- read_lines with a fake engine (no model, no network) ----

def test_read_lines_scales_boxes_back_for_both_passes(monkeypatch):
    # 1000x400 image, max_side=400 -> scale 0.4, engine sees 400x160 (WxH).
    # Pass 0 reply "A" is in the 400x160 frame. Original = frame / 0.4.
    # Pass 90 reply "B" is in the clockwise-rotated copy (400 rows x 160 cols).
    # Rotated (x', y') = (160 - y, x) for a frame point (x, y).
    frame_a = [[100, 40], [200, 40], [200, 80], [100, 80]]
    frame_b = [[300, 50], [360, 50], [360, 120], [300, 120]]
    rotated_b = [[160 - y, x] for x, y in frame_b]
    fake = FakeEngine([
        [_line("A", frame_a)],
        [_line("B", rotated_b)],
    ])
    monkeypatch.setattr(plan_ocr, "_get_engine", lambda: fake)

    lines = plan_ocr.read_lines(_png(400, 1000), max_side=400)

    assert fake.shapes == [(160, 400, 3), (400, 160, 3)]
    by_text = {line["text"]: line["box"] for line in lines}
    np.testing.assert_allclose(by_text["A"], [[250, 100], [500, 100], [500, 200], [250, 200]])
    np.testing.assert_allclose(by_text["B"], [[750, 125], [900, 125], [900, 300], [750, 300]])
    assert plan_ocr.last_stats["scale"] == pytest.approx(0.4)


def test_read_lines_skips_90_pass_when_first_pass_exceeds_budget(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(plan_ocr, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    slow = FakeEngine(
        [[_line("A", [[1, 1], [9, 1], [9, 9], [1, 9]])], [_line("B", [[1, 1], [9, 1], [9, 9], [1, 9]])]],
        on_call=lambda: clock.__setitem__(0, clock[0] + 2.0),  # first pass takes 2 s
    )
    monkeypatch.setattr(plan_ocr, "_get_engine", lambda: slow)

    lines = plan_ocr.read_lines(_png(100, 100), timeout_s=1.0)

    assert len(slow.shapes) == 1
    assert [line["text"] for line in lines] == ["A"]
    assert plan_ocr.last_stats["passes"] == 1


def test_read_lines_runs_90_pass_when_within_budget(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(plan_ocr, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    fast = FakeEngine(
        [[_line("A", [[1, 1], [9, 1], [9, 9], [1, 9]])], [_line("B", [[1, 1], [9, 1], [9, 9], [1, 9]])]],
    )
    monkeypatch.setattr(plan_ocr, "_get_engine", lambda: fast)

    plan_ocr.read_lines(_png(100, 100), timeout_s=1.0, preproc="none")

    assert len(fast.shapes) == 2
    assert plan_ocr.last_stats["passes"] == 2


def test_engine_reads_are_serialised_behind_read_lock(monkeypatch):
    held = []
    fake = FakeEngine(
        [[_line("A", [[1, 1], [9, 1], [9, 9], [1, 9]])], [_line("B", [[1, 1], [9, 1], [9, 9], [1, 9]])]],
        on_call=lambda: held.append(plan_ocr._read_lock.locked()),
    )
    monkeypatch.setattr(plan_ocr, "_get_engine", lambda: fake)

    plan_ocr.read_lines(_png(100, 100), preproc="none")

    assert held == [True, True]


# ---- _median_box_height: vertical extent of each line box ----

def test_median_box_height_is_median_of_box_heights():
    lines = [
        _line("a", [[0, 0], [50, 0], [50, 10], [0, 10]]),   # 10
        _line("b", [[0, 20], [50, 20], [50, 50], [0, 50]]),  # 30
        _line("c", [[0, 60], [50, 60], [50, 80], [0, 80]]),  # 20
    ]
    assert plan_ocr._median_box_height(lines) == 20


def test_median_box_height_is_zero_without_lines():
    assert plan_ocr._median_box_height([]) == 0.0


# ---- _lines_to_original: boxes read from a 2x copy map back ----

def test_lines_to_original_maps_2x_boxes_back_to_original_pixels():
    box_2x = [[40, 60], [200, 60], [200, 100], [40, 100]]
    lines = [_line("14.30 x 10.40", box_2x)]
    mapped = plan_ocr._lines_to_original(lines, 2.0)
    assert mapped[0]["box"] == [[20, 30], [100, 30], [100, 50], [20, 50]]
    assert mapped[0]["text"] == "14.30 x 10.40"
    assert lines[0]["box"] == box_2x  # input untouched


# ---- _needs_upscale: small or missing text triggers the 2x pass ----

def test_needs_upscale_when_no_lines():
    assert plan_ocr._needs_upscale([]) is True


def test_needs_upscale_when_median_height_below_22():
    lines = [_line("a", [[0, 0], [50, 0], [50, 21], [0, 21]])]
    assert plan_ocr._needs_upscale(lines) is True


def test_no_upscale_when_median_height_reaches_22():
    lines = [_line("a", [[0, 0], [50, 0], [50, 22], [0, 22]])]
    assert plan_ocr._needs_upscale(lines) is False


# ---- preproc selection ----

def test_resolve_preproc_steps_for_each_option():
    assert plan_ocr._resolve_preproc("none") == (False, False)
    assert plan_ocr._resolve_preproc("upscale") == (False, True)
    assert plan_ocr._resolve_preproc("denoise") == (True, False)
    assert plan_ocr._resolve_preproc("both") == (True, True)


def test_resolve_preproc_rejects_unknown_option():
    with pytest.raises(ValueError):
        plan_ocr._resolve_preproc("sharpen-hard")


def test_preproc_name_reports_steps_actually_applied():
    assert plan_ocr._preproc_name(denoised=False, upscaled=False) == "none"
    assert plan_ocr._preproc_name(denoised=False, upscaled=True) == "upscale"
    assert plan_ocr._preproc_name(denoised=True, upscaled=False) == "denoise"
    assert plan_ocr._preproc_name(denoised=True, upscaled=True) == "both"


# ---- last_stats keys (engine faked, no model needed) ----

def test_last_stats_has_required_keys(monkeypatch):
    monkeypatch.setattr(plan_ocr, "_get_engine",
                        lambda: FakeEngine([[_line("14.30", [[0, 0], [40, 0], [40, 30], [0, 30]])]] * 2))
    plan_ocr.read_lines(_png(200, 300), rotations=(0, 90), preproc="none")
    stats = plan_ocr.last_stats
    for key in ("elapsed", "passes", "scale", "upscaled", "preproc"):
        assert key in stats
    assert stats["upscaled"] is False
    assert stats["preproc"] == "none"


def _degraded_small(text: str) -> bytes:
    """Small text, then JPEG q60 and a 0.6x downscale, as a degraded plan."""
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (560, 120), "white")
    draw = ImageDraw.Draw(img)
    draw.text((20, 30), text, fill="black", font=ImageFont.truetype(TAHOMA, 16))
    img = img.resize((round(560 * 0.6), round(120 * 0.6)), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=60)
    return buf.getvalue()


@pytest.mark.skipif(not MODEL_PRESENT, reason="OCR model not downloaded")
def test_default_preproc_finds_at_least_as_many_dims_as_none_on_degraded_small_text():
    pytest.importorskip("onnxruntime")
    data = _degraded_small("14.30 x 10.40")

    def dims_found(preproc):
        lines = plan_ocr.read_lines(data, preproc=preproc)
        return sum("14.30" in ln["text"] or "10.40" in ln["text"] for ln in lines)

    assert dims_found(plan_ocr.DEFAULT_PREPROC) >= dims_found("none")
