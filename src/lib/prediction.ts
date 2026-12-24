const THAI_UNITS = { million: "ล้านบาท", baht: "บาท" };

/** Formats a baht amount. The unit labels default to Thai; pass others for other languages. */
export function formatBaht(value: number, units: { million: string; baht: string } = THAI_UNITS): string {
  const millions = value / 1_000_000;
  if (millions >= 1) {
    return `${millions.toFixed(2)} ${units.million}`;
  }
  return `${value.toLocaleString("en-US")} ${units.baht}`;
}

/** The API's Thai type name for land. Land estimates are much less accurate. */
const LAND_COLLATERAL = "ที่ดิน";

export function isLandCollateral(collateralType: string | null | undefined): boolean {
  return collateralType === LAND_COLLATERAL;
}

/** Signed percent to one decimal place, with U+2212 as the minus sign. */
export function signedPct(pct: number): string {
  const rounded = Math.round(pct * 10) / 10;
  if (rounded === 0) return "0.0%";
  const sign = rounded > 0 ? "+" : "\u2212";
  return `${sign}${Math.abs(rounded).toFixed(1)}%`;
}
