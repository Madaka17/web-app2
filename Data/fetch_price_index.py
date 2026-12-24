#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Fetch the Bank of Thailand residential property price index for Bangkok and
vicinities, via the BIS bulk download, and write the past growth of each
property type to src/data/priceGrowth.json.

For each type and each horizon of 1, 2 or 3 years, every overlapping change
v[t + 12y] / v[t] is computed. The file stores the lowest and highest change
ever seen, the median of the latest 60 changes, and the share of all changes
that were above 1 (prices rose).

Source: https://data.bis.org/topics/DPP

Usage (from the repo root), once a quarter:
    python -I Data/fetch_price_index.py
    python -I Data/fetch_price_index.py --backtest   # also report how well it would have done
"""

import csv
import io
import json
import math
import os
import re
import statistics
import sys
import urllib.request
import zipfile
from datetime import datetime, timezone

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
OUT = os.path.join(ROOT, "src", "data", "priceGrowth.json")
URL = "https://data.bis.org/static/bulk/WS_DPP_csv_col.zip"
SOURCE = "https://data.bis.org/topics/DPP"
HEADERS = {"User-Agent": "openplot-price-fetch/1.0"}
HORIZONS = (1, 2, 3)
WINDOW = 60  # changes used for the middle value
MIN_MONTHS = 100
SERIES = {
    "condo": "M:TH:3:8:0:0:6:0",
    "house": "M:TH:3:3:0:0:6:0",
    "townhome": "M:TH:3:4:0:0:6:0",
    "land": "M:TH:3:L:1:0:6:0",
}
MONTH = re.compile(r"^\d{4}-\d{2}$")


class PriceIndexError(Exception):
    pass


def month_range(start, n):
    """n consecutive 'YYYY-MM' labels starting at start."""
    y, m = map(int, start.split("-"))
    out = []
    for i in range(n):
        k = y * 12 + (m - 1) + i
        out.append(f"{k // 12:04d}-{k % 12 + 1:02d}")
    return out


def growth(values, years):
    """Ratios v[t+12y]/v[t] over all overlapping months t, as stored in the JSON."""
    lag = 12 * years
    ratios = [values[t + lag] / values[t] for t in range(len(values) - lag)]
    return {
        "low": round(min(ratios), 4),
        "mid": round(statistics.median(ratios[-WINDOW:]), 4),
        "high": round(max(ratios), 4),
        # Rounded down, so 100 means the index rose every single time.
        "up_pct": 100 * sum(r > 1 for r in ratios) // len(ratios),
    }


def backtest(values, years):
    """Forecast every past month from the months before it (at least 72).

    Returns the percent of real changes inside [low, high], and by how many percent
    the middle value was above the real change on average.
    """
    lag = 12 * years
    inside, over = [], []
    for t in range(72, len(values) - lag):
        g = growth(values[:t + 1], years)
        real = values[t + lag] / values[t]
        inside.append(g["low"] <= real <= g["high"])
        over.append(g["mid"] / real - 1)
    return 100 * statistics.mean(inside), 100 * statistics.mean(over)


def read_series(csv_text):
    """{series code: (first month, last month, values)} for the four series, each contiguous."""
    reader = csv.reader(io.StringIO(csv_text))
    header = next(reader)
    s_col = header.index("Series")
    m_cols = [(i, name) for i, name in enumerate(header) if MONTH.match(name)]
    found = {}
    for row in reader:
        code = row[s_col] if len(row) > s_col else ""
        if code not in SERIES.values():
            continue
        if code in found:
            raise PriceIndexError(f"duplicate series {code}")
        found[code] = sorted((name, float(row[i])) for i, name in m_cols if row[i].strip())

    out = {}
    for name, code in SERIES.items():
        if code not in found:
            raise PriceIndexError(f"missing series {name} ({code})")
        pairs = found[code]
        months = [m for m, _ in pairs]
        if not all(math.isfinite(v) and v > 0 for _, v in pairs):
            raise PriceIndexError(f"{name} has a value that is not a positive number")
        if len(months) < MIN_MONTHS:
            raise PriceIndexError(f"{name} has {len(months)} months, need at least {MIN_MONTHS}")
        if months != month_range(months[0], len(months)):
            raise PriceIndexError(f"{name} has a gap in its months")
        out[code] = (months[0], months[-1], [v for _, v in pairs])
    return out


def build(series, fetched_at):
    types = {}
    for name, code in SERIES.items():
        first, last, values = series[code]
        types[name] = {
            "from": first,
            "to": last,
            "years": {str(y): growth(values, y) for y in HORIZONS},
        }
    return {
        "source": SOURCE,
        "publisher": "Bank of Thailand via BIS",
        "area": "Bangkok and vicinities",
        "fetched_at": fetched_at,
        "types": types,
    }


def download_csv_text():
    req = urllib.request.Request(URL, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=180) as r:
        data = r.read()
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = [n for n in z.namelist() if n.lower().endswith(".csv")]
        if len(names) != 1:
            raise PriceIndexError(f"expected one CSV in the zip, found {len(names)}")
        return z.read(names[0]).decode("utf-8-sig")


def main() -> None:
    series = read_series(download_csv_text())
    doc = build(series, datetime.now(timezone.utc).strftime("%Y-%m-%d"))
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=2)
        f.write("\n")
    print(f"written to {os.path.relpath(OUT, ROOT)}")
    if "--backtest" in sys.argv[1:]:
        for name, code in SERIES.items():
            for years in HORIZONS:
                inside, over = backtest(series[code][2], years)
                print(f"{name:9} {years}y  inside the range {inside:3.0f}%  middle too high by {over:4.1f}%")


if __name__ == "__main__":
    try:
        main()
    except PriceIndexError as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(1)
