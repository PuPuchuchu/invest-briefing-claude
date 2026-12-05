"""
B5 unit tests: src/fundamentals/batch_summaries.py (Growth / Data Sufficiency
summaries for summary.json). Pure: imports only the summary module, growth.py,
data_sufficiency.py and the test fixture (no SEC history chain).
"""

from __future__ import annotations

import copy
import json

import pytest
from b5_stage_fixtures import b5_stages

from src.fundamentals import batch_summaries as bs
from src.fundamentals.data_sufficiency import DATA_SUFFICIENCY_STATUSES, REASON_CODES
from src.fundamentals.growth import GROWTH_METRICS, GROWTH_REASON_CODES

SENTINEL = 0.987654321  # a value that must never reach a summary
FORBIDDEN = {"stars", "score", "weights", "warnings", "limitations", "reason", "detail", "source",
             "previous_value_basis", "withheld_inputs", "materialized", "original_status", "set_by",
             "metric", "coverage", "available_components", "valid_components", "total_components"}


def _ok(metric, value=0.1234):
    cur, base = (("end_period_end", "start_period_end") if metric == "revenue_cagr_3y"
                 else ("current_period_end", "previous_period_end"))
    return {"status": "OK", "metric": metric, "value": value, "stars": 4, "source": ["historical", "quarterly"],
            cur: "2026-09-27", base: "2025-09-28", "previous_value_basis": "FOUND"}


def _withheld(metric, value=None):
    return {"status": "WITHHELD", "value": value, "reason_code": "GOVERNANCE_WITHHELD", "withheld_inputs": ["cfo"],
            "materialized": True, "original_status": "OK", "set_by": "DEC055_GATE", "reason": "Depends on cfo."}


def _result(growth_components=None, sufficiency=None, growth_extra=None):
    stages = b5_stages()
    if growth_components is not None:
        stages["growth"]["growth"]["components"].update(growth_components)
    if sufficiency is not None:
        stages["data_sufficiency"]["sufficiency"].update(sufficiency)
    if growth_extra:
        stages["growth"].update(growth_extra)
    return {"stages": stages}


def _walk_keys(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k
            yield from _walk_keys(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk_keys(v)


# ---------------------------------------------------------------- U1 exact key sets
def test_u1_exact_key_sets_and_order():
    g = bs.growth_summary(_result())
    s = bs.sufficiency_summary(_result())
    assert tuple(g) == bs.GROWTH_SUMMARY_KEYS and tuple(s) == bs.SUFFICIENCY_SUMMARY_KEYS
    assert tuple(g["components"]) == tuple(GROWTH_METRICS) == tuple(s["components"])
    for m in GROWTH_METRICS:
        assert tuple(g["components"][m]) == bs.GROWTH_COMPONENT_KEYS
        assert tuple(s["components"][m]) == bs.SUFFICIENCY_COMPONENT_KEYS
    assert g["_available"] is True and g["stage_status"] == "OK" and g["schema_version"] == "growth_v0.1"


# ---------------------------------------------------------------- U2 forbidden keys never present
def test_u2_no_forbidden_key_anywhere():
    r = _result({m: _ok(m) for m in GROWTH_METRICS})
    tree = {"g": bs.growth_summary(r), "s": bs.sufficiency_summary(r)}
    assert not (set(_walk_keys(tree)) & FORBIDDEN)


# ---------------------------------------------------------------- U3 WITHHELD original never read or emitted
def test_u3_withheld_value_is_null_even_if_input_carries_one():
    r = _result({"fcf_yoy": _withheld("fcf_yoy", value=SENTINEL)},
                {"fcf_yoy": {"metric": "fcf_yoy", "calculation_status": "WITHHELD",
                             "reason_code": "GOVERNANCE_WITHHELD", "detail": str(SENTINEL)}})
    g, s = bs.growth_summary(r), bs.sufficiency_summary(r)
    assert g["components"]["fcf_yoy"] == {"status": "WITHHELD", "value": None, "reason_code": "GOVERNANCE_WITHHELD",
                                          "period_end": None, "base_period_end": None}
    assert s["components"]["fcf_yoy"] == {"calculation_status": "WITHHELD", "reason_code": "GOVERNANCE_WITHHELD"}
    assert str(SENTINEL) not in json.dumps([g, s])


def test_u3_summary_never_reads_eligibility_gate():
    class Guard(dict):
        def get(self, key, default=None):
            if key == "eligibility_gate":
                raise AssertionError("eligibility_gate read")
            return super().get(key, default)

        def __getitem__(self, key):
            if key == "eligibility_gate":
                raise AssertionError("eligibility_gate read")
            return super().__getitem__(key)
    stages = Guard(b5_stages())
    stages["eligibility_gate"] = {"unmasked_originals": {"cfo": SENTINEL}}
    r = {"stages": stages}
    assert str(SENTINEL) not in json.dumps([bs.growth_summary(r), bs.sufficiency_summary(r)])


# ---------------------------------------------------------------- U4 growth component states
@pytest.mark.parametrize("metric", GROWTH_METRICS)
def test_u4_ok_component_projection(metric):
    g = bs.growth_summary(_result({metric: _ok(metric, -0.25)}))["components"][metric]
    assert g == {"status": "OK", "value": -0.25, "reason_code": None,
                 "period_end": "2026-09-27", "base_period_end": "2025-09-28"}


def test_u4_real_missing_stage_projection():
    g = bs.growth_summary(_result())
    assert all(c == {"status": "MISSING", "value": None, "reason_code": None, "period_end": None,
                     "base_period_end": None} for c in g["components"].values())


@pytest.mark.parametrize("code", sorted(GROWTH_REASON_CODES))
def test_u4_invalid_codes(code):
    comp = {"status": "INVALID", "metric": "revenue_yoy", "value": None, "reason": "x", "reason_code": code, "stars": None}
    g = bs.growth_summary(_result({"revenue_yoy": comp}))["components"]["revenue_yoy"]
    assert g == {"status": "INVALID", "value": None, "reason_code": code, "period_end": None, "base_period_end": None}


# ---------------------------------------------------------------- U5 sufficiency states (independent axis)
@pytest.mark.parametrize("status,code", [("OK", None), ("INVALID", None), ("MISSING", "INSUFFICIENT_HISTORY"),
                                         ("MISSING", "CONCEPT_NOT_FOUND"), ("WITHHELD", "GOVERNANCE_WITHHELD")])
def test_u5_sufficiency_states(status, code):
    entry = {"metric": "eps_yoy", "calculation_status": status, "reason_code": code, "detail": "free text"}
    s = bs.sufficiency_summary(_result(sufficiency={"eps_yoy": entry}))
    assert s["components"]["eps_yoy"] == {"calculation_status": status, "reason_code": code}


def test_u5_axes_do_not_overwrite_each_other():
    # growth OK while sufficiency says MISSING (inconsistent on purpose): each block reports its own stage
    r = _result({"eps_yoy": _ok("eps_yoy")},
                {"eps_yoy": {"metric": "eps_yoy", "calculation_status": "MISSING", "reason_code": "INSUFFICIENT_HISTORY"}})
    assert bs.growth_summary(r)["components"]["eps_yoy"]["status"] == "OK"
    assert bs.sufficiency_summary(r)["components"]["eps_yoy"]["calculation_status"] == "MISSING"


# ---------------------------------------------------------------- U6 / U7 fail closed (D7)
def _code(fn, result):
    with pytest.raises(bs.SummaryContractError) as ei:
        fn(result)
    return ei.value.code


@pytest.mark.parametrize("fn,stage", [(bs.growth_summary, "growth"), (bs.sufficiency_summary, "data_sufficiency")])
def test_u6_stage_missing_not_ok_or_malformed(fn, stage):
    r = _result(); del r["stages"][stage]
    assert _code(fn, r) == "STAGE_MISSING"
    r = _result(); r["stages"][stage]["status"] = "ERROR"
    assert _code(fn, r) == "STAGE_NOT_OK"
    r = _result(); r["stages"][stage] = {"status": "OK"}
    assert _code(fn, r) == "STAGE_MALFORMED"
    assert _code(fn, {}) == "STAGE_MISSING" and _code(fn, None) == "STAGE_MISSING"


def test_u6_metric_set_must_be_exact():
    r = _result(); del r["stages"]["growth"]["growth"]["components"]["fcf_yoy"]
    assert _code(bs.growth_summary, r) == "METRIC_SET_MISMATCH"
    r = _result(); r["stages"]["data_sufficiency"]["sufficiency"]["extra_metric"] = {}
    assert _code(bs.sufficiency_summary, r) == "METRIC_SET_MISMATCH"


@pytest.mark.parametrize("comp,code", [
    ({"status": "NEW_STATE", "value": None}, "GROWTH_STATUS_UNREGISTERED"),
    ({"status": "INVALID", "value": None, "reason_code": "MADE_UP"}, "GROWTH_REASON_UNREGISTERED"),
    ({"status": "INVALID", "value": None, "reason_code": None}, "GROWTH_REASON_UNREGISTERED"),
    ({"status": "MISSING", "value": None, "reason_code": "NONPOSITIVE_CURRENT"}, "GROWTH_REASON_UNREGISTERED"),
    ({"status": "MISSING", "value": SENTINEL}, "GROWTH_NON_OK_HAS_VALUE"),
    ({"status": "OK", "value": None}, "GROWTH_OK_VALUE_INVALID"),
    ({"status": "OK", "value": float("nan")}, "GROWTH_OK_VALUE_INVALID"),
    ({"status": "OK", "value": True}, "GROWTH_OK_VALUE_INVALID"),
    ({"status": "OK", "value": 0.1, "reason_code": "NONPOSITIVE_CURRENT"}, "GROWTH_REASON_UNREGISTERED"),
    ({"status": "WITHHELD", "value": None, "reason_code": None}, "GROWTH_REASON_UNREGISTERED"),
])
def test_u7_unregistered_growth_values_fail_closed_without_leaking(comp, code):
    with pytest.raises(bs.SummaryContractError) as ei:
        bs.growth_summary(_result({"revenue_yoy": comp}))
    assert ei.value.code == code
    assert str(SENTINEL) not in str(ei.value) and "MADE_UP" not in str(ei.value)


@pytest.mark.parametrize("status,code,expect", [
    ("NEW_STATE", None, "SUFFICIENCY_STATUS_UNREGISTERED"),
    ("MISSING", None, "SUFFICIENCY_REASON_UNREGISTERED"),
    ("MISSING", "MADE_UP", "SUFFICIENCY_REASON_UNREGISTERED"),
    ("OK", "INSUFFICIENT_HISTORY", "SUFFICIENCY_REASON_UNREGISTERED"),
    ("WITHHELD", "INSUFFICIENT_HISTORY", "SUFFICIENCY_REASON_UNREGISTERED"),
])
def test_u7_unregistered_sufficiency_values_fail_closed(status, code, expect):
    entry = {"metric": "eps_yoy", "calculation_status": status, "reason_code": code}
    with pytest.raises(bs.SummaryContractError) as ei:
        bs.sufficiency_summary(_result(sufficiency={"eps_yoy": entry}))
    assert ei.value.code == expect and "MADE_UP" not in str(ei.value)


# ---------------------------------------------------------------- U9 drift guard against the source modules
def test_u9_vocabularies_track_source_modules():
    assert bs.SUFFICIENCY_STATUSES == set(DATA_SUFFICIENCY_STATUSES) | {"WITHHELD"}
    assert {"OK", "MISSING", "INVALID"} | {"WITHHELD"} == bs.GROWTH_STATUSES
    assert bs.growth_summary.__module__ == bs.__name__
    # every registered code passes, nothing else does (sampled above); the sets are the source objects
    assert bs.GROWTH_REASON_CODES is GROWTH_REASON_CODES and bs.SUFFICIENCY_REASON_CODES is REASON_CODES


def test_summary_does_not_mutate_or_alias_input():
    r = _result({m: _ok(m) for m in GROWTH_METRICS})
    before = copy.deepcopy(r)
    g = bs.growth_summary(r)
    g["components"]["revenue_yoy"]["value"] = 9
    assert r == before


# ---------------------------------------------------------------- GPT PR #41 review: malformed types are contract errors
@pytest.mark.parametrize("comp,code", [
    ({"status": ["OK"], "value": None}, "GROWTH_STATUS_UNREGISTERED"),
    ({"status": {"s": "OK"}, "value": None}, "GROWTH_STATUS_UNREGISTERED"),
    ({"status": 1, "value": None}, "GROWTH_STATUS_UNREGISTERED"),
    ({"status": "INVALID", "value": None, "reason_code": ["NONPOSITIVE_CURRENT"]}, "GROWTH_REASON_UNREGISTERED"),
    ({"status": "INVALID", "value": None, "reason_code": {"c": 1}}, "GROWTH_REASON_UNREGISTERED"),
    ({"status": "WITHHELD", "value": None, "reason_code": ["GOVERNANCE_WITHHELD"]}, "GROWTH_REASON_UNREGISTERED"),
    ({"status": "OK", "value": 10 ** 400}, "GROWTH_OK_VALUE_INVALID"),
    ({"status": "OK", "value": -(10 ** 400)}, "GROWTH_OK_VALUE_INVALID"),
])
def test_malformed_growth_types_raise_contract_error_not_python_error(comp, code):
    with pytest.raises(bs.SummaryContractError) as ei:
        bs.growth_summary(_result({"revenue_yoy": comp}))
    assert ei.value.code == code
    assert "10000000000" not in str(ei.value)


@pytest.mark.parametrize("status,reason,expect", [
    (["OK"], None, "SUFFICIENCY_STATUS_UNREGISTERED"),
    ({"s": "MISSING"}, "INSUFFICIENT_HISTORY", "SUFFICIENCY_STATUS_UNREGISTERED"),
    ("MISSING", ["INSUFFICIENT_HISTORY"], "SUFFICIENCY_REASON_UNREGISTERED"),
    ("MISSING", {"c": 1}, "SUFFICIENCY_REASON_UNREGISTERED"),
])
def test_malformed_sufficiency_types_raise_contract_error(status, reason, expect):
    entry = {"metric": "eps_yoy", "calculation_status": status, "reason_code": reason}
    with pytest.raises(bs.SummaryContractError) as ei:
        bs.sufficiency_summary(_result(sufficiency={"eps_yoy": entry}))
    assert ei.value.code == expect


def test_large_finite_int_value_is_accepted():
    g = bs.growth_summary(_result({"revenue_yoy": _ok("revenue_yoy", 10 ** 15)}))
    assert g["components"]["revenue_yoy"]["value"] == 10 ** 15
