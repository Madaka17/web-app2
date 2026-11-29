"""Tests for make_test_plans. Everything except the OCR test is model-free; the
OCR test skips when onnxruntime or the downloaded OCR model is missing."""
import hashlib
import io
import json
from pathlib import Path

import pytest
from PIL import Image

import make_test_plans as mtp
from eval_plan_ocr import line_has_both

FIXTURES = Path(__file__).resolve().parent / "test_data" / "plans_fixture"
FIXTURE_NAMES = ["plain", "vertical", "two_floor"]


def _make(seed, **overrides):
    params = dict(floors=1, vertical_dims=False, font_px=22, degrade=False)
    params.update(overrides)
    return mtp.make_plan(seed, **params)


def _png_sha256(img):
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return hashlib.sha256(buf.getvalue()).hexdigest()


def _label_set(truth):
    return {(label["text"], label["kind"]) for label in truth["labels"]}


def test_same_seed_gives_same_truth_and_image_bytes():
    img_a, truth_a = _make(7, floors=2, vertical_dims=True, degrade=True)
    img_b, truth_b = _make(7, floors=2, vertical_dims=True, degrade=True)
    assert truth_a == truth_b
    assert _png_sha256(img_a) == _png_sha256(img_b)


def test_different_seeds_give_different_layouts():
    _, truth_a = _make(1)
    _, truth_b = _make(2)
    assert truth_a["floor_sizes"] != truth_b["floor_sizes"] or truth_a["rooms"] != truth_b["rooms"]


def test_one_floor_gives_one_floor_size_and_rooms_on_it():
    _, truth = _make(3, floors=1)
    assert [f["floor"] for f in truth["floor_sizes"]] == [1]
    assert {r["floor"] for r in truth["rooms"]} == {1}


def test_two_floors_gives_two_floor_sizes_and_rooms_on_both():
    _, truth = _make(3, floors=2)
    assert [f["floor"] for f in truth["floor_sizes"]] == [1, 2]
    assert {r["floor"] for r in truth["rooms"]} == {1, 2}


def test_two_floor_plans_have_a_heading_per_floor():
    _, truth = _make(6, floors=2)
    headings = [label["text"] for label in truth["labels"] if label["kind"] == "heading"]
    assert headings == ["แปลนชั้น 1", "แปลนชั้น 2"]


@pytest.mark.parametrize("seed", range(12))
@pytest.mark.parametrize("floors", [1, 2])
def test_floor_sizes_are_in_range(seed, floors):
    _, truth = _make(seed, floors=floors)
    for floor in truth["floor_sizes"]:
        assert 6.0 <= floor["width_m"] <= 16.0
        assert 6.0 <= floor["length_m"] <= 14.0


@pytest.mark.parametrize("seed", range(12))
@pytest.mark.parametrize("floors", [1, 2])
def test_rooms_are_at_least_two_metres_per_side_and_fit_their_floor(seed, floors):
    _, truth = _make(seed, floors=floors)
    for room in truth["rooms"]:
        assert room["width_m"] >= 2.0
        assert room["length_m"] >= 2.0
    for floor in truth["floor_sizes"]:
        rooms = [r for r in truth["rooms"] if r["floor"] == floor["floor"]]
        total = sum(r["width_m"] * r["length_m"] for r in rooms)
        assert total <= floor["width_m"] * floor["length_m"] + 1e-9


def test_truth_labels_include_each_room_name_and_dimension():
    _, truth = _make(5, floors=2)
    labels = _label_set(truth)
    for room in truth["rooms"]:
        assert (room["name"], "room_name") in labels
        assert (f'{room["width_m"]:.2f} x {room["length_m"]:.2f}', "room_dim") in labels
    for floor in truth["floor_sizes"]:
        assert (f'{floor["width_m"]:.2f} x {floor["length_m"]:.2f}', "floor_dim") in labels


def test_vertical_flag_is_set_on_room_dims_only_when_vertical_dims_on():
    _, truth_v = _make(4, vertical_dims=True)
    assert any(l["vertical"] for l in truth_v["labels"] if l["kind"] == "room_dim")
    assert all(not l["vertical"] for l in truth_v["labels"] if l["kind"] != "room_dim")
    _, truth_h = _make(4, vertical_dims=False)
    assert not any(l["vertical"] for l in truth_h["labels"])


def test_both_font_families_are_chosen_across_seeds():
    fonts = {_make(seed)[1]["font"] for seed in range(12)}
    families = {"tahoma" if f.lower().startswith("tahoma") else "leelawadee" for f in fonts}
    assert families == {"tahoma", "leelawadee"}


def test_degraded_plan_is_smaller_than_clean_plan():
    clean, _ = _make(9, floors=1)
    degraded, _ = _make(9, floors=1, degrade=True)
    assert degraded.size == (round(clean.width * 0.6), round(clean.height * 0.6))


@pytest.mark.parametrize("name", FIXTURE_NAMES)
def test_fixture_png_and_truth_load(name):
    img = Image.open(FIXTURES / f"{name}.png")
    img.load()
    assert img.mode == "RGB"
    truth = json.loads((FIXTURES / f"{name}_truth.json").read_text(encoding="utf-8"))
    assert truth["floor_sizes"]
    assert truth["labels"]


def test_two_floor_fixture_has_two_floors():
    truth = json.loads((FIXTURES / "two_floor_truth.json").read_text(encoding="utf-8"))
    assert len(truth["floor_sizes"]) == 2


def test_vertical_fixture_has_vertical_room_dims():
    truth = json.loads((FIXTURES / "vertical_truth.json").read_text(encoding="utf-8"))
    assert any(l["vertical"] for l in truth["labels"] if l["kind"] == "room_dim")


def test_ocr_finds_floor_dimension_on_plain_fixture():
    pytest.importorskip("onnxruntime")
    import plan_ocr

    if not plan_ocr.OCR_DIR.exists():
        pytest.skip("OCR model not downloaded (run fetch_ocr.py)")
    truth = json.loads((FIXTURES / "plain_truth.json").read_text(encoding="utf-8"))
    floor = truth["floor_sizes"][0]
    lines = plan_ocr.read_lines((FIXTURES / "plain.png").read_bytes())
    assert any(
        line_has_both(
            [line],
            f'{floor["width_m"]:.2f}',
            f'{floor["length_m"]:.2f}',
        )
        for line in lines
    )
