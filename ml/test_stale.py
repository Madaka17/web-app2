"""Stale-listing variants: listing age helper, fit-only drop, feature switch, sweep config."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ML_DIR = Path(__file__).parent


def test_listing_age_days():
    from prepare_data import listing_age_days
    snapshot = pd.Series(["2026-12-12", "2026-12-12", "2026-12-12"], index=[4, 5, 6])
    posted = pd.Series(pd.to_datetime(["2026-12-02", "2026-12-20", None], utc=True), index=[4, 5, 6])
    age = listing_age_days(snapshot, posted)
    assert list(age.index) == [4, 5, 6]
    assert age[4] == 10.0
    assert age[5] == 0.0
    assert np.isnan(age[6])


def test_fit_stale_drop_parsing():
    from train_models import fit_stale_drop
    assert fit_stale_drop({}) is None
    assert fit_stale_drop({"OPENPLOT_STALE_DROP": "  "}) is None
    assert fit_stale_drop({"OPENPLOT_STALE_DROP": "365"}) == 365
    for bad in ("abc", "0", "-5"):
        with pytest.raises(ValueError, match="OPENPLOT_STALE_DROP"):
            fit_stale_drop({"OPENPLOT_STALE_DROP": bad})


def test_apply_stale_drop_fit_only():
    from train_models import apply_stale_drop
    train_all = pd.DataFrame({
        "fold": ["fit", "fit", "fit", "fit", "val", "test"],
        "listing_age_d": [400.0, 100.0, np.nan, 900.0, 800.0, 800.0],
        "source": ["baania", "ddproperty", "baania", "dotproperty", "baania", "baania"],
    })
    kept, report = apply_stale_drop(train_all, 365)
    # fit rows older than 365 days go (400 baania, 900 dotproperty); NaN-age fit row stays;
    # val and test rows are untouched even though they are old.
    assert list(kept["listing_age_d"].fillna(-1)) == [100.0, -1.0, 800.0, 800.0]
    assert list(kept["fold"]) == ["fit", "fit", "val", "test"]
    assert report == {
        "days": 365,
        "dropped": 2,
        "dropped_by_source": {"baania": 1, "dotproperty": 1},
        "fit_rows_left": 2,
    }


def _run_py(code, env_extra):
    env = {k: v for k, v in os.environ.items() if k != "OPENPLOT_STALE_FEATURE"}
    env["PYTHONIOENCODING"] = "utf-8"
    env.update(env_extra)
    return subprocess.run([sys.executable, "-c", code], cwd=ML_DIR, env=env,
                          capture_output=True, text=True, encoding="utf-8", timeout=300)


def test_stale_feature_switch_subprocess():
    code = (
        "import json, prepare_data as p\n"
        "print(json.dumps([\"listing_age_d\" in p.FEATURES, \"source\" in p.FEATURES,\n"
        "                  \"source\" in p.CATEGORICAL]))\n"
    )
    on = _run_py(code, {"OPENPLOT_STALE_FEATURE": "1"})
    assert on.returncode == 0, on.stderr
    assert json.loads(on.stdout.strip().splitlines()[-1]) == [True, True, True]
    off = _run_py(code, {})
    assert off.returncode == 0, off.stderr
    assert json.loads(off.stdout.strip().splitlines()[-1]) == [False, False, False]


def test_form_view_serves_fresh_ddproperty_subprocess():
    code = (
        "import json, pandas as pd, prepare_data as p\n"
        "df = pd.DataFrame({'source': ['baania', 'baania'], 'listing_age_d': [900.0, 900.0]})\n"
        "out = p.form_view(df)\n"
        "print(json.dumps([float(out['listing_age_d'].iloc[0]), out['source'].iloc[0]]))\n"
    )
    r = _run_py(code, {"OPENPLOT_STALE_FEATURE": "1"})
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout.strip().splitlines()[-1]) == [0.0, "ddproperty"]


def test_sweep_config_stale():
    import fit_clean_sweep as fcs
    stale = fcs.sweep_config(["--stale"])
    assert stale["stale"] == (365, 730)
    assert stale["stale_feature"] is False
    assert stale["out_name"] == "sweep_stale.json"
    feat = fcs.sweep_config(["--stale-feature"])
    assert feat["stale_feature"] is True
    assert feat["stale"] == ()
    assert feat["out_name"] == "sweep_stale_feature.json"
    assert fcs.sweep_config([])["stale"] == ()
    assert fcs.sweep_config([])["stale_feature"] is False


def test_val_pred_rows_takes_source_and_age_from_train_all():
    from fit_clean_sweep import val_pred_rows
    train_all = pd.DataFrame({
        "fold": ["fit", "val", "val", "val", "test"],
        "source": ["baania", "dotproperty", "baania", "hipflat", "baania"],
        "listing_age_d": [np.nan, 100.0, 400.0, 50.0, 10.0],
    })
    # val_frame as form_view leaves it: source and age overwritten, index not 0..n-1, reversed.
    val_frame = pd.DataFrame({
        "collateral_type": ["คอนโด", "บ้านเดี่ยว"],
        "source": ["ddproperty", "ddproperty"],
        "listing_age_d": [0.0, 0.0],
    }, index=[3, 1])
    out = val_pred_rows(train_all, val_frame, np.array([1.0, 2.0]), np.array([1.5, 2.5]))
    assert list(out.columns) == ["row", "collateral_type", "source", "listing_age_d", "actual", "pred"]
    assert out.index.equals(pd.RangeIndex(2))
    assert list(out["row"]) == [3, 1]
    assert list(out["collateral_type"]) == ["คอนโด", "บ้านเดี่ยว"]
    assert list(out["source"]) == ["hipflat", "dotproperty"]
    assert list(out["listing_age_d"]) == [50.0, 100.0]
    assert list(out["actual"]) == [1.0, 2.0]
    assert list(out["pred"]) == [1.5, 2.5]


def _pred_frame(actual, pred, age, types):
    n = len(actual)
    return pd.DataFrame({
        "row": list(range(n)),
        "collateral_type": types,
        "source": ["baania"] * n,
        "listing_age_d": age,
        "actual": [float(a) for a in actual],
        "pred": [float(p) for p in pred],
    })


CONDO = "คอนโด"
HOUSE = "บ้านเดี่ยว"


def test_judge_fresh_win_loses_on_all_rows():
    from stale_judge import judge
    actual = [100.0] * 8
    ages = [10.0] * 4 + [900.0] * 4
    ref = _pred_frame(actual, [120.0] * 8, ages, [CONDO] * 8)
    variant = _pred_frame(actual, [105.0] * 4 + [160.0] * 4, ages, [CONDO] * 8)
    res = judge({"roads": ref, "drop365": variant}, ref="roads", max_age=365)
    v = res["variants"]["drop365"]
    assert v["mdape"] == pytest.approx(5.0)
    assert v["all_mdape"] > res["variants"]["roads"]["all_mdape"]
    assert v["old_mdape"] == pytest.approx(60.0)
    assert v["diff"] > 0
    assert v["passes"] is True
    assert res["winner"] == "drop365"


def test_judge_better_overall_but_worse_on_condo_does_not_pass():
    from stale_judge import judge
    actual = [100.0] * 6
    types = [CONDO, CONDO] + [HOUSE] * 4
    ref = _pred_frame(actual, [120.0] * 6, [10.0] * 6, types)
    variant = _pred_frame(actual, [130.0, 130.0] + [101.0] * 4, [10.0] * 6, types)
    res = judge({"roads": ref, "feature": variant}, ref="roads", max_age=365)
    v = res["variants"]["feature"]
    assert v["mdape"] < res["variants"]["roads"]["mdape"]
    assert v["by_type"][CONDO]["mdape"] > res["variants"]["roads"]["by_type"][CONDO]["mdape"]
    assert v["passes"] is False
    assert res["winner"] is None


def test_judge_no_passing_variant_gives_winner_none():
    from stale_judge import judge
    actual = [100.0] * 4
    ref = _pred_frame(actual, [110.0] * 4, [10.0] * 4, [HOUSE] * 4)
    worse = _pred_frame(actual, [150.0] * 4, [10.0] * 4, [HOUSE] * 4)
    res = judge({"roads": ref, "drop730": worse}, ref="roads", max_age=365)
    assert res["variants"]["drop730"]["passes"] is False
    assert res["winner"] is None


def test_judge_mismatched_rows_raise_naming_variant():
    from stale_judge import judge
    actual = [100.0, 200.0]
    ref = _pred_frame(actual, [110.0, 210.0], [10.0, 10.0], [HOUSE, HOUSE])
    swapped = ref.iloc[::-1].reset_index(drop=True)
    with pytest.raises(ValueError, match="drop365"):
        judge({"roads": ref, "drop365": swapped}, ref="roads", max_age=365)
    changed = ref.copy()
    changed["actual"] = [100.0, 999.0]
    with pytest.raises(ValueError, match="feature"):
        judge({"roads": ref, "feature": changed}, ref="roads", max_age=365)


def test_judge_age_exactly_max_counts_as_fresh_and_result_is_json():
    import json
    from stale_judge import judge
    actual = [100.0] * 4
    ages = [365.0, 365.0, 366.0, 10.0]
    ref = _pred_frame(actual, [110.0] * 4, ages, [HOUSE] * 4)
    res = judge({"roads": ref}, ref="roads", max_age=365)
    assert res["fresh_rows"] == 3
    assert res["old_rows"] == 1
    assert res["variants"]["roads"]["rows"] == 3
    assert res["winner"] is None
    json.loads(json.dumps(res))


def test_judge_empty_fresh_gives_none_mdape_and_valid_json():
    import json
    from stale_judge import judge
    actual = [100.0, 100.0]
    ref = _pred_frame(actual, [110.0, 110.0], [900.0, 900.0], [HOUSE, HOUSE])
    variant = _pred_frame(actual, [101.0, 101.0], [900.0, 900.0], [HOUSE, HOUSE])
    res = judge({"roads": ref, "drop365": variant}, ref="roads", max_age=365)
    assert res["variants"]["roads"]["mdape"] is None
    assert res["variants"]["drop365"]["passes"] is False
    text = json.dumps(res)
    assert json.loads(text)["variants"]["roads"]["mdape"] is None


def _write_preds(dir_path, name, actual, pred, ages):
    types = [CONDO] * len(actual)
    _pred_frame(actual, pred, ages, types).to_csv(
        dir_path / f"val_preds_{name}.csv.gz", index=False, compression="gzip")


def _run_judge(args, cwd):
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    return subprocess.run([sys.executable, str(ML_DIR / "stale_judge.py"), *args],
                          cwd=cwd, env=env, capture_output=True, text=True,
                          encoding="utf-8", timeout=300)


def test_judge_cli_writes_json(tmp_path):
    actual = [100.0, 100.0, 100.0, 100.0]
    ages = [10.0, 20.0, 900.0, 30.0]
    for name, pred in [("roads", [120.0] * 4), ("drop365", [105.0] * 4),
                       ("drop730", [105.0] * 4), ("feature", [150.0] * 4)]:
        _write_preds(tmp_path, name, actual, pred, ages)
    r = _run_judge(["--dir", str(tmp_path), "--max-age", "365"], ML_DIR)
    assert r.returncode == 0, r.stderr
    out = json.loads((tmp_path / "judge_fresh.json").read_text(encoding="utf-8"))
    assert out["winner"] == "drop365"
    assert "drop365" in r.stdout and "winner: drop365" in r.stdout


def test_judge_cli_missing_file_exits_2(tmp_path):
    actual = [100.0, 100.0]
    for name in ("roads", "drop365", "feature"):
        _write_preds(tmp_path, name, actual, [110.0, 110.0], [10.0, 10.0])
    r = _run_judge(["--dir", str(tmp_path)], ML_DIR)
    assert r.returncode == 2
    assert "val_preds_drop730.csv.gz" in r.stderr
