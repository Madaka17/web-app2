"""Tests for plan_ocr. Pure helpers are tested directly; the model-dependent
test is skipped when onnxruntime or the downloaded model is missing."""
import io
from pathlib import Path

import pytest

import plan_ocr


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
TAHOMA = "C:/Windows/Fonts/tahoma.ttf"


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
