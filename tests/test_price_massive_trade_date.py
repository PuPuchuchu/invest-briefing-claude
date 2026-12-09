"""Massive 23/5 trade-date normalization (design: post-PR43 next steps, track P).

Expected dates are hand-written constants; the input timestamps are built
from explicit America/New_York wall-clock times, never from the function
under test."""
import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal as D

import pytest

from src.price.calendar import NY_TZ, TradingCalendar
from src.price.provider import ProviderError
from src.price.schema import Basis
from src.price_providers import massive as m
from src.price_providers.calendar_io import load_calendar

CAL = load_calendar()
OLD, NEW = "OLD_MIDNIGHT", "NEW_2100_PRIOR"
MR = "MALFORMED_RESPONSE:"


def et(y, mo, d, hh=0, mi=0, ss=0, milli=0):
    """UTC Unix ms of an America/New_York wall-clock time."""
    return int(datetime(y, mo, d, hh, mi, ss, tzinfo=NY_TZ).timestamp()) * 1000 + milli


def ntd(t):
    return m.massive_trade_date(t, calendar=CAL)


# ------------------------------------------------------------ constants / calendar
def test_constants_and_calendar_coverage():
    assert m.MASSIVE_2100_CUTOVER == date(2026, 12, 7)
    assert m.DATE_RULES == (OLD, NEW)
    assert CAL.coverage_start == date(2025, 1, 1) and CAL.coverage_end == date(2028, 12, 31)
    assert CAL.covers(date(2026, 12, 8)) and not CAL.covers(date(2029, 1, 2))
    assert not TradingCalendar(holidays=frozenset()).covers(date(2026, 12, 8))   # unknown range


def test_calendar_year_gap_is_rejected(tmp_path):
    p = tmp_path / "cal.csv"
    p.write_text("date,kind,close_et,source\n2026-01-01,HOLIDAY,,X\n2028-01-01,HOLIDAY,,X\n",
                 encoding="utf-8")
    with pytest.raises(ValueError, match="CALENDAR_YEAR_GAP"):
        load_calendar(p)


# ------------------------------------------------------------ accepted shapes
@pytest.mark.parametrize("t,expected", [
    (et(2026, 12, 4), (date(2026, 12, 4), OLD)),               # last old-rule Friday
    (et(2026, 12, 6, 21), (date(2026, 12, 7), NEW)),           # first new-rule bar (Sun evening -> Mon)
    (et(2026, 12, 7, 21), (date(2026, 12, 8), NEW)),
    (et(2026, 12, 27, 21), (date(2026, 12, 28), NEW)),         # Sunday evening after the 12-25 holiday
    (et(2027, 3, 14, 21), (date(2027, 3, 15), NEW)),           # DST starts 2027-03-14 (EDT evening)
    (et(2027, 6, 15, 21), (date(2027, 6, 16), NEW)),           # EDT weekday
    (et(2027, 11, 7, 21), (date(2027, 11, 8), NEW)),           # DST ends 2027-11-07 (EST evening)
    (et(2027, 1, 12, 21), (date(2027, 1, 13), NEW)),           # EST weekday
])
def test_accepted_shapes(t, expected):
    assert ntd(t) == expected


def test_dst_offsets_are_really_different():
    # the same 21:00 wall clock maps to different UTC hours in EDT vs EST
    edt = datetime.fromtimestamp(et(2027, 6, 15, 21) // 1000, tz=timezone.utc)
    est = datetime.fromtimestamp(et(2027, 1, 12, 21) // 1000, tz=timezone.utc)
    assert (edt.hour, est.hour) == (1, 2)


def test_integral_decimal_timestamp_accepted():
    assert ntd(D(et(2026, 12, 7, 21))) == (date(2026, 12, 8), NEW)


# ------------------------------------------------------------ fail-closed
@pytest.mark.parametrize("t", [
    et(2026, 12, 7, 20), et(2026, 12, 7, 21, 0, 0, 1), et(2026, 12, 7, 21, 1),
    et(2026, 12, 7, 12), et(2026, 12, 4, 0, 0, 0, 1), et(2026, 12, 3, 23, 59, 59, 999),
    et(2026, 12, 7, 21, 0, 1),
])
def test_off_rule_times(t):
    with pytest.raises(ProviderError) as e:
        ntd(t)
    assert e.value.reason == MR + "TRADE_DATE_OFF_RULE"


@pytest.mark.parametrize("t", [
    et(2026, 12, 1, 21),       # new shape before the cutover
    et(2026, 12, 5, 21),       # -> 12-06 (< cutover)
    et(2026, 12, 8),           # old shape after the cutover
    et(2026, 12, 7),           # old shape on the cutover day
])
def test_rule_boundary(t):
    with pytest.raises(ProviderError) as e:
        ntd(t)
    assert e.value.reason == MR + "TRADE_DATE_RULE_BOUNDARY"


@pytest.mark.parametrize("t", [
    et(2026, 12, 11, 21),      # Fri evening -> Sat
    et(2026, 12, 24, 21),      # -> 2026-12-25 holiday
    et(2026, 12, 6),           # old shape, Sunday
    et(2026, 11, 26),          # old shape, Thanksgiving
])
def test_non_trading_day(t):
    with pytest.raises(ProviderError) as e:
        ntd(t)
    assert e.value.reason == MR + "TRADE_DATE_NON_TRADING_DAY"


@pytest.mark.parametrize("t", [et(2029, 1, 1, 21), et(2024, 12, 31)])
def test_calendar_range(t):
    with pytest.raises(ProviderError) as e:
        ntd(t)
    assert e.value.reason == MR + "TRADE_DATE_CALENDAR_RANGE"


def test_unknown_calendar_range_fails_closed():
    cal = TradingCalendar(holidays=frozenset())
    with pytest.raises(ProviderError) as e:
        m.massive_trade_date(et(2026, 12, 7, 21), calendar=cal)
    assert e.value.reason == MR + "TRADE_DATE_CALENDAR_RANGE"


@pytest.mark.parametrize("t,code", [
    (None, "TIMESTAMP_MISSING"), ("1765000000000", "TIMESTAMP_TYPE"), (True, "TIMESTAMP_TYPE"),
    (1.765e12, "TIMESTAMP_TYPE"), (D("NaN"), "TIMESTAMP_VALUE"), (D("1765000000000.5"), "TIMESTAMP_VALUE"),
    (0, "TIMESTAMP_VALUE"), (-5, "TIMESTAMP_VALUE"), (10 ** 30, "TIMESTAMP_VALUE"),
])
def test_timestamp_input_strict(t, code):
    with pytest.raises(ProviderError) as e:
        ntd(t)
    assert e.value.reason == MR + code


def test_failure_reason_parser():
    assert m.trade_date_failure_reason(MR + "TRADE_DATE_OFF_RULE") == "TRADE_DATE_OFF_RULE"
    assert m.trade_date_failure_reason(MR + "CLOSE_TYPE") is None
    assert m.trade_date_failure_reason("TRADE_DATE_OFF_RULE") is None
    assert m.trade_date_failure_reason(None) is None


# ------------------------------------------------------------ adapter integration
def _sessions(a, b):
    d = a
    while d <= b:
        if d.weekday() < 5 and d not in CAL.holidays:
            yield d
        d += timedelta(days=1)


def _t(d):
    """Provider-side convention: midnight ET before the cutover, 21:00 ET of the previous evening after."""
    if d < date(2026, 12, 7):
        return et(d.year, d.month, d.day)
    p = d - timedelta(days=1)
    return et(p.year, p.month, p.day, 21)


def _provider(rows, **kw):
    body = json.dumps({"status": "OK", "resultsCount": len(rows), "results": rows}).encode()
    return m.MassivePriceProvider(as_of=date(2026, 12, 8), calendar=CAL,
                                  transport=lambda u, h: (200, body), sleep=lambda s: None, **kw)


def _row(t):
    return {"t": t, "o": 10, "h": 10, "l": 10, "c": 10, "v": 1}


START, END = date(2025, 10, 4), date(2026, 12, 8)


def test_mixed_430_day_series():
    want = list(_sessions(START, END))
    p = _provider([_row(_t(d)) for d in want])
    r = p.get_daily_bars("AAPL", START, END, Basis.RAW)
    got = [b.date for b in r.bars]
    assert got == want
    assert all(a < b for a, b in zip(got, got[1:]))                 # ascending, no duplicates
    assert all(d.weekday() < 5 for d in got)                         # no Sunday (old bug) dates
    assert got[-1] == date(2026, 12, 8) and r.actual_end == date(2026, 12, 8)
    assert date(2026, 12, 6) not in got and date(2026, 12, 7) in got
    assert p.date_rule_counts == {OLD: len(want) - 2, NEW: 2}
    assert p.max_actual_start == want[0]


def test_one_off_rule_bar_fails_whole_ticker_and_counts_nothing():
    want = list(_sessions(START, END))
    rows = [_row(_t(d)) for d in want]
    rows[-1]["t"] = et(2026, 12, 7, 20)
    p = _provider(rows)
    with pytest.raises(ProviderError) as e:
        p.get_daily_bars("AAPL", START, END, Basis.RAW)
    assert e.value.reason == MR + "TRADE_DATE_OFF_RULE"
    assert p.date_rule_counts == {OLD: 0, NEW: 0} and p.max_actual_start is None


def test_bad_bar_outside_window_still_fails():
    rows = [_row(_t(d)) for d in _sessions(date(2026, 12, 1), END)]
    rows.insert(0, _row(et(2026, 11, 20, 20)))                       # before START, off rule
    p = _provider(rows)
    with pytest.raises(ProviderError) as e:
        p.get_daily_bars("AAPL", date(2026, 12, 1), END, Basis.RAW)
    assert e.value.reason == MR + "TRADE_DATE_OFF_RULE"


def test_window_filter_uses_trade_date():
    # the 12-09 bar (t = 12-08 21:00 ET) is outside a window ending 12-08 and is dropped
    rows = [_row(_t(d)) for d in _sessions(date(2026, 12, 7), date(2026, 12, 9))]
    p = _provider(rows)
    r = p.get_daily_bars("AAPL", date(2026, 12, 7), END, Basis.RAW)
    assert [b.date for b in r.bars] == [date(2026, 12, 7), date(2026, 12, 8)]
    assert p.date_rule_counts == {OLD: 0, NEW: 2}


def test_counts_accumulate_across_responses():
    rows = [_row(_t(d)) for d in _sessions(date(2026, 12, 3), END)]
    p = _provider(rows)
    p.get_daily_bars("AAPL", date(2026, 12, 3), END, Basis.RAW)
    p.get_daily_bars("AAPL", date(2026, 12, 3), END, Basis.SPLIT_ADJUSTED)
    assert p.date_rule_counts == {OLD: 4, NEW: 4}


def test_calendar_is_a_required_constructor_argument():
    with pytest.raises(TypeError):
        m.MassivePriceProvider(as_of=date(2026, 12, 8))
    with pytest.raises(TypeError):
        m.MassivePriceProvider(as_of=date(2026, 12, 8), calendar=None)
