"""OCR read-rate eval on synthetic floor plans (no live AI calls).

For each of 8 variants (vertical room dims x font 14/22 px x clean/degraded),
renders n plans with known answers, runs plan_ocr.read_lines on each and
reports how often the truth labels are read. Layout collisions (labels that
spill out of their room or overlap another label) are counted separately, so
layout failures are not mistaken for OCR failures.

Usage: python eval_plan_ocr.py [--n 40] [--live K]
  --live K is reserved for Task 4 (AI-only vs AI+OCR comparison, K <= 3).
"""
import argparse
import io
import json
import re
import statistics
import sys
import time
from pathlib import Path

import make_test_plans as mtp
import plan_ocr
from plan_text import loose_match

RESULTS_PATH = Path(__file__).resolve().parent / "train_logs" / "plan_ocr_eval.json"
LIVE_CAP = 3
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


def line_has_name_loose(lines, name: str) -> bool:
    """Tolerant: see plan_text.loose_match (Thai marks dropped, substring or similar)."""
    return any(loose_match(name, line["text"]) for line in lines)


def _rate(hits: int, total: int) -> float:
    return hits / total if total else 0.0


def _png_bytes(img) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def eval_variant(vertical: bool, font_px: int, degrade: bool, n: int) -> dict:
    floor_total = floor_hits = hi_hits = 0
    room_total = room_hits = 0
    name_total = name_strict = name_loose = 0
    collisions = 0
    seconds = []
    for seed in range(n):
        floors = 1 + seed % 2
        img, truth = mtp.make_plan(seed, floors=floors, vertical_dims=vertical,
                                   font_px=font_px, degrade=degrade)
        collisions += truth["layout_collisions"]
        data = _png_bytes(img)
        start = time.perf_counter()
        lines = plan_ocr.read_lines(data)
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
            name_strict += line_has_name(lines, room["name"])
            name_loose += line_has_name_loose(lines, room["name"])

    return {
        "vertical_dims": vertical,
        "font_px": font_px,
        "degrade": degrade,
        "plans": n,
        "floor_dim_read": _rate(floor_hits, floor_total),
        "floor_dim_hiconf": _rate(hi_hits, floor_total),
        "room_dim_read": _rate(room_hits, room_total),
        "room_name_strict": _rate(name_strict, name_total),
        "room_name_tolerant": _rate(name_loose, name_total),
        "layout_collisions": collisions,
        "s_per_img": statistics.fmean(seconds) if seconds else 0.0,
    }


def print_table(rows):
    header = (f'{"variant":<22}{"floor_dim%":>11}{"hiconf%":>9}{"room_dim%":>11}'
              f'{"name_strict%":>14}{"name_tol%":>11}{"collide":>9}{"s/img":>8}')
    print(header)
    print("-" * len(header))
    for r in rows:
        name = mtp.variant_name(r["vertical_dims"], r["font_px"], r["degrade"])
        print(f'{name:<22}{100 * r["floor_dim_read"]:>10.1f}%{100 * r["floor_dim_hiconf"]:>8.1f}%'
              f'{100 * r["room_dim_read"]:>10.1f}%{100 * r["room_name_strict"]:>13.1f}%'
              f'{100 * r["room_name_tolerant"]:>10.1f}%{r["layout_collisions"]:>9d}'
              f'{r["s_per_img"]:>8.2f}')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--n", type=int, default=40, help="plans per variant")
    parser.add_argument("--live", type=int, default=0,
                        help=f"live AI comparison on K plans (K <= {LIVE_CAP})")
    args = parser.parse_args(argv)
    if args.live < 0 or args.live > LIVE_CAP:
        parser.error(f"--live must be between 0 and {LIVE_CAP}")
    if args.live > 0:
        sys.exit("live comparison arrives in Task 4")
    if not plan_ocr.available():
        sys.exit("OCR model or onnxruntime missing; run fetch_ocr.py first")

    rows = []
    for vertical, font_px, degrade in mtp.VARIANTS:
        rows.append(eval_variant(vertical, font_px, degrade, args.n))
    print_table(rows)

    RESULTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    RESULTS_PATH.write_text(json.dumps({"n": args.n, "variants": rows}, indent=2),
                            encoding="utf-8")
    print(f"\nwrote {RESULTS_PATH}")


if __name__ == "__main__":
    main()
