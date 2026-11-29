"""OpenThai 2.1 OCR Text wrapper for floor-plan images (ONNX Runtime, CPU).

Optional at runtime: callers check available() and treat any failure as "no
OCR hints". Weights come from fetch_ocr.py into ml/models/ocr/ (gitignored).
"""
import math
import threading
import time
from pathlib import Path

OCR_DIR = Path(__file__).resolve().parent / "models" / "ocr" / "OpenThai2.1-OCR-Text"

# Set by read_lines() on success only, as one new dict per call (atomic swap).
last_stats: dict = {}

_lock = threading.Lock()
# LineOCR.read is not verified as thread-safe, so every engine call is serialised.
_read_lock = threading.Lock()
_engine = None
_DEDUP_RADIUS_PX = 10.0


def status() -> tuple[bool, str]:
    """(True, model dir) when OCR can run; (False, reason) otherwise."""
    try:
        import onnxruntime  # noqa: F401
    except Exception:
        return False, "onnxruntime not installed"
    if not (OCR_DIR / "det.onnx").exists():
        return False, "model missing"
    return True, str(OCR_DIR)


def available() -> bool:
    return status()[0]


def _get_engine():
    """Create the LineOCR once per process, under a lock."""
    global _engine
    with _lock:
        if _engine is None:
            import sys

            if str(OCR_DIR) not in sys.path:
                sys.path.insert(0, str(OCR_DIR))
            from runtime.line_engine import LineOCR

            _engine = LineOCR(str(OCR_DIR), threads=2)
        return _engine


def _unrotate_box(box, angle, w, h):
    """Map a box from the copy rotated by `angle` clockwise back to the original.

    w and h are the original image's width and height. For 90 degrees a rotated
    point (x, y) came from original (y, h - x).
    """
    if angle == 0:
        return [[x, y] for x, y in box]
    if angle == 90:
        return [[y, h - x] for x, y in box]
    raise ValueError(f"unsupported rotation: {angle}")


def _scale_box(box, factor):
    return [[x * factor, y * factor] for x, y in box]


def _norm_text(text: str) -> str:
    return "".join(text.split()).lower()


def _centre(box):
    xs = [p[0] for p in box]
    ys = [p[1] for p in box]
    return (sum(xs) / len(xs), sum(ys) / len(ys))


def _dedup(lines):
    """Drop a line whose text repeats an earlier line with a centre within 10 px."""
    kept = []
    for line in lines:
        text = _norm_text(line["text"])
        centre = _centre(line["box"])
        duplicate = any(
            _norm_text(k["text"]) == text
            and math.dist(_centre(k["box"]), centre) <= _DEDUP_RADIUS_PX
            for k in kept
        )
        if not duplicate:
            kept.append(line)
    return kept


PREPROC_OPTIONS = ("none", "upscale", "denoise", "both")
DEFAULT_PREPROC = "upscale"
# Median line-box height below which text is re-read at 2x.
_SMALL_TEXT_PX = 22.0
_UPSCALE_FACTOR = 2.0


def _median_box_height(lines) -> float:
    """Median vertical extent of the line boxes, or 0.0 when there are none."""
    heights = sorted(max(p[1] for p in ln["box"]) - min(p[1] for p in ln["box"])
                     for ln in lines)
    if not heights:
        return 0.0
    mid = len(heights) // 2
    if len(heights) % 2:
        return float(heights[mid])
    return (heights[mid - 1] + heights[mid]) / 2.0


def _lines_to_original(lines, factor: float):
    """Copy of lines whose boxes were read from an image enlarged by `factor`."""
    return [
        {"text": ln["text"], "confidence": ln["confidence"],
         "box": _scale_box(ln["box"], 1.0 / factor)}
        for ln in lines
    ]


def _needs_upscale(lines) -> bool:
    """Small or missing text: the first pass found nothing, or text is under 22 px."""
    return not lines or _median_box_height(lines) < _SMALL_TEXT_PX


def _resolve_preproc(preproc: str):
    """(denoise, upscale) flags for a preproc option name."""
    if preproc not in PREPROC_OPTIONS:
        raise ValueError(f"unknown preproc: {preproc!r}")
    return preproc in ("denoise", "both"), preproc in ("upscale", "both")


def _preproc_name(*, denoised: bool, upscaled: bool) -> str:
    """Name of the preprocessing actually applied to a read."""
    if denoised and upscaled:
        return "both"
    if denoised:
        return "denoise"
    if upscaled:
        return "upscale"
    return "none"


def _denoise(img):
    """Gentle grey-level non-local-means denoise, then an unsharp mask."""
    import cv2

    grey = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    grey = cv2.fastNlMeansDenoising(grey, None, 7, 7, 21)
    img = cv2.cvtColor(grey, cv2.COLOR_GRAY2BGR)
    blurred = cv2.GaussianBlur(img, (0, 0), 1.0)
    return cv2.addWeighted(img, 1.5, blurred, -0.5, 0)


def _read_passes(engine, img, rotations, start, timeout_s):
    """Run the engine on each rotation. Boxes come back in img's pixel coordinates."""
    import cv2

    out = []
    passes = 0
    sh, sw = img.shape[:2]
    for angle in rotations:
        if passes and time.monotonic() - start > timeout_s:
            break  # over budget: keep what was read so far
        src = img if angle == 0 else cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE)
        with _read_lock:
            result = engine.read(src)
        passes += 1
        for ln in result["lines"]:
            out.append({"text": ln["text"], "confidence": float(ln["confidence"]),
                        "box": _unrotate_box(ln["box"], angle, sw, sh)})
    return out, passes


def read_lines(image: bytes, *, rotations=(0, 90), max_side=2400, timeout_s=5.0,
               preproc=DEFAULT_PREPROC):
    """OCR a PNG/JPEG image. Returns dicts with text, confidence and box in the
    original image's pixel coordinates, de-duplicated across rotations.

    preproc selects the steps: "denoise" (grey NL-means and unsharp mask),
    "upscale" (a 2x re-read when text is small or nothing was found) or "both".
    The upscaled pass only runs inside the timeout budget.

    Raises ValueError if the bytes do not decode to an image. Engine errors
    (model load, inference) propagate unchanged. Callers such as read_plan
    treat any exception as "no OCR hints" and fall back to AI-only.

    last_stats is replaced only on success; a failed call leaves the previous
    value untouched.
    """
    global last_stats
    import cv2
    import numpy as np

    do_denoise, do_upscale = _resolve_preproc(preproc)
    start = time.monotonic()
    img = cv2.imdecode(np.frombuffer(image, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError("could not decode image")

    h, w = img.shape[:2]
    scale = min(1.0, max_side / max(h, w))
    if scale < 1.0:
        img = cv2.resize(
            img, (round(w * scale), round(h * scale)), interpolation=cv2.INTER_AREA
        )
    denoised = do_denoise
    if denoised:
        img = _denoise(img)

    engine = _get_engine()
    raw, passes = _read_passes(engine, img, rotations, start, timeout_s)
    out = [dict(ln, box=_scale_box(ln["box"], 1.0 / scale)) for ln in raw]

    upscaled = False
    if do_upscale and _needs_upscale(raw) and time.monotonic() - start < timeout_s:
        big = cv2.resize(img, None, fx=_UPSCALE_FACTOR, fy=_UPSCALE_FACTOR,
                         interpolation=cv2.INTER_CUBIC)
        raw2, passes2 = _read_passes(engine, big, rotations, start, timeout_s)
        passes += passes2
        upscaled = True
        out.extend(_lines_to_original(
            [dict(ln, box=_scale_box(ln["box"], 1.0 / scale)) for ln in raw2],
            _UPSCALE_FACTOR))

    last_stats = {
        "elapsed": time.monotonic() - start,
        "passes": passes,
        "scale": scale,
        "upscaled": upscaled,
        "preproc": _preproc_name(denoised=denoised, upscaled=upscaled),
    }
    return _dedup(out)
