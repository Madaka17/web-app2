"""Plot size, floors and corner stated in a listing's title and description.

Each fact is -1 / NaN unless the text says it. Plot size is in wa (1 wa = 4 sqm),
the same unit as the land_sqwa column the sites scrape.
"""
from __future__ import annotations

import re

import numpy as np
import pandas as pd

# A plot size is a run of "<number> <unit>" tokens, e.g. "1 ไร่ 2 งาน 50 ตารางวา".
# Only the first such run in the text is read.
_UNIT = r"ไร่|งาน|ตร\.ว\.?|ตารางวา|sq\.?\s*wa|sqw"
_LAND_RUN = rf"(?:\d+(?:\.\d+)?\s*(?:{_UNIT})\s*)+"
_LAND_TOKEN = re.compile(rf"(\d+(?:\.\d+)?)\s*({_UNIT})")
_WA_PER_UNIT = {"ไร่": 400.0, "งาน": 100.0}
LAND_MIN_WA, LAND_MAX_WA = 5.0, 20_000.0

_FLOOR_THAI = r"(?<!\d)(\d{1,2})\s*ชั้น"
_FLOOR_EN = r"(?<!\d)(\d{1,2})[- ]?(?:storey|story)"
FLOOR_TYPES = ("บ้านเดี่ยว", "ทาวน์เฮ้าส์")
FLOOR_MIN, FLOOR_MAX = 1.0, 5.0
_CORNER = r"(?:หลังมุม|แปลงมุม|corner)"


def _wa_in(run: object) -> float:
    if not isinstance(run, str):
        return np.nan
    total = 0.0
    for number, unit in _LAND_TOKEN.findall(run):
        total += float(number) * _WA_PER_UNIT.get(unit, 1.0)
    return total if total > 0 else np.nan


def text_facts(text: pd.Series, property_type: pd.Series, land_sqwa: pd.Series) -> pd.DataFrame:
    """Read land_sqwa, floors and corner from listing text.

    The scraped land_sqwa column wins where it is set; the text fills the rest.
    """
    lower = text.fillna("").astype(str).str.lower().str.replace(",", "", regex=False)

    run = lower.str.extract(rf"({_LAND_RUN})", expand=False)
    from_text = run.map(_wa_in).astype(float)
    from_text = from_text.where((from_text >= LAND_MIN_WA) & (from_text <= LAND_MAX_WA))
    land = land_sqwa.astype(float).where(land_sqwa.notna(), from_text)

    thai = lower.str.extract(rf"{_FLOOR_THAI}", expand=False).astype(float)
    english = lower.str.extract(rf"{_FLOOR_EN}", expand=False).astype(float)
    floors = thai.fillna(english)
    floors = floors.where((floors >= FLOOR_MIN) & (floors <= FLOOR_MAX))
    floors = floors.where(property_type.isin(FLOOR_TYPES))

    corner = lower.str.contains(_CORNER, regex=True).astype(float).where(lambda s: s == 1.0)

    return pd.DataFrame({"land_sqwa": land, "floors": floors, "corner": corner}, index=text.index)
