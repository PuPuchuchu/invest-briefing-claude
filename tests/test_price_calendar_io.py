from datetime import date, datetime, time, timezone

from src.price.calendar import expected_latest_session, midnight_et_after_session
from src.price_providers.calendar_io import load_calendar


def test_reference_calendar_loads_and_matches_nyse_2026():
    cal = load_calendar()
    assert date(2026, 11, 26) in cal.holidays          # Thanksgiving
    assert cal.early_closes[date(2026, 11, 27)] == time(13, 0)
    assert date(2026, 7, 3) in cal.holidays             # Independence Day observed
    assert date(2027, 12, 24) in cal.holidays
    assert "NYSE_HOURS_CALENDARS" in cal.calendar_version
    assert "UNVERIFIED" not in cal.calendar_version                         # 2025 verified 2026-12-10
    now = datetime(2026, 11, 27, 5, 10, tzinfo=timezone.utc)   # Fri 14:10 KST
    assert expected_latest_session(cal, now, midnight_et_after_session) == date(2026, 11, 25)


def test_rejects_bad_rows(tmp_path):
    import pytest
    p = tmp_path / "c.csv"
    p.write_text("date,kind,close_et,source\n2026-01-01,FOO,,x\n", encoding="utf-8")
    with pytest.raises(ValueError):
        load_calendar(p)
    p.write_text("date,kind,close_et,source\n2026-01-01,HOLIDAY,,x\n"
                 "2026-01-01,EARLY_CLOSE,13:00,x\n", encoding="utf-8")
    with pytest.raises(ValueError):
        load_calendar(p)


# 2025 rows = NYSE Group release 2024-11-08 (2025-2027 calendar) + 2024-12-30 Carter closure release.
NYSE_2025_HOLIDAYS = {date(2025, 1, 1), date(2025, 1, 9), date(2025, 1, 20), date(2025, 2, 17), date(2025, 4, 18),
                      date(2025, 5, 26), date(2025, 6, 19), date(2025, 7, 4), date(2025, 9, 1), date(2025, 11, 27),
                      date(2025, 12, 25)}
NYSE_2025_EARLY = {date(2025, 7, 3): time(13, 0), date(2025, 11, 28): time(13, 0), date(2025, 12, 24): time(13, 0)}


def test_2025_rows_equal_the_official_nyse_lists_and_are_covered():
    cal = load_calendar()
    assert {d for d in cal.holidays if d.year == 2025} == NYSE_2025_HOLIDAYS
    assert {d: t for d, t in cal.early_closes.items() if d.year == 2025} == NYSE_2025_EARLY
    assert "NYSE_GROUP_CALENDAR_2024-11-08" in cal.calendar_version
    assert "NYSE_CARTER_CLOSURE_2024-12-30" in cal.calendar_version
    assert cal.coverage_start == date(2025, 1, 1) and cal.coverage_end == date(2028, 12, 31)


def _csv(tmp_path, rows):
    p = tmp_path / "c.csv"
    p.write_text("date,kind,close_et,source\n" + "".join(r + "\n" for r in rows), encoding="utf-8")
    return p


def test_unverified_year_is_loaded_but_outside_coverage(tmp_path):
    cal = load_calendar(_csv(tmp_path, ["2025-01-01,HOLIDAY,,UNVERIFIED_2025", "2026-01-01,HOLIDAY,,NYSE_X"]))
    assert date(2025, 1, 1) in cal.holidays                      # still applied by the engine
    assert cal.coverage_start == date(2026, 1, 1) and cal.coverage_end == date(2026, 12, 31)
    assert not cal.covers(date(2025, 12, 31)) and cal.covers(date(2026, 1, 2))
    # one unverified row taints its whole year; an empty source counts as unverified
    cal = load_calendar(_csv(tmp_path, ["2026-01-01,HOLIDAY,,NYSE_X", "2026-01-19,HOLIDAY,,unverified-guess",
                                        "2027-01-01,HOLIDAY,,"]))
    assert cal.coverage_start is None and not cal.covers(date(2026, 6, 1))


def test_verified_years_must_be_contiguous(tmp_path):
    import pytest
    with pytest.raises(ValueError, match="CALENDAR_VERIFIED_YEAR_GAP"):
        load_calendar(_csv(tmp_path, ["2025-01-01,HOLIDAY,,NYSE_X", "2026-01-01,HOLIDAY,,UNVERIFIED_2026",
                                      "2027-01-01,HOLIDAY,,NYSE_X"]))
