import type { PredictionInput } from "./types";
import type { MapPoint, TypeGroup } from "./mapData";
import { DEFAULT_SUBDISTRICT_ID, DEFAULT_YEAR, YEAR_MAX, YEAR_MIN } from "./defaults";

// Limits enforced by ml/api.py on the area field.
export const AREA_MIN = 10;
export const AREA_MAX = 20000;

/** Served price model coverage: roughly the Bangkok metro and its neighbours. */
const COVERAGE = { latMin: 13.4, latMax: 14.3, lngMin: 99.8, lngMax: 101.0 };

export const DEFAULT_FORM: PredictionInput = {
  propertyType: "condo",
  area: 65,
  nUnits: 1,
  year: DEFAULT_YEAR,
  subdistrictId: DEFAULT_SUBDISTRICT_ID,
};

export interface PriceTarget {
  lat: number;
  lng: number;
  source: "map" | "listing" | "project";
  point?: MapPoint;
  /** The pin is being dragged, so predictions should follow without the usual pause. */
  live?: boolean;
}

export function isInCoverage(lat: number, lng: number): boolean {
  return (
    lat >= COVERAGE.latMin && lat <= COVERAGE.latMax && lng >= COVERAGE.lngMin && lng <= COVERAGE.lngMax
  );
}

/** The model property type a listing group maps to, or null when the model does not price it. */
export function listingPropertyType(group: TypeGroup): Exclude<TypeGroup, "other"> | null {
  return group === "other" ? null : group;
}

/**
 * Fields a chosen map point writes into the form. Project and estate are always
 * cleared first so an earlier project pick does not carry over to a new target.
 */
export function targetPatch(target: PriceTarget): Partial<PredictionInput> {
  const patch: Partial<PredictionInput> = { project: undefined, estate: undefined };
  const point = target.point;
  if (!point) return patch;
  // A picked listing or project replaces the bedrooms of the one picked before it.
  patch.bedrooms = undefined;
  patch.bathrooms = undefined;

  if (point.kind === "listing") {
    const propertyType = listingPropertyType(point.group);
    if (propertyType) patch.propertyType = propertyType;
    if (point.bedrooms !== null) patch.bedrooms = point.bedrooms;
    if (point.bathrooms !== null) patch.bathrooms = point.bathrooms;
    // Without a stated size the field is emptied, so the size of an earlier pin is not priced.
    patch.area = point.area ?? undefined;
    return patch;
  }

  patch.propertyType = point.projectKind === "village" ? "house" : "condo";
  patch.area = point.area;
  // ml/api.py only resolves village keys in `project`; a condo is snapped to its
  // project from lat/lng by the API, so it leaves project unset.
  if (point.projectKind === "village") {
    patch.project = point.id;
    patch.estate = "in";
  }
  return patch;
}

/** Empties what describes one property, and keeps its type and place. */
export const CLEARED_FACTS: Partial<PredictionInput> = {
  area: undefined, bedrooms: undefined, bathrooms: undefined, buildingAge: undefined, landSqwa: undefined, floors: undefined, corner: undefined,
};

/** False while the size is empty: there is nothing to price yet. */
export function hasSize(form: Partial<PredictionInput>): boolean {
  return Number.isFinite(form.area);
}

/** Property types whose request carries landSqwa and corner (ml/api.py SIZE_TYPES). */
const SIZE_TYPES = new Set<PredictionInput["propertyType"]>(["house", "townhome", "land"]);
/** Property types whose request carries floors (ml/api.py FLOOR_TYPES). */
const FLOOR_TYPES = new Set<PredictionInput["propertyType"]>(["house", "townhome"]);

/** Clamps a required number to [lo, hi]; a non-finite value takes the fallback. */
function fitRequired(value: number, fallback: number, lo: number, hi: number, integer: boolean): number {
  if (!Number.isFinite(value)) return fallback;
  const v = integer ? Math.round(value) : value;
  return Math.min(hi, Math.max(lo, v));
}

/** Clamps an optional number to [lo, hi]; blank or non-finite stays undefined. */
function fitOptional(value: number | undefined, lo: number, hi: number, integer: boolean): number | undefined {
  if (value === undefined || !Number.isFinite(value)) return undefined;
  const v = integer ? Math.round(value) : value;
  return Math.min(hi, Math.max(lo, v));
}

/**
 * Builds the request body. Every numeric field is clamped to the range ml/api.py
 * accepts, so a half-typed value never reaches the API. Takes lat/lng from the target, if any.
 */
export function toPayload(form: PredictionInput, target: PriceTarget | null): PredictionInput {
  const area = Number.isFinite(form.area) ? Math.min(AREA_MAX, Math.max(AREA_MIN, form.area)) : AREA_MIN;
  const fitted: PredictionInput = {
    ...form,
    area,
    nUnits: fitRequired(form.nUnits, DEFAULT_FORM.nUnits, 1, 4, true),
    year: fitRequired(form.year, DEFAULT_FORM.year, YEAR_MIN, YEAR_MAX, true),
    bedrooms: fitOptional(form.bedrooms, 0, 20, false),
    bathrooms: fitOptional(form.bathrooms, 0, 20, false),
    buildingAge: fitOptional(form.buildingAge, 0, 100, false),
    // Plot size and corner apply to house, townhouse and land; floors to house and townhouse.
    landSqwa: SIZE_TYPES.has(form.propertyType) ? fitOptional(form.landSqwa, 5, 20000, false) : undefined,
    floors: FLOOR_TYPES.has(form.propertyType) ? fitOptional(form.floors, 1, 5, true) : undefined,
    corner: SIZE_TYPES.has(form.propertyType) && form.corner === true ? true : undefined,
  };
  if (!target) {
    return { ...fitted, lat: undefined, lng: undefined, project: undefined };
  }
  return { ...fitted, lat: target.lat, lng: target.lng };
}

/** Percentage by which the asking price is above (positive) or below (negative) the prediction. */
export function askingGap(asking: number, predicted: number): number {
  return ((asking - predicted) / predicted) * 100;
}

/**
 * True only when the shown estimate was made for the listing itself: same size and
 * same property type. A listing outside the clamped size range, or a form edited after the pick, is not comparable.
 */
export function gapApplies(
  listingArea: number | null,
  listingModelType: string | null,
  resultPayload: PredictionInput | null,
): boolean {
  if (listingArea === null || !Number.isFinite(listingArea) || !resultPayload) return false;
  return resultPayload.area === listingArea && resultPayload.propertyType === listingModelType;
}
