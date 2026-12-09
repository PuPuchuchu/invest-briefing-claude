"""B-2 HGD_V1 wiring: orchestrator isolation, reason-code application, coverage,
operational_review and summary allow-list (design v2.4.2 sections 12-14)."""

import copy
import logging
from datetime import date, datetime, timezone

import pytest

from src.fundamentals import batch_runner, batch_summaries, history_gap_diagnostics as hgd, sec_snapshot
from src.fundamentals.batch_coverage import build_coverage
from src.fundamentals.orchestrator import _apply_history_gap_block
from tests.test_orchestrator import _run

EVAL = "2026-09-28"  # ORCL fixture: revenue_cagr_3y MISSING / INSUFFICIENT_HISTORY (test_orchestrator case B)


def _stage(result):
    return result["stages"]["data_sufficiency"]


def _without(result):
    r = copy.deepcopy(result)
    r["stages"]["data_sufficiency"].pop("history_gap_diagnostics", None)
    r["stages"]["data_sufficiency"]["sufficiency"]["revenue_cagr_3y"]["reason_code"] = "INSUFFICIENT_HISTORY"
    r.pop("normalized_at", None)
    return r


def test_orchestrator_diagnoses_missing_cagr_and_keeps_growth_unchanged(monkeypatch):
    with_diag = _run(EVAL)
    block = _stage(with_diag)["history_gap_diagnostics"]["revenue_cagr_3y"]
    assert block["diagnostic_version"] == "HGD_V1"
    rule = block["classification"]["rule"]
    assert rule in hgd.RULES and rule != "ERROR"
    # ORCL fixture: 2 annual years only -> no target-year fact anywhere -> R3, so the existing
    # INSUFFICIENT_HISTORY expectation in test_orchestrator (case B / case D) still holds.
    assert rule == "R3" and block["classification"]["code"] == "INSUFFICIENT_HISTORY"
    assert _stage(with_diag)["sufficiency"]["revenue_cagr_3y"]["reason_code"] == block["classification"]["code"]
    monkeypatch.setattr(hgd, "diagnose_revenue_cagr_history_gap", lambda **_: None)
    without = _run(EVAL)
    assert "history_gap_diagnostics" not in _stage(without)
    a, b = _without(with_diag), copy.deepcopy(without)
    b.pop("normalized_at", None)
    assert a["stages"]["growth"] == b["stages"]["growth"]                   # G-2
    assert a["stages"]["quality"] == b["stages"]["quality"]
    assert repr(a["stages"]["growth"]) == repr(b["stages"]["growth"])        # types too


def test_diagnostic_exception_is_isolated_as_error(monkeypatch, caplog):
    def boom(**_):
        raise RuntimeError("secret-value-123")
    monkeypatch.setattr(hgd, "diagnose_revenue_cagr_history_gap", boom)
    with caplog.at_level(logging.WARNING):
        result = _run(EVAL)
    block = _stage(result)["history_gap_diagnostics"]["revenue_cagr_3y"]
    assert block["classification"] == {"code": "HISTORY_GAP_UNRESOLVED", "rule": "ERROR",
                                       "reason": None, "secondary_reasons": []}
    assert block["evidence"] == {"error_class": "RuntimeError"}
    assert _stage(result)["status"] == "OK"
    assert "HGD_ERROR" in caplog.text and "secret-value-123" not in caplog.text


def test_base_exception_is_not_isolated(monkeypatch):
    class Stop(BaseException):
        pass

    def stop(**_):
        raise Stop()
    monkeypatch.setattr(hgd, "diagnose_revenue_cagr_history_gap", stop)
    with pytest.raises(Stop):
        _run(EVAL)


def test_e_g_invalid_identity_table_vs_e_t_serialization(monkeypatch):
    monkeypatch.setattr(hgd, "EMPTY_IDENTITY_TABLE", {"version": "", "entries": []})
    g = _stage(_run(EVAL))["history_gap_diagnostics"]["revenue_cagr_3y"]
    assert g["evidence"]["error_class"] == "IdentityTableInvalid"
    monkeypatch.undo()

    def bad_dumps(*a, **k):
        raise TypeError("x")
    monkeypatch.setattr(hgd.json, "dumps", bad_dumps)
    t = _stage(_run(EVAL))["history_gap_diagnostics"]["revenue_cagr_3y"]
    assert t["evidence"]["error_class"] == "EvidenceNotSerializable"


def test_apply_block_priority():
    def stage(code):
        return {"sufficiency": {"revenue_cagr_3y": {"calculation_status": "MISSING", "reason_code": code}}}
    blk = {"classification": {"code": "COMPARATIVE_ONLY", "rule": "R1"}}
    s = stage("INSUFFICIENT_HISTORY")
    _apply_history_gap_block(s, blk)
    assert s["sufficiency"]["revenue_cagr_3y"]["reason_code"] == "COMPARATIVE_ONLY"
    s = stage("CONCEPT_NOT_FOUND")
    _apply_history_gap_block(s, blk)
    assert s["sufficiency"]["revenue_cagr_3y"]["reason_code"] == "CONCEPT_NOT_FOUND"
    with pytest.raises(ValueError):
        _apply_history_gap_block(stage("INSUFFICIENT_HISTORY"), {"classification": {"code": "NOPE"}})


def _result(rule=None):
    ds = {"status": "OK", "sufficiency": {}}
    if rule:
        ds["history_gap_diagnostics"] = {"revenue_cagr_3y": {"classification": {"rule": rule}}}
    return {"stages": {"data_sufficiency": ds}}


def test_coverage_counts_and_invariant():
    results = {"A": _result("R1"), "B": _result("R3"), "C": _result("ERROR"), "D": _result(), "E": _result()}
    records = [{"ticker": t, "status": "OK", "raw_source": "CACHE"} for t in results]
    cov = build_coverage(records=records, results=results, evaluation_date="2026-12-09")
    h = cov["history_gap_diagnostics"]
    assert set(h["by_rule"]) == {"R1", "R2", "R3", "R4", "R5", "ERROR"}
    assert h["diagnosed"] == 3 == sum(h["by_rule"].values())
    assert h["by_rule"]["ERROR"] == 1


def test_coverage_rejects_unregistered_rule():
    results = {"A": _result("R9")}
    with pytest.raises(ValueError):
        build_coverage(records=[{"ticker": "A", "status": "OK"}], results=results, evaluation_date="2026-12-09")


def _review(results):
    manifest = sec_snapshot.build_manifest([])
    sv = {"verification_status": sec_snapshot.VERIFY_NO_SEC_INPUTS, "manifest_file_status": "NOT_WRITTEN"}
    return batch_runner._reproducibility_block(
        eval_date=date(2026, 12, 9), started=datetime(2026, 12, 9, 6, 0, tzinfo=timezone.utc),
        expected_sec_cutoff="2026-12-08", results=results, manifest=manifest, self_verification=sv,
        metric_eligibility_rows=None, run_metadata=None)["operational_review"]


def test_operational_review_flags_isolated_errors_with_count_only():
    review = _review({"A": _result("ERROR"), "B": _result("ERROR"), "C": _result("R1")})
    hits = [r for r in review["reasons"] if r["code"] == "HISTORY_GAP_DIAGNOSTIC_ERROR"]
    assert len(hits) == 1 and hits[0]["level"] == "REVIEW"
    assert hits[0]["detail"] == "2 ticker(s): diagnostic exception isolated."
    assert not [r for r in _review({"C": _result("R1")})["reasons"] if r["code"] == "HISTORY_GAP_DIAGNOSTIC_ERROR"]


@pytest.mark.parametrize("code", sorted(hgd.DIAGNOSTIC_CODES))
def test_summary_accepts_diagnostic_codes_for_missing(code):
    out = batch_summaries._sufficiency_component("revenue_cagr_3y",
                                                  {"calculation_status": "MISSING", "reason_code": code})
    assert out == {"calculation_status": "MISSING", "reason_code": code}
