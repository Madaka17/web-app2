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


def available() -> bool:
    try:
        import onnxruntime  # noqa: F401
    except Exception:
        return False
    return (OCR_DIR / "det.onnx").exists()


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


def read_lines(image: bytes, *, rotations=(0, 90), max_side=2400, timeout_s=5.0):
    """OCR a PNG/JPEG image. Returns dicts with text, confidence and box in the
    original image's pixel coordinates, de-duplicated across rotations.

    Raises ValueError if the bytes do not decode to an image. Engine errors
    (model load, inference) propagate unchanged. Callers such as read_plan
    treat any exception as "no OCR hints" and fall back to AI-only.

    last_stats is replaced only on success; a failed call leaves the previous
    value untouched.
    """
    global last_stats
    import cv2
    import numpy as np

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
    sh, sw = img.shape[:2]

    engine = _get_engine()
    out = []
    passes = 0
    for angle in rotations:
        if passes and time.monotonic() - start > timeout_s:
            break  # over budget: keep what was read so far
        src = img if angle == 0 else cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE)
        with _read_lock:
            result = engine.read(src)
        passes += 1
        for ln in result["lines"]:
            box = _scale_box(_unrotate_box(ln["box"], angle, sw, sh), 1.0 / scale)
            out.append(
                {"text": ln["text"], "confidence": float(ln["confidence"]), "box": box}
            )

    last_stats = {
        "elapsed": time.monotonic() - start,
        "passes": passes,
        "scale": scale,
    }
    return _dedup(out)
