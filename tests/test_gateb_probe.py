"""G4-1: dividend reader, amount rule and data probe (engine design v1.2 §4.2, §8, §9).
No network: every response comes from a fake transport."""
import ast
import io
import json
import re
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal as D
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from scripts import run_gateb_probe as cli
from src.gateb import probe
from src.gateb.redact import SafeLog
from src.price.calendar import NY_TZ
from src.price.provider import ProviderError
from src.price.schema import ActionType, SplitEvent
from src.price_providers import massive_dividends as md
from src.price_providers.calendar_io import load_calendar

ROOT = Path(__file__).resolve().parents[1]
CAL = load_calendar()
AS_OF = date(2026, 12, 24)
NOW = datetime(2026, 12, 26, 1, 0, tzinfo=timezone.utc)
START, END = date(2025, 1, 1), AS_OF
PRICE, CASH = 987.6543, 0.4321              # leak markers


def ms(d):
    """`t` of a daily bar under the provider's date rule before / after 2026-12-07."""
    at = (datetime.combine(d, time(0), tzinfo=NY_TZ) if d < date(2026, 12, 7)
          else datetime.combine(d - timedelta(days=1), time(21), tzinfo=NY_TZ))
    return int(at.timestamp() * 1000)


def row(ticker="AAPL", ex="2026-11-10", rid=None, **kw):
    r = {"id": rid or f"{ticker}-{ex}", "ticker": ticker, "ex_dividend_date": ex, "currency": "USD",
         "distribution_type": "recurring", "cash_amount": CASH, "split_adjusted_cash_amount": CASH}
    r.update(kw)
    return {k: v for k, v in r.items() if v != "DROP"}


class Market:
    """Fake api.massive.com. `override(url)` may return (status, payload) for one request."""

    def __init__(self, override=None, splits=(), rows=None, first_bar=None, drop=()):
        self.calls, self.override, self.splits = [], override, list(splits)
        self.rows, self.first_bar, self.drop = rows or {}, first_bar, set(drop)

    def __call__(self, url, headers):
        self.calls.append(url)
        got = self.override(url) if self.override else None
        status, payload = got if got else (200, self.answer(url))
        return status, payload if isinstance(payload, bytes) else json.dumps(payload).encode()

    def answer(self, url):
        u, q = urlparse(url), parse_qs(urlparse(url).query)
        if u.path == "/stocks/v1/splits":
            return {"status": "OK", "results": self.splits}
        if u.path == "/stocks/v1/dividends":
            t = q["ticker"][0]
            default = [row(t)] if t in probe.KNOWN_PAYERS else []
            return {"status": "OK", "results": self.rows.get(t, default)}
        a, b = (date.fromisoformat(x) for x in u.path.split("/")[-2:])
        limit = self.first_bar or date(2024, 12, 27)
        days = [a + timedelta(days=i) for i in range((b - a).days + 1)]
        days = [d for d in days if CAL.is_trading_day(d) and d >= limit and d not in self.drop]
        return {"status": "OK", "resultsCount": len(days), "results": [
            {"t": ms(d), "o": PRICE, "h": PRICE, "l": PRICE, "c": PRICE, "v": 5} for d in days]}


def provider(market):
    return md.MassiveDividendProvider(as_of=AS_OF, calendar=CAL, transport=market,
                                      sleep=lambda s: None, monotonic=lambda: 0.0)


def reply(rows, status="OK", **top):
    return Market(lambda u: (200, {"status": status, "results": rows, **top}))


def split(ex, a=1, b=10, ticker="AAPL"):
    return SplitEvent(ticker, date.fromisoformat(ex), D(a), D(b), ActionType.FORWARD_SPLIT)


def split_row(ex, a=1, b=10, ticker="AAPL"):
    return {"ticker": ticker, "execution_date": ex, "split_from": a, "split_to": b,
            "adjustment_type": "forward_split"}


# --------------------------------------------------------------------- reader

def test_request_and_parsed_rows():
    m = reply([row(ex="2026-11-10"), row(ex="2026-02-09", distribution_type="special")])
    r = provider(m).get_dividends("AAPL", START, END)
    q = parse_qs(urlparse(m.calls[0]).query)
    assert urlparse(m.calls[0]).path == "/stocks/v1/dividends"
    assert q == {"ticker": ["AAPL"], "ex_dividend_date.gte": ["2025-01-01"],
                 "ex_dividend_date.lte": ["2026-12-24"], "sort": ["ex_dividend_date.asc"],
                 "limit": ["5000"]}
    assert [d.ex_date for d in r.rows] == [date(2026, 2, 9), date(2026, 11, 10)]
    assert r.rows[0].cash_amount == D("0.4321") and set(r.missing.values()) == {0}


def test_pages_are_followed_and_joined():
    base = "https://api.massive.com/stocks/v1/dividends?cursor=2"
    m = Market(lambda u: (200, {"status": "OK", "results": [row(ex="2026-11-10")]}) if "cursor" in u
               else (200, {"status": "OK", "results": [row(ex="2026-08-10")], "next_url": base}))
    assert len(provider(m).get_dividends("AAPL", START, END).rows) == 2


def test_too_many_pages_is_a_failure_not_a_partial_result():
    n = iter(range(10 ** 6))
    m = Market(lambda u: (200, {"status": "OK", "results": [row(rid=str(next(n)))],
                                "next_url": "https://api.massive.com/stocks/v1/dividends?c=1"}))
    with pytest.raises(ProviderError, match="TOO_MANY_PAGES"):
        provider(m).get_dividends("AAPL", START, END)


def test_zero_rows_is_valid_and_differs_from_failure():
    assert provider(reply([])).get_dividends("NFLX", START, END).rows == ()
    for status, payload in ((500, b""), (404, b""), (403, b""), (429, b""), (302, b""),
                            (200, b"not json"), (200, {"status": "OK"}), (200, {"status": "OK", "resultsCount": 0}),
                            (200, {"status": "ERROR", "results": []})):
        with pytest.raises(ProviderError):
            provider(Market(lambda u: (status, payload))).get_dividends("NFLX", START, END)


@pytest.mark.parametrize("rows,code", [
    ([row(ticker="MSFT")], "DIVIDEND_TICKER"),
    ([row(ex="2024-12-31")], "DIVIDEND_RANGE"),
    ([row(ex="2026-12-25")], "DIVIDEND_RANGE"),
    ([row(ex="20261110")], "DIVIDEND_EX_DATE"),
    ([row(ex="2026-02-30")], "DIVIDEND_EX_DATE"),
    ([row(ex_dividend_date="DROP")], "DIVIDEND_EX_DATE"),
    ([row(rid="x"), row(ex="2026-08-10", rid="x")], "DIVIDEND_DUPLICATE"),
    ([row(id="DROP")], "DIVIDEND_ID"),
    ([row(id=7)], "DIVIDEND_ID"),
    ([row(distribution_type="bonus")], "DIVIDEND_TYPE"),
    ([row(distribution_type="DROP")], "DIVIDEND_TYPE"),
    ([row(currency=1)], "DIVIDEND_CURRENCY"),
    ([row(cash_amount=-0.1)], "DIVIDEND_AMOUNT"),
    ([row(cash_amount="0.4321")], "DIVIDEND_AMOUNT_TYPE"),
    ([row(cash_amount=True)], "DIVIDEND_AMOUNT_TYPE"),
])
def test_bad_rows_fail_the_whole_ticker(rows, code):
    with pytest.raises(ProviderError) as e:
        provider(reply(rows)).get_dividends("AAPL", START, END)
    assert e.value.reason == "MALFORMED_RESPONSE:" + code
    assert str(CASH) not in str(e.value)


def test_foreign_next_url_is_refused():
    m = reply([row()], next_url="https://example.com/x")
    with pytest.raises(ProviderError, match="NEXT_URL_HOST"):
        provider(m).get_dividends("AAPL", START, END)
    assert len(m.calls) == 1


@pytest.mark.parametrize("text,digits", [
    ("0.1", 1), ("0.1000", 4), ("0.10000000000000001", 17), ("1e-05", 5), ("1", 0)])
def test_amounts_keep_the_decimals_that_were_sent(text, digits):
    """JSON text -> Decimal without a float in between, up to what check_split() gets."""
    body = json.dumps({"status": "OK", "results": [row(split_adjusted_cash_amount="@")]})
    m = Market(lambda u: (200, body.replace('"@"', text).encode()))
    got = provider(m).get_dividends("AAPL", START, END).rows[0].split_adjusted
    assert type(got) is D and str(got) == str(D(text)) and -got.as_tuple().exponent == digits


@pytest.mark.parametrize("bad", ["NaN", "Infinity", "-0.1", "true", '"0.1"', "[]"])
def test_only_finite_json_numbers_become_amounts(bad):
    body = json.dumps({"status": "OK", "results": [row(split_adjusted_cash_amount="@")]})
    with pytest.raises(ProviderError, match="DIVIDEND_AMOUNT"):
        provider(Market(lambda u: (200, body.replace('"@"', bad).encode()))).get_dividends("AAPL", START, END)


def test_a_float_is_refused():
    with pytest.raises(ProviderError, match="DIVIDEND_AMOUNT_TYPE"):
        md._amount(0.1)


def test_amounts_are_not_in_reprs():
    r = provider(reply([row()])).get_dividends("AAPL", START, END)
    assert str(CASH) not in repr(r) + repr(r.rows[0])


# ----------------------------------------------------------------- amount rule

def div(cash=CASH, adj=CASH, ex="2026-06-10", cur="USD", kind="recurring"):
    f = lambda x: None if x is None else D(str(x))      # noqa: E731
    return md.CashDividend("AAPL", date.fromisoformat(ex), kind, cur, f(cash), f(adj))


BEFORE, SAME, AFTER = "2026-06-01", "2026-06-10", "2026-07-01"


@pytest.mark.parametrize("d,splits,code,value", [
    (div(), [], md.RESOLVED, "0.4321"),
    (div(), None, md.RESOLVED, "0.4321"),                              # equal: basis is certain
    (div(1.0, 0.1), [split(AFTER)], md.RESOLVED, "0.1"),
    (div(1.0, 0.1), [], md.AMOUNT_CONFLICT, None),
    (div(1.0, 0.1), [split(BEFORE)], md.AMOUNT_CONFLICT, None),
    (div(1.0, 0.1), [split(SAME)], md.AMOUNT_CONFLICT, None),
    (div(1.0, 0.1), None, md.SPLIT_HISTORY, None),
    (div(1.0, 0.1), [split(AFTER, ticker="MSFT")], md.AMOUNT_CONFLICT, None),
    (div(1.0, None), [], md.RESOLVED, "1.0"),
    (div(1.0, None), [split(BEFORE)], md.RESOLVED, "1.0"),
    (div(1.0, None), [split(SAME)], md.SPLIT_BASIS, None),
    (div(1.0, None), [split(AFTER)], md.SPLIT_BASIS, None),
    (div(1.0, None), [split("2027-01-05")], md.RESOLVED, "1.0"),        # only announced
    (div(1.0, 0.1), [split("2027-01-05")], md.AMOUNT_CONFLICT, None),
    (div(1.0, None), None, md.SPLIT_HISTORY, None),
    (div(None, None), [], md.AMOUNT_MISSING, None),
    (div(None, 0.1), [], md.AMOUNT_MISSING, None),
    (div(None, 0.1), [split(AFTER)], md.RESOLVED, "0.1"),
    (div(cur="CAD"), [], md.CURRENCY, None),
    (div(cur=None), [], md.CURRENCY, None),
    (div(kind="unknown"), [], md.TYPE_UNKNOWN, None),
    (div(kind="special"), [], md.RESOLVED, "0.4321"),
])
def test_amount_rule(d, splits, code, value):
    assert md.resolve_amount(d, splits, AS_OF) == (code, None if value is None else D(value))


@pytest.mark.parametrize("d,splits,want", [
    (div(1.0, 0.1), [split(AFTER)], md.VERIFIED),
    (div(1.0, 1.0), [split(AFTER)], md.INCONSISTENT),
    (div(1.0, 0.1001), [split(AFTER)], md.INCONSISTENT),
    (div(1.0, 0.101), [split(AFTER)], md.INCONSISTENT),                 # inside the old 1 %
    (div(1.0, 0.025), [split(AFTER), split("2026-08-03", 1, 4)], md.VERIFIED),
    (div(1.0, 0.1), [split(AFTER), split("2026-08-03", 1, 4)], md.INCONSISTENT),
    (div(1.0, 0.1), [split(AFTER), split("2027-01-05", 1, 4)], md.VERIFIED),
    (div(1.0, 0.1), [split(AFTER), split(BEFORE, 1, 4), split(SAME, 1, 4)], md.VERIFIED),
    (div(0.1, 1.0), [split(AFTER, 10, 1)], md.VERIFIED),                # reverse split
    # 1 / 3 rounded at the decimals the value carries
    (div(1.0, 0.3333), [split(AFTER, 1, 3)], md.VERIFIED),
    (div(1.0, 0.333333), [split(AFTER, 1, 3)], md.VERIFIED),
    (div(1.0, 1 / 3), [split(AFTER, 1, 3)], md.VERIFIED),               # full binary float
    (div(1.0, 0.3334), [split(AFTER, 1, 3)], md.INCONSISTENT),
    (div(1.0, 0.333334), [split(AFTER, 1, 3)], md.INCONSISTENT),
    (div(1.0, 0.33333333334), [split(AFTER, 1, 3)], md.VERIFIED),       # beyond 10 decimals
    (div(1.0, 0.3333333335), [split(AFTER, 1, 3)], md.INCONSISTENT),
    (div(1.0, 0.333), [split(AFTER, 1, 3)], md.INCONSISTENT),           # too coarse to tell
    (div(1.6, 1), [split(AFTER, 5, 10)], md.INCONSISTENT),
    # allowed interval at 4 decimals: the exact half passes in both directions
    (div("1.2345", "0.1234"), [split(AFTER)], md.VERIFIED),
    (div("1.2345", "0.1235"), [split(AFTER)], md.VERIFIED),
    (div("1.23451", "0.1234"), [split(AFTER)], md.INCONSISTENT),        # just past the half
    (div("1.23449", "0.1235"), [split(AFTER)], md.INCONSISTENT),
    (div("1.2349", "0.1234"), [split(AFTER)], md.INCONSISTENT),         # truncated
    # the decimals that were sent decide, not the numeric value
    (div("1.0003", "0.1"), [split(AFTER)], md.INCONSISTENT),
    (div("1.0003", "0.1000"), [split(AFTER)], md.VERIFIED),
    (div(None, 0.1), [split(AFTER)], md.UNVERIFIABLE),
    (div(1.0, None), [split(AFTER)], md.UNVERIFIABLE),
    (div(0, 0), [split(AFTER)], md.VERIFIED),
    (div(0, 0.1), [split(AFTER)], md.INCONSISTENT),
    (div(1.0, 0.1), [], None),
    (div(None, 0.1), [split(SAME)], None),
    (div(None, 0.1), [split("2027-01-05")], None),
    (div(None, 0.1), [split(AFTER, ticker="MSFT")], None),
])
def test_split_check(d, splits, want):
    assert md.check_split(d, splits, AS_OF) == want


def test_on_split_day():
    assert md.on_split_day(div(), [split(SAME)], AS_OF)
    for s in (split(AFTER), split(BEFORE), split(SAME, ticker="MSFT")):
        assert not md.on_split_day(div(), [s], AS_OF)
    assert not md.on_split_day(div(ex="2027-01-05"), [split("2027-01-05")], AS_OF)


# ----------------------------------------------------------------------- plan

def test_plan_dates_match_the_registered_window():
    plan = probe.make_plan(AS_OF, cli.universe(), CAL)
    window = probe._sessions(CAL, plan.need_start, probe.FIRST_SESSION)
    assert len(window) == 253                                          # 252 returns
    entry = date(2026, 12, 16)
    assert len(probe._sessions(CAL, plan.margin_start, entry)) == 261  # E − 260 sessions
    assert plan.need_start == date(2025, 12, 12)
    assert plan.measurable_until == date(2027, 12, 11)
    assert plan.edge == date(2024, 12, 25) and plan.data_start == date(2025, 1, 1)
    assert len(plan.tickers) == 22 and "SPY" in plan.tickers


# ---------------------------------------------------------------------- probe

def go(market):
    out = io.StringIO()
    p = provider(market)
    plan = probe.make_plan(AS_OF, cli.universe(), CAL)
    ok = probe.run_probe(p, CAL, plan, SafeLog(out))
    return ok, out.getvalue(), market


def test_probe_passes_on_complete_data_with_the_expected_requests():
    ok, out, m = go(Market())
    assert ok and "PROBE_PASS dividends=PASS history=PASS requests=47" in out
    assert len(m.calls) == probe.request_estimate(probe.make_plan(AS_OF, cli.universe(), CAL)) == 47
    assert "HISTORY_LIMIT bars=0 " in out and re.search(r"HISTORY_LIMIT bars=1[0-9] ", out)
    assert "FIRST_SAMPLE_MEASURABLE_UNTIL date=2027-12-11" in out


def on(path, result, ticker=None):
    return lambda u: result if path in u and (ticker is None or f"ticker={ticker}&" in u
                                              or f"/ticker/{ticker}/" in u) else None


def test_known_payer_without_records_fails():
    ok, out, _ = go(Market(rows={"JPM": []}))
    assert not ok and "KNOWN_PAYER_EMPTY ticker=JPM" in out and "dividends=FAIL history=PASS" in out
    ok, _, _ = go(Market(rows={"JPM": [row("JPM", "2025-10-06")]}))      # only an old record
    assert not ok
    assert go(Market(rows={"JPM": [row("JPM", "2025-12-24")]}))[0]       # exactly one year: counts
    assert not go(Market(rows={"JPM": [row("JPM", "2025-12-23")]}))[0]


def test_non_payer_without_records_is_fine():
    assert go(Market(rows={"NFLX": []}))[0]


def test_one_failed_ticker_fails_the_probe_but_the_rest_continues():
    ok, out, m = go(Market(on("/dividends", (500, b""), "GE")))
    assert not ok and "DIVIDENDS status=HTTP_ERROR ticker=GE" in out
    assert "failed_tickers=1" in out and len(m.calls) == 47


def test_rate_limit_stops_everything_at_once():
    ok, out, m = go(Market(on("/dividends", (429, b""))))
    assert not ok and "PROBE_STOPPED reason=RATE_LIMITED" in out
    # split list and the first dividend call only
    assert len(m.calls) == 2 and "dividends=STOPPED history=STOPPED" in out
    ok, out, m = go(Market(on("/v2/aggs", (429, b""))))
    assert not ok and len(m.calls) == 24 and "history=STOPPED" in out


def test_denied_endpoint_stops_dividends_and_still_checks_history():
    ok, out, m = go(Market(on("/dividends", (403, b""))))
    assert not ok and "DIVIDENDS_DENIED" in out and "dividends=FAIL history=PASS" in out
    assert sum("/dividends" in u for u in m.calls) == 2


def test_split_history_failure_is_not_read_as_no_split():
    rows = {"AAPL": [row(split_adjusted_cash_amount="DROP")]}
    ok, out, _ = go(Market(on("/splits", (500, b"")), rows=rows))
    assert not ok and "SPLIT_HISTORY=1" in out
    ok, out, _ = go(Market(on("/splits", (500, b""))))                   # even if every amount resolves
    assert not ok and "RESOLVED=4" in out


def test_partial_split_list_is_not_used():
    more = {"status": "OK", "results": [], "next_url": "https://api.massive.com/stocks/v1/splits?c=1"}
    rows = {"AAPL": [row(split_adjusted_cash_amount="DROP")]}
    ok, out, _ = go(Market(on("/splits", (200, more)), rows=rows))
    assert not ok and "SPLITS events=0 status=PARTIAL" in out and "SPLIT_HISTORY=1" in out


def test_split_basis_is_checked():
    s = [split_row("2026-11-20")]
    good = {"AAPL": [row(cash_amount=1.0, split_adjusted_cash_amount=0.1)]}
    ok, out, _ = go(Market(splits=s, rows=good))
    assert ok and "DIVIDENDS_SPLIT_CHECK INCONSISTENT=0 ON_SPLIT_DAY=0 UNVERIFIABLE=0 VERIFIED=1" in out
    bad = {"AAPL": [row(cash_amount=1.0, split_adjusted_cash_amount=1.0)]}
    ok, out, _ = go(Market(splits=s, rows=bad))
    assert not ok and "INCONSISTENT=1 ON_SPLIT_DAY=0 UNVERIFIABLE=0 VERIFIED=0" in out


def test_amount_that_resolves_but_cannot_be_verified_fails_the_probe():
    s = [split_row("2026-11-20")]
    rows = {"AAPL": [row(cash_amount="DROP", split_adjusted_cash_amount=0.1)]}
    ok, out, _ = go(Market(splits=s, rows=rows))
    assert "UNVERIFIABLE=1" in out and " resolved=1 " in out             # usable, but not backed
    assert not ok and "dividends=FAIL" in out


def test_ex_date_on_a_split_day_is_reported():
    ok, out, _ = go(Market(splits=[split_row("2026-11-10")]))
    assert ok and "ON_SPLIT_DAY=1" in out


def test_extra_pages_show_in_the_actual_request_count():
    more = {"status": "OK", "results": [], "next_url": "https://api.massive.com/stocks/v1/splits?c=1"}
    ok, out, m = go(Market(lambda u: (200, more) if u.endswith("limit=5000") and "/splits" in u else None))
    assert ok and "requests_min=47" in out and "requests=48" in out and len(m.calls) == 48


def test_unresolved_record_fails_and_is_counted():
    ok, out, _ = go(Market(rows={"AAPL": [row(currency="CAD")]}))
    assert not ok and "CURRENCY=1" in out
    ok, out, _ = go(Market(rows={"AAPL": [row(currency="DROP")]}))
    assert not ok and re.search(r"DIVIDENDS_MISSING_FIELDS .*currency=1 ", out)


def test_history_gaps_and_short_history():
    ok, out, _ = go(Market(drop=[date(2026, 5, 6)]))
    assert not ok and "missing_sessions=1" in out
    ok, out, _ = go(Market(first_bar=date(2025, 12, 15)))
    assert not ok and "status=INCOMPLETE" in out
    assert go(Market(first_bar=date(2025, 12, 12)))[0]                   # exactly enough
    assert go(Market(drop=[AS_OF]))[0]                                   # newest not published yet
    ok, _, _ = go(Market(drop=[AS_OF, date(2026, 12, 23)]))              # but not two sessions
    assert not ok


def test_empty_history():
    ok, out, _ = go(Market(first_bar=date(2027, 1, 1)))
    assert not ok and "first=NONE" in out


def test_no_value_leaves_the_probe():
    split_day = [split_row("2026-11-20")]
    markets = [Market(), Market(rows={"AAPL": [row(cash_amount=1.5)]}, splits=split_day),
               Market(on("/dividends", (200, {"status": "OK", "results": [row(cash_amount=-CASH)]}))),
               Market(on("/v2/aggs", (200, {"status": "OK", "resultsCount": 1, "results": [
                   {"t": ms(AS_OF), "o": PRICE, "h": 1.0, "l": PRICE, "c": PRICE, "v": 1}]})))]
    for m in markets:
        out = go(m)[1]
        assert not re.search(r"\d\.\d", out) and "987" not in out and "4321" not in out


# ------------------------------------------------------------------------ CLI

class Refuse:
    def __init__(self, **kw):
        raise AssertionError("no provider may be created")


def args(confirm="", auth="proxy"):
    return type("A", (), {"confirm": confirm, "auth": auth})()


@pytest.fixture(autouse=True)
def _outside_actions(monkeypatch):
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)      # the tests themselves run in CI


@pytest.mark.parametrize("confirm", ["", "probe", "PROBE "])
def test_cli_without_confirmation_sends_nothing(capsys, confirm):
    assert cli.run(args(confirm), NOW, Refuse) == 0
    out = capsys.readouterr().out
    assert "PROBE_PLAN_ONLY as_of=2026-12-24" in out and "requests_min=47" in out


def test_cli_refuses_github_actions(monkeypatch, capsys):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert cli.run(args("PROBE"), NOW, Refuse) == 2
    assert "PROBE_REFUSED reason=GITHUB_ACTIONS" in capsys.readouterr().out


def test_cli_refuses_unexpected_universe(monkeypatch, capsys):
    monkeypatch.setattr(cli, "universe", lambda: ["AAPL"])
    assert cli.run(args("PROBE"), NOW, Refuse) == 2


@pytest.mark.parametrize("market,code", [(Market(), 0), (Market(rows={"JPM": []}), 1)])
def test_cli_exit_codes(capsys, market, code):
    def make(**kw):
        assert kw["auth_mode"] == "PROXY"
        return provider(market)
    assert cli.run(args("PROBE"), NOW, make) == code


def test_cli_hides_unexpected_errors(monkeypatch, capsys):
    def boom(*a):
        raise RuntimeError(f"close {PRICE}")
    monkeypatch.setattr(cli, "run", boom)
    assert cli.main([]) == 2
    c = capsys.readouterr()
    assert "GATEB_ERROR" in c.out and "987" not in c.out + c.err


def test_probe_code_writes_no_file_and_never_prints():
    for f in ("src/gateb/probe.py", "scripts/run_gateb_probe.py", "src/price_providers/massive_dividends.py"):
        for node in ast.walk(ast.parse((ROOT / f).read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call):
                name = getattr(node.func, "id", getattr(node.func, "attr", ""))
                assert name not in ("print", "write_text", "write_bytes", "dump", "mkdir"), f
                if name == "open":
                    assert not any(isinstance(a, ast.Constant) and "w" in str(a.value) for a in node.args)
