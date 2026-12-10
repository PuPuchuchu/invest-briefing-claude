from datetime import date, datetime, time, timezone

from src.price.calendar import expected_latest_session, midnight_et_after_session
from src.price_providers.calendar_io import DEFAULT_CALENDAR_CSV, VERIFIED_CALENDAR_SOURCES, load_calendar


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


# 2026-2028 rows = NYSE Group release 2025-12-23 ("2026, 2027 and 2028 Holiday and Early Closings Calendar").
# 2028-01-01 falls on a Saturday: no New Year's Day holiday is observed (release footnote).
NYSE_2026_2028_HOLIDAYS = {
    date(2026, 1, 1), date(2026, 1, 19), date(2026, 2, 16), date(2026, 4, 3), date(2026, 5, 25), date(2026, 6, 19),
    date(2026, 7, 3), date(2026, 9, 7), date(2026, 11, 26), date(2026, 12, 25),
    date(2027, 1, 1), date(2027, 1, 18), date(2027, 2, 15), date(2027, 3, 26), date(2027, 5, 31), date(2027, 6, 18),
    date(2027, 7, 5), date(2027, 9, 6), date(2027, 11, 25), date(2027, 12, 24),
    date(2028, 1, 17), date(2028, 2, 21), date(2028, 4, 14), date(2028, 5, 29), date(2028, 6, 19), date(2028, 7, 4),
    date(2028, 9, 4), date(2028, 11, 23), date(2028, 12, 25)}
NYSE_2026_2028_EARLY = {date(2026, 11, 27): time(13, 0), date(2026, 12, 24): time(13, 0),
                        date(2027, 11, 26): time(13, 0),
                        date(2028, 7, 3): time(13, 0), date(2028, 11, 24): time(13, 0)}


def test_2026_2028_rows_equal_the_official_nyse_lists():
    cal = load_calendar()
    assert {d for d in cal.holidays if 2026 <= d.year <= 2028} == NYSE_2026_2028_HOLIDAYS      # missing and extra
    assert {d: t for d, t in cal.early_closes.items() if 2026 <= d.year <= 2028} == NYSE_2026_2028_EARLY
    assert {d.year for d in cal.holidays} | {d.year for d in cal.early_closes} == {2025, 2026, 2027, 2028}


def test_allowlist_is_exactly_the_reviewed_sources():
    # a new source must be added here and in calendar_io together (after checking it against NYSE)
    assert VERIFIED_CALENDAR_SOURCES == frozenset({"NYSE_GROUP_CALENDAR_2024-11-08", "NYSE_CARTER_CLOSURE_2024-12-30",
                                                   "NYSE_HOURS_CALENDARS_2026-11-27"})
    rows = (DEFAULT_CALENDAR_CSV.read_text(encoding="utf-8").splitlines())[1:]
    assert {r.split(",")[3] for r in rows} == VERIFIED_CALENDAR_SOURCES


def _csv(tmp_path, rows):
    p = tmp_path / "c.csv"
    p.write_text("date,kind,close_et,source\n" + "".join(r + "\n" for r in rows), encoding="utf-8")
    return p


G, C, H = "NYSE_GROUP_CALENDAR_2024-11-08", "NYSE_CARTER_CLOSURE_2024-12-30", "NYSE_HOURS_CALENDARS_2026-11-27"


def test_unverified_year_is_loaded_but_outside_coverage(tmp_path):
    cal = load_calendar(_csv(tmp_path, ["2025-01-01,HOLIDAY,,UNVERIFIED_2025", f"2026-01-01,HOLIDAY,,{H}"]))
    assert date(2025, 1, 1) in cal.holidays                      # still applied by the engine
    assert cal.coverage_start == date(2026, 1, 1) and cal.coverage_end == date(2026, 12, 31)
    assert not cal.covers(date(2025, 12, 31)) and cal.covers(date(2026, 1, 2))


def test_only_exact_allowlisted_sources_verify_a_year(tmp_path):
    bad_sources = {
        "unknown non-empty": "NYSE_SOMETHING_ELSE",
        "lower-case unverified": "unverified_2026",
        "mixed-case unverified": "Unverified_2026",
        "empty": "",
        "allowlisted + trailing space": H + " ",
        "allowlisted, other case": H.lower(),
    }
    for label, src in bad_sources.items():
        cal = load_calendar(_csv(tmp_path, [f"2025-01-01,HOLIDAY,,{G}", f"2026-01-01,HOLIDAY,,{src}"]))
        assert date(2026, 1, 1) in cal.holidays, label                         # row still loaded
        assert (cal.coverage_start, cal.coverage_end) == (date(2025, 1, 1), date(2025, 12, 31)), label
        assert not cal.covers(date(2026, 6, 1)), label
    # a short row (no source field at all) is unverified too
    cal = load_calendar(_csv(tmp_path, [f"2025-01-01,HOLIDAY,,{G}", "2026-01-01,HOLIDAY,"]))
    assert cal.coverage_end == date(2025, 12, 31)


def test_one_unverified_row_taints_its_year(tmp_path):
    cal = load_calendar(_csv(tmp_path, [f"2025-01-01,HOLIDAY,,{G}", f"2025-01-09,HOLIDAY,,{C}",
                                        f"2026-01-01,HOLIDAY,,{H}", "2026-01-19,HOLIDAY,,UNVERIFIED_GUESS",
                                        f"2026-02-16,HOLIDAY,,{H}"]))
    assert (cal.coverage_start, cal.coverage_end) == (date(2025, 1, 1), date(2025, 12, 31))
    assert {date(2026, 1, 1), date(2026, 1, 19), date(2026, 2, 16)} <= cal.holidays


def test_no_verified_year_means_unknown_coverage(tmp_path):
    cal = load_calendar(_csv(tmp_path, ["2026-01-01,HOLIDAY,,UNVERIFIED_2026", "2027-01-01,HOLIDAY,,"]))
    assert cal.coverage_start is None and cal.coverage_end is None
    assert not cal.covers(date(2026, 6, 1))


def test_verified_years_must_be_contiguous(tmp_path):
    import pytest
    with pytest.raises(ValueError, match="CALENDAR_VERIFIED_YEAR_GAP"):
        load_calendar(_csv(tmp_path, [f"2025-01-01,HOLIDAY,,{G}", "2026-01-01,HOLIDAY,,UNVERIFIED_2026",
                                      f"2027-01-01,HOLIDAY,,{H}"]))
