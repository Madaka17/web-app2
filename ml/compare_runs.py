"""Compare two runs' click-view test predictions on the rows they share.

Each run writes test_preds.csv.gz (see train_models.py) keyed by exact_key. Only
rows present in both runs are scored, so the two runs are judged on the same
listings. Every figure is printed next to the shared row count.

    python compare_runs.py A.csv.gz B.csv.gz [--lock lock.csv.gz] [--min-rows 5000]
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd


def _scores(actual: np.ndarray, pred: np.ndarray) -> dict:
    # Same definitions as train_models.metrics (MdAPE and Within_10Pct).
    ape = np.abs(pred - actual) / actual * 100
    return {
        "MdAPE": float(np.median(ape)),
        "Within_10Pct": float(np.mean(ape <= 10) * 100),
    }


def _pair_scores(joined: pd.DataFrame) -> dict:
    actual = joined["actual"].to_numpy(dtype=float)
    return {
        "rows": len(joined),
        "a": _scores(actual, joined["ensemble_a"].to_numpy(dtype=float)),
        "b": _scores(actual, joined["ensemble_b"].to_numpy(dtype=float)),
    }


def summarize(a: pd.DataFrame, b: pd.DataFrame, keys: set[str] | None = None,
              min_rows: int = 5000) -> dict:
    """Score runs a and b on their shared rows, overall and per collateral_type.

    Rows are joined on `exact`. A key that occurs more than once in a run is
    paired occurrence by occurrence, so duplicates cannot multiply rows.
    """
    def _occurrence(df: pd.DataFrame) -> pd.DataFrame:
        out = df.copy()
        out["exact"] = out["exact"].astype(str)
        out["_occ"] = out.groupby("exact").cumcount()
        return out

    left = _occurrence(a)[["exact", "_occ", "collateral_type", "actual", "ensemble"]]
    right = _occurrence(b)[["exact", "_occ", "ensemble"]]
    if keys is not None:
        left = left[left["exact"].isin(keys)]
        right = right[right["exact"].isin(keys)]
    joined = left.merge(right, on=["exact", "_occ"], suffixes=("_a", "_b"))
    if len(joined) < min_rows:
        raise ValueError(
            f"only {len(joined):,} shared rows; need at least {min_rows:,} to compare")

    overall = _pair_scores(joined)
    by_type = {str(t): _pair_scores(g) for t, g in joined.groupby("collateral_type")}
    return {**overall, "by_type": by_type}


def _table(result: dict, name_a: str, name_b: str) -> str:
    lines = [f"shared rows: {result['rows']:,}",
             f"{'':<14}{'rows':>8}  {'MdAPE A':>9} {'MdAPE B':>9}  {'<=10% A':>8} {'<=10% B':>8}"]

    def row(label: str, block: dict) -> str:
        return (f"{label:<14}{block['rows']:>8,}  {block['a']['MdAPE']:>8.2f}% "
                f"{block['b']['MdAPE']:>8.2f}%  {block['a']['Within_10Pct']:>7.1f}% "
                f"{block['b']['Within_10Pct']:>7.1f}%")

    lines.append(row("overall", result))
    for t, block in sorted(result["by_type"].items()):
        lines.append(row(t, block))
    lines.append(f"A = {name_a}   B = {name_b}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("a", type=Path)
    parser.add_argument("b", type=Path)
    parser.add_argument("--lock", type=Path, default=None,
                        help="restrict to rows locked to the test fold")
    parser.add_argument("--min-rows", type=int, default=5000)
    args = parser.parse_args(argv)

    keys = None
    if args.lock is not None:
        from fold_lock import locked_test_keys
        lock = pd.read_csv(args.lock, dtype=str, keep_default_na=False)
        keys = locked_test_keys(lock)

    a = pd.read_csv(args.a, dtype={"exact": str, "collateral_type": str})
    b = pd.read_csv(args.b, dtype={"exact": str, "collateral_type": str})
    result = summarize(a, b, keys=keys, min_rows=args.min_rows)
    print(_table(result, args.a.name, args.b.name))
    out = args.b.parent / "compare.json"
    out.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(f"\nwrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
