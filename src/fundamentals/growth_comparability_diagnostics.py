"""
GCD_V1 growth-comparability diagnostic (Phase 2-B, DEC-069; final spec
claude/p2/2026-12-12-p2b-gcd-final-spec-v2.4.md).

Read-only diagnostic of revenue_cagr_3y: was the prior-period (start)
value that Growth used later restated by 5 % or more?

Principle (spec section 0): the diagnostic LOGIC is independent, the
MEANING of the inputs is Growth's.
  * observations come from the production PIT-gated companyfacts (the same
    object Growth read); the raw document is only scanned for filed dates
    that cannot be interpreted (fail closed, section 3.2);
  * filed dates are interpreted with the production gate rule
    (point_in_time._parse_date: ``date.fromisoformat(value[:10])``). That
    module imports the protected SEC-history module at import time, so the
    rule is mirrored here (as HGD does) and pinned by a CI parity test;
  * the annual period length is sec_normalizer's ANNUAL_MIN_DAYS /
    ANNUAL_MAX_DAYS / annual_duration_days, looked up at call time;
  * the CAGR is recomputed with growth.calculate_cagr_3y itself.

No amounts are ever output. Imports only sec_normalizer and growth
(neither imports the SEC history module).
"""

from __future__ import annotations

import json
import math
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Iterable

from src.fundamentals import growth as growth_module
from src.fundamentals import sec_normalizer

DIAGNOSTIC_VERSION = "GCD_V1"
METRIC = "revenue_cagr_3y"
THRESHOLD_PCT = Decimal(5)
THRESHOLD_TEXT = "5"
FLAG_CHANGED = "PRIOR_PERIOD_VALUE_CHANGED"
PROVENANCE_LEVEL = "REPRODUCTION_CONSISTENT"
LATER_LIST_LIMIT = 20
LATER_FORMS = ("10-K", "10-K/A", "10-KT", "8-K")
FORM_PRIORITY = ("10-K", "10-K/A", "10-KT", "8-K")

S_INSUFFICIENT = "INSUFFICIENT_PROVENANCE"
S_AMBIGUOUS = "AMBIGUOUS_PERIOD"
S_NONPOSITIVE = "BASE_NONPOSITIVE"
S_MISMATCH = "BASE_MISMATCH"
S_NO_LATER = "NO_LATER_FILINGS"
S_CHANGED = "CHANGED"
S_UNCHANGED = "UNCHANGED"
S_ERROR = "ERROR"
STATUSES = (S_INSUFFICIENT, S_AMBIGUOUS, S_NONPOSITIVE, S_MISMATCH, S_NO_LATER, S_CHANGED, S_UNCHANGED, S_ERROR)

# Priority order of every reason (spec 4.1). calc_status_<STATUS> is matched by prefix.
STAGE_OF_REASON = {
    "missing_concept": S_INSUFFICIENT,
    "missing_period": S_INSUFFICIENT,
    "missing_companyfacts": S_INSUFFICIENT,
    "concept_absent": S_INSUFFICIENT,
    "no_annual_start": S_INSUFFICIENT,
    "no_annual_end": S_INSUFFICIENT,
    "unparseable_filed": S_AMBIGUOUS,
    "multi_start_date": S_AMBIGUOUS,
    "multi_value_first_filing": S_AMBIGUOUS,
    "multi_value_same_accession": S_AMBIGUOUS,
    "non_numeric_start": S_NONPOSITIVE,
    "non_finite_start": S_NONPOSITIVE,
    "nonpositive_start": S_NONPOSITIVE,
    "end_value_invalid": S_MISMATCH,
    "calc_status": S_MISMATCH,
    "cagr_not_reproduced": S_MISMATCH,
}
REASON_ORDER = tuple(STAGE_OF_REASON)
# Checks that may be reported as secondary reasons / not_evaluated (v2.2 P12).
SECONDARY_CHECKS = (
    "missing_concept", "missing_period", "missing_companyfacts", "concept_absent",
    "no_annual_start", "no_annual_end", "unparseable_filed", "multi_start_date", "multi_value_first_filing",
    "non_numeric_start", "non_finite_start", "nonpositive_start",
)
REASON_PIT_GUARD = "pit_guard_violation"
REASON_UNEXPECTED_PREFIX = "unexpected_exception:"

LATER_FIELDS = ("later", "later_count", "valid_later_count", "invalid_later_count", "later_truncated")
EXCLUDED_FIELDS = ("excluded_nonannual_count_start", "excluded_nonannual_count_end",
                   "excluded_nonannual_count_later", "excluded_form_count_later")


class GrowthComparabilityError(Exception):
    """Internal error; the message is a fixed code only (never a value)."""


class UnsupportedValueType(GrowthComparabilityError):
    """A companyfacts value of a type outside the identity-key table (spec 3.5 row 8)."""


# ------------------------------------------------------------------ dates
def gate_date(value: Any) -> date | None:
    """Same rule as production point_in_time._parse_date (pinned by a CI parity test)."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def _strict_period(value: Any) -> date | None:
    """A Growth period end must be an exact YYYY-MM-DD calendar date (missing_period otherwise)."""
    if not isinstance(value, str):
        return None
    try:
        d = datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        return None
    return d if d.isoformat() == value else None


def _is_annual(obs: dict) -> bool:
    days = sec_normalizer.annual_duration_days(obs)
    return days is not None and sec_normalizer.ANNUAL_MIN_DAYS <= days <= sec_normalizer.ANNUAL_MAX_DAYS


# ------------------------------------------------------------ identity key
def _n(d: Decimal) -> str:
    """Context-free canonical form of a finite Decimal (spec 3.5 / v2.3.4 D.1)."""
    if d.is_zero():
        return "0"
    sign, digits, exp = d.as_tuple()
    digits = list(digits)
    while len(digits) > 1 and digits[-1] == 0:
        digits.pop()
        exp += 1
    return ("-" if sign else "") + "".join(str(x) for x in digits) + "E" + str(exp)


def _nonfinite_label(neg: bool, nan: bool) -> str:
    return "NaN" if nan else ("-Infinity" if neg else "+Infinity")


def identity_key(value: Any) -> tuple:
    """Deterministic identity of one parsed companyfacts value (spec 3.5)."""
    if isinstance(value, bool):
        return ("bool", "true" if value else "false")
    if value is None:
        return ("null",)
    if isinstance(value, int):
        return ("num", _n(Decimal(value)))
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return ("nonfinite", _nonfinite_label(value < 0, math.isnan(value)))
        return ("num", _n(Decimal(repr(value))))
    if isinstance(value, Decimal):
        if value.is_nan():
            return ("nonfinite", "NaN")
        if value.is_infinite():
            return ("nonfinite", _nonfinite_label(value.is_signed(), False))
        return ("num", _n(value))
    if isinstance(value, str):
        return ("str", value)
    if isinstance(value, (list, dict)):
        text = json.dumps(_tagged(value), sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
        return ("json", text)
    raise UnsupportedValueType("UNSUPPORTED_VALUE_TYPE")


def _tagged(value: Any) -> Any:
    if isinstance(value, list):
        return ["list", [_tagged(x) for x in value]]
    if isinstance(value, dict):
        if not all(isinstance(k, str) for k in value):
            raise UnsupportedValueType("UNSUPPORTED_VALUE_TYPE")
        return [["dict"], [[k, _tagged(value[k])] for k in sorted(value)]]
    return list(identity_key(value))


def _numeric(key: tuple) -> Decimal | None:
    return Decimal(key[1]) if key[0] == "num" else None


def _invalid_kind(key: tuple) -> str | None:
    if key[0] == "num":
        return None
    return "non_finite" if key[0] == "nonfinite" else "non_numeric"


# ------------------------------------------------------------ observations
def _observations(companyfacts: Any, namespace: str, concept: str, unit: str) -> list[dict] | None:
    """The unit's observation list, or None when the concept / unit is absent."""
    facts = companyfacts.get("facts") if isinstance(companyfacts, dict) else None
    concepts = facts.get(namespace) if isinstance(facts, dict) else None
    block = concepts.get(concept) if isinstance(concepts, dict) else None
    units = block.get("units") if isinstance(block, dict) else None
    obs = units.get(unit) if isinstance(units, dict) else None
    if not isinstance(obs, list):
        return None
    return [o for o in obs if isinstance(o, dict)]


def _form_rank(form: Any) -> tuple:
    if form in FORM_PRIORITY:
        return (0, FORM_PRIORITY.index(form), "")
    return (1, 0, form if isinstance(form, str) else "")


def _rep_key(obs: dict) -> tuple:
    accn = obs.get("accn")
    return _form_rank(obs.get("form")) + ((accn if isinstance(accn, str) else ""),)


def _representative(rows: list[dict]) -> tuple[dict, list[dict]]:
    """Audit-only representative of same-day rows and the other (accn, form) pairs (v2.3 P13)."""
    ordered = sorted(rows, key=_rep_key)
    rep = ordered[0]
    seen = {(rep.get("accn"), rep.get("form"))}
    alternates = []
    for o in ordered[1:]:
        pair = (o.get("accn"), o.get("form"))
        if pair not in seen:
            seen.add(pair)
            alternates.append({"accn": _str_or_none(pair[0]), "form": _str_or_none(pair[1])})
    return rep, alternates


def _str_or_none(v: Any) -> str | None:
    return v if isinstance(v, str) else None


def _pct(d: Decimal) -> str:
    return str(d.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


# ------------------------------------------------------------ block shape
def _skeleton(concept=None, unit=None, cutoff=None, start_end=None, end_end=None) -> dict:
    side = lambda key, val: {key: val, "accn": None, "form": None, "filed": None, "value_status": None,
                              "same_day_alternates": None}
    evidence = {
        "provenance_level": PROVENANCE_LEVEL,
        "concept": concept, "unit": unit, "sec_filed_cutoff_date": cutoff,
        "start": side("start_period_end", start_end),
        "end": side("end_period_end", end_end),
        "later": None, "later_count": None, "valid_later_count": None, "invalid_later_count": None,
        "later_truncated": None, "max_d_pct": None,
    }
    evidence.update({k: None for k in EXCLUDED_FIELDS})
    return {
        "diagnostic_version": DIAGNOSTIC_VERSION,
        "metric": METRIC,
        "primary_status": None,
        "reason": None,
        "secondary_reasons": [],
        "not_evaluated": [],
        "flag": None,
        "threshold_pct": THRESHOLD_TEXT,
        "evidence": evidence,
    }


def _cagr_component(growth_result: Any) -> dict | None:
    comps = growth_result.get("components") if isinstance(growth_result, dict) else None
    comp = comps.get(METRIC) if isinstance(comps, dict) else None
    return comp if isinstance(comp, dict) else None


def should_diagnose(growth_result: Any) -> bool:
    """Stage 1: a block exists only when Growth's revenue_cagr_3y is OK."""
    comp = _cagr_component(growth_result)
    return comp is not None and comp.get("status") == "OK"


def error_block(exc: BaseException, growth_result: Any = None) -> dict:
    """ERROR block for an isolated exception: class name only (no message, no values)."""
    comp = _cagr_component(growth_result) or {}
    block = _skeleton(start_end=_str_or_none(comp.get("start_period_end")),
                      end_end=_str_or_none(comp.get("end_period_end")))
    block["primary_status"] = S_ERROR
    block["reason"] = REASON_UNEXPECTED_PREFIX + type(exc).__name__
    return block


# ------------------------------------------------------------ diagnosis
def _period_view(gated_obs: list[dict], raw_obs: list[dict] | None, period: str) -> dict:
    """Stage 2/3 facts for one period (start or end) -- spec 3.2 / 3.3 / 4.1."""
    raw_target = [o for o in (raw_obs or []) if o.get("end") == period and _is_annual(o)]
    unparseable = any(gate_date(o.get("filed")) is None for o in raw_target)
    at_end = [o for o in gated_obs if o.get("end") == period]
    annual = [o for o in at_end if _is_annual(o)]
    view = {"unparseable": unparseable, "annual": annual,
            "excluded_nonannual": None if unparseable else len(at_end) - len(annual),
            "first_date": None, "first_rows": [], "first_keys": set(), "starts": set()}
    if annual:
        view["first_date"] = min(gate_date(o.get("filed")) for o in annual)
        view["first_rows"] = [o for o in annual if gate_date(o.get("filed")) == view["first_date"]]
        view["first_keys"] = {identity_key(o.get("val")) for o in view["first_rows"]}
        view["starts"] = {o.get("start") for o in annual}
    return view


def _accession_conflict(rows: Iterable[dict]) -> bool:
    by_accn: dict[Any, set] = {}
    for o in rows:
        by_accn.setdefault(o.get("accn"), set()).add(identity_key(o.get("val")))
    return any(len(keys) > 1 for keys in by_accn.values())


def diagnose_revenue_cagr_comparability(
    *,
    growth_result: dict,
    revenue_metric: Any,
    gated_companyfacts: Any,
    raw_companyfacts: Any,
    sec_cutoff: date,
) -> dict | None:
    """Return the block, or None when the ticker is not diagnosed (NOT_APPLICABLE).
    Raises on internal errors (the caller isolates them as ERROR)."""
    if not should_diagnose(growth_result):
        return None
    comp = _cagr_component(growth_result)
    metric = revenue_metric if isinstance(revenue_metric, dict) else {}
    ns, concept, unit = metric.get("namespace"), metric.get("concept"), metric.get("unit")
    sp_raw, ep_raw = comp.get("start_period_end"), comp.get("end_period_end")
    block = _skeleton(_str_or_none(concept), _str_or_none(unit), sec_cutoff.isoformat(),
                      _str_or_none(sp_raw), _str_or_none(ep_raw))
    ev = block["evidence"]

    failing: list[str] = []
    evaluated: set[str] = set()

    def check(name: str, fails: bool) -> None:
        evaluated.add(name)
        if fails:
            failing.append(name)

    # ---- stage 2 (always-evaluable checks)
    have_concept = all(isinstance(x, str) and x for x in (ns, concept, unit))
    have_period = _strict_period(sp_raw) is not None and _strict_period(ep_raw) is not None
    have_cf = isinstance(gated_companyfacts, dict) and isinstance(raw_companyfacts, dict)
    check("missing_concept", not have_concept)
    check("missing_period", not have_period)
    check("missing_companyfacts", not have_cf)

    start = end = None
    if have_concept and have_cf:
        raw_obs = _observations(raw_companyfacts, ns, concept, unit)
        gated_obs = _observations(gated_companyfacts, ns, concept, unit) or []
        check("concept_absent", raw_obs is None)
        if raw_obs is not None and have_period:
            start = _period_view(gated_obs, raw_obs, sp_raw)
            end = _period_view(gated_obs, raw_obs, ep_raw)
            check("no_annual_start", not start["annual"])
            check("no_annual_end", not end["annual"])
            check("unparseable_filed", start["unparseable"] or end["unparseable"])
            check("multi_start_date", len(start["starts"]) > 1 or len(end["starts"]) > 1)
            if start["annual"] or end["annual"]:
                check("multi_value_first_filing", len(start["first_keys"]) > 1 or len(end["first_keys"]) > 1)
            ev["excluded_nonannual_count_start"] = start["excluded_nonannual"]
            ev["excluded_nonannual_count_end"] = end["excluded_nonannual"]

    # ---- later candidates (filters complete only when V_first's filing date is known)
    later_obs: list[dict] = []
    if start is not None and start["first_date"] is not None and not start["unparseable"]:
        after = [o for o in gated_obs if o.get("end") == sp_raw and gate_date(o.get("filed")) > start["first_date"]]
        annual_after = [o for o in after if _is_annual(o)]
        later_obs = [o for o in annual_after if o.get("form") in LATER_FORMS]
        ev["excluded_nonannual_count_later"] = len(after) - len(annual_after)
        ev["excluded_form_count_later"] = len(annual_after) - len(later_obs)

    stage2_failed = any(STAGE_OF_REASON[r] == S_INSUFFICIENT for r in failing)
    if start is not None and not stage2_failed:
        # primary path only: one value per (period, accession), after the filters
        conflict = (_accession_conflict(start["first_rows"] + later_obs)
                    or _accession_conflict(end["first_rows"]))
        check("multi_value_same_accession", conflict)

    # ---- stage 4: V_first (needs exactly one first-filing value)
    v_first = v_end = None
    if start is not None and len(start["first_keys"]) == 1:
        rep, alts = _representative(start["first_rows"])
        v_first = rep.get("val")
        key = identity_key(v_first)
        ev["start"].update(accn=_str_or_none(rep.get("accn")), form=_str_or_none(rep.get("form")),
                           filed=_str_or_none(rep.get("filed")), same_day_alternates=alts)
        if key[0] == "nonfinite":
            ev["start"]["value_status"] = "non_finite"
        elif key[0] != "num":
            ev["start"]["value_status"] = "non_numeric"
        elif _numeric(key) <= 0:
            ev["start"]["value_status"] = "nonpositive"
        else:
            ev["start"]["value_status"] = "ok"
        check("non_numeric_start", key[0] not in ("num", "nonfinite"))
        check("non_finite_start", key[0] == "nonfinite")
        check("nonpositive_start", key[0] == "num" and _numeric(key) <= 0)
    if end is not None and len(end["first_keys"]) == 1:
        rep, alts = _representative(end["first_rows"])
        v_end = rep.get("val")
        key = identity_key(v_end)
        ev["end"].update(accn=_str_or_none(rep.get("accn")), form=_str_or_none(rep.get("form")),
                         filed=_str_or_none(rep.get("filed")), same_day_alternates=alts,
                         value_status="ok" if key[0] == "num" else ("non_finite" if key[0] == "nonfinite" else "non_numeric"))

    # ---- stage 5: reproduction (only when every earlier stage passed)
    if not failing and v_first is not None and v_end is not None:
        if ev["end"]["value_status"] != "ok":
            check("end_value_invalid", True)
        else:
            calc = growth_module.calculate_cagr_3y(METRIC, v_first, v_end, years=3)
            if calc.get("status") != "OK":
                evaluated.add("calc_status")
                failing.append("calc_status_" + str(calc.get("status")))
            else:
                check("cagr_not_reproduced", calc.get("value") != comp.get("value"))

    if failing:
        ordered = sorted(failing, key=lambda r: REASON_ORDER.index("calc_status" if r.startswith("calc_status_") else r))
        primary = ordered[0]
        block["primary_status"] = STAGE_OF_REASON["calc_status" if primary.startswith("calc_status_") else primary]
        block["reason"] = primary
        block["secondary_reasons"] = [r for r in ordered[1:] if r in SECONDARY_CHECKS]
        block["not_evaluated"] = [c for c in SECONDARY_CHECKS if c not in evaluated]
        _assert_serializable(block)
        return block

    # ---- stage 6: later groups, D, judgement
    v0 = _numeric(identity_key(v_first))
    groups: dict[tuple, list[dict]] = {}
    for o in later_obs:
        groups.setdefault((gate_date(o.get("filed")), identity_key(o.get("val"))), []).append(o)
    entries = []
    max_d = None
    for (filed_d, key), rows in groups.items():
        rep, alts = _representative(rows)
        value = _numeric(key)
        d = None if value is None else abs(value - v0) / abs(v0) * 100
        if d is not None:
            max_d = d if max_d is None or d > max_d else max_d
        entries.append(((filed_d, _str_or_none(rep.get("accn")) or ""), {
            "accn": _str_or_none(rep.get("accn")),
            "form": _str_or_none(rep.get("form")),
            "filed": _str_or_none(rep.get("filed")),
            "value_status": "ok" if value is not None else "invalid_value",
            "invalid_kind": _invalid_kind(key),
            "d_pct": None if d is None else _pct(d),
            "observation_count": len(rows),
            "same_day_alternates": alts,
        }))
    entries.sort(key=lambda e: e[0])
    valid = sum(1 for _k, e in entries if e["value_status"] == "ok")
    ev["later_count"] = len(entries)
    ev["valid_later_count"] = valid
    ev["invalid_later_count"] = len(entries) - valid
    ev["max_d_pct"] = None if max_d is None else _pct(max_d)
    if valid == 0:
        block["primary_status"] = S_NO_LATER
    elif max_d >= THRESHOLD_PCT:
        block["primary_status"], block["flag"] = S_CHANGED, FLAG_CHANGED
    else:
        block["primary_status"] = S_UNCHANGED

    # ---- guard: every observation used for the judgement was public by the cutoff
    used = start["first_rows"] + end["first_rows"] + later_obs
    if any(gate_date(o.get("filed")) is None or gate_date(o.get("filed")) > sec_cutoff for o in used):
        block["primary_status"], block["reason"], block["flag"] = S_ERROR, REASON_PIT_GUARD, None

    # ---- output assembly (runs whatever the guard said; spec 4.2)
    ev["later"] = [e for _k, e in entries[:LATER_LIST_LIMIT]]
    ev["later_truncated"] = len(entries) > LATER_LIST_LIMIT
    _assert_serializable(block)
    return block


def _assert_serializable(block: dict) -> None:
    try:
        json.dumps(block, allow_nan=False)
    except (TypeError, ValueError):
        raise GrowthComparabilityError("EVIDENCE_NOT_SERIALIZABLE") from None


# ------------------------------------------------------------ batch helpers
def block_of(result: Any) -> dict | None:
    """The GCD block of one pipeline result (None when the stage is absent)."""
    stages = result.get("stages") if isinstance(result, dict) else None
    stage = stages.get("growth_comparability") if isinstance(stages, dict) else None
    block = stage.get(METRIC) if isinstance(stage, dict) else None
    return block if isinstance(block, dict) else None
