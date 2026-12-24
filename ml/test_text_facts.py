"""Facts read from listing text: plot size (wa), floors and corner."""
from __future__ import annotations

import numpy as np
import pandas as pd

from text_facts import text_facts


def _facts(text: str, ptype: str = "บ้านเดี่ยว", land: float = np.nan) -> pd.Series:
    out = text_facts(pd.Series([text]), pd.Series([ptype]), pd.Series([land], dtype=float))
    return out.iloc[0]


def test_floors_and_wa_come_from_a_house_listing():
    row = _facts("บ้านเดี่ยว 2 ชั้น 50 ตร.ว.")
    assert row["land_sqwa"] == 50
    assert row["floors"] == 2


def test_rai_ngan_and_wa_add_up():
    assert _facts("ที่ดิน 1 ไร่ 2 งาน 50 ตารางวา", "ที่ดิน")["land_sqwa"] == 650


def test_thousands_separator_is_read_as_one_number():
    assert _facts("land 1,200 sq.wa", "ที่ดิน")["land_sqwa"] == 1200


def test_rai_alone_is_400_wa():
    assert _facts("3 ไร่", "ที่ดิน")["land_sqwa"] == 1200


def test_half_storey_reads_as_the_whole_floor():
    assert _facts("บ้าน 3 ชั้นครึ่ง", "บ้านเดี่ยว")["floors"] == 3


def test_floor_number_on_a_condo_is_ignored():
    assert np.isnan(_facts("ชั้น 25", "คอนโด")["floors"])


def test_english_storey_counts_as_floors():
    assert _facts("townhouse 2-storey", "ทาวน์เฮ้าส์")["floors"] == 2


def test_corner_unit_in_thai_or_english():
    assert _facts("หลังมุม 2 ชั้น", "บ้านเดี่ยว")["corner"] == 1.0
    assert _facts("corner unit", "บ้านเดี่ยว")["corner"] == 1.0


def test_no_corner_mention_is_nan():
    assert np.isnan(_facts("บ้านเดี่ยว 2 ชั้น", "บ้านเดี่ยว")["corner"])


def test_scraped_land_column_wins_over_text():
    assert _facts("บ้านเดี่ยว 60 ตร.ว.", "บ้านเดี่ยว", land=40)["land_sqwa"] == 40


def test_implausible_plot_sizes_are_unknown():
    assert np.isnan(_facts("2 ตร.ว.", "ที่ดิน")["land_sqwa"])
    assert np.isnan(_facts("50000 ตร.ว.", "ที่ดิน")["land_sqwa"])
