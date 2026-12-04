import json
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal as D
from pathlib import Path

import pytest

from src.price.adjustment_qc import check_adjustment_qc
from src.price.calendar import TradingCalendar, midnight_et_after_session
from src.price.corporate_actions import assess_corporate_actions
from src.price.freshness import assess_freshness
from src.price.interpret import interpret
from src.price.momentum import compute_momentum
from src.price.result import ALLOWED_FACTS, ProviderMetadata, StatusBlock, build_result
from src.price.schema import (
    AdjustedPriceStatus, Basis, CalcStatus, CaptureClass, MetricResult,
    NormalizedBar, PriceDataValidationError, ProviderCoverage, RawPriceStatus,
    Reason, SCHEMA_VERSION, ShareCountStatus, SplitEventsResponse,
)
from src.price.valuation import (
    NI_CONCEPT_COMMON, SCOPE_CONSOLIDATED_NO_DIMENSION, ClassPriceInput,
    ClassSharesInput, NiTtmInput, TtmQuarter, compute_pe_ttm,
)

QS = tuple(TtmQuarter(fy, fq, s, e, D(30864), NI_CONCEPT_COMMON, "USD",
                      SCOPE_CONSOLIDATED_NO_DIMENSION, date(2026, 10, 30),
                      accession=f"acc-{fy}-{fq}", entity_id="CIK1")
           for fy, fq, s, e in ((2025, 4, date(2025, 10, 1), date(2025, 12, 31)),
                                (2026, 1, date(2026, 1, 1), date(2026, 3, 31)),
                                (2026, 2, date(2026, 4, 1), date(2026, 6, 30)),
                                (2026, 3, date(2026, 7, 1), date(2026, 9, 30))))

MARKER = "987654.321"          # synthetic marker price -- must never leak
TS = datetime(2026, 11, 24, 5, 10, tzinfo=timezone.utc)
CAL = TradingCalendar(holidays=frozenset())
COV = ProviderCoverage("synthetic", SCHEMA_VERSION, date(2024, 11, 1),
                       date(2024, 11, 1), "DOCUMENTED", date(2026, 11, 23))


def weekdays_until(end, n):
    out, d = [], end
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return list(reversed(out))


def marker_bars(basis, days):
    out = []
    for i, d in enumerate(days):
        c = D(MARKER) + D(i % 5)
        out.append(NormalizedBar(d, c, c, c, c, 7, basis, "synthetic", TS))
    return out


def pipeline(extra=None):
    days = weekdays_until(date(2026, 11, 23), 260)
    raw = marker_bars(Basis.RAW, days)
    adj = marker_bars(Basis.SPLIT_ADJUSTED, days)
    qc = check_adjustment_qc(symbol="AAA", raw=raw, adjusted=adj, events=[],
                             raw_precision=D("0.001"), adjusted_precision=D("0.001"))
    ca = assess_corporate_actions(symbol="AAA", window_start=days[0],
                                  window_end=days[-1],
                                  response=SplitEventsResponse(days[0], days[-1], (),
                                                               "synthetic", SCHEMA_VERSION,
                                                               TS, False),
                                  fetch_failed=False,
                                  qc=qc, coverage=COV)
    metrics = compute_momentum(adjusted_bars=adj, adjusted_status=AdjustedPriceStatus.OK,
                               corporate_actions=ca, qc=qc, calendar=CAL,
                               as_of_session=days[-1])
    d0 = days[-1]
    metrics["PE_TTM"] = compute_pe_ttm(
        prices=[ClassPriceInput("A", raw[-1].close, RawPriceStatus.OK, d0)],
        shares=[ClassSharesInput("A", D(1000), ShareCountStatus.OK,
                                 date(2026, 10, 20), date(2026, 10, 30), d0)],
        class_mapping_resolved=True, corporate_actions=ca,
        ni_ttm=NiTtmInput(D(123456), (NI_CONCEPT_COMMON,), "USD", date(2025, 10, 1),
                          date(2026, 9, 30), date(2026, 10, 30),
                          SCOPE_CONSOLIDATED_NO_DIMENSION, "COMMON_STOCKHOLDERS", QS,
                          entity_id="CIK1"),
        price_session=d0)
    fr = assess_freshness(calendar=CAL, now_utc=TS, latest_bar_date=d0,
                          availability_rule=midnight_et_after_session)
    statuses = StatusBlock(ca.status, qc.status, ShareCountStatus.OK,
                           RawPriceStatus.OK, AdjustedPriceStatus.OK)
    meta = ProviderMetadata("synthetic", SCHEMA_VERSION,
                            "SPLIT_ONLY(provider adjusted=true)", d0, TS)
    metrics.update(extra or {})
    return build_result(ticker="AAA", evaluation_date=date(2026, 11, 24),
                        metrics=metrics, statuses=statuses, freshness=fr,
                        provider=meta, config_version="cfg-test")


def test_result_shape_and_capture_class():
    r = pipeline()
    assert r["capture_class"] == CaptureClass.EPHEMERAL_ONLY.value
    assert set(r) >= {"facts", "status", "freshness", "limitations", "validation",
                      "reason_codes", "provider", "calculation_version",
                      "config_version"}
    # G6 extended the allowlist (PE_FY, EPS_TTM, EPS_FY); this pipeline emits
    # the five original metrics, all of which must be allowed.
    assert {f["metric"] for f in r["facts"]} <= set(ALLOWED_FACTS)
    assert {"PE_FY", "EPS_TTM", "EPS_FY", "PE_TTM"} <= set(ALLOWED_FACTS)
    assert r["validation"]["data_success"] is True
    pe_fact = [f for f in r["facts"] if f["metric"] == "PE_TTM"][0]
    assert pe_fact["calc_status"] == "OK" and pe_fact["value"] is not None
    json.dumps(r)  # serialisable


def test_no_ohlcv_or_price_level_fields():
    text = json.dumps(pipeline())
    for forbidden in ('"open"', '"high"', '"low"', '"close"', '"volume"', '"bars"',
                      "SMA_50D\"", "SMA_200D\"", '"raw_close"'):
        assert forbidden not in text


def test_disallowed_fact_rejected():
    with pytest.raises(ValueError):
        build_result(ticker="AAA", evaluation_date=date(2026, 11, 24),
                     metrics={"CLOSE": MetricResult("CLOSE", CalcStatus.OK, D(1))},
                     statuses=StatusBlock(*([None] * 5)), freshness=None,
                     provider=None, config_version="x")


def test_marker_does_not_leak_anywhere(caplog, capsys):
    caplog.set_level("DEBUG")
    r = pipeline()
    lines = interpret(r)
    with pytest.raises(PriceDataValidationError) as e:
        NormalizedBar(date(2026, 11, 23), D(MARKER), D("1"), D("1"), D(MARKER), 1,
                      Basis.RAW, "synthetic", TS)
    out = capsys.readouterr()
    haystacks = [json.dumps(r), "\n".join(lines), caplog.text, out.out, out.err,
                 str(e.value), repr(e.value)]
    for h in haystacks:
        assert MARKER not in h
        assert "987654" not in h


SRC = Path(__file__).resolve().parents[1] / "src" / "price"
FORBIDDEN = [r"\bopen\(", r"\.write\(", r"\bprint\(", r"^\s*(import|from)\s+(requests|"
             r"urllib|http|socket|pickle|shelve|sqlite3|logging|tempfile|os)\b"]


def test_ephemeral_only_no_io_network_or_logging_in_package():
    files = sorted(SRC.glob("*.py"))
    assert len(files) == 11
    for f in files:
        src = f.read_text(encoding="utf-8")
        for pat in FORBIDDEN:
            assert not re.search(pat, src, re.M), (f.name, pat)


# ------------------------------------------------------------------ policy block vs data failure
GATE = (Reason.CORPORATE_ACTION_BLOCKS_VALUATION, Reason.SPLIT_PENDING_SEC)


def test_gate_blocked_valuation_is_not_a_data_failure():
    blocked = {k: MetricResult(k, CalcStatus.INVALID, reasons=GATE)
               for k in ("PE_TTM", "PE_FY", "EPS_TTM", "EPS_FY")}
    r = pipeline(blocked)
    assert r["validation"]["data_success"] is True
    assert r["validation"]["policy_blocked_facts"] == ["PE_TTM", "PE_FY", "EPS_TTM", "EPS_FY"]
    f = {x["metric"]: x for x in r["facts"]}
    assert all(f[k]["calc_status"] == "INVALID" and f[k]["value"] is None for k in blocked)


def test_other_invalid_still_fails_data_success():
    r = pipeline({"PE_FY": MetricResult("PE_FY", CalcStatus.INVALID,
                                        reasons=(Reason.EPS_SPLIT_BASIS_UNRESTATED,))})
    assert r["validation"]["data_success"] is False
    assert r["validation"]["policy_blocked_facts"] == []


@pytest.mark.parametrize("extra", [Reason.EPS_SOURCE_MALFORMED, Reason.EPS_SPLIT_BASIS_UNRESTATED,
                                   Reason.SPLIT_FETCH_FAILED])
def test_gate_plus_real_error_in_same_fact_fails(extra):
    r = pipeline({"PE_FY": MetricResult("PE_FY", CalcStatus.INVALID, reasons=GATE + (extra,))})
    assert r["validation"]["data_success"] is False
    assert r["validation"]["policy_blocked_facts"] == []


@pytest.mark.parametrize("ca_reason", [
    Reason.SPLIT_FETCH_FAILED, Reason.COVERAGE_UNVERIFIED, Reason.PARTIAL_RESPONSE,
    Reason.SPLIT_EVENT_MISSING, Reason.QC_OUT_OF_INTERVAL, Reason.SPLIT_RAW_JUMP_UNVERIFIED,
    Reason.UNSUPPORTED_SCENARIO])
def test_gate_for_unverified_or_candidate_is_a_data_failure(ca_reason):
    # gate output for every non-PENDING_SEC corporate-action reason
    reasons = (Reason.CORPORATE_ACTION_BLOCKS_VALUATION, ca_reason)
    r = pipeline({"PE_FY": MetricResult("PE_FY", CalcStatus.INVALID, reasons=reasons)})
    assert r["validation"]["data_success"] is False


def test_gate_alone_without_pending_reason_is_not_a_policy_block():
    r = pipeline({"PE_FY": MetricResult("PE_FY", CalcStatus.INVALID,
                                        reasons=(Reason.CORPORATE_ACTION_BLOCKS_VALUATION,))})
    assert r["validation"]["data_success"] is False


def test_policy_block_reasons_match_what_the_gate_emits_for_pending_sec():
    from src.price.corporate_actions import CorporateActionAssessment
    from src.price.result import POLICY_BLOCK_REASONS
    from src.price.schema import CorporateActionStatus
    from src.price.valuation import valuation_gate
    ca = CorporateActionAssessment(CorporateActionStatus.PENDING_SEC,
                                   (Reason.SPLIT_PENDING_SEC,), 1, True, "2")
    assert valuation_gate(ca) == POLICY_BLOCK_REASONS


def test_no_policy_block_gives_empty_list_and_unique_names():
    assert pipeline()["validation"]["policy_blocked_facts"] == []
    blocked = {k: MetricResult(k, CalcStatus.INVALID, reasons=GATE)
               for k in ("PE_FY", "EPS_FY")}
    lst = pipeline(blocked)["validation"]["policy_blocked_facts"]
    assert len(lst) == len(set(lst)) == 2


def test_validation_keys_are_additive_only():
    v = pipeline()["validation"]
    assert set(v) == {"facts_allowed_only", "data_success", "policy_blocked_facts"}
    assert pipeline()["result_schema_version"] == "price_result_v0.1"


def test_gate_reason_must_be_first_to_count_as_policy_block():
    r = pipeline({"PE_FY": MetricResult(
        "PE_FY", CalcStatus.INVALID,
        reasons=(Reason.EPS_SOURCE_MALFORMED, Reason.CORPORATE_ACTION_BLOCKS_VALUATION))})
    assert r["validation"]["data_success"] is False


def test_policy_block_does_not_mask_a_real_failure_elsewhere():
    r = pipeline({
        "PE_FY": MetricResult("PE_FY", CalcStatus.INVALID, reasons=GATE),
        "RSI_14D": MetricResult("RSI_14D", CalcStatus.INVALID,
                                reasons=(Reason.UNSUPPORTED_SCENARIO,))})
    assert r["validation"]["data_success"] is False
    assert r["validation"]["policy_blocked_facts"] == ["PE_FY"]
