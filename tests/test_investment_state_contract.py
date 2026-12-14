"""Producer-consumer contract: real price-engine results -> Investment State.

Regression for the 2026-12-14 manual run, where every fact value arrived as
a decimal string (src.price.result._round) and was rejected as a contract
mismatch. These tests build results with the real `build_result` and a JSON
round-trip, exactly as scripts/run_price_briefing.py prints them.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timezone
from decimal import Decimal

from src.price.freshness import FreshnessResult
from src.price.result import ProviderMetadata, StatusBlock, build_result
from src.price.schema import (AdjustedPriceStatus, CalcStatus, CorporateActionStatus,
                              Freshness, Interpretability, MetricResult, PriceAdjustmentQC,
                              RawPriceStatus, ShareCountStatus)
from src.state import investment_state as S
from src.state.inputs import build_inputs, compute_regime, index_price_results, with_regime
from src.state.record import validate_state

from tests.test_investment_state_record import TICKER_JSON, summary_doc

M = Interpretability.MEANINGFUL


def engine_result(ticker="AAA", *, rsi="55.0", sma50="3.00", sma200="10.00", pe_ttm="20.00",
                  pe_fy="22.00", pe_interp=M, ca=CorporateActionStatus.NO_EVENT_VERIFIED):
    def m(name, value, interp=None, status=CalcStatus.OK):
        return MetricResult(name, status, None if value is None else Decimal(value), interp)
    metrics = {
        "RSI_14D": m("RSI_14D", rsi),
        "PRICE_VS_SMA50_PCT": m("PRICE_VS_SMA50_PCT", sma50),
        "PRICE_VS_SMA200_PCT": m("PRICE_VS_SMA200_PCT", sma200),
        "PRICE_VS_SMA40W_PCT": m("PRICE_VS_SMA40W_PCT", "9.00"),
        "PE_TTM": m("PE_TTM", pe_ttm if pe_interp is M else None, pe_interp),
        "PE_FY": m("PE_FY", pe_fy if pe_interp is M else None, pe_interp),
        "EPS_TTM": m("EPS_TTM", None, M),
        "EPS_FY": m("EPS_FY", None, M),
    }
    res = build_result(
        ticker=ticker, evaluation_date=date(2026, 12, 14), metrics=metrics,
        statuses=StatusBlock(ca, PriceAdjustmentQC.CONSISTENT, ShareCountStatus.NOT_AVAILABLE,
                             RawPriceStatus.OK, AdjustedPriceStatus.OK),
        freshness=FreshnessResult(Freshness.FRESH, date(2026, 12, 11), date(2026, 12, 11), None),
        provider=ProviderMetadata("massive", "v1", "split", date(2026, 12, 11),
                                  datetime(2026, 12, 14, 7, 0, tzinfo=timezone.utc)),
        config_version="t", extra_limitations=())
    return json.loads(json.dumps(res))          # exactly what the runner prints


def test_engine_serializes_values_as_strings():
    r = engine_result()
    vals = {f["metric"]: f["value"] for f in r["facts"]}
    assert vals["RSI_14D"] == "55.0" and isinstance(vals["PE_TTM"], str)


def test_engine_result_flows_without_contract_mismatch():
    summ = {r["ticker"]: r for r in summary_doc()["records"]}
    st = S.evaluate(build_inputs("AAA", "2026-12-14", summ["AAA"], TICKER_JSON, engine_result()))
    assert not any(r.startswith("INPUT_CONTRACT_MISMATCH") for r in st["confidence"]["reasons"])
    assert st["status"] == "EVALUATED"
    assert st["pillars"]["trend"]["raw_state"] == "UP"
    assert st["pillars"]["rsi"]["raw_state"] == "NORMAL"
    assert st["pillars"]["valuation"]["raw_state"] == "ATTRACTIVE"
    validate_state(st)


def test_negative_and_boundary_strings():
    summ = {r["ticker"]: r for r in summary_doc()["records"]}
    st = S.evaluate(build_inputs("AAA", "2026-12-14", summ["AAA"], TICKER_JSON,
                                 engine_result(sma50="-2.12", sma200="-9.61", rsi="30.0")))
    assert st["pillars"]["trend"]["raw_state"] == "DOWN" and st["pillars"]["rsi"]["raw_state"] == "OVERSOLD"


def test_not_meaningful_pe_from_engine():
    summ = {r["ticker"]: r for r in summary_doc()["records"]}
    st = S.evaluate(build_inputs("AAA", "2026-12-14", summ["AAA"], TICKER_JSON,
                                 engine_result(pe_interp=Interpretability.NOT_MEANINGFUL)))
    assert st["pillars"]["valuation"]["raw_state"] == "NOT_EVALUABLE"


def test_regime_from_engine_results():
    universe = {f"T{i}": engine_result(f"T{i}") for i in range(12)}
    rg = compute_regime(engine_result("SPY"), index_price_results([{"results": list(universe.values())}]))
    assert rg == {"regime": "RISK_ON", "regime_rule_id": "RG-03", "regime_index_trend": "UP",
                  "regime_breadth": "UP"}
    summ = {r["ticker"]: r for r in summary_doc()["records"]}
    st = S.evaluate(with_regime(build_inputs("AAA", "2026-12-14", summ["AAA"], TICKER_JSON,
                                             engine_result()), rg))
    assert not any(r.startswith("REGIME_UNAVAILABLE") for r in st["confidence"]["reasons"])


def test_fact_decimal_rejects_non_engine_text():
    for bad in ("1e5", "NaN", "inf", " 1.0", "1,000", "", "+1.0", True):
        assert S.fact_decimal(bad) is None
    assert S.fact_decimal("-0.50") == Decimal("-0.50") and S.fact_decimal(12) == Decimal(12)
