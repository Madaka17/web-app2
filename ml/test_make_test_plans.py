"""Tests for make_test_plans, plan_text and the eval matchers. Everything except
the OCR test is model-free; the OCR test skips when plan_ocr.available() is False."""
import hashlib
import io
import json
from pathlib import Path

import pytest
from PIL import Image

import make_test_plans as mtp
import plan_ocr
from eval_plan_ocr import line_has_both
from plan_text import loose_match, thai_loose

FIXTURES = Path(__file__).resolve().parent / "test_data" / "plans_fixture"
FIXTURE_NAMES = ["plain", "vertical", "two_floor"]
ROOM_KINDS = ("room_name", "room_dim")


def _make(seed, **overrides):
    params = dict(floors=1, vertical_dims=False, font_px=22, degrade=False)
    params.update(overrides)
    return mtp.make_plan(seed, **params)


def _png_sha256(img):
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return hashlib.sha256(buf.getvalue()).hexdigest()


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
        assert abs(total - floor["width_m"] * floor["length_m"]) <= 1e-6


@pytest.mark.parametrize("seed", range(12))
@pytest.mark.parametrize("vertical", [False, True])
def test_room_labels_sit_inside_their_room_unless_flagged(seed, vertical):
    _, truth = _make(seed, floors=2, vertical_dims=vertical)
    for label in truth["labels"]:
        if label["kind"] not in ROOM_KINDS:
            continue
        rx0, ry0, rx1, ry1 = truth["rooms"][label["room"]]["rect"]
        x0, y0, x1, y1 = label["bbox"]
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        # Rotated dims are offset to the right of the name by design, so only the
        # horizontal labels are required to be centred in their room.
        if label["kind"] == "room_name" or not label["vertical"]:
            assert rx0 <= cx <= rx1 and ry0 <= cy <= ry1
        if not label["collides"]:
            assert rx0 <= x0 and x1 <= rx1 and ry0 <= y0 and y1 <= ry1


def test_layout_collision_count_matches_labels_flagged():
    _, truth = _make(5, floors=2, vertical_dims=True, font_px=22)
    assert truth["layout_collisions"] == sum(1 for l in truth["labels"] if l["collides"])


def test_truth_labels_name_every_room_and_floor_with_exact_text():
    _, truth = _make(5, floors=2)
    texts = [(l["text"], l["kind"]) for l in truth["labels"]]
    for index, room in enumerate(truth["rooms"]):
        assert (room["name"], "room_name") in texts
        assert (f'{room["width_m"]:.2f} x {room["length_m"]:.2f}', "room_dim") in texts
        owned = {l["kind"] for l in truth["labels"] if l["room"] == index}
        assert owned == {"room_name", "room_dim"}
    for floor in truth["floor_sizes"]:
        assert (f'{floor["width_m"]:.2f} x {floor["length_m"]:.2f}', "floor_dim") in texts


def test_vertical_flag_is_set_on_all_room_dims_when_vertical_dims_on():
    _, truth_v = _make(4, vertical_dims=True)
    room_dims = [l for l in truth_v["labels"] if l["kind"] == "room_dim"]
    assert room_dims and all(l["vertical"] for l in room_dims)
    _, truth_h = _make(4, vertical_dims=False)
    assert not any(l["vertical"] for l in truth_h["labels"])


def test_both_font_families_are_chosen_across_seeds():
    fonts = {_make(seed)[1]["font"] for seed in range(12)}
    families = {"looped" if f.lower().startswith(("tahoma", "ibmplexsansthailooped")) else "loopless" for f in fonts}
    assert families == {"looped", "loopless"}


def test_font_pick_skips_missing_font_files(monkeypatch):
    real = mtp.FONT_FILES[0]  # tahoma.ttf on Windows, IBM Plex Sans Thai Looped on Linux
    monkeypatch.setattr(mtp, "FONT_FILES", ["does_not_exist.ttf", real])
    _, truth = _make(3)
    assert truth["font"] == real


def test_font_pick_raises_when_no_listed_font_exists(monkeypatch):
    monkeypatch.setattr(mtp, "FONT_FILES", ["nope_one.ttf", "nope_two.ttf"])
    with pytest.raises(RuntimeError):
        _make(3)


def test_degraded_plan_is_smaller_than_clean_plan():
    clean, _ = _make(9, floors=1)
    degraded, _ = _make(9, floors=1, degrade=True)
    assert degraded.size == (round(clean.width * 0.6), round(clean.height * 0.6))


def test_thai_loose_equates_pairs_with_dropped_combining_marks():
    assert thai_loose("ที่จอดรถ") == thai_loose("ทีจอดรถ")
    assert thai_loose("แปลนชั้น 1") == thai_loose("แปลนชัน 1")


def test_thai_loose_strips_whitespace_and_maps_thai_digits():
    assert thai_loose("ห้อง นอน") == thai_loose("ห้องนอน")
    assert thai_loose("ห้องนอน ๑") == thai_loose("ห้องนอน 1")


@pytest.mark.parametrize("name, read", [
    ("ที่จอดรถ", "ทีจอดรถ"),
    ("ห้องน้ำ", "ห้องน้า"),
    ("แปลนชั้น 1", "แปลนชัน 1"),
])
def test_loose_match_accepts_the_observed_ocr_misreads(name, read):
    assert loose_match(name, read)


def test_loose_match_rejects_a_different_room_number():
    assert not loose_match("ห้องนอน 1", "ห้องนอน 2")


def test_loose_match_accepts_substring_in_longer_line():
    assert loose_match("ครัว", "ห้องครัว 2.00")


def test_line_has_both_requires_first_number_first():
    assert line_has_both([{"text": "14.30 x 10.40"}], "14.30", "10.40")
    assert not line_has_both([{"text": "10.40 x 14.30"}], "14.30", "10.40")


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
    if not plan_ocr.available():
        pytest.skip("OCR model or onnxruntime missing (run fetch_ocr.py)")
    truth = json.loads((FIXTURES / "plain_truth.json").read_text(encoding="utf-8"))
    floor = truth["floor_sizes"][0]
    lines = plan_ocr.read_lines((FIXTURES / "plain.png").read_bytes())
    assert line_has_both(lines, f'{floor["width_m"]:.2f}', f'{floor["length_m"]:.2f}')


def test_marks_ok_follows_the_tone_mark_and_sara_am_rule_without_raqm(monkeypatch):
    monkeypatch.setattr(mtp, "_raqm_ok", lambda: False)
    assert mtp.marks_ok("ที่จอดรถ") is False  # tone mark U+0E48 is stacked
    assert mtp.marks_ok("ห้องนอน 1") is False
    assert mtp.marks_ok("ทำ") is False  # sara am U+0E33
    for name in ["ครัว", "ระเบียง", "บันได", "โถง"]:  # vowel marks only: BASIC draws them
        assert mtp.marks_ok(name) is True


def test_mark_free_room_names_are_in_the_generator():
    assert "บันได" in mtp.ROOM_NAMES and "โถง" in mtp.ROOM_NAMES


def test_marks_ok_is_true_for_every_name_when_raqm_is_present(monkeypatch):
    monkeypatch.setattr(mtp, "_raqm_ok", lambda: True)
    assert all(mtp.marks_ok(name) for name in mtp.ROOM_NAMES)


def test_room_name_labels_carry_marks_ok(monkeypatch):
    monkeypatch.setattr(mtp, "_raqm_ok", lambda: False)
    _, truth = _make(3, floors=2)
    names = [l for l in truth["labels"] if l["kind"] == "room_name"]
    assert names and all(isinstance(l["marks_ok"], bool) for l in names)
    for label in names:
        assert label["marks_ok"] == mtp.marks_ok(label["text"])


def test_generator_docstring_explains_the_raqm_limit():
    assert "raqm" in mtp.__doc__ and "marks_ok" in mtp.__doc__


# ---- room_dims: plans whose rooms carry no W x L label ----

def test_room_dims_false_draws_no_room_dim_labels():
    _, truth = _make(5, room_dims=False)
    kinds = {label["kind"] for label in truth["labels"]}
    assert "room_dim" not in kinds
    assert {"room_name", "floor_dim"} <= kinds


def test_room_dims_false_keeps_the_truth_geometry():
    _, with_dims = _make(5)
    _, without = _make(5, room_dims=False)
    assert without["rooms"] == with_dims["rooms"]
    assert without["floor_sizes"] == with_dims["floor_sizes"]


def test_room_dims_default_and_true_give_identical_images():
    img_default, truth_default = _make(5)
    img_true, truth_true = _make(5, room_dims=True)
    assert _png_sha256(img_default) == _png_sha256(img_true)
    assert truth_default == truth_true


def test_room_dims_false_changes_the_image():
    img_default, _ = _make(5)
    img_off, _ = _make(5, room_dims=False)
    assert _png_sha256(img_off) != _png_sha256(img_default)


# ---- label fitting: room labels fit inside their room, or are flagged ----

def _vertical_22_truths(seeds=range(40)):
    return [_make(seed, floors=1 + seed % 2, vertical_dims=True, font_px=22)[1] for seed in seeds]


def test_vertical_22_has_no_layout_collisions_over_40_seeds():
    truths = _vertical_22_truths()
    colliding = sum(1 for truth in truths if truth["layout_collisions"])
    assert colliding == 0, f"{colliding}/40 vertical font-22 plans still collide"


def test_unflagged_room_labels_sit_inside_their_room_over_40_seeds():
    for vertical in (False, True):
        for seed in range(40):
            _, truth = _make(seed, floors=1 + seed % 2, vertical_dims=vertical, font_px=22)
            for label in truth["labels"]:
                if label["room"] is None or label["collides"]:
                    continue
                rect = truth["rooms"][label["room"]]["rect"]
                assert mtp._inside(label["bbox"], rect), (vertical, seed, label["text"])


def test_room_label_font_steps_down_in_2_px_and_never_below_10():
    for truth in _vertical_22_truths():
        for label in truth["labels"]:
            if label["kind"] in ROOM_KINDS:
                assert 10 <= label["font_px"] <= 22
                assert (22 - label["font_px"]) % 2 == 0


def test_room_labels_record_whether_the_dim_is_rotated():
    _, truth = _make(4, vertical_dims=True, font_px=22)
    dims = [l for l in truth["labels"] if l["kind"] == "room_dim"]
    assert dims and all(isinstance(l["rotated"], bool) for l in dims)
    assert all(l["rotated"] for l in dims if l["vertical"] and not l["collides"])


FIXTURE_PARAMS = {
    "plain": dict(seed=1, floors=1, vertical_dims=False),
    "vertical": dict(seed=2, floors=1, vertical_dims=True),
    "two_floor": dict(seed=3, floors=2, vertical_dims=False),
}


@pytest.mark.parametrize("name", FIXTURE_NAMES)
def test_fixture_truth_is_what_the_generator_makes(name):
    if mtp.FONT_DIR != Path("C:/Windows/Fonts"):
        pytest.skip("fixtures were made with the Windows fonts")
    _, truth = _make(FIXTURE_PARAMS[name]["seed"], floors=FIXTURE_PARAMS[name]["floors"],
                     vertical_dims=FIXTURE_PARAMS[name]["vertical_dims"], font_px=22)
    committed = json.loads((FIXTURES / f"{name}_truth.json").read_text(encoding="utf-8"))
    assert committed == json.loads(json.dumps(truth, ensure_ascii=False))


@pytest.mark.parametrize("name", FIXTURE_NAMES)
def test_fixtures_have_no_layout_collisions(name):
    truth = json.loads((FIXTURES / f"{name}_truth.json").read_text(encoding="utf-8"))
    assert truth["layout_collisions"] == 0
