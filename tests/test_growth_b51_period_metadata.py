"""
B5.1 unit tests: Growth period metadata on non-OK components and its
pass-through into the B5 summary (contract §3.3 rev.).

  * INVALID with a known compared pair carries the same period fields as OK
    (YoY: current/previous_period_end, CAGR: start/end_period_end).
  * revenue_cagr_3y MISSING with a known latest fiscal year carries only
    end_period_end; every other MISSING carries no period field.
  * source stays OK-only; value / status / reason / reason_code unchanged.
  * The summary copies periods for OK / INVALID / MISSING; WITHHELD stays null.

Pure: imports only growth, per_share_comparatives, batch_summaries and the B5
stage fixture (no SEC history chain).
"""

from __future__ import annotations

import copy

import pytest
from b5_stage_fixtures import b5_stages

from src.fundamentals import batch_summaries as bs
from src.fundamentals import growth
from src.fundamentals import per_share_comparatives as psc

PERIOD_KEYS = ("current_period_end", "previous_period_end", "start_period_end", "end_period_end")


def q(v, end, fy, quarter="Q3"):
    return {"status": "OK", "period_end": end, "value": v, "fy": fy, "quarter": quarter, "period_type": "quarterly"}


def a(v, end, fy):
    return {"status": "OK", "period_end": end, "value": v, "fy": fy, "period_type": "annual"}


def pair(prev, cur):
    return {"quarterly": [q(prev, "2025-09-30", 2025), q(cur, "2026-09-30", 2026)]}


def history(revenue=(100, 123), opinc=(20, 25), cfo=(10, 30), capex=(-4, -5), eps=(1.0, 1.5), annual=None):
    h = {"revenue": pair(*revenue), "operating_income": pair(*opinc), "cfo": pair(*cfo), "capex": pair(*capex),
         "diluted_eps": pair(*eps)}
    if annual is not None:
        h["revenue"]["annual"] = annual
    return h


def run(hist):
    return growth.calculate_growth({"ticker": "T", "metrics": {}}, {}, historical=hist)


def periods(c):
    return {k: c[k] for k in PERIOD_KEYS if k in c}


# ---------------------------------------------------------------- growth.py: YoY INVALID
@pytest.mark.parametrize("kw,metric,code", [
    ({"revenue": (-5, 10)}, "revenue_yoy", "NONPOSITIVE_PRIOR_BASE"),
    ({"opinc": (-61, -57)}, "operating_income_yoy", "NONPOSITIVE_PRIOR_BASE"),
    ({"eps": (1.0, -0.2)}, "eps_yoy", "NONPOSITIVE_CURRENT"),
    ({"cfo": (-10, 30)}, "fcf_yoy", None),            # FCF prior <= 0 -> INVALID (code asserted non-None below)
])
def test_yoy_invalid_carries_pair_periods(kw, metric, code):
    c = run(history(**kw))["components"][metric]
    assert c["status"] == "INVALID" and c["value"] is None and c["stars"] is None
    if code is not None:
        assert c["reason_code"] == code
    assert c["reason_code"] in growth.GROWTH_REASON_CODES
    assert periods(c) == {"current_period_end": "2026-09-30", "previous_period_end": "2025-09-30"}
    assert "source" not in c                                    # source stays OK-only


def test_yoy_ok_periods_unchanged():
    c = run(history())["components"]["revenue_yoy"]
    assert c["status"] == "OK" and c["source"] == ["historical", "quarterly"]
    assert periods(c) == {"current_period_end": "2026-09-30", "previous_period_end": "2025-09-30"}


@pytest.mark.parametrize("hist", [
    {"quarterly": []},                                          # no usable history
    {"quarterly": [q(100, "2026-09-30", 2026)]},                # no prior-year comparable quarter
])
def test_yoy_missing_has_no_periods(hist):
    h = history(); h["revenue"] = hist
    c = run(h)["components"]["revenue_yoy"]
    assert c["status"] == "MISSING" and periods(c) == {}


# ---------------------------------------------------------------- growth.py: eps same-filing INVALID
A26, A25 = "0000000000-26-000001", "0000000000-25-000001"


def o(start, end, val, accn, filed, fy, fp="Q3"):
    return {"start": start, "end": end, "val": val, "accn": accn, "filed": filed, "fy": fy, "fp": fp, "form": "10-Q"}


CUR = o("2026-07-01", "2026-09-30", 0.87, A26, "2026-10-21", 2026)
OWN = o("2025-07-01", "2025-09-30", 5.87, A25, "2025-10-22", 2025)


def rec(ob, qtr="Q3"):
    return {"quarter": qtr, "fy": ob["fy"], "value": ob["val"], "period_start": ob["start"], "period_end": ob["end"],
            "filed": ob["filed"], "form": "10-Q", "accession": None, "reconstructed": False,
            "source": {"current": dict(ob), "previous": None}}


def test_eps_same_filing_comparative_unavailable_carries_periods():
    data = {"units": {"USD/shares": copy.deepcopy([CUR, OWN])}}           # no comparative in the current filing
    eps = {"annual": [], "quarterly": psc.annotate_records([rec(OWN), rec(CUR)], data, "2026-11-12", "USD/shares"),
           psc.POLICY_KEY: psc.POLICY_SAME_FILING_COMPARATIVE}
    h = history(); h["diluted_eps"] = eps
    c = run(h)["components"]["eps_yoy"]
    assert (c["status"], c["reason_code"], c["previous_value_basis"]) == (
        "INVALID", "SAME_FILING_COMPARATIVE_UNAVAILABLE", psc.BASIS_MISSING)
    assert c["value"] is None and "source" not in c
    assert periods(c) == {"current_period_end": "2026-09-30", "previous_period_end": "2025-09-30"}


# ---------------------------------------------------------------- growth.py: revenue_cagr_3y
def test_cagr_missing_with_latest_year_carries_end_only():
    annual = [a(400, "2023-12-31", 2023), a(610, "2025-12-31", 2025)]     # FY2022 absent
    c = run(history(annual=annual))["components"]["revenue_cagr_3y"]
    assert (c["status"], c["value"]) == ("MISSING", None)
    assert c["reason"] == "Exact three-year annual revenue history is not available."
    assert "reason_code" not in c and "source" not in c
    assert periods(c) == {"end_period_end": "2025-12-31"}


def test_cagr_missing_without_annual_history_has_no_periods():
    c = run(history(annual=[]))["components"]["revenue_cagr_3y"]
    assert c["status"] == "MISSING" and periods(c) == {}


def test_cagr_invalid_carries_both_periods():
    annual = [a(-10, "2022-12-31", 2022), a(610, "2025-12-31", 2025)]
    c = run(history(annual=annual))["components"]["revenue_cagr_3y"]
    assert (c["status"], c["reason_code"]) == ("INVALID", "NONPOSITIVE_PRIOR_BASE")
    assert "source" not in c
    assert periods(c) == {"start_period_end": "2022-12-31", "end_period_end": "2025-12-31"}


def test_cagr_ok_periods_unchanged():
    annual = [a(400, "2022-12-31", 2022), a(610, "2025-12-31", 2025)]
    c = run(history(annual=annual))["components"]["revenue_cagr_3y"]
    assert c["status"] == "OK" and c["source"] == ["historical", "annual"]
    assert periods(c) == {"start_period_end": "2022-12-31", "end_period_end": "2025-12-31"}


# ---------------------------------------------------------------- growth.py: A-2 NON_FINITE_RESULT replacement
def test_non_finite_rating_replacement_keeps_periods(monkeypatch):
    real = growth._rate_growth_value

    def fake(metric, value):
        if metric == "revenue_yoy":
            return {"status": "INVALID", "reason": "non-finite", "reason_code": "NON_FINITE_RESULT"}
        return real(metric, value)

    monkeypatch.setattr(growth, "_rate_growth_value", fake)
    c = run(history())["components"]["revenue_yoy"]
    assert (c["status"], c["reason_code"], c["value"], c["stars"]) == ("INVALID", "NON_FINITE_RESULT", None, None)
    assert "source" not in c
    assert periods(c) == {"current_period_end": "2026-09-30", "previous_period_end": "2025-09-30"}


# ---------------------------------------------------------------- batch_summaries: §3.3 rev. pass-through
def _summary(components):
    stages = b5_stages()
    stages["growth"]["growth"]["components"].update(components)
    return bs.growth_summary({"stages": stages})["components"]


def test_summary_copies_invalid_periods():
    comp = {"status": "INVALID", "metric": "revenue_yoy", "value": None, "reason": "x",
            "reason_code": "NONPOSITIVE_PRIOR_BASE", "stars": None,
            "current_period_end": "2026-09-30", "previous_period_end": "2025-09-30"}
    assert _summary({"revenue_yoy": comp})["revenue_yoy"] == {
        "status": "INVALID", "value": None, "reason_code": "NONPOSITIVE_PRIOR_BASE",
        "period_end": "2026-09-30", "base_period_end": "2025-09-30"}


def test_summary_copies_missing_cagr_end_only():
    comp = {"status": "MISSING", "metric": "revenue_cagr_3y", "value": None, "reason": "x", "stars": None,
            "end_period_end": "2025-12-31"}
    assert _summary({"revenue_cagr_3y": comp})["revenue_cagr_3y"] == {
        "status": "MISSING", "value": None, "reason_code": None, "period_end": "2025-12-31", "base_period_end": None}


def test_summary_withheld_periods_stay_null_even_if_present():
    comp = {"status": "WITHHELD", "value": None, "reason_code": "GOVERNANCE_WITHHELD", "withheld_inputs": ["cfo"],
            "materialized": True, "original_status": "OK", "set_by": "DEC055_GATE", "reason": "r",
            "current_period_end": "2026-09-30", "previous_period_end": "2025-09-30"}
    assert _summary({"fcf_yoy": comp})["fcf_yoy"] == {
        "status": "WITHHELD", "value": None, "reason_code": "GOVERNANCE_WITHHELD",
        "period_end": None, "base_period_end": None}


@pytest.mark.parametrize("status,code", [("INVALID", "NONPOSITIVE_PRIOR_BASE"), ("MISSING", None)])
def test_summary_non_string_period_fails_closed(status, code):
    comp = {"status": status, "metric": "revenue_yoy", "value": None, "reason": "x", "stars": None,
            "current_period_end": 20260930}
    if code is not None:
        comp["reason_code"] = code
    with pytest.raises(bs.SummaryContractError) as e:
        _summary({"revenue_yoy": comp})
    assert "PERIOD_NOT_STRING" in str(e.value) and "20260930" not in str(e.value)


def test_end_to_end_growth_to_summary():
    annual = [a(400, "2023-12-31", 2023), a(610, "2025-12-31", 2025)]
    g = run(history(opinc=(-61, -57), annual=annual))
    stages = b5_stages()
    stages["growth"]["growth"]["components"] = g["components"]
    s = bs.growth_summary({"stages": stages})["components"]
    assert s["operating_income_yoy"]["period_end"] == "2026-09-30"
    assert s["operating_income_yoy"]["base_period_end"] == "2025-09-30"
    assert (s["revenue_cagr_3y"]["period_end"], s["revenue_cagr_3y"]["base_period_end"]) == ("2025-12-31", None)
