"""G4-2: records reader, outcome measurement and stored codes. Synthetic data only,
no network. Expected categories come from a second implementation in exact fractions."""
import ast
import io
import json
import math
import random
import re
import subprocess
import sys
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from fractions import Fraction as F
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from scripts import run_gateb_measure as cli
from src.gateb import constants as C
from src.gateb import outcomes_core as O
from src.gateb import outcomes as M
from src.gateb import records_io, signals
from src.gateb.redact import SafeLog
from src.price.calendar import NY_TZ
from src.price.provider import ProviderError
from src.price.schema import Basis
from src.price_providers.calendar_io import load_calendar

ROOT = Path(__file__).resolve().parents[1]
CAL = load_calendar()
AS_OF = date(2027, 2, 5)
NOW = datetime(2027, 2, 6, 12, 0, tzinfo=timezone.utc)
S0 = date(2026, 12, 15)


def days(a, b):
    return [a + timedelta(days=i) for i in range((b - a).days + 1) if CAL.is_trading_day(a + timedelta(days=i))]


ALL = days(date(2025, 11, 20), AS_OF)
E = M.next_session(CAL, S0)
HOLD = ALL[ALL.index(E):ALL.index(E) + 20]
R = HOLD[-1]


def ms(d):
    at = (datetime.combine(d, time(0), tzinfo=NY_TZ) if d < date(2026, 12, 7)
          else datetime.combine(d - timedelta(days=1), time(21), tzinfo=NY_TZ))
    return int(at.timestamp() * 1000)


def walk(seed, vol=0.01, start=100.0):
    """{date: (open, close)} with 4 decimals."""
    rng, p, out = random.Random(seed), start, {}
    for d in ALL:
        o = round(p * math.exp(rng.gauss(0, vol / 2)), 4)
        p = round(o * math.exp(rng.gauss(0, vol)), 4)
        out[d] = (o, p)
    return out


class Market:
    """Fake vendor: adjusted prices, dividends and splits per ticker."""

    def __init__(self, prices, divs=(), splits=(), override=None):
        self.prices, self.divs, self.splits, self.override = prices, list(divs), list(splits), override
        self.calls = []

    def __call__(self, url, headers):
        self.calls.append(url)
        got = self.override(url) if self.override else None
        status, body = got if got else (200, self.answer(url))
        return status, body if isinstance(body, bytes) else json.dumps(body).encode()

    def factor(self, t, d):
        f = 1.0
        for s in self.splits:
            if s["ticker"] == t and date.fromisoformat(s["execution_date"]) > d:
                f *= s["split_to"] / s["split_from"]
        return f

    def answer(self, url):
        u, q = urlparse(url), parse_qs(urlparse(url).query)
        if u.path.endswith("/splits"):
            return {"status": "OK", "results": self.splits}
        if u.path.endswith("/dividends"):
            a, b = q["ex_dividend_date.gte"][0], q["ex_dividend_date.lte"][0]
            return {"status": "OK", "results": [r for r in self.divs if r["ticker"] == q["ticker"][0]
                                                and a <= r["ex_dividend_date"] <= b]}
        t = u.path.split("/")[4]
        a, b = (date.fromisoformat(x) for x in u.path.split("/")[-2:])
        adj = q["adjusted"][0] == "true"
        rows = []
        for d, (o, c) in sorted(self.prices[t].items()):
            if a <= d <= b:
                k = 1.0 if adj else self.factor(t, d)
                o, c = round(o * k, 4), round(c * k, 4)
                rows.append({"t": ms(d), "o": o, "h": max(o, c), "l": min(o, c), "c": c, "v": 9})
        return {"status": "OK", "ticker": t, "adjusted": adj, "resultsCount": len(rows), "results": rows}


def answer_only(f):
    return lambda url, headers: f(url)


def provider(m):
    return M.OutcomeProvider(as_of=AS_OF, calendar=CAL, transport=m, sleep=lambda s: None, monotonic=lambda: 0.0)


def dv(t, ex, amount, adj=None, **kw):
    return {"id": f"{t}{ex}", "ticker": t, "ex_dividend_date": str(ex), "currency": "USD",
            "distribution_type": "recurring", "cash_amount": amount,
            "split_adjusted_cash_amount": amount if adj is None else adj, **kw}


def sp(t, ex, a=1, b=2, kind="forward_split"):
    return {"ticker": t, "execution_date": str(ex), "split_from": a, "split_to": b, "adjustment_type": kind}


def sig(t="AAA", direction="SELL", s=S0, level=2, kind="START"):
    return signals.Signal(f"{t}:{direction}:{s}", t, direction, str(s + timedelta(days=1)), str(s), "NONE", level,
                          kind, 0, C.GROUP_HIGH if level > 1 else C.GROUP_ZERO, False, False, "r", "c" * 40)


def run(m, sigs=None, as_of=AS_OF):
    out = io.StringIO()
    p = provider(m)
    got = M.measure(p, M.due_samples(sigs or [sig()], CAL, as_of), CAL, as_of, SafeLog(out))
    return got, out.getvalue()


def one(m, **kw):
    return run(m, [sig(**kw)])[0][0]


def prices(**kw):
    return {"AAA": walk(1), "SPY": walk(2, 0.006), **kw}


# ----------------------------------------------------------------- expected values

def exact(m, t, s, direction):
    """Registered formulas (§2.3, §2.4, §3.1) again, written from the text."""
    dec = lambda v: F(str(v))                                # noqa: E731
    e = ALL.index(s) + 1
    hold = ALL[e:e + 20]

    def path(x, with_divs=True):
        o, f, v = dec(m.prices[x][hold[0]][0]), F(1), []
        for d in hold:
            c = dec(m.prices[x][d][1])
            if with_divs and d > hold[0]:
                for r in m.divs:
                    if r["ticker"] == x and r["ex_dividend_date"] == str(d):
                        f *= 1 + dec(r["split_adjusted_cash_amount"]) / c
            v.append(c * f)
        return o, v

    def cat(w):
        (o, v), (so, sv) = path(t, w), path("SPY", w)
        x = v[-1] / o - sv[-1] / so
        return "OUT" if x > F(1, 200) else "UNDER" if x < F(-1, 200) else "NEUTRAL"

    def mdd(o, v):
        return max(1 - v[k] / max([o] + v[:k + 1]) for k in range(20))

    out = {"excess": cat(True), "excess_price": cat(False)}
    if direction == "BUY":
        return {**out, **dict.fromkeys(M.B3_FIELDS, "NOT_ASKED")}
    win = ALL[e - 1 - 252:e]
    qs = []
    for a, b in zip(win, win[1:]):
        d = sum(dec(r["split_adjusted_cash_amount"]) for r in m.divs
                if r["ticker"] == t and r["ex_dividend_date"] == str(b))
        qs.append((dec(m.prices[t][b][1]) + d) / dec(m.prices[t][a][1]) - 1)
    mean = sum(qs) / len(qs)
    h = math.sqrt(float(sum((q - mean) ** 2 for q in qs) / (len(qs) - 1)) * 252) * math.sqrt(20 / 252)
    fl = lambda x: [float(m.prices[x][d][1]) for d in hold]  # noqa: E731
    dd = lambda x: {k: float(r["split_adjusted_cash_amount"]) for k, d in enumerate(hold)    # noqa: E731
                    for r in m.divs if r["ticker"] == x and r["ex_dividend_date"] == str(d)}
    core = O.classify(m.prices[t][hold[0]][0], fl(t), dd(t), m.prices["SPY"][hold[0]][0], fl("SPY"), dd("SPY"),
                      O.annual_volatility([float(q) for q in qs]))
    assert core["excess"] == out["excess"] and core["b3"] == (mdd(*path(t)) >= h)    # floating-point module agrees
    a, b = mdd(*path(t)), mdd(*path("SPY"))
    yn = lambda x: "YES" if x else "NO"                      # noqa: E731
    return {**out, "b3": yn(a >= h), "b3_fixed10": yn(a >= F(1, 10)), "b3_wide": yn(a >= 1.5 * h),
            "b3_vs_spy": yn(a - b >= F(1, 20))}


def codes(e):
    return {k: e[k] for k in M.EXCESS_FIELDS + M.B3_FIELDS}


def test_measured_codes_equal_an_exact_second_implementation():
    rng, seen = random.Random(5), {}
    for n in range(60):
        m = Market({"AAA": walk(100 + n, rng.choice([0.008, 0.02, 0.035])), "SPY": walk(900 + n, 0.007)},
                   divs=[dv(t, d, round(rng.uniform(0.1, 6), 2)) for t in ("AAA", "SPY")
                         for d in rng.sample(ALL[15:], 12)])
        s = rng.choice(ALL[ALL.index(S0):-20])
        for direction in ("BUY", "SELL"):
            got = codes(one(m, direction=direction, s=s))
            assert got == exact(m, "AAA", s, direction)
            for k, v in got.items():
                seen.setdefault(k, set()).add(v)
    assert seen["excess"] == {"OUT", "UNDER", "NEUTRAL"} == seen["excess_price"]
    assert all(seen[k] == {"YES", "NO", "NOT_ASKED"} for k in M.B3_FIELDS)


def flat(close=100.0, **at):
    """Constant price with small σ noise before S0; `at` = {offset from E: close}."""
    out = {d: (100.0, 100.0 + (0.5 if i % 2 else -0.5) * (d <= S0)) for i, d in enumerate(ALL)}
    for d in HOLD:
        out[d] = (100.0, close)
    for k, c in at.items():
        out[HOLD[int(k[1:])]] = (100.0, c)
    return out


@pytest.mark.parametrize("last,want", [(100.5, "NEUTRAL"), (100.5001, "OUT"), (99.5, "NEUTRAL"), (99.4999, "UNDER")])
def test_window_starts_at_the_open_of_e_and_ends_at_the_close_of_r(last, want):
    m = Market({"AAA": flat(d19=last), "SPY": flat()})
    assert one(m)["excess"] == want
    p = flat(d19=last)
    p[ALL[ALL.index(R) + 1]] = (1.0, 1.0)                    # after R: no effect
    p[S0] = (55.0, p[S0][1])                                 # before E: no effect
    assert one(Market({"AAA": p, "SPY": flat()}))["excess"] == want


def test_numbers_stay_exact_from_the_answer_text_to_the_fraction():
    """JSON text -> Decimal -> NormalizedBar / CashDividend (Decimal) -> Fraction, no float."""
    text = {"o": "100.10000000000000000001", "c": "100.30000000000000000003", "h": "101", "l": "1e2"}
    pay = "0.12340000000000000000000000000000005"            # more digits than the Decimal context has
    bar = '{"t": %d, "v": 9, %s}' % (ms(E), ", ".join(f'"{k}": {v}' for k, v in text.items()))
    row = json.dumps(dv("AAA", HOLD[1], "@")).replace('"@"', pay)

    def answer(u):
        if "/v2/aggs/" in u:
            return 200, ('{"status": "OK", "ticker": "AAA", "adjusted": true, "resultsCount": 1, "results": [%s]}'
                         % bar).encode()
        return 200, ('{"status": "OK", "results": [%s]}' % row).encode()
    p = provider(answer_only(answer))
    b, = p.get_daily_bars("AAA", E, AS_OF, Basis.SPLIT_ADJUSTED).bars
    d, = p.get_dividends("AAA", E, AS_OF).rows
    assert {type(x) for x in (b.open, b.high, b.low, b.close, d.cash_amount, d.split_adjusted)} == {Decimal}
    s = M.load_series(p, "AAA", E, AS_OF, (), lambda *a, **k: None)
    assert s.bars == {E: (F(text["o"]), F(text["c"]))} and s.dividends == {HOLD[1]: F(pay)}
    assert {type(x) for x in s.bars[E] + tuple(s.dividends.values())} == {F}
    assert F(float(text["o"])) != F(text["o"])                # a float would have lost digits


def test_limits_of_the_excess_return_are_exact():
    """x = +0.5%p or -0.5%p exactly is NEUTRAL, one price tick further is not."""
    rng, float_errors = random.Random(3), 0
    for _ in range(400):
        so, o = rng.randrange(20, 900) * 1000, rng.randrange(20, 900) * 1000      # in 1/10000 dollars
        sc = so + rng.randrange(-60, 60) * so // 1000
        for sign, code in ((1, "OUT"), (-1, "UNDER")):
            c = F(o) * (F(sc, so) + F(sign, 200))
            assert c.denominator == 1
            r = lambda v: M.excess_category(F(v, o) - F(sc, so))                    # noqa: E731
            assert (r(c), r(c + sign), r(c - sign)) == ("NEUTRAL", code, "NEUTRAL")
            float_errors += O.excess_category(float(c) / o - 1.0 - (sc / so - 1.0)) != "NEUTRAL"
    assert float_errors > 50                                  # the float formula really fails here


@pytest.mark.parametrize("stock,index,want", [
    (101.0, 100.5, "NEUTRAL"), (101.0001, 100.5, "OUT"), (100.0, 100.5, "NEUTRAL"), (99.9999, 100.5, "UNDER"),
    (97.5, 97.0, "NEUTRAL"), (97.5001, 97.0, "OUT"), (96.5, 97.0, "NEUTRAL"), (96.4999, 97.0, "UNDER")])
def test_excess_limit_through_the_whole_measurement(stock, index, want):
    got = one(Market({"AAA": flat(d19=stock), "SPY": flat(d19=index)}))
    assert got["excess"] == got["excess_price"] == want


def test_variance_definition_and_window():
    tiny = F(1, 10 ** 30)
    assert [M.excess_category(F(s, 200) + s * tiny) for s in (1, -1)] == ["OUT", "UNDER"]
    closes = [F(100)]                                          # 200 returns, +1 % and -1 % in turn
    for i in range(200):
        closes.append(closes[-1] * (1 + F((-1) ** i, 100)))
    assert M.return_variance(closes, {}) == F(200, 199) / 10000        # n - 1
    assert M.return_variance(closes[1:], {}) is None
    i = ALL.index(S0)
    for back, inside in ((252, True), (253, False)):          # the 252nd return before E reaches back to this close
        px = {d: (F(100), F(100)) for d in ALL}
        px[ALL[i - back]] = (F(100), F(150))
        s = M.Series(px, {}, (), True)
        assert (M.variance_to(s, S0, CAL) > 0) == inside


def test_excess_limit_with_a_reinvested_dividend():
    for amount, want in ((0.5, "NEUTRAL"), (0.5001, "OUT")):  # close 100: factor 1.005 exactly
        got = one(Market({"AAA": flat(), "SPY": flat()}, divs=[dv("AAA", HOLD[3], amount)]))
        assert (got["excess"], got["excess_price"]) == (want, "NEUTRAL")


def test_limits_of_the_drawdown_events_are_exact():
    for low, fixed in ((90.0, "YES"), (90.0001, "NO")):       # MDD exactly 10 %
        assert one(Market({"AAA": flat(d5=low), "SPY": flat()}))["b3_fixed10"] == fixed
    for low, gap in ((92.0, "YES"), (92.0001, "NO")):         # 8 % against 3 %
        assert one(Market({"AAA": flat(d5=low), "SPY": flat(d5=97.0)}))["b3_vs_spy"] == gap
    tiny = F(1, 10 ** 30)
    for mdd in (F(1, 10), F(7, 90), F(123, 1000)):
        for k in (F(1), M.WIDE_FACTOR):
            var = mdd ** 2 / (20 * k ** 2)
            assert M.drawdown_event(mdd, var, k) and not M.drawdown_event(mdd, var + tiny, k)
    for var, want in ((F(1, 400) / 252, "OK"), (F(1, 400) / 252 - tiny, "VOL_OUT_OF_RANGE"), (F(9, 252), "OK"),
                      (F(9, 252) + tiny, "VOL_OUT_OF_RANGE"), (None, "VOL_UNAVAILABLE")):
        assert M.vol_status(var) == want


@pytest.mark.parametrize("ex,want", [(E, "NEUTRAL"), (HOLD[1], "OUT"), (R, "OUT"),
                                     (ALL[ALL.index(R) + 1], "NEUTRAL"), (S0, "NEUTRAL")])
def test_dividend_counts_after_e_up_to_r(ex, want):
    got = one(Market({"AAA": flat(), "SPY": flat()}, divs=[dv("AAA", ex, 1.0)]))
    assert got["excess"] == want and got["excess_price"] == "NEUTRAL"


def test_index_dividend_counts_and_two_on_one_day_are_added():
    two = [dv("AAA", HOLD[3], 0.3), dv("AAA", HOLD[3], 0.3, id="other", distribution_type="special")]
    px = {"AAA": flat(), "SPY": flat()}
    assert one(Market(px, divs=two))["excess"] == "OUT"
    assert one(Market(px, divs=two[:1]))["excess"] == "NEUTRAL"
    assert one(Market(px, divs=[dv("SPY", HOLD[3], 1.0)]))["excess"] == "UNDER"


# -------------------------------------------------------------------------- when due

def test_due_dates():
    assert (E, R) == (date(2026, 12, 16), date(2027, 1, 14))
    assert M.due_samples([sig()], CAL, R - timedelta(days=1)) == []
    x, = M.due_samples([sig()], CAL, R)
    assert x.hold == tuple(HOLD) and x.result == R
    last = sig(s=date(2027, 12, 10))                          # supplement 1: E 2027-12-13 -> R 2028-01-10
    assert M.due_samples([last], CAL, date(2028, 1, 10))[0].hold[0] == date(2027, 12, 13)
    assert M.due_samples([last], CAL, date(2028, 1, 9)) == []


# ------------------------------------------------------------------------ exclusions

def drop(p, *ds):
    return {d: v for d, v in p.items() if d not in ds}


def test_missing_bar_excludes_only_inside_the_window():
    for d, bad in ((E, 1), (HOLD[7], 1), (R, 1), (ALL[ALL.index(R) + 1], 0), (ALL[100], 0)):
        for t in ("AAA", "SPY"):
            px = prices()
            px[t] = drop(px[t], d)
            got = one(Market(px))
            assert (got["excess"] == "PRICE_UNAVAILABLE") == bool(bad), (d, t)
            assert (got["b3"] == "PRICE_UNAVAILABLE") == bool(bad)
    assert one(Market({"AAA": {}, "SPY": walk(2)}))["excess"] == "PRICE_UNAVAILABLE"


def test_volatility_needs_200_returns_and_touches_only_b3():
    win = ALL[ALL.index(S0) - 252:ALL.index(S0) + 1]
    keep = one(Market(prices()))
    for n, ok in ((52, True), (53, False)):                   # n leading closes missing -> 252 - n returns
        got = one(Market(prices(AAA=drop(walk(1), *win[:n]))))
        assert (got["b3"] != "VOL_UNAVAILABLE") == ok
        assert got["excess"] == keep["excess"] and got["b3_fixed10"] == keep["b3_fixed10"]
        assert (got["b3_wide"] == "VOL_UNAVAILABLE") == (not ok)
    quiet = {d: (100.0, 100.0) for d in ALL}
    got = one(Market(prices(AAA=quiet)))
    assert got["b3"] == got["b3_wide"] == "VOL_OUT_OF_RANGE" and got["b3_fixed10"] == "NO"


BAD = [dict(currency="CAD"), dict(distribution_type="unknown"), dict(cash_amount=None),
       dict(split_adjusted_cash_amount=0.7)]


@pytest.mark.parametrize("kw", BAD)
def test_unresolved_dividend(kw):
    for t in ("AAA", "SPY"):
        got = one(Market(prices(), divs=[dv(t, HOLD[4], 0.5, **{}) | kw]))
        assert got["excess"] == got["b3"] == "DIVIDEND_UNRESOLVED"
    for ex in (E, ALL[ALL.index(R) + 1]):                     # not part of the return
        assert one(Market(prices(), divs=[dv("AAA", ex, 0.5) | kw]))["excess"] not in M.EXCLUDED
    sigma = one(Market(prices(), divs=[dv("AAA", ALL[150], 0.5) | kw]))
    assert sigma["b3"] == "VOL_UNAVAILABLE" and sigma["excess"] not in M.EXCLUDED
    buy = one(Market(prices(), divs=[dv("AAA", ALL[150], 0.5) | kw]), direction="BUY")
    assert buy["excess"] not in M.EXCLUDED and buy["b3"] == "NOT_ASKED"
    spy = one(Market(prices(), divs=[dv("SPY", ALL[150], 0.5) | kw]))    # SPY has no σ
    assert spy["b3"] in ("YES", "NO")


def test_unresolved_stays_unresolved_when_another_dividend_shares_the_day():
    a, b = dv("AAA", HOLD[4], 0.5), dv("AAA", HOLD[4], 0.5, id="b", currency="CAD")
    for pair in ([a, b], [b, a]):
        assert one(Market(prices(), divs=pair))["excess"] == "DIVIDEND_UNRESOLVED"


def test_ex_date_outside_a_session_is_unresolved():
    assert not CAL.is_trading_day(date(2026, 12, 25))
    assert one(Market(prices(), divs=[dv("AAA", date(2026, 12, 25), 0.5)]))["excess"] == "DIVIDEND_UNRESOLVED"


def test_confirmed_split_changes_nothing():
    base = one(Market(prices(), divs=[dv("AAA", HOLD[2], 0.5)]))
    for ex in (HOLD[6], ALL[150], E, AS_OF):
        after = HOLD[2] < ex
        d = dv("AAA", HOLD[2], 1.0, 0.5) if after else dv("AAA", HOLD[2], 0.5)
        m = Market(prices(), divs=[d], splits=[sp("AAA", ex)])
        got, log = run(m)
        assert codes(got[0]) == codes(base), ex
        assert "SPLIT_IN_RANGE status=CONSISTENT ticker=AAA" in log and "adjusted=false" in " ".join(m.calls)


def test_split_that_the_prices_do_not_show():
    def m(ex, t="AAA", **kw):                                 # list has a split, raw = adjusted
        x = Market(prices(), splits=[sp(t, ex, **kw)])
        x.factor = lambda t, d: 1.0
        return x
    assert codes(one(m(HOLD[6])))["excess"] == "SPLIT_UNRESOLVED" == one(m(HOLD[6]))["b3"]
    assert one(m(HOLD[6], "SPY"))["excess"] == "SPLIT_UNRESOLVED"
    assert one(m(R))["excess"] == "SPLIT_UNRESOLVED"
    assert one(m(E))["excess"] not in M.EXCLUDED              # between S and E: only σ is affected ...
    assert one(m(E))["b3"] in ("YES", "NO")                   # ... and σ ends at S
    assert one(m(S0))["b3"] == "VOL_UNAVAILABLE" and one(m(S0))["excess"] not in M.EXCLUDED
    assert one(m(AS_OF))["excess"] not in M.EXCLUDED          # after R
    assert one(m(HOLD[6], kind="stock_dividend"))["excess"] == "SPLIT_UNRESOLVED"


def test_dividend_with_unconfirmed_split_basis_is_not_used():
    for d in (dv("AAA", HOLD[2], 1.0, 0.7), dv("AAA", HOLD[2], None, 0.5), dv("AAA", HOLD[6], 0.5)):
        assert one(Market(prices(), divs=[d], splits=[sp("AAA", HOLD[6])]))["excess"] == "DIVIDEND_UNRESOLVED"


def test_order_of_exclusion_codes():
    px = prices(AAA=drop(walk(1), HOLD[3]))
    bad = dv("AAA", HOLD[4], 0.5, currency="CAD")
    assert one(Market(px, divs=[bad]))["excess"] == "PRICE_UNAVAILABLE"
    m = Market(px, divs=[bad], splits=[sp("SPY", HOLD[6])])
    m.factor = lambda t, d: 1.0
    assert one(m)["excess"] == "SPLIT_UNRESOLVED"


# ------------------------------------------------------------------ failed requests

def on(part, status=500, body=b""):
    return lambda u: (status, body) if part in u else None


def test_a_failed_request_is_never_read_as_no_dividend_or_no_split():
    ov = on("dividends?ticker=AAA")
    assert one(Market(prices(), override=ov))["excess"] == "DIVIDEND_UNRESOLVED"
    assert one(Market(prices(), override=on("/splits")))["excess"] == "SPLIT_UNRESOLVED"
    assert one(Market(prices(), override=on("ticker/AAA/")))["excess"] == "PRICE_UNAVAILABLE"
    got, log = run(Market({**prices(), "BBB": walk(3)}, override=ov), [sig(), sig("BBB")])
    assert [e["excess"] == "DIVIDEND_UNRESOLVED" for e in got] == [True, False]
    assert "DIVIDENDS_FAILED status=HTTP_ERROR ticker=AAA" in log
    more = {"status": "OK", "results": [], "next_url": "https://api.massive.com/stocks/v1/splits?c=1"}
    assert one(Market(prices(), override=on("/splits", 200, more)))["excess"] == "SPLIT_UNRESOLVED"
    raw = Market(prices(), splits=[sp("AAA", HOLD[6])], override=on("adjusted=false"))
    assert one(raw)["excess"] == "SPLIT_UNRESOLVED"


@pytest.mark.parametrize("status", [429, 401, 403])
@pytest.mark.parametrize("part", ["/splits", "ticker/SPY/", "ticker/AAA/", "dividends?ticker=AAA"])
def test_refusal_by_the_vendor_stops_the_run(part, status):
    m = Market(prices(), override=on(part, status))
    with pytest.raises(M.MeasureStopped):
        run(m)
    assert part in m.calls[-1]


@pytest.mark.parametrize("change", [dict(ticker="AAB"), dict(ticker=None), dict(adjusted=False), dict(adjusted=None),
                                    dict(adjusted="true")])
def test_bar_answer_must_name_ticker_and_adjustment(change):
    base = Market(prices())
    m = Market(prices(), override=lambda u: (200, base.answer(u) | change) if "ticker/AAA/" in u else None)
    got, log = run(m)
    assert got[0]["excess"] == "PRICE_UNAVAILABLE" and "BARS_FAILED status=MALFORMED_RESPONSE:BAR_" in log
    with pytest.raises(ProviderError):
        provider(m).get_daily_bars("AAA", E, R, Basis.SPLIT_ADJUSTED)


def test_requests_and_start_dates():
    m = Market({**prices(), "BBB": walk(3)})
    sigs = [sig(), sig("BBB", "BUY"), sig("AAA", "BUY")]
    run(m, sigs)
    assert len(m.calls) == 7 == M.request_estimate(M.due_samples(sigs, CAL, AS_OF))
    assert M.request_estimate([]) == 0
    assert "/2025-12-12/2027-02-05" in m.calls[1]             # 253 closes ending 2026-12-15
    m = Market(prices())
    run(m, [sig(direction="BUY")])
    assert f"/{E}/2027-02-05" in m.calls[1]
    x = M.due_samples([sig()], CAL, AS_OF)
    assert M.data_start(x, CAL, date(2026, 1, 5)) == date(2026, 1, 5)    # never before the plan's history


def test_a_late_run_never_asks_for_refused_history():
    """The vendor answers 403 when a request starts before its two years."""
    as_of, limit = date(2028, 1, 7), date(2026, 1, 11)        # run on Monday 2028-01-10, as_of is Friday

    def refuse(u):
        q = parse_qs(urlparse(u).query)
        a = q.get("ex_dividend_date.gte") or q.get("execution_date.gte") or [u.split("?")[0].split("/")[-2]]
        return (403, b"") if date.fromisoformat(a[0]) < limit else None
    m = Market(prices(), override=refuse)
    p = M.OutcomeProvider(as_of=as_of, calendar=CAL, transport=m, sleep=lambda s: None, monotonic=lambda: 0.0)
    got, = M.measure(p, M.due_samples([sig()], CAL, as_of), CAL, as_of, SafeLog(io.StringIO()))
    assert got["excess"] not in M.EXCLUDED and len(m.calls) == 5


# --------------------------------------------------------------------- stored records

def rec(entries, as_of=AS_OF):
    return M.make_record(entries, as_of, "a" * 40, "b" * 40)


def good():
    return dict(run(Market(prices()))[0][0])


def test_record_accepts_codes_only():
    e = good()
    assert rec([e])["samples"] == [e]
    for k in e:
        for v in (1.5, 3, True, None, "1.5", ""):
            with pytest.raises(M.RecordInvalid):
                rec([e | {k: v}])
    for bad in ([e | {"x": "OUT"}], [{k: v for k, v in e.items() if k != "kind"}], [e, e], ["x"],
                [e | {"direction": "BUY", "signal_id": e["signal_id"].replace("SELL", "BUY")}],
                [e | {"signal_id": "AAA:SELL:2026-12-16"}], [e | {"b3": "NOT_ASKED"}]):
        with pytest.raises(M.RecordInvalid):
            rec(bad)
    with pytest.raises(M.RecordInvalid):
        rec([e], R - timedelta(days=1))                       # stored before R
    for k, v in (("code_sha", "a" * 39), ("schema_version", "x"), ("prereg_version", "v1"), ("as_of", 5)):
        with pytest.raises(M.RecordInvalid):
            M.check_record(rec([e]) | {k: v})
    with pytest.raises(M.RecordInvalid):
        M.check_record(rec([e]) | {"note": "x"})


def test_first_measured_value_stays_and_provisional_codes_are_replaced():
    d = [AS_OF + timedelta(days=7 * i) for i in range(4)]
    g = good()
    ex = g | dict.fromkeys(M.EXCESS_FIELDS + M.B3_FIELDS, "PRICE_UNAVAILABLE")
    vol = g | {"excess": "OUT", "b3": "VOL_UNAVAILABLE", "b3_wide": "VOL_UNAVAILABLE", "b3_fixed10": "YES"}
    late = g | {"excess": "UNDER", "b3": "YES", "b3_wide": "NO", "b3_fixed10": "NO"}
    last = g | {"excess": "NEUTRAL", "b3": "NO", "b3_wide": "YES"}
    files = [rec([x], t) for x, t in zip((ex, vol, late, last), d)]
    assert not any(M.is_final(x) for x in (ex, vol)) and M.is_final(late)
    got, = M.merge(files[::-1]).values()                      # file order does not matter
    assert (got["excess"], got["b3"], got["b3_wide"], got["b3_fixed10"]) == ("OUT", "YES", "NO", "YES")
    assert M.merge([files[0]])[g["signal_id"]]["excess"] == "PRICE_UNAVAILABLE"
    assert M.is_final(g | {"b3": "VOL_OUT_OF_RANGE"})
    with pytest.raises(M.RecordInvalid, match="SAMPLE_CHANGED"):
        M.merge([files[0], rec([g | {"group": "L0"}], d[1])])
    with pytest.raises(M.RecordInvalid, match="SAME_DATE"):
        M.merge([files[0], files[0]])


# -------------------------------------------------------------------- records reader

IDENT = {"code_sha": "1e3d99892a496192f2f834521b92bf0c4a3e2e49",
         "prompt_sha256": "4f19fd83b1d5c486a4027bd0b29eff229ca8b2f02d34e6243f6b833639eeaa0a",
         "prompt_version": "daily_v2.9.1", "state_schema_version": "investment_state_v1.1",
         "thresholds_version": "p5_thresholds_v2"}


def state(ev, session, levels):
    return {"schema_version": "daily_state_record_v1", "evaluation_date": ev, "identity": IDENT, "run_id": "r",
            "states": [{"ticker": t, "status": "EVALUATED", "as_of": {"price_session": session},
                        "buy": {"level": b}, "sell": {"level": s}} for t, (b, s) in levels.items()]}


class Repo:
    def __init__(self, path):
        self.path = path
        path.mkdir()
        self.git("init", "-q", "-b", "main")

    def git(self, *a):
        return subprocess.run(["git", "-C", str(self.path), "-c", "user.name=t", "-c", "user.email=t@example.com",
                               "-c", "commit.gpgsign=false", *a], check=True, capture_output=True, text=True).stdout

    def put(self, ev, content, commit=True):
        f = self.path / f"records/{ev[:4]}/{ev[5:7]}/{ev}.json"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(content if isinstance(content, str) else json.dumps(content))
        if commit:
            self.git("add", "-A")
            self.git("commit", "-q", "-m", ev)


@pytest.fixture
def repo(tmp_path):
    r = Repo(tmp_path / "records")
    r.put("2026-12-14", state("2026-12-14", "2026-12-11", {"AAPL": (1, 1)}))
    r.put("2026-12-16", state("2026-12-16", "2026-12-15", {"AAPL": (2, 0), "MSFT": (0, 3)}))
    r.put("2026-12-17", state("2026-12-17", "2026-12-16", {"AAPL": (2, 0), "MSFT": (1, 3)}))
    return r


def test_reader_and_signals(repo):
    es = records_io.load_entries(repo.path)
    assert [(e.first_parent_index, e.touch_count) for e in es] == [(0, 1), (1, 1), (2, 1)]
    assert es[2].commit == records_io.head(repo.path) == repo.git("rev-parse", "HEAD").strip()
    b = cli.load_signals(repo.path, CAL, AS_OF)
    assert b.rejected == {"BEFORE_DAY1": 1} and len(b.signals) == 5


def test_changed_deleted_or_readded_records_are_rejected(repo):
    repo.put("2026-12-16", state("2026-12-16", "2026-12-15", {"AAPL": (3, 3)}))
    repo.put("2026-12-18", state("2026-12-18", "2026-12-17", {"AAPL": (3, 3)}))
    repo.git("rm", "-q", "records/2026/12/2026-12-18.json")
    repo.git("commit", "-q", "-m", "x")
    repo.put("2026-12-19", "not json")
    (repo.path / "notes.json").write_text("{}")
    repo.put("2026-12-22", state("2026-12-22", "2026-12-21", {"AAPL": (1, 1)}))
    touched = {e.path[-15:-5]: e.touch_count for e in records_io.load_entries(repo.path)}
    assert touched == {"2026-12-14": 1, "2026-12-16": 2, "2026-12-17": 1, "2026-12-18": 2, "2026-12-19": 1,
                       "2026-12-22": 1}
    assert cli.load_signals(repo.path, CAL, AS_OF).rejected == {"BEFORE_DAY1": 1, "RECORD_MODIFIED": 2, "SCHEMA": 1}


def test_merged_branch_counts_once_at_the_merge(repo):
    repo.git("checkout", "-q", "-b", "side")
    repo.put("2026-12-18", state("2026-12-18", "2026-12-17", {"AAPL": (3, 3)}))
    repo.put("2026-12-18", state("2026-12-18", "2026-12-17", {"AAPL": (2, 3)}))
    repo.git("checkout", "-q", "main")
    repo.put("2026-12-19", state("2026-12-19", "2026-12-18", {"AAPL": (3, 3)}))
    repo.git("merge", "-q", "--no-ff", "-m", "m", "side")
    es = {e.path[-15:-5]: e for e in records_io.load_entries(repo.path)}
    assert es["2026-12-18"].touch_count == 1 and es["2026-12-18"].first_parent_index == 4
    assert es["2026-12-18"].commit == records_io.head(repo.path)


def test_shallow_clone_and_missing_repository_are_errors(repo, tmp_path):
    subprocess.run(["git", "clone", "-q", "--depth", "1", repo.path.as_uri(), str(tmp_path / "s")], check=True)
    with pytest.raises(records_io.RecordsRepoError, match="SHALLOW"):
        records_io.load_entries(tmp_path / "s")
    with pytest.raises(records_io.RecordsRepoError, match="GIT_"):
        records_io.load_entries(tmp_path / "none")


def test_approved_identity_file():
    a, = signals.load_identities(cli.IDENTITIES)
    assert a.matches(IDENT) and a.approved_from == date(2026, 12, 15) and a.approved_to is None


# ------------------------------------------------------------------------------- CLI

def test_code_sha_describes_the_running_code(tmp_path):
    """In a copy of the project: HEAD only if nothing that runs differs from HEAD."""
    copy = Repo(tmp_path / "copy")
    for d in ("src/gateb", "src/price", "src/price_providers", "scripts", "data/reference"):
        for f in (ROOT / d).rglob("*"):
            if f.suffix in (".py", ".csv") and f.name != "sec_history.py":
                to = copy.path / f.relative_to(ROOT)
                to.parent.mkdir(parents=True, exist_ok=True)
                to.write_bytes(f.read_bytes())
    if (ROOT / "src/__init__.py").exists():
        (copy.path / "src/__init__.py").write_bytes((ROOT / "src/__init__.py").read_bytes())
    (copy.path / ".gitignore").write_text("__pycache__/\n*.pyc\nlocal_*.py\n")
    copy.git("add", "-A")
    copy.git("commit", "-q", "-m", "x")
    head = copy.git("rev-parse", "HEAD").strip()

    def sha(before="", path=None):
        code = f"import sys; sys.path[:0] = {[str(path or copy.path), str(copy.path)]!r}\n{before}\n" \
               "from scripts import run_gateb_measure as m; print('SHA', m.code_sha())"
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=tmp_path)
        assert r.returncode == 0, r.stderr
        return r.stdout.split("SHA")[1].strip()
    assert sha() == head
    target = copy.path / "src/gateb/outcomes_core.py"
    text = target.read_text()
    target.write_text(text + "\n# changed\n")
    assert sha() == ""                                        # changed tracked file
    target.write_text(text)
    assert sha() == head
    unused = copy.path / "scripts/run_gateb_g2b.py"           # tracked, never loaded here
    for flag in ("assume-unchanged", "skip-worktree"):
        for f in (target, unused):
            rel, old = str(f.relative_to(copy.path)), f.read_text()
            copy.git("update-index", f"--{flag}", rel)
            f.write_text(old + "\n# changed\n")
            assert copy.git("status", "--porcelain") == "" and sha() == "", (flag, rel)   # hidden from git status
            f.write_text(old)
            copy.git("update-index", f"--no-{flag}", rel)
            assert sha() == head
    extra = copy.path / "src/gateb/extra.py"
    extra.write_text("")
    assert sha() == ""                                        # untracked source file
    extra.unlink()
    (copy.path / "src/gateb/local_x.py").write_text("")
    assert sha() == head and sha("import src.gateb.local_x") == ""    # ignored: matters only when loaded
    (copy.path / "src/gateb/local_x.py").unlink()
    away = tmp_path / "away.py"
    away.write_text("")
    assert sha(f"import src.gateb, types; m = types.ModuleType('src.gateb.away'); m.__file__ = {str(away)!r}\n"
               "sys.modules[m.__name__] = m") == ""           # loaded from outside the repository
    copy.git("rm", "-q", "--cached", "data/reference/gateb/approved_identities.csv")
    (copy.path / ".gitignore").write_text((copy.path / ".gitignore").read_text() + "approved_identities.csv\n")
    copy.git("commit", "-q", "-a", "-m", "y")
    assert copy.git("status", "--porcelain") == "" and sha() == ""    # reference file that HEAD does not have


@pytest.fixture(autouse=True)
def _env(monkeypatch, request):
    if "code_sha" in request.node.name:
        return
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setattr(cli, "code_sha", lambda: "d" * 40)


def market(**kw):
    return Market({"AAPL": walk(1), "MSFT": walk(3), "SPY": walk(2)}, **kw)


def go(repo, tmp_path, m=None, now=NOW, **kw):
    prev = tmp_path / "prev"
    prev.mkdir(exist_ok=True)
    a = type("A", (), {"records": str(repo.path), "previous": str(prev), "out": str(prev / f"{now.date()}.json"),
                       "confirm": "MEASURE", "auth": "proxy", **kw})()

    def make(**k):
        assert m is not None and k["auth_mode"] == "PROXY", "no provider may be created"
        return M.OutcomeProvider(as_of=k["as_of"], calendar=CAL, transport=m, sleep=lambda s: None,
                                 monotonic=lambda: 0.0)
    return cli.run(a, now, make), Path(a.out) if a.out else None


def test_cli_measures_once_and_retries_only_what_is_open(repo, tmp_path, capsys):
    rc, f1 = go(repo, tmp_path, market(override=on("dividends?ticker=MSFT")))
    out = capsys.readouterr().out
    assert rc == 0 and "due=5 final=0" in out and "to_measure=5" in out
    assert "DIVIDEND_UNRESOLVED=3" in out and "final=2 " in out
    data = json.loads(f1.read_text())
    assert data["code_sha"] == "d" * 40                       # what code_sha() returned for this run
    assert M.check_record(data)["records_head"] == records_io.head(repo.path) and len(data["samples"]) == 5
    rc, f2 = go(repo, tmp_path, None, NOW + timedelta(days=1))    # Sunday: same session, one file per session
    assert rc == 2 and not f2.exists() and "ALREADY_RUN" in capsys.readouterr().out
    m = market()
    rc, f2 = go(repo, tmp_path, m, NOW + timedelta(days=7))
    assert rc == 0 and "final=2 " in capsys.readouterr().out
    assert not any("AAPL" in u for u in m.calls)              # measured samples are not read again
    assert {e["ticker"] for e in json.loads(f2.read_text())["samples"]} == {"MSFT"}
    now = M.merge(json.loads(f.read_text()) for f in (f1, f2))
    assert len(now) == 5 and all(map(M.is_final, now.values()))


def test_cli_finishes(repo, tmp_path, capsys):
    assert go(repo, tmp_path, market())[0] == 0
    capsys.readouterr()
    rc, f = go(repo, tmp_path, None, NOW + timedelta(days=1))
    assert rc == 0 and "NOTHING_TO_MEASURE" in capsys.readouterr().out and not f.exists()


@pytest.mark.parametrize("confirm", ["", "measure", "PROBE"])
def test_cli_plan_only(repo, tmp_path, capsys, confirm):
    rc, f = go(repo, tmp_path, None, confirm=confirm)
    out = capsys.readouterr().out
    assert rc == 0 and "MEASURE_PLAN_ONLY" in out and "requests_min=7" in out and not f.exists()


def test_cli_refusals(repo, tmp_path, capsys, monkeypatch):
    def refused(reason, **kw):
        rc, _ = go(repo, tmp_path, None, **kw)
        assert rc == 2 and f"MEASURE_REFUSED reason={reason}" in capsys.readouterr().out
    refused("PREVIOUS_MISSING", previous=str(tmp_path / "no"))
    refused("OUT_PATH", out="")
    refused("OUT_PATH", out=str(tmp_path / "no" / "x.json"))
    (tmp_path / "old.json").write_text("{}")
    refused("OUT_PATH", out=str(tmp_path / "old.json"))
    refused("OUT_IN_PUBLIC_REPO", out=str(repo.path / "x.json"))
    refused("OUT_IN_PUBLIC_REPO", out=str(ROOT / "data" / "x.json"))
    monkeypatch.setattr(cli, "code_sha", lambda: "")
    refused("CODE_CHANGED")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    refused("GITHUB_ACTIONS")


def test_cli_refuses_when_a_stored_sample_lost_its_signal(repo, tmp_path, capsys):
    assert go(repo, tmp_path, market())[0] == 0
    repo.put("2026-12-16", state("2026-12-16", "2026-12-15", {"AAPL": (0, 0)}))
    rc, _ = go(repo, tmp_path, None, NOW + timedelta(days=1))
    assert rc == 2 and "STORED_SAMPLE_WITHOUT_SIGNAL" in capsys.readouterr().out


def test_code_changed_while_measuring_writes_no_file(repo, tmp_path, capsys, monkeypatch):
    seen = iter(["d" * 40, "e" * 40])
    monkeypatch.setattr(cli, "code_sha", lambda: next(seen))
    rc, f = go(repo, tmp_path, market())
    assert rc == 2 and not f.exists() and "MEASURE_REFUSED reason=CODE_CHANGED" in capsys.readouterr().out


def test_three_runs_keep_what_was_measured_first(repo, tmp_path, capsys):
    """MSFT: no dividends answer, then σ window open, then complete. Prices are revised in between."""
    t = lambda i: NOW + timedelta(days=7 * i)                 # noqa: E731
    bad = dv("MSFT", ALL[150], 0.5, currency="CAD")
    f = [go(repo, tmp_path, m, t(i))[1] for i, m in enumerate((
        market(override=on("dividends?ticker=MSFT")), market(divs=[bad])))]
    first = M.merge(json.loads(x.read_text()) for x in f)
    revised = market()
    revised.prices["MSFT"] = {d: (o, c * (3 if d == R else 1)) for d, (o, c) in walk(3).items()}
    f.append(go(repo, tmp_path, revised, t(2))[1])
    last = M.merge(json.loads(x.read_text()) for x in f)
    k = "MSFT:SELL:2026-12-15"
    assert first[k]["b3"] == "VOL_UNAVAILABLE" and last[k]["b3"] in ("YES", "NO")
    assert json.loads(f[2].read_text())["samples"][0]["excess"] == "OUT" != first[k]["excess"] == last[k]["excess"]
    assert [len(json.loads(x.read_text())["samples"]) for x in f] == [5, 3, 1]
    assert all(map(M.is_final, last.values()))


def test_cli_stop_writes_no_file(repo, tmp_path, capsys):
    rc, f = go(repo, tmp_path, market(override=on("ticker/MSFT/", 429)))
    assert rc == 2 and not f.exists() and "MEASURE_STOPPED reason=RATE_LIMITED" in capsys.readouterr().out


def test_nothing_but_codes_leaves_the_run(repo, tmp_path, capsys):
    m = market(divs=[dv("AAPL", HOLD[3], 0.4321), dv("MSFT", HOLD[3], 0.4321, currency="CAD")],
               splits=[sp("AAPL", HOLD[9])])
    rc, f = go(repo, tmp_path, m)
    c = capsys.readouterr()
    text = c.out + c.err + f.read_text()
    assert rc == 0 and not re.search(r"\d\.\d", text.replace('"v6.9"', "")) and "4321" not in text
    for word in ("OUT ", "UNDER", "NEUTRAL", "YES", "GE2", "L0", "BUY", "SELL"):    # no result in the log
        assert word not in c.out + c.err
    s = M.Series({E: (987.5, 987.5)}, {E: 0.4321})
    assert "987" not in repr(s) and "4321" not in repr(s)


def test_cli_hides_unexpected_errors(monkeypatch, capsys):
    def boom(*a):
        raise RuntimeError("close 987.65")
    monkeypatch.setattr(cli, "run", boom)
    assert cli.main(["--records", "x", "--previous", "y"]) == 2
    c = capsys.readouterr()
    assert "GATEB_ERROR" in c.out and "987" not in c.out + c.err


def test_code_never_prints_and_writes_one_file():
    writes = 0
    for f in ("src/gateb/outcomes.py", "src/gateb/records_io.py", "scripts/run_gateb_measure.py"):
        for node in ast.walk(ast.parse((ROOT / f).read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call):
                name = getattr(node.func, "id", getattr(node.func, "attr", ""))
                assert name not in ("print", "write_text", "write_bytes", "dump", "mkdir"), f
                writes += name == "open"
    assert writes == 1
