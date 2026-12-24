import { describe, it, expect } from "vitest";
import { signedPct } from "../prediction";

describe("signedPct", () => {
  it("prefixes positive effects with a plus sign", () => {
    expect(signedPct(12.3)).toBe("+12.3%");
  });

  it("uses the U+2212 minus sign for negative effects", () => {
    expect(signedPct(-4)).toBe("\u22124.0%");
  });

  it("shows zero without a sign", () => {
    expect(signedPct(0)).toBe("0.0%");
    expect(signedPct(-0.04)).toBe("0.0%");
  });
});
