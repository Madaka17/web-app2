"""Build the Bangkok road index from an OpenStreetMap Geofabrik extract.

Usage (from ml/):
    .venv\\Scripts\\python.exe build_roads.py [--pbf ...] [--out ...]

Writes an .npz with float32 lat/lon and int8 cls arrays: one row per road
point, densified to <= 25 m spacing, clipped to the Bangkok box.
"""
import argparse
import os
from pathlib import Path

import numpy as np

EARTH_M = 6_371_000.0
BOX_LAT = (13.40, 14.40)
BOX_LON = (100.00, 101.10)
MAX_SPACING_M = 25.0

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PBF = REPO_ROOT / "Data" / "osm" / "thailand-latest.osm.pbf"
DEFAULT_OUT = REPO_ROOT / "Data" / "osm" / "roads_bkk.npz"
PBF_URL = "https://download.geofabrik.de/asia/thailand-latest.osm.pbf"

# highway=* value -> ordinal class. *_link inherits the parent class.
ROAD_CLASS = {
    "motorway": 6,
    "trunk": 5,
    "primary": 4,
    "secondary": 3,
    "tertiary": 2,
    "unclassified": 1,
    "residential": 1,
    "living_street": 0,
}


def road_class(tags):
    hw = tags.get("highway")
    if hw is None:
        return None
    base = hw[:-5] if hw.endswith("_link") else hw
    return ROAD_CLASS.get(base)


def _haversine_m(lat1, lon1, lat2, lon2):
    p1, p2 = np.radians(lat1), np.radians(lat2)
    dp = p2 - p1
    dl = np.radians(np.asarray(lon2) - np.asarray(lon1))
    a = np.sin(dp / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(dl / 2) ** 2
    return 2 * EARTH_M * np.arcsin(np.sqrt(a))


def densify(lat, lon, max_m=MAX_SPACING_M):
    """Resample a way uniformly by arc length every max_m metres, endpoints kept.

    Dense OSM nodes (5-15 m apart) are thinned to the spacing so that a point
    count times max_m is a true length.
    """
    lat = np.asarray(lat, dtype=float)
    lon = np.asarray(lon, dtype=float)
    if len(lat) < 2:
        return lat.copy(), lon.copy()
    d = _haversine_m(lat[:-1], lon[:-1], lat[1:], lon[1:])
    s = np.concatenate([[0.0], np.cumsum(d)])
    total = s[-1]
    targets = np.arange(0.0, total, max_m)
    out_lat = np.interp(targets, s, lat)
    out_lon = np.interp(targets, s, lon)
    if total <= 0.0:
        return np.array([lat[0], lat[-1]]), np.array([lon[0], lon[-1]])
    return np.append(out_lat, lat[-1]), np.append(out_lon, lon[-1])


def start_near_box(lat, lon, margin=0.05):
    """True if a point lies inside the Bangkok box expanded by margin degrees."""
    return (BOX_LAT[0] - margin <= lat <= BOX_LAT[1] + margin
            and BOX_LON[0] - margin <= lon <= BOX_LON[1] + margin)


def clip_to_box(lat, lon):
    lat = np.asarray(lat, dtype=float)
    lon = np.asarray(lon, dtype=float)
    keep = (lat >= BOX_LAT[0]) & (lat <= BOX_LAT[1]) & (lon >= BOX_LON[0]) & (lon <= BOX_LON[1])
    return lat[keep], lon[keep]


def way_to_arrays(tags, lats, lons):
    """One way's tags and node coordinates -> (lat, lon, cls) arrays, or None if ignored."""
    cls = road_class(tags)
    if cls is None or len(lats) < 2:
        return None
    dl, dn = densify(lats, lons)
    dl, dn = clip_to_box(dl, dn)
    if len(dl) == 0:
        return None
    return dl, dn, np.full(len(dl), cls, dtype=np.int8)


try:
    import osmium

    class _RoadHandler(osmium.SimpleHandler):
        def __init__(self):
            super().__init__()
            self.parts = []
            self.ways = 0

        def way(self, w):
            tags = {t.k: t.v for t in w.tags}
            if road_class(tags) is None:
                return
            try:
                first = next(iter(w.nodes))
                if not start_near_box(first.lat, first.lon):
                    return
                lats = [n.lat for n in w.nodes]
                lons = [n.lon for n in w.nodes]
            except osmium.InvalidLocationError:
                return
            res = way_to_arrays(tags, lats, lons)
            if res is not None:
                self.parts.append(res)
                self.ways += 1
except ImportError:  # osmium is build-only; the runtime lookup does not need it
    osmium = None


def download_pbf(dest):
    import requests

    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    with requests.get(PBF_URL, stream=True, timeout=60) as r:
        r.raise_for_status()
        with open(tmp, "wb") as f:
            for chunk in r.iter_content(chunk_size=1 << 20):
                f.write(chunk)
    os.replace(tmp, dest)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--pbf", default=str(DEFAULT_PBF))
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    args = ap.parse_args(argv)

    if not os.path.exists(args.pbf):
        print(f"downloading {PBF_URL} -> {args.pbf}")
        download_pbf(args.pbf)
    if osmium is None:
        raise SystemExit("osmium is not installed (pip install osmium==4.4.0)")

    handler = _RoadHandler()
    handler.apply_file(args.pbf, locations=True)
    if handler.parts:
        lat = np.concatenate([p[0] for p in handler.parts]).astype(np.float32)
        lon = np.concatenate([p[1] for p in handler.parts]).astype(np.float32)
        cls = np.concatenate([p[2] for p in handler.parts]).astype(np.int8)
    else:
        lat = np.zeros(0, np.float32)
        lon = np.zeros(0, np.float32)
        cls = np.zeros(0, np.int8)

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(out, lat=lat, lon=lon, cls=cls)
    print(f"ways={handler.ways} points={len(lat)} -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
