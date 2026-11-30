"""OCR read-rate eval on synthetic floor plans (no live AI calls).

For each of 8 variants (vertical room dims x font 14/22 px x clean/degraded),
renders n plans with known answers, runs plan_ocr.read_lines on each and
reports how often the truth labels are read. Layout collisions (labels that
spill out of their room or overlap another label) are counted separately, so
layout failures are not mistaken for OCR failures.

Usage: python eval_plan_ocr.py [--n 40] [--live K | --live-hard K]
  --live K runs only the live comparison (AI-only vs AI+OCR) on K <= 2 plans,
  which costs 2 model calls per plan. Calls are never retried.
  --live-hard K runs the same comparison on K <= 5 plans without per-room
  W x L labels (18 px font, 1 and 2 floors alternating), about $0.04 per plan.
"""
import argparse
import io
import json
import os
import re
import statistics
import sys
import time
from pathlib import Path

import make_test_plans as mtp
import plan_ocr
import plan_reader
from plan_reader import PlanError
from plan_text import loose_match

RESULTS_PATH = Path(__file__).resolve().parent / "train_logs" / "plan_ocr_eval.json"
LIVE_CAP = 2
LIVE_BASE_SEED = 1000
LIVE_SPACING_S = 2.0
HARD_CAP = 5
HARD_BASE_SEED = 2000
COST_PER_CALL_USD = 0.02
HIGH_CONF = 0.90
STRICT_DIM = re.compile(
    r"^\s*(\d{1,2}[.,]\d{1,2})\s*[xX×*]\s*(\d{1,2}[.,]\d{1,2})\s*(ม\.?|m\.?)?\s*$"
)
NUMBER = re.compile(r"\d+\.\d+")


def _norm_dims(text: str) -> str:
    """Comma to dot, x-like marks to x, and no whitespace."""
    t = text.replace(",", ".").replace("×", "x").replace("X", "x").replace("*", "x")
    return "".join(t.split())


def line_has_both(lines, a: str, b: str) -> bool:
    """True if some OCR line contains a and then b, in that order."""
    for line in lines:
        numbers = NUMBER.findall(_norm_dims(line["text"]))
        for i, value in enumerate(numbers):
            if value == a and b in numbers[i + 1:]:
                return True
    return False


def line_has_high_conf_dim(lines, a: str, b: str) -> bool:
    """True if a line with confidence >= 0.90 matches the strict regex and reads (a, b) in order."""
    for line in lines:
        if line["confidence"] < HIGH_CONF:
            continue
        m = STRICT_DIM.match(line["text"])
        if m and m.group(1).replace(",", ".") == a and m.group(2).replace(",", ".") == b:
            return True
    return False


def line_has_name(lines, name: str) -> bool:
    """Strict: exact match after whitespace removal."""
    target = "".join(name.split())
    return any("".join(line["text"].split()) == target for line in lines)


def name_hits(truth: dict, lines) -> list[tuple[bool, bool]]:
    """(strict match, marks_ok) for each room name in the truth, in room order."""
    ok = {lab["room"]: lab["marks_ok"] for lab in truth["labels"] if lab["kind"] == "room_name"}
    return [(line_has_name(lines, room["name"]), ok.get(index, False))
            for index, room in enumerate(truth["rooms"])]


def line_has_name_loose(lines, name: str) -> bool:
    """Tolerant: see plan_text.loose_match (Thai marks dropped, substring or similar)."""
    return any(loose_match(name, line["text"]) for line in lines)


def _rate(hits: int, total: int) -> float:
    return hits / total if total else 0.0


def _png_bytes(img) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


UPLOAD_MAX_SIDE = 1600
UPLOAD_JPEG_Q = 85


def upload_sim_bytes(data: bytes) -> bytes:
    """The frontend's upload transform: long edge <= 1600 px, JPEG q85, white behind transparency."""
    from PIL import Image

    img = Image.open(io.BytesIO(data))
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        base = Image.new("RGB", rgba.size, (255, 255, 255))
        base.paste(rgba, mask=rgba.getchannel("A"))
        img = base
    else:
        img = img.convert("RGB")
    img.thumbnail((UPLOAD_MAX_SIDE, UPLOAD_MAX_SIDE), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=UPLOAD_JPEG_Q)
    return buf.getvalue()


def eval_variant(vertical: bool, font_px: int, degrade: bool, n: int, *,
                 preproc: str = plan_ocr.DEFAULT_PREPROC, upload_sim: bool = False) -> dict:
    floor_total = floor_hits = hi_hits = 0
    room_total = room_hits = 0
    name_total = name_strict = name_loose = 0
    ok_total = ok_strict = 0
    collisions = 0
    seconds = []
    for seed in range(n):
        floors = 1 + seed % 2
        img, truth = mtp.make_plan(seed, floors=floors, vertical_dims=vertical,
                                   font_px=font_px, degrade=degrade)
        collisions += truth["layout_collisions"]
        data = _png_bytes(img)
        if upload_sim:
            data = upload_sim_bytes(data)
        start = time.perf_counter()
        lines = plan_ocr.read_lines(data, preproc=preproc)
        seconds.append(time.perf_counter() - start)

        for floor in truth["floor_sizes"]:
            a, b = f'{floor["width_m"]:.2f}', f'{floor["length_m"]:.2f}'
            floor_total += 1
            floor_hits += line_has_both(lines, a, b)
            hi_hits += line_has_high_conf_dim(lines, a, b)
        for room in truth["rooms"]:
            a, b = f'{room["width_m"]:.2f}', f'{room["length_m"]:.2f}'
            room_total += 1
            room_hits += line_has_both(lines, a, b)
            name_total += 1
            name_loose += line_has_name_loose(lines, room["name"])
        for strict, ok in name_hits(truth, lines):
            name_strict += strict
            ok_total += ok
            ok_strict += strict and ok

    return {
        "vertical_dims": vertical,
        "font_px": font_px,
        "degrade": degrade,
        "plans": n,
        "floor_dim_read": _rate(floor_hits, floor_total),
        "floor_dim_hiconf": _rate(hi_hits, floor_total),
        "room_dim_read": _rate(room_hits, room_total),
        "room_name_strict": _rate(name_strict, name_total),
        "marks_ok_names": ok_total,
        "room_name_strict_marks_ok": _rate(ok_strict, ok_total) if ok_total else None,
        "room_name_tolerant": _rate(name_loose, name_total),
        "layout_collisions": collisions,
        "s_per_img": statistics.fmean(seconds) if seconds else 0.0,
    }


def results_path(preproc: str, upload_sim: bool) -> Path:
    """The default run keeps the baseline file; other settings get their own file."""
    if preproc == plan_ocr.DEFAULT_PREPROC and not upload_sim:
        return RESULTS_PATH
    suffix = f"_{preproc}" + ("_upload" if upload_sim else "")
    return RESULTS_PATH.with_name(f"plan_ocr_eval{suffix}.json")


def total_area(rooms) -> float:
    return sum(r["width_m"] * r["length_m"] for r in rooms)


def area_error(returned_total: float, truth_total: float):
    """|returned - truth| / truth as a fraction, or None when the truth is empty."""
    if not truth_total:
        return None
    return abs(returned_total - truth_total) / truth_total


def match_rooms(truth_rooms, returned_rooms) -> list[tuple[int, int]]:
    """Greedy one-to-one pairs (truth index, returned index), in truth order."""
    used: set[int] = set()
    pairs = []
    for ti, truth in enumerate(truth_rooms):
        for ri, got in enumerate(returned_rooms):
            if ri not in used and loose_match(truth["name"], got["name"]):
                used.add(ri)
                pairs.append((ti, ri))
                break
    return pairs


def room_errors(truth_rooms, returned_rooms) -> dict:
    """Per-room area errors (fractions) over matched rooms, and their median."""
    pairs = match_rooms(truth_rooms, returned_rooms)
    errors = []
    for ti, ri in pairs:
        truth_area = truth_rooms[ti]["width_m"] * truth_rooms[ti]["length_m"]
        if truth_area <= 0:
            continue
        got = returned_rooms[ri]["width_m"] * returned_rooms[ri]["length_m"]
        errors.append(abs(got - truth_area) / truth_area)
    median = statistics.median(errors) if errors else None
    return {"matched": len(pairs), "median_err": median, "errors": errors}


def _pct(fraction):
    return None if fraction is None else round(100 * fraction, 2)


def score(truth: dict, result: dict) -> dict:
    """Metrics for one read against its truth; percentages rounded to 2 dp."""
    returned = result.get("rooms", [])
    truth_rooms = truth["rooms"]
    rooms = room_errors(truth_rooms, returned)
    sources = result.get("sources", {})
    return {
        "area_err_pct": _pct(area_error(total_area(returned), total_area(truth_rooms))),
        "rooms_returned": len(returned),
        "rooms_truth": len(truth_rooms),
        "matched": rooms["matched"],
        "median_room_err_pct": _pct(rooms["median_err"]),
        "sources_floor_sizes": sources.get("floor_sizes"),
        "sources": sources,
    }


def hard_plan_mix(k: int) -> list[dict]:
    """Plans for --live-hard: seeds 2000.., even seed one floor, odd seed two floors."""
    return [{"seed": seed, "floors": 1 if seed % 2 == 0 else 2, "vertical_dims": False,
             "font_px": 18, "degrade": False, "room_dims": False}
            for seed in range(HARD_BASE_SEED, HARD_BASE_SEED + k)]


def live_plan_mix(k: int) -> list[dict]:
    """Plans for --live: seeds 1000.., one floor, font 22, no degrade."""
    return [{"seed": seed, "floors": 1, "vertical_dims": False,
             "font_px": 22, "degrade": False, "room_dims": True}
            for seed in range(LIVE_BASE_SEED, LIVE_BASE_SEED + k)]


def run_live(k: int, *, read, pause, on_plan=None) -> list[dict]:
    """AI-only then AI+OCR on each of K plans. One call per attempt, never retried."""
    return run_live_plans(live_plan_mix(k), read=read, pause=pause, on_plan=on_plan)


def run_live_plans(plans: list[dict], *, read, pause, on_plan=None) -> list[dict]:
    """AI-only then AI+OCR on each plan (plan = make_plan kwargs with a seed).
    Any exception is recorded on its run and the run goes on. on_plan(records)
    runs after each plan so paid results are saved as they arrive."""
    records = []
    calls = 0
    for plan in plans:
        params = {key: value for key, value in plan.items() if key != "seed"}
        seed = plan["seed"]
        img, truth = mtp.make_plan(seed, **params)
        png = _png_bytes(img)
        record = {"seed": seed, "params": params,
                  "truth": {"rooms": truth["rooms"], "floor_sizes": truth["floor_sizes"]},
                  "runs": []}
        modes = (("ai", {"ocr": lambda b: []}), ("ai+ocr", {"ocr": plan_ocr.read_lines}))
        for mode, kwargs in modes:
            if calls:
                pause(LIVE_SPACING_S)
            calls += 1
            try:
                result = read(png, "image/png", **kwargs)
                run = {"seed": seed, "mode": mode, "error": None,
                       "metrics": score(truth, result), "raw": result}
            except PlanError as e:
                run = {"seed": seed, "mode": mode, "error": e.code,
                       "metrics": None, "raw": None}
            except Exception as e:  # keep the earlier paid calls; still never retried
                run = {"seed": seed, "mode": mode,
                       "error": f"exception: {type(e).__name__}: {e}",
                       "metrics": None, "raw": None}
            record["runs"].append(run)
        records.append(record)
        if on_plan is not None:
            on_plan(records)
    return records


def write_results(path: Path, updates: dict) -> None:
    """Merge updates into the JSON file at path, keeping keys not named in updates."""
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    data.update(updates)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def live_summary(records: list[dict]) -> dict:
    """Per mode: mean area error % over plans, and median matched-room error %
    pooled over every matched room of every plan. Errored runs are left out."""
    summary = {}
    for mode in ("ai", "ai+ocr"):
        runs = [(rec, run) for rec in records for run in rec["runs"]
                if run["mode"] == mode and run["metrics"] is not None]
        areas = [run["metrics"]["area_err_pct"] for _, run in runs
                 if run["metrics"]["area_err_pct"] is not None]
        errors = []
        for rec, run in runs:
            errors += room_errors(rec["truth"]["rooms"], run["raw"].get("rooms", []))["errors"]
        summary[mode] = {
            "plans": len(runs),
            "mean_area_err_pct": round(statistics.fmean(areas), 2) if areas else None,
            "median_room_err_pct": round(100 * statistics.median(errors), 2) if errors else None,
            "matched_rooms": len(errors),
        }
    return summary


def print_live_summary(summary: dict) -> None:
    for mode, row in summary.items():
        print(f'summary {mode:<7} mean area err {_fmt(row["mean_area_err_pct"])}%   '
              f'median matched-room err {_fmt(row["median_room_err_pct"])}%   '
              f'(plans {row["plans"]}, matched rooms {row["matched_rooms"]})')


def print_live_table(records: list[dict]) -> None:
    header = (f'{"plan":<8}{"mode":<8}{"area_err%":>11}{"rooms r/t":>12}'
              f'{"matched":>9}{"median_err%":>13}{"floor_sizes":>13}{"floor_override":>16}')
    print(header)
    print("-" * len(header))
    for rec in records:
        for run in rec["runs"]:
            m = run["metrics"]
            if m is None:
                print(f'{rec["seed"]:<8}{run["mode"]:<8}  error: {run["error"]}')
                continue
            rooms = f'{m["rooms_returned"]}/{m["rooms_truth"]}'
            print(f'{rec["seed"]:<8}{run["mode"]:<8}{_fmt(m["area_err_pct"]):>11}'
                  f'{rooms:>12}{m["matched"]:>9}{_fmt(m["median_room_err_pct"]):>13}'
                  f'{str(m["sources_floor_sizes"]):>13}'
                  f'{str(m["sources"].get("floor_override")):>16}')
    for rec in records:
        for run in rec["runs"]:
            if run["metrics"] is not None:
                print(f'  {run["seed"]} {run["mode"]} sources: {run["metrics"]["sources"]}')


def _fmt(value) -> str:
    return "n/a" if value is None else f"{value:.2f}"


def _fmt_pct(rate) -> str:
    return "n/a" if rate is None else f"{100 * rate:.1f}%"


def print_table(rows):
    header = (f'{"variant":<22}{"floor_dim%":>11}{"hiconf%":>9}{"room_dim%":>11}'
              f'{"name_strict%":>14}{"mark_free%":>12}{"name_tol%":>11}{"collide":>9}{"s/img":>8}')
    print(header)
    print("-" * len(header))
    for r in rows:
        name = mtp.variant_name(r["vertical_dims"], r["font_px"], r["degrade"])
        print(f'{name:<22}{100 * r["floor_dim_read"]:>10.1f}%{100 * r["floor_dim_hiconf"]:>8.1f}%'
              f'{100 * r["room_dim_read"]:>10.1f}%{100 * r["room_name_strict"]:>13.1f}%'
              f'{_fmt_pct(r["room_name_strict_marks_ok"]):>12}'
              f'{100 * r["room_name_tolerant"]:>10.1f}%{r["layout_collisions"]:>9d}'
              f'{r["s_per_img"]:>8.2f}')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--n", type=int, default=40, help="plans per variant")
    parser.add_argument("--preproc", choices=plan_ocr.PREPROC_OPTIONS,
                        default=plan_ocr.DEFAULT_PREPROC,
                        help="OCR preprocessing option (default: the module default)")
    parser.add_argument("--upload-sim", action="store_true",
                        help="apply the frontend upload transform before OCR")
    parser.add_argument("--live", type=int, default=0,
                        help=f"live AI comparison on K plans (K <= {LIVE_CAP})")
    parser.add_argument("--live-hard", type=int, default=0,
                        help=f"live comparison on K plans without room dims (K <= {HARD_CAP})")
    args = parser.parse_args(argv)
    if args.live < 0 or args.live > LIVE_CAP:
        parser.error(f"--live must be between 0 and {LIVE_CAP}")
    if args.live_hard < 0 or args.live_hard > HARD_CAP:
        parser.error(f"--live-hard must be between 0 and {HARD_CAP}")
    if args.live and args.live_hard:
        parser.error("use --live or --live-hard, not both")
    if args.live_hard > 0:
        plans = hard_plan_mix(args.live_hard)
        calls = 2 * len(plans)
        print(f"{calls} calls ~ ${calls * COST_PER_CALL_USD:.2f}")
        plan_reader.load_env()
        if not os.environ.get("TOKENME_API_KEY", "").strip():
            sys.exit("TOKENME_API_KEY is missing; set it in the repo-root .env. No calls made.")
        def save(recs):
            write_results(RESULTS_PATH,
                          {"live_hard": {"plans": recs, "summary": live_summary(recs)}})

        records = run_live_plans(plans, read=plan_reader.read_plan, pause=time.sleep,
                                 on_plan=save)
        print_live_table(records)
        summary = live_summary(records)
        print_live_summary(summary)
        save(records)
        print(f"\nwrote {RESULTS_PATH}")
        return
    if args.live > 0:
        plan_reader.load_env()
        if not os.environ.get("TOKENME_API_KEY", "").strip():
            sys.exit("TOKENME_API_KEY is missing; set it in the repo-root .env. No calls made.")
        def save(recs):
            write_results(RESULTS_PATH, {"live": recs})

        records = run_live(args.live, read=plan_reader.read_plan, pause=time.sleep,
                           on_plan=save)
        print_live_table(records)
        save(records)
        print(f"\nwrote {RESULTS_PATH}")
        return
    if not plan_ocr.available():
        sys.exit("OCR model or onnxruntime missing; run fetch_ocr.py first")

    rows = []
    for vertical, font_px, degrade in mtp.VARIANTS:
        rows.append(eval_variant(vertical, font_px, degrade, args.n,
                                 preproc=args.preproc, upload_sim=args.upload_sim))
    print_table(rows)

    path = results_path(args.preproc, args.upload_sim)
    write_results(path, {"n": args.n, "preproc": args.preproc,
                         "upload_sim": args.upload_sim, "variants": rows})
    print(f"\nwrote {path}")


if __name__ == "__main__":
    main()
