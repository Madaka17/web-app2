import { describe, it, expect } from "vitest";
import { appliedOverrides, uploadAttempts, uploadScale } from "../planApi";

describe("appliedOverrides", () => {
  it("returns nothing when sources is absent (older API or cached read)", () => {
    expect(appliedOverrides(undefined)).toEqual([]);
    expect(appliedOverrides(null)).toEqual([]);
  });

  it("returns nothing when floor_override is absent or empty", () => {
    expect(appliedOverrides({ floor_sizes: "ai", ocr_lines: 3, ocr: "ok" })).toEqual([]);
    expect(appliedOverrides({ floor_sizes: "ai", ocr_lines: 3, ocr: "ok", floor_override: [] })).toEqual([]);
  });

  it("drops skipped entries and keeps applied ones in order", () => {
    const applied = { floor: 1, ai_area: 62.4, ocr_area: 58.9, basis: "floor_size" as const };
    const sources = {
      floor_sizes: "ocr" as const,
      ocr_lines: 9,
      ocr: "ok" as const,
      floor_override: [{ floor: 1, skipped: "ambiguous" }, applied, { skipped: "rooms_without_floor" }],
    };
    expect(appliedOverrides(sources)).toEqual([applied]);
  });

  it("drops entries whose areas are not finite numbers (malformed API response)", () => {
    const good = { floor: 2, ai_area: 40, ocr_area: 44.5, basis: "rooms" as const };
    const bad = [
      { floor: 1, ai_area: null, ocr_area: 50, basis: "rooms" },
      { floor: 1, ai_area: 50, ocr_area: undefined, basis: "rooms" },
      { floor: 1, ai_area: NaN, ocr_area: 50, basis: "rooms" },
      { floor: 1, ai_area: "50", ocr_area: 50, basis: "rooms" },
    ] as unknown as Array<{ floor: number; ai_area: number; ocr_area: number; basis: "rooms" }>;
    const sources = { floor_sizes: "ocr" as const, ocr_lines: 4, ocr: "ok" as const, floor_override: [...bad, good] };
    expect(appliedOverrides(sources)).toEqual([good]);
  });
});

describe("uploadScale", () => {
  it("scales a 6000 x 4000 render to a 3200 px long edge", () => {
    expect(uploadScale(6000, 4000)).toBeCloseTo(3200 / 6000, 10);
  });

  it("never enlarges a small image", () => {
    expect(uploadScale(1200, 900)).toBe(1);
  });

  it("uses the longer side for portrait images", () => {
    expect(uploadScale(2000, 4000)).toBeCloseTo(0.8, 10);
  });
});

describe("uploadAttempts", () => {
  it("tries q0.85 first, then q0.75, then steps the long edge down by 400 px to 1600", () => {
    expect(uploadAttempts(6000, 4000)).toEqual([
      { edge: 3200, quality: 0.85 },
      { edge: 3200, quality: 0.75 },
      { edge: 2800, quality: 0.75 },
      { edge: 2400, quality: 0.75 },
      { edge: 2000, quality: 0.75 },
      { edge: 1600, quality: 0.75 },
    ]);
  });

  it("only uses the image's own size for a small plan, so it never enlarges", () => {
    expect(uploadAttempts(2000, 1500)).toEqual([
      { edge: 2000, quality: 0.85 },
      { edge: 2000, quality: 0.75 },
      { edge: 1600, quality: 0.75 },
    ]);
    expect(uploadAttempts(1000, 800)).toEqual([
      { edge: 1000, quality: 0.85 },
      { edge: 1000, quality: 0.75 },
    ]);
  });
});
