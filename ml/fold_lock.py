"""Lock fold assignments to the October snapshot.

A lock file maps each October row's exact key and loose key to its fold. When a
later scrape is folded with the lock, rows that match an October row keep that
fold, so a re-posted October unit cannot move into a different split.

Run as a script to write the lock from the October data:
    python fold_lock.py --out models_2026-12/fold_lock_oct.csv.gz
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

# Refuse before prepare_data is imported: it parses OPENPLOT_EXTRA_DATA at import time.
if __name__ == "__main__" and os.environ.get("OPENPLOT_EXTRA_DATA"):
    sys.exit("OPENPLOT_EXTRA_DATA is set; unset it so the lock uses only the October data.")

import pandas as pd  # noqa: E402

from prepare_data import TARGET  # noqa: E402

NA = "na"
# Priority when a loose key matches several locked folds. 'fit' is never a
# reason to override the base fold, so it is not in this list.
_PRIORITY = ("test", "cal", "val")


def _str_or_na(value) -> str:
    return NA if pd.isna(value) else str(value)


def exact_key(df: pd.DataFrame) -> pd.Series:
    """collateral_type|district|area (2dp)|price (int)|bedrooms."""
    area = df["area_sqm"].map(lambda v: NA if pd.isna(v) else f"{round(v, 2)}")
    price = df[TARGET].map(lambda v: NA if pd.isna(v) else str(int(v)))
    parts = [
        df["collateral_type"].map(_str_or_na),
        df["district"].map(_str_or_na),
        area,
        price,
        df["bedrooms"].map(_str_or_na),
    ]
    return parts[0].str.cat(parts[1:], sep="|")


def loose_key(df: pd.DataFrame) -> pd.Series:
    """collateral_type|district|area (rounded)|bedrooms|project_key."""
    area = df["area_sqm"].map(lambda v: NA if pd.isna(v) else str(int(round(v))))
    parts = [
        df["collateral_type"].map(_str_or_na),
        df["district"].map(_str_or_na),
        area,
        df["bedrooms"].map(_str_or_na),
        df["project_key"].map(_str_or_na),
    ]
    return parts[0].str.cat(parts[1:], sep="|")


def export_lock(df: pd.DataFrame, fold: pd.Series, path: Path) -> None:
    """Write exact/loose keys and folds as a gzipped CSV."""
    out = pd.DataFrame({
        "exact": exact_key(df).to_numpy(),
        "loose": loose_key(df).to_numpy(),
        "fold": fold.to_numpy(),
    })
    out.to_csv(path, index=False, compression="gzip")


def locked_test_keys(lock: pd.DataFrame) -> set[str]:
    """Exact keys whose locked fold is 'test'."""
    return set(lock.loc[lock["fold"] == "test", "exact"])


def apply_lock(df: pd.DataFrame, base_fold: pd.Series, lock: pd.DataFrame) -> pd.Series:
    """Fold per row: exact-key hit, else loose-key hit with a non-fit fold, else base."""
    exact_map = dict(zip(lock["exact"], lock["fold"]))
    ex = exact_key(df)
    out = pd.Series(base_fold.to_numpy(), index=df.index, dtype=object)
    hit = ex.isin(exact_map.keys())
    out[hit.to_numpy()] = ex[hit].map(exact_map).to_numpy()

    # Loose: for each loose key, the highest-priority non-fit locked fold.
    loose_fold: dict[str, str] = {}
    for key, fold in zip(lock["loose"], lock["fold"]):
        if fold not in _PRIORITY:
            continue
        cur = loose_fold.get(key)
        if cur is None or _PRIORITY.index(fold) < _PRIORITY.index(cur):
            loose_fold[key] = fold
    lo = loose_key(df)
    loose_hit = (~hit) & lo.isin(loose_fold.keys())
    out[loose_hit.to_numpy()] = lo[loose_hit].map(loose_fold).to_numpy()
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    if os.environ.get("OPENPLOT_EXTRA_DATA"):
        print("OPENPLOT_EXTRA_DATA is set; unset it so the lock uses only the October data.",
              file=sys.stderr)
        return 2
    from prepare_data import assign_folds, clean, load_raw  # noqa: E402

    df, _ = clean(load_raw())
    fold = assign_folds(df)
    export_lock(df, fold, args.out)
    counts = fold.value_counts()
    for name in ("fit", "val", "cal", "test"):
        print(f"{name}: {int(counts.get(name, 0)):,}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
