"""Dimension lines and drawing-area filtering for plan OCR hints. Pure functions, no model.

Real Thai architectural plans do not write "W x L". Sizes sit on dimension lines as chains of
single numbers ("1.50 | 4.00 | 4.00 | 1.50"), with the vertical chains rotated. This module
finds those numbers, groups them into chains, picks one segment chain and one total per axis,
and writes a Thai hint paragraph. It also drops title-block text outside the drawing.

Words used below:
  segments  the chain with the most values on an axis (the detailed grid spacing)
  outer     the sum of the chain with the longest span (the overall length)
  total     a single-value chain (or the largest value) that equals a run of two or more
            values from some chain, within 2%; otherwise the sum of the segments
"""
from __future__ import annotations

import re
from dataclasses import dataclass

DIM_CONF = 0.80
DIM_MIN_M, DIM_MAX_M = 0.30, 40.0
PAD_FRAC = 0.08
MIN_DIMS_FOR_AREA = 3
ROW_TOL = 0.6        # rows and columns: |offset| <= ROW_TOL x median text thickness
TOTAL_TOL = 0.02     # a total matches a run of values within 2%
LABEL_CONF = 0.80
LABEL_MAX = 30
DIMS_MAX_CHARS = 1200
DIMS_INSTRUCTION = "ใช้ระยะเหล่านี้กำหนดความกว้าง/ยาวของห้องตามเส้นกริด ห้องหนึ่งอาจกินหลายช่อง"

_THAI_DIGITS = {0x0E50 + i: str(i) for i in range(10)}
_UNIT_RE = re.compile(r"(ม\.?|m\.?)$")
_DIM_RE = re.compile(r"^\d{1,2}\.\d{2}$")
_THAI_RE = re.compile(r"[฀-๿]")


@dataclass(frozen=True)
class Dim:
    value: float
    cx: float
    cy: float
    w: float
    h: float
    vertical: bool


@dataclass(frozen=True)
class Chain:
    values: list
    position: float            # cy for an x-chain (row), cx for a y-chain (column)
    span_px: tuple             # extent along the chain's axis: (left, right) or (top, bottom)


def _box_stats(box) -> tuple[float, float, float, float]:
    """(cx, cy, w, h) of a 4-point box."""
    xs = [p[0] for p in box]
    ys = [p[1] for p in box]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    return (x0 + x1) / 2, (y0 + y1) / 2, x1 - x0, y1 - y0


def _normalise(text: str) -> str:
    s = str(text).translate(_THAI_DIGITS)
    s = "".join(s.split()).replace(",", ".")
    return _UNIT_RE.sub("", s)


def _median(xs: list[float]) -> float:
    s = sorted(xs)
    n = len(s)
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2


def dimension_numbers(lines: list[dict]) -> list[Dim]:
    """Lines that read as a dimension number (d.dd, 0.30 to 40.00 m) at confidence >= DIM_CONF."""
    out = []
    for ln in lines:
        if float(ln.get("confidence", 0.0)) < DIM_CONF:
            continue
        text = _normalise(ln.get("text", ""))
        if not _DIM_RE.match(text):
            continue
        value = float(text)
        if not DIM_MIN_M <= value <= DIM_MAX_M:
            continue
        cx, cy, w, h = _box_stats(ln["box"])
        out.append(Dim(value=value, cx=cx, cy=cy, w=w, h=h, vertical=h > 1.5 * w))
    return out


def drawing_area(lines: list[dict], dims: list[Dim], img_w: float, img_h: float) -> tuple:
    """(x0, y0, x1, y1) of the plan: the dimension bbox padded by PAD_FRAC, clipped to the image.

    Fewer than MIN_DIMS_FOR_AREA numbers means no reliable bbox, so the whole image is used.
    The title block has no d.dd numbers, so it sits outside this box and is dropped.
    """
    if len(dims) < MIN_DIMS_FOR_AREA:
        return (0, 0, img_w, img_h)
    x0 = min(d.cx - d.w / 2 for d in dims)
    x1 = max(d.cx + d.w / 2 for d in dims)
    y0 = min(d.cy - d.h / 2 for d in dims)
    y1 = max(d.cy + d.h / 2 for d in dims)
    px, py = PAD_FRAC * img_w, PAD_FRAC * img_h
    return (max(0, x0 - px), max(0, y0 - py), min(img_w, x1 + px), min(img_h, y1 + py))


def chains(dims: list[Dim]) -> dict:
    """{"x": [Chain], "y": [Chain]}. x-chains are rows of horizontal numbers, ordered by cx.
    y-chains are columns of vertical numbers, ordered by cy. Rows and columns are sorted top
    to bottom and left to right. Every number belongs to one chain, so a lone number is a chain of one.
    """
    horiz = sorted((d for d in dims if not d.vertical), key=lambda d: d.cy)
    vert = sorted((d for d in dims if d.vertical), key=lambda d: d.cx)
    return {"x": _group_rows(horiz), "y": _group_cols(vert)}


def _group_rows(horiz: list[Dim]) -> list[Chain]:
    if not horiz:
        return []
    tol = ROW_TOL * _median([d.h for d in horiz])
    rows: list[list[Dim]] = []
    for d in horiz:
        if rows and d.cy - rows[-1][0].cy <= tol:
            rows[-1].append(d)
        else:
            rows.append([d])
    out = []
    for row in rows:
        row.sort(key=lambda d: d.cx)
        out.append(Chain(values=[d.value for d in row],
                         position=sum(d.cy for d in row) / len(row),
                         span_px=(min(d.cx - d.w / 2 for d in row), max(d.cx + d.w / 2 for d in row))))
    return out


def _group_cols(vert: list[Dim]) -> list[Chain]:
    if not vert:
        return []
    tol = ROW_TOL * _median([d.w for d in vert])
    cols: list[list[Dim]] = []
    for d in vert:
        if cols and d.cx - cols[-1][0].cx <= tol:
            cols[-1].append(d)
        else:
            cols.append([d])
    out = []
    for col in cols:
        col.sort(key=lambda d: d.cy)
        out.append(Chain(values=[d.value for d in col],
                         position=sum(d.cx for d in col) / len(col),
                         span_px=(min(d.cy - d.h / 2 for d in col), max(d.cy + d.h / 2 for d in col))))
    return out


def _span_len(c: Chain) -> float:
    return c.span_px[1] - c.span_px[0]


def _axis(cs: list[Chain]) -> dict:
    if not cs:
        return {"segments": [], "total": None, "outer": None}
    seg = max(cs, key=lambda c: (len(c.values), _span_len(c)))
    outer = max(cs, key=_span_len)
    segments = [round(v, 2) for v in seg.values]

    # Runs of two or more adjacent values from any chain, summed.
    runs = []
    for c in cs:
        vs = c.values
        for i in range(len(vs)):
            for j in range(i + 2, len(vs) + 1):
                runs.append(sum(vs[i:j]))
    # Candidates: each single-value chain, and the largest value on the axis. The largest
    # matching candidate wins.
    candidates = [c.values[0] for c in cs if len(c.values) == 1]
    candidates.append(max(v for c in cs for v in c.values))
    total = None
    for cand in sorted(set(candidates), reverse=True):
        if any(abs(r - cand) <= TOTAL_TOL * cand for r in runs):
            total = round(cand, 2)
            break
    if total is None:
        total = round(sum(segments), 2)
    return {"segments": segments, "total": total, "outer": round(sum(outer.values), 2)}


def axis_summary(chain_map: dict) -> dict:
    """{"x": {segments, total, outer}, "y": {...}} from chains(). See the module docstring."""
    return {"x": _axis(chain_map.get("x", [])), "y": _axis(chain_map.get("y", []))}


def split_labels(lines: list[dict], area: tuple) -> tuple[list[dict], int]:
    """(kept, dropped). Kept: Thai lines at confidence >= LABEL_CONF whose centre is inside
    the drawing area, deduped by text, at most LABEL_MAX. Dropped: Thai lines of that confidence
    outside the area (the title block). Lines without Thai text are ignored.
    """
    x0, y0, x1, y1 = area
    kept, seen, dropped = [], set(), 0
    for ln in lines:
        text = " ".join(str(ln.get("text", "")).split())
        if float(ln.get("confidence", 0.0)) < LABEL_CONF or not _THAI_RE.search(text):
            continue
        cx, cy, _, _ = _box_stats(ln["box"])
        if not (x0 <= cx <= x1 and y0 <= cy <= y1):
            dropped += 1
            continue
        if text in seen or len(kept) >= LABEL_MAX:
            continue
        seen.add(text)
        kept.append({"text": text, "confidence": float(ln["confidence"])})
    return kept, dropped


def _axis_line(label: str, s: dict) -> str:
    if not s["segments"]:
        return ""
    text = f"{label}: " + " | ".join(f"{v:.2f}" for v in s["segments"]) + " ม."
    if s["outer"] is not None:
        text += f" (รวม {s['outer']:.2f} ม.)"
    if s["total"] is not None:
        text += f"; ระยะรวม {s['total']:.2f} ม."
    return text if text.endswith(".") else text + "."


def dims_hint_text(summary: dict, labels: list[dict]) -> str:
    """Thai hint paragraph for the prompt, at most DIMS_MAX_CHARS. Labels are dropped first."""
    chain_part = " ".join(p for p in (
        _axis_line("เส้นบอกระยะแนวนอน (ซ้าย→ขวา)", summary["x"]),
        _axis_line("เส้นบอกระยะแนวตั้ง (บน→ล่าง)", summary["y"]),
    ) if p)
    if not chain_part and not labels:
        return ""
    kept = list(labels)
    while True:
        parts = [chain_part] if chain_part else []
        if kept:
            parts.append("ชื่อห้องในแบบ: " + ", ".join(lbl["text"] for lbl in kept) + ".")
        parts.append(DIMS_INSTRUCTION)
        text = " ".join(parts)
        if len(text) <= DIMS_MAX_CHARS or not kept:
            break
        kept.pop()
    if len(text) > DIMS_MAX_CHARS:
        room = DIMS_MAX_CHARS - len(DIMS_INSTRUCTION) - 1
        chain_part = chain_part[:room].rstrip()
        text = f"{chain_part} {DIMS_INSTRUCTION}"
    return text
