"""Synthetic floor plans with ground truth, for testing the OCR read rate.

make_plan() draws a plan and returns (image, truth). The CLI writes a set of
plans under ml/test_data/plans/<variant>/ (gitignored).

Sizes are kept in whole centimetres so every dimension string is exact.
"""
import argparse
import io
import json
import random
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

FONT_DIR = Path("C:/Windows/Fonts")
FONT_FILES = ["tahoma.ttf", "tahomabd.ttf", "leelawad.ttf", "LeelawUI.ttf", "leelawdb.ttf"]

ROOM_NAMES = ["ห้องนอน 1", "ห้องนอน 2", "ห้องน้ำ", "ครัว", "ห้องนั่งเล่น", "ระเบียง", "ที่จอดรถ"]

MIN_ROOM_CM = 200
MARGIN_PX = 40
GAP_PX = 60
WALL_PX = 3
TEST_DATA_DIR = Path(__file__).resolve().parent / "test_data" / "plans"


def _fmt(cm: int) -> str:
    return f"{cm // 100}.{cm % 100:02d}"


def _pick_font(rng: random.Random, font_px: int):
    name = rng.choice(FONT_FILES)
    path = FONT_DIR / name
    if not path.exists():
        raise RuntimeError(
            f"font {path} not found; make_test_plans needs Tahoma or Leelawadee "
            "from C:/Windows/Fonts"
        )
    return name, ImageFont.truetype(str(path), font_px)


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


def _draw_vertical(canvas, xy, text, font):
    """Draw text rotated 90 degrees, centred on xy."""
    box = ImageDraw.Draw(canvas).textbbox((0, 0), text, font=font)
    tw, th = box[2] - box[0] + 4, box[3] - box[1] + 4
    mask = Image.new("L", (tw, th), 0)
    ImageDraw.Draw(mask).text((2 - box[0], 2 - box[1]), text, font=font, fill=255)
    mask = mask.rotate(90, expand=True)
    rw, rh = mask.size
    x0 = int(xy[0] - rw / 2)
    y0 = int(xy[1] - rh / 2)
    canvas.paste((0, 0, 0), (x0, y0, x0 + rw, y0 + rh), mask)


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


def make_plan(seed: int, *, floors: int, vertical_dims: bool, font_px: int, degrade: bool):
    """Return (PIL.Image RGB, truth dict) for one synthetic plan."""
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
            draw.text((fx0 + fw / 2, font_px * 0.8), heading, font=font, fill=(0, 0, 0), anchor="mm")
            labels.append({"text": heading, "kind": "heading", "vertical": False})

        size_text = f"{_fmt(width_cm)} x {_fmt(length_cm)}"
        draw.text((fx0 + fw / 2, dim_y), size_text, font=font, fill=(0, 0, 0), anchor="mm")
        labels.append({"text": size_text, "kind": "floor_dim", "vertical": False})
        floor_sizes.append({"floor": floor_no, "width_m": width_cm / 100, "length_m": length_cm / 100})

        draw.rectangle([fx0, fy0, fx0 + fw, fy0 + fl], outline=(0, 0, 0), width=WALL_PX)
        for i, (rx, ry, rw, rh) in enumerate(rects):
            name = names[i]
            px0 = fx0 + rx * px_per_cm
            py0 = fy0 + ry * px_per_cm
            px1 = px0 + rw * px_per_cm
            py1 = py0 + rh * px_per_cm
            draw.rectangle([px0, py0, px1, py1], outline=(0, 0, 0), width=WALL_PX)
            cx = (px0 + px1) / 2
            cy = (py0 + py1) / 2
            dim_text = f"{_fmt(rw)} x {_fmt(rh)}"
            draw.text((cx, cy - font_px * 0.7), name, font=font, fill=(0, 0, 0), anchor="mm")
            labels.append({"text": name, "kind": "room_name", "vertical": False})
            if vertical_dims:
                # Rotated dims sit to the right of the name so the two do not collide.
                name_w = draw.textlength(name, font=font)
                _draw_vertical(img, (cx + name_w / 2 + font_px, cy), dim_text, font)
            else:
                draw.text((cx, cy + font_px * 0.7), dim_text, font=font, fill=(0, 0, 0), anchor="mm")
            labels.append({"text": dim_text, "kind": "room_dim", "vertical": vertical_dims})
            rooms_out.append({
                "floor": floor_no, "name": name,
                "width_m": rw / 100, "length_m": rh / 100,
            })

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
    }
    return img, truth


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
