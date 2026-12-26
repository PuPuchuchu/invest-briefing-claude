"""G4-1 data probe (engine design v1.2 §9): can Gate B get the data it needs?

Answers three questions with counts, codes and dates only (never a price, an
amount or a return):
  1. Dividends: does every ticker answer, are the fields of the rule present, do
     known payers have records, how many records can be resolved (§4.2)?
  2. Price history: do daily bars reach back to the volatility window of the first
     signal, without missing sessions?
  3. History limit: does the plan really stop about two years back, and until when
     can the first sample still be measured?

PROBE_PASS means that the data can be fetched and that every dividend before a split
agrees with the split ratio. It does not prove every amount: a dividend whose ex-date
is a split day is counted as ON_SPLIT_DAY and does not affect the result, so with
ON_SPLIT_DAY > 0 those amounts are still unconfirmed.

It judges nothing about signals or outcomes and writes no file.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Callable, Optional, Sequence

from src.price.calendar import TradingCalendar
from src.price.provider import ProviderError
from src.price.schema import Basis
from src.price_providers.massive import AUTH_FAILED, KEY_MISSING, RATE_LIMITED
from src.price_providers.massive_dividends import (
    RESOLVED, RULE_FIELDS, SPLIT_CHECKS, UNRESOLVED_CODES, VERIFIED, MassiveDividendProvider,
    check_split, on_split_day, resolve_amount,
)

INDEX = "SPY"
KNOWN_PAYERS = ("AAPL", "JPM", "MSFT", "SPY")
FIRST_SESSION = date(2026, 12, 15)          # base record of Gate B (supplement 1, section 2)
VOL_RETURNS = 252                           # §3.1: 252 returns ending at S need 253 closes
MARGIN_SESSIONS = 260                       # design §9: E − 260 sessions
EDGE_MARGIN_DAYS = 7                        # stay clear of the plan's history limit
STOP_ALL = (RATE_LIMITED, KEY_MISSING)      # never keep calling after these

OK, FAIL = "PROBE_PASS", "PROBE_FAIL"


@dataclass(frozen=True)
class Plan:
    as_of: date
    tickers: tuple[str, ...]
    edge: date                  # first day of the documented two-year window
    data_start: date            # where the probe starts reading (edge + margin)
    need_start: date            # first close needed by the first signal's σ
    margin_start: date          # same with the design margin
    measurable_until: date      # last day on which need_start is still inside two years


def _back(cal: TradingCalendar, d: date, n: int) -> date:
    for _ in range(n):
        d = cal.previous_trading_day(d)
    return d


def _years(d: date, n: int) -> date:
    try:
        return d.replace(year=d.year + n)
    except ValueError:                      # 29 February
        return d.replace(year=d.year + n, day=28)


def make_plan(as_of: date, universe: Sequence[str], cal: TradingCalendar) -> Plan:
    names = tuple(sorted(set(universe) | {INDEX}))
    entry = FIRST_SESSION + timedelta(days=1)
    while not cal.is_trading_day(entry):
        entry += timedelta(days=1)
    need = _back(cal, FIRST_SESSION, VOL_RETURNS)
    edge = _years(as_of, -2) + timedelta(days=1)
    return Plan(as_of, names, edge, edge + timedelta(days=EDGE_MARGIN_DAYS), need,
                _back(cal, entry, MARGIN_SESSIONS), _years(need, 2) - timedelta(days=1))


def request_estimate(plan: Plan) -> int:
    """Minimum: one dividend and one bar request per ticker, one split list, two depth
    checks. Further pages add requests; the last log line has the actual number."""
    return 2 * len(plan.tickers) + 3


def _sessions(cal: TradingCalendar, a: date, b: date) -> list[date]:
    return [a + timedelta(days=i) for i in range((b - a).days + 1)
            if cal.is_trading_day(a + timedelta(days=i))]


def _code(exc: ProviderError) -> str:
    return exc.reason.replace(" ", "_")[:64]


def run_probe(p: MassiveDividendProvider, cal: TradingCalendar, plan: Plan,
              log: Callable[..., object]) -> bool:
    """Runs all checks, logs codes, counts and dates, returns True if everything passed."""
    log("PROBE_START", as_of=plan.as_of.isoformat(), tickers=len(plan.tickers),
        requests_min=request_estimate(plan))
    a = _dividends(p, plan, log)
    b = None if a is None else _history(p, cal, plan, log)
    if a is not None and b is not None:
        _depth(p, plan, log)
    passed = bool(a) and bool(b)
    log(OK if passed else FAIL, dividends=_word(a), history=_word(b), requests=p.request_count)
    return passed


def _word(x: Optional[bool]) -> str:
    return {True: "PASS", False: "FAIL", None: "STOPPED"}[x]


def _stopped(exc: ProviderError, log, stage: str) -> bool:
    if exc.reason in STOP_ALL:
        log("PROBE_STOPPED", stage=stage, reason=_code(exc))
        return True
    return False


def _dividends(p, plan, log) -> Optional[bool]:
    splits = None
    try:
        r = p.get_split_events(plan.data_start, plan.as_of, plan.tickers)
        splits = None if r.is_partial else r.events
        log("SPLITS", status="PARTIAL" if r.is_partial else "OK", events=len(r.events))
    except ProviderError as exc:
        log("SPLITS", status=_code(exc))
        if _stopped(exc, log, "splits"):
            return None
    good = splits is not None
    year_ago = _years(plan.as_of, -1)
    total = {c: 0 for c in (RESOLVED,) + UNRESOLVED_CODES}
    missing = {f: 0 for f in RULE_FIELDS}
    checks = {c: 0 for c in SPLIT_CHECKS}
    rows = split_day = denied = failed = 0
    for t in plan.tickers:
        try:
            r = p.get_dividends(t, plan.data_start, plan.as_of)
        except ProviderError as exc:
            good, failed = False, failed + 1
            log("DIVIDENDS", ticker=t, status=_code(exc))
            if _stopped(exc, log, "dividends"):
                return None
            denied += exc.reason == AUTH_FAILED
            if denied >= 2:                 # endpoint not available to this key: stop here
                log("DIVIDENDS_DENIED", ticker=t)
                return False
            continue
        n = {c: 0 for c in total}
        for d in r.rows:
            n[resolve_amount(d, splits, plan.as_of)[0]] += 1
            if splits is not None:
                c = check_split(d, splits, plan.as_of)
                if c:
                    checks[c] += 1
                split_day += on_split_day(d, splits, plan.as_of)
        for c in total:
            total[c] += n[c]
        for f in missing:
            missing[f] += r.missing[f]
        rows += len(r.rows)
        recent = sum(d.ex_date >= year_ago for d in r.rows)
        log("DIVIDENDS", ticker=t, status="OK", rows=len(r.rows), last_year=recent,
            resolved=n[RESOLVED], first=r.rows[0].ex_date.isoformat() if r.rows else "NONE")
        if t in KNOWN_PAYERS and not recent:
            good = False
            log("KNOWN_PAYER_EMPTY", ticker=t)
    log("DIVIDENDS_TOTAL", rows=rows, failed_tickers=failed, **total)
    log("DIVIDENDS_MISSING_FIELDS", **missing)
    # rows before a split must all be VERIFIED; rows on a split day are only reported
    log("DIVIDENDS_SPLIT_CHECK", ON_SPLIT_DAY=split_day, **checks)
    return good and total[RESOLVED] == rows and checks[VERIFIED] == sum(checks.values())


def _history(p, cal, plan, log) -> Optional[bool]:
    good = True
    want = _sessions(cal, plan.need_start, plan.as_of)
    for t in plan.tickers:
        try:
            r = p.get_daily_bars(t, plan.margin_start, plan.as_of, Basis.SPLIT_ADJUSTED)
        except ProviderError as exc:
            good = False
            log("BARS", ticker=t, status=_code(exc))
            if _stopped(exc, log, "bars"):
                return None
            continue
        have = {b.date for b in r.bars}
        # the newest session may not be published yet; every earlier one must be there
        gaps = sum(d not in have for d in want[:-1])
        window = [d for d in want if d <= FIRST_SESSION]
        returns = sum(x in have and y in have for x, y in zip(window, window[1:]))
        ok = gaps == 0 and returns == VOL_RETURNS and not r.is_partial
        good = good and ok
        log("BARS", ticker=t, status="OK" if ok else "INCOMPLETE",
            first=r.actual_start.isoformat() if r.bars else "NONE",
            last=r.actual_end.isoformat() if r.bars else "NONE",
            missing_sessions=gaps, first_signal_returns=returns)
    log("BARS_NEEDED", from_date=plan.need_start.isoformat(),
        margin_from=plan.margin_start.isoformat())
    return good


def _depth(p, plan, log) -> None:
    """Information only: windows just inside and just outside the two-year limit."""
    edge = plan.edge
    for name, a, b in (("inside", edge + timedelta(days=5), edge + timedelta(days=25)),
                       ("outside", edge - timedelta(days=35), edge - timedelta(days=15))):
        try:
            log("HISTORY_LIMIT", window=name, from_date=a.isoformat(), to_date=b.isoformat(),
                bars=p.count_bars(INDEX, a, b))
        except ProviderError as exc:
            log("HISTORY_LIMIT", window=name, status=_code(exc))
            if exc.reason in STOP_ALL:
                return
    log("FIRST_SAMPLE_MEASURABLE_UNTIL", date=plan.measurable_until.isoformat())
