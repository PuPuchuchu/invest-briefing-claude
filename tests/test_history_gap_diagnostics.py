"""B-2 HGD_V1 history-gap diagnostics (design v2.4.2). Synthetic companyfacts only."""

import copy
import hashlib
import inspect
import json
import random
from datetime import date

import pytest

from src.fundamentals import growth as growth_module
from src.fundamentals import history_gap_diagnostics as hgd
from src.fundamentals import sec_normalizer

CUTOFF = date(2026, 12, 5)
LATEST = "2025-12-31"
SEL = "Revenues"
EXCL = "RevenueFromContractWithCustomerExcludingAssessedTax"
INCL = "RevenueFromContractWithCustomerIncludingAssessedTax"
SRN = "SalesRevenueNet"
VALUES = {2021: 900, 2022: 1000, 2023: 1100, 2024: 1200, 2025: 1300}


def obs(year, filed, fy, form="10-K", fp="FY", val=None, start=None, end=None, accn=None, **extra):
    o = {"start": start or f"{year}-01-01", "end": end or f"{year}-12-31", "filed": filed, "fy": fy,
         "fp": fp, "form": form, "val": VALUES.get(year, 1) if val is None else val,
         "accn": accn or f"A-{year}-{fy}-{form}"}
    o.update(extra)
    return o


def original(year):
    return obs(year, f"{year + 1}-02-20", year)


def comparatives(filing_fy, years):
    return [obs(y, f"{filing_fy + 1}-02-20", filing_fy) for y in years]


def cf(tags, other=None, ns="us-gaap"):
    facts = {ns: {t: {"units": {"USD": list(rows)}} for t, rows in tags.items()}}
    for (n, concept, unit), rows in (other or {}).items():
        facts.setdefault(n, {}).setdefault(concept, {"units": {}})["units"][unit] = list(rows)
    return {"facts": facts}


def growth(end=LATEST, status="MISSING", start=None):
    c = {"status": status}
    if end is not None:
        c["end_period_end"] = end
    if start is not None:
        c["start_period_end"] = start
    return {"components": {"revenue_cagr_3y": c}}


def history(latest_fy=2025):
    return {"annual": [{"fy": latest_fy, "value": 1, "period_end": LATEST, "status": "OK"}]}


METRIC = {"status": "OK", "namespace": "us-gaap", "concept": SEL, "unit": "USD"}


def run(gated, raw=None, g=None, metric=None, hist=None, table=None, cutoff=CUTOFF):
    return hgd.diagnose_revenue_cagr_history_gap(
        growth_result=g or growth(), revenue_metric=metric or METRIC, gated_companyfacts=gated,
        raw_companyfacts=gated if raw is None else raw, sec_cutoff=cutoff,
        revenue_history=history() if hist is None else hist, cik=1, identity_table=table)


def chain_rows(years=(2023, 2024, 2025)):
    return [original(y) for y in years]


def r4_rows():
    return chain_rows() + [original(2022)] + comparatives(2024, [2022, 2023])


def cls(block):
    return block["classification"]


# ----------------------------------------------------------- core rules
def test_r4_original_target_filing_within_365d():
    b = run(cf({SEL: r4_rows()}))
    assert cls(b)["rule"] == "R4" and cls(b)["code"] == "HISTORY_GAP_UNRESOLVED"
    assert cls(b)["reason"] is None and cls(b)["secondary_reasons"] == []
    assert b["evidence"]["selected_state"] == "S_FRP"
    assert b["evidence"]["fy_chain"]["status"] == "PASS"


def test_r1_comparative_only():
    rows = chain_rows() + comparatives(2024, [2022])
    b = run(cf({SEL: rows}))
    assert cls(b) == {"code": "COMPARATIVE_ONLY", "rule": "R1", "reason": None, "secondary_reasons": []}
    assert b["evidence"]["fiscal_year_basis"]["target_fy"] == 2022
    assert b["evidence"]["target_observations"][0]["filing_window"] == "beyond_365d"


def test_r1_partial_late_original():
    rows = chain_rows() + [obs(2022, "2024-03-01", 2022)]
    b = run(cf({SEL: rows}))
    assert cls(b)["rule"] == "R5" and cls(b)["reason"] == "R1_PARTIAL"


def test_amendment_in_target():
    rows = chain_rows() + comparatives(2024, [2022]) + [obs(2022, "2025-06-01", 2024, form="10-K/A")]
    b = run(cf({SEL: rows}))
    assert cls(b)["reason"] == "AMENDMENT_IN_TARGET"


def test_r2_tag_discontinuity_googl_shape():
    alt = [original(2022), original(2023), original(2024)]
    b = run(cf({SEL: chain_rows((2023, 2024, 2025)), EXCL: alt}))
    assert cls(b)["rule"] == "R2" and cls(b)["code"] == "TAG_DISCONTINUITY"
    acc = [a for a in b["evidence"]["alternative_tags"] if a["accepted"]]
    assert [a["tag"] for a in acc] == ["us-gaap:" + EXCL]
    assert all(c["status"] == "NOT_COMPARED_IDENTITY_UNESTABLISHED" for c in b["evidence"]["cross_alternative_checks"])


def test_no_alternative_accepted_when_only_one_overlap():
    alt = [original(2022), original(2023)]
    b = run(cf({SEL: chain_rows((2023, 2024, 2025)), EXCL: alt}))
    assert cls(b)["reason"] == "NO_ALTERNATIVE_ACCEPTED"
    assert b["evidence"]["full_scan"] is None  # R3 not run on the R2 path


def test_r3_insufficient_history():
    b = run(cf({SEL: chain_rows()}))
    assert cls(b)["rule"] == "R3" and cls(b)["code"] == "INSUFFICIENT_HISTORY"
    assert b["evidence"]["full_scan"]["result"] == "NONE_FOUND"


def test_r3_found_other_concept():
    other = {("us-gaap", "NetIncomeLoss", "USD"): [original(2022)]}
    b = run(cf({SEL: chain_rows()}, other))
    assert cls(b)["reason"] == "R3_FOUND"
    fs = b["evidence"]["full_scan"]
    assert fs["matched_tag_count"] <= fs["matched_group_count"]
    assert "NetIncomeLoss" not in json.dumps(b)


def test_r3_inconclusive_and_found_wins():
    bad = obs(2022, "2023-02-20", 2022, start=None)
    bad["start"] = None
    other = {("us-gaap", "Other", "USD"): [bad]}
    b = run(cf({SEL: chain_rows()}, other))
    assert cls(b)["reason"] == "R3_INCONCLUSIVE"
    assert b["evidence"]["full_scan"]["inconclusive_causes"]["start_null"] == 1
    other[("us-gaap", "NetIncomeLoss", "USD")] = [original(2022)]
    b2 = run(cf({SEL: chain_rows()}, other))
    assert cls(b2)["reason"] == "R3_FOUND"
    assert b2["evidence"]["full_scan"]["inconclusive_observation_count"] == 1


@pytest.mark.parametrize("start,expect", [("2022-01-01", "R3_INCONCLUSIVE"), ("2022-10-03", None)])
def test_filed_unverifiable_only_counts_possible_annual(start, expect):
    gated = cf({SEL: chain_rows()})
    raw = copy.deepcopy(gated)
    raw["facts"]["us-gaap"]["Other"] = {"units": {"USD": [
        {"start": start, "end": "2022-12-31", "val": 1, "form": "10-K", "fp": "FY", "fy": 2022}]}}
    b = run(gated, raw=raw)
    if expect:
        assert cls(b)["reason"] == expect
        assert b["evidence"]["full_scan"]["inconclusive_causes"]["filed_unverifiable"] == 1
    else:
        assert cls(b)["rule"] == "R3"


# --------------------------------------------------------------- gates
def test_foreign_gate_blocks_positive_and_keeps_path_reasons():
    other = {("ifrs-full", "Revenue", "USD"): [obs(2024, "2025-04-01", 2024, form="20-F")]}
    b = run(cf({SEL: r4_rows()}, other))
    assert cls(b)["rule"] == "R5" and cls(b)["reason"] == "OUT_OF_SCOPE_FOREIGN_ISSUER_FORMS"


def test_old_foreign_form_outside_range_is_ignored():
    other = {("ifrs-full", "Revenue", "USD"): [obs(2015, "2016-04-01", 2015, form="20-F")]}
    assert cls(run(cf({SEL: r4_rows()}, other)))["rule"] == "R4"


def test_required_field_defect_blocks_and_counts_fields():
    rows = r4_rows()
    rows[0]["fy"] = None
    rows[1]["filed"] = "2024-02-20T10:00:00"
    b = run(cf({SEL: rows}))
    assert cls(b)["reason"] == "REQUIRED_FIELD_MISSING"
    fd = b["evidence"]["field_defects"]
    assert fd["missing_fields"]["fy"] == 1 and fd["malformed_fields"]["filed"] == 1


def test_pit_unverifiable_revenue_is_a_defect():
    gated = cf({SEL: r4_rows()})
    raw = copy.deepcopy(gated)
    raw["facts"]["us-gaap"][SEL]["units"]["USD"].append(obs(2025, None, 2025))
    b = run(gated, raw=raw)
    assert cls(b)["reason"] == "REQUIRED_FIELD_MISSING"
    assert b["evidence"]["field_defects"]["missing_fields"]["filed"] == 1


def test_selected_target_non_representative():
    rows = chain_rows() + [obs(2022, "2023-06-01", 2022, form="10-K/A")]
    b = run(cf({SEL: rows}))
    assert b["evidence"]["selected_state"] == "S_NONREP"
    assert cls(b)["reason"] == "SELECTED_TARGET_NON_REPRESENTATIVE"


def test_transition_signal():
    other = {("us-gaap", "Other", "USD"): [obs(2024, "2025-02-01", 2024, form="10-KT", start="2024-07-01")]}
    b = run(cf({SEL: r4_rows()}, other))
    assert cls(b)["reason"] == "TRANSITION_SIGNAL_PRESENT"


def test_zero_day_gap():
    rows = [original(2025), original(2024), obs(2023, "2024-02-20", 2023, end="2024-01-01"),
            original(2022)]
    b = run(cf({SEL: rows}))
    assert b["evidence"]["fy_chain"]["failure"]["kind"] == "ZERO_DAY_GAP"
    assert cls(b)["reason"] == "FY_ZERO_DAY_GAP"


def test_target_period_ambiguous():
    rows = r4_rows() + [obs(2022, "2023-02-20", 2022, start="2022-01-08", end="2023-01-07")]
    b = run(cf({SEL: rows}))
    assert "TARGET_PERIOD_AMBIGUOUS" in b["evidence"]["collected_reasons"]
    assert b["evidence"]["fiscal_year_basis"]["checks"]["F4"] is False


@pytest.mark.parametrize("hist,detail,kind", [
    (history(2024), "PIPELINE_FY_MISMATCH", "CHECK_FAILED"),
    ({"annual": []}, "PIPELINE_FY_UNAVAILABLE", "INFORMATION_GAP")])
def test_f3_failures(hist, detail, kind):
    b = run(cf({SEL: r4_rows()}), hist=hist)
    assert cls(b)["reason"] == "FY_BASIS_UNVERIFIED"
    assert {"check": "F3", "detail_code": detail, "kind": kind} in b["evidence"]["fiscal_year_basis"]["failed_checks"]


# --------------------------------------------- preconditions (U-1..U-4)
def test_u2_b51_date_without_selected_frp_still_diagnoses():
    rows = chain_rows((2022, 2023, 2024))  # no FRP ending at B5.1 latest 2025-12-31
    b = run(cf({SEL: rows}), g=growth("2025-12-31"))
    assert b is not None
    alt = [original(2022), original(2023), original(2024)]
    b2 = run(cf({SEL: chain_rows((2023, 2024)), EXCL: alt}))
    assert b2 is not None
    assert any(a["rejected_reason"] == "ALT_SELECTED_BASIS_NOT_FY_PERIOD" for a in b2["evidence"]["alternative_tags"])


@pytest.mark.parametrize("g", [growth(end=None), growth(end="2025-13-01"), growth(end=20251231),
                               growth(start="2022-12-31"), growth(status="OK")])
def test_preconditions_not_diagnosed(g):
    assert run(cf({SEL: r4_rows()}), g=g) is None


# ------------------------------------------------- identity table (X-*)
def table(*pairs):
    return {"version": "T1", "entries": [
        {"id": f"E{i}", "concept_a": "us-gaap:" + a, "concept_b": "us-gaap:" + b, "status": "APPROVED",
         "scope": {"cik": "ALL", "period_end_from": None, "period_end_to": None},
         "basis_doc": "doc", "approved_by": "owner", "approved_on": "2026-12-09"} for i, (a, b) in enumerate(pairs)]}


def alt_rows(v2022=1000, overlaps=True):
    rows = [obs(2022, "2023-02-20", 2022, val=v2022)]
    if overlaps:
        rows += [original(2023), original(2024)]
    return rows


def x_case(tbl, excl=None, incl=None, srn=None):
    tags = {SEL: chain_rows((2023, 2024, 2025))}
    for name, rows in ((EXCL, excl), (INCL, incl), (SRN, srn)):
        if rows is not None:
            tags[name] = rows
    return run(cf(tags), table=tbl)


def test_x1_conflict_without_individual_acceptance():
    b = x_case(table((EXCL, INCL)), excl=alt_rows(1000, False), incl=alt_rows(999, False))
    assert cls(b)["reason"] == "ALTERNATIVE_VALUE_CONFLICT"
    assert "NO_ALTERNATIVE_ACCEPTED" in cls(b)["secondary_reasons"]


def test_x2_conflict_blocks_individually_accepted_tag():
    b = x_case(table((EXCL, INCL)), excl=alt_rows(1000), incl=alt_rows(999, False))
    assert cls(b)["rule"] == "R5" and cls(b)["reason"] == "ALTERNATIVE_VALUE_CONFLICT"
    ev = {a["tag"]: a for a in b["evidence"]["alternative_tags"]}
    assert ev["us-gaap:" + EXCL]["qualified_individually"] and not ev["us-gaap:" + EXCL]["accepted"]


def test_x3_not_comparable_blocks():
    b = x_case(table((EXCL, INCL)), excl=alt_rows(1000), incl=alt_rows(1000.5, False))
    assert cls(b)["reason"] == "NO_ALTERNATIVE_ACCEPTED"
    assert b["evidence"]["identity_block_reason"] == "IDENTITY_PAIR_NOT_COMPARABLE"


def test_x4_conflict_and_not_comparable_together():
    # A=EXCL, B=INCL, C=SRN: A-B MATCH, A-C CONFLICT; make B-C not comparable
    b = x_case(table((EXCL, INCL), (EXCL, SRN), (INCL, SRN)),
               excl=alt_rows(1000), incl=alt_rows(1000) + [obs(2022, "2023-03-01", 2022, val=1000.5)],
               srn=alt_rows(999, False))
    st = {tuple(c["pair"]): c["status"] for c in b["evidence"]["cross_alternative_checks"]}
    assert "CONFLICT" in st.values() and "NOT_COMPARABLE" in st.values()
    assert cls(b)["reason"] == "ALTERNATIVE_VALUE_CONFLICT"
    assert "NO_ALTERNATIVE_ACCEPTED" in cls(b)["secondary_reasons"]
    assert not any(a["accepted"] for a in b["evidence"]["alternative_tags"])


def test_x5_unlisted_pair_conflict_does_not_block():
    b = x_case(None, excl=alt_rows(1000), incl=alt_rows(999, False))
    assert cls(b)["rule"] == "R2"


def test_x6_partial_table_compares_listed_pairs_only():
    b = x_case(table((EXCL, SRN)), excl=alt_rows(1000), incl=alt_rows(999, False), srn=alt_rows(1000, False))
    st = {tuple(c["pair"]): c["status"] for c in b["evidence"]["cross_alternative_checks"]}
    assert st[tuple(sorted(("us-gaap:" + EXCL, "us-gaap:" + SRN)))] == "MATCH"
    assert st[tuple(sorted(("us-gaap:" + EXCL, "us-gaap:" + INCL)))] == "NOT_COMPARED_IDENTITY_UNESTABLISHED"
    assert cls(b)["rule"] == "R2"


@pytest.mark.parametrize("mutate", ["reverse_duplicate", "from_after_to", "unknown_concept"])
def test_invalid_identity_table_raises(mutate):
    t = table((EXCL, INCL))
    if mutate == "reverse_duplicate":
        t["entries"].append(dict(t["entries"][0], id="E9", concept_a="us-gaap:" + INCL, concept_b="us-gaap:" + EXCL))
    elif mutate == "from_after_to":
        t["entries"][0]["scope"] = {"cik": "ALL", "period_end_from": "2024-01-01", "period_end_to": "2023-01-01"}
    else:
        t["entries"][0]["concept_a"] = "us-gaap:SalesRevenueGoodsNet"
    with pytest.raises(hgd.IdentityTableInvalid) as e:
        run(cf({SEL: r4_rows()}), table=t)
    assert EXCL not in str(e.value) and INCL not in str(e.value)


# --------------------------------------------------- contracts & safety
def test_gated_fact_after_cutoff_is_contract_violation():
    rows = r4_rows() + [obs(2026, "2027-02-20", 2026)]
    with pytest.raises(hgd.InputContractViolation):
        run(cf({SEL: rows}))


def test_inputs_not_mutated_and_no_values_in_evidence():
    gated = cf({SEL: r4_rows()})
    raw, g, h = copy.deepcopy(gated), growth(), history()
    snap = copy.deepcopy((gated, raw, g, h))
    b = run(gated, raw=raw, g=g, hist=h)
    assert (gated, raw, g, h) == snap
    assert '"val"' not in json.dumps(b)


@pytest.mark.parametrize("builder", [
    lambda: cf({SEL: r4_rows()}), lambda: cf({SEL: chain_rows()}),
    lambda: cf({SEL: chain_rows() + comparatives(2024, [2022])})])
def test_r5_always_has_reason(builder):
    b = run(builder())
    if cls(b)["rule"] == "R5":
        assert cls(b)["reason"] in hgd.REASON_PRIORITY


# ------------------------------------------ production constants (T-*)
def test_t_frp_follows_production_constant(monkeypatch):
    assert run(cf({SEL: r4_rows()}))["evidence"]["selected_state"] == "S_FRP"
    monkeypatch.setattr(sec_normalizer, "ANNUAL_MIN_DAYS", 366)
    assert run(cf({SEL: r4_rows()}))["evidence"]["selected_state"] == "S_NONREP"  # 364-day 10-K no longer FRP


def test_t_r3_follows_production_constant(monkeypatch):
    other = {("us-gaap", "NetIncomeLoss", "USD"): [original(2022)]}
    assert run(cf({SEL: chain_rows()}, other))["evidence"]["full_scan"]["result"] == "FOUND"
    monkeypatch.setattr(sec_normalizer, "ANNUAL_MIN_DAYS", 366)
    assert run(cf({SEL: chain_rows()}, other))["evidence"]["full_scan"]["result"] == "NONE_FOUND"


def test_t_pitb_follows_production_constant(monkeypatch):
    gated = cf({SEL: chain_rows()})
    raw = copy.deepcopy(gated)
    raw["facts"]["us-gaap"]["Other"] = {"units": {"USD": [
        {"start": "2022-01-01", "end": "2022-12-31", "val": 1, "form": "10-K", "fp": "FY", "fy": 2022}]}}
    assert run(gated, raw=raw)["evidence"]["full_scan"]["inconclusive_causes"]["filed_unverifiable"] == 1
    monkeypatch.setattr(sec_normalizer, "ANNUAL_MIN_DAYS", 366)
    monkeypatch.setattr(sec_normalizer, "ANNUAL_MAX_DAYS", 400)
    assert run(gated, raw=raw)["evidence"]["full_scan"]["inconclusive_causes"]["filed_unverifiable"] == 0


# ----------------------------------------------------- D-7 wrappers (G-*)
def _random_history(rng):
    recs = []
    for _ in range(rng.randint(0, 7)):
        fy = rng.choice([2019, 2020, 2021, 2022, "2022", None, 2025, 2025])
        recs.append({"fy": fy, "value": rng.choice([1, 2.5, None]), "status": "OK",
                     "period_end": rng.choice(["2022-12-31", "2025-12-31", None])})
    return {"annual": recs}


def test_g1_wrapper_behaviour_equals_internal():
    rng = random.Random(42)
    cases = [None, {"annual": []}, [], {"annual": [{"fy": "x", "value": 1, "period_end": "2025-12-31"}]}]
    cases += [_random_history(rng) for _ in range(300)]
    for h in cases:
        a = growth_module.select_three_year_revenue_pair(h)
        b = growth_module._select_three_year_revenue_pair(h)
        assert a == b
        assert all(x is y for x, y in zip(a, b))
        for rec in (h.get("annual") if isinstance(h, dict) else []) or []:
            assert growth_module.year_value(rec) == growth_module._year_value(rec)


def test_g4_internal_function_bodies_unchanged():
    expected = {
        "_select_three_year_revenue_pair": "32ae7e16481612995cbad3bc0cb22f92b969df08863d73a9709be77306478ace",
        "_year_value": "324aa06e22225a526bbf8c507731a9fbde469676ebc527ff23aa9f7d5cfb56ed",
    }
    for name, digest in expected.items():
        src = inspect.getsource(getattr(growth_module, name))
        assert hashlib.sha256(src.encode()).hexdigest() == digest


# ------------------------------------ R1_PARTIAL boundary (v2.4.3 errata)
def test_r1_partial_non_10k_form_in_target_period():
    """(a) target year also carried by a non-10-K-family filing (S-1), beyond 365 days:
    R1 is not met, so R5 with reason R1_PARTIAL -- never a reasonless R5 (ERROR)."""
    rows = chain_rows() + comparatives(2024, [2022]) + [obs(2022, "2024-05-01", 2024, form="S-1")]
    b = run(cf({SEL: rows}))
    assert cls(b)["rule"] == "R5" and cls(b)["reason"] == "R1_PARTIAL"
    assert cls(b)["secondary_reasons"] == []


def test_r1_partial_is_secondary_when_target_fy_invalid():
    """(b) a 10-K target-period observation with an invalid fy: the required-field gate is the
    representative reason; R1_PARTIAL is collected as a secondary reason."""
    rows = chain_rows() + comparatives(2024, [2022])
    target = [r for r in rows if r["end"] == "2022-12-31"][0]
    target["fy"] = "2024"
    b = run(cf({SEL: rows}))
    assert cls(b)["rule"] == "R5" and cls(b)["reason"] == "REQUIRED_FIELD_MISSING"
    assert "R1_PARTIAL" in cls(b)["secondary_reasons"]
    assert b["evidence"]["field_defects"]["malformed_fields"]["fy"] == 1
