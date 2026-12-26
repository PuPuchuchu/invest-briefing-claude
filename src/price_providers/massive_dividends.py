"""
Cash dividends from Massive (GET /stocks/v1/dividends) for Gate B (G4-1).

A subclass of the existing provider: same auth modes, rate limit, redirect and
pagination rules; massive.py itself is unchanged. The daily briefing does not
import this module.

Documented basis (read 2026-12-26):
  * filters ticker, ex_dividend_date.gte/.lte; limit max 5000; sort takes
    `column.asc`; pagination through next_url; status enum OK; `results` holds
    the rows (no documented count field).
  * cash_amount is the amount paid per share on the day;
    split_adjusted_cash_amount is the same payment on today's share basis and
    applies only splits that have already executed.
  * every Stocks plan includes the endpoint; Basic sees the last two years.

An empty complete response means "no dividends". Every failure raises
ProviderError, so a failed fetch can never look like "no dividends". Amounts
stay in memory; no reason code ever contains a value.
"""

from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from fractions import Fraction
from typing import Iterable, Optional

from src.price.provider import ProviderError
from src.price.schema import Basis, SplitEvent
from src.price_providers.massive import (
    BAR_STATUSES, MALFORMED_RESPONSE, MassivePriceProvider, _to_decimal,
)

DIVIDEND_STATUSES = ("OK",)
CASH_TYPES = ("recurring", "special", "supplemental", "irregular")
DISTRIBUTION_TYPES = CASH_TYPES + ("unknown",)
# Fields the Gate B rule needs in every row (the probe reports how often each is absent).
RULE_FIELDS = ("id", "ticker", "ex_dividend_date", "currency", "distribution_type",
               "cash_amount", "split_adjusted_cash_amount")
_ISO = re.compile(r"\d{4}-\d{2}-\d{2}")

# Results of resolve_amount(). Everything except RESOLVED means DIVIDEND_UNRESOLVED.
RESOLVED = "RESOLVED"
CURRENCY = "CURRENCY"
TYPE_UNKNOWN = "TYPE_UNKNOWN"
AMOUNT_MISSING = "AMOUNT_MISSING"
AMOUNT_CONFLICT = "AMOUNT_CONFLICT"
SPLIT_BASIS = "SPLIT_BASIS"
SPLIT_HISTORY = "SPLIT_HISTORY"
UNRESOLVED_CODES = (CURRENCY, TYPE_UNKNOWN, AMOUNT_MISSING, AMOUNT_CONFLICT,
                    SPLIT_BASIS, SPLIT_HISTORY)

# Results of check_split(): is the adjusted amount backed by cash_amount and the split
# ratios? Separate from resolve_amount(), which only decides which amount to use.
VERIFIED = "VERIFIED"
UNVERIFIABLE = "UNVERIFIABLE"
INCONSISTENT = "INCONSISTENT"
SPLIT_CHECKS = (VERIFIED, UNVERIFIABLE, INCONSISTENT)
# The vendor documents no rounding rule, so this is an allowed interval, not a check of
# how the vendor rounds: a value that is not exactly equal must lie within half a unit
# of its own last decimal (the exact half included, in both directions), and only from
# 4 decimals on. A truncated value can fall outside and is then INCONSISTENT.
# Amounts are parsed from the JSON text straight into Decimal, so the decimals are the
# ones sent (0.1 has 1, 0.1000 has 4). More than 10 decimals are compared at 10, because
# a sender that computes in binary floating point can be off in the last digits.
MIN_DECIMALS, MAX_DECIMALS = 4, 10


@dataclass(frozen=True)
class CashDividend:
    ticker: str
    ex_date: date
    distribution_type: str
    currency: Optional[str]
    cash_amount: Optional[Decimal] = field(repr=False)          # never shown
    split_adjusted: Optional[Decimal] = field(repr=False)


@dataclass(frozen=True)
class DividendsResponse:
    ticker: str
    start: date
    end: date
    rows: tuple[CashDividend, ...] = field(repr=False)
    missing: dict[str, int]          # RULE_FIELDS -> rows without the field


def _amount(v: object) -> Optional[Decimal]:
    if v is None:
        return None
    d = _to_decimal(v, "DIVIDEND_AMOUNT")
    if not d.is_finite() or d < 0:
        raise ProviderError(MALFORMED_RESPONSE + ":DIVIDEND_AMOUNT")
    return d


def _parse(rows: list[dict], ticker: str, start: date, end: date) -> DividendsResponse:
    out, seen = [], set()
    missing = {f: sum(1 for r in rows if r.get(f) is None) for f in RULE_FIELDS}
    for r in rows:
        if r.get("ticker") != ticker:
            raise ProviderError(MALFORMED_RESPONSE + ":DIVIDEND_TICKER")
        raw = r.get("ex_dividend_date")
        if not isinstance(raw, str) or not _ISO.fullmatch(raw):
            raise ProviderError(MALFORMED_RESPONSE + ":DIVIDEND_EX_DATE")
        try:
            ex = date.fromisoformat(raw)
        except ValueError:
            raise ProviderError(MALFORMED_RESPONSE + ":DIVIDEND_EX_DATE") from None
        if not start <= ex <= end:
            raise ProviderError(MALFORMED_RESPONSE + ":DIVIDEND_RANGE")
        rid = r.get("id")
        if not isinstance(rid, str) or not rid:
            raise ProviderError(MALFORMED_RESPONSE + ":DIVIDEND_ID")
        if rid in seen:
            raise ProviderError(MALFORMED_RESPONSE + ":DIVIDEND_DUPLICATE")
        seen.add(rid)
        kind, cur = r.get("distribution_type"), r.get("currency")
        if kind not in DISTRIBUTION_TYPES:
            raise ProviderError(MALFORMED_RESPONSE + ":DIVIDEND_TYPE")
        if cur is not None and not isinstance(cur, str):
            raise ProviderError(MALFORMED_RESPONSE + ":DIVIDEND_CURRENCY")
        out.append(CashDividend(ticker, ex, kind, cur, _amount(r.get("cash_amount")),
                                _amount(r.get("split_adjusted_cash_amount"))))
    out.sort(key=lambda d: d.ex_date)
    return DividendsResponse(ticker, start, end, tuple(out), missing)


def resolve_amount(div: CashDividend, splits: Optional[Iterable[SplitEvent]],
                   as_of: date) -> tuple[str, Optional[Decimal]]:
    """Engine design v1.2 §4.2: the per-share amount on the basis of split-adjusted
    prices, or the reason why it cannot be determined.

    `splits` are the ticker's split events from the ex-date to as_of, or None if
    that history could not be verified. Splits after as_of are only announced and
    are ignored. A split executed on the ex-date itself leaves the basis of
    cash_amount unclear, so cash_amount alone is not used then.
    """
    if div.currency != "USD":
        return CURRENCY, None
    if div.distribution_type not in CASH_TYPES:
        return TYPE_UNKNOWN, None
    cash, adj = div.cash_amount, div.split_adjusted
    done = None if splits is None else [s for s in splits if s.symbol == div.ticker
                                        and div.ex_date <= s.execution_date <= as_of]
    if adj is not None:
        if done is not None and any(s.execution_date > div.ex_date for s in done):
            return RESOLVED, adj
        if cash is None:
            return AMOUNT_MISSING, None
        if adj == cash:
            return RESOLVED, adj
        return (SPLIT_HISTORY if done is None else AMOUNT_CONFLICT), None
    if cash is None:
        return AMOUNT_MISSING, None
    if done is None:
        return SPLIT_HISTORY, None
    if done:
        return SPLIT_BASIS, None
    return RESOLVED, cash


def check_split(div: CashDividend, splits: Iterable[SplitEvent],
                as_of: date) -> Optional[str]:
    """One of SPLIT_CHECKS for a dividend that has a split after its ex-date (executed
    by as_of), None if there is no such split. Exact rational arithmetic."""
    later = [s for s in splits if s.symbol == div.ticker
             and div.ex_date < s.execution_date <= as_of]
    if not later:
        return None
    if div.cash_amount is None or div.split_adjusted is None:
        return UNVERIFIABLE
    want = Fraction(div.cash_amount)
    for s in later:
        want *= Fraction(s.split_from) / Fraction(s.split_to)
    off = abs(Fraction(div.split_adjusted) - want)
    decimals = -div.split_adjusted.as_tuple().exponent
    rounded = decimals >= MIN_DECIMALS and off <= Fraction(1, 2 * 10 ** min(decimals, MAX_DECIMALS))
    return VERIFIED if off == 0 or rounded else INCONSISTENT


def on_split_day(div: CashDividend, splits: Iterable[SplitEvent], as_of: date) -> bool:
    """Ex-date equal to a split's execution date: the vendor documents no basis for it."""
    return any(s.symbol == div.ticker and s.execution_date == div.ex_date <= as_of
               for s in splits)


class MassiveDividendProvider(MassivePriceProvider):
    def dividends_url(self, ticker: str, start: date, end: date) -> str:
        return f"{self._base}/stocks/v1/dividends?" + urllib.parse.urlencode([
            ("ticker", ticker), ("ex_dividend_date.gte", start.isoformat()),
            ("ex_dividend_date.lte", end.isoformat()),
            ("sort", "ex_dividend_date.asc"), ("limit", "5000")])

    def get_dividends(self, ticker: str, start: date, end: date) -> DividendsResponse:
        """All cash dividends with an ex-date in [start, end], or ProviderError."""
        rows, complete = self._paged(self.dividends_url(ticker, start, end),
                                     statuses=DIVIDEND_STATUSES, allow_omitted_results=False)
        if not complete:
            raise ProviderError("TOO_MANY_PAGES")
        return _parse(rows, ticker, start, end)

    def count_bars(self, symbol: str, start: date, end: date) -> int:
        """Number of daily bars the plan returns for a window. Rows are not parsed, so
        this also works for dates outside the project calendar (history-depth check)."""
        rows, complete = self._paged(
            self.bars_url(symbol, start, end, Basis.SPLIT_ADJUSTED), statuses=BAR_STATUSES,
            allow_omitted_results=True, require_results_count=True)
        if not complete:
            raise ProviderError("TOO_MANY_PAGES")
        return len(rows)
