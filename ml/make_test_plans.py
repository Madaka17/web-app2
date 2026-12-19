"""Synthetic floor plans with ground truth, for testing the OCR read rate.

make_plan() draws a plan and returns (image, truth). The CLI writes a set of
plans under ml/test_data/plans/<variant>/ (gitignored).

Sizes are kept in whole centimetres so every dimension string is exact.
Truth boxes ("bbox", "rect") are in full-resolution pixels, before any
degradation. A label "collides" when it spills out of its room or overlaps
another label. Collisions are a layout failure, separate from OCR failures.

Thai marks: without raqm, Pillow's BASIC layout drops stacked Thai marks, a tone
mark (U+0E48-U+0E4B) or sara am (U+0E33) on the same consonant (ที่จอดรถ reads as
ทีจอดรถ). Vowel marks alone still draw correctly. Each room-name label therefore has
"marks_ok": False when its text has such a mark and raqm is unavailable. The eval
reports the strict room-name rate on marks_ok names only; that is the trustworthy
OCR fidelity number. Installing raqm makes every label marks_ok.
"""
import argparse
import io
import json
import random
import re
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont, features

# Windows fonts when present (the committed fixtures were made with them); IBM Plex Sans Thai on Linux
# (Noto Thai has no Latin digits, so dimensions would draw as empty boxes).
# Looped (Tahoma / IBM Plex Sans Thai Looped) and loopless (Leelawadee / IBM Plex Sans Thai) families either way.
_WINDOWS_FONTS = Path("C:/Windows/Fonts")
if _WINDOWS_FONTS.exists():
    FONT_DIR = _WINDOWS_FONTS
    FONT_FILES = ["tahoma.ttf", "tahomabd.ttf", "leelawad.ttf", "LeelawUI.ttf", "leelawdb.ttf"]
else:
    FONT_DIR = Path("/usr/share/fonts/truetype/ibm-plex")
    FONT_FILES = ["IBMPlexSansThaiLooped-Regular.ttf", "IBMPlexSansThaiLooped-Bold.ttf",
                  "IBMPlexSansThai-Regular.ttf", "IBMPlexSansThai-Medium.ttf", "IBMPlexSansThai-Bold.ttf"]

ROOM_NAMES = ["ห้องนอน 1", "ห้องนอน 2", "ห้องน้ำ", "ครัว", "ห้องนั่งเล่น", "ระเบียง", "ที่จอดรถ",
              "บันได", "โถง"]

MIN_ROOM_CM = 200
MARGIN_PX = 40
GAP_PX = 60
WALL_PX = 3
# Room labels keep this clear of the walls; they shrink in 2 px steps down to LABEL_MIN_PX.
LABEL_MARGIN_PX = 4
LABEL_MIN_PX = 10
LABEL_GAP_PX = 4
TEST_DATA_DIR = Path(__file__).resolve().parent / "test_data" / "plans"
# Marks BASIC layout misplaces: sara am U+0E33 and tone marks U+0E48-U+0E4B.
STACKED_MARKS = re.compile("[\u0e33\u0e48-\u0e4b]")


def _raqm_ok() -> bool:
    return bool(features.check("raqm"))


def marks_ok(name: str) -> bool:
    """True when BASIC layout draws the name correctly: no Thai marks, or raqm present."""
    return not STACKED_MARKS.search(name) or _raqm_ok()


def _fmt(cm: int) -> str:
    return f"{cm // 100}.{cm % 100:02d}"


def _pick_font(rng: random.Random, font_px: int):
    """Pick deterministically among the listed fonts that exist on this machine."""
    existing = [name for name in FONT_FILES if (FONT_DIR / name).exists()]
    if not existing:
        raise RuntimeError(
            f"none of {FONT_FILES} found in {FONT_DIR}; make_test_plans needs "
            "Tahoma/Leelawadee (Windows) or IBM Plex Sans Thai (Linux)"
        )
    name = rng.choice(existing)
    return name, ImageFont.truetype(str(FONT_DIR / name), font_px)


def _split_rooms(rng: random.Random, width_cm: int, length_cm: int, target: int):
    """Partition the floor into rectangles (x, y, w, h) in cm, each side >= MIN_ROOM_CM."""
    rooms = [(0, 0, width_cm, length_cm)]
    while len(rooms) < target:
        candidates = []
        for i, (x, y, w, h) in enumerate(rooms):
            if w >= 2 * MIN_ROOM_CM:
                candidates.append((i, "w"))
            if h >= 2 * MIN_ROOM_CM:
                candidates.append((i, "h"))
        if not candidates:
            break
        i, axis = rng.choice(candidates)
        x, y, w, h = rooms.pop(i)
        if axis == "w":
            cut = rng.randint(MIN_ROOM_CM, w - MIN_ROOM_CM)
            rooms += [(x, y, cut, h), (x + cut, y, w - cut, h)]
        else:
            cut = rng.randint(MIN_ROOM_CM, h - MIN_ROOM_CM)
            rooms += [(x, y, w, cut), (x, y + cut, w, h - cut)]
    return sorted(rooms, key=lambda r: (r[1], r[0]))


def _text_size(text, font):
    box = ImageDraw.Draw(Image.new("L", (1, 1))).textbbox((0, 0), text, font=font)
    return box[2] - box[0], box[3] - box[1]


def _vertical_box(xy, text, font):
    """The box _draw_vertical paints for text centred on xy (rotated, 2 px pad each side)."""
    tw, th = _text_size(text, font)
    rw, rh = th + 4, tw + 4
    x0 = int(xy[0] - rw / 2)
    y0 = int(xy[1] - rh / 2)
    return [x0, y0, x0 + rw, y0 + rh]


def _draw_vertical(canvas, xy, text, font):
    """Draw text rotated 90 degrees, centred on xy. Returns the drawn bbox."""
    box = ImageDraw.Draw(canvas).textbbox((0, 0), text, font=font)
    tw, th = box[2] - box[0] + 4, box[3] - box[1] + 4
    mask = Image.new("L", (tw, th), 0)
    ImageDraw.Draw(mask).text((2 - box[0], 2 - box[1]), text, font=font, fill=255)
    mask = mask.rotate(90, expand=True)
    box = _vertical_box(xy, text, font)
    canvas.paste((0, 0, 0), tuple(box), mask)
    return box


def _room_placement(font, name, dim, rect, rotated):
    """Centre the name and dim labels in rect. Returns (fits, name_pos, dim_pos).

    rotated=True sets the name and a rotated dim side by side; otherwise the name
    sits above a horizontal dim. fits is False when either label box is not inside
    rect shrunk by LABEL_MARGIN_PX on every side.
    """
    x0, y0, x1, y1 = rect
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    nw, nh = _text_size(name, font)
    dw, dh = _text_size(dim, font)
    if rotated:
        block_w = nw + LABEL_GAP_PX + (dh + 4)
        left = cx - block_w / 2
        name_pos = (left + nw / 2, cy)
        dim_pos = (left + nw + LABEL_GAP_PX + (dh + 4) / 2, cy)
    else:
        top = cy - (nh + LABEL_GAP_PX + dh) / 2
        name_pos = (cx, top + nh / 2)
        dim_pos = (cx, top + nh + LABEL_GAP_PX + dh / 2)
    draw = ImageDraw.Draw(Image.new("L", (1, 1)))
    name_box = _text_box(draw, name_pos, name, font)
    dim_box = _vertical_box(dim_pos, dim, font) if rotated else _text_box(draw, dim_pos, dim, font)
    inner = [x0 + LABEL_MARGIN_PX, y0 + LABEL_MARGIN_PX, x1 - LABEL_MARGIN_PX, y1 - LABEL_MARGIN_PX]
    fits = _inside(name_box, inner) and _inside(dim_box, inner)
    return fits, name_pos, dim_pos


def _place_room_labels(font_file, font_px, name, dim, rect, rotated):
    """Find a size and layout where a room's labels fit, or None.

    Tries the requested layout at font_px, then smaller in 2 px steps down to
    LABEL_MIN_PX. If none fits, tries the other layout (rotated dim <-> dim on a
    second line) at LABEL_MIN_PX. Returns (size, rotated, name_pos, dim_pos).
    """
    for size in range(font_px, LABEL_MIN_PX - 1, -2):
        font = ImageFont.truetype(str(FONT_DIR / font_file), size)
        fits, name_pos, dim_pos = _room_placement(font, name, dim, rect, rotated)
        if fits:
            return size, rotated, name_pos, dim_pos
    font = ImageFont.truetype(str(FONT_DIR / font_file), LABEL_MIN_PX)
    fits, name_pos, dim_pos = _room_placement(font, name, dim, rect, not rotated)
    if fits:
        return LABEL_MIN_PX, not rotated, name_pos, dim_pos
    return None


def _degrade(img: Image.Image, seed: int) -> Image.Image:
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=60)
    buf.seek(0)
    img = Image.open(buf).convert("RGB")
    arr = np.asarray(img).astype(np.float32)
    noise = np.random.default_rng(seed).normal(0.0, 6.0, arr.shape)
    arr = np.clip(arr + noise, 0, 255).astype(np.uint8)
    img = Image.fromarray(arr, "RGB")
    w, h = img.size
    return img.resize((round(w * 0.6), round(h * 0.6)), Image.Resampling.LANCZOS)


def _inside(box, rect) -> bool:
    return rect[0] <= box[0] and rect[1] <= box[1] and box[2] <= rect[2] and box[3] <= rect[3]


def _overlaps(a, b) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _mark_collisions(labels, rooms) -> int:
    """Set labels[i]["collides"]; return how many labels collide."""
    for i, label in enumerate(labels):
        collides = False
        if label["room"] is not None and not _inside(label["bbox"], rooms[label["room"]]["rect"]):
            collides = True
        for j, other in enumerate(labels):
            if j != i and _overlaps(label["bbox"], other["bbox"]):
                collides = True
                break
        label["collides"] = collides
    return sum(1 for label in labels if label["collides"])


def make_plan(seed: int, *, floors: int, vertical_dims: bool, font_px: int, degrade: bool,
              room_dims: bool = True):
    """Return (PIL.Image RGB, truth dict) for one synthetic plan.

    room_dims=False draws no per-room W x L label (room names and floor sizes stay).
    Truth geometry is the same either way, and the room_dim labels are left out.
    """
    if floors not in (1, 2):
        raise ValueError("floors must be 1 or 2")
    rng = random.Random(seed)
    font_file, font = _pick_font(rng, font_px)
    px_per_cm = rng.uniform(40, 60) / 100.0

    floor_specs = []
    for _ in range(floors):
        width_cm = rng.randint(600, 1600)
        length_cm = rng.randint(600, 1400)
        target = rng.randint(2, 5)
        names = ROOM_NAMES[:]
        rng.shuffle(names)
        rects = _split_rooms(rng, width_cm, length_cm, target)
        floor_specs.append((width_cm, length_cm, rects, names))

    # Top band, top to bottom: heading (2 floors only), floor size line, floor.
    heading_band = 2 * font_px if floors == 2 else 0
    dim_y = heading_band + font_px * 0.8 + 8
    floor_top = dim_y + font_px * 0.8 + 10
    total_w = 2 * MARGIN_PX + sum(round(w * px_per_cm) for w, _, _, _ in floor_specs)
    total_w += GAP_PX * (floors - 1)
    max_l = max(round(l * px_per_cm) for _, l, _, _ in floor_specs)
    total_h = round(floor_top + max_l + MARGIN_PX)
    img = Image.new("RGB", (total_w, total_h), (255, 255, 255))
    draw = ImageDraw.Draw(img)

    labels, floor_sizes, rooms_out = [], [], []
    x_cursor = MARGIN_PX
    for index, (width_cm, length_cm, rects, names) in enumerate(floor_specs):
        floor_no = index + 1
        fx0 = x_cursor
        fy0 = floor_top
        fw = round(width_cm * px_per_cm)
        fl = round(length_cm * px_per_cm)
        x_cursor += fw + GAP_PX

        if floors == 2:
            heading = f"แปลนชั้น {floor_no}"
            pos = (fx0 + fw / 2, font_px * 0.8)
            draw.text(pos, heading, font=font, fill=(0, 0, 0), anchor="mm")
            labels.append({"text": heading, "kind": "heading", "vertical": False, "room": None,
                           "bbox": _text_box(draw, pos, heading, font)})

        size_text = f"{_fmt(width_cm)} x {_fmt(length_cm)}"
        pos = (fx0 + fw / 2, dim_y)
        draw.text(pos, size_text, font=font, fill=(0, 0, 0), anchor="mm")
        labels.append({"text": size_text, "kind": "floor_dim", "vertical": False, "room": None,
                       "bbox": _text_box(draw, pos, size_text, font)})
        floor_sizes.append({"floor": floor_no, "width_m": width_cm / 100, "length_m": length_cm / 100})

        draw.rectangle([fx0, fy0, fx0 + fw, fy0 + fl], outline=(0, 0, 0), width=WALL_PX)
        for i, (rx, ry, rw, rh) in enumerate(rects):
            name = names[i]
            px0 = fx0 + rx * px_per_cm
            py0 = fy0 + ry * px_per_cm
            px1 = px0 + rw * px_per_cm
            py1 = py0 + rh * px_per_cm
            draw.rectangle([px0, py0, px1, py1], outline=(0, 0, 0), width=WALL_PX)
            room_index = len(rooms_out)
            rooms_out.append({
                "floor": floor_no, "name": name,
                "width_m": rw / 100, "length_m": rh / 100,
                "rect": [round(px0), round(py0), round(px1), round(py1)],
            })
            dim_text = f"{_fmt(rw)} x {_fmt(rh)}"
            # Placed with the dim present even when room_dims is off, so the name's
            # position does not depend on the flag.
            placed = _place_room_labels(font_file, font_px, name, dim_text,
                                        rooms_out[-1]["rect"], vertical_dims)
            if placed is None:
                # Last resort: the requested layout at full size, left flagged.
                placed = (font_px, vertical_dims) + _room_placement(
                    font, name, dim_text, rooms_out[-1]["rect"], vertical_dims)[1:]
            size, rotated, name_pos, dim_pos = placed
            label_font = font if size == font_px else ImageFont.truetype(str(FONT_DIR / font_file), size)
            draw.text(name_pos, name, font=label_font, fill=(0, 0, 0), anchor="mm")
            labels.append({"text": name, "kind": "room_name", "vertical": False, "room": room_index,
                           "font_px": size, "marks_ok": marks_ok(name),
                           "bbox": _text_box(draw, name_pos, name, label_font)})
            if room_dims:
                if rotated:
                    # Rotated dims sit beside the name, inside the same block.
                    box = _draw_vertical(img, dim_pos, dim_text, label_font)
                else:
                    draw.text(dim_pos, dim_text, font=label_font, fill=(0, 0, 0), anchor="mm")
                    box = _text_box(draw, dim_pos, dim_text, label_font)
                labels.append({"text": dim_text, "kind": "room_dim", "vertical": vertical_dims,
                               "rotated": rotated, "font_px": size, "room": room_index, "bbox": box})

    layout_collisions = _mark_collisions(labels, rooms_out)

    if degrade:
        img = _degrade(img, seed)

    truth = {
        "seed": seed,
        "floors": floors,
        "vertical_dims": vertical_dims,
        "font_px": font_px,
        "degrade": degrade,
        "font": font_file,
        "floor_sizes": floor_sizes,
        "rooms": rooms_out,
        "labels": labels,
        "layout_collisions": layout_collisions,
    }
    return img, truth


def _text_box(draw, pos, text, font):
    return [round(v) for v in draw.textbbox(pos, text, font=font, anchor="mm")]


VARIANTS = [
    (vertical, font_px, degrade)
    for vertical in (False, True)
    for font_px in (14, 22)
    for degrade in (False, True)
]


def variant_name(vertical: bool, font_px: int, degrade: bool) -> str:
    return f"vert{int(vertical)}_font{font_px}_{'degraded' if degrade else 'clean'}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--n", type=int, default=40, help="plans per variant")
    args = parser.parse_args()
    for vertical, font_px, degrade in VARIANTS:
        out_dir = TEST_DATA_DIR / variant_name(vertical, font_px, degrade)
        out_dir.mkdir(parents=True, exist_ok=True)
        truths = {}
        for seed in range(args.n):
            floors = 1 + seed % 2
            img, truth = make_plan(seed, floors=floors, vertical_dims=vertical,
                                   font_px=font_px, degrade=degrade)
            img.save(out_dir / f"{seed}.png")
            truths[f"{seed}.png"] = truth
        (out_dir / "truth.json").write_text(
            json.dumps(truths, ensure_ascii=False, indent=1), encoding="utf-8"
        )
        print(f"wrote {args.n} plans to {out_dir}")


if __name__ == "__main__":
    main()
