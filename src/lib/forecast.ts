// Price one to three years ahead: today's estimate and its range, moved by the
// past growth of the Bank of Thailand index for the property type (priceGrowth.json,
// Data/fetch_price_index.py). The two uncertainties are combined in quadrature on the log scale.
import growth from "../data/priceGrowth.json";

export type GrowthType = "condo" | "house" | "townhome" | "land";
export type Horizon = 1 | 2 | 3;

interface Ratio { low: number; mid: number; high: number; up_pct: number }
interface Table { to: string; years: Record<string, Ratio> }

const TYPES = growth.types as Record<GrowthType, Table>;

export interface ForecastInput {
  predictedPrice: number;
  lowerBound: number;
  upperBound: number;
}

export interface Forecast {
  low: number;
  mid: number;
  high: number;
  growthPct: number;
  upPct: number;
  indexTo: string;
}

// The API rounds its prices the same way.
const toThousand = (x: number) => Math.round(x / 1000) * 1000;
const positive = (x: number) => Number.isFinite(x) && x > 0;

export function forecastPrice(est: ForecastInput, propertyType: GrowthType, years: Horizon): Forecast | null {
  const { predictedPrice: p, lowerBound: lo, upperBound: hi } = est;
  if (![p, lo, hi].every(positive) || lo > p || hi < p) return null;
  const type = TYPES[propertyType];
  const g = type?.years[String(years)];
  if (!g) return null;
  const mid = p * g.mid;
  const low = mid * Math.exp(-Math.hypot(Math.log(p / lo), Math.log(g.mid / g.low)));
  const high = mid * Math.exp(Math.hypot(Math.log(hi / p), Math.log(g.high / g.mid)));
  return { low: toThousand(low), mid: toThousand(mid), high: toThousand(high), growthPct: (g.mid - 1) * 100, upPct: g.up_pct, indexTo: type.to };
}

// True when the index ends more than 12 months before today, so the
// growth figures miss the most recent market.
export function indexIsStale(indexTo: string, now: string = new Date().toISOString()): boolean {
  const monthNo = (ym: string) => {
    const [y, m] = ym.split("-").map(Number);
    return y * 12 + m - 1;
  };
  return monthNo(now) - monthNo(indexTo) > 12;
}
