"""GCD_V1 growth-comparability diagnostic (DEC-069; spec claude/p2/2026-12-12-p2b-gcd-final-spec-v2.4.md).

Synthetic fixtures only (no amounts from real filings). Test ids in comments refer to the U-series of the design.
"""

from __future__ import annotations

import copy
import json
from datetime import date
from decimal import Decimal

import pytest

from src.fundamentals import batch_coverage as cov
from src.fundamentals import batch_summaries as summ
from src.fundamentals import growth as growth_module
from src.fundamentals import growth_comparability_diagnostics as g

CUTOFF = date(2026, 12, 9)
SP, EP = "2022-12-31", "2025-12-31"
NS, CONCEPT, UNIT = "us-gaap", "Revenues", "USD"
V0, V1 = 1000, 1500


def obs(end, filed, val, form="10-K", accn=None, start=None, fp="FY"):
    start = start or (end[:4] + "-01-01")
    return {"start": start, "end": end, "filed": filed, "val": val, "form": form, "fp": fp,
            "accn": accn or "0000000001-00-000000"}


def facts(rows):
    return {"cik": 1, "facts": {NS: {CONCEPT: {"units": {UNIT: rows}}}}}


def gated_of(raw, cutoff=CUTOFF):
    out = copy.deepcopy(raw)
    rows = out["facts"][NS][CONCEPT]["units"][UNIT]
    out["facts"][NS][CONCEPT]["units"][UNIT] = [o for o in rows if g.gate_date(o.get("filed")) and g.gate_date(o["filed"]) <= cutoff]
    return out


def growth_for(v0=V0, v1=V1, status="OK", value=None):
    comp = {"status": status, "start_period_end": SP, "end_period_end": EP}
    if status == "OK":
        comp["value"] = growth_module.calculate_cagr_3y("revenue_cagr_3y", v0, v1, years=3)["value"] if value is None else value
    return {"components": {"revenue_cagr_3y": comp}}


REVENUE = {"status": "OK", "namespace": NS, "concept": CONCEPT, "unit": UNIT}


def base_rows():
    return [obs(SP, "2023-02-10", V0, accn="0000000001-23-000001"),
            obs(EP, "2026-02-10", V1, accn="0000000001-26-000001"),
            obs(SP, "2024-02-10", V0, accn="0000000001-24-000001"),
            obs(SP, "2025-02-10", V0, accn="0000000001-25-000001")]


def run(rows, growth=None, raw_extra=(), revenue=REVENUE, gated=None):
    raw = facts(list(rows) + list(raw_extra))
    return g.diagnose_revenue_cagr_comparability(
        growth_result=growth or growth_for(), revenue_metric=revenue,
        gated_companyfacts=gated if gated is not None else gated_of(facts(list(rows))),
        raw_companyfacts=raw, sec_cutoff=CUTOFF)


ALL_BLOCKS = []


def keep(b):
    ALL_BLOCKS.append(b)
    return b


# ---------------------------------------------------------------- stage 1 and the base path
def test_not_applicable_when_cagr_not_ok():
    assert run(base_rows(), growth=growth_for(status="MISSING")) is None
    assert not g.should_diagnose(growth_for(status="INVALID"))


def test_unchanged_base_path_and_evidence_shape():
    b = keep(run(base_rows()))
    assert b["primary_status"] == "UNCHANGED" and b["flag"] is None and b["reason"] is None
    assert b["secondary_reasons"] == [] and b["not_evaluated"] == []
    e = b["evidence"]
    assert e["provenance_level"] == "REPRODUCTION_CONSISTENT"
    assert (e["later_count"], e["valid_later_count"], e["invalid_later_count"], e["max_d_pct"]) == (2, 2, 0, "0.00")
    assert e["start"]["form"] == "10-K" and e["start"]["value_status"] == "ok" and e["end"]["value_status"] == "ok"
    assert [e[k] for k in g.EXCLUDED_FIELDS] == [0, 0, 0, 0]
    def keys(x):
        return ({k for k in x} | {kk for v in x.values() for kk in keys(v)}) if isinstance(x, dict) else (
            {kk for v in x for kk in keys(v)} if isinstance(x, list) else set())
    assert not keys(b) & {"val", "value", "start_value", "end_value"}          # no amount key anywhere
    assert str(V0) not in json.dumps(b) and str(V1) not in json.dumps(b)


@pytest.mark.parametrize("later_val, status", [(1050, "CHANGED"), (950, "CHANGED"), (1049.9, "UNCHANGED"), (1049, "UNCHANGED")])
def test_threshold_boundary_five_percent(later_val, status):
    rows = base_rows()[:3] + [obs(SP, "2025-02-10", later_val, accn="0000000001-25-000001")]
    b = keep(run(rows))
    assert b["primary_status"] == status
    assert (b["flag"] == g.FLAG_CHANGED) == (status == "CHANGED")


# ---------------------------------------------------------------- NO_LATER_FILINGS (U-19, U-31, U-36)
def test_no_later_filings_zero_groups_u19():
    b = keep(run(base_rows()[:2]))
    e = b["evidence"]
    assert b["primary_status"] == "NO_LATER_FILINGS"
    assert (e["later_count"], e["valid_later_count"], e["invalid_later_count"], e["later"], e["later_truncated"], e["max_d_pct"]) \
        == (0, 0, 0, [], False, None)


def test_invalid_only_later_u31():
    rows = base_rows()[:2] + [obs(SP, "2024-02-10", float("nan"), accn="0000000001-24-000001"),
                              obs(SP, "2025-02-10", "N/A", accn="0000000001-25-000001")]
    b = keep(run(rows))
    e = b["evidence"]
    assert b["primary_status"] == "NO_LATER_FILINGS" and b["flag"] is None
    assert (e["later_count"], e["valid_later_count"], e["invalid_later_count"], e["max_d_pct"]) == (2, 0, 2, None)
    assert [(x["value_status"], x["invalid_kind"], x["d_pct"]) for x in e["later"]] == [
        ("invalid_value", "non_finite", None), ("invalid_value", "non_numeric", None)]


def test_mixed_valid_and_invalid_u36():
    rows = base_rows()[:2] + [obs(SP, "2024-01-10", 1020, accn="0000000001-24-000001")] + [
        obs(SP, f"2024-0{m}-10", "N/A", accn=f"0000000001-24-00000{m}") for m in (3, 4, 5)]
    b = keep(run(rows))
    e = b["evidence"]
    assert b["primary_status"] == "UNCHANGED"
    assert (e["later_count"], e["valid_later_count"], e["invalid_later_count"], e["max_d_pct"]) == (4, 1, 3, "2.00")


# ---------------------------------------------------------------- truncation (U-17, U-33)
def test_truncation_independence_u33(monkeypatch):
    from datetime import timedelta
    later = [obs(SP, (date(2023, 3, 1) + timedelta(days=30 * i)).isoformat(), V0 + (60 if i == 23 else 0),
                 accn=f"0000000001-23-{i:06d}") for i in range(25)]
    rows = base_rows()[:2] + later
    full = keep(run(rows))
    e = full["evidence"]
    assert full["primary_status"] == "CHANGED" and e["max_d_pct"] == "6.00"
    assert (e["later_count"], len(e["later"]), e["later_truncated"]) == (25, 20, True)
    for limit in (5, 100):
        monkeypatch.setattr(g, "LATER_LIST_LIMIT", limit)
        other = run(rows)
        for k in ("later_count", "valid_later_count", "invalid_later_count", "max_d_pct"):
            assert other["evidence"][k] == e[k]
        assert (other["primary_status"], other["flag"]) == (full["primary_status"], full["flag"])
        assert len(other["evidence"]["later"]) == min(25, limit)
        assert other["evidence"]["later_truncated"] == (25 > limit)


# ---------------------------------------------------------------- unparseable filed (U-43) and filed parsing (U-42)
def test_unparseable_raw_filed_in_start_period_is_ambiguous_u43():
    bad = obs(SP, "not-a-date", V0, form="S-1", accn="0000000001-23-000099")      # any form counts
    b = keep(run(base_rows(), raw_extra=[bad]))
    e = b["evidence"]
    assert (b["primary_status"], b["reason"]) == ("AMBIGUOUS_PERIOD", "unparseable_filed")
    assert e["excluded_nonannual_count_start"] is None and e["excluded_nonannual_count_later"] is None
    assert e["excluded_nonannual_count_end"] == 0
    assert all(e[k] is None for k in g.LATER_FIELDS) and e["max_d_pct"] is None


def test_unparseable_raw_filed_outside_annual_scope_is_ignored_u43():
    quarterly = obs(SP, None, V0, start="2022-10-01", accn="0000000001-23-000098")   # not annual
    no_start = dict(obs(SP, None, V0, accn="0000000001-23-000097"), start=None)      # duration not computable
    assert keep(run(base_rows(), raw_extra=[quarterly, no_start]))["primary_status"] == "UNCHANGED"


def test_unparseable_raw_filed_in_end_period_is_ambiguous():
    b = keep(run(base_rows(), raw_extra=[obs(EP, 20260210, V1, accn="0000000001-26-000099")]))
    assert b["reason"] == "unparseable_filed" and b["evidence"]["excluded_nonannual_count_end"] is None


def test_filed_parse_rule_matches_production_gate_u42():
    from src.fundamentals import point_in_time
    cases = ["2026-01-05", "2026-01-05T10:00:00", "2026-01-05xyz", "2026-1-5", "", "2026-02-30", None, 20260105,
             date(2026, 1, 5), "  2026-01-05"]
    for c in cases:
        assert g.gate_date(c) == point_in_time._parse_date(c), repr(c)
    # availability at the cutoff boundary: same verdict as the production gate (cutoff day in, next day out)
    boundary = ["2026-12-09", "2026-12-10", "2026-12-08", "2026-12-09T23:59:59", "2026-12-10T00:00:00", "2026-12-09abc",
                "2026-12-10abc", "2026-13-01", "2026-12-32", "", "   ", None, 20261209, 2026.1209, True, ["2026-12-09"],
                {"d": "2026-12-09"}, date(2026, 12, 9), date(2026, 12, 10)]
    for c in boundary:
        mine = g.gate_date(c) is not None and g.gate_date(c) <= CUTOFF
        assert mine == point_in_time.is_observation_available_as_of({"filed": c}, CUTOFF), repr(c)
    assert g.gate_date("2026-12-09") == CUTOFF and g.gate_date("2026-12-10") > CUTOFF


# ---------------------------------------------------------------- forms (D-e, U-32) and annual definition (D-h2)
def test_v_first_form_not_restricted_and_8k_later_counted_u32():
    rows = [obs(SP, "2023-02-10", V0, form="S-1", fp=None, accn="0000000001-23-000001"),
            obs(EP, "2026-02-10", V1, accn="0000000001-26-000001"),
            obs(SP, "2023-05-10", V0, form="8-K", fp=None, accn="0000000001-23-000002"),
            obs(SP, "2024-02-10", V0, form="10-Q", accn="0000000001-24-000001"),       # annual, form not allowed
            obs(SP, "2024-03-10", V0, start="2022-10-01", accn="0000000001-24-000002")]  # not annual
    b = keep(run(rows))
    e = b["evidence"]
    assert b["primary_status"] == "UNCHANGED" and e["start"]["form"] == "S-1"
    assert [x["form"] for x in e["later"]] == ["8-K"]
    assert (e["excluded_form_count_later"], e["excluded_nonannual_count_later"]) == (1, 1)


# ---------------------------------------------------------------- ambiguity and same-accession (U-35)
def test_multi_value_first_filing():
    rows = base_rows() + [obs(SP, "2023-02-10", V0 + 1, form="10-K/A", accn="0000000001-23-000002")]
    assert keep(run(rows))["reason"] == "multi_value_first_filing"


def test_same_accession_nan_and_text_is_ambiguous_u35b():
    rows = base_rows()[:2] + [obs(SP, "2024-02-10", float("nan"), accn="0000000001-24-000001"),
                              obs(SP, "2024-02-10", "N/A", accn="0000000001-24-000001")]
    assert keep(run(rows))["reason"] == "multi_value_same_accession"


def test_same_accession_number_and_nan_is_ambiguous_u35c():
    rows = base_rows()[:2] + [obs(SP, "2024-02-10", 1000, accn="0000000001-24-000001"),
                              obs(SP, "2024-02-10", float("nan"), accn="0000000001-24-000001")]
    assert keep(run(rows))["primary_status"] == "AMBIGUOUS_PERIOD"


def test_same_accession_same_invalid_repeated_is_one_group_u35a_g():
    rows = base_rows()[:2] + [obs(SP, "2024-02-10", "N/A", accn="0000000001-24-000001") for _ in range(3)]
    e = keep(run(rows))["evidence"]
    assert (e["later_count"], e["later"][0]["observation_count"], e["later"][0]["same_day_alternates"]) == (1, 3, [])


def test_same_day_nan_two_filings_one_group_rep_10k_u35d():
    rows = base_rows()[:2] + [obs(SP, "2024-02-10", float("nan"), form="8-K", fp=None, accn="0000000001-24-000002"),
                              obs(SP, "2024-02-10", float("nan"), form="10-K", accn="0000000001-24-000003")]
    e = keep(run(rows))["evidence"]
    assert e["later_count"] == 1
    assert (e["later"][0]["form"], e["later"][0]["same_day_alternates"]) == ("10-K", [{"accn": "0000000001-24-000002", "form": "8-K"}])
    assert e["later"][0]["observation_count"] == 2


def test_number_nan_vs_text_nan_and_case_are_different_groups_u35e_h():
    rows = base_rows()[:2] + [obs(SP, "2024-02-10", float("nan"), accn="0000000001-24-000001"),
                              obs(SP, "2024-02-10", "NaN", accn="0000000001-24-000002"),
                              obs(SP, "2024-02-10", "n/a", accn="0000000001-24-000003"),
                              obs(SP, "2024-02-10", "N/A", accn="0000000001-24-000004")]
    assert keep(run(rows))["evidence"]["later_count"] == 4


def test_result_independent_of_input_order_u35i_u12():
    rows = base_rows() + [obs(SP, "2023-02-10", V0, form="8-K", fp=None, accn="0000000001-23-000005"),
                          obs(SP, "2024-02-10", V0, form="10-K/A", accn="0000000001-24-000007")]
    a, b = run(rows), run(list(reversed(rows)))
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)
    assert a["evidence"]["start"]["same_day_alternates"] == [{"accn": "0000000001-23-000005", "form": "8-K"}]


# ---------------------------------------------------------------- stages 2, 4, 5
def test_insufficient_provenance_reasons_and_not_evaluated():
    b = keep(run(base_rows(), revenue={"status": "OK", "namespace": NS, "concept": None, "unit": UNIT}))
    assert (b["primary_status"], b["reason"]) == ("INSUFFICIENT_PROVENANCE", "missing_concept")
    assert "concept_absent" in b["not_evaluated"] and "unparseable_filed" in b["not_evaluated"]
    b = keep(run(base_rows(), revenue={"status": "OK", "namespace": NS, "concept": "Other", "unit": UNIT}))
    assert b["reason"] == "concept_absent"
    b = keep(run([obs(EP, "2026-02-10", V1)]))
    assert b["reason"] == "no_annual_start" and b["evidence"]["excluded_nonannual_count_later"] is None


def test_secondary_reason_recorded_without_changing_primary():
    rows = [obs(EP, "2026-02-10", V1, accn="0000000001-26-000001"),
            obs(EP, "2026-02-10", V1 + 1, form="8-K", fp=None, accn="0000000001-26-000002")]
    b = keep(run(rows))
    assert (b["reason"], b["secondary_reasons"]) == ("no_annual_start", ["multi_value_first_filing"])


@pytest.mark.parametrize("v0, reason", [(0, "nonpositive_start"), (-5, "nonpositive_start"),
                                        (float("inf"), "non_finite_start"), ("x", "non_numeric_start"),
                                        (True, "non_numeric_start")])
def test_base_nonpositive_u_series(v0, reason):
    rows = [obs(SP, "2023-02-10", v0, accn="0000000001-23-000001"), obs(EP, "2026-02-10", V1, accn="0000000001-26-000001")]
    b = keep(run(rows))
    assert (b["primary_status"], b["reason"]) == ("BASE_NONPOSITIVE", reason)
    assert all(b["evidence"][k] is None for k in g.LATER_FIELDS)


def test_base_mismatch_reasons():
    b = keep(run(base_rows(), growth=growth_for(value=0.123)))
    assert (b["primary_status"], b["reason"]) == ("BASE_MISMATCH", "cagr_not_reproduced")
    rows = [obs(SP, "2023-02-10", V0, accn="0000000001-23-000001"), obs(EP, "2026-02-10", "N/A", accn="0000000001-26-000001")]
    assert keep(run(rows))["reason"] == "end_value_invalid"
    rows = [obs(SP, "2023-02-10", V0, accn="0000000001-23-000001"), obs(EP, "2026-02-10", -1, accn="0000000001-26-000001")]
    assert keep(run(rows))["reason"] == "calc_status_INVALID"


def test_float_and_int_raw_values_reproduce_exactly():
    rows = [obs(SP, "2023-02-10", 1000.0, accn="0000000001-23-000001"), obs(EP, "2026-02-10", 1500, accn="0000000001-26-000001")]
    assert keep(run(rows))["primary_status"] == "NO_LATER_FILINGS"


# ---------------------------------------------------------------- guard and errors (U-40)
def test_pit_guard_violation_keeps_later_fields_u40a():
    rows = base_rows() + [obs(SP, "2026-12-10", V0, accn="0000000001-26-000009")]   # after the cutoff
    b = keep(run(rows, gated=facts(rows)))                                            # a gate bypass (mutation)
    e = b["evidence"]
    assert (b["primary_status"], b["reason"], b["flag"]) == ("ERROR", "pit_guard_violation", None)
    assert e["later_count"] == 3 and len(e["later"]) == 3 and e["max_d_pct"] == "0.00"


def test_error_block_is_class_only_and_all_null_u40():
    b = keep(g.error_block(g.UnsupportedValueType("UNSUPPORTED_VALUE_TYPE"), growth_for()))
    assert (b["primary_status"], b["reason"]) == ("ERROR", "unexpected_exception:UnsupportedValueType")
    assert all(b["evidence"][k] is None for k in g.LATER_FIELDS + ("max_d_pct",) + g.EXCLUDED_FIELDS)


def test_unsupported_value_type_raises():
    with pytest.raises(g.UnsupportedValueType):
        g.identity_key(object())


# ---------------------------------------------------------------- identity key (U-41)
def test_identity_key_table_u41():
    k = g.identity_key
    assert k(100) == k(100.0) == k(Decimal("100")) == k(Decimal("1.00E2")) == ("num", "1E2")
    assert k(0.1) == k(Decimal("0.1")) == ("num", "1E-1")
    assert k(0.0) == k(-0.0) == k(0) == k(Decimal("-0.00")) == ("num", "0")
    assert k(-100) == ("num", "-1E2") and k(0.25) == ("num", "25E-2") and k(Decimal("1.5E+400")) == ("num", "15E399")
    assert k(10 ** 30 + 1)[1] == "1000000000000000000000000000001E0"
    assert k(float("nan")) == k(Decimal("NaN")) == ("nonfinite", "NaN")
    assert k(float("inf")) == ("nonfinite", "+Infinity") and k(float("-inf")) == ("nonfinite", "-Infinity")
    assert k(True) != k(1) and k("NaN") != k(float("nan")) and k("N/A") != k("n/a")
    assert k({"b": 1, "a": [float("nan")]}) == k({"a": [float("nan")], "b": 1.0})
    assert k(None) == ("null",)


# ---------------------------------------------------------------- invariants over every block (U-37, N1, N2)
def test_invariants_over_all_blocks_u37():
    assert ALL_BLOCKS, "run after the other tests"
    for b in ALL_BLOCKS:
        e = b["evidence"]
        later = [e[k] for k in g.LATER_FIELDS]
        assert all(x is None for x in later) or all(x is not None for x in later)             # G0a
        if e["later_count"] is None:
            assert e["max_d_pct"] is None                                                   # G0b
            assert b["primary_status"] not in ("NO_LATER_FILINGS", "CHANGED", "UNCHANGED")
        else:
            assert e["later_count"] == e["valid_later_count"] + e["invalid_later_count"]     # G1
            assert len(e["later"]) == min(e["later_count"], g.LATER_LIST_LIMIT) or e["later_truncated"]
            assert e["later_truncated"] == (e["later_count"] > 20) or len(e["later"]) != 20  # G3 at the default limit
            assert (e["max_d_pct"] is None) == (e["valid_later_count"] == 0)                  # G4
        if b["primary_status"] in ("INSUFFICIENT_PROVENANCE", "AMBIGUOUS_PERIOD", "BASE_NONPOSITIVE", "BASE_MISMATCH"):
            assert all(x is None for x in later)                                              # N2
        if b["primary_status"] == "NO_LATER_FILINGS":
            assert e["valid_later_count"] == 0                                                # N1
        if b["primary_status"] in ("CHANGED", "UNCHANGED"):
            assert b["secondary_reasons"] == [] and b["not_evaluated"] == []
        assert (b["flag"] is not None) == (b["primary_status"] == "CHANGED")
        json.dumps(b, allow_nan=False)


# ---------------------------------------------------------------- coverage, summary mirror (U-34, U-44, U-45)
def _result(block, final_status="OK"):
    stages = {"growth": {"status": "OK", "growth": {"components": {"revenue_cagr_3y": {"status": final_status}}}}}
    if block is not None:
        stages["growth_comparability"] = {"status": "OK", "revenue_cagr_3y": block}
    return {"stages": stages}


def test_mirrored_constants_equal():
    assert cov.GCD_STATUSES == g.STATUSES and cov.GCD_VERSION == g.DIAGNOSTIC_VERSION
    assert summ.GCD_STATUSES == frozenset(g.STATUSES) and summ.GCD_FLAG == g.FLAG_CHANGED


def test_coverage_block_c1_to_c6_and_withheld_count_u34_u44_u45():
    blocks = {s: dict(g.error_block(ValueError()), primary_status=s, reason=None,
                      flag=g.FLAG_CHANGED if s == "CHANGED" else None) for s in g.STATUSES}
    results = {f"T{i}": _result(b) for i, b in enumerate(blocks.values())}
    results["NA1"], results["NA2"] = _result(None, "MISSING"), _result(None, "INVALID")
    results["T5"] = _result(blocks["CHANGED"], final_status="WITHHELD")
    records = [{"ticker": t, "status": "OK", "raw_source": "CACHE"} for t in results]
    records.append({"ticker": "BAD", "status": "ERROR", "error_type": "X"})
    c = cov.build_coverage(records=records, results=results, evaluation_date="2026-12-12")["growth_comparability_diagnostics"]
    assert c["eligible_record_count"] == c["not_applicable_count"] + c["diagnosed"] == 10           # C1
    assert c["diagnosed"] == sum(c["by_status"].values()) == 8                                     # C2
    assert c["flagged"] == c["by_status"]["CHANGED"] == 1                                           # C3
    assert tuple(c["by_status"]) == g.STATUSES and all(v == 1 for v in c["by_status"].values())    # C4/C5
    full = cov.build_coverage(records=records, results=results, evaluation_date="2026-12-12")
    assert c["eligible_record_count"] == full["universe"]["by_execution_status"]["OK"]              # C6
    assert c["summary_withheld_count"] == 1
    with pytest.raises(ValueError):
        cov.build_coverage(records=records[:1], results={"T0": _result(dict(blocks["ERROR"], primary_status="BOGUS"))},
                           evaluation_date="2026-12-12")


def test_summary_mirror_and_withheld_precedence_u44():
    changed = keep(run(base_rows()[:3] + [obs(SP, "2025-02-10", 1100, accn="0000000001-25-000001")]))
    assert summ.growth_comparability_summary(_result(changed)) == {
        "revenue_cagr_3y": {"status": "CHANGED", "flag": g.FLAG_CHANGED}}
    assert summ.growth_comparability_summary(_result(changed, final_status="WITHHELD")) == {
        "revenue_cagr_3y": {"status": "WITHHELD", "flag": None}}
    assert summ.growth_comparability_summary(_result(None)) is None
    with pytest.raises(summ.SummaryContractError):
        summ.growth_comparability_summary(_result(dict(changed, flag=None)))


# ---------------------------------------------------------------- multi_start_date excluded counts (spec v2.4.1 A-3)
def test_multi_start_date_keeps_numeric_excluded_counts():
    rows = base_rows() + [obs(SP, "2023-02-10", V0, start="2022-01-02", form="10-K/A", accn="0000000001-23-000002"),
                          obs(SP, "2023-03-10", V0, start="2022-10-01", accn="0000000001-23-000003"),     # not annual, after V_first
                          obs(SP, "2024-03-10", V0, start="2022-10-01", accn="0000000001-24-000003"),     # not annual, after V_first
                          obs(EP, "2026-03-10", V1, start="2025-10-01", accn="0000000001-26-000003")]     # not annual
    b = keep(run(rows))
    e = b["evidence"]
    assert (b["primary_status"], b["reason"]) == ("AMBIGUOUS_PERIOD", "multi_start_date")
    assert e["excluded_nonannual_count_start"] == 2 and e["excluded_nonannual_count_end"] == 1
    # later counters: observations filed after V_first's date (2023-02-10) -- both non-annual ones qualify
    assert e["excluded_nonannual_count_later"] == 2 and e["excluded_form_count_later"] == 0
    assert all(e[k] is None for k in g.LATER_FIELDS)                       # N2: later fields stay null
    again = run(list(reversed(rows)))
    assert json.dumps(again, sort_keys=True) == json.dumps(b, sort_keys=True)

