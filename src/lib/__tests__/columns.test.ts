import { describe, it, expect } from "vitest";
import { columnHeight, estimateColumns, listingColumns, metersPerPixel, squareRing } from "../columns";
import type { MapListing } from "../mapData";

function listing(lat: number, lng: number, price: number, area: number | null, group: MapListing["group"] = "house"): MapListing {
  return {
    kind: "listing", id: `${lat}:${lng}:${price}`, url: "", title: "", rawType: "", group, price, area,
    bedrooms: null, bathrooms: null, subdistrict: "", district: "", province: "", lat, lng, image: "", decision: null,
  };
}

describe("metersPerPixel", () => {
  it("matches the 512 px tile size at the equator, zoom 0", () => {
    expect(metersPerPixel(0, 0)).toBeCloseTo(78271.517, 2);
  });

  it("halves at 60 degrees latitude", () => {
    expect(metersPerPixel(60, 0)).toBeCloseTo(39135.758, 2);
  });
});

describe("columnHeight", () => {
  it("scales linearly to 180 metres-per-pixel units at 400000 baht per sqm", () => {
    expect(columnHeight(200000, 10)).toBeCloseTo(900, 6);
    expect(columnHeight(400000, 10)).toBeCloseTo(1800, 6);
  });

  it("caps at 400000 baht per sqm", () => {
    expect(columnHeight(1000000, 10)).toBeCloseTo(1800, 6);
  });

  it("is at least four pixels tall", () => {
    expect(columnHeight(0, 10)).toBe(40);
  });
});

describe("squareRing", () => {
  it("is a closed [lng, lat] ring around the centre", () => {
    const ring = squareRing(0, 0, 111319.49);
    expect(ring).toHaveLength(5);
    expect(ring[0]).toEqual(ring[4]);
    const [sw, se, ne, nw] = ring;
    expect(sw[0]).toBeCloseTo(-1, 3);
    expect(sw[1]).toBeCloseTo(-1, 3);
    expect(se[0]).toBeCloseTo(1, 3);
    expect(ne[1]).toBeCloseTo(1, 3);
    expect(nw[0]).toBeCloseTo(-1, 3);
  });
});

describe("listingColumns", () => {
  it("makes one column per cell, sized by the median price per sqm of usable items", () => {
    const points = [
      listing(0, 0, 5_000_000, 50),
      listing(0, 0, 15_000_000, 100),
      listing(0, 0, 9_000_000, 0),
    ];
    const { collection, cells } = listingColumns(points, 0, 0, "type");
    expect(collection.features).toHaveLength(1);
    expect(cells).toHaveLength(1);
    const props = collection.features[0].properties;
    expect(props.count).toBe(3);
    expect(props.ppsqm).toBe(125000);
    expect(props.height).toBeCloseTo(4402772.83, 0);
    expect(props.color).toBe("#f97316");
  });

  it("gives a cell with no usable area the minimum height", () => {
    const { collection } = listingColumns([listing(0, 0, 5_000_000, null)], 0, 0, "type");
    const props = collection.features[0].properties;
    expect(props.ppsqm).toBeNull();
    expect(props.height).toBeCloseTo(4 * 78271.517, 2);
  });

  it("separates points that are far apart on screen", () => {
    const { collection } = listingColumns(
      [listing(13.75, 100.5, 5_000_000, 50), listing(13.9, 100.7, 5_000_000, 50)],
      13.75,
      15,
      "type",
    );
    expect(collection.features).toHaveLength(2);
  });
});

describe("estimateColumns", () => {
  const target = { lat: 13.75, lng: 100.5 };

  it("stacks a solid column to the estimate and a range column up to the upper bound", () => {
    const prediction = { area: 50, predictedPrice: 5_000_000, lowerBound: 4_000_000, upperBound: 6_000_000 };
    const { features } = estimateColumns(target, prediction, 10);
    expect(features).toHaveLength(2);
    const solid = features.find((f) => f.properties.part === "solid")!;
    const range = features.find((f) => f.properties.part === "range")!;
    expect(solid.properties.base).toBe(0);
    expect(solid.properties.height).toBeCloseTo(450, 6);
    expect(range.properties.base).toBeCloseTo(450, 6);
    expect(range.properties.height).toBeCloseTo(540, 6);
  });

  it("is empty without a prediction or a usable area", () => {
    expect(estimateColumns(target, null, 10).features).toHaveLength(0);
    expect(estimateColumns(target, { area: 0, predictedPrice: 1, lowerBound: 0, upperBound: 2 }, 10).features).toHaveLength(0);
  });
});
