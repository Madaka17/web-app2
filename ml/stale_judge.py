"""Judge the stale-listing variants on validation rows that were at most max_age days old.

Reads val_preds_{roads,drop365,drop730,feature}.csv.gz (written by fit_clean_sweep.py)
from --dir, keeps the rows the reference (roads) saw as fresh, and reports MdAPE per
variant. A variant passes when it beats the reference overall and on condos. The winner is
the passing variant with the lowest MdAPE, or None.

Usage: stale_judge.py --dir models_stale --max-age 365 [--out judge_fresh.json]
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from score_fresh import _nan_to_none, mdape, paired_diff_ci

CONDO = "คอนโด"
VARIANTS = ("roads", "drop365", "drop730", "feature")
REF = "roads"


def _summary(actual: np.ndarray, pred: np.ndarray, types: np.ndarray) -> dict:
    out = {"rows": int(actual.size), "mdape": mdape(actual, pred), "by_type": {}}
    for t in sorted(set(types.tolist())):
        m = types == t
        out["by_type"][str(t)] = {"rows": int(m.sum()), "mdape": mdape(actual[m], pred[m])}
    return out


def _lower(a, b) -> bool:
    """a < b, False when either side is missing or NaN."""
    if a is None or b is None or math.isnan(a) or math.isnan(b):
        return False
    return a < b


def _lower_or_equal(a, b) -> bool:
    if a is None or b is None or math.isnan(a) or math.isnan(b):
        return False
    return a <= b


def judge(preds: dict[str, pd.DataFrame], ref: str = REF, max_age: float = 365) -> dict:
    """Compare every variant with ref on the rows whose listing_age_d (from ref) is <= max_age."""
    ref_frame = preds[ref]
    row_ref = ref_frame["row"].tolist()
    actual_ref = ref_frame["actual"].to_numpy(dtype=float)
    for name, frame in preds.items():
        if frame["row"].tolist() != row_ref or not np.array_equal(
                frame["actual"].to_numpy(dtype=float), actual_ref):
            raise ValueError(f"{name}: rows or actual values differ from {ref}")

    age = ref_frame["listing_age_d"].to_numpy(dtype=float)
    fresh = age <= max_age
    old = age > max_age
    types = ref_frame["collateral_type"].to_numpy()
    ref_pred = ref_frame["pred"].to_numpy(dtype=float)

    ref_fresh = _summary(actual_ref[fresh], ref_pred[fresh], types[fresh])
    ref_all = mdape(actual_ref, ref_pred)
    ref_old = mdape(actual_ref[old], ref_pred[old])
    variants: dict[str, dict] = {ref: {**ref_fresh, "all_mdape": ref_all, "old_mdape": ref_old}}

    for name, frame in preds.items():
        if name == ref:
            continue
        pred = frame["pred"].to_numpy(dtype=float)
        v = {**_summary(actual_ref[fresh], pred[fresh], types[fresh]),
             "all_mdape": mdape(actual_ref, pred), "old_mdape": mdape(actual_ref[old], pred[old])}
        d, lo, hi = paired_diff_ci(actual_ref[fresh], ref_pred[fresh], pred[fresh])
        v["diff"] = _nan_to_none(d)
        v["ci_low"] = _nan_to_none(lo)
        v["ci_high"] = _nan_to_none(hi)
        ref_condo = ref_fresh["by_type"].get(CONDO, {}).get("mdape")
        v_condo = v["by_type"].get(CONDO, {}).get("mdape")
        v["passes"] = bool(_lower(v["mdape"], ref_fresh["mdape"])
                           and _lower_or_equal(v_condo, ref_condo))
        variants[name] = v

    passing = [(v["mdape"], n) for n, v in variants.items() if n != ref and v["passes"]]
    winner = min(passing)[1] if passing else None
    result = {
        "ref": ref,
        "max_age": max_age,
        "fresh_rows": int(fresh.sum()),
        "old_rows": int(old.sum()),
        "variants": variants,
        "winner": winner,
    }
    return _nan_to_none(result)


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dir", required=True, type=Path)
    ap.add_argument("--max-age", type=float, default=365)
    ap.add_argument("--out", default="judge_fresh.json")
    args = ap.parse_args(argv)

    preds = {}
    for name in VARIANTS:
        path = args.dir / f"val_preds_{name}.csv.gz"
        if not path.is_file():
            print(f"missing {path.name} in {args.dir}", file=sys.stderr)
            return 2
        preds[name] = pd.read_csv(path, dtype={"collateral_type": str, "source": str},
                                  encoding="utf-8")

    result = judge(preds, ref=REF, max_age=args.max_age)
    out_path = args.dir / args.out
    out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    for name in VARIANTS:
        v = result["variants"][name]
        mdape_txt = "n/a" if v["mdape"] is None else f"{v['mdape']:.2f}%"
        line = f"{name:<9} rows {v['rows']:>7,}  MdAPE {mdape_txt}"
        if name != REF:
            diff = "n/a" if v["diff"] is None else f"{v['diff']:+.2f}"
            line += f"  diff {diff}  passes {v['passes']}"
        print(line)
    print(f"winner: {result['winner'] or 'none'}")
    print(f"saved {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
