// Pure geometry and height rules for the 3D map columns. No MapLibre, no DOM.

import { clusterByCell, pinColor, type Cluster, type ColorBy, type MapPoint } from "./mapData";

/** Column footprint and grouping cell, in screen pixels. */
const CELL_PX = 14;
/** Wider than a listing column, so the estimate shows around one at the same spot. */
const ESTIMATE_PX = 22;
/** Price per sqm that reaches the full column height. */
const MAX_PPSQM = 400000;
const MAX_HEIGHT_MPP = 180;
const MIN_HEIGHT_MPP = 4;
const EARTH_RADIUS_M = 6378137;
const TILE_PX = 512;

export type Ring = [number, number][];

export interface ColumnFeature<P> {
  type: "Feature";
  geometry: { type: "Polygon"; coordinates: Ring[] };
  properties: P;
}

export interface ColumnCollection<P> {
  type: "FeatureCollection";
  features: ColumnFeature<P>[];
}

export interface ListingColumnProps {
  id: number;
  count: number;
  ppsqm: number | null;
  height: number;
  color: string;
}

export interface EstimateColumnProps {
  part: "solid" | "range";
  base: number;
  height: number;
}

export interface EstimatePrediction {
  area: number;
  predictedPrice: number;
  lowerBound: number;
  upperBound: number;
}

/** Metres covered by one screen pixel at this latitude, for MapLibre's 512 px tiles. */
export function metersPerPixel(lat: number, zoom: number): number {
  return (40075016.686 * Math.cos((lat * Math.PI) / 180)) / (TILE_PX * 2 ** zoom);
}

/** Column height in metres. The same scale for listings and the estimate, so they compare by eye. */
export function columnHeight(ppsqm: number, mpp: number): number {
  return Math.max(MIN_HEIGHT_MPP * mpp, (Math.min(ppsqm, MAX_PPSQM) / MAX_PPSQM) * MAX_HEIGHT_MPP * mpp);
}

/** Closed square ring of [lng, lat] corners, halfMeters from the centre on each side. */
export function squareRing(lat: number, lng: number, halfMeters: number): Ring {
  const dLat = (halfMeters / EARTH_RADIUS_M) * (180 / Math.PI);
  const dLng = dLat / Math.cos((lat * Math.PI) / 180);
  const west = lng - dLng;
  const east = lng + dLng;
  const south = lat - dLat;
  const north = lat + dLat;
  return [[west, south], [east, south], [east, north], [west, north], [west, south]];
}

function worldPixel(lat: number, lng: number, zoom: number): { x: number; y: number } {
  const size = TILE_PX * 2 ** zoom;
  const s = Math.sin((lat * Math.PI) / 180);
  return {
    x: ((lng + 180) / 360) * size,
    y: (0.5 - Math.log((1 + s) / (1 - s)) / (4 * Math.PI)) * size,
  };
}

function median(values: number[]): number {
  const sorted = [...values].sort((a, b) => a - b);
  const mid = Math.floor(sorted.length / 2);
  return sorted.length % 2 === 0 ? (sorted[mid - 1] + sorted[mid]) / 2 : sorted[mid];
}

export function listingColumns(
  points: MapPoint[],
  lat: number,
  zoom: number,
  colorBy: ColorBy,
): { collection: ColumnCollection<ListingColumnProps>; cells: Cluster<MapPoint>[] } {
  const mpp = metersPerPixel(lat, zoom);
  const cells = clusterByCell(points, (p) => worldPixel(p.lat, p.lng, zoom), CELL_PX);
  const features = cells.map((cell, id) => {
    const ppsqm = cell.items
      .filter((p) => p.area !== null && p.area > 0)
      .map((p) => p.price / (p.area as number));
    const perSqm = ppsqm.length > 0 ? median(ppsqm) : null;
    return {
      type: "Feature" as const,
      geometry: { type: "Polygon" as const, coordinates: [squareRing(cell.lat, cell.lng, (CELL_PX / 2) * mpp)] },
      properties: {
        id,
        count: cell.items.length,
        ppsqm: perSqm,
        height: columnHeight(perSqm ?? 0, mpp),
        color: pinColor(cell.items[0], colorBy),
      },
    };
  });
  return { collection: { type: "FeatureCollection", features }, cells };
}

export function estimateColumns(
  target: { lat: number; lng: number },
  prediction: EstimatePrediction | null,
  mpp: number,
): ColumnCollection<EstimateColumnProps> {
  if (!prediction || !(prediction.area > 0)) return { type: "FeatureCollection", features: [] };
  const ring = [squareRing(target.lat, target.lng, (ESTIMATE_PX / 2) * mpp)];
  const solid = columnHeight(prediction.predictedPrice / prediction.area, mpp);
  const upper = columnHeight(prediction.upperBound / prediction.area, mpp);
  const feature = (part: EstimateColumnProps["part"], base: number, height: number): ColumnFeature<EstimateColumnProps> => ({
    type: "Feature",
    geometry: { type: "Polygon", coordinates: ring },
    properties: { part, base, height },
  });
  return { type: "FeatureCollection", features: [feature("solid", 0, solid), feature("range", solid, upper)] };
}
