from datetime import date, timedelta

import pytest

from src.gateb.signals import (IdentityListError, RecordEntry, build_signals,
                               parse_identities)

CODE = "1e3d99892a496192f2f834521b92bf0c4a3e2e49"
PROMPT = "4f19fd83b1d5c486a4027bd0b29eff229ca8b2f02d34e6243f6b833639eeaa0a"
IDENT = {"code_sha": CODE, "prompt_sha256": PROMPT, "prompt_version": "daily_v2.9.1",
         "state_schema_version": "investment_state_v1.1", "thresholds_version": "p5_thresholds_v2"}
ROW = dict(IDENT, approved_from="2026-12-15", approved_to="")


def _weekdays(start, n):
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


DAYS = _weekdays(date(2026, 12, 14), 40)
DAY1 = date(2026, 12, 15)


def _record(ev, session, levels, identity=IDENT):
    """levels: {ticker: (buy_level_or_None, sell_level_or_None)}"""
    states = []
    for t, (b, s) in levels.items():
        evaluated = b is not None or s is not None
        states.append({
            "ticker": t, "status": "EVALUATED" if evaluated else "UNDETERMINED",
            "as_of": {"price_session": session.isoformat()},
            "buy": {"level": b, "level_is_lower_bound": False, "adjustments": []},
            "sell": {"level": s, "level_is_lower_bound": False, "adjustments": []},
        })
    return {"schema_version": "daily_state_record_v1", "evaluation_date": ev.isoformat(),
            "identity": dict(identity), "run_id": f"shadow_{ev.isoformat()}", "states": states}


def _entry(i, ev, session, levels, touch=1, identity=IDENT, path=None):
    path = path or f"records/{ev:%Y}/{ev:%m}/{ev.isoformat()}.json"
    return RecordEntry(path, i, touch, f"c{i:039d}", _record(ev, session, levels, identity))


def _ids():
    return parse_identities([ROW])


def _seq(levels_by_day):
    """One record per consecutive trading day; evaluation date = session + 1 day."""
    entries = []
    for i, lv in enumerate(levels_by_day):
        sess = DAYS[i]
        entries.append(_entry(i, sess + timedelta(days=1), sess, lv))
    return entries


def test_preregistered_example_sequence():
    seq = [None, 2, 2, 3, 1, 2]
    entries = _seq([{"AAPL": (b, 0)} for b in seq])
    out = build_signals(entries, _ids(), DAYS, DAY1)
    buy = [s for s in out.signals if s.direction == "BUY"]
    assert [(s.current_level, s.signal_kind) for s in buy] == [
        (2, "RECOVERY"), (3, "CHANGE"), (1, "CHANGE"), (2, "CHANGE")]
    assert [s.comparison_group for s in buy] == ["GE2", "GE2", "L1", "GE2"]
    sell = [s for s in out.signals if s.direction == "SELL"]
    assert [(s.current_level, s.signal_kind, s.previous_level) for s in sell] == [(0, "START", "NONE")]


def test_gap_and_post_gap():
    entries = [_entry(0, DAYS[0] + timedelta(days=1), DAYS[0], {"AAPL": (0, 0)}),
               _entry(1, DAYS[3] + timedelta(days=1), DAYS[3], {"AAPL": (2, 0)})]
    out = build_signals(entries, _ids(), DAYS, DAY1)
    s = [x for x in out.signals if x.direction == "BUY"][-1]
    assert (s.signal_kind, s.gap_trading_days, s.previous_level) == ("POST_GAP", 2, 0)


def test_recovery_beats_post_gap():
    entries = [_entry(0, DAYS[0] + timedelta(days=1), DAYS[0], {"AAPL": (None, 0)}),
               _entry(1, DAYS[3] + timedelta(days=1), DAYS[3], {"AAPL": (2, 0)})]
    out = build_signals(entries, _ids(), DAYS, DAY1)
    s = [x for x in out.signals if x.direction == "BUY"][0]
    assert (s.signal_kind, s.gap_trading_days) == ("RECOVERY", 2)


def test_duplicate_session_uses_first_in_first_parent_order():
    sess = DAYS[2]
    first = _entry(5, date(2026, 12, 19), sess, {"AAPL": (2, 0)})
    second = _entry(6, date(2026, 12, 22), sess, {"AAPL": (0, 0)})
    out = build_signals([second, first], _ids(), DAYS, DAY1)
    assert out.rejected == {"DUPLICATE_SESSION": 1}
    assert [s.current_level for s in out.signals if s.direction == "BUY"] == [2]


def test_rejections():
    good = _entry(0, DAYS[1] + timedelta(days=1), DAYS[1], {"AAPL": (2, 0)})
    modified = _entry(1, DAYS[2] + timedelta(days=1), DAYS[2], {"AAPL": (0, 0)}, touch=2)
    before = _entry(2, date(2026, 12, 14), DAYS[0], {"AAPL": (0, 0)})
    bad_id = _entry(3, DAYS[4] + timedelta(days=1), DAYS[4], {"AAPL": (0, 0)},
                    identity=dict(IDENT, code_sha=CODE[:-1] + "0"))
    bad_path = _entry(4, DAYS[5] + timedelta(days=1), DAYS[5], {"AAPL": (0, 0)},
                      path="records/2026/12/2099-01-01.json")
    out = build_signals([good, modified, before, bad_id, bad_path], _ids(), DAYS, DAY1)
    assert out.rejected == {"RECORD_MODIFIED": 1, "BEFORE_DAY1": 1,
                            "IDENTITY_NOT_APPROVED": 1, "PATH_DATE_MISMATCH": 1}
    assert len(out.used_sessions) == 1


def test_identity_period_boundaries():
    ids = parse_identities([dict(ROW, approved_from="2026-12-16", approved_to="2026-12-18")])
    entries = [_entry(i, ev, DAYS[i], {"AAPL": (0, 0)})
               for i, ev in enumerate([date(2026, 12, 15), date(2026, 12, 16),
                                       date(2026, 12, 17), date(2026, 12, 18)])]
    out = build_signals(entries, ids, DAYS, DAY1)
    assert out.rejected == {"IDENTITY_OUT_OF_PERIOD": 2}
    assert len(out.used_sessions) == 2


@pytest.mark.parametrize("bad", [
    dict(ROW, code_sha=CODE[:12]),
    dict(ROW, code_sha=CODE.upper()),
    dict(ROW, prompt_sha256=PROMPT[:-2]),
    dict(ROW, prompt_version=""),
    dict(ROW, approved_from="2026-12-15", approved_to="2026-12-15"),
])
def test_identity_list_rejects_bad_rows(bad):
    with pytest.raises(IdentityListError):
        parse_identities([bad])


def test_identity_list_rejects_overlap():
    with pytest.raises(IdentityListError):
        parse_identities([dict(ROW, approved_to="2027-01-10"),
                          dict(ROW, prompt_version="daily_v3", approved_from="2027-01-05")])
