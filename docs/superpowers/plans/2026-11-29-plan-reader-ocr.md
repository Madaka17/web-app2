# Floor-plan reader: OpenThai 2.1 OCR assist — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Improve the numbers that `ml/plan_reader.py` reads off a floor-plan image. Before the existing vision-AI call (tokenme), run OpenThai 2.1 OCR Text over the image. Its text and numbers go into the prompt as hints. Afterwards, a confident OCR floor size (`W x L`) overrides the AI's floor size, and the rooms on that floor are rescaled to match. The result says which values came from OCR.

**Architecture:**
- New `ml/plan_ocr.py` wraps OCR Text (ONNX Runtime, CPU). It is loaded lazily, once per process. If it is missing or broken, the reader falls back to AI-only with no error.
- Pure functions turn OCR lines into hints, and a pure function applies the hints to the AI's raw JSON before `clean()`.
- `read_plan` gains an injectable `ocr` dependency so tests never need the model or the network.

**Tech Stack:** Python 3.14 (ml/.venv), onnxruntime 1.32, opencv-python-headless, pyclipper, Pillow, huggingface_hub, and pytest. Model `iapp/OpenThai2.1-OCR-Text-20261118`, revision `v2.1.4`, Apache-2.0.

**Spec:** The user's decisions, made on 2026-11-29 in conversation:
- OCR assists the AI. It does not replace it.
- Use the OCR Text model.
- Weights come from a download script into `ml/models/ocr/` and are gitignored.
- Start after the features_v2 port.
- When OCR and the AI disagree on a floor size, trust OCR if its confidence is high.
- Backend only. No frontend change.
- No real plan images exist, so testing uses synthetic plans with known answers. Live AI calls are allowed sparingly: the key is in `.env`, and there is a limit of 5 calls per IP per day at about $0.02 each.

## Global Constraints

- Branch `plan-ocr`, created from `ml-accuracy-v2` after the port is committed.
- Touch only `ml/`, `.gitignore`, `ml/requirements.txt` and this plan. Do not touch `src/`.
- OCR is optional at runtime. `read_plan` must behave exactly as today when any of these hold:
  - the OCR model folder is absent
  - onnxruntime is not installed
  - OCR raises
  In those cases, log one warning per process.
- The OCR time budget is 5 s per image on this CPU. Above that, skip the OCR hints for that image.
- High confidence means OCR line confidence ≥ 0.90 and a match of `^\s*(\d{1,2}[.,]\d{1,2})\s*[xX×*]\s*(\d{1,2}[.,]\d{1,2})\s*(ม\.?|m\.?)?\s*$`. The value must also fall within 3–60 m per side.
- Bump `CACHE_VERSION`, because the prompt changes.
- Never send OCR output anywhere except the existing tokenme call. Send it as text inside the prompt.
- Tests must not need the network or the downloaded model. Model-dependent tests use `pytest.importorskip("onnxruntime")` and skip when `ml/models/ocr/OpenThai2.1-OCR-Text` is missing.

## Review Focus

1. Rotated dimension text. Vertical labels are common on plans. The OCR pass reads the image and its 90°-rotated copy, then maps the boxes back. Pinned in Task 2.
2. Several floors drawn side by side, each with its own `W x L`. OCR floor sizes are matched to AI floors by area order, never blindly by index. Pinned in Task 3.
3. A wrong OCR override: an OCR size much bigger or smaller than every AI floor (ratio > 2.5 or < 0.4) must be ignored, not applied. Pinned in Task 3.
4. Any OCR failure leaves the AI-only result unchanged. Pinned in Task 3.
5. Live budget: the eval script refuses to make more than 3 live calls per run. Pinned in Task 4.

---

### Task 1: OCR model download + wrapper

**Files:**
- Create: `ml/fetch_ocr.py`, `ml/plan_ocr.py`, `ml/test_plan_ocr.py`
- Modify: `.gitignore` (add `ml/models/ocr/`), `ml/requirements.txt` (pin onnxruntime, opencv-python-headless, pyclipper, pillow, huggingface_hub)

**Interfaces (produced):**
- `fetch_ocr.main()`: runs `huggingface_hub.snapshot_download("iapp/OpenThai2.1-OCR-Text-20261118", revision="v2.1.4", local_dir=ml/models/ocr/OpenThai2.1-OCR-Text)`.
- `plan_ocr.OCR_DIR: Path`
- `plan_ocr.available() -> bool`
- `plan_ocr.read_lines(image: bytes, *, rotations=(0, 90), max_side=2400, timeout_s=5.0) -> list[dict]`. Each dict holds `text`, `confidence: float` and `box: [[x, y] * 4]`, in the original image's pixel coordinates. The list is de-duplicated across rotations: drop a line whose text and box centre (within 10 px) repeat.
- The `LineOCR` instance is created lazily, guarded by a lock. Images larger than `max_side` are downscaled before OCR, and the boxes are scaled back.

Steps:
- [ ] Write tests: `available()` is False when the dir is missing; dedup merges identical rotated hits; boxes scale back correctly (pure helper `_unrotate_box(box, angle, w, h)` and `_scale_box`).
- [ ] Implement. Then run `python fetch_ocr.py` once and smoke `read_lines` on one synthetic image (from Task 2's generator, or a quick PIL image saying `14.30 x 10.40`).
- [ ] Commit `feat(ml): OpenThai 2.1 OCR Text wrapper and download script`.

### Task 2: Synthetic plans with ground truth + OCR read-rate eval

**Files:**
- Create: `ml/make_test_plans.py`, `ml/eval_plan_ocr.py`, `ml/test_make_test_plans.py`
- Output: `ml/test_data/plans/*.png` + `truth.json`, gitignored except 3 small fixtures in `ml/test_data/plans_fixture/`

**Interfaces:**
- `make_test_plans.make_plan(seed: int, *, floors: 1|2, vertical_dims: bool, font_px: int, degrade: bool) -> tuple[PIL.Image, dict truth]`. `truth` holds `floor_sizes` [{floor, width_m, length_m}], `rooms` [{floor, name, width_m, length_m}] and `labels` (every text drawn).
- It draws walls, Thai room names from a fixed list (ห้องนอน 1, ห้องนอน 2, ห้องน้ำ, ครัว, ห้องนั่งเล่น, ระเบียง, ที่จอดรถ), per-room `W x L` labels, and the floor-size dimension line `14.30 x 10.40`.
- Fonts: Tahoma or Leelawadee from `C:/Windows/Fonts`. Skip with a clear error if neither exists.
- With `degrade` on, it applies JPEG q=60, Gaussian noise, and a 0.6× downscale.
- `eval_plan_ocr.py [--n 40] [--live K]`:
  - For each variant (horizontal/vertical × font 14/22 px × clean/degraded), it reports the share of truth dimension labels found exactly and the share of room names found.
  - `--live K` (K ≤ 3, hard cap) compares the AI-only and AI+OCR results on K plans against truth: floor-size error % and the median room-area error %. It needs `TOKENME_API_KEY`.
  - Results are printed and written to `ml/train_logs/plan_ocr_eval.json`.

Steps:
- [ ] Write tests: the truth labels match what was drawn; there are 2 floors when `floors=2`; it is deterministic per seed.
- [ ] Implement, then run `eval_plan_ocr.py --n 40` without live calls. Record the read rates in the report.
- [ ] Commit `feat(ml): synthetic floor plans and OCR read-rate eval`.

### Task 3: Hints into the reader

**Files:**
- Modify: `ml/plan_reader.py`, `ml/test_plan_reader.py`

**Interfaces:**
- `plan_reader.ocr_hints(lines: list[dict]) -> dict` returns:
  - `floor_sizes`: [{width_m, length_m, confidence}] for high-confidence matches, sorted by area descending
  - `dims`: other `W x L` strings
  - `labels`: Thai text lines with confidence ≥ 0.8, max 40
- `plan_reader.hint_text(hints) -> str`: a Thai paragraph appended to PROMPT, or `""` if there are no hints. The paragraph says: "ข้อความที่อ่านได้จากแปลนด้วย OCR (เชื่อถือตัวเลขเหล่านี้มากกว่าการกะด้วยตา): ...".
- `plan_reader.apply_hints(raw: dict, hints: dict) -> tuple[dict, dict]` returns the adjusted raw and `sources`:
  - It matches OCR floor sizes to AI `floor_sizes` by area rank.
  - It replaces an AI floor size when the OCR/AI area ratio is within [0.4, 2.5].
  - It then rescales that floor's rooms by sqrt(ocr_area / ai_room_total) when the room total is off by more than 15%. This works both up and down.
  - `sources = {"floor_sizes": "ocr"|"ai", "ocr_lines": n}`.
- `read_plan(image, mime, *, ocr=plan_ocr.read_lines)`:
  - OCR runs first. Any exception or timeout gives empty hints.
  - Then come the prompt with hints and the AI call.
  - `apply_hints` runs before `clean()`.
  - The result gains `"sources"`.
  - `clean()` keeps its existing up-scaling for floors without OCR.
- `CACHE_VERSION = 2`.

Steps:
- [ ] Write tests:
  - `ocr_hints` parses `14.30 x 10.40`, `14,30x10,40` and `14.30 × 10.40 ม.`, and ignores confidence below 0.90 and sides outside 3–60.
  - `apply_hints` overrides and rescales up and down.
  - `apply_hints` ignores ratio > 2.5.
  - `apply_hints` matches 2 floors by area rank.
  - `read_plan` with `ocr` raising behaves like before. Use the existing fake-HTTP pattern in `test_plan_reader.py`.
  - With hints, the prompt contains the hint paragraph.
- [ ] Implement. Run the full `pytest -q` (all pass, existing plan_reader tests unchanged).
- [ ] Commit `feat(ml): OCR hints and floor-size override in the plan reader`.

### Task 4 (controller): live check + docs
- [ ] Run `eval_plan_ocr.py --n 40 --live 3`. Report the AI-only vs AI+OCR errors honestly, including if OCR does not help.
- [ ] Add a "Floor-plan OCR" section to `ml/README.md`: setup (`python fetch_ocr.py`), what OCR changes, the read rates, the live comparison, and the limits (synthetic plans only, untested on real drawings).
- [ ] Push `plan-ocr` and open a PR. Its base is `ml-accuracy-v2` if that PR is still open, else `main`.
