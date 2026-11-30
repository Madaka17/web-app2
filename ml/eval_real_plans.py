"""Real-plan evaluation of the plan OCR hints.

Offline (default, free, no model call): for each page image, run plan_ocr.read_lines and the
dimension reader. Print the x and y segments and totals, the labels kept and dropped, and the
hint paragraph. --truth is not needed here.

Live (--live, paid, capped): for each plan and run, two model reads through read_plan:
  ai      ocr returns no lines, so the model reads the plan alone
  ai+dims ocr is plan_ocr.read_lines, so the model also gets the dimension hints
Each call costs about COST_PER_CALL. The total is capped at MAX_CALLS and failed calls are never
retried. Results are written after each plan.

Usage:
  python eval_real_plans.py --plans DIR                       (offline)
  python eval_real_plans.py --plans DIR --truth FILE --runs 2 --live
"""
from __future__ import annotations

import argparse
import functools
import json
import os
import statistics
import time
from pathlib import Path

import plan_dims as pd
import plan_ocr
import plan_reader as pr
import plan_text

COST_PER_CALL = 0.02
MAX_CALLS = 16
MAX_RUNS = 2
PLAN_PREFIX = "upload_"
# Outdoor areas, matched as substrings of the room name. Returned rooms with these names are
# left out when scoring indoor-only error. ซักล้าง (laundry) is outdoor, as truth.json marks it;
# the truth side of indoor error uses each room's own kind field.
OUTDOOR_KEYWORDS = ("จอด", "เฉลียง", "ระเบียง", "ลาน", "ซักล้าง")


MAKE_UPLOAD_PAGES = {"qry533": 10, "e72gbs": 10, "yeds9c": 10, "juad4t": 10}
RENDER_SCALE = 3.0
UPLOAD_LONG_EDGE = 3200  # src/lib/planApi.ts LONG_EDGE
UPLOAD_QUALITY = 85      # the browser's JPEG q0.85


def make_uploads(pdf_dir: Path, out_dir: Path, pages: dict[str, int] | None = None) -> list[Path]:
    """Render each named PDF page the way the browser does before upload.

    The page is rendered at RENDER_SCALE, flattened onto white, scaled so the long edge is at
    most UPLOAD_LONG_EDGE (never enlarged) and saved as JPEG at UPLOAD_QUALITY. Writes
    upload_<name>.jpg into out_dir and returns the paths.
    """
    import pypdfium2 as pdfium
    from PIL import Image

    pages = MAKE_UPLOAD_PAGES if pages is None else pages
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for name, index in pages.items():
        doc = pdfium.PdfDocument(str(pdf_dir / f"{name}.pdf"))
        try:
            rendered = doc[index].render(scale=RENDER_SCALE).to_pil().convert("RGBA")
        finally:
            doc.close()
        flat = Image.new("RGBA", rendered.size, (255, 255, 255, 255))
        flat = Image.alpha_composite(flat, rendered).convert("RGB")
        w, h = flat.size
        scale = min(1.0, UPLOAD_LONG_EDGE / max(w, h))
        if scale < 1.0:
            flat = flat.resize((round(w * scale), round(h * scale)), Image.Resampling.LANCZOS)
        path = out_dir / f"upload_{name}.jpg"
        flat.save(path, "JPEG", quality=UPLOAD_QUALITY)
        written.append(path)
    return written


def is_outdoor(name: str) -> bool:
    return any(k in name for k in OUTDOOR_KEYWORDS)


def area(rooms: list[dict]) -> float:
    return sum(float(r["width_m"]) * float(r["length_m"]) for r in rooms)


def total_error_pct(returned: list[dict], truth: list[dict]) -> float | None:
    """Absolute % error of the summed room area against all truth rooms."""
    t = area(truth)
    return abs(area(returned) - t) / t * 100 if t else None


def indoor_error_pct(returned: list[dict], truth: list[dict]) -> float | None:
    """Same, with outdoor truth rooms removed and outdoor-named returned rooms removed."""
    t = area([r for r in truth if r.get("kind") == "indoor"])
    kept = [r for r in returned if not is_outdoor(str(r.get("name", "")))]
    return abs(area(kept) - t) / t * 100 if t else None


def room_errors(returned: list[dict], truth: list[dict]) -> list[float]:
    """Area error % for each truth room that has a returned room with a matching name."""
    errors, used = [], set()
    for t in truth:
        ta = float(t["width_m"]) * float(t["length_m"])
        for i, r in enumerate(returned):
            if i in used or not plan_text.loose_match(t["name"], str(r.get("name", ""))):
                continue
            used.add(i)
            ra = float(r["width_m"]) * float(r["length_m"])
            if ta:
                errors.append(abs(ra - ta) / ta * 100)
            break
    return errors


def score(returned: list[dict], truth: list[dict]) -> dict:
    return {"total_err": total_error_pct(returned, truth),
            "indoor_err": indoor_error_pct(returned, truth),
            "room_errors": room_errors(returned, truth)}


def _mean(xs):
    return statistics.fmean(xs) if xs else None


def summarize(results: list[dict]) -> dict:
    out = {}
    for mode in ("ai", "ai+dims"):
        rows = [r for r in results if r["mode"] == mode]
        ok = [r for r in rows if "error" not in r]
        pooled = [e for r in ok for e in r["room_errors"]]
        per_plan = {}
        spread = []
        for plan in sorted({r["plan"] for r in ok}):
            runs = {r["run"]: r["total_err"] for r in ok if r["plan"] == plan and r["total_err"] is not None}
            if runs:
                per_plan[plan] = _mean(list(runs.values()))
            if 1 in runs and 2 in runs:
                spread.append(abs(runs[1] - runs[2]))
        out[mode] = {
            "calls": len(rows),
            "errors": len(rows) - len(ok),
            "mean_total_err": _mean([r["total_err"] for r in ok if r["total_err"] is not None]),
            "mean_indoor_err": _mean([r["indoor_err"] for r in ok if r["indoor_err"] is not None]),
            "median_room_err": statistics.median(pooled) if pooled else None,
            "per_plan_mean_total_err": per_plan,
            "run_spread_total_err": _mean(spread),
        }
    return out


def plan_files(folder: Path) -> list[tuple[str, Path]]:
    """(name, path) for each upload_<name>.jpg in folder, sorted by name."""
    return [(p.stem[len(PLAN_PREFIX):], p) for p in sorted(folder.glob(f"{PLAN_PREFIX}*.jpg"))]


def check_budget(plans: int, runs: int) -> int:
    """Print the planned call count and cost. Exit if runs or the call count is out of bounds."""
    if not 1 <= runs <= MAX_RUNS:
        raise SystemExit(f"--runs must be 1 or {MAX_RUNS}")
    calls = plans * runs * 2
    print(f"planned calls: {calls} (about ${calls * COST_PER_CALL:.2f} at ${COST_PER_CALL:.2f}/call; cap {MAX_CALLS})")
    if calls > MAX_CALLS:
        raise SystemExit(f"refused: {calls} calls is over the cap of {MAX_CALLS}")
    return calls


def _write(out: Path, results: list[dict]) -> None:
    out.write_text(json.dumps({"results": results, "summary": summarize(results)},
                              ensure_ascii=False, indent=1), encoding="utf-8")


def run_live(plans: list[tuple[str, bytes]], truths: dict, runs: int, out: Path,
             reader=pr.read_plan, ocr=plan_ocr.read_lines) -> list[dict]:
    """Paid reads. truths maps plan name to its rooms. Returns the result rows."""
    # The budget counts every plan given, including plans with no truth entry, which are skipped
    # below. That is conservative: it can refuse a run that would have cost less.
    check_budget(len(plans), runs)
    pr.load_env()
    if not os.environ.get("TOKENME_API_KEY", "").strip():
        raise SystemExit("TOKENME_API_KEY is not set; no calls were made")
    results: list[dict] = []
    modes = (("ai", lambda b: []), ("ai+dims", ocr))
    for name, image in plans:
        truth = truths.get(name)
        if truth is None:
            print(f"{name}: no truth entry, skipped")
            continue
        for run in range(1, runs + 1):
            for mode, ocr_fn in modes:
                row = {"plan": name, "mode": mode, "run": run}
                try:
                    answer = reader(image, "image/jpeg", ocr=ocr_fn)
                    row.update(score(answer.get("rooms", []), truth))
                except Exception as e:  # one failed call never stops the run, and is never retried
                    row["error"] = str(getattr(e, "code", type(e).__name__))
                results.append(row)
                print(f"{name} {mode} run {run}: " + ("error " + row["error"] if "error" in row
                                                       else f"total {row['total_err']:.1f}%"))
        _write(out, results)
    return results


def _fmt(values: list[float]) -> str:
    return " | ".join(f"{v:.2f}" for v in values) if values else "(none)"


def crop_decision(box, w: float, h: float) -> str:
    """How read_plan will treat the page: crop to the floor-plan box, or send the full page."""
    if box is None:
        return "none (one drawing or no clear split)"
    frac = (box[2] - box[0]) * (box[3] - box[1]) / (w * h)
    if frac >= pr.CROP_MAX_AREA_FRAC:
        return f"none (box covers {frac:.0%} of the page)"
    return f"floor plan {[round(v) for v in box]}, {frac:.0%} of the page"


def run_offline(plans: list[tuple[str, Path]], ocr=None) -> None:
    # The plan path's settings: full resolution, up to OCR_MAX_SIDE.
    ocr = ocr or functools.partial(plan_ocr.read_lines, max_side=pr.OCR_MAX_SIDE, timeout_s=60.0)
    for name, path in plans:
        image = path.read_bytes()
        started = time.monotonic()
        try:
            lines = ocr(image)
        except Exception as e:
            print(f"== {name}: OCR failed ({type(e).__name__}: {e})")
            continue
        elapsed = time.monotonic() - started
        para, info = pr.ocr_paragraph(image, lines, pr.ocr_hints(lines))
        s = info["summary"]
        print(f"== {name}: {len(lines)} OCR lines, {len(info['dims'])} dimension numbers, OCR {elapsed:.2f} s")
        for axis, label in (("x", "x (left to right)"), ("y", "y (top to bottom)")):
            a = s[axis]
            print(f"   {label}: total {a['total']}  outer {a['outer']}  segments {_fmt(a['segments'])}")
            for i, c in enumerate(a["chains"], 1):
                print(f"     chain {i} at {c['position']}: {_fmt(c['values'])}  (sum {c['sum']:.2f})")
        print(f"   labels kept {len(info['labels'])}, dropped {info['labels_dropped']}")
        print(f"   hint: {para}")
        w, h = pr._image_size(image, lines)
        print(f"   crop: {crop_decision(pd.floor_plan_bbox(lines, w, h), w, h)}")


def main(argv=None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--plans", type=Path, help="folder of upload_<name>.jpg page images")
    p.add_argument("--truth", type=Path, help="JSON list of {name, stated_m2, rooms}; required with --live")
    p.add_argument("--runs", type=int, default=1, help="1 or 2 (live only)")
    p.add_argument("--live", action="store_true", help="make paid model calls")
    p.add_argument("--out", type=Path, default=Path("real_plans_eval.json"), help="live results file")
    p.add_argument("--make-uploads", nargs=2, type=Path, metavar=("PDF_DIR", "OUT_DIR"),
                   help="render the pages in MAKE_UPLOAD_PAGES as browser-style upload_<name>.jpg files, then exit")
    args = p.parse_args(argv)
    if args.make_uploads:
        pdf_dir, out_dir = args.make_uploads
        for path in make_uploads(pdf_dir, out_dir):
            print(f"wrote {path}")
        return
    if args.plans is None:
        p.error("--plans is required (or use --make-uploads)")
    plans = plan_files(args.plans)
    if not plans:
        raise SystemExit(f"no upload_*.jpg files in {args.plans}")
    if not args.live:
        run_offline(plans)
        return
    if args.truth is None:
        raise SystemExit("--live needs --truth")
    entries = json.loads(args.truth.read_text(encoding="utf-8"))
    truths = {e["name"]: e["rooms"] for e in entries}
    run_live([(name, path.read_bytes()) for name, path in plans], truths, args.runs, args.out)


if __name__ == "__main__":
    main()
