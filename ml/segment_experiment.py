"""Validation-only experiment: one global price model versus models trained separately
per segment (property type, zone, district). Compares them on the val fold only.

Only fit and val rows are used. The cal and test folds are never read. This script
never writes models/ensemble.joblib, metrics.json, cv_metrics.json or experiments.jsonl.
Its only output is models/segment_metrics.json (full run) or
models/segment_metrics.quick.json (--quick).

How to run (from the ml folder):
    .venv\\Scripts\\python segment_experiment.py --quick
    .venv\\Scripts\\python segment_experiment.py --variants per_type,per_zone
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from combo_experiment import paired_significance
from evaluate import BEST, CONFIGS, PRIMARY, VIEWS, _predict, load_split, make_models, pick_weights, prepare
from prepare_data import TARGET, log_ppsqm
from progress import Progress
from train_models import OUT, as_categorical, fit_all, metrics, type_weights

SEED = 42
MIN_SEGMENT_ROWS = 300
QUICK_MIN_SEGMENT_ROWS = 60
QUICK_FIT_ROWS = 20_000
MIN_BIAS_ROWS = 30
BIAS_TOLERANCE = 0.05

GLOBAL = "global"
SEGMENTED = ("per_type", "per_zone", "per_district")
VARIANTS = (GLOBAL,) + SEGMENTED
VARIANT_BY = {"per_type": "type", "per_zone": "zone", "per_district": "district"}
MODEL_NAMES = ("CatBoost", "LightGBM", "XGBoost")

PROTECTED_FILES = frozenset({"ensemble.joblib", "metrics.json", "cv_metrics.json",
                             "experiments.jsonl"})

BANGKOK = "กรุงเทพมหานคร"

# Bangkok uses the 6 BMA district groups (กลุ่มเขต). Other provinces map by province.
BKK_ZONES = {
    "bkk_central": ["ดุสิต", "พระนคร", "ป้อมปราบศัตรูพ่าย", "สัมพันธวงศ์", "ปทุมวัน", "ราชเทวี",
                    "พญาไท", "ห้วยขวาง", "ดินแดง"],
    "bkk_south": ["บางรัก", "สาทร", "บางคอแหลม", "ยานนาวา", "คลองเตย", "วัฒนา", "พระโขนง",
                  "บางนา", "สวนหลวง", "ประเวศ"],
    "bkk_north": ["จตุจักร", "บางซื่อ", "ลาดพร้าว", "หลักสี่", "ดอนเมือง", "สายไหม", "บางเขน",
                  "วังทองหลาง"],
    "bkk_east": ["บางกะปิ", "บึงกุ่ม", "สะพานสูง", "คันนายาว", "มีนบุรี", "คลองสามวา", "หนองจอก",
                 "ลาดกระบัง"],
    "thon_north": ["ธนบุรี", "คลองสาน", "บางกอกน้อย", "บางกอกใหญ่", "บางพลัด", "ตลิ่งชัน",
                   "ทวีวัฒนา"],
    "thon_south": ["ภาษีเจริญ", "บางแค", "หนองแขม", "บางบอน", "บางขุนเทียน", "ราษฎร์บูรณะ",
                   "ทุ่งครุ", "จอมทอง"],
}
BKK_DISTRICT_ZONE = {d: z for z, ds in BKK_ZONES.items() for d in ds}
PROVINCE_ZONE = {
    "นนทบุรี": "nonthaburi",
    "สมุทรปราการ": "samut_prakan",
    "ปทุมธานี": "pathum_thani",
    "นครปฐม": "west_vicinity",
    "สมุทรสาคร": "west_vicinity",
}


# --------------------------------------------------------------------------
# pure helpers (tested in test_segment_experiment.py)
# --------------------------------------------------------------------------
def _text(value) -> str | None:
    if value is None or (not isinstance(value, str) and pd.isna(value)):
        return None
    text = str(value).strip()
    return text or None


def normalise_district(name) -> str | None:
    """Strip whitespace and a leading 'เขต' or 'อำเภอ' prefix."""
    text = _text(name)
    if text is None:
        return None
    for prefix in ("เขต", "อำเภอ"):
        if text.startswith(prefix):
            text = text[len(prefix):].strip()
            break
    return text or None


def zone_of(province, district) -> str | None:
    """Zone name for a province/district pair, or None when it is not mapped."""
    prov = _text(province)
    if prov is None:
        return None
    if prov == BANGKOK:
        dist = normalise_district(district)
        return BKK_DISTRICT_ZONE.get(dist) if dist else None
    return PROVINCE_ZONE.get(prov)


def district_key(province, district) -> tuple[str, str] | None:
    prov, dist = _text(province), normalise_district(district)
    if dist == "อื่น ๆ":  # clean() folds rare districts into this pseudo-district
        return None
    return (prov, dist) if prov and dist else None


def segment_keys(frame: pd.DataFrame, by: str) -> list:
    """One segment key per row: a type string, a zone name, or (province, district).
    None means the row has no segment and always uses the global models."""
    if by == "type":
        return [_text(v) for v in frame["collateral_type"]]
    if by == "zone":
        return [zone_of(p, d) for p, d in zip(frame["province"], frame["district"])]
    if by == "district":
        return [district_key(p, d) for p, d in zip(frame["province"], frame["district"])]
    raise ValueError(f"unknown segmentation: {by!r}")


def group_indices(keys) -> dict:
    """Map each non-None key to the numpy array of row positions that carry it."""
    groups: dict = {}
    for i, key in enumerate(keys):
        if key is not None:
            groups.setdefault(key, []).append(i)
    return {k: np.asarray(v, dtype=int) for k, v in groups.items()}


def assemble(segment_keys, fit_counts: dict, seg_preds: dict, global_preds: dict,
             min_rows: int) -> tuple[dict, np.ndarray]:
    """Combine segment predictions with global fallbacks, in the original row order.

    segment_keys: one key per row (None = no segment).
    fit_counts:   fit rows per key.
    seg_preds:    key -> (row positions, {model: predictions for those rows}).
    global_preds: model -> predictions for every row.
    A row uses its segment's model only when that segment has at least min_rows fit
    rows and a prediction was supplied; every other row keeps the global prediction.
    Returns (predictions per model over all rows, boolean mask of fallback rows)."""
    out = {m: np.array(p, dtype=float, copy=True) for m, p in global_preds.items()}
    own = np.zeros(len(segment_keys), dtype=bool)
    for key, (idx, preds) in seg_preds.items():
        if fit_counts.get(key, 0) < min_rows:
            continue
        for i in idx:
            if segment_keys[i] != key:
                raise ValueError(f"row {i} is keyed {segment_keys[i]!r}, not {key!r}")
        for m in out:
            out[m][idx] = preds[m]
        own[idx] = True
    return out, ~own


def district_bias(y: np.ndarray, pred: np.ndarray, keys, min_rows: int = MIN_BIAS_ROWS) -> dict:
    """Per district with at least min_rows rows: median of actual/pred, and median APE.
    Summarises the spread of these medians across districts."""
    bias, mdapes = [], []
    ape = np.abs(pred - y) / y * 100
    for idx in group_indices(keys).values():
        if len(idx) < min_rows:
            continue
        bias.append(float(np.median(y[idx] / pred[idx])))
        mdapes.append(float(np.median(ape[idx])))
    if not bias:
        return {"districts": 0}
    bias_arr = np.asarray(bias)
    q = np.percentile(bias_arr, [5, 25, 50, 75, 95])
    m = np.percentile(np.asarray(mdapes), [5, 50, 95])
    return {
        "districts": len(bias),
        "median_ratio_q": dict(zip(("p5", "p25", "p50", "p75", "p95"), map(float, q))),
        "share_off_over_5pct": float(np.mean(np.abs(bias_arr - 1) > BIAS_TOLERANCE) * 100),
        "mdape_q": dict(zip(("p5", "p50", "p95"), map(float, m))),
    }


def output_path(quick: bool, variants: list[str] | None = None) -> Path:
    """The only file this script writes. Never one of PROTECTED_FILES.
    A run of a subset of variants gets its own file so runs do not overwrite each other."""
    stem = "segment_metrics"
    chosen = [v for v in (variants or []) if v != GLOBAL]
    if variants is not None and set(chosen) != set(VARIANTS) - {GLOBAL}:
        stem += "." + ("-".join(chosen) or GLOBAL)
    path = OUT / (stem + (".quick.json" if quick else ".json"))
    if path.name in PROTECTED_FILES:
        raise RuntimeError(f"refusing to write protected file {path.name}")
    return path


# --------------------------------------------------------------------------
# training and scoring
# --------------------------------------------------------------------------
def _model_steps(label: str) -> list[str]:
    """Progress step names fit_all creates for one model set, given its label."""
    return [f"{label}: train {name}" for name in MODEL_NAMES]


def build_step_list(global_label: str, plans: dict) -> list[str]:
    """Every Progress step the run starts, in order, after the load step.
    prepare() starts its two build steps itself, so they must be listed too."""
    steps = ["load + clean", "build fit frame", "build val views"]
    steps += _model_steps(global_label)
    steps += [f"{GLOBAL}: pick weights", f"{GLOBAL}: score val"]
    for v, plan in plans.items():
        for item in plan:
            steps += _model_steps(item["label"])
        steps += [f"{v}: pick weights", f"{v}: score val"]
    return steps


def _key_text(key) -> str:
    return "/".join(key) if isinstance(key, tuple) else str(key)


def plan_variant(variant: str, fit_raw: pd.DataFrame, min_rows: int) -> list[dict]:
    """Segments that will get their own models, with their progress labels."""
    keys = segment_keys(fit_raw, VARIANT_BY[variant])
    counts = Counter(k for k in keys if k is not None)
    plan = []
    for key in sorted(counts, key=str):
        n = counts[key]
        if n < min_rows:
            continue
        plan.append({"key": key, "rows": n,
                     "label": f"{variant} {_key_text(key)} ({n:,} rows)"})
    return plan


def _train_set(label: str, frame: pd.DataFrame, features: list, categories: dict,
               quick: bool, progress: Progress) -> dict:
    x = frame[features]
    models = make_models(quick)
    fit_all(models, x, as_categorical(x, categories), log_ppsqm(frame), progress=progress,
            prefix=f"{label}: ",
            sample_weight=type_weights(frame["collateral_type"], CONFIGS[BEST].type_weight_power))
    return models


def _score(name: str, pred_by_view: dict, views: dict, y: dict, progress: Progress,
           n_boot: int, ref_ape: np.ndarray | None) -> tuple[dict, np.ndarray]:
    progress.start(f"{name}: pick weights")
    weights = pick_weights(pred_by_view["click"], y["click"])
    progress.done()

    progress.start(f"{name}: score val")
    blend = {v: sum(weights[m] * pred_by_view[v][m] for m in weights) for v in VIEWS}
    click = views["click"]
    yc, pc = y["click"], blend["click"]
    ape = np.abs(pc - yc) / yc * 100

    type_keys = segment_keys(click, "type")
    zone_keys = segment_keys(click, "zone")
    per_type = {t: {"rows": len(idx), **{k: v for k, v in metrics(yc[idx], pc[idx]).items()
                                         if k in ("MdAPE", "Within_10Pct", "Within_20Pct")}}
                for t, idx in group_indices(type_keys).items()}
    per_zone = {}
    for z, idx in group_indices(zone_keys).items():
        per_zone[z] = {"rows": len(idx), "MdAPE": metrics(yc[idx], pc[idx])["MdAPE"]}
    unknown = np.array([k is None for k in zone_keys])
    if unknown.any():
        per_zone["unknown"] = {"rows": int(unknown.sum()),
                               "MdAPE": metrics(yc[unknown], pc[unknown])["MdAPE"]}

    district_keys = segment_keys(click, "district")
    result = {
        "views": {v: {"rows": len(y[v]), **metrics(y[v], blend[v])} for v in VIEWS},
        "click_per_type": per_type,
        "click_per_zone": per_zone,
        "district_bias": district_bias(yc, pc, district_keys),
        "significance_vs_global": (None if ref_ape is None
                                   else paired_significance(ape, ref_ape, n_boot=n_boot)),
        "weights": weights,
    }
    progress.done()
    return result, ape


def _count_unknown(keys) -> int:
    return sum(1 for k in keys if k is None)


def run(variants: list[str], quick: bool, stream=sys.stdout, on_variant=None) -> dict:
    started = time.monotonic()
    config = CONFIGS[BEST]
    min_rows = QUICK_MIN_SEGMENT_ROWS if quick else MIN_SEGMENT_ROWS
    n_boot = 200 if quick else 1000

    # Step list grows once the segments are known; Progress numbers steps by len(steps).
    progress = Progress(["load + clean"], stream=stream)
    train_all, _ = load_split(progress)
    scope = train_all[train_all.fold.isin(["fit", "val"])]
    unmapped = {
        "provinces": sorted(p for p in {_text(p) for p in scope["province"]}
                            if p and p != BANGKOK and p not in PROVINCE_ZONE),
        "bangkok_districts": sorted(d for d in {normalise_district(d) for d in
                                                scope.loc[scope.province == BANGKOK, "district"]}
                                    if d and d not in BKK_DISTRICT_ZONE),
        "rows_without_zone": _count_unknown(segment_keys(scope, "zone")),
    }
    fit_rows_available = int((train_all.fold == "fit").sum())
    if quick:
        fit = train_all[train_all.fold == "fit"].sample(
            n=min(QUICK_FIT_ROWS, fit_rows_available), random_state=SEED)
        train_all = pd.concat([fit, train_all[train_all.fold != "fit"]])
    fit_raw = train_all[train_all.fold == "fit"]

    plans = {v: plan_variant(v, fit_raw, min_rows) for v in variants if v != GLOBAL}
    steps = build_step_list(f"{GLOBAL} ({len(fit_raw):,} rows)", plans)
    progress.steps.extend(steps[1:])  # "load + clean" is already listed

    prep = prepare(config, progress, train_all=train_all)
    features, categories = prep["features"], prep["categories"]
    fit_frame, views = prep["fit_frame"], prep["val_views"]
    y = {v: views[v][TARGET].to_numpy(dtype=float) for v in VIEWS}

    t0 = time.monotonic()
    global_models = _train_set(f"{GLOBAL} ({len(fit_frame):,} rows)", fit_frame, features,
                               categories, quick, progress)
    global_train_seconds = round(time.monotonic() - t0, 1)
    global_pred = {v: _predict(global_models, views[v], features, categories) for v in VIEWS}

    results = {}
    t0 = time.monotonic()
    results[GLOBAL], global_ape = _score(GLOBAL, global_pred, views, y, progress, n_boot, None)
    results[GLOBAL].update({"models_trained": len(MODEL_NAMES),
                            "train_seconds": global_train_seconds,
                            "seconds": round(global_train_seconds + time.monotonic() - t0, 1),
                            "fallback_rows": {}})
    if on_variant:
        on_variant({"partial": True, "variants": results})

    for v in variants:
        if v == GLOBAL:
            continue
        t0 = time.monotonic()
        by = VARIANT_BY[v]
        fit_groups = group_indices(segment_keys(fit_frame, by))
        fit_counts = {k: len(idx) for k, idx in fit_groups.items()}
        seg_models = {}
        for item in plans[v]:
            if item["key"] not in fit_groups:
                continue
            idx = fit_groups[item["key"]]
            seg_models[item["key"]] = _train_set(item["label"], fit_frame.iloc[idx], features,
                                                 categories, quick, progress)
        train_seconds = round(time.monotonic() - t0, 1)

        pred_by_view, fallback = {}, {}
        for view in VIEWS:
            keys = segment_keys(views[view], by)
            groups = group_indices(keys)
            seg_preds = {k: (groups[k], _predict(seg_models[k], views[view].iloc[groups[k]],
                                                 features, categories))
                         for k in seg_models if k in groups}
            pred_by_view[view], fallback[view] = assemble(keys, fit_counts, seg_preds,
                                                          global_pred[view], min_rows)

        res, _ = _score(v, pred_by_view, views, y, progress, n_boot, global_ape)
        res.update({
            "models_trained": len(seg_models) * len(MODEL_NAMES),
            "segments": {"fit_segments": len(fit_counts), "own_model": len(seg_models),
                         "below_min_rows": sum(1 for c in fit_counts.values() if c < min_rows),
                         "min_rows": min_rows},
            "fallback_rows": {view: int(fallback[view].sum()) for view in VIEWS},
            "click_rows_without_segment": _count_unknown(segment_keys(views["click"], by)),
            "train_seconds": train_seconds,
            "seconds": round(time.monotonic() - t0, 1),
        })
        results[v] = res
        if on_variant:
            on_variant({"partial": True, "variants": results})

    return {
        "protocol": {
            "date": datetime.now().date().isoformat(),
            "config": BEST,
            "iterations": 200 if quick else 2000,
            "seed": SEED,
            "quick": quick,
            "features": features,
            "fit_rows_used": len(fit_frame),
            "fit_rows_available": fit_rows_available,
            "val_rows": {v: len(views[v]) for v in VIEWS},
            "min_segment_rows": min_rows,
            "bootstrap_n": n_boot,
            "primary_view": PRIMARY,
            "variants": list(results),
        },
        "unmapped": unmapped,
        "variants": results,
        "total_seconds": round(time.monotonic() - started, 1),
    }


# --------------------------------------------------------------------------
# output
# --------------------------------------------------------------------------
def _jsonable(obj):
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating,)):
        return float(obj)
    if isinstance(obj, np.ndarray):
        return obj.tolist()
    raise TypeError(f"not JSON serialisable: {type(obj).__name__}")


def print_summary(result: dict) -> None:
    g = result["variants"][GLOBAL]
    print(f"\n{'variant':<14}{'click MdAPE':>13}{'click R2':>10}{'drop MdAPE':>12}"
          f"{'list MdAPE':>12}{'d click vs global':>19}{'p':>9}")
    for name, r in result["variants"].items():
        c, d, l = r["views"]["click"], r["views"]["dropdown"], r["views"]["listing"]
        delta = c["MdAPE"] - g["views"]["click"]["MdAPE"]
        sig = r["significance_vs_global"]
        p = "-" if sig is None or sig["wilcoxon_p"] is None else f"{sig['wilcoxon_p']:.4f}"
        print(f"{name:<14}{c['MdAPE']:>12.2f}%{c['R2']:>10.4f}{d['MdAPE']:>11.2f}%"
              f"{l['MdAPE']:>11.2f}%{delta:>+18.2f}{p:>9}")
    print("\nfallback and segment counts:")
    for name, r in result["variants"].items():
        if name == GLOBAL:
            continue
        seg = r["segments"]
        fb = r["fallback_rows"]
        print(f"  {name}: own models {seg['own_model']}/{seg['fit_segments']} "
              f"(below {seg['min_rows']} rows: {seg['below_min_rows']}); "
              f"val rows on global fallback click={fb['click']:,} dropdown={fb['dropdown']:,} "
              f"listing={fb['listing']:,}; click rows without segment="
              f"{r['click_rows_without_segment']:,}")
    um = result["unmapped"]
    print(f"\nunmapped provinces: {um['provinces']}")
    print(f"unmapped Bangkok districts: {um['bangkok_districts']}")
    print(f"fit+val rows without a zone: {um['rows_without_zone']:,}")
    print(f"\ntotal runtime: {result['total_seconds']:.1f}s")


def main(argv: list[str] | None = None) -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--quick", action="store_true",
                        help="200 trees, 20,000 fit rows, 60-row minimum segment, seed 42")
    parser.add_argument("--variants", default=",".join(VARIANTS),
                        help="comma list of: " + ", ".join(VARIANTS) + " (global always runs)")
    args = parser.parse_args(argv)

    chosen = [v.strip() for v in args.variants.split(",") if v.strip()]
    bad = [v for v in chosen if v not in VARIANTS]
    if bad:
        parser.error(f"unknown variant(s): {bad}")
    ordered = [v for v in VARIANTS if v in chosen or v == GLOBAL]

    path = output_path(args.quick, ordered)
    path.parent.mkdir(parents=True, exist_ok=True)

    def save_partial(partial: dict) -> None:
        path.write_text(json.dumps(partial, ensure_ascii=False, indent=2, default=_jsonable),
                        encoding="utf-8")
        print(f"\n(saved partial results to {path.name})")

    result = run(ordered, args.quick, on_variant=save_partial)
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=_jsonable),
                    encoding="utf-8")
    print_summary(result)
    print(f"\nwrote {path}")


if __name__ == "__main__":
    main()
