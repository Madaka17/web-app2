"""
Read a house floor plan image into rooms, openings and wall lengths.

A vision model (tokenme, OpenAI-compatible) reads the image once; the page then
lets the owner correct the numbers and prices materials locally. Thinking is
off: with it on, a read reasoned past 130 s and used every token without
answering; off, it takes ~4 s. Reads still stream (SSE), so a slow read cannot
hit Cloudflare's ~125 s idle cutoff (HTTP 524), and run as background jobs that
the page polls (PlanJobs).

The model's answer is untrusted: clean() clamps every number and drops anything
outside the schema. The API key comes from the repo-root .env and never leaves
this process.
"""
from __future__ import annotations

import base64
import binascii
import contextlib
import copy
import functools
import hashlib
import http.client
import io
import json
import logging
import math
import os
import re
import socket
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from datetime import datetime, timedelta, timezone
from pathlib import Path

from PIL import Image

import plan_dims as pd
import plan_ocr

log = logging.getLogger(__name__)

URL = "https://api.tokenme.limited/api/v1/chat/completions"
MODEL = "deepseek-ai/deepseek-v4.1-flash-1017"
# tokenme's Cloudflare blocks Python's default User-Agent (403, error 1010).
USER_AGENT = "openplot-plan-reader/1.0"
# The JSON answer is ~500 tokens with thinking off; this caps the cost of a runaway reply.
MAX_TOKENS = 4000
# Total budget for one read; the page gives up at 240 s.
TIMEOUT_S = 90
# Socket idle timeout for each recv; the fallback bound if the watchdog cannot reach the socket.
IDLE_S = 30

MIMES = {"image/jpeg", "image/png", "image/webp"}
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_PIXELS = 40_000_000  # larger uploads are refused as bad_image; PIL's own bomb check is weaker
ROOM_TYPES = ("living", "bedroom", "kitchen", "bathroom", "other")
# The model guesses rooms too small; with thinking off, a 149 m² floor came back as 84 m².
SCALE_BELOW = 0.7
SCALE_TO = 0.85


def _env_seconds(name: str, default: float) -> float:
    """A positive number of seconds from the environment; default when unset, blank or invalid."""
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        value = math.nan
    if math.isfinite(value) and value > 0:
        return value
    log.warning("%s=%r is not a positive number of seconds; using %s", name, raw, default)
    return default


# OCR hints. OCR runs before the model call. Past OCR_BUDGET_S the read goes on
# without hints; the OCR thread is not cancelled and its result is discarded.
# Pi CPUs need ~10-15 s per plan, so the Pi sets PLAN_OCR_BUDGET_S (e.g. 25).
OCR_BUDGET_S = _env_seconds("PLAN_OCR_BUDGET_S", 6.0)
# OCR reads the full upload; read_lines downscales to this long edge itself.
OCR_MAX_SIDE = 3600
# The AI copy: the browser used to send 1600 px JPEG q85, so the model input stays the same.
AI_LONG_EDGE = 1600
AI_JPEG_QUALITY = 85
# A page with several drawings is cropped to the floor plan only if that box covers less of the page.
CROP_MAX_AREA_FRAC = 0.85
# A crop whose long edge is at most AI_LONG_EDGE is sent at this quality (ai_image passes it through).
# A larger crop is downscaled and re-encoded at AI_JPEG_QUALITY (q85), as any upload is.
CROP_JPEG_QUALITY = 95
# One OCR thread for the process. A timed-out pass keeps it busy until it finishes.
# The pool thread is non-daemon, so interpreter exit joins it. That is acceptable:
# a job is bounded by the engine's own run time (a few seconds), and a timed-out
# job is only waited on at exit, never by a request.
_ocr_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="plan-ocr")
_ocr_gate = threading.Lock()  # held only for the check-and-submit, never during OCR
_ocr_future = None  # the latest submitted job
_ocr_timed_out = None  # the job that went over budget; reads skip OCR while it runs
OCR_FLOOR_CONF = 0.90
OCR_LABEL_CONF = 0.80
OCR_SIDE_RANGE = (3.0, 60.0)
# An OCR size replaces an AI floor only if OCR area / AI area is in this range.
OCR_MATCH_RATIO = (0.8, 1.25)
# With no AI floor_sizes, an OCR size must be in this range of the AI room total and
# not below it: the reader exists because the AI undercounts, so the override only scales up.
OCR_ROOM_RATIO = (0.4, 2.5)
# With AI floor_sizes, a candidate must cover this share of the floor's AI room total.
OCR_FLOOR_ROOM_SHARE = 0.95
# An OCR size within this tolerance of a printed room dim (either orientation) is a room label.
ROOM_DIM_TOL = 0.02
# Rooms on an overridden floor are rescaled only when their total is off by more than this.
RESCALE_TOLERANCE = 0.15
_DIM_RE = re.compile(r"^\s*(\d{1,2}[.,]\d{1,2})\s*[xX×*]\s*(\d{1,2}[.,]\d{1,2})\s*(ม\.?|m\.?)?\s*$")
_THAI_RE = re.compile(r"[฀-๿]")
HINT_HEADER = "ข้อความที่อ่านได้จากแปลนด้วย OCR (ใช้ตัวเลขเหล่านี้ประกอบการอ่านแปลน):"
HINT_MAX_CHARS = 2000
HINT_MAX_DIMS = 15
HINT_MAX_LABELS = 40
_ocr_warned = False  # the "OCR unavailable" warning is logged once per process

PER_IP_PER_DAY = 5
PER_DAY = 200  # about $4 at ~$0.02 a read, under the account's $5 budget
MAX_PENDING = 10
CACHE_SIZE = 200
# Errors read_plan raises before the AI is called, so nothing was billed: the read is not counted.
FREE_ERRORS = {"config", "bad_image"}
# Bump CACHE_VERSION whenever PROMPT, clean() or the model changes, so stale reads are dropped.
CACHE_FILE = Path(__file__).resolve().parent / "cache" / "plan_reads.json"
# 7: OCR-fallback reads (model missing, timed out, busy) were cached under ":ocr" before the
# no-cache-on-fallback rule. Bumping drops those, so they are not served for default reads.
CACHE_VERSION = 7
JOB_TTL_S = 3600
BANGKOK = timezone(timedelta(hours=7))

PROMPT = """อ่านแปลนบ้านนี้ แล้วตอบเป็น JSON อย่างเดียว ไม่มีข้อความอื่น ตามรูปแบบนี้ (เขียน key ตามลำดับนี้):
{"floor_sizes": [{"floor": int, "width_m": number, "length_m": number}],
 "floors": int,
 "rooms": [{"floor": int, "name": str, "type": "living"|"bedroom"|"kitchen"|"bathroom"|"other", "width_m": number, "length_m": number}],
 "doors": int, "windows": int, "exterior_wall_m": number, "interior_wall_m": number}
ขั้นตอน:
1. floor_sizes: อ่านเส้นบอกขนาดรวมของแต่ละชั้นที่เขียนในแปลนก่อน (เช่น 14.30 x 10.40) หน่วยเมตร แปลนหนึ่งรูปอาจมีหลายชั้นวางข้างกัน
2. rooms: ใส่ทุกห้องที่มีชื่อเขียนในแปลน ทุกชั้น รวมห้องเล็ก (ห้องน้ำทุกห้อง, W-I-C/ห้องแต่งตัว, ซักล้าง, ห้องพระ, บันได/โถง) และพื้นที่เปิด (ระเบียง, เฉลียง, ที่จอดรถ) ห้ามเพิ่มห้องที่ไม่มีชื่อในแปลน ใช้ชื่อตามที่เขียนในแปลน
3. ขนาดห้อง: ถ้าแปลนไม่เขียนขนาดห้อง ให้วัดสัดส่วนเทียบกับเส้นบอกขนาดรวมของชั้นนั้น ห้องต้องอยู่ในกรอบของชั้น และพื้นที่ห้องรวมของแต่ละชั้นควรใกล้กับ กว้าง x ยาว ของชั้นนั้น (ลบผนังกับบันไดเล็กน้อย)
- type: living = ห้องนั่งเล่น/รับแขก/ทานอาหาร/โถง, bedroom = ห้องนอน, kitchen = ครัว, bathroom = ห้องน้ำ/ส้วม, other = อื่น ๆ
- doors, windows = นับรวมทุกชั้น
- exterior_wall_m = ความยาวผนังรอบนอกรวมทุกชั้น, interior_wall_m = ความยาวผนังภายในรวมทุกชั้น (ไม่นับผนังรอบนอก)"""


class PlanError(Exception):
    """code: bad_image | config | budget | upstream | timeout | unreadable | limit_ip | limit_day | busy"""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def load_env(path: Path = Path(__file__).resolve().parent.parent / ".env") -> None:
    """KEY=VALUE lines from the repo-root .env; never overrides the real environment."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip("'\""))


def _open_checked(image: bytes) -> Image.Image:
    """The decoded image, or PlanError('bad_image') if it does not decode or is over MAX_PIXELS.

    Opened and fully loaded here, so a truncated file or a decompression bomb is refused
    before anything is sent on.
    """
    try:
        im = Image.open(io.BytesIO(image))
        im.load()
    except Exception as e:
        raise PlanError("bad_image") from e
    if im.width * im.height > MAX_PIXELS:
        raise PlanError("bad_image")
    return im


def decode_image(b64: str, mime: str) -> bytes:
    """Validated image bytes, or PlanError('bad_image')."""
    if mime not in MIMES or not isinstance(b64, str):
        raise PlanError("bad_image")
    try:
        data = base64.b64decode(b64, validate=True)
    except (binascii.Error, ValueError):
        raise PlanError("bad_image")
    magic_ok = (
        (mime == "image/jpeg" and data[:3] == b"\xff\xd8\xff")
        or (mime == "image/png" and data[:8] == b"\x89PNG\r\n\x1a\n")
        or (mime == "image/webp" and data[:4] == b"RIFF" and data[8:12] == b"WEBP")
    )
    if not data or len(data) > MAX_IMAGE_BYTES or not magic_ok:
        raise PlanError("bad_image")
    with _open_checked(data):
        pass
    return data


def _num(v, lo: float, hi: float, default: float = 0.0) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return default
    if x != x:  # NaN
        return default
    return round(min(max(x, lo), hi), 2)


def _floor_areas(raw: dict) -> dict[int, float]:
    """{floor_number: area_m2} from floor_sizes; malformed entries are skipped."""
    sizes = raw.get("floor_sizes")
    if not isinstance(sizes, list):
        return {}
    areas = {}
    for s in sizes:
        if not isinstance(s, dict):
            continue
        floor = int(_num(s.get("floor"), 1, 5, 0))
        w = _num(s.get("width_m"), 1, 100, 0)
        length = _num(s.get("length_m"), 1, 100, 0)
        if floor and w and length:
            areas[floor] = w * length
    return areas


def clean(raw: dict) -> dict:
    """The model's JSON, clamped to sane ranges and the page's schema."""
    if not isinstance(raw, dict):
        raise PlanError("unreadable")
    found = []  # (floor or None, room); the floor is only used for scaling
    for r in (raw.get("rooms") or [])[:30]:
        if not isinstance(r, dict):
            continue
        kind = r.get("type")
        floor = int(_num(r.get("floor"), 1, 5, 0)) or None
        found.append((floor, {
            "name": str(r.get("name") or "ห้อง")[:40],
            "type": kind if kind in ROOM_TYPES else "other",
            "width_m": _num(r.get("width_m"), 0.5, 30, 0.5),
            "length_m": _num(r.get("length_m"), 0.5, 30, 0.5),
        }))
    if not found:
        raise PlanError("unreadable")
    # Floors that apply_hints already rescaled from OCR are left alone, so they are not scaled twice.
    sizes = raw.get("floor_sizes") if isinstance(raw.get("floor_sizes"), list) else []
    scaled = {int(_num(s.get("floor"), 1, 5, 0)) for s in sizes
              if isinstance(s, dict) and s.get("scaled") is True}
    for floor, area in _floor_areas(raw).items():
        if floor in scaled:
            continue
        on_floor = [room for f, room in found if f == floor]
        covered = sum(room["width_m"] * room["length_m"] for room in on_floor)
        # shortcut: assumes rooms fill the floor's bounding box; an L-shaped house comes out too big. Upgrade by asking the model for room positions.
        if on_floor and covered < SCALE_BELOW * area:
            k = math.sqrt(SCALE_TO * area / covered)
            for room in on_floor:
                room["width_m"] = _num(room["width_m"] * k, 0.5, 30, 0.5)
                room["length_m"] = _num(room["length_m"] * k, 0.5, 30, 0.5)
    rooms = [room for _, room in found]
    return {
        "floors": int(_num(raw.get("floors"), 1, 5, 1)),
        "rooms": rooms,
        "doors": int(_num(raw.get("doors"), 0, 40)),
        "windows": int(_num(raw.get("windows"), 0, 60)),
        "exterior_wall_m": _num(raw.get("exterior_wall_m"), 0, 500),
        "interior_wall_m": _num(raw.get("interior_wall_m"), 0, 500),
    }


def parse_raw(text: str) -> dict:
    """First {...} block in the reply, as the model wrote it. Prose around it is ignored."""
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        raise PlanError("unreadable")
    try:
        raw = json.loads(m.group(0))
    except json.JSONDecodeError:
        raise PlanError("unreadable")
    if not isinstance(raw, dict):
        raise PlanError("unreadable")
    return raw


def parse(text: str) -> dict:
    """First {...} block in the reply, cleaned. Prose around it is ignored."""
    return clean(parse_raw(text))


def ocr_hints(lines: list[dict]) -> dict:
    """Floor sizes, other W x L dims and Thai labels from OCR lines.

    floor_sizes: confidence >= OCR_FLOOR_CONF and both sides in OCR_SIDE_RANGE, largest area first.
    dims: every other W x L line, at any confidence, so the model can weigh it.
    labels: Thai lines with confidence >= OCR_LABEL_CONF, at most HINT_MAX_LABELS.
    """
    floor_sizes, dims, labels = [], [], []
    lo, hi = OCR_SIDE_RANGE
    for ln in lines:
        text = str(ln.get("text", ""))
        conf = float(ln.get("confidence", 0.0))
        m = _DIM_RE.match(text)
        if m:
            w = float(m.group(1).replace(",", "."))
            length = float(m.group(2).replace(",", "."))
            if conf >= OCR_FLOOR_CONF and lo <= w <= hi and lo <= length <= hi:
                floor_sizes.append({"width_m": w, "length_m": length, "confidence": conf})
            else:
                dims.append({"text": f"{w:.2f} x {length:.2f}", "confidence": conf})
        elif _THAI_RE.search(text) and conf >= OCR_LABEL_CONF and len(labels) < HINT_MAX_LABELS:
            labels.append({"text": " ".join(text.split()), "confidence": conf})
    floor_sizes.sort(key=lambda f: f["width_m"] * f["length_m"], reverse=True)
    return {"floor_sizes": floor_sizes, "dims": dims, "labels": labels, "ocr_lines": len(lines)}


def hint_text(hints: dict) -> str:
    """The Thai paragraph appended to PROMPT, or "" when there is nothing to say.

    Items are added in order until the paragraph would pass HINT_MAX_CHARS.
    """
    sections = [
        ("ขนาด W x L ที่อ่านได้ชัด (อาจเป็นขนาดชั้นหรือขนาดห้อง)",
         [f"[{f['confidence']:.2f}] {f['width_m']:.2f} x {f['length_m']:.2f}"
          for f in hints["floor_sizes"]]),
        ("ขนาดอื่น", [f"[{d['confidence']:.2f}] {d['text']}" for d in hints["dims"][:HINT_MAX_DIMS]]),
        ("ข้อความ", [f"[{t['confidence']:.2f}] {t['text']}" for t in hints["labels"][:HINT_MAX_LABELS]]),
    ]
    if not any(items for _, items in sections):
        return ""
    kept = {label: [] for label, _ in sections}

    def render() -> str:
        parts = [f"{label}: " + "; ".join(kept[label]) + "." for label, _ in sections if kept[label]]
        return " ".join([HINT_HEADER] + parts)

    for label, items in sections:
        for item in items:
            kept[label].append(item)
            if len(render()) > HINT_MAX_CHARS:
                kept[label].pop()
                return render()
    return render()


def _dim_area(text: str) -> float:
    """Area of a "W x L" string as ocr_hints writes it; 0 if it does not parse."""
    m = re.match(r"\s*([\d.]+)\s*x\s*([\d.]+)", text)
    return float(m.group(1)) * float(m.group(2)) if m else 0.0


def _same_dims(w: float, length: float, room_w: float, room_l: float) -> bool:
    """True if W x L matches a room's W x L within ROOM_DIM_TOL, in either orientation."""
    def close(a: float, b: float) -> bool:
        return abs(a - b) <= ROOM_DIM_TOL * b
    return (close(w, room_w) and close(length, room_l)) or (close(w, room_l) and close(length, room_w))


def _dedupe(sizes: list[dict]) -> list[dict]:
    """Keep the first of each pair of reads within ROOM_DIM_TOL on both dims and area."""
    kept: list[dict] = []
    for size in sizes:
        area = size["width_m"] * size["length_m"]
        if not any(_same_dims(size["width_m"], size["length_m"], k["width_m"], k["length_m"])
                   and abs(area - k["width_m"] * k["length_m"]) <= ROOM_DIM_TOL * k["width_m"] * k["length_m"] + 1e-9
                   for k in kept):
            kept.append(size)
    return kept


def apply_hints(raw: dict, hints: dict) -> tuple[dict, dict]:
    """Apply OCR floor sizes to the model's raw answer, before clean(). Returns (raw, sources).

    The input is not mutated. OCR sizes that match a printed room dim (ROOM_DIM_TOL,
    either orientation) are room labels and are dropped first.

    With AI floor_sizes, a candidate qualifies for a floor only if OCR area / AI floor
    area is in OCR_MATCH_RATIO and its area is at least OCR_FLOOR_ROOM_SHARE of the
    floor's AI room total. If a floor has two or more qualifying candidates, it is
    skipped as ambiguous. The rest are matched greedily by smallest relative
    difference, each candidate used at most once.

    Without AI floor_sizes, one OCR size can only become floor 1 of a one-floor house.
    It must be in OCR_ROOM_RATIO of the room total and not below it (upscale only),
    and no smaller than the largest OCR dim. With more than one floor and no AI
    floor_sizes, nothing is overridden.

    Rooms on an overridden floor are rescaled to the OCR area when their total is
    off by more than RESCALE_TOLERANCE, up or down. Each overridden floor entry
    gets "scaled": True, and clean() skips rescaling those floors. The marker is
    removed from the model's own entries first, so the model cannot set it.

    sources["floor_override"] lists, by floor, each applied override as
    {"floor", "ai_area", "ocr_area", "basis"} and each skipped floor as
    {"floor", "skipped": "ambiguous"}. basis is "floor_size" when the AI gave a floor
    size, or "rooms" when ai_area is the AI room total. The list is [] if nothing happened.
    """
    out = copy.deepcopy(raw)
    sources = {"floor_sizes": "ai", "ocr_lines": hints.get("ocr_lines", 0), "floor_override": []}
    if isinstance(out, dict) and isinstance(out.get("floor_sizes"), list):
        for s in out["floor_sizes"]:
            if isinstance(s, dict):
                s.pop("scaled", None)
    ocr_sizes = hints.get("floor_sizes") or []
    if not ocr_sizes or not isinstance(raw, dict):
        return out, sources
    floors = int(_num(raw.get("floors"), 1, 5, 1))
    rooms = out.get("rooms") if isinstance(out.get("rooms"), list) else []
    rooms = [r for r in rooms[:30] if isinstance(r, dict)]  # clean() reads at most 30

    def room_floor(r):
        f = int(_num(r.get("floor"), 1, 5, 0)) or None
        return f if f is not None else (1 if floors == 1 else None)

    def floor_rooms(floor):
        """(rooms on the floor, their total area), with the same clamps clean() uses."""
        on = [r for r in rooms if room_floor(r) == floor]
        total = sum(_num(r.get("width_m"), 0.5, 30, 0.5) * _num(r.get("length_m"), 0.5, 30, 0.5)
                    for r in on)
        return on, total

    def size_area(size) -> float:
        return size["width_m"] * size["length_m"]

    if floors > 1 and any(int(_num(r.get("floor"), 1, 5, 0)) == 0 for r in rooms):
        # Without a floor on every room, the rooms cannot be assigned to floors, so no floor can be checked.
        sources["floor_override"] = [{"skipped": "rooms_without_floor"}]
        return out, sources
    room_dims = [(_num(r.get("width_m"), 0.5, 30, 0.5), _num(r.get("length_m"), 0.5, 30, 0.5))
                 for r in rooms]
    candidates = [size for size in ocr_sizes
                  if not any(_same_dims(size["width_m"], size["length_m"], w, l) for w, l in room_dims)]
    candidates = _dedupe(candidates)
    if not candidates:
        return out, sources

    overrides = {}  # floor -> (OCR size, reference area, basis)
    skipped = []
    ai_areas = _floor_areas(raw)
    if ai_areas:
        pairs = []  # (relative difference, floor, index into candidates)
        for floor, ai_area in ai_areas.items():
            _, room_total = floor_rooms(floor)
            qualifying = [i for i, size in enumerate(candidates)
                          if OCR_MATCH_RATIO[0] <= size_area(size) / ai_area <= OCR_MATCH_RATIO[1]
                          and size_area(size) >= OCR_FLOOR_ROOM_SHARE * room_total]
            if len(qualifying) > 1:
                skipped.append(floor)
                continue
            for i in qualifying:
                pairs.append((abs(size_area(candidates[i]) / ai_area - 1), floor, i))
        used = set()
        for _, floor, i in sorted(pairs):
            if floor in overrides or i in used:
                continue
            overrides[floor] = (candidates[i], ai_areas[floor], "floor_size")
            used.add(i)
    elif floors == 1 and len(candidates) == 1:
        size = candidates[0]
        area = size_area(size)
        dim_max = max((_dim_area(d["text"]) for d in hints.get("dims") or []), default=0.0)
        on, total = floor_rooms(1)
        if (on and area >= dim_max and OCR_ROOM_RATIO[0] <= area / total <= OCR_ROOM_RATIO[1]
                and area >= total):
            overrides[1] = (size, total, "rooms")
    if not overrides and not skipped:
        return out, sources

    if overrides:
        kept = [s for s in (out.get("floor_sizes") if isinstance(out.get("floor_sizes"), list) else [])
                if not (isinstance(s, dict) and int(_num(s.get("floor"), 1, 5, 0)) in overrides)]
        out["floor_sizes"] = kept + [
            {"floor": f, "width_m": size["width_m"], "length_m": size["length_m"], "scaled": True}
            for f, (size, _, _) in overrides.items()
        ]
        for floor, (size, _, _) in overrides.items():
            ocr_area = size_area(size)
            on_floor, total = floor_rooms(floor)
            if on_floor and abs(total / ocr_area - 1) > RESCALE_TOLERANCE:
                k = math.sqrt(ocr_area / total)
                for r in on_floor:
                    r["width_m"] = _num(r.get("width_m"), 0.5, 30, 0.5) * k
                    r["length_m"] = _num(r.get("length_m"), 0.5, 30, 0.5) * k
        sources["floor_sizes"] = "ocr"

    entries = [{"floor": f, "ai_area": round(ref, 2), "ocr_area": round(size_area(size), 2), "basis": basis}
               for f, (size, ref, basis) in overrides.items()]
    entries += [{"floor": f, "skipped": "ambiguous"} for f in skipped]
    sources["floor_override"] = sorted(entries, key=lambda e: e.get("floor", 0))
    return out, sources


def ocr_enabled() -> bool:
    """True unless PLAN_OCR_HINTS is exactly "0". On by default since 2026-12-01 (full-resolution OCR).

    Any other value, or unset, enables OCR. Whether OCR actually runs also needs the model
    (plan_ocr.available()); without it the read goes ahead with the AI only.
    Read on every call, not at import, so tests can monkeypatch the environment.
    """
    return os.environ.get("PLAN_OCR_HINTS", "").strip() != "0"


def plan_cache_key(image: bytes) -> str:
    """Cache key for one read. The OCR flag is part of it, so OCR-on and OCR-off reads never share an entry.

    Note: the default path is now ":ocr". Old ":no-ocr" entries were made with OCR off, which is
    what PLAN_OCR_HINTS=0 gives now, so they stay correct and are never served for default reads.
    """
    return hashlib.sha256(image).hexdigest() + (":ocr" if ocr_enabled() else ":no-ocr")


def _cacheable(result: dict) -> bool:
    """A read is cached only if it had what its cache key promises.

    With OCR on, a read whose OCR did not run to completion (model missing, timed out, busy,
    error) is AI-only, and must not be served later as if it had OCR. With OCR off, every read is AI-only by design.
    """
    if not ocr_enabled():
        return True
    return result.get("sources", {}).get("ocr") == "ok"


def _flatten_white(im: Image.Image) -> Image.Image:
    """RGB copy of im with any transparency composited onto white."""
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        rgba = im.convert("RGBA")
        white = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        return Image.alpha_composite(white, rgba).convert("RGB")
    return im.convert("RGB")


def _floor_plan_crop(image: bytes, lines: list[dict]) -> tuple[bytes, str, list[int]] | None:
    """(AI image, mime, bbox) cropped to the floor plan, when the page holds several drawings and
    that box covers under CROP_MAX_AREA_FRAC of the page. None otherwise, including for bytes that
    do not decode. The bbox is in whole pixels of the full upload, rounded outward."""
    try:
        im = _open_checked(image)
    except PlanError:
        return None
    with im:
        w, h = im.size
        box = pd.floor_plan_bbox(lines, w, h)
        if box is None:
            return None
        x0 = max(0, math.floor(round(box[0], 3)))
        y0 = max(0, math.floor(round(box[1], 3)))
        x1 = min(w, math.ceil(round(box[2], 3)))
        y1 = min(h, math.ceil(round(box[3], 3)))
        if x1 <= x0 or y1 <= y0:
            return None
        if (x1 - x0) * (y1 - y0) >= CROP_MAX_AREA_FRAC * w * h:
            return None
        buf = io.BytesIO()
        _flatten_white(im.crop((x0, y0, x1, y1))).save(buf, "JPEG", quality=CROP_JPEG_QUALITY)
    ai_bytes, ai_mime = ai_image(buf.getvalue(), "image/jpeg")
    return ai_bytes, ai_mime, [x0, y0, x1, y1]


def ai_image(image: bytes, mime: str) -> tuple[bytes, str]:
    """The copy the model reads: long edge AI_LONG_EDGE, flattened onto white, JPEG q85.

    An image whose long edge is already at most AI_LONG_EDGE and that decodes cleanly is
    returned as the same bytes, not re-encoded. Input that does not decode, or is over
    MAX_PIXELS, raises PlanError("bad_image"). The full upload is never sent to the model.
    """
    with _open_checked(image) as im:
        w, h = im.size
        if max(w, h) <= AI_LONG_EDGE:
            return image, mime
        flat = _flatten_white(im)
    scale = AI_LONG_EDGE / max(w, h)
    size = (max(1, round(w * scale)), max(1, round(h * scale)))
    flat = flat.resize(size, Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    flat.save(buf, "JPEG", quality=AI_JPEG_QUALITY)
    return buf.getvalue(), "image/jpeg"


def _expire(resp, expired: threading.Event) -> None:
    """Watchdog: mark the read as past its deadline and wake a thread blocked in recv."""
    expired.set()
    try:
        # shutdown, not close: only shutdown wakes a thread blocked in recv.
        resp.fp.raw._sock.shutdown(socket.SHUT_RDWR)
    # shortcut: relies on http.client internals (fp.raw._sock); if missing, only IDLE_S bounds a stall.
    except Exception:
        pass


def _submit_ocr(image: bytes, ocr):
    """Queue one OCR job on the pool. Returns None only while a timed-out job is still running.

    An overlapping job that is not timed out just queues behind the running one.
    """
    global _ocr_future
    with _ocr_gate:
        if _ocr_timed_out is not None and not _ocr_timed_out.done():
            return None
        _ocr_future = _ocr_pool.submit(ocr, image)
        return _ocr_future


def _mark_timed_out(future) -> None:
    global _ocr_timed_out
    with _ocr_gate:
        _ocr_timed_out = future


def _image_size(image: bytes, lines: list[dict]) -> tuple[float, float]:
    """Pixel size of the plan. If the bytes do not decode, the extent of the OCR boxes stands in."""
    if not lines:
        return 0.0, 0.0
    try:
        with Image.open(io.BytesIO(image)) as im:
            return float(im.width), float(im.height)
    except Exception:
        pts = [p for ln in pd.usable_lines(lines) for p in ln["box"]]
        if not pts:
            return 0.0, 0.0
        return max(p[0] for p in pts), max(p[1] for p in pts)


def _dims_info(image: bytes, lines: list[dict]) -> dict:
    """Dimension numbers, axis chains and drawing-area Thai labels from the OCR lines."""
    img_w, img_h = _image_size(image, lines)
    dims = pd.floor_plan_dims(lines, pd.dimension_numbers(lines), img_w, img_h)
    area = pd.drawing_area(lines, dims, img_w, img_h)
    labels, dropped = pd.split_labels(lines, area)
    ref = ((area[0] + area[2]) / 2, (area[1] + area[3]) / 2)
    return {"dims": dims, "summary": pd.axis_summary(pd.chains(dims), ref=ref),
            "labels": labels, "labels_dropped": dropped}


def ocr_paragraph(image: bytes, lines: list[dict], hints: dict) -> tuple[str, dict]:
    """(prompt paragraph, dims info). Dimension chains when at least 2 numbers are found, else the
    W x L hint text. Thai labels are limited to the drawing area in both cases."""
    info = _dims_info(image, lines)
    if len(info["dims"]) >= 2:
        return pd.dims_hint_text(info["summary"], info["labels"]), info
    return hint_text({**hints, "labels": info["labels"]}), info


def _dims_source(info: dict) -> dict:
    s = info["summary"]
    return {"x_segments": s["x"]["segments"], "y_segments": s["y"]["segments"],
            "x_total": s["x"]["total"], "y_total": s["y"]["total"],
            "labels_kept": len(info["labels"]), "labels_dropped": info["labels_dropped"]}


def _ocr_hints_for(image: bytes, ocr) -> tuple[dict, str, list[dict]]:
    """(hints, status, lines) with status ok | unavailable | error | timeout | busy. Never raises.
    lines are the raw OCR lines when status is ok, otherwise [].

    ocr=None uses plan_ocr.read_lines when plan_ocr.available(). OCR runs on a
    background thread and waits at most OCR_BUDGET_S from submission, so queue
    time counts too. A job that goes over budget is left running and its result
    discarded. Only while that timed-out job is still running do later reads get
    "busy" without waiting; overlapping reads otherwise queue on the OCR thread.
    """
    global _ocr_warned
    empty = ocr_hints([])
    if ocr is None:
        if not plan_ocr.available():
            if not _ocr_warned:
                _ocr_warned = True
                log.warning("plan OCR unavailable; reading with AI only")
            return empty, "unavailable", []
        ocr = functools.partial(plan_ocr.read_lines, max_side=OCR_MAX_SIDE,
                                timeout_s=max(OCR_BUDGET_S - 1.0, 1.0))
    future = _submit_ocr(image, ocr)
    if future is None:
        log.warning("plan OCR still running from a timed-out read; reading with AI only")
        return empty, "busy", []
    try:
        lines = future.result(timeout=OCR_BUDGET_S)
        hints = ocr_hints(lines)
    except FutureTimeout:
        _mark_timed_out(future)
        log.warning("plan OCR over budget (%.1fs, queue time included); reading with AI only", OCR_BUDGET_S)
        return empty, "timeout", []
    except Exception as e:
        log.warning("plan OCR failed; reading with AI only: %s", e)
        return empty, "error", []
    return hints, "ok", lines


def read_plan(image: bytes, mime: str, *, ocr=None) -> dict:
    """One streamed model call, after OCR hints. Never retried: a failed call may still be billed."""
    key = os.environ.get("TOKENME_API_KEY", "").strip()
    if not key:
        raise PlanError("config")
    # The flag is read here and again at submit (plan_cache_key). A known narrow race:
    # if it changed between the two, a read could be cached under the wrong key. This is
    # acceptable because PLAN_OCR_HINTS is process config that does not change at runtime.
    # Refuses undecodable or oversized input before OCR runs or anything is sent.
    ai_bytes, ai_mime = ai_image(image, mime)
    hints = None  # None: OCR is off, so there are no hints and no override
    lines: list[dict] = []
    if ocr is not None or ocr_enabled():
        hints, ocr_status, lines = _ocr_hints_for(image, ocr)
    else:
        ocr_status = "disabled"
    paragraph = ""
    dims_info = None
    if hints is not None:
        try:
            paragraph, dims_info = ocr_paragraph(image, lines, hints)
        except Exception as e:  # the dims hint is optional: the AI read still goes ahead without it
            log.warning("plan dims hint failed; reading without it: %s", e)
            paragraph, dims_info, ocr_status = "", None, "error"
    prompt = PROMPT + "\n\n" + paragraph if paragraph else PROMPT
    crop = None
    if ocr_status == "ok":
        try:
            cropped = _floor_plan_crop(image, lines)
        except Exception as e:  # the crop is optional: the read goes ahead on the full page
            log.warning("plan floor-plan crop failed; reading the full page: %s", e)
            cropped = None
        if cropped is not None:
            ai_bytes, ai_mime, crop = cropped
    b64 = base64.b64encode(ai_bytes).decode()
    body = json.dumps({
        "model": MODEL,
        "temperature": 0,
        "max_tokens": MAX_TOKENS,
        "stream": True,
        # With thinking on, the model spent all 20k tokens reasoning and answered nothing.
        "chat_template_kwargs": {"thinking": False},
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": f"data:{ai_mime};base64,{b64}"}},
        ]}],
    }).encode()
    req = urllib.request.Request(URL, body, {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
    })
    start = time.monotonic()
    parts: list[str] = []
    data_lines = 0
    finish_reason = None
    expired = threading.Event()
    timer = None
    try:
        with urllib.request.urlopen(req, timeout=IDLE_S) as r:
            timer = threading.Timer(TIMEOUT_S - (time.monotonic() - start), _expire, (r, expired))
            timer.daemon = True
            timer.start()
            for raw in r:
                if time.monotonic() - start > TIMEOUT_S:
                    log.warning("plan read: deadline after %.0fs", time.monotonic() - start)
                    raise PlanError("timeout")
                line = raw.decode("utf-8").strip()
                if not line or not line.startswith("data:"):
                    continue
                data_lines += 1
                payload = line[len("data:"):].strip()
                if payload == "[DONE]":
                    break
                chunk = json.loads(payload)
                if not isinstance(chunk, dict):
                    continue
                error = chunk.get("error")
                if error:
                    log.warning("plan read: error in stream: %s", str(error)[:200])
                    codes = {str(error.get(k)) for k in ("code", "status")} if isinstance(error, dict) else set()
                    raise PlanError("budget" if codes & {"402", "429"} else "upstream")
                choices = chunk.get("choices")
                if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
                    continue
                if choices[0].get("finish_reason") is not None:
                    finish_reason = choices[0]["finish_reason"]
                delta = choices[0].get("delta")
                if not isinstance(delta, dict):
                    continue
                content = delta.get("content")
                if isinstance(content, str):
                    parts.append(content)  # reasoning_content is ignored
    except PlanError:
        raise
    except urllib.error.HTTPError as e:
        try:
            detail = e.read().decode("utf-8", errors="replace")
        except Exception:
            detail = ""
        log.warning("plan read: HTTP %s after %.0fs: %s", e.code, time.monotonic() - start, detail[:200])
        raise PlanError("budget" if e.code in (402, 429) else "upstream")
    except (socket.timeout, TimeoutError) as e:
        log.warning("plan read: %s after %.0fs", type(e).__name__, time.monotonic() - start)
        raise PlanError("timeout")
    except (urllib.error.URLError, OSError, http.client.HTTPException, json.JSONDecodeError, UnicodeDecodeError) as e:
        log.warning("plan read: %s after %.0fs", type(e).__name__, time.monotonic() - start)
        raise PlanError("upstream")
    finally:
        if timer is not None:
            timer.cancel()
        if expired.is_set():
            # Any error raised here was likely caused by the watchdog's shutdown; the deadline is the real cause.
            log.warning("plan read: total deadline %.0fs hit", TIMEOUT_S)
            raise PlanError("timeout")
    text = "".join(parts)
    if not text:
        log.warning("plan read: no content after %.0fs (finish_reason=%s, %d data lines)",
                    time.monotonic() - start, finish_reason, data_lines)
    else:
        log.info("plan read: ok in %.0fs, %d chars", time.monotonic() - start, len(text))
    raw = parse_raw(text)  # empty text raises PlanError("unreadable")
    if hints is None:
        sources = {"floor_sizes": "ai", "ocr_lines": 0, "floor_override": []}
    else:
        raw, sources = apply_hints(raw, hints)
    result = clean(raw)
    result["sources"] = {**sources, "ocr": ocr_status}
    if dims_info is not None and ocr_status == "ok":
        result["sources"]["dims"] = _dims_source(dims_info)
    if crop is not None:
        result["sources"]["crop"] = {"bbox": crop, "reason": "multiple_drawings"}
    return result


class PlanJobs:
    """Background reads with a per-IP and a site-wide daily cap and a result cache.

    The cache and the daily total (which caps the AI cost) persist in ml/cache.
    shortcut: per-IP counts and jobs still reset on restart, so no IP is written to disk; move to sqlite if abuse shows up.
    """

    def __init__(self, reader=read_plan, workers: int = 2, now=time.time, cache_file: Path | None = CACHE_FILE):
        self._reader = reader
        self._now = now
        self._pool = ThreadPoolExecutor(max_workers=workers)
        self._lock = threading.Lock()
        self._jobs: dict[str, dict] = {}
        self._cache: OrderedDict[str, dict] = OrderedDict()
        self._cache_file = cache_file  # None keeps the cache in memory only
        self._load_cache()
        self._per_ip: dict[tuple[str, str], int] = {}
        self._usage_file = cache_file.with_name("plan_usage.json") if cache_file else None
        self._per_day: dict[str, int] = self._load_usage()

    def _day(self) -> str:
        return datetime.fromtimestamp(self._now(), BANGKOK).strftime("%Y-%m-%d")

    def _load_cache(self) -> None:
        """Fill the cache from disk. A missing file is silent; anything bad starts empty."""
        if self._cache_file is None:
            return
        try:
            data = json.loads(self._cache_file.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("version") != CACHE_VERSION:
                raise ValueError(f"not version {CACHE_VERSION}")
            if not isinstance(data.get("reads"), list):
                raise ValueError("reads is not a list")
            reads = [(digest, result) for digest, result in data["reads"]]
            if not all(isinstance(d, str) and isinstance(r, dict) for d, r in reads):
                raise ValueError("bad read entry")
        except FileNotFoundError:
            return
        except (OSError, ValueError, TypeError) as e:
            log.warning("plan cache %s ignored: %s", self._cache_file, e)
            return
        for digest, result in reads[-CACHE_SIZE:]:  # oldest first, so the newest stay
            self._cache[digest] = result

    def _load_usage(self) -> dict[str, int]:
        """{day: reads} from disk. A missing file is silent; anything bad starts at zero."""
        if self._usage_file is None:
            return {}
        try:
            data = json.loads(self._usage_file.read_text(encoding="utf-8"))
            return {str(data["day"]): int(data["reads"])}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, TypeError, KeyError) as e:
            log.warning("plan usage %s ignored: %s", self._usage_file, e)
            return {}

    def _count(self, day: str, client: str, n: int) -> None:
        """Add n reads to both counters and save the daily total. Caller holds self._lock."""
        self._per_ip[(day, client)] = self._per_ip.get((day, client), 0) + n
        self._per_day[day] = self._per_day.get(day, 0) + n
        self._write_json(self._usage_file, {"day": day, "reads": self._per_day[day]})

    def _save_cache(self) -> None:
        """Write the whole cache. Caller holds self._lock."""
        self._write_json(self._cache_file,
                         {"version": CACHE_VERSION, "reads": [[d, r] for d, r in self._cache.items()]})

    @staticmethod
    def _write_json(path: Path | None, data: dict) -> None:
        """Write atomically; None is a no-op. A failure is logged, never raised."""
        if path is None:
            return
        tmp = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(json.dumps(data, ensure_ascii=False))
            os.replace(tmp, path)
        except OSError as e:
            log.warning("plan cache save to %s failed: %s", path, e)
            if tmp is not None:
                with contextlib.suppress(OSError):
                    os.unlink(tmp)

    def submit(self, image: bytes, mime: str, client: str) -> dict:
        digest = plan_cache_key(image)  # reads the OCR flag too; see the note in read_plan
        with self._lock:
            now = self._now()
            for jid in [j for j, v in self._jobs.items() if now - v["created"] > JOB_TTL_S]:
                del self._jobs[jid]
            job_id = uuid.uuid4().hex
            if digest in self._cache:
                self._cache.move_to_end(digest)
                self._jobs[job_id] = {"status": "done", "result": self._cache[digest], "created": now}
                return self.get(job_id)
            day = self._day()
            if self._per_ip.get((day, client), 0) >= PER_IP_PER_DAY:
                raise PlanError("limit_ip")
            if self._per_day.get(day, 0) >= PER_DAY:
                raise PlanError("limit_day")
            if sum(1 for v in self._jobs.values() if v["status"] == "pending") >= MAX_PENDING:
                raise PlanError("busy")
            self._count(day, client, 1)
            self._jobs[job_id] = {"status": "pending", "created": now}
        self._pool.submit(self._run, job_id, digest, image, mime, day, client)
        return self.get(job_id)

    def _run(self, job_id: str, digest: str, image: bytes, mime: str, day: str, client: str) -> None:
        try:
            result = self._reader(image, mime)
        except PlanError as e:
            update = {"status": "error", "code": e.code}
            if e.code in FREE_ERRORS:
                with self._lock:
                    self._count(day, client, -1)
        except Exception:  # a bug must not leave the page polling forever
            log.exception("plan job %s crashed", job_id)
            update = {"status": "error", "code": "upstream"}
        else:
            update = {"status": "done", "result": result}
            if _cacheable(result):
                with self._lock:
                    self._cache[digest] = result
                    while len(self._cache) > CACHE_SIZE:
                        self._cache.popitem(last=False)
                    self._save_cache()  # under the lock so a slower write cannot overwrite a newer snapshot
        with self._lock:
            if job_id in self._jobs:
                self._jobs[job_id].update(update)

    def get(self, job_id: str) -> dict | None:
        job = self._jobs.get(job_id)
        if job is None:
            return None
        out = {"job_id": job_id, "status": job["status"]}
        if "result" in job:
            out["result"] = job["result"]
        if "code" in job:
            out["code"] = job["code"]
        return out
