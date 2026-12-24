import pytest

from fetch_price_index import PriceIndexError, backtest, growth, month_range, read_series, SERIES


def months(start, n):
    return month_range(start, n)


def csv_text(columns, rows):
    """columns: list of month labels. rows: {series code: {month: value}}."""
    lines = ["FREQ,Series," + ",".join(columns)]
    for code, values in rows.items():
        cells = [str(values[m]) if m in values else "" for m in columns]
        lines.append(",".join(["M", code] + cells))
    return "\n".join(lines) + "\n"


def full_rows(n=120, skip=None):
    cols = months("2008-03", n)
    rows = {}
    for code in SERIES.values():
        rows[code] = {m: 100.0 + i for i, m in enumerate(cols)}
    if skip:
        code, drop = skip
        rows[code] = {m: v for m, v in rows[code].items() if m != drop}
    return cols, rows


def test_one_year_growth_on_hand_made_series():
    values = [100.0] * 12 + [90.0, 120.0]
    assert growth(values, 1) == {"low": 0.9, "mid": 1.05, "high": 1.2, "up_pct": 50}


def test_two_year_growth_uses_a_24_month_lag():
    values = [float(i) for i in range(1, 27)]
    assert growth(values, 2) == {"low": 13.0, "mid": 19.0, "high": 25.0, "up_pct": 100}


def test_mid_is_the_median_of_the_latest_60_changes_only():
    # 70 changes: the first 40 are 2.0, the last 30 are 1.0.
    # All-time median is 2.0; latest-60 median (changes 10..69) is 1.5.
    ratios = [2.0] * 40 + [1.0] * 30
    values = [1.0] * 12
    for t, r in enumerate(ratios):
        values.append(values[t] * r)
    assert growth(values, 1) == {"low": 1.0, "mid": 1.5, "high": 2.0, "up_pct": 57}


def test_missing_series_fails():
    cols, rows = full_rows()
    del rows[SERIES["land"]]
    with pytest.raises(PriceIndexError, match="missing"):
        read_series(csv_text(cols, rows))


def test_gap_in_months_fails():
    cols, rows = full_rows(skip=(SERIES["condo"], "2010-06"))
    with pytest.raises(PriceIndexError, match="gap"):
        read_series(csv_text(cols, rows))


def test_fewer_than_100_months_fails():
    cols, rows = full_rows(n=99)
    with pytest.raises(PriceIndexError, match="100"):
        read_series(csv_text(cols, rows))


def test_land_series_may_end_earlier_than_the_others():
    cols, rows = full_rows(n=120)
    rows[SERIES["land"]] = {m: v for m, v in rows[SERIES["land"]].items() if m <= "2016-12"}
    series = read_series(csv_text(cols, rows))
    first, last, values = series[SERIES["land"]]
    assert (first, last, len(values)) == ("2008-03", "2016-12", 106)


@pytest.mark.parametrize("bad", ["NaN", "inf", 0, -5])
def test_a_value_that_is_not_a_positive_number_fails(bad):
    cols, rows = full_rows()
    rows[SERIES["condo"]]["2010-06"] = bad
    with pytest.raises(PriceIndexError, match="positive"):
        read_series(csv_text(cols, rows))


def test_up_pct_is_100_only_when_every_change_was_a_rise():
    values = [100.0 + i for i in range(300)]
    values[-1] = values[-13] - 1  # one fall in 288 changes
    assert growth(values, 1)["up_pct"] == 99


def test_backtest_uses_only_earlier_months():
    assert backtest([100.0] * 120, 1) == (100, 0)
    # Prices fall from month 80: forecasts made from the flat years come out too high.
    inside, over = backtest([100.0] * 80 + [100.0 - i for i in range(1, 41)], 1)
    assert inside < 100 and over > 0
