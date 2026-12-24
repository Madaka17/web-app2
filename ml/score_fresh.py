"""Score served model bundles on a fresh scrape that none of them have seen.

Usage: see run_score_fresh.cmd. Heavy modules (prepare_data, train_models, fit_clean)
are imported lazily inside functions because prepare_data reads OPENPLOT_EXTRA_DATA
and OPENPLOT_ROADS at import time.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import joblib
import numpy as np
import pandas as pd

SOURCES = ("dotproperty", "ddproperty", "hipflat", "baania")  # same order as prepare_data.SOURCES


def filter_new(fresh_dir: Path, old_dirs: list[Path], out_dir: Path) -> dict[str, dict]:
    """Write fresh rows whose listing_id is not in any old dir to out_dir, per source."""
    fresh_dir, out_dir = Path(fresh_dir), Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    report: dict[str, dict] = {}
    for src in SOURCES:
        name = f"{src}_listings.csv"
        seen: set[str] = set()
        template = None
        for od in old_dirs:
            p = Path(od) / name
            if not p.exists():
                continue
            if template is None:
                template = pd.read_csv(p, nrows=0, encoding="utf-8-sig")
            ids = pd.read_csv(p, usecols=["listing_id"], dtype={"listing_id": str},
                              encoding="utf-8-sig")["listing_id"]
            seen.update(ids.dropna().astype(str))
        fp = fresh_dir / name
        if fp.exists():
            fresh = pd.read_csv(fp, dtype={"listing_id": str}, encoding="utf-8-sig")
            n_fresh = len(fresh)
            new = fresh[~fresh["listing_id"].isin(seen)]
            new = new.drop_duplicates(subset="listing_id", keep="last")
        elif template is not None:
            n_fresh = 0
            new = template.iloc[0:0]
        else:
            raise FileNotFoundError(f"no {src} listings in the fresh folder or any old folder")
        new.to_csv(out_dir / name, index=False, encoding="utf-8-sig")
        report[src] = {"fresh": int(n_fresh), "new": int(len(new))}
        print(f"  {src}: fresh={n_fresh} new={len(new)}", flush=True)
    return report


def hybrid_pick(types: pd.Series, preds: dict[str, np.ndarray], mapping: dict[str, str],
                default: str) -> np.ndarray:
    """Per row, take the prediction of the bundle mapped to its type, else the default bundle."""
    for name in list(mapping.values()) + [default]:
        if name not in preds:
            raise KeyError(f"hybrid bundle {name!r} has no predictions")
    types = pd.Series(types).reset_index(drop=True)
    out = np.empty(len(types), dtype=float)
    chosen = types.map(lambda t: mapping.get(t, default)).to_numpy()
    for name in set(chosen):
        mask = chosen == name
        out[mask] = np.asarray(preds[name], dtype=float)[mask]
    return out


def mdape(actual: np.ndarray, pred: np.ndarray) -> float:
    actual = np.asarray(actual, dtype=float)
    pred = np.asarray(pred, dtype=float)
    if actual.size == 0:
        return float("nan")
    return float(np.median(np.abs(pred - actual) / actual) * 100)


def bootstrap_ci(actual, pred, n_boot: int = 1000, seed: int = 0) -> tuple[float, float]:
    actual = np.asarray(actual, dtype=float)
    pred = np.asarray(pred, dtype=float)
    n = actual.size
    if n == 0:
        return (float("nan"), float("nan"))
    rng = np.random.default_rng(seed)
    stats = np.empty(n_boot)
    for i in range(n_boot):
        idx = rng.integers(0, n, n)
        stats[i] = mdape(actual[idx], pred[idx])
    return (float(np.percentile(stats, 2.5)), float(np.percentile(stats, 97.5)))


def paired_diff_ci(actual, pred_a, pred_b, n_boot: int = 1000,
                   seed: int = 0) -> tuple[float, float, float]:
    actual = np.asarray(actual, dtype=float)
    pred_a = np.asarray(pred_a, dtype=float)
    pred_b = np.asarray(pred_b, dtype=float)
    n = actual.size
    if n == 0:
        return (float("nan"), float("nan"), float("nan"))
    rng = np.random.default_rng(seed)
    diffs = np.empty(n_boot)
    for i in range(n_boot):
        idx = rng.integers(0, n, n)
        diffs[i] = mdape(actual[idx], pred_a[idx]) - mdape(actual[idx], pred_b[idx])
    d = mdape(actual, pred_a) - mdape(actual, pred_b)
    return (float(d), float(np.percentile(diffs, 2.5)), float(np.percentile(diffs, 97.5)))


DIFF_NOTE = "diff = MdAPE(ref) - MdAPE(name); positive means name beats ref"


def _nan_to_none(obj):
    if isinstance(obj, dict):
        return {k: _nan_to_none(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_nan_to_none(v) for v in obj]
    if isinstance(obj, (float, np.floating)) and np.isnan(obj):
        return None
    return obj


def _check_fresh_date(fresh_date: str, extra: list[str], scrape_date: str) -> None:
    taken = [scrape_date] + [e.partition("|")[2].strip() for e in extra if "|" in e]
    if fresh_date in taken:
        raise SystemExit(f"--fresh-date {fresh_date} is already a scrape date of the "
                         f"training data ({', '.join(taken)}); pick a new fresh folder date")


def _group_summary(g: pd.DataFrame, models: list[str], ref: str, seed: int) -> dict:
    actual = g["actual"].to_numpy(dtype=float)
    out: dict = {"n": int(len(g))}
    for name in models:
        pred = g[f"pred_{name}"].to_numpy(dtype=float)
        lo, hi = bootstrap_ci(actual, pred, seed=seed)
        out[name] = {"MdAPE": round(mdape(actual, pred), 2),
                     "ci": [round(lo, 2), round(hi, 2)]}
    diffs = {}
    for name in models:
        if name == ref:
            continue
        d, lo, hi = paired_diff_ci(actual, g[f"pred_{ref}"].to_numpy(dtype=float),
                                   g[f"pred_{name}"].to_numpy(dtype=float), seed=seed)
        diffs[name] = [round(d, 2), round(lo, 2), round(hi, 2)]
    out[f"diff_vs_{ref}"] = diffs
    return out


def summarize(frame: pd.DataFrame, models: list[str], ref: str) -> dict:
    res = {"diff_note": DIFF_NOTE, "overall": _group_summary(frame, models, ref, seed=0)}
    for t in pd.unique(frame["collateral_type"]):
        g = frame[frame["collateral_type"] == t]
        res[t] = _group_summary(g, models, ref, seed=0)
    return res


def score_bundle(bundle_path: Path, fresh: pd.DataFrame) -> pd.Series:
    from prepare_data import add_features, form_view
    from train_models import as_categorical, predict_prices

    b = joblib.load(bundle_path)
    f = add_features(form_view(fresh), b["reference"])
    x = f[b["features"]]
    p = predict_prices(b["models"], x, as_categorical(x, b["categories"]),
                       f["area_sqm"].to_numpy(dtype=float))
    ens = sum(b["weights"][n] * v for n, v in p.items())
    return pd.Series(ens, index=f.index)


def _split_pair(text: str, flag: str) -> tuple[str, str]:
    if "=" not in text:
        raise argparse.ArgumentTypeError(f"{flag} expects KEY=VALUE, got {text!r}")
    k, v = text.split("=", 1)
    return k.strip(), v.strip()


def _fmt_ci(d: dict) -> str:
    return f"{d['MdAPE']:.2f} [{d['ci'][0]:.2f}-{d['ci'][1]:.2f}]"


def _print_table(title: str, summary: dict, names: list[str]) -> None:
    print(f"\n== {title} ==  ({DIFF_NOTE})", flush=True)
    header = ["group", "n"] + names
    print(" | ".join(header), flush=True)
    for key, grp in summary.items():
        if not isinstance(grp, dict):
            continue
        row = [str(key), str(grp["n"])] + [_fmt_ci(grp[nm]) for nm in names]
        print(" | ".join(row), flush=True)


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--fresh-dir", required=True, type=Path)
    ap.add_argument("--fresh-date", required=True)
    ap.add_argument("--old-dir", action="append", required=True, type=Path)
    ap.add_argument("--extra", action="append", default=[])
    ap.add_argument("--bundle", action="append", required=True)
    ap.add_argument("--hybrid", action="append", default=[])
    ap.add_argument("--hybrid-default")
    ap.add_argument("--ref")
    ap.add_argument("--out", required=True, type=Path)
    args = ap.parse_args(argv)

    bundles: dict[str, Path] = {}
    for item in args.bundle:
        k, v = _split_pair(item, "--bundle")
        bundles[k] = Path(v)
    names = list(bundles)
    mapping = dict(_split_pair(h, "--hybrid") for h in args.hybrid)
    if mapping and not args.hybrid_default:
        ap.error("--hybrid-default is required when --hybrid is given")
    ref = args.ref or names[0]
    n_steps = 5 + len(names)
    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)

    # prepare_data reads OPENPLOT_EXTRA_DATA at import, so set it before importing it.
    os.environ["OPENPLOT_EXTRA_DATA"] = ";".join(args.extra)
    import prepare_data as pdmod
    from fit_clean import heldout_copies

    _check_fresh_date(args.fresh_date, list(args.extra), pdmod.SCRAPE_DATE)

    print(f"STEP 1/{n_steps} filter: keeping listings not seen in old folders", flush=True)
    fresh_new = out / "fresh_new"
    report = filter_new(args.fresh_dir, args.old_dir, fresh_new)

    fresh_entry = f"{fresh_new}|{args.fresh_date}"
    os.environ["OPENPLOT_EXTRA_DATA"] = ";".join(list(args.extra) + [fresh_entry])
    saved_extra = pdmod.EXTRA_DATA
    pdmod.EXTRA_DATA = pdmod._parse_extra_data(os.environ["OPENPLOT_EXTRA_DATA"])
    TARGET, clean, load_raw = pdmod.TARGET, pdmod.clean, pdmod.load_raw

    print(f"STEP 2/{n_steps} load and clean the full dataset with the fresh folder", flush=True)
    df, _ = clean(load_raw())
    fresh = df[df["snapshot"] == args.fresh_date]
    fresh = fresh[fresh["latitude"].notna()]
    print(f"  fresh rows with a pin: {len(fresh)}", flush=True)
    for t, n in fresh["collateral_type"].value_counts().items():
        print(f"    {t}: {n}", flush=True)

    # The joint load above dedupes fresh against old and can drop the old copy of a
    # repost, so reload the older rows alone to see every row a fresh listing repeats.
    print(f"STEP 3/{n_steps} reload older rows without the fresh folder", flush=True)
    fresh_resolved = fresh_new.resolve()
    try:
        pdmod.EXTRA_DATA = tuple(e for e in saved_extra
                                 if Path(e[0]).resolve() != fresh_resolved)
        old, _ = clean(load_raw())
    finally:
        pdmod.EXTRA_DATA = saved_extra
    old = old[old["snapshot"] != args.fresh_date]
    print(f"  older rows: {len(old)}", flush=True)

    print(f"STEP 4/{n_steps} match fresh rows against older rows (reposts)", flush=True)
    copy_of_old = heldout_copies(fresh, old)

    preds: dict[str, pd.Series] = {}
    for i, name in enumerate(names, start=5):
        print(f"STEP {i}/{n_steps} score bundle {name}", flush=True)
        preds[name] = score_bundle(bundles[name], fresh).reindex(fresh.index)

    frame = pd.DataFrame({
        "collateral_type": fresh["collateral_type"].to_numpy(),
        "district": fresh["district"].to_numpy(),
        "source": fresh["source"].to_numpy(),
        "actual": fresh[TARGET].to_numpy(dtype=float),
        "copy_of_old": copy_of_old.to_numpy(dtype=bool),
    })
    for name in names:
        frame[f"pred_{name}"] = preds[name].to_numpy(dtype=float)

    model_names = list(names)
    print(f"STEP {n_steps}/{n_steps} hybrid, summarize and write results", flush=True)
    if mapping:
        frame["pred_hybrid"] = hybrid_pick(
            frame["collateral_type"], {n: frame[f"pred_{n}"].to_numpy() for n in names},
            mapping, args.hybrid_default)
        model_names.append("hybrid")

    frame.to_csv(out / "fresh_preds.csv.gz", index=False, compression="gzip")

    all_summary = summarize(frame, model_names, ref)
    not_copies = summarize(frame[~frame["copy_of_old"]], model_names, ref)
    result = {
        "fresh_date": args.fresh_date,
        "filter": report,
        "rows": {"fresh": int(len(fresh)), "older": int(len(old)),
                 "by_type": {str(k): int(v) for k, v in
                             fresh["collateral_type"].value_counts().items()}},
        "all": all_summary,
        "not_copies": not_copies,
    }
    with open(out / "fresh_score.json", "w", encoding="utf-8") as fh:
        json.dump(_nan_to_none(result), fh, indent=2, ensure_ascii=False)

    _print_table("all rows", all_summary, model_names)
    _print_table("excluding reposts", not_copies, model_names)
    print(f"\nwrote {out / 'fresh_score.json'}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
