"""
Load the injected US trading calendar from data/reference/us_market_calendar.csv.

Columns: date (YYYY-MM-DD), kind (HOLIDAY | EARLY_CLOSE), close_et (HH:MM
for EARLY_CLOSE), source. 2026-2028 rows come from the NYSE "Holidays &
Trading Hours" page (read 2026-11-27). 2025 rows were checked (2026-12-10)
against NYSE Group's press release of 2024-11-08 ("2025, 2026 and 2027
Holiday and Early Closings Calendar": 10 holidays, early closes 07-03,
11-28, 12-24 at 13:00 ET) and, for 2025-01-09, the 2024-12-30 release
closing all NYSE Group equity markets for the National Day of Mourning.
A wrong or missing holiday makes the engine fail closed (STALE / missing
week bar), never silently wrong.

2026-2028 rows also equal NYSE Group's 2025-12-23 release ("2026, 2027 and
2028 Holiday and Early Closings Calendar"; checked 2026-12-10).

Coverage (TradingCalendar.coverage_start/end, used by the Massive trade-date
normalization) spans only VERIFIED years: a year is verified only when the
source of every one of its rows is exactly one of VERIFIED_CALENDAR_SOURCES.
Any other source (unknown, empty, any spelling of UNVERIFIED, extra
whitespace) leaves the year loaded (its holidays still apply) but outside
coverage, so a trade date in it fails closed. Adding a source = update the
allowlist and its test together.
"""

from __future__ import annotations

import csv
from datetime import date, time
from pathlib import Path

from src.price.calendar import TradingCalendar

# Exact source strings whose rows were checked against an official NYSE
# publication (see the module docstring). Nothing else counts as verified.
VERIFIED_CALENDAR_SOURCES = frozenset({
    "NYSE_GROUP_CALENDAR_2024-11-08",      # 2025-2027 calendar release (2025 rows)
    "NYSE_CARTER_CLOSURE_2024-12-30",      # 2025-01-09 closure release
    "NYSE_HOURS_CALENDARS_2026-11-27",     # 2026-2028 rows (= 2025-12-23 release)
})

DEFAULT_CALENDAR_CSV = Path(__file__).resolve().parents[2] / "data" / "reference" \
    / "us_market_calendar.csv"


def load_calendar(path: Path = DEFAULT_CALENDAR_CSV) -> TradingCalendar:
    holidays: set[date] = set()
    early: dict[date, time] = {}
    sources: set[str] = set()
    years: set[int] = set()
    unverified_years: set[int] = set()
    with path.open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            d = date.fromisoformat(row["date"])
            years.add(d.year)
            kind = row["kind"].strip()
            if kind == "HOLIDAY":
                holidays.add(d)
            elif kind == "EARLY_CLOSE":
                hh, mm = row["close_et"].split(":")
                early[d] = time(int(hh), int(mm))
            else:
                raise ValueError("UNKNOWN_CALENDAR_KIND")
            if row["source"] not in VERIFIED_CALENDAR_SOURCES:      # exact match only
                unverified_years.add(d.year)
            sources.add((row["source"] or "").strip())
    if holidays & set(early):
        raise ValueError("DATE_BOTH_HOLIDAY_AND_EARLY_CLOSE")
    version = "us_market_calendar:" + ",".join(sorted(sources))
    # Coverage = every full calendar year that has at least one row (each
    # listed year carries its complete holiday list) and only allowlisted sources;
    # the verified years must be contiguous. None verified = unknown.
    if years and years != set(range(min(years), max(years) + 1)):
        raise ValueError("CALENDAR_YEAR_GAP")
    verified = years - unverified_years
    if verified and verified != set(range(min(verified), max(verified) + 1)):
        raise ValueError("CALENDAR_VERIFIED_YEAR_GAP")
    cov_start = date(min(verified), 1, 1) if verified else None
    cov_end = date(max(verified), 12, 31) if verified else None
    return TradingCalendar(holidays=frozenset(holidays), early_closes=early,
                           calendar_version=version, coverage_start=cov_start,
                           coverage_end=cov_end)
