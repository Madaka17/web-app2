import { describe, it, expect } from "vitest";
import { forecastPrice, indexIsStale } from "../forecast";

const TODAY = { predictedPrice: 1_000_000, lowerBound: 900_000, upperBound: 1_100_000 };

describe("forecastPrice", () => {
  it("gives the worked number for a condo one year ahead", () => {
    const f = forecastPrice(TODAY, "condo", 1);
    // Stored condo 1y ratios: low 0.9382, mid 1.0277, high 1.2212.
    // Mid = 1,000,000 x 1.0277. Low and high widen today's 80% range by the index spread,
    // and prices are rounded to 1,000 baht.
    expect(f!.mid).toBe(1_028_000);
    expect(f!.low).toBe(894_000);
    expect(f!.high).toBe(1_252_000);
    expect(f!.growthPct).toBeCloseTo(2.77, 6);
    expect(f!.upPct).toBe(90);
    expect(f!.indexTo).toBe("2026-10");
  });

  it("is never narrower on the log scale than today's range", () => {
    for (const type of ["condo", "house", "townhome", "land"] as const) {
      for (const years of [1, 2, 3] as const) {
        const f = forecastPrice(TODAY, type, years)!;
        const today = Math.log(TODAY.upperBound / TODAY.lowerBound);
        expect(Math.log(f.high / f.low)).toBeGreaterThanOrEqual(today - 1e-9);
        expect(Math.log(f.mid / f.low)).toBeGreaterThanOrEqual(Math.log(TODAY.predictedPrice / TODAY.lowerBound) - 1e-9);
        expect(Math.log(f.high / f.mid)).toBeGreaterThanOrEqual(Math.log(TODAY.upperBound / TODAY.predictedPrice) - 1e-9);
      }
    }
  });

  it("keeps the middle inside the range", () => {
    for (const type of ["condo", "house", "townhome", "land"] as const) {
      for (const years of [1, 2, 3] as const) {
        const f = forecastPrice(TODAY, type, years)!;
        expect(f.low).toBeLessThan(f.mid);
        expect(f.mid).toBeLessThan(f.high);
      }
    }
  });

  it("gives a value for all four types and three horizons", () => {
    for (const type of ["condo", "house", "townhome", "land"] as const) {
      for (const years of [1, 2, 3] as const) {
        expect(forecastPrice(TODAY, type, years), `${type} ${years}y`).not.toBeNull();
      }
    }
  });

  it("returns null for an unknown type or horizon", () => {
    expect(forecastPrice(TODAY, "villa" as never, 1)).toBeNull();
    expect(forecastPrice(TODAY, "condo", 4 as never)).toBeNull();
    expect(forecastPrice(TODAY, "condo", 1.5 as never)).toBeNull();
  });

  it("returns null when an input is not a positive finite number", () => {
    expect(forecastPrice({ ...TODAY, predictedPrice: 0 }, "condo", 1)).toBeNull();
    expect(forecastPrice({ ...TODAY, lowerBound: -1 }, "condo", 1)).toBeNull();
    expect(forecastPrice({ ...TODAY, upperBound: Number.NaN }, "condo", 1)).toBeNull();
    expect(forecastPrice({ ...TODAY, predictedPrice: Number.POSITIVE_INFINITY }, "condo", 1)).toBeNull();
  });

  it("returns null when the range does not contain the estimate", () => {
    expect(forecastPrice({ ...TODAY, lowerBound: 1_000_001 }, "condo", 1)).toBeNull();
    expect(forecastPrice({ ...TODAY, upperBound: 999_999 }, "condo", 1)).toBeNull();
  });
});

describe("indexIsStale", () => {
  it("flags an index that ends more than 12 months before today", () => {
    expect(indexIsStale("2024-12", "2026-12-24")).toBe(true);
    expect(indexIsStale("2025-11", "2026-12-24")).toBe(true);
  });

  it("does not flag an index that ends within 12 months", () => {
    expect(indexIsStale("2026-10", "2026-12-24")).toBe(false);
    expect(indexIsStale("2025-12", "2026-12-24")).toBe(false);
  });
});
