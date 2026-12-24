"""Fast tests for segment_experiment: pure helpers only, no data loading."""

from __future__ import annotations

import numpy as np

import segment_experiment as se

MODELS = ("CatBoost", "LightGBM", "XGBoost")
BKK = "กรุงเทพมหานคร"


def _preds(*values):
    return {m: np.asarray(v, dtype=float) for m, v in zip(MODELS, values)}


def test_zone_of_maps_one_known_district_per_zone():
    assert se.zone_of(BKK, "ดุสิต") == "bkk_central"
    assert se.zone_of(BKK, "บางนา") == "bkk_south"
    assert se.zone_of(BKK, "จตุจักร") == "bkk_north"
    assert se.zone_of(BKK, "บางกะปิ") == "bkk_east"
    assert se.zone_of(BKK, "ธนบุรี") == "thon_north"
    assert se.zone_of(BKK, "บางแค") == "thon_south"


def test_zone_of_maps_vicinity_provinces():
    assert se.zone_of("นนทบุรี", "เมืองนนทบุรี") == "nonthaburi"
    assert se.zone_of("สมุทรปราการ", "เมืองสมุทรปราการ") == "samut_prakan"
    assert se.zone_of("ปทุมธานี", "เมืองปทุมธานี") == "pathum_thani"
    assert se.zone_of("นครปฐม", "เมืองนครปฐม") == "west_vicinity"
    assert se.zone_of("สมุทรสาคร", "เมืองสมุทรสาคร") == "west_vicinity"


def test_zone_of_returns_none_for_unknown_district_and_province():
    assert se.zone_of(BKK, "ไม่มีเขตนี้") is None
    assert se.zone_of("ชลบุรี", "บางละมุง") is None
    assert se.zone_of(None, None) is None


def test_zone_of_strips_thai_district_prefix_and_whitespace():
    assert se.zone_of(BKK, "เขตดุสิต") == "bkk_central"
    assert se.zone_of(BKK, "  เขตบางนา  ") == "bkk_south"
    assert se.normalise_district("อำเภอเมือง") == "เมือง"


def test_bangkok_mapping_has_all_50_districts_once():
    listed = [d for ds in se.BKK_ZONES.values() for d in ds]
    assert len(listed) == 50
    assert len(set(listed)) == 50


def test_group_indices_skips_none_and_keeps_order():
    groups = se.group_indices(["a", None, "a", "b"])
    assert set(groups) == {"a", "b"}
    assert groups["a"].tolist() == [0, 2]
    assert groups["b"].tolist() == [3]


def test_assemble_applies_fallback_and_keeps_row_order():
    keys = ["a", "a", None, "b", "a"]
    fit_counts = {"a": 5, "b": 2}  # "b" is below min_rows=3, so it falls back
    seg_preds = {
        "a": (np.array([0, 1, 4]), _preds([11, 21, 41], [12, 22, 42], [13, 23, 43])),
        "b": (np.array([3]), _preds([99], [98], [97])),
    }
    global_preds = _preds([1, 2, 3, 4, 5], [10, 20, 30, 40, 50], [100, 200, 300, 400, 500])

    out, fallback = se.assemble(keys, fit_counts, seg_preds, global_preds, min_rows=3)

    assert out["CatBoost"].tolist() == [11, 21, 3, 4, 41]
    assert out["LightGBM"].tolist() == [12, 22, 30, 40, 42]
    assert out["XGBoost"].tolist() == [13, 23, 300, 400, 43]
    assert fallback.tolist() == [False, False, True, True, False]


def test_assemble_uses_global_when_segment_has_no_predictions():
    keys = ["a", "c"]
    fit_counts = {"a": 10, "c": 10}
    seg_preds = {"a": (np.array([0]), _preds([7], [7], [7]))}
    global_preds = _preds([1, 2], [1, 2], [1, 2])

    out, fallback = se.assemble(keys, fit_counts, seg_preds, global_preds, min_rows=3)

    assert out["CatBoost"].tolist() == [7, 2]
    assert fallback.tolist() == [False, True]


def test_step_list_covers_every_progress_step_the_run_starts():
    plans = {"per_zone": [{"key": "bkk_south", "rows": 500,
                           "label": "per_zone bkk_south (500 rows)"}]}
    steps = se.build_step_list(GLOBAL_LABEL, plans)

    assert steps[0] == "load + clean"
    assert "build fit frame" in steps and "build val views" in steps
    assert "global (1,000 rows): train CatBoost" in steps
    assert "per_zone bkk_south (500 rows): train XGBoost" in steps
    assert "per_zone: pick weights" in steps and "per_zone: score val" in steps
    assert "global: pick weights" in steps and "global: score val" in steps
    assert len(steps) == len(set(steps))


GLOBAL_LABEL = "global (1,000 rows)"


def test_output_path_is_never_a_protected_file():
    assert {"ensemble.joblib", "metrics.json", "cv_metrics.json",
            "experiments.jsonl"} <= se.PROTECTED_FILES
    full = se.output_path(False)
    quick = se.output_path(True)
    assert full.name == "segment_metrics.json"
    assert quick.name == "segment_metrics.quick.json"
    for path in (full, quick):
        assert path.name not in se.PROTECTED_FILES
        assert path.parent == se.OUT


def test_district_bias_counts_districts_and_share_off_by_more_than_5pct():
    keys = [("p", "a")] * 3 + [("p", "b")] * 3 + [("p", "small")]
    y = np.array([100, 100, 100, 200, 200, 200, 50], dtype=float)
    pred = np.array([100, 100, 100, 100, 100, 100, 50], dtype=float)

    bias = se.district_bias(y, pred, keys, min_rows=3)

    assert bias["districts"] == 2  # "small" has fewer than 3 rows
    assert bias["median_ratio_q"]["p50"] == 1.5
    assert bias["share_off_over_5pct"] == 50.0  # ratio 1.0 is on target, 2.0 is off by >5%
