import { describe, it, expect } from "vitest";
import { appliedOverrides } from "../planApi";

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
