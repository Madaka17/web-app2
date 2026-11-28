"""One-off fetch of OpenStreetMap features for the Bangkok + ปริมณฑล bbox.

Run once by hand: `python fetch_osm.py`. Writes data/osm_pois.json, which
osm_features.py reads at serve and training time. Only the bounding box is
sent to the Overpass API; no personal data leaves the machine.
"""
from __future__ import annotations

import datetime
import json
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

from prepare_data import LAT_RANGE, LON_RANGE

HERE = Path(__file__).parent
OUT_PATH = HERE / "data" / "osm_pois.json"
ENDPOINTS = (
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://overpass-api.de/api/interpreter",
)
USER_AGENT = "web-app2-ml/1.0"
TIMEOUT_S = 240
RETRIES = 2  # extra rounds per category after the first
RETRY_PAUSE_S = 30
# Grid cell for thinning roads to about one point per 100 m (0.0009 deg).
ROAD_CELL_DEG = 0.0009

BBOX = f"{LAT_RANGE[0]},{LON_RANGE[0]},{LAT_RANGE[1]},{LON_RANGE[1]}"

# category -> Overpass selectors (union). Each category is one query.
POI_SELECTORS = {
    "rail": [
        'nwr["railway"="station"]',
        'nwr["station"~"^(subway|light_rail|monorail)$"]',
        'nwr["public_transport"="station"]["railway"]',
    ],
    "mall": ['nwr["shop"="mall"]'],
    "hospital": ['nwr["amenity"="hospital"]'],
    "school": ['nwr["amenity"~"^(school|university)$"]'],
}
ROAD_SELECTOR = 'way["highway"~"^(motorway|trunk|primary)$"]'


def _query(body: str, out: str) -> str:
    return f"[out:json][timeout:180];\n({body});\n{out};"


def _post(query: str, label: str) -> dict:
    """POST to the primary endpoint, falling back to the second on any failure.
    The whole round is retried RETRIES more times with RETRY_PAUSE_S between."""
    data = urllib.parse.urlencode({"data": query}).encode("utf-8")
    errors = []
    for attempt in range(RETRIES + 1):
        if attempt:
            print(f"  {label}: pausing {RETRY_PAUSE_S}s before retry {attempt}", flush=True)
            time.sleep(RETRY_PAUSE_S)
        for url in ENDPOINTS:
            req = urllib.request.Request(url, data=data, headers={"User-Agent": USER_AGENT})
            try:
                with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except Exception as exc:  # network, HTTP, timeout, bad JSON
                print(f"  {label}: attempt {attempt + 1} {url} failed: {exc!r}", flush=True)
                errors.append(f"attempt {attempt + 1} {url}: {exc!r}")
    raise RuntimeError(f"BLOCKED: {label} failed after retries: " + " | ".join(errors))


def _latlng(el: dict) -> tuple[float, float] | None:
    if "lat" in el and "lon" in el:
        return el["lat"], el["lon"]
    center = el.get("center")
    if center:
        return center["lat"], center["lon"]
    return None


def fetch_pois(category: str) -> list[list]:
    body = "".join(f"{sel}({BBOX});" for sel in POI_SELECTORS[category])
    elements = _post(_query(body, "out center tags"), category).get("elements", [])
    points = []
    for el in elements:
        ll = _latlng(el)
        if ll is None:
            continue
        name = (el.get("tags") or {}).get("name", "")
        points.append([round(ll[0], 6), round(ll[1], 6), name])
    return points


def fetch_roads() -> list[list[float]]:
    elements = _post(_query(f"{ROAD_SELECTOR}({BBOX});", "out geom"), "major_road").get("elements", [])
    seen: set[tuple[int, int]] = set()
    points: list[list[float]] = []
    for way in elements:
        for node in way.get("geometry") or []:
            lat, lng = node["lat"], node["lon"]
            cell = (round(lat / ROAD_CELL_DEG), round(lng / ROAD_CELL_DEG))
            if cell in seen:
                continue
            seen.add(cell)
            points.append([round(lat, 6), round(lng, 6)])
    return points


def main() -> int:
    result: dict = {"fetched": datetime.date.today().isoformat()}
    for category in POI_SELECTORS:
        result[category] = fetch_pois(category)
        print(f"{category:9s} {len(result[category]):>7,}", flush=True)
    result["major_road"] = fetch_roads()
    print(f"{'major_road':9s} {len(result['major_road']):>7,}", flush=True)
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(result, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"wrote {OUT_PATH} ({OUT_PATH.stat().st_size / 1e6:.2f} MB)", flush=True)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except RuntimeError as exc:
        print(exc, file=sys.stderr)
        sys.exit(2)
