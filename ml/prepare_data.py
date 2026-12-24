"""
Load and clean the scraped asking-price listings in Data/*_listings.csv.

The appraisal parquet this pipeline was written for is not on this machine, so
load_raw() reshapes the listings into the same 7-column frame instead. The
target is the asking price (price_thb), not a recorded appraisal. Six columns
are usable as features: collateral_type, district, province, area_sqm, n_units
(always 1 - listings have no unit count), year (from date_posted).

Sources (all Bangkok + metropolitan area, scraped 2026-10-08):
  dotproperty, ddproperty, hipflat, baania - used.
  livinginsider - NOT used: its list pages carry a marketing "zone" but no
  district, and the location map the API serves is keyed by district.
Hipflat list pages carry no posting date; those rows are dated at the scrape,
which is when they were live.

It carries NO bedroom, bathroom, floor, building-age, parking or transit-distance
column, so the models cannot learn from those even though the web form collects
them. FEATURES below is the honest list of what actually drives a prediction.

Those six columns are thin, so most of FEATURES is built here rather than read:
every row is described by what past appraisals of comparable properties came out
at. An appraiser prices a plot by finding comparable sales; the features below
are that lookup, done at four widths (same size and unit count in the same
district, same size, same size band, the whole district) so the model can learn
how far to trust each one. Comparables are always drawn from years STRICTLY
BEFORE the row being described - see build_training_frame.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import ahocorasick
import numpy as np
import pandas as pd
from sklearn.neighbors import BallTree

from estate import ESTATE_TYPES, IN_ESTATE, estate_flag, quality_flags
from text_facts import text_facts

DATA_DIR = Path(__file__).parent.parent / "Data"
SOURCES = ("dotproperty", "ddproperty", "hipflat", "baania")
SCRAPE_DATE = "2026-10-08"
# Extra scrape folders read after the defaults, e.g. "dir|2026-12-12;dir2|2027-01-03".
# Later entries win ties in drop_duplicates(keep="last"). Unset -> no extra data.
def _parse_extra_data(raw: str) -> tuple:
    out = []
    for entry in raw.split(";"):
        if not entry.strip():
            continue
        dir_part, sep, date_part = entry.partition("|")
        if not sep or not dir_part.strip() or not date_part.strip():
            raise ValueError(
                f"OPENPLOT_EXTRA_DATA entry {entry.strip()!r} is malformed; "
                "expected <dir>|<YYYY-MM-DD> (separate entries with ';')")
        out.append((Path(dir_part.strip()), date_part.strip()))
    return tuple(out)


EXTRA_DATA = _parse_extra_data(os.environ.get("OPENPLOT_EXTRA_DATA", ""))
# Road index (build_roads.py) for OPENPLOT_ROADS. Unset -> roads.py is never imported
# and ROAD_COLS stays empty, so FEATURES is unchanged.
ROADS_PATH = os.environ.get("OPENPLOT_ROADS") or None
ROAD_COLS: tuple = ()
if ROADS_PATH:
    import roads
    ROAD_COLS = roads.ROAD_FEATURES

# Stale listings (asked long ago, never sold): OPENPLOT_STALE_FEATURE=1 adds listing age
# and source as model features. Unset, FEATURES is unchanged.
STALE_FEATURE = os.environ.get("OPENPLOT_STALE_FEATURE", "") == "1"
STALE_COLS: tuple = ("listing_age_d", "source") if STALE_FEATURE else ()
# The app prices every listing as a fresh ddproperty listing.
SERVE_SOURCE = "ddproperty"

# Listing types the app prices. Shops, warehouses, hotels etc. are dropped.
PROPERTY_TYPES = ("คอนโด", "บ้านเดี่ยว", "ทาวน์เฮ้าส์", "ที่ดิน")
# Each site labels the same four types differently.
TYPE_ALIASES = {"บ้าน": "บ้านเดี่ยว", "ทาวน์โฮม": "ทาวน์เฮ้าส์"}

CATEGORICAL = ["collateral_type", "province", "district", "sub_district"]
if STALE_FEATURE:
    CATEGORICAL.append("source")
# Hipflat list pages carry no sub-district; its rows fall back to the district.
NO_SUBDISTRICT = "ไม่ระบุ"
# Everything below is derived in add_features(); none of it is a raw column.
NUMERIC = [
    "area_sqm",
    "log_area",
    "n_units",
    "year",
    "area_per_unit",
    "type_ppsqm",
    "province_ppsqm",
    "prov_type_ppsqm",
    "district_ppsqm",
    "dt_ppsqm",
    "dt_n",
    "dt_iqr",
    "sd_ppsqm",
    "sd_n",
    "band_ppsqm",
    "band_n",
    "comp_ppsqm",
    "comp_n",
    "comp_age",
    "comp_gap",
    "comp2_ppsqm",
    "comp2_n",
    "nn_ppsqm",
    "nn_dist",
    # Unit and building facts, -1 where the listing does not say.
    "bedrooms",
    "bathrooms",
    "building_age",
    "transit_m",
    # หมู่บ้านจัดสรร for houses and townhouses: 1 in, 0 outside, -1 unknown.
    "estate",
    "latitude",
    "longitude",
    # Same project, and same type within walking / short-drive distance.
    "proj_ppsqm",
    "proj_n",
    "geo1_ppsqm",
    "geo1_n",
    "geo2_ppsqm",
    "geo2_n",
    "knn_ppsqm",
    "knn_dist_m",
]
BASE_FEATURES = CATEGORICAL + NUMERIC
# Computed by add_features; features_v2 (accepted on main's protocol) is served.
EXTRA_V2 = ("knn_sz_ppsqm", "knn_sz_dist_m", "knn_iqr", "proj_area_ratio")
# Read from the listing text (text_facts): plot size in wa, floors, corner.
EXTRA_V3 = ("land_sqwa", "floors", "corner")
# Prices of nearby listings weighted by distance and size (see _kernel_features), 2026-12-24.
EXTRA_V4 = ("kern_unit_ppsqm", "kern_unit_n", "kern_area_ppsqm", "kern_area_n")
# The served feature list: every model is trained and predicted on this, and the bundle records it.
# "source" is already in BASE_FEATURES when STALE_FEATURE (it joins CATEGORICAL), so skip it here.
FEATURES = BASE_FEATURES + list(EXTRA_V2) + list(EXTRA_V4) + list(ROAD_COLS) + [
    c for c in STALE_COLS if c not in BASE_FEATURES]
TARGET = "appraisal_value"

# Appraisals below this are data-entry noise (the raw min is 0.01 THB).
MIN_VALUE = 50_000
# Above this the rows are portfolios/estates, not the homes this app values.
MAX_VALUE = 200_000_000
MIN_AREA = 10.0
MAX_AREA = 20_000.0
# Price per sqm outside these quantiles of its property type is a data-entry
# slip (price typed in thousands, land priced per wa, area typed in rai):
# a condo at 1,200 THB/sqm is not a cheap condo.
PPSQM_TRIM = (0.01, 0.99)
PPSQM_FLOOR = {"คอนโด": 10_000.0, "บ้านเดี่ยว": 4_000.0, "ทาวน์เฮ้าส์": 4_000.0, "ที่ดิน": 300.0}

# Held out for testing: a fixed random 20% of the most recent year. Nearly every
# listing is a 2569 snapshot of the same market, so holding out the whole year
# would leave almost nothing to fit on; a 2569 fit row is still described only
# by earlier years (build_training_frame), so it cannot look itself up.
# "cal" is held out from every model as well and is used only to set the price
# range (calibrate.py); "test" is scored once and never used to set anything.
TEST_YEARS = (2569,)
FOLD_FRACTIONS = {"test": 0.20, "val": 0.10, "cal": 0.10}  # of TEST_YEARS rows; the rest fit
FOLD_SEED = 42

# Comparable lookups, narrowest first. Each is shrunk toward the next one out.
CELL = ["province", "district", "collateral_type"]
SD_KEY = ["province", "district", "sub_district", "collateral_type"]
EXACT_KEY = CELL + ["n_units", "area_sqm"]
AREA_KEY = CELL + ["area_sqm"]
BAND_KEY = CELL + ["area_bin"]
# Width of a log-area band, ~28% either side - wide enough to hold neighbours,
# narrow enough that a plot and an estate never share one.
BAND_WIDTH = 0.25
# Rows needed before a cell's own median outweighs its parent's, per level.
# The narrower the cell the fewer rows it has, so it is trusted sooner.
SHRINK = {"prov_type": 20.0, "district": 20.0, "dt": 20.0, "sd": 10.0, "band": 5.0, "exact": 2.0,
          "proj": 3.0, "geo": 5.0}

# Bangkok + ปริมณฑล bounding box; a pin outside it is a mistake.
LAT_RANGE = (13.3, 14.4)
LON_RANGE = (99.8, 101.1)
EARTH_M = 6_371_000.0
# Radii the map page reports on, and the neighbour count for the nearest-k median.
GEO_RADII_M = (1000.0, 2000.0)
# A map click within this distance of a project's pin is taken to be that project.
PROJECT_SNAP_M = 75.0
KNN_K = 15
# Size-aware knn: take the KNN_SZ_POOL nearest, keep those within SIZE_RATIO of
# the row's area, and use the KNN_K nearest of those when at least KNN_SZ_MIN remain.
KNN_SZ_POOL = 100
SIZE_RATIO = (0.7, 1.43)
KNN_SZ_MIN = 3
# Kernel comparables: weight = exp(-metres / h_m) * exp(-0.5 * (log size ratio / h_size)^2)
# over the KERN_POOL nearest. "unit" finds near-identical units in the same building,
# "area" the neighbourhood's similar sizes. Widest first: each falls back to the one before.
KERN_POOL = 150
KERNELS = (("kern_area", 400.0, 0.25), ("kern_unit", 75.0, 0.10))
# The weight the wider estimate gets, counted in perfectly matching listings.
KERN_PRIOR = 0.5
# A neighbour's log price is held within this distance of knn_sz_ppsqm, so one typo cannot dominate.
KERN_CLIP = 1.0
# Out-of-fold comparables for fit rows: each row is described by the other folds.
OOF_FOLDS = 5
# Stand-in for a fact the listing does not state; trees split it off cleanly.
UNKNOWN = -1.0
# Columns load_raw provides that a serve-time row may not have.
OPTIONAL = ["bedrooms", "bathrooms", "latitude", "longitude", "project_key",
            "building_age", "transit_m", "estate", *EXTRA_V3]


def _squash(text: str) -> str:
    return re.sub(r"[\s\-–_.,()'\"@&/:]+", "", text).lower()


def project_key(name) -> str | None:
    """One spelling per project across sites. ddproperty titles read
    "MUNIQ Sukhumvit 23 : มิวนีค สุขุมวิท 23", dotproperty gives the Thai half only,
    so both are reduced to the Thai half with spacing and punctuation removed."""
    if not isinstance(name, str):
        return None
    if " : " in name:
        name = name.split(" : ", 1)[1]
    key = _squash(name)
    return key or None


# Shorter names ("ไอดีโอ", "ideo") are brands, not one building.
MIN_PROJECT_KEY = 8


def _match_projects(df: pd.DataFrame) -> pd.Series:
    """Find a known project's name in the title/description of listings that
    carry none (hipflat, baania). Both the Thai and the English spelling from
    ddproperty titles are searched; the longest match whose project sits in
    the listing's own district wins, so "ลุมพินีวิลล์ รามอินทรา" beats a
    same-brand building across town."""
    known = df[df["project_key"].notna()]
    districts = known.groupby("project_key")["district"].agg(set).to_dict()
    aliases = {k: k for k in districts}
    for name, key in zip(known["project_name"], known["project_key"]):
        if isinstance(name, str) and " : " in name:
            aliases.setdefault(_squash(name.split(" : ", 1)[0]), key)
    auto = ahocorasick.Automaton()
    for alias, key in aliases.items():
        if len(alias) >= MIN_PROJECT_KEY:
            auto.add_word(alias, (len(alias), key))
    auto.make_automaton()

    found = df["project_key"].copy()
    missing = found.isna().to_numpy()
    text = (df["title"].fillna("") + " " + df["description"].fillna("")).to_numpy()
    district = df["district"].to_numpy()
    for i in np.flatnonzero(missing):
        best = None
        for _, (n, key) in auto.iter(_squash(text[i])):
            if (best is None or n > best[0]) and (
                    not isinstance(district[i], str) or district[i] in districts[key]):
                best = (n, key)
        if best:
            found.iat[i] = best[1]
    return found


def _spread_by_project(df: pd.DataFrame) -> pd.DataFrame:
    """Copy facts about a building (completion year, rail distance, coordinates)
    from the listings that state them to every listing in the same project.
    These describe the building, not the price, so sharing them leaks nothing."""
    has_key = df["project_key"].notna()
    for col in ("built_year", "transit_m", "latitude", "longitude"):
        per_project = df[has_key].groupby("project_key")[col].median()
        fill = df["project_key"].map(per_project)
        df[col] = df[col].fillna(fill)
    return df


NEAR_DUP_PRICE_TOL = 0.015


def _same_project(a, b) -> bool:
    """A missing project key never blocks a merge; two known keys must be equal."""
    return bool(pd.isna(a) or pd.isna(b) or a == b)


def dedupe_near(df: pd.DataFrame, price_tol: float = NEAR_DUP_PRICE_TOL) -> pd.DataFrame:
    """Keep one row per cross-site copy of a listing.

    Rows are grouped by type, district, rounded area and bedrooms. Inside a group,
    prices are walked in order; a row joins the open cluster while its price is within
    price_tol of the cluster's first price, its source is not already in it, and its
    project_key does not contradict the cluster's (two known, different keys never merge).
    Same-site pairs are never merged. The latest posting in each cluster is kept.
    Rows missing property_type, district or area_sqm are neither clustered nor dropped.
    """
    posted = pd.to_datetime(df["date_posted"], utc=True, format="ISO8601", errors="coerce")
    usable = df[["property_type", "district", "area_sqm"]].notna().all(axis=1).to_numpy()
    frame = pd.DataFrame({
        "t": df["property_type"].to_numpy(),
        "d": df["district"].to_numpy(),
        "a": df["area_sqm"].round().to_numpy(),
        "b": df["bedrooms"].to_numpy(),
        "p": df["price_thb"].to_numpy(dtype=float),
        "s": df["source"].to_numpy(),
        "k": df["project_key"].to_numpy(),
        "posted": posted.fillna(pd.Timestamp(0, tz="UTC")).to_numpy(),
        "pos": np.arange(len(df)),
    })[usable]
    drop: list[int] = []
    for _, grp in frame.groupby(["t", "d", "a", "b"], dropna=False, sort=False):
        clusters: list[list] = []
        cur: list = []
        anchor = np.nan
        sources: set = set()
        cluster_key = None
        for row in grp.sort_values("p", kind="stable").itertuples(index=False):
            if (cur and row.p <= anchor * (1 + price_tol) and row.s not in sources
                    and _same_project(row.k, cluster_key)):
                cur.append(row)
                sources.add(row.s)
                if pd.isna(cluster_key):
                    cluster_key = row.k
            else:
                if cur:
                    clusters.append(cur)
                cur, anchor, sources, cluster_key = [row], row.p, {row.s}, row.k
        if cur:
            clusters.append(cur)
        for members in clusters:
            keeper = max(members, key=lambda r: r.posted)
            drop.extend(r.pos for r in members if r.pos != keeper.pos)
    keep = np.ones(len(df), dtype=bool)
    keep[drop] = False
    return df.iloc[np.flatnonzero(keep)]


def listing_age_days(snapshot: pd.Series, posted: pd.Series) -> pd.Series:
    """Days from the posting date to the scrape that saw the listing, floored at 0.
    NaN where the posting date is missing. snapshot is "YYYY-MM-DD"; posted is UTC."""
    age = (pd.to_datetime(snapshot, utc=True) - posted).dt.days.astype(float)
    return age.clip(lower=0)


def load_raw() -> pd.DataFrame:
    cols = ["project_name", "property_type", "bedrooms", "bathrooms", "area_sqm", "price_thb",
            "sub_district", "district", "province", "date_posted", "latitude", "longitude",
            "built_year", "transit_m", "title", "description"]
    parts = []
    # Default folder first, then extra folders, so keep="last" prefers the newer copy.
    sources = [(DATA_DIR, SCRAPE_DATE)] + list(EXTRA_DATA)
    for directory, scrape_date in sources:
        for src in SOURCES:
            df = pd.read_csv(directory / f"{src}_listings.csv",
                             usecols=lambda c: c in cols or c == "land_sqwa")
            df["property_type"] = df["property_type"].replace(TYPE_ALIASES)
            if "land_sqwa" in df:
                # Land listings on baania give plot size in wa only (1 wa = 4 sqm), with
                # area_sqm either empty or 0.
                land = (df["property_type"] == "ที่ดิน") & ~(df["area_sqm"] > 0)
                df.loc[land, "area_sqm"] = df.loc[land, "land_sqwa"] * 4
            if src == "hipflat":
                df["date_posted"] = df["date_posted"].fillna(scrape_date)
            df["sub_district"] = df["sub_district"].fillna(NO_SUBDISTRICT)
            parts.append(df.assign(source=src, snapshot=scrape_date)
                         .reindex(columns=cols + ["source", "land_sqwa", "snapshot"]))
    df = pd.concat(parts, ignore_index=True)
    df = df[df["property_type"].isin(PROPERTY_TYPES)].dropna(subset=["date_posted"])
    # Coordinates outside Bangkok + ปริมณฑล are a mis-pinned map marker.
    off_map = ~(df["latitude"].between(*LAT_RANGE) & df["longitude"].between(*LON_RANGE))
    df.loc[off_map, ["latitude", "longitude"]] = np.nan
    df["project_key"] = df["project_name"].map(project_key)
    df["project_key"] = _match_projects(df)
    df = _spread_by_project(df)
    text = df["title"].fillna("") + " " + df["description"].fillna("")
    df["estate"] = estate_flag(df["property_type"], df["project_key"], text)
    facts = text_facts(text, df["property_type"], df["land_sqwa"])
    df = df.assign(land_sqwa=facts["land_sqwa"], floors=facts["floors"], corner=facts["corner"])
    # Not features: what the text says about security and management, for
    # grading projects (projects.py).
    df = df.join(quality_flags(text))
    # The same unit is often re-posted, on one site or across sites; keep one
    # copy so it cannot sit in both train and test.
    df = df.drop_duplicates(
        ["property_type", "area_sqm", "price_thb", "bedrooms", "district"],
        keep="last")
    before_near = len(df)
    df = dedupe_near(df)
    dropped_near = before_near - len(df)
    date = pd.to_datetime(df["date_posted"], utc=True, format="ISO8601", errors="coerce")
    df = df[date.notna()]
    year = (date[date.notna()].dt.year + 543).astype(int)
    posted = date[date.notna()]
    out = pd.DataFrame({
        "collateral_type": df["property_type"],
        "province": df["province"],
        "district": df["district"],
        "sub_district": df["sub_district"],
        "area_sqm": df["area_sqm"],
        "n_units": 1,
        "year": year,
        "bedrooms": df["bedrooms"],
        "bathrooms": df["bathrooms"],
        "latitude": df["latitude"],
        "longitude": df["longitude"],
        "project_key": df["project_key"],
        "project_name": df["project_name"],
        # Completion year is CE on ddproperty; age is counted at the listing year.
        "building_age": (year - 543 - df["built_year"]).clip(lower=0),
        "transit_m": df["transit_m"],
        "estate": df["estate"],
        "land_sqwa": df["land_sqwa"],
        "floors": df["floors"],
        "corner": df["corner"],
        "security": df["security"],
        "juristic": df["juristic"],
        "rent_like": _rent_like(df["title"]),
        # Provenance and the parsed posting date: kept for reporting, not features.
        "source": df["source"],
        # Scrape date of the folder the row came from; drives recency weighting.
        "snapshot": df["snapshot"],
        "posted": posted,
        # Days the listing had been up when it was scraped (0 = posted that day or later).
        "listing_age_d": listing_age_days(df["snapshot"], posted),
        TARGET: df["price_thb"],
    })
    out.attrs["dropped_near_dup"] = dropped_near
    return out


# A monthly price in the title ("13,000 บาทต่อเดือน") or a rent-only title is a
# rental posted into the sale feed; its price is rent, not market value.
RENT_PRICED_RE = r"ต่อเดือน|/\s*เดือน|per month|/\s*month|/\s*mo\b"
RENT_WORD_RE = r"เช่า|for rent|\brent\b"
SALE_WORD_RE = r"ขาย|sale|sell"


def _rent_like(title: pd.Series) -> pd.Series:
    t = title.fillna("").str.lower()
    priced_per_month = t.str.contains(RENT_PRICED_RE, regex=True)
    rent_only = t.str.contains(RENT_WORD_RE, regex=True) & ~t.str.contains(SALE_WORD_RE, regex=True)
    return priced_per_month | rent_only


def clean(df: pd.DataFrame, ppsqm_trim: tuple[float, float] = PPSQM_TRIM) -> tuple[pd.DataFrame, dict]:
    """Drop unusable rows. Returns the cleaned frame and a report of what went."""
    n0 = len(df)
    report = {"rows_in": n0}
    # Read before any pandas operation: attrs are not guaranteed to survive filtering.
    if "dropped_near_dup" in df.attrs:
        report["dropped_near_dup"] = df.attrs["dropped_near_dup"]

    df = df.dropna(subset=[TARGET, "area_sqm", "collateral_type", "district", "province"])
    report["dropped_null"] = n0 - len(df)

    n = len(df)
    df = df[(df[TARGET] >= MIN_VALUE) & (df[TARGET] <= MAX_VALUE)]
    report["dropped_value_range"] = n - len(df)

    n = len(df)
    df = df[(df["area_sqm"] >= MIN_AREA) & (df["area_sqm"] <= MAX_AREA)]
    report["dropped_area_range"] = n - len(df)

    n = len(df)
    if "rent_like" in df:
        df = df[~df["rent_like"].astype(bool)]
    # Below these baht/sqm no sale in Bangkok + ปริมณฑล exists; a monthly rent
    # typed into the price box lands here even when the title does not say so.
    floor = df["collateral_type"].map(PPSQM_FLOOR).fillna(0.0)
    df = df[df[TARGET] / df["area_sqm"] >= floor]
    report["dropped_rent"] = n - len(df)

    n = len(df)
    ppsqm = df[TARGET] / df["area_sqm"]
    lo = ppsqm.groupby(df["collateral_type"]).transform(lambda s: s.quantile(ppsqm_trim[0]))
    hi = ppsqm.groupby(df["collateral_type"]).transform(lambda s: s.quantile(ppsqm_trim[1]))
    df = df[(ppsqm >= lo) & (ppsqm <= hi)]
    report["dropped_ppsqm_tails"] = n - len(df)

    # Rare categories can't be learned and break one-hot/target encoding at
    # serve time; fold anything under 50 rows into an explicit bucket.
    n = len(df)
    for col in CATEGORICAL:
        counts = df[col].value_counts()
        rare = counts[counts < 50].index
        df.loc[df[col].isin(rare), col] = "อื่น ๆ"
    report["folded_rare_categories"] = n - len(df)

    df = df.astype({c: "string" for c in CATEGORICAL})
    for c in CATEGORICAL:
        df[c] = df[c].astype(str)

    report["rows_out"] = len(df)
    return df.reset_index(drop=True), report


def assign_folds(df: pd.DataFrame) -> pd.Series:
    """'fit' / 'val' / 'cal' / 'test' per row. Older years are all 'fit'; TEST_YEARS
    rows are dealt out at random with a fixed seed so every script sees the
    same held-out set."""
    fold = pd.Series("fit", index=df.index)
    recent = df.index[df["year"].isin(TEST_YEARS)]
    u = pd.Series(np.random.default_rng(FOLD_SEED).random(len(recent)), index=recent)
    # Cumulative cut points over one draw: test, then val, then cal, then fit.
    test_end = FOLD_FRACTIONS["test"]
    val_end = test_end + FOLD_FRACTIONS["val"]
    cal_end = val_end + FOLD_FRACTIONS["cal"]
    fold[u.index[u < test_end]] = "test"
    fold[u.index[(u >= test_end) & (u < val_end)]] = "val"
    fold[u.index[(u >= val_end) & (u < cal_end)]] = "cal"
    return fold


def split(df: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Hold out a fixed random slice of the newest year for testing.

    The test rows and the train rows are different listings of the same 2569
    market. A training row is still only ever described by earlier years, so
    the score measures how well comparables from the past price a listing the
    model has never seen - which is how the app is used.
    """
    fold = assign_folds(df)
    lock_path = os.environ.get("OPENPLOT_FOLD_LOCK")
    if lock_path:
        from fold_lock import apply_lock  # lazy: fold_lock imports this module
        lock = pd.read_csv(lock_path, dtype=str, keep_default_na=False)
        fold = apply_lock(df, fold, lock)
    test = df[fold == "test"]
    train = df[fold != "test"].assign(fold=fold[fold != "test"])
    return train.reset_index(drop=True), test.reset_index(drop=True)


# --------------------------------------------------------------------------
# target
# --------------------------------------------------------------------------
def log_ppsqm(df: pd.DataFrame) -> np.ndarray:
    """The models predict log price per sqm, not log price.

    Area explains most of the spread in appraisal_value and is already a
    feature; asking the trees to re-derive it from splits wastes their depth on
    the one thing we know exactly.
    """
    return np.log(df[TARGET].to_numpy(dtype=float) / df["area_sqm"].to_numpy(dtype=float))


def to_price(pred_log_ppsqm: np.ndarray, area: np.ndarray) -> np.ndarray:
    return np.exp(pred_log_ppsqm) * np.asarray(area, dtype=float)


# --------------------------------------------------------------------------
# comparables
# --------------------------------------------------------------------------
def _with_helpers(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    # A caller (the API, a test) may know none of these; absent means unknown.
    for col in OPTIONAL:
        if col not in out:
            out[col] = np.nan
    # merge_asof refuses to join an int column against a float one, and a
    # caller passing area as a whole number is entirely reasonable.
    out["area_sqm"] = out["area_sqm"].astype(float)
    out["log_area"] = np.log(out["area_sqm"].to_numpy(dtype=float))
    out["area_bin"] = np.round(out["log_area"] / BAND_WIDTH)
    out["area_per_unit"] = out["area_sqm"] / out["n_units"].clip(lower=1)
    return out


def build_reference(hist: pd.DataFrame) -> dict:
    """Summarise past appraisals at every lookup width. Fit on history ONLY.

    Values are medians of log price per sqm, so they stay comparable across
    property sizes and blend on a sane scale.
    """
    h = _with_helpers(hist)
    h["lppsqm"] = log_ppsqm(h)

    def table(keys: list[str], extra: bool = False) -> pd.DataFrame:
        g = h.groupby(keys)["lppsqm"]
        cols = {"med": g.median(), "n": g.size()}
        if extra:
            cols["iqr"] = g.quantile(0.75) - g.quantile(0.25)
        cols["last"] = h.groupby(keys)["year"].max()
        return pd.DataFrame(cols)

    return {
        "proj": table(["collateral_type", "project_key"]),
        "proj_pins": _project_pins(h),
        "geo": _geo_index(h),
        "global": float(h["lppsqm"].median()),
        "type": h.groupby("collateral_type")["lppsqm"].median(),
        "province": h.groupby("province")["lppsqm"].median(),
        "prov_type": table(["province", "collateral_type"]),
        "district": table(["province", "district"]),
        "dt": table(CELL, extra=True),
        "sd": table(SD_KEY),
        "band": table(BAND_KEY),
        "exact": table(EXACT_KEY),
        # Sorted once here so add_features can merge_asof against it directly.
        "by_area": (h.groupby(AREA_KEY)["lppsqm"].median().reset_index()
                    .rename(columns={"lppsqm": "nn_ppsqm", "area_sqm": "nn_area"})
                    .sort_values("nn_area")),
        # Median floor area per project; proj_area_ratio compares a listing to it.
        "proj_area": (h.dropna(subset=["project_key"])
                      .groupby(["collateral_type", "project_key"])["area_sqm"].median()),
    }


def _project_pins(h: pd.DataFrame) -> dict | None:
    """One pin per project (median of its listings' pins), for snapping a map click."""
    pins = (h.dropna(subset=["project_key", "latitude", "longitude"])
            .groupby("project_key")[["latitude", "longitude"]].median())
    if pins.empty:
        return None
    return {"tree": BallTree(np.radians(pins.to_numpy(dtype=float)), metric="haversine"),
            "keys": pins.index.to_numpy()}


def snap_to_project(df: pd.DataFrame, ref: dict, max_m: float = PROJECT_SNAP_M) -> pd.Series:
    """Project of each pinned row with none stated: the nearest project pin
    within max_m. A click on a condo tower lands on its own project."""
    # object dtype: an all-blank column arrives as float64 and refuses strings.
    keys = (df["project_key"] if "project_key" in df else pd.Series(None, index=df.index)).astype(object)
    pins = ref.get("proj_pins")
    if pins is None or "latitude" not in df:
        return keys
    need = (keys.isna() & df["latitude"].notna() & df["longitude"].notna()).to_numpy()
    if not need.any():
        return keys
    coords = np.radians(df.loc[need, ["latitude", "longitude"]].to_numpy(dtype=float))
    dist, ix = pins["tree"].query(coords, k=1)
    hit = dist[:, 0] * EARTH_M <= max_m
    snapped = np.where(hit, pins["keys"][ix[:, 0]], None)
    keys.loc[need] = snapped
    return keys


def _geo_index(h: pd.DataFrame) -> dict:
    """Per property type: a haversine BallTree over every listing with a map pin."""
    out = {}
    pinned = h.dropna(subset=["latitude", "longitude"])
    for ptype, g in pinned.groupby("collateral_type"):
        out[ptype] = {
            "tree": BallTree(np.radians(g[["latitude", "longitude"]].to_numpy(dtype=float)),
                             metric="haversine"),
            "lppsqm": g["lppsqm"].to_numpy(dtype=float),
            "area": g["area_sqm"].to_numpy(dtype=float),
        }
    return out


def radius_medians(index: dict, coords_deg: np.ndarray, radius_m: float,
                   chunk: int = 4000) -> tuple[np.ndarray, np.ndarray]:
    """Median log price per sqm and count of listings within radius_m of each point."""
    med = np.full(len(coords_deg), np.nan)
    cnt = np.zeros(len(coords_deg))
    X = np.radians(coords_deg)
    for start in range(0, len(X), chunk):
        idx = index["tree"].query_radius(X[start:start + chunk], r=radius_m / EARTH_M)
        for j, ix in enumerate(idx):
            if len(ix):
                med[start + j] = np.median(index["lppsqm"][ix])
                cnt[start + j] = len(ix)
    return med, cnt


def _geo_features(out: pd.DataFrame, ref: dict, fallback: np.ndarray) -> dict:
    """Neighbourhood prices for rows with a map pin; the sub-district for the rest."""
    n = len(out)
    res = {
        "geo1_ppsqm": fallback.copy(), "geo1_n": np.zeros(n),
        "geo2_ppsqm": fallback.copy(), "geo2_n": np.zeros(n),
        # 9.0 in log space and 50 km stand for "nothing nearby on record".
        "knn_ppsqm": fallback.copy(), "knn_dist_m": np.full(n, 50_000.0),
        # Unpinned rows: size-aware knn is the plain knn, and there is no spread.
        "knn_sz_ppsqm": fallback.copy(), "knn_sz_dist_m": np.full(n, 50_000.0),
        "knn_iqr": np.zeros(n),
    }
    coords = out[["latitude", "longitude"]].to_numpy(dtype=float)
    pinned = ~np.isnan(coords).any(axis=1)
    types = out["collateral_type"].to_numpy()
    for ptype, index in ref["geo"].items():
        rows = np.flatnonzero(pinned & (types == ptype))
        if not len(rows):
            continue
        for name, radius in zip(("geo1", "geo2"), GEO_RADII_M):
            med, cnt = radius_medians(index, coords[rows], radius)
            res[f"{name}_ppsqm"][rows] = _shrink(med, cnt, fallback[rows], SHRINK["geo"])
            res[f"{name}_n"][rows] = cnt
        pool = min(KNN_SZ_POOL, len(index["lppsqm"]))
        dist, ix = index["tree"].query(np.radians(coords[rows]), k=pool)
        lp = index["lppsqm"][ix]
        k = min(KNN_K, pool)
        res["knn_ppsqm"][rows] = np.median(lp[:, :k], axis=1)
        res["knn_dist_m"][rows] = dist[:, k - 1] * EARTH_M
        q25, q75 = np.percentile(lp[:, :k], [25, 75], axis=1)
        res["knn_iqr"][rows] = q75 - q25
        sz_p, sz_d = _size_knn(index, out["area_sqm"].to_numpy(dtype=float)[rows],
                               dist, ix, res["knn_ppsqm"][rows], res["knn_dist_m"][rows])
        res["knn_sz_ppsqm"][rows] = sz_p
        res["knn_sz_dist_m"][rows] = sz_d
    return res


def _kernel_features(out: pd.DataFrame, ref: dict, chunk: int = 20_000) -> dict:
    """Weighted mean log ppsqm of nearby listings, and the total weight behind it.
    Rows without a pin, and bundles whose index stores no areas, keep knn_sz_ppsqm and 0."""
    parent = out["knn_sz_ppsqm"].to_numpy(dtype=float)
    res = {}
    for name, _, _ in KERNELS:
        res[f"{name}_ppsqm"], res[f"{name}_n"] = parent.copy(), np.zeros(len(out))
    coords = out[["latitude", "longitude"]].to_numpy(dtype=float)
    pinned = ~np.isnan(coords).any(axis=1)
    types = out["collateral_type"].to_numpy()
    area = out["area_sqm"].to_numpy(dtype=float)
    for ptype, index in ref["geo"].items():
        if "area" not in index:
            continue
        of_type = np.flatnonzero(pinned & (types == ptype))
        for start in range(0, len(of_type), chunk):
            rows = of_type[start:start + chunk]
            dist, ix = index["tree"].query(np.radians(coords[rows]), k=min(KERN_POOL, len(index["area"])))
            size = np.log(index["area"][ix] / area[rows][:, None])
            est = parent[rows]
            lp = np.clip(index["lppsqm"][ix], est[:, None] - KERN_CLIP, est[:, None] + KERN_CLIP)
            for name, h_m, h_size in KERNELS:
                w = np.exp(-dist * EARTH_M / h_m - 0.5 * (size / h_size) ** 2)
                total = w.sum(axis=1)
                est = ((w * lp).sum(axis=1) + KERN_PRIOR * est) / (total + KERN_PRIOR)
                res[f"{name}_ppsqm"][rows], res[f"{name}_n"][rows] = est, total
    return res


def _size_knn(index: dict, area: np.ndarray, dist: np.ndarray, ix: np.ndarray,
              knn_p: np.ndarray, knn_d: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Median log ppsqm and farthest distance of the KNN_K nearest listings whose
    area is within SIZE_RATIO of the row's. Rows with fewer than KNN_SZ_MIN such
    listings keep the plain knn values. An index without areas (built before
    they were stored) cannot filter by size, so it always keeps them."""
    if "area" not in index:
        return knn_p.copy(), knn_d.copy()
    lo, hi = SIZE_RATIO
    cand = index["area"][ix]
    ok = (cand >= lo * area[:, None]) & (cand <= hi * area[:, None])
    take = ok & (np.cumsum(ok, axis=1) <= KNN_K)
    enough = take.sum(axis=1) >= KNN_SZ_MIN
    vals = np.where(take, index["lppsqm"][ix], np.nan)
    far = np.where(take, dist, 0.0).max(axis=1) * EARTH_M
    sz_p = knn_p.copy()
    sz_d = knn_d.copy()
    if enough.any():
        # Only rows with KNN_SZ_MIN+ survivors reach nanmedian, so no all-NaN slice.
        sz_p[enough] = np.nanmedian(vals[enough], axis=1)
        sz_d[enough] = far[enough]
    return sz_p, sz_d


def _shrink(med: np.ndarray, n: np.ndarray, parent: np.ndarray, k: float) -> np.ndarray:
    """Pull a cell's median toward its parent's until the cell has enough rows.

    A district with three condo appraisals should not override the province;
    one with three hundred should. k is the row count at which the two weigh
    the same.
    """
    n = np.nan_to_num(n)
    med = np.where(np.isnan(med), parent, med)
    return (n * med + k * parent) / (n + k)


def attach_road_features(out: pd.DataFrame, lat, lon, path) -> pd.DataFrame:
    """Attach the six road columns from the index at `path`; NaN pins get -1."""
    import roads  # only reached when OPENPLOT_ROADS is set
    feats = roads.load_index(path).features(lat, lon)
    return out.assign(**{c: feats[c].to_numpy() for c in roads.ROAD_FEATURES})


def add_features(df: pd.DataFrame, ref: dict) -> pd.DataFrame:
    """Attach every column in NUMERIC. Never returns NaN: each lookup that
    misses falls back to the next width out, and the widest is a constant."""
    out = _with_helpers(df)
    # A pin with no project named (a map click, an unlabelled listing) takes
    # the project it sits on - the same rule at fit, test and serve time.
    out["project_key"] = snap_to_project(out, ref)
    g = ref["global"]

    def lookup(table: pd.DataFrame, keys: list[str], col: str) -> np.ndarray:
        idx = pd.MultiIndex.from_frame(out[keys])
        return table[col].reindex(idx).to_numpy(dtype=float)

    typ = out["collateral_type"].map(ref["type"]).to_numpy(dtype=float)
    typ = np.where(np.isnan(typ), g, typ)
    prov = out["province"].map(ref["province"]).to_numpy(dtype=float)
    prov = np.where(np.isnan(prov), g, prov)

    pt = _shrink(lookup(ref["prov_type"], ["province", "collateral_type"], "med"),
                 lookup(ref["prov_type"], ["province", "collateral_type"], "n"),
                 typ, SHRINK["prov_type"])
    dist = _shrink(lookup(ref["district"], ["province", "district"], "med"),
                   lookup(ref["district"], ["province", "district"], "n"),
                   prov, SHRINK["district"])
    dt_n = lookup(ref["dt"], CELL, "n")
    dt = _shrink(lookup(ref["dt"], CELL, "med"), dt_n, pt, SHRINK["dt"])
    # Sub-district (แขวง): a district's condos can differ two-fold between its
    # ends, and the web form asks for exactly this.
    sd_n = lookup(ref["sd"], SD_KEY, "n")
    sd = _shrink(lookup(ref["sd"], SD_KEY, "med"), sd_n, dt, SHRINK["sd"])
    band_n = lookup(ref["band"], BAND_KEY, "n")
    band = _shrink(lookup(ref["band"], BAND_KEY, "med"), band_n, sd, SHRINK["band"])
    exact_n = lookup(ref["exact"], EXACT_KEY, "n")
    exact = _shrink(lookup(ref["exact"], EXACT_KEY, "med"), exact_n, band, SHRINK["exact"])
    exact_last = lookup(ref["exact"], EXACT_KEY, "last")

    # Same district, type and size but any unit count - wider than `exact`.
    by_area = ref["by_area"]
    area_tab = (by_area.set_index(CELL + ["nn_area"])["nn_ppsqm"])
    idx = pd.MultiIndex.from_frame(out[AREA_KEY])
    comp2_med = area_tab.reindex(idx).to_numpy(dtype=float)
    out["comp2_n"] = (~np.isnan(comp2_med)).astype(float)
    out["comp2_ppsqm"] = np.where(np.isnan(comp2_med), dt, comp2_med)

    # The closest size on record in this district - what an appraiser reaches
    # for when nothing of exactly this size has ever been valued here.
    left = out.reset_index().sort_values("area_sqm")
    merged = pd.merge_asof(left, by_area, left_on="area_sqm", right_on="nn_area",
                           by=CELL, direction="nearest")
    merged = merged.set_index("index").reindex(out.index)
    nn = merged["nn_ppsqm"].to_numpy(dtype=float)
    nn_area = merged["nn_area"].to_numpy(dtype=float)
    out["nn_ppsqm"] = np.where(np.isnan(nn), dt, nn)
    gap = np.abs(np.log(nn_area) - out["log_area"].to_numpy(dtype=float))
    # 9.0 = "no comparable at all", further than any real size difference.
    out["nn_dist"] = np.where(np.isnan(gap), 9.0, gap)

    out["type_ppsqm"] = typ
    out["province_ppsqm"] = prov
    out["prov_type_ppsqm"] = pt
    out["district_ppsqm"] = dist
    out["dt_ppsqm"] = dt
    out["dt_n"] = np.nan_to_num(dt_n)
    out["dt_iqr"] = np.nan_to_num(lookup(ref["dt"], CELL, "iqr"))
    out["sd_ppsqm"] = sd
    out["sd_n"] = np.nan_to_num(sd_n)
    out["band_ppsqm"] = band
    out["band_n"] = np.nan_to_num(band_n)
    out["comp_ppsqm"] = exact
    out["comp_n"] = np.nan_to_num(exact_n)
    year = out["year"].to_numpy(dtype=float)
    out["comp_age"] = year - np.where(np.isnan(exact_last), year, exact_last)
    # How far this exact size sits from the district's going rate. Positive
    # means the size itself carries a premium the district median misses.
    out["comp_gap"] = exact - dt

    proj_key = ["collateral_type", "project_key"]
    proj_n = lookup(ref["proj"], proj_key, "n")
    out["proj_ppsqm"] = _shrink(lookup(ref["proj"], proj_key, "med"), proj_n, sd, SHRINK["proj"])
    out["proj_n"] = np.nan_to_num(proj_n)
    out = out.assign(**_geo_features(out, ref, sd))
    out = out.assign(**_kernel_features(out, ref))
    out["proj_area_ratio"] = _proj_area_ratio(out, ref)
    # A house that names (or snaps to) a project is in that estate.
    in_project = out["project_key"].notna() & out["collateral_type"].isin(ESTATE_TYPES)
    out["estate"] = out["estate"].astype(float).where(~(out["estate"].isna() & in_project), IN_ESTATE)
    if ROADS_PATH:
        # Raw lat/lon: NaN pins are handled inside the index lookup, before the UNKNOWN fill below.
        out = attach_road_features(out, out["latitude"].to_numpy(dtype=float),
                                   out["longitude"].to_numpy(dtype=float), ROADS_PATH)
    for col in ("bedrooms", "bathrooms", "building_age", "transit_m", "estate", "latitude", "longitude",
                *EXTRA_V3):
        out[col] = out[col].astype(float).fillna(UNKNOWN)
    return out


def _proj_area_ratio(out: pd.DataFrame, ref: dict) -> np.ndarray:
    """log area minus log of the project's median area; 0 with no project on record."""
    table = ref.get("proj_area")
    if table is None or not len(table):
        return np.zeros(len(out))
    idx = pd.MultiIndex.from_frame(out[["collateral_type", "project_key"]])
    med = table.reindex(idx).to_numpy(dtype=float)
    # A median of zero or less has no log; treat it as no project on record.
    med = np.where(med > 0, med, np.nan)
    ratio = out["log_area"].to_numpy(dtype=float) - np.log(med)
    return np.nan_to_num(ratio, nan=0.0)


def build_training_frame(train: pd.DataFrame, click_rows: bool = False) -> pd.DataFrame:
    """Feature rows for fitting, each described only by OTHER rows.

    Building the comparable tables from the whole training set would let a row
    look itself up and the models would learn to copy an answer they will not
    have at serve time. Rows are dealt into OOF_FOLDS folds and each fold is
    described by the other folds - the same position a new listing is in when
    it is priced against everything on record.

    The rows being described also have their optional facts blanked at random
    (mask_optional): the web form rarely knows the project and often not the
    rooms or a map pin, and without this the models read "unknown" as "the
    kind of listing that never states it" instead of "not told".

    With click_rows every pinned row is added a second time as a map click sees it
    (form_view): the random blanking alone almost never produces that exact view, which
    is the one the app is used with. Do not cross-validate on such a frame: the two
    copies of a row would land in different folds.
    """
    rng = np.random.default_rng(FOLD_SEED)
    fold = rng.integers(0, OOF_FOLDS, len(train))
    stated, clicked = [], []
    for k in range(OOF_FOLDS):
        ref, rows = build_reference(train[fold != k]), train[fold == k]
        stated.append(add_features(mask_optional(rows, rng), ref))
        if click_rows:
            clicked.append(add_features(form_view(rows[rows["latitude"].notna()]), ref))
    return pd.concat(stated + clicked, ignore_index=True)


# Facts a listing may state but a user of the form may not know, blanked
# together per group, each group independently with probability MASK_P.
MASK_GROUPS = [["project_key"], ["bedrooms", "bathrooms"], ["latitude", "longitude"],
               ["building_age", "transit_m"], ["estate"], ["land_sqwa", "floors", "corner"]]
MASK_P = 0.4
# What an empty form sends: no project, rooms or building facts. A map pin may
# still be there (the user clicked), so it is kept.
FORM_HIDDEN = ["project_key", "bedrooms", "bathrooms", "building_age", "transit_m", "estate",
               "land_sqwa", "floors", "corner"]


def mask_optional(df: pd.DataFrame, rng: np.random.Generator) -> pd.DataFrame:
    out = df.copy()
    for group in MASK_GROUPS:
        hide = rng.random(len(out)) < MASK_P
        out.loc[hide, [c for c in group if c in out]] = np.nan
    return out


def form_view(df: pd.DataFrame) -> pd.DataFrame:
    """The rows as the web form would describe them, for an honest app score."""
    out = df.assign(**{c: np.nan for c in FORM_HIDDEN})
    if STALE_FEATURE:
        # The form has no posting date: every app listing is a fresh ddproperty listing.
        out = out.assign(listing_age_d=0.0, source=SERVE_SOURCE)
    return out


if __name__ == "__main__":
    raw = load_raw()
    df, report = clean(raw)
    train, test = split(df)
    print("cleaning report:")
    for k, v in report.items():
        print(f"  {k:26s} {v:>8,}")
    print(f"\ntrain rows {len(train):,}  (years {sorted(train.year.unique())})")
    print(f"test  rows {len(test):,}  (years {sorted(test.year.unique())})")
    print(f"\ntarget: median {df[TARGET].median():,.0f}  mean {df[TARGET].mean():,.0f}")
    print(f"area:   median {df.area_sqm.median():,.1f}")
    print(f"\ncategories: " + ", ".join(f"{c}={df[c].nunique()}" for c in CATEGORICAL))

    frame = build_training_frame(train)
    print(f"\nfeature rows {len(frame):,} (earliest year dropped: no history)")
    print(f"exact comparable found for {(frame.comp_n > 0).mean():.1%} of them")
    assert frame[FEATURES].notna().all().all(), "features must never be NaN"
