"""Dimension lines and drawing-area filtering for plan OCR hints. Pure functions, no model.

Real Thai architectural plans do not write "W x L". Sizes sit on dimension lines as chains of
single numbers ("1.50 | 4.00 | 4.00 | 1.50"), with the vertical chains rotated. This module
finds those numbers, groups them into chains, and reports every chain on each axis (up to
MAX_CHAINS, outermost first). It also picks the floor plan when a page holds two drawings
side by side, drops Thai notes that are not room names, and writes a Thai hint paragraph.

Words used below:
  chain     one row (x) or column (y) of numbers, or a run of consecutive values inside one
            that a total matches
  segments  the chain with the most values on an axis (the detailed grid spacing)
  outer     the sum of the chain with the longest span (the overall length)
  total     a single-value chain (or the largest value) that equals a run of two or more
            values from some chain, within 2%; otherwise the sum of the segments
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass

DIM_CONF = 0.80
DIM_MIN_M, DIM_MAX_M = 0.30, 40.0
PAD_FRAC = 0.08
BBOX_PAD_FRAC = 0.06  # padding of the floor-plan box used to crop the AI image
MIN_DIMS_FOR_AREA = 3
ROW_TOL = 0.6          # rows and columns: |offset| <= ROW_TOL x median text thickness
GAP_FACTOR = 3.0       # a gap wider than this many median gaps splits a row or column
CLUSTER_GAP_FRAC = 0.10  # an x gap wider than this share of the image width may separate two drawings
TOTAL_TOL = 0.02       # a total matches a run of values within 2%
LABEL_CONF = 0.80
LABEL_MAX = 30
LABEL_MAX_CHARS = 40
RUN_MAX_VALUES = 40   # longer chains skip the run search, which is O(n^2)
MAX_CHAINS = 4         # per axis
DIMS_MAX_CHARS = 1200
DIMS_INSTRUCTION = "ใช้ระยะเหล่านี้กำหนดความกว้าง/ยาวของห้องตามเส้นกริด ห้องหนึ่งอาจกินหลายช่อง"
# Sheet notes that are not room names. A line containing one of these words is dropped.
NOTE_WORDS = ("ดูแบบ", "แปลน", "รูปตัด", "มาตราส่วน", "แบบขยาย")

_THAI_DIGITS = {0x0E50 + i: str(i) for i in range(10)}
_UNIT_RE = re.compile(r"(ม\.?|m\.?)$")
_DIM_RE = re.compile(r"^\d{1,2}\.\d{2}$")
_THAI_RE = re.compile(r"[฀-๿]")
_NUMERIC_ONLY_RE = re.compile(r"^[\d๐-๙\s.,:/\-–×xX*+()=]+$")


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


def _box_ok(box) -> bool:
    """True for a box of at least four points, each with finite x and y."""
    if not isinstance(box, (list, tuple)) or len(box) < 4:
        return False
    try:
        return all(math.isfinite(float(p[0])) and math.isfinite(float(p[1])) for p in box)
    except (TypeError, ValueError, IndexError):
        return False


def _conf(ln: dict) -> float:
    """The line's confidence, or -1 when it is missing or not a number."""
    try:
        value = float(ln.get("confidence", 0.0))
    except (TypeError, ValueError):
        return -1.0
    return value if math.isfinite(value) else -1.0


def usable_lines(lines) -> list[dict]:
    """The lines that are dicts with a valid box. Anything else is skipped, never raised on."""
    return [ln for ln in (lines or []) if isinstance(ln, dict) and _box_ok(ln.get("box"))]


def dimension_numbers(lines: list[dict]) -> list[Dim]:
    """Lines that read as a dimension number (d.dd, 0.30 to 40.00 m) at confidence >= DIM_CONF."""
    out = []
    for ln in usable_lines(lines):
        if _conf(ln) < DIM_CONF:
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


def floor_plan_dims(lines: list[dict], dims: list[Dim], img_w: float, img_h: float) -> list[Dim]:
    """The dimension numbers of the floor plan when the page holds more than one drawing.

    Numbers are split into clusters where the horizontal gap between neighbours is more than
    CLUSTER_GAP_FRAC of the image width. Only clusters holding both horizontal and vertical
    numbers count as drawings. The cluster with the most Thai room labels inside its padded bbox
    wins; ties go to the larger cluster. Fewer than two drawings returns the input unchanged.
    """
    if len(dims) < 2:
        return dims
    cluster = _floor_plan_cluster(lines, dims, img_w, img_h)
    return dims if cluster is None else cluster


def _floor_plan_cluster(lines: list[dict], dims: list[Dim], img_w: float, img_h: float) -> list[Dim] | None:
    """The chosen drawing's numbers, or None when the page does not split into two or more drawings."""
    ds = sorted(dims, key=lambda d: d.cx)
    clusters = [[ds[0]]]
    right = ds[0].cx + ds[0].w / 2
    for d in ds[1:]:
        if d.cx - d.w / 2 - right > CLUSTER_GAP_FRAC * img_w:
            clusters.append([d])
        else:
            clusters[-1].append(d)
        right = max(right, d.cx + d.w / 2)
    # A drawing has dims on both axes: a cluster of only vertical or only horizontal numbers is
    # part of a drawing, not a drawing of its own.
    clusters = [c for c in clusters
                if len(c) >= 2 and any(d.vertical for d in c) and any(not d.vertical for d in c)]
    if len(clusters) < 2:
        return None
    labels = _label_centres(lines)
    px, py = PAD_FRAC * img_w, PAD_FRAC * img_h

    def score(cluster: list[Dim]) -> tuple[int, int]:
        x0 = min(d.cx - d.w / 2 for d in cluster) - px
        x1 = max(d.cx + d.w / 2 for d in cluster) + px
        y0 = min(d.cy - d.h / 2 for d in cluster) - py
        y1 = max(d.cy + d.h / 2 for d in cluster) + py
        n = sum(1 for (cx, cy) in labels if x0 <= cx <= x1 and y0 <= cy <= y1)
        return (n, len(cluster))

    return max(clusters, key=score)


def floor_plan_bbox(lines: list[dict], img_w: float, img_h: float) -> tuple[float, float, float, float] | None:
    """The page box around the floor plan: the chosen drawing's numbers padded by BBOX_PAD_FRAC of the
    image size and clipped to it. None when only one drawing is found or no clear split exists."""
    if img_w <= 0 or img_h <= 0:
        return None
    dims = dimension_numbers(lines)
    if len(dims) < 2:
        return None
    cluster = _floor_plan_cluster(lines, dims, img_w, img_h)
    if cluster is None:
        return None
    px, py = BBOX_PAD_FRAC * img_w, BBOX_PAD_FRAC * img_h
    x0 = min(d.cx - d.w / 2 for d in cluster) - px
    x1 = max(d.cx + d.w / 2 for d in cluster) + px
    y0 = min(d.cy - d.h / 2 for d in cluster) - py
    y1 = max(d.cy + d.h / 2 for d in cluster) + py
    return (max(0.0, x0), max(0.0, y0), min(float(img_w), x1), min(float(img_h), y1))


def _label_centres(lines: list[dict]) -> list[tuple[float, float]]:
    """Centres of the room-label candidates: Thai, confident, not a sheet note."""
    out = []
    for ln in usable_lines(lines):
        text = " ".join(str(ln.get("text", "")).split())
        if _conf(ln) < LABEL_CONF or not _THAI_RE.search(text) or _is_note(text):
            continue
        cx, cy, _, _ = _box_stats(ln["box"])
        out.append((cx, cy))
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


def _split_on_gaps(groups: list[list[Dim]], along) -> list[list[Dim]]:
    """Split each group wherever the gap to the next number is over GAP_FACTOR median gaps.
    along(d) is the coordinate on the chain's axis. The groups are already sorted along it."""
    gaps = [along(b) - along(a) for g in groups for a, b in zip(g, g[1:])]
    if not gaps:
        return groups
    limit = GAP_FACTOR * _median(gaps)
    out = []
    for g in groups:
        cur = [g[0]]
        for prev, d in zip(g, g[1:]):
            if along(d) - along(prev) > limit:
                out.append(cur)
                cur = [d]
            else:
                cur.append(d)
        out.append(cur)
    return out


def _group_rows(horiz: list[Dim]) -> list[list[Dim]]:
    if not horiz:
        return []
    tol = ROW_TOL * _median([d.h for d in horiz])
    rows: list[list[Dim]] = []
    for d in horiz:  # sorted by cy
        if rows and d.cy - rows[-1][0].cy <= tol:
            rows[-1].append(d)
        else:
            rows.append([d])
    for row in rows:
        row.sort(key=lambda d: d.cx)
    return rows


def _group_cols(vert: list[Dim]) -> list[list[Dim]]:
    if not vert:
        return []
    tol = ROW_TOL * _median([d.w for d in vert])
    cols: list[list[Dim]] = []
    for d in vert:  # sorted by cx
        if cols and d.cx - cols[-1][0].cx <= tol:
            cols[-1].append(d)
        else:
            cols.append([d])
    for col in cols:
        col.sort(key=lambda d: d.cy)
    return cols


def chains(dims: list[Dim]) -> dict:
    """{"x": [Chain], "y": [Chain]}. x-chains are rows of horizontal numbers, ordered by cx.
    y-chains are columns of vertical numbers, ordered by cy. Rows and columns are sorted top
    to bottom and left to right. Every number belongs to one chain, so a lone number is a chain of one.
    A row or column is split where a gap is over GAP_FACTOR median gaps.
    """
    rows = _split_on_gaps(_group_rows(sorted((d for d in dims if not d.vertical), key=lambda d: d.cy)),
                          along=lambda d: d.cx)
    cols = _split_on_gaps(_group_cols(sorted((d for d in dims if d.vertical), key=lambda d: d.cx)),
                          along=lambda d: d.cy)
    return {"x": [_chain_of(g, horizontal=True) for g in rows],
            "y": [_chain_of(g, horizontal=False) for g in cols]}


def _chain_of(group: list[Dim], horizontal: bool) -> Chain:
    if horizontal:
        return Chain(values=[d.value for d in group],
                     position=sum(d.cy for d in group) / len(group),
                     span_px=(min(d.cx - d.w / 2 for d in group), max(d.cx + d.w / 2 for d in group)))
    return Chain(values=[d.value for d in group],
                 position=sum(d.cx for d in group) / len(group),
                 span_px=(min(d.cy - d.h / 2 for d in group), max(d.cy + d.h / 2 for d in group)))


def _span_len(c: Chain) -> float:
    return c.span_px[1] - c.span_px[0]


def _axis(cs: list[Chain], ref: float | None) -> dict:
    if not cs:
        return {"segments": [], "total": None, "outer": None, "chains": []}
    seg = max(cs, key=lambda c: (len(c.values), _span_len(c)))
    outer = max(cs, key=_span_len)
    segments = [round(v, 2) for v in seg.values]

    # Candidate totals: each single-value chain, and the largest value on the axis.
    candidates = [c.values[0] for c in cs if len(c.values) == 1]
    candidates.append(max(v for c in cs for v in c.values))
    # Runs of two or more adjacent values, summed, with the candidate each one matches.
    runs = []  # (chain, i, j, sum)
    for c in cs:
        vs = c.values
        if len(vs) > RUN_MAX_VALUES:
            continue
        for i in range(len(vs)):
            for j in range(i + 2, len(vs) + 1):
                runs.append((c, i, j, sum(vs[i:j])))

    def matches(s: float) -> bool:
        return any(abs(s - cand) <= TOTAL_TOL * cand for cand in candidates)

    total = None
    for cand in sorted(set(candidates), reverse=True):
        if any(abs(r[3] - cand) <= TOTAL_TOL * cand for r in runs):
            total = round(cand, 2)
            break
    if total is None:
        total = round(sum(segments), 2)

    # Every chain, plus each proper run that a total matches. A run is a chain in its own right,
    # which is how a grid sub-chain inside a merged row is still reported.
    everything = list(cs)
    seen = {(tuple(c.values), round(c.position, 1)) for c in cs}
    for c, i, j, s in runs:
        if (i, j) == (0, len(c.values)) or not matches(s):
            continue
        key = (tuple(c.values[i:j]), round(c.position, 1))
        if key not in seen:
            seen.add(key)
            everything.append(Chain(values=c.values[i:j], position=c.position, span_px=c.span_px))

    # Keep the MAX_CHAINS longest, then list them outermost first (farthest from the drawing).
    kept = sorted(everything, key=lambda c: (len(c.values), _span_len(c)), reverse=True)[:MAX_CHAINS]
    if ref is not None:
        kept.sort(key=lambda c: (-abs(c.position - ref), -len(c.values)))
    else:
        kept.sort(key=lambda c: c.position)
    out_chains = [{"values": [round(v, 2) for v in c.values], "sum": round(sum(c.values), 2),
                   "position": round(c.position, 1)} for c in kept]
    return {"segments": segments, "total": total,
            "outer": round(sum(outer.values), 2), "chains": out_chains}


def axis_summary(chain_map: dict, ref: tuple[float, float] | None = None) -> dict:
    """{"x": {segments, total, outer, chains}, "y": {...}} from chains().

    ref is the drawing's centre (cx, cy). Chains are listed outermost first by distance from it;
    without ref they are listed by position. Each entry of "chains" is {values, sum, position}.
    """
    rx, ry = (ref if ref is not None else (None, None))
    return {"x": _axis(chain_map.get("x", []), ry),
            "y": _axis(chain_map.get("y", []), rx)}


def _is_note(text: str) -> bool:
    return any(w in text for w in NOTE_WORDS) or bool(_NUMERIC_ONLY_RE.match(text))


def split_labels(lines: list[dict], area: tuple) -> tuple[list[dict], int]:
    """(kept, dropped). Kept: Thai lines at confidence >= LABEL_CONF whose centre is inside the
    drawing area, that are not sheet notes, deduped by text, at most LABEL_MAX.
    Dropped: Thai lines of that confidence that are outside the area (the title block) or are
    sheet notes (NOTE_WORDS, or digits and symbols only). Lines without Thai text are ignored.
    """
    x0, y0, x1, y1 = area
    kept, seen, dropped = [], set(), 0
    for ln in usable_lines(lines):
        text = " ".join(str(ln.get("text", "")).split())
        if _conf(ln) < LABEL_CONF or not _THAI_RE.search(text):
            continue
        cx, cy, _, _ = _box_stats(ln["box"])
        if not (x0 <= cx <= x1 and y0 <= cy <= y1) or _is_note(text):
            dropped += 1
            continue
        text = text[:LABEL_MAX_CHARS].rstrip()
        if text in seen or len(kept) >= LABEL_MAX:
            continue
        seen.add(text)
        kept.append({"text": text, "confidence": float(ln["confidence"])})
    return kept, dropped


def _chain_text(n: int, c: dict) -> str:
    return f"ชุดที่ {n}: " + " | ".join(f"{v:.2f}" for v in c["values"]) + f" (รวม {c['sum']:.2f})"


def _axis_text(label: str, chains_kept: list[dict], total) -> str:
    if not chains_kept:
        return ""
    text = f"{label}: " + "; ".join(_chain_text(i + 1, c) for i, c in enumerate(chains_kept))
    if total is not None:
        text += f"; ระยะรวม {total:.2f} ม."
    return text if text.endswith(".") else text + "."


def dims_hint_text(summary: dict, labels: list[dict]) -> str:
    """Thai hint paragraph for the prompt, at most DIMS_MAX_CHARS.

    Each axis lists its chains (values and sum), outermost first. Over the cap, Thai room labels
    go first, then the shortest chains one at a time. The instruction line is always kept.
    """
    labels_kept = list(labels)
    chains_kept = {"x": list(summary["x"].get("chains", [])), "y": list(summary["y"].get("chains", []))}
    labels_axis = {"x": "เส้นบอกระยะแนวนอน (ซ้าย→ขวา)", "y": "เส้นบอกระยะแนวตั้ง (บน→ล่าง)"}

    def render() -> str:
        parts = [_axis_text(labels_axis[a], chains_kept[a], summary[a].get("total")) for a in ("x", "y")]
        parts = [p for p in parts if p]
        if labels_kept:
            parts.append("ชื่อห้องในแบบ: " + ", ".join(lbl["text"] for lbl in labels_kept) + ".")
        if not parts:
            return ""
        parts.append(DIMS_INSTRUCTION)
        return " ".join(parts)

    text = render()
    while len(text) > DIMS_MAX_CHARS:
        if labels_kept:
            labels_kept.pop()
        else:
            shortest = min(((a, i) for a in ("x", "y") for i in range(len(chains_kept[a]))),
                           key=lambda ai: len(chains_kept[ai[0]][ai[1]]["values"]), default=None)
            if shortest is None:
                break
            del chains_kept[shortest[0]][shortest[1]]
        text = render()
    if len(text) > DIMS_MAX_CHARS:
        room = DIMS_MAX_CHARS - len(DIMS_INSTRUCTION) - 1
        text = text[:room].rstrip() + " " + DIMS_INSTRUCTION
    return text
