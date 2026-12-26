"""G4-2: measures every signal whose 20 sessions are complete and keeps categories only
(pre-registration v6.8 §2, §3.1; supplement 1; engine design v1.2 §4).

Prices, dividends, returns and σ exist only in memory here. What leaves this module is
a list of samples with codes (check_record() enforces the allowed keys and values).

Rules:
  * E = session after S, R = E+19. A sample is due when R <= as_of.
  * A problem inside E..R excludes the sample: SPLIT_UNRESOLVED, PRICE_UNAVAILABLE or
    DIVIDEND_UNRESOLVED (checked in this order).
  * σ matters only for B3, so a problem in the σ window sets only `b3` to
    VOL_UNAVAILABLE; `excess` stays measured. BUY samples have no B3 question.
  * The first measured category is final. Exclusion codes are provisional: a later run
    tries again, because a vendor gap or a failed request may be repaired. Whether a
    sample is tried again depends only on the code, never on a measured category.
  * A closed merger or delisting shows up as missing bars, hence PRICE_UNAVAILABLE. The
    §2.5 treatment of such cases is not built; it must be built before a judgement if one
    occurs.
  * Not yet seen with real data: a dividend followed by a split. The probe run of
    2026-12-26 had none, so check_split() is confirmed on synthetic data only.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction
from typing import Callable, Iterable, Optional, Sequence

from src.price.adjustment_qc import check_adjustment_qc
from src.price.calendar import TradingCalendar
from src.price.provider import ProviderError
from src.price.schema import Basis, PriceAdjustmentQC, SplitEvent
from src.price_providers.massive import AUTH_FAILED, KEY_MISSING, MALFORMED_RESPONSE, RATE_LIMITED
from src.price_providers.massive_dividends import (
    RESOLVED, VERIFIED, MassiveDividendProvider, check_split, on_split_day, resolve_amount,
)

from . import constants as C
from . import outcomes_core as O
from .signals import Signal

INDEX = "SPY"
BASE_RECORD = date(2026, 12, 16)             # supplement 1, section 2 (session 2026-12-15)
STOP_ALL = (RATE_LIMITED, KEY_MISSING, AUTH_FAILED)
PRICE_PRECISION = Decimal("0.0001")          # same value as the daily briefing
# A request that starts before the plan's two years is refused as a whole (probe run of
# 2026-12-26), and a refusal stops the run. The exact edge is unknown, so stay clear of it;
# the edge follows today's date, which can be some days after as_of.
EDGE_MARGIN_DAYS = 10

PRICE_UNAVAILABLE = "PRICE_UNAVAILABLE"
DIVIDEND_UNRESOLVED = "DIVIDEND_UNRESOLVED"
SPLIT_UNRESOLVED = "SPLIT_UNRESOLVED"
EXCLUDED = (SPLIT_UNRESOLVED, PRICE_UNAVAILABLE, DIVIDEND_UNRESOLVED)
PROVISIONAL = EXCLUDED + (O.VOL_UNAVAILABLE,)
NOT_ASKED = "NOT_ASKED"                      # B3 of a BUY sample

# Registered sensitivities of B3 (§3.2), stored now because σ of old samples cannot be
# measured again once its window leaves the two-year price history.
FIXED_MDD, WIDE_FACTOR, SPY_GAP = Fraction(1, 10), Fraction(3, 2), Fraction(1, 20)
B3_FIELDS = ("b3", "b3_fixed10", "b3_wide", "b3_vs_spy")
EXCESS_FIELDS = ("excess", "excess_price")

SCHEMA = "gateb_outcomes_v1"
_CATEGORIES = (O.OUT, O.UNDER, O.NEUTRAL) + EXCLUDED
_EVENTS = ("YES", "NO")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_SHA = re.compile(r"[0-9a-f]{40}")
_TICKER = re.compile(r"[A-Z][A-Z.]{0,9}")


class MeasureStopped(RuntimeError):
    """The vendor refused (limit or key): nothing from this run may be stored."""


class RecordInvalid(ValueError):
    pass


# --------------------------------------------------------------------- calendar

def next_session(cal: TradingCalendar, d: date, n: int = 1) -> date:
    while n:
        d += timedelta(days=1)
        n -= cal.is_trading_day(d)
    return d


def sessions_back(cal: TradingCalendar, last: date, n: int) -> list[date]:
    """The n consecutive sessions ending at `last`, oldest first."""
    out = [last]
    while len(out) < n:
        out.append(cal.previous_trading_day(out[-1]))
    return out[::-1]


@dataclass(frozen=True)
class Sample:
    signal: Signal
    hold: tuple[date, ...]        # E .. R (20 sessions)

    @property
    def result(self) -> date:
        return self.hold[-1]


def due_samples(signals: Iterable[Signal], cal: TradingCalendar, as_of: date) -> list[Sample]:
    out = []
    for s in signals:
        d = next_session(cal, date.fromisoformat(s.price_session))
        hold = [d]
        while len(hold) < C.HOLD_DAYS:
            hold.append(next_session(cal, hold[-1]))
        if hold[-1] <= as_of:
            out.append(Sample(s, tuple(hold)))
    return out


# ------------------------------------------------------------------ market data

class OutcomeProvider(MassiveDividendProvider):
    """Adds the two response checks of design §4.1 for daily bars: the answer must name
    the requested ticker and must state the requested split adjustment."""

    def _get_json(self, url: str) -> dict:
        data = super()._get_json(url)
        m = re.search(r"/v2/aggs/ticker/([^/]+)/range/.*[?&]adjusted=(true|false)", url)
        if m:
            if data.get("ticker") != m.group(1):
                raise ProviderError(MALFORMED_RESPONSE + ":BAR_TICKER")
            if data.get("adjusted") is not (m.group(2) == "true"):
                raise ProviderError(MALFORMED_RESPONSE + ":BAR_ADJUSTED")
        return data


@dataclass
class Series:
    """One ticker in memory. None of the amounts may be logged or stored."""
    bars: Optional[dict] = field(default=None, repr=False)      # date -> (open, close); None = failed
    dividends: Optional[dict] = field(default=None, repr=False)  # ex-date -> amount or None if unresolved
    splits: Optional[tuple] = None                               # None = split history unknown
    splits_ok: bool = False                                      # price adjustment agrees with the splits


def _fetch(call: Callable, log, code: str, ticker: str):
    try:
        return call()
    except ProviderError as exc:
        log(code, ticker=ticker, status=exc.reason.replace(" ", "_")[:64])
        if exc.reason in STOP_ALL:
            raise MeasureStopped(exc.reason) from None
        return None


def load_series(p: MassiveDividendProvider, ticker: str, start: date, as_of: date,
                splits: Optional[Sequence[SplitEvent]], log) -> Series:
    s = Series()
    r = _fetch(lambda: p.get_daily_bars(ticker, start, as_of, Basis.SPLIT_ADJUSTED),
               log, "BARS_FAILED", ticker)
    if r is not None and not r.is_partial:
        s.bars = {b.date: (Fraction(b.open), Fraction(b.close)) for b in r.bars if b.open > 0 and b.close > 0}
    if splits is not None:
        s.splits = tuple(e for e in splits if e.symbol == ticker and start < e.execution_date <= as_of)
        s.splits_ok = not s.splits
        if s.splits and s.bars is not None:
            raw = _fetch(lambda: p.get_daily_bars(ticker, start, as_of, Basis.RAW),
                         log, "RAW_BARS_FAILED", ticker)
            if raw is not None and not raw.is_partial:
                qc = check_adjustment_qc(symbol=ticker, raw=raw.bars, adjusted=r.bars, events=s.splits,
                                         raw_precision=PRICE_PRECISION, adjusted_precision=PRICE_PRECISION)
                s.splits_ok = qc.status is PriceAdjustmentQC.CONSISTENT
            log("SPLIT_IN_RANGE", ticker=ticker, status="CONSISTENT" if s.splits_ok else "UNRESOLVED")
    d = _fetch(lambda: p.get_dividends(ticker, start, as_of), log, "DIVIDENDS_FAILED", ticker)
    if d is not None:
        s.dividends = {}
        for row in d.rows:
            a = usable_amount(row, splits, as_of)
            old = s.dividends.get(row.ex_date, Fraction(0))
            s.dividends[row.ex_date] = None if a is None or old is None else old + Fraction(a)
    return s


def usable_amount(row, splits: Optional[Sequence[SplitEvent]], as_of: date) -> Optional[Decimal]:
    """The dividend on the basis of the adjusted prices, or None (§2.2: an amount whose
    split basis cannot be confirmed is not used)."""
    code, amount = resolve_amount(row, splits, as_of)
    if code != RESOLVED:
        return None
    if splits is not None and (check_split(row, splits, as_of) not in (None, VERIFIED)
                               or on_split_day(row, splits, as_of)):
        return None
    return amount


# ------------------------------------------------------------------ one sample

def _split_problem(s: Series, first: date, last: date) -> bool:
    """An unconfirmed split between two used closes (or between open_E and a close)."""
    if s.splits is None:
        return True
    return not s.splits_ok and any(first < e.execution_date <= last for e in s.splits)


def _dividends(s: Series, days: Sequence[date]) -> Optional[dict]:
    """{offset: amount} for ex-dates after days[0] up to days[-1]; None if one is unresolved."""
    if s.dividends is None:
        return None
    pos = {d: i for i, d in enumerate(days)}
    out = {}
    for ex, amount in s.dividends.items():
        if days[0] < ex <= days[-1]:
            if amount is None or ex not in pos:
                return None
            out[pos[ex]] = amount
    return out


def _hold(s: Series, days: Sequence[date]):
    """(None, open_E, closes, dividends) or (exclusion code, ...)."""
    if _split_problem(s, days[0], days[-1]):
        return SPLIT_UNRESOLVED, None, None, None
    if s.bars is None or any(d not in s.bars for d in days):
        return PRICE_UNAVAILABLE, None, None, None
    divs = _dividends(s, days)
    if divs is None:
        return DIVIDEND_UNRESOLVED, None, None, None
    return None, s.bars[days[0]][0], [s.bars[d][1] for d in days], divs


# Exact arithmetic on the numbers the vendor sent. A category is final once stored, so it
# must not depend on binary rounding at a limit. outcomes_core.py has the same formulas in
# floating point (used to check the simulation); the tests compare the two.

def total_path(closes: Sequence[Fraction], divs: dict) -> list[Fraction]:
    """V_t = c_t × F_t, reinvested at the ex-date close (§2.3); offset 0 is never in divs."""
    f, out = Fraction(1), []
    for k, c in enumerate(closes):
        f *= 1 + divs.get(k, Fraction(0)) / c
        out.append(c * f)
    return out


def excess_category(x: Fraction) -> str:
    return O.OUT if x > C.OUT_THRESHOLD else O.UNDER if x < C.UNDER_THRESHOLD else O.NEUTRAL


def max_drawdown(open_e: Fraction, path: Sequence[Fraction]) -> Fraction:
    peak, worst = open_e, Fraction(0)
    for v in path:
        peak = max(peak, v)
        worst = max(worst, 1 - v / peak)
    return worst


def return_variance(closes: Sequence[Optional[Fraction]], divs: dict) -> Optional[Fraction]:
    """Sample variance (n - 1) of the valid daily total returns (§3.1); None below 200."""
    qs = [(b + divs.get(j, 0)) / a - 1 for j, (a, b) in enumerate(zip(closes, closes[1:]), 1)
          if a is not None and b is not None]
    if len(qs) < C.VOL_MIN_RETURNS:
        return None
    n, total = len(qs), sum(qs)
    return (sum(q * q for q in qs) - total * total / n) / (n - 1)


def vol_status(var: Optional[Fraction]) -> str:
    """σ² = 252 × variance against the squared limits, so no root is taken."""
    if var is None:
        return O.VOL_UNAVAILABLE
    return O.VOL_OK if C.VOL_MIN ** 2 <= 252 * var <= C.VOL_MAX ** 2 else O.VOL_OUT_OF_RANGE


def drawdown_event(mdd: Fraction, var: Fraction, k: Fraction = Fraction(1)) -> bool:
    """MDD ≥ k × σ × √(20/252). With σ² = 252 × var this is MDD² ≥ k² × 20 × var."""
    return mdd * mdd >= k * k * C.HOLD_DAYS * var


def variance_to(s: Series, last: date, cal: TradingCalendar) -> Optional[Fraction]:
    """Variance of the 252 returns ending at S; None if a dividend or split there is open."""
    days = sessions_back(cal, last, C.VOL_WINDOW + 1)
    if s.bars is None or _split_problem(s, days[0], last):
        return None
    divs = _dividends(s, days)
    if divs is None:
        return None
    return return_variance([s.bars[d][1] if d in s.bars else None for d in days], divs)


def measure_sample(sm: Sample, stock: Series, spy: Series, cal: TradingCalendar) -> dict:
    """Codes only."""
    a, b = _hold(stock, sm.hold), _hold(spy, sm.hold)
    codes = [x[0] for x in (a, b) if x[0]]
    sell = sm.signal.direction == "SELL"
    if codes:
        code = min(codes, key=EXCLUDED.index)
        return {**dict.fromkeys(EXCESS_FIELDS, code), **dict.fromkeys(B3_FIELDS, code if sell else NOT_ASKED)}
    (_, o, closes, divs), (_, so, scloses, sdivs) = a, b
    path, spath = total_path(closes, divs), total_path(scloses, sdivs)
    out = {"excess": excess_category(path[-1] / o - spath[-1] / so),
           "excess_price": excess_category(closes[-1] / o - scloses[-1] / so)}
    if not sell:
        return {**out, **dict.fromkeys(B3_FIELDS, NOT_ASKED)}
    yes = lambda v: _EVENTS[0] if v else _EVENTS[1]  # noqa: E731
    mdd = max_drawdown(o, path)
    var = variance_to(stock, date.fromisoformat(sm.signal.price_session), cal)
    status = vol_status(var)
    out["b3"] = yes(drawdown_event(mdd, var)) if status == O.VOL_OK else status
    out["b3_fixed10"] = yes(mdd >= FIXED_MDD)
    out["b3_wide"] = yes(drawdown_event(mdd, var, WIDE_FACTOR)) if status == O.VOL_OK else status
    out["b3_vs_spy"] = yes(mdd - max_drawdown(so, spath) >= SPY_GAP)
    return out


# -------------------------------------------------------------------- all samples

def is_final(o: dict) -> bool:
    """Nothing left to measure. VOL_OUT_OF_RANGE is a measured fact, not a gap."""
    return o["excess"] not in PROVISIONAL and o["b3"] not in PROVISIONAL


def data_start(samples: Sequence[Sample], cal: TradingCalendar, earliest: date) -> date:
    first = min(sessions_back(cal, date.fromisoformat(x.signal.price_session), C.VOL_WINDOW + 1)[0]
                if x.signal.direction == "SELL" else x.hold[0] for x in samples)
    return max(first, earliest)


def request_estimate(samples: Sequence[Sample]) -> int:
    """Minimum: splits once, bars and dividends per ticker and for SPY."""
    return 1 + 2 * (len({x.signal.ticker for x in samples}) + 1) if samples else 0


def measure(p: MassiveDividendProvider, samples: Sequence[Sample], cal: TradingCalendar,
            as_of: date, log) -> list[dict]:
    """One entry per sample. Raises MeasureStopped if the vendor refuses."""
    if not samples:
        return []
    start = data_start(samples, cal, p.coverage().bars_history_start + timedelta(days=EDGE_MARGIN_DAYS))
    tickers = sorted({x.signal.ticker for x in samples})
    r = _fetch(lambda: p.get_split_events(start, as_of, tickers + [INDEX]), log, "SPLITS_FAILED", "ALL")
    splits = None if r is None or r.is_partial else r.events
    spy = load_series(p, INDEX, start, as_of, splits, log)
    out = []
    for t in tickers:
        s = load_series(p, t, start, as_of, splits, log)
        out += [entry(x, measure_sample(x, s, spy, cal)) for x in samples if x.signal.ticker == t]
    return sorted(out, key=lambda e: (e["entry_session"], e["signal_id"]))


# ------------------------------------------------------------------ stored record

def entry(sm: Sample, codes: dict) -> dict:
    s = sm.signal
    return {"signal_id": s.signal_id, "ticker": s.ticker, "direction": s.direction,
            "group": s.comparison_group, "kind": s.signal_kind, "price_session": s.price_session,
            "entry_session": sm.hold[0].isoformat(), "result_session": sm.result.isoformat(), **codes}


_ALLOWED = {
    "ticker": _TICKER.fullmatch, "direction": ("BUY", "SELL").__contains__,
    "group": (C.GROUP_HIGH, C.GROUP_ONE, C.GROUP_ZERO).__contains__, "kind": C.SIGNAL_KINDS.__contains__,
    "price_session": _DATE.fullmatch, "entry_session": _DATE.fullmatch, "result_session": _DATE.fullmatch,
    **{f: _CATEGORIES.__contains__ for f in EXCESS_FIELDS},
    **{f: (_EVENTS + EXCLUDED + (O.VOL_UNAVAILABLE, O.VOL_OUT_OF_RANGE, NOT_ASKED)).__contains__
       for f in B3_FIELDS},
}
_TOP = {"schema_version": (SCHEMA,).__contains__, "prereg_version": (C.PREREG_VERSION,).__contains__,
        "as_of": _DATE.fullmatch, "code_sha": _SHA.fullmatch, "records_head": _SHA.fullmatch}


def check_record(rec: dict) -> dict:
    """Refuses every key or value that is not on the list (no number can pass)."""
    if not isinstance(rec, dict) or set(rec) != set(_TOP) | {"samples"} or not isinstance(rec["samples"], list):
        raise RecordInvalid("RECORD_KEYS")
    for k, ok in _TOP.items():
        if type(rec[k]) is not str or not ok(rec[k]):
            raise RecordInvalid("RECORD_VALUE")
    seen = set()
    for e in rec["samples"]:
        if not isinstance(e, dict) or set(e) != set(_ALLOWED) | {"signal_id"}:
            raise RecordInvalid("SAMPLE_KEYS")
        for k, ok in _ALLOWED.items():
            if type(e[k]) is not str or not ok(e[k]):
                raise RecordInvalid("SAMPLE_VALUE")
        if e["signal_id"] != f"{e['ticker']}:{e['direction']}:{e['price_session']}" or e["signal_id"] in seen:
            raise RecordInvalid("SAMPLE_ID")
        if (e["b3"] == NOT_ASKED) != (e["direction"] == "BUY") or not e["result_session"] <= rec["as_of"]:
            raise RecordInvalid("SAMPLE_VALUE")
        seen.add(e["signal_id"])
    return rec


def make_record(entries: list[dict], as_of: date, code_sha: str, records_head: str) -> dict:
    return check_record({"schema_version": SCHEMA, "prereg_version": C.PREREG_VERSION,
                         "as_of": as_of.isoformat(), "code_sha": code_sha,
                         "records_head": records_head, "samples": entries})


def merge(records: Iterable[dict]) -> dict[str, dict]:
    """Current state per signal_id. The first measured value of each category stays;
    only the provisional codes are replaced by a later run."""
    out: dict[str, dict] = {}
    recs = sorted((check_record(r) for r in records), key=lambda r: r["as_of"])
    if len({r["as_of"] for r in recs}) != len(recs):
        raise RecordInvalid("SAME_DATE_TWICE")
    for rec in recs:
        for e in rec["samples"]:
            old = out.setdefault(e["signal_id"], dict(e))
            for k in _ALLOWED:
                if k not in EXCESS_FIELDS + B3_FIELDS:
                    if old[k] != e[k]:
                        raise RecordInvalid("SAMPLE_CHANGED")
                elif old[k] in PROVISIONAL:
                    old[k] = e[k]
    return out
