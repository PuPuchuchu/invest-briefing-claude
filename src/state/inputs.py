"""Read-only adapters: existing batch / price outputs -> StateInputs.

Contract (design v1.2 §2, checked against ``main`` 5aae7c1):

* SEC ``summary.json``: ``records[]`` with ``ticker``, ``quality``
  (``status``, ``score``), ``growth.components.<metric>`` (``status``,
  ``value``, ``period_end``) and optional ``growth_comparability``.
* Ticker JSON ``<TICKER>.json``: ``stages.quality.quality.periods``
  (``flow_period_end`` -- an annual FY flow end, ``cash_as_of``,
  ``debt_as_of``, ``flow_inputs_consistent``, ``balance_dates_consistent``).
* Price result JSON: ``results[]`` with ``ticker``, ``facts[]``,
  ``status.corporate_action``, ``freshness.{status, actual_session}``;
  failed tickers carry ``error`` instead.

Anything that does not match is left unknown and recorded as
``INPUT_CONTRACT_MISMATCH:<field>``; nothing is guessed or converted.
"""
from __future__ import annotations

from typing import Any, Iterable, Mapping, Optional

from dataclasses import replace

from . import constants as C
from .investment_state import StateInputs, read_breadth, read_trend, regime_rule


def _get(obj: Any, *path: str) -> Any:
    for key in path:
        if not isinstance(obj, Mapping):
            return None
        obj = obj.get(key)
    return obj


def index_summary(summary: Any) -> dict[str, Mapping]:
    records = _get(summary, "records")
    out: dict[str, Mapping] = {}
    if isinstance(records, list):
        for rec in records:
            t = _get(rec, "ticker")
            if isinstance(t, str):
                out[t] = rec
    return out


def index_price_results(price_files: Iterable[Any]) -> dict[str, Mapping]:
    out: dict[str, Mapping] = {}
    for doc in price_files:
        results = _get(doc, "results")
        if not isinstance(results, list):
            continue
        for r in results:
            t = _get(r, "ticker")
            if isinstance(t, str):
                out[t] = r
    return out


def build_inputs(ticker: str, evaluation_date: str, summary_record: Optional[Mapping],
                 ticker_json: Optional[Mapping], price_result: Optional[Mapping]) -> StateInputs:
    extra: list[str] = []

    # ---- price ----
    price_present = isinstance(price_result, Mapping) and "error" not in price_result
    facts: dict[str, Mapping] = {}
    fresh = False
    ca = None
    session = None
    if price_present:
        raw_facts = price_result.get("facts")
        if isinstance(raw_facts, list):
            for fct in raw_facts:
                name = _get(fct, "metric")
                if isinstance(name, str):
                    facts[name] = fct
        else:
            extra.append("INPUT_CONTRACT_MISMATCH:price.facts")
        fstatus = _get(price_result, "freshness", "status")
        if not isinstance(fstatus, str):
            extra.append("INPUT_CONTRACT_MISMATCH:price.freshness")
        fresh = fstatus == "FRESH"
        ca = _get(price_result, "status", "corporate_action")
        if not isinstance(ca, str):
            extra.append("INPUT_CONTRACT_MISMATCH:price.corporate_action")
            ca = None
        session = _get(price_result, "freshness", "actual_session")

    # ---- fundamentals ----
    q_status = q_score = None
    comps = None
    gcd = None
    if isinstance(summary_record, Mapping) and summary_record.get("status") == "OK":
        q = summary_record.get("quality")
        if isinstance(q, Mapping):
            q_status, q_score = q.get("status"), q.get("score")
        g = _get(summary_record, "growth", "components")
        if isinstance(g, Mapping):
            comps = g
        elif summary_record.get("growth") is not None:
            extra.append("INPUT_CONTRACT_MISMATCH:growth.components")
        gcd = _get(summary_record, "growth_comparability", "revenue_cagr_3y", "status")
    periods = _get(ticker_json, "stages", "quality", "quality", "periods")
    flow_end = cash_as_of = debt_as_of = flow_consistent = balance_consistent = None
    if isinstance(periods, Mapping):
        flow_end = periods.get("flow_period_end")
        cash_as_of = periods.get("cash_as_of")
        debt_as_of = periods.get("debt_as_of")
        flow_consistent = periods.get("flow_inputs_consistent")
        balance_consistent = periods.get("balance_dates_consistent")
    elif q_status == "OK" and ticker_json is not None:
        extra.append("INPUT_CONTRACT_MISMATCH:quality.periods")

    return StateInputs(
        ticker=ticker, evaluation_date=evaluation_date,
        price_present=price_present, price_fresh=fresh, corporate_action=ca,
        price_session=session if isinstance(session, str) else None,
        pe_ttm=facts.get("PE_TTM"), pe_fy=facts.get("PE_FY"),
        sma50_pct=facts.get("PRICE_VS_SMA50_PCT"), sma200_pct=facts.get("PRICE_VS_SMA200_PCT"),
        rsi=facts.get("RSI_14D"),
        quality_status=q_status, quality_score=q_score,
        quality_flow_period_end=flow_end, quality_cash_as_of=cash_as_of,
        quality_debt_as_of=debt_as_of,
        quality_flow_inputs_consistent=flow_consistent,
        quality_balance_dates_consistent=balance_consistent,
        growth_components=comps, gcd_status=gcd if isinstance(gcd, str) else None,
        extra_reasons=tuple(extra),
    )


def _fresh_trend(result: Any) -> str:
    if not isinstance(result, Mapping) or "error" in result:
        return "UNKNOWN"
    if _get(result, "freshness", "status") != "FRESH":
        return "UNKNOWN"
    facts = {f.get("metric"): f for f in (result.get("facts") or []) if isinstance(f, Mapping)}
    return read_trend(facts.get("PRICE_VS_SMA50_PCT"), facts.get("PRICE_VS_SMA200_PCT"))


def compute_regime(index_result: Optional[Mapping],
                   universe_results: Mapping[str, Mapping]) -> dict:
    """P6 v1: index (SPY) trend + breadth of the universe's fresh trends."""
    index_trend = _fresh_trend(index_result)
    breadth = read_breadth([_fresh_trend(r) for t, r in sorted(universe_results.items())
                            if t != C.REGIME_TICKER])
    rid, regime = regime_rule(index_trend, breadth)
    return {"regime": regime, "regime_rule_id": rid, "regime_index_trend": index_trend,
            "regime_breadth": breadth}


def with_regime(inp: StateInputs, regime: Mapping) -> StateInputs:
    return replace(inp, **regime)
