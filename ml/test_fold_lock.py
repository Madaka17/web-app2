"""Tests for the October fold lock: rows keep their October fold, and re-posts of
October units cannot leak across folds."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest

import prepare_data as pdata
from prepare_data import TARGET, assign_folds, split
from fold_lock import apply_lock, exact_key, export_lock, locked_test_keys, loose_key


def _row(price=3_000_000.0, area=35.0, district="A", project="P1", collateral="condo",
         bedrooms=1.0):
    return {"collateral_type": collateral, "district": district, "area_sqm": area,
            TARGET: price, "bedrooms": bedrooms, "project_key": project}


def _frame(rows):
    return pd.DataFrame(rows)


def _lock_from(rows_and_folds):
    df = _frame([r for r, _ in rows_and_folds])
    return pd.DataFrame({
        "exact": exact_key(df).to_numpy(),
        "loose": loose_key(df).to_numpy(),
        "fold": [f for _, f in rows_and_folds],
    })


def test_lock_exact_match_keeps_fold():
    locked = _lock_from([(_row(), "val")])
    df = _frame([_row()])
    out = apply_lock(df, pd.Series(["fit"]), locked)
    assert list(out) == ["val"]


def test_lock_loose_match_inherits_test():
    locked = _lock_from([(_row(price=3_000_000.0), "test")])
    df = _frame([_row(price=3_000_000.0 * 1.07)])  # same unit family, price differs
    assert exact_key(df).iloc[0] != exact_key(_frame([_row()])).iloc[0]
    out = apply_lock(df, pd.Series(["fit"]), locked)
    assert list(out) == ["test"]


def test_lock_loose_fit_only_keeps_base():
    locked = _lock_from([(_row(price=3_000_000.0), "fit")])
    df = _frame([_row(price=3_000_000.0 * 1.07)])
    out = apply_lock(df, pd.Series(["fit"]), locked)
    assert list(out) == ["fit"]


def test_lock_new_row_keeps_base():
    locked = _lock_from([(_row(district="A"), "test")])
    df = _frame([_row(district="Z", project="P9")])
    out = apply_lock(df, pd.Series(["cal"]), locked)
    assert list(out) == ["cal"]


def test_export_roundtrip(tmp_path: Path):
    df = _frame([_row(price=1.0e6), _row(price=2.0e6, district="B"), _row(price=3.0e6)])
    fold = pd.Series(["test", "val", "fit"])
    path = tmp_path / "lock.csv.gz"
    export_lock(df, fold, path)
    assert path.exists()
    back = pd.read_csv(path, dtype=str, keep_default_na=False)
    assert list(back.columns) == ["exact", "loose", "fold"]
    assert list(zip(back["exact"], back["fold"])) == list(
        zip(exact_key(df), fold))
    assert locked_test_keys(back) == {exact_key(df).iloc[0]}


def test_exact_key_writes_na_for_missing_parts():
    df = _frame([_row(area=float("nan"), bedrooms=float("nan"))])
    assert exact_key(df).iloc[0] == "condo|A|na|3000000|na"


def test_split_default_unchanged(monkeypatch):
    monkeypatch.delenv("OPENPLOT_FOLD_LOCK", raising=False)
    df = pd.DataFrame({"year": [pdata.TEST_YEARS[0]] * 200 + [2568] * 20,
                       "x": range(220)})
    _, test = split(df)
    expected = df[assign_folds(df) == "test"]
    assert list(test["x"]) == list(expected["x"])


def test_main_refuses_with_extra_data_env(tmp_path: Path):
    here = Path(__file__).parent
    env = dict(os.environ, OPENPLOT_EXTRA_DATA="C:/nowhere|2026-12-12")
    proc = subprocess.run(
        [sys.executable, str(here / "fold_lock.py"), "--out", str(tmp_path / "x.csv.gz")],
        env=env, capture_output=True, text=True, timeout=120)
    assert proc.returncode != 0
    assert "OPENPLOT_EXTRA_DATA" in (proc.stderr + proc.stdout)


def test_duplicate_exact_key_test_first_wins():
    locked = _lock_from([(_row(), "test"), (_row(), "fit")])
    out = apply_lock(_frame([_row()]), pd.Series(["fit"]), locked)
    assert list(out) == ["test"]


def test_duplicate_exact_key_fit_first_still_test():
    locked = _lock_from([(_row(), "fit"), (_row(), "test")])
    out = apply_lock(_frame([_row()]), pd.Series(["fit"]), locked)
    assert list(out) == ["test"]


def test_whole_float_and_int_bedrooms_give_equal_keys():
    as_float = _frame([_row(bedrooms=1.0)])
    as_int = _frame([_row(bedrooms=1)])
    assert exact_key(as_float).iloc[0] == exact_key(as_int).iloc[0]
    assert loose_key(as_float).iloc[0] == loose_key(as_int).iloc[0]


def test_split_applies_fold_lock_from_env(tmp_path: Path, monkeypatch):
    october = _frame([_row(price=3_000_000.0)])
    lock_path = tmp_path / "lock.csv.gz"
    export_lock(october, pd.Series(["test"]), lock_path)
    # Same loose unit, price 7% off: exact key misses, loose key hits 'test'.
    rows = [dict(_row(price=3_000_000.0 * 1.07), x=1)]
    rows += [dict(_row(district=f"D{i}", project=f"P{i}"), x=100 + i) for i in range(40)]
    df = pd.DataFrame(rows)
    df["year"] = pdata.TEST_YEARS[0]
    monkeypatch.setenv("OPENPLOT_FOLD_LOCK", str(lock_path))
    _, test = split(df)
    assert 1 in set(test["x"])
