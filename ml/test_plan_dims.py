"""Dimension-line reading and drawing-area filtering for plan OCR hints. Model-free.

Run: cd ml && PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe -m pytest -q test_plan_dims.py
"""
from __future__ import annotations

import pytest

import plan_dims as pd


def box(cx, cy, w, h):
    return [[cx - w / 2, cy - h / 2], [cx + w / 2, cy - h / 2],
            [cx + w / 2, cy + h / 2], [cx - w / 2, cy + h / 2]]


def ln(text, cx, cy, w=40, h=20, conf=0.95):
    return {"text": text, "confidence": conf, "box": box(cx, cy, w, h)}


W, H = 1000, 800


def synthetic_plan():
    """A plan with a horizontal chain, an outer total, a vertical chain, title block and rooms."""
    return [
        # horizontal chain above the plan, row y=100
        ln("1.50", 150, 100), ln("4.00", 260, 100), ln("4.00", 370, 100), ln("1.50", 480, 100),
        # outer total on its own row, y=60
        ln("8.00", 315, 60),
        # vertical chain at the left, tall narrow boxes at x=50
        ln("1.10", 50, 300, w=20, h=60), ln("4.30", 50, 380, w=20, h=60), ln("4.00", 50, 460, w=20, h=60),
        # title block on the right edge: no d.dd numbers, Thai office names
        ln("สถาปนิก", 950, 500, w=100), ln("A-04", 950, 550), ln("2558", 950, 600), ln("21", 950, 650),
        # Thai room labels inside the drawing area
        ln("ห้องนอน 1", 300, 250, w=100), ln("ห้องน้ำ", 400, 520, w=100, conf=0.9),
    ]


def test_dimension_numbers_parses_dimension_shaped_text_only():
    lines = [
        ln("1.50", 0, 0),
        ln("1,50", 0, 0),          # comma decimal
        ln("1.50 ม.", 0, 0),       # trailing unit
        ln("1.50m", 0, 0),
        ln("๔.๐๐", 0, 0),          # Thai digits
        ln("A-04", 0, 0),
        ln("2558", 0, 0),
        ln("21", 0, 0),
        ln("0.20", 0, 0),          # below 0.30 m
        ln("45.00", 0, 0),         # above 40 m
        ln("3.00", 0, 0, conf=0.5),  # low confidence
    ]
    values = sorted(d.value for d in pd.dimension_numbers(lines))
    assert values == [1.5, 1.5, 1.5, 1.5, 4.0]


def test_dimension_numbers_range_bounds_are_inclusive():
    values = sorted(d.value for d in pd.dimension_numbers([ln("0.30", 0, 0), ln("40.00", 0, 0)]))
    assert values == [0.3, 40.0]


def test_dimension_numbers_marks_tall_boxes_vertical():
    dims = pd.dimension_numbers([ln("4.30", 50, 380, w=20, h=60), ln("4.00", 260, 100)])
    by_value = {d.value: d for d in dims}
    assert by_value[4.3].vertical is True
    assert by_value[4.0].vertical is False
    assert by_value[4.0].cx == 260 and by_value[4.0].cy == 100
    assert by_value[4.0].w == 40 and by_value[4.0].h == 20


def test_drawing_area_is_padded_dim_bbox_clipped_to_image():
    lines = synthetic_plan()
    dims = pd.dimension_numbers(lines)
    x0, y0, x1, y1 = pd.drawing_area(lines, dims, W, H)
    # dim bbox: x 40..500, y 50..490; pad 8% of 1000 = 80 in x, 8% of 800 = 64 in y
    assert (x0, y0) == (0, 0)  # 40 - 80 clipped to 0; 50 - 64 clipped to 0
    assert x1 == 580 and y1 == 490 + 64
    assert x1 <= W and y1 <= H


def test_drawing_area_with_fewer_than_three_dims_is_the_whole_image():
    lines = [ln("1.50", 150, 100), ln("4.00", 260, 100)]
    assert pd.drawing_area(lines, pd.dimension_numbers(lines), W, H) == (0, 0, W, H)


def test_chains_group_rows_and_columns_in_order():
    dims = pd.dimension_numbers(synthetic_plan())
    chains = pd.chains(dims)
    assert [c.values for c in chains["x"]] == [[8.0], [1.5, 4.0, 4.0, 1.5]]  # top row first
    assert [c.values for c in chains["y"]] == [[1.1, 4.3, 4.0]]              # top to bottom
    assert chains["x"][1].position == 100   # cy of the row
    assert chains["y"][0].position == 50    # cx of the column


def test_chain_positions_and_spans():
    chains = pd.chains(pd.dimension_numbers(synthetic_plan()))
    main = chains["x"][1]
    assert main.position == 100                    # cy of the row
    assert main.span_px == (130, 500)              # left edge of first to right edge of last
    column = chains["y"][0]
    assert column.position == 50                   # cx of the column
    assert column.span_px == (270, 490)            # top of first box to bottom of last


def test_total_matching_a_sub_run_is_detected():
    summary = pd.axis_summary(pd.chains(pd.dimension_numbers(synthetic_plan())))
    x = summary["x"]
    assert x["segments"] == [1.5, 4.0, 4.0, 1.5]
    assert x["total"] == 8.0      # 8.00 equals 4.00 + 4.00 inside the longer chain
    assert x["outer"] == 11.0     # longest span: 1.50 + 4.00 + 4.00 + 1.50
    y = summary["y"]
    assert y["segments"] == [1.1, 4.3, 4.0]
    assert y["total"] == 9.4      # no single total matches; fall back to the segment sum
    assert y["outer"] == 9.4


def test_axis_summary_handles_no_chains():
    assert pd.axis_summary({"x": [], "y": []}) == {
        "x": {"segments": [], "total": None, "outer": None, "chains": []},
        "y": {"segments": [], "total": None, "outer": None, "chains": []},
    }


def test_split_labels_drops_title_block_and_keeps_room_labels():
    lines = synthetic_plan()
    area = pd.drawing_area(lines, pd.dimension_numbers(lines), W, H)
    kept, dropped = pd.split_labels(lines, area)
    assert [k["text"] for k in kept] == ["ห้องนอน 1", "ห้องน้ำ"]
    assert dropped == 1           # สถาปนิก; A-04, 2558 and 21 are not Thai and never count
    assert kept[1]["confidence"] == 0.9


def test_split_labels_dedupes_and_caps_at_thirty():
    lines = [ln(f"ห้อง {i % 40}", 300, 200) for i in range(40)]
    kept, _ = pd.split_labels(lines, (0, 0, W, H))
    texts = [k["text"] for k in kept]
    assert len(kept) == 30                # capped at 30 of 40 distinct labels
    assert len(texts) == len(set(texts))  # no duplicates kept
    dup = [ln(f"ห้อง {i}", 300, 200) for i in range(5)] * 2
    assert [k["text"] for k in pd.split_labels(dup, (0, 0, W, H))[0]] == [f"ห้อง {i}" for i in range(5)]


def test_hint_text_contains_chains_and_stays_within_cap():
    lines = synthetic_plan()
    dims = pd.dimension_numbers(lines)
    area = pd.drawing_area(lines, dims, W, H)
    kept, _ = pd.split_labels(lines, area)
    text = pd.dims_hint_text(pd.axis_summary(pd.chains(dims)), kept)
    assert "1.50 | 4.00 | 4.00 | 1.50" in text
    assert "รวม 11.00" in text and "8.00" in text
    assert "1.10 | 4.30 | 4.00" in text
    assert ".." not in text  # each axis sentence ends with exactly one period
    assert "ห้องนอน 1" in text
    assert pd.DIMS_INSTRUCTION in text
    assert len(text) <= pd.DIMS_MAX_CHARS == 1200


def test_hint_text_cap_holds_for_many_labels_and_dims():
    lines = synthetic_plan() + [ln(f"{i % 9 + 1}.00", 20 + i * 45, 100) for i in range(20)]
    lines += [ln("ห้องทดสอบยาว" * 8 + str(i), 300, 200) for i in range(30)]
    dims = pd.dimension_numbers(lines)
    kept, _ = pd.split_labels(lines, (0, 0, W, H))
    text = pd.dims_hint_text(pd.axis_summary(pd.chains(dims)), kept)
    assert len(text) <= 1200
    assert pd.DIMS_INSTRUCTION in text


def test_thai_digits_are_parsed_inside_chains():
    lines = [ln("๑.๕๐", 150, 100), ln("๔.๐๐", 260, 100), ln("๔.๐๐", 370, 100), ln("๑.๕๐", 480, 100)]
    summary = pd.axis_summary(pd.chains(pd.dimension_numbers(lines)))
    assert summary["x"]["segments"] == [1.5, 4.0, 4.0, 1.5]


# --- fix round: all chains, gap split, floor-plan cluster, sheet notes ---

def test_axis_summary_carries_every_chain_outer_to_inner():
    lines = synthetic_plan()
    summary = pd.axis_summary(pd.chains(pd.dimension_numbers(lines)), ref=(500, 800))
    x = summary["x"]["chains"]
    assert x[0]["values"] == [8.0] and x[0]["sum"] == 8.0          # 740 px from the reference: outermost
    assert [1.5, 4.0, 4.0, 1.5] in [c["values"] for c in x]        # the grid row is kept, not lost
    assert [4.0, 4.0] in [c["values"] for c in x]                  # the sub-run that the 8.00 total matches
    y = summary["y"]["chains"]
    assert y[0]["values"] == [1.1, 4.3, 4.0] and y[0]["sum"] == 9.4


def test_chains_per_axis_are_capped_at_four_longest_outermost_first():
    # Six x-chains of 9.0s (no total can match them, so no sub-runs are added). Each chain has
    # a distinct span, so the kept set is exact: the four longest are lengths 5, 4, 3 and 2.
    # The length-1 chain and the shorter length-2 chain (span 20 < 25) are dropped.
    def chain(n, pos, span):
        return pd.Chain(values=[9.0] * n, position=pos, span_px=(0.0, span))
    chain_map = {"x": [chain(1, 100, 10), chain(2, 200, 20), chain(5, 300, 50),
                       chain(2, 400, 25), chain(3, 500, 30), chain(4, 600, 40)], "y": []}
    kept = pd.axis_summary(chain_map, ref=(0, 0))["x"]["chains"]
    assert [c["position"] for c in kept] == [600.0, 500.0, 400.0, 300.0]  # outermost first
    assert [len(c["values"]) for c in kept] == [4, 3, 2, 5]


def test_gap_rule_splits_a_row_with_a_far_outlier():
    lines = [ln("1.50", 100, 100), ln("4.00", 140, 100), ln("4.00", 180, 100), ln("6.60", 1000, 100)]
    xs = [c.values for c in pd.chains(pd.dimension_numbers(lines))["x"]]
    assert [1.5, 4.0, 4.0] in xs
    assert [6.6] in xs


def test_floor_plan_cluster_is_chosen_by_room_label_count():
    left = [ln("4.00", 150, 200), ln("3.00", 260, 200), ln("1.50", 350, 200),
            ln("2.00", 60, 300, w=20, h=60), ln("3.50", 60, 400, w=20, h=60),
            ln("ห้องนอน 1", 200, 300, w=100), ln("ห้องน้ำ", 300, 400, w=100)]
    right = [ln("1.30", 820, 200), ln("7.00", 880, 200), ln("1.30", 940, 200),
             ln("9.50", 800, 500, w=20, h=60)]
    lines = left + right
    dims = pd.dimension_numbers(lines)
    chosen = pd.floor_plan_dims(lines, dims, W, H)
    assert sorted(d.value for d in chosen) == [1.5, 2.0, 3.0, 3.5, 4.0]


def test_single_cluster_is_left_alone():
    lines = synthetic_plan()
    dims = pd.dimension_numbers(lines)
    assert pd.floor_plan_dims(lines, dims, W, H) == dims


def test_split_labels_drops_sheet_notes_and_numeric_only_text():
    lines = [ln("ห้องนอน 1", 300, 200, w=100),
             ln("ดูแบบขยาย A-1", 300, 250, w=100), ln("แปลนพื้นชั้น 1", 300, 280, w=100),
             ln("รูปตัด", 300, 300), ln("มาตราส่วน", 300, 320, w=100),
             ln("๑๒.๐๐", 300, 340), ln("แบบขยาย", 300, 360)]
    kept, dropped = pd.split_labels(lines, (0, 0, W, H))
    assert [k["text"] for k in kept] == ["ห้องนอน 1"]
    assert dropped == 6  # every Thai note that did not become a room label


def test_dims_hint_text_drops_shortest_chain_first_under_cap():
    long_chain = lambda n: {"values": [9.99] * 34, "sum": 339.7, "position": n}
    short = lambda n: {"values": [1.0, 2.0], "sum": 3.0, "position": n}
    summary = {
        "x": {"segments": [], "total": None, "outer": None,
              "chains": [long_chain(10), long_chain(20), short(30), short(40)]},
        "y": {"segments": [], "total": None, "outer": None,
              "chains": [long_chain(50), long_chain(60), short(70), short(80)]},
    }
    text = pd.dims_hint_text(summary, [])
    assert len(text) <= pd.DIMS_MAX_CHARS
    assert text.count("9.99") == 4 * 34           # all four long chains survive
    assert text.count("(รวม 3.00)") < 4          # short chains were the ones dropped
    assert pd.DIMS_INSTRUCTION in text


def test_a_vertical_only_group_beside_horizontal_numbers_is_not_a_second_drawing():
    # A drawing has dims on both axes, so a column of vertical numbers beside a row of
    # horizontal ones is one drawing, not two.
    lines = [ln("2.00", 300, 300, w=20, h=60), ln("3.50", 300, 400, w=20, h=60),
             ln("1.50", 800, 100), ln("4.00", 860, 100), ln("3.00", 920, 100)]
    dims = pd.dimension_numbers(lines)
    assert pd.floor_plan_dims(lines, dims, W, H) == dims


# --- review fixes: malformed lines never raise ---

NAN = float("nan")


def test_boxless_empty_and_nonfinite_boxes_are_skipped_not_raised():
    bad = [
        {"text": "9.99", "confidence": 0.95},                                  # no box key
        {"text": "9.99", "confidence": 0.95, "box": []},                       # empty box
        {"text": "9.99", "confidence": 0.95, "box": [[NAN, 0], [1, 0], [1, 1], [0, 1]]},
        {"text": "ห้องนอน", "confidence": 0.95},                                # Thai label, no box
        {"text": "ห้องนอน", "confidence": 0.95, "box": [[NAN, 0], [1, 0], [1, 1], [0, 1]]},
        {"text": "1.50", "confidence": None, "box": [[0, 0], [1, 0], [1, 1], [0, 1]]},
    ]
    good = [ln("1.50", 150, 100), ln("4.00", 260, 100), ln("ห้องนอน 1", 300, 130, w=100)]
    lines = bad + good
    dims = pd.dimension_numbers(lines)
    assert sorted(d.value for d in dims) == [1.5, 4.0]
    area = pd.drawing_area(lines, dims, W, H)
    kept, dropped = pd.split_labels(lines, area)
    assert [k["text"] for k in kept] == ["ห้องนอน 1"]
    text = pd.dims_hint_text(pd.axis_summary(pd.chains(dims)), kept)
    assert "1.50 | 4.00" in text


def test_empty_input_and_a_single_number_do_not_raise():
    assert pd.dimension_numbers([]) == []
    assert pd.chains([]) == {"x": [], "y": []}
    assert pd.split_labels([], (0, 0, W, H)) == ([], 0)
    assert pd.dims_hint_text(pd.axis_summary(pd.chains([])), []) == ""
    one = [ln("4.00", 260, 100)]
    dims = pd.dimension_numbers(one)
    assert pd.drawing_area(one, dims, W, H) == (0, 0, W, H)
    summary = pd.axis_summary(pd.chains(dims))
    assert summary["x"]["chains"][0]["values"] == [4.0]
    assert summary["y"]["chains"] == []


def test_all_numbers_in_one_row_form_one_chain_and_no_column():
    row = [ln(f"{v:.2f}", 100 + i * 60, 100) for i, v in enumerate([1.5, 4.0, 4.0, 4.0, 1.5])]
    dims = pd.dimension_numbers(row)
    chain_map = pd.chains(dims)
    assert [c.values for c in chain_map["x"]] == [[1.5, 4.0, 4.0, 4.0, 1.5]]
    assert chain_map["y"] == []
    assert pd.axis_summary(chain_map)["y"]["chains"] == []


def test_axis_text_is_empty_when_no_chain_is_kept():
    summary = {"x": {"segments": [], "total": 8.0, "outer": None, "chains": []},
               "y": {"segments": [], "total": None, "outer": None, "chains": []}}
    assert pd._axis_text("label", [], 8.0) == ""
    assert "label:" not in pd.dims_hint_text(summary, [])


def test_labels_are_capped_at_forty_characters():
    long = "ห้องนอน" + "ก" * 60
    kept, _ = pd.split_labels([ln(long, 300, 200, w=100)], (0, 0, W, H))
    assert len(kept) == 1 and len(kept[0]["text"]) <= 40


def test_runs_are_skipped_for_chains_longer_than_forty_values():
    # A long chain must not make the axis build O(n^2) runs. It still reports its own values.
    long_chain = pd.Chain(values=[9.0] * 60, position=100.0, span_px=(0.0, 1000.0))
    summary = pd.axis_summary({"x": [long_chain], "y": []})
    assert summary["x"]["chains"][0]["values"] == [9.0] * 60


# --- Part B: the floor-plan box for a page with several drawings ------------------------

def _two_drawings_one_labelled():
    left = [ln("4.00", 150, 200), ln("3.00", 260, 200), ln("1.50", 350, 200),
            ln("2.00", 60, 300, w=20, h=60), ln("3.50", 60, 400, w=20, h=60),
            ln("ห้องนอน 1", 200, 300, w=100), ln("ห้องน้ำ", 300, 400, w=100)]
    right = [ln("1.30", 820, 200), ln("7.00", 880, 200), ln("1.30", 940, 200),
             ln("9.50", 800, 500, w=20, h=60)]
    return left + right


def test_floor_plan_bbox_covers_the_labelled_cluster_only():
    x0, y0, x1, y1 = pd.floor_plan_bbox(_two_drawings_one_labelled(), W, H)
    # Dims span x 50..370, y 190..430; padded by 6% of the image (60 px across, 48 px down), clipped to the page.
    assert x0 == pytest.approx(0)
    assert x1 == pytest.approx(430)
    assert y0 == pytest.approx(142)
    assert y1 == pytest.approx(478)
    assert x1 < 780  # the right-hand drawing is outside the box


def test_floor_plan_bbox_is_none_for_one_drawing():
    assert pd.floor_plan_bbox(synthetic_plan(), W, H) is None


def test_floor_plan_bbox_is_none_without_a_clear_split():
    left = [ln("4.00", 150, 200), ln("3.00", 260, 200), ln("1.50", 350, 200),
            ln("2.00", 60, 300, w=20, h=60), ln("3.50", 60, 400, w=20, h=60)]
    right_vertical_only = [ln("9.50", 820, 300, w=20, h=60), ln("8.20", 820, 420, w=20, h=60)]
    assert pd.floor_plan_bbox(left + right_vertical_only, W, H) is None
    assert pd.floor_plan_bbox([], W, H) is None
