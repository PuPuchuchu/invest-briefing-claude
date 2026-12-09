"""
History-gap diagnostics for revenue_cagr_3y (B-2, design v2.4.2, HGD_V1).

What this module does
---------------------
When Growth reports revenue_cagr_3y = MISSING although the latest annual
record is known (B5.1 `end_period_end`), this module classifies WHY the
3-year-earlier annual revenue is absent:

    R1 COMPARATIVE_ONLY      the target year exists only as a comparative in later 10-Ks
    R2 TAG_DISCONTINUITY     the target year is reported under another revenue tag
    R3 INSUFFICIENT_HISTORY  no annual monetary fact for the target year exists at all
    R4 / R5 / ERROR          HISTORY_GAP_UNRESOLVED (R5 carries a reason, see REASON_PRIORITY)

Boundaries (design v2.4.2 section 1)
------------------------------------
* Read-only: Growth results, scores and inputs are never changed; values
  (`val`) are read only inside the R2 group comparison of the 5 revenue tags.
* No governance data is read (stages['eligibility_gate'] is never passed in).
* The protected history module is neither imported nor needed.
* Pure function: no I/O, no logging. The caller isolates exceptions.

The annual-observation definition is IMPORTED from sec_normalizer
(is_annual_observation, annual_duration_days, ANNUAL_MIN_DAYS,
ANNUAL_MAX_DAYS) and looked up at call time, never re-implemented.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Iterable

from src.fundamentals import sec_normalizer
from src.fundamentals import growth as growth_module

DIAGNOSTIC_VERSION = "HGD_V1"
METRIC = "revenue_cagr_3y"

CODE_BY_RULE = {
    "R1": "COMPARATIVE_ONLY",
    "R2": "TAG_DISCONTINUITY",
    "R3": "INSUFFICIENT_HISTORY",
    "R4": "HISTORY_GAP_UNRESOLVED",
    "R5": "HISTORY_GAP_UNRESOLVED",
    "ERROR": "HISTORY_GAP_UNRESOLVED",
}
DIAGNOSTIC_CODES = frozenset(CODE_BY_RULE.values())
RULES = ("R1", "R2", "R3", "R4", "R5", "ERROR")

ALTERNATIVE_TAGS = (
    "Revenues",
    "RevenueFromContractWithCustomerExcludingAssessedTax",
    "RevenueFromContractWithCustomerIncludingAssessedTax",
    "SalesRevenueNet",
)
ALTERNATIVE_NAMESPACE = "us-gaap"

TEN_K_FAMILY = ("10-K", "10-K/A", "10-KT", "10-KT/A")
TRANSITION_FORMS = ("10-KT", "10-KT/A")
FOREIGN_FORMS = ("20-F", "20-F/A", "40-F", "40-F/A")
CURRENCY_LIKE_UNIT = re.compile(r"^[A-Z]{3}$")

WINDOW_DAYS = 21
WITHIN_DAYS = 365
CHAIN_MIN_DAYS, CHAIN_MAX_DAYS = 1074, 1116
OBSERVATION_LIMIT = 10
LIST_LIMIT = 5

REASON_PRIORITY = (
    "OUT_OF_SCOPE_FOREIGN_ISSUER_FORMS",
    "REQUIRED_FIELD_MISSING",
    "TRANSITION_SIGNAL_PRESENT",
    "FY_ZERO_DAY_GAP",
    "FY_BASIS_UNVERIFIED",
    "TARGET_PERIOD_AMBIGUOUS",
    "AMENDMENT_IN_TARGET",
    "SELECTED_TARGET_NON_REPRESENTATIVE",
    "R1_PARTIAL",
    "ALTERNATIVE_VALUE_CONFLICT",
    "NO_ALTERNATIVE_ACCEPTED",
    "R3_INCONCLUSIVE",
    "R3_FOUND",
)

# F-check detail codes -> (kind, reason)
DETAIL = {
    "LATEST_ORIGINAL_NOT_FOUND": ("INFORMATION_GAP", "FY_BASIS_UNVERIFIED"),
    "LATEST_FY_MULTIPLE": ("CHECK_FAILED", "FY_BASIS_UNVERIFIED"),
    "LATEST_FY_INVALID": ("CHECK_FAILED", "FY_BASIS_UNVERIFIED"),
    "PIPELINE_FY_UNAVAILABLE": ("INFORMATION_GAP", "FY_BASIS_UNVERIFIED"),
    "PIPELINE_FY_MISMATCH": ("CHECK_FAILED", "FY_BASIS_UNVERIFIED"),
    "TARGET_PERIOD_MULTIPLE": ("CHECK_FAILED", "TARGET_PERIOD_AMBIGUOUS"),
    "TRANSITION_SIGNAL": ("SIGNAL", "TRANSITION_SIGNAL_PRESENT"),
    "ZERO_DAY_GAP": ("SIGNAL", "FY_ZERO_DAY_GAP"),
    "AMBIGUOUS": ("CHECK_FAILED", "FY_BASIS_UNVERIFIED"),
    "BROKEN_NO_CANDIDATE": ("CHECK_FAILED", "FY_BASIS_UNVERIFIED"),
    "BROKEN_P0_OUTSIDE_WINDOW": ("CHECK_FAILED", "FY_BASIS_UNVERIFIED"),
    "BROKEN_DATE_DIFF": ("CHECK_FAILED", "FY_BASIS_UNVERIFIED"),
    "P0_NOT_TARGET_PERIOD": ("CHECK_FAILED", "FY_BASIS_UNVERIFIED"),
}

EMPTY_IDENTITY_TABLE = {"version": "HGD_V1-EMPTY", "entries": []}


class HistoryGapDiagnosticError(Exception):
    """Internal-consistency failure. The message is a fixed code only (no
    tag names, dates or values)."""


class IdentityTableInvalid(HistoryGapDiagnosticError):
    """Global configuration error: the identity table is invalid."""


class EvidenceNotSerializable(HistoryGapDiagnosticError):
    """Per-ticker error: the evidence could not be serialised to JSON."""


class InputContractViolation(HistoryGapDiagnosticError):
    """An input broke the contract (e.g. a gated fact filed after the cutoff)."""


# ------------------------------------------------------------------ dates
def _pdate(value: Any) -> date | None:
    """Same rule as production sec_normalizer._parse_iso_date (strptime)."""
    if not isinstance(value, str):
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        return None


def _gate_date(value: Any) -> date | None:
    """Same rule as production point_in_time._parse_date for filed values."""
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


def _strict_date(value: Any) -> date | None:
    d = _pdate(value)
    return d if d is not None and d.isoformat() == value else None


def _minus_three_years(d: date) -> date:
    try:
        return d.replace(year=d.year - 3)
    except ValueError:
        return d.replace(year=d.year - 3, day=28)


def _within_365(obs: dict) -> bool:
    filed, end = _gate_date(obs.get("filed")), _pdate(obs.get("end"))
    return filed is not None and end is not None and filed <= end + timedelta(days=WITHIN_DAYS)


# --------------------------------------------------------- production defs
def _annual_days(obs: dict):
    return sec_normalizer.annual_duration_days(obs)


def _in_annual_range(days) -> bool:
    return days is not None and sec_normalizer.ANNUAL_MIN_DAYS <= days <= sec_normalizer.ANNUAL_MAX_DAYS


def _is_frp(obs: dict) -> bool:
    return sec_normalizer.is_annual_observation(obs) and _in_annual_range(_annual_days(obs))


def _valid_fy(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _norm_val(value: Any) -> Decimal | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float) and value.is_integer() and abs(value) < 2 ** 53:
        return Decimal(int(value))
    return None


# ------------------------------------------------------------ fact access
def _iter_facts(companyfacts: Any) -> Iterable[tuple[str, str, str, dict]]:
    facts = (companyfacts or {}).get("facts") if isinstance(companyfacts, dict) else None
    if not isinstance(facts, dict):
        return
    for namespace, concepts in facts.items():
        if not isinstance(concepts, dict):
            continue
        for concept, concept_data in concepts.items():
            units = concept_data.get("units") if isinstance(concept_data, dict) else None
            if not isinstance(units, dict):
                continue
            for unit, observations in units.items():
                if not isinstance(observations, list):
                    continue
                for obs in observations:
                    if isinstance(obs, dict):
                        yield namespace, concept, unit, obs


# ------------------------------------------------------- identity table
def validate_identity_table(table: Any) -> dict:
    """Return the normalised APPROVED entries; raise IdentityTableInvalid on
    any defect (design 9-2). The table is a versioned repository constant."""
    if not isinstance(table, dict) or not isinstance(table.get("version"), str) or not table["version"]:
        raise IdentityTableInvalid("IDENTITY_TABLE_SHAPE")
    entries = table.get("entries")
    if not isinstance(entries, list):
        raise IdentityTableInvalid("IDENTITY_TABLE_SHAPE")
    allowed = {f"{ALTERNATIVE_NAMESPACE}:{t}" for t in ALTERNATIVE_TAGS}
    ids, approved = set(), []
    for e in entries:
        if not isinstance(e, dict):
            raise IdentityTableInvalid("IDENTITY_ENTRY_SHAPE")
        for k in ("id", "concept_a", "concept_b", "status", "basis_doc", "approved_by", "approved_on"):
            if not isinstance(e.get(k), str) or not e[k]:
                raise IdentityTableInvalid("IDENTITY_ENTRY_FIELD")
        if e["id"] in ids:
            raise IdentityTableInvalid("IDENTITY_ENTRY_DUPLICATE_ID")
        ids.add(e["id"])
        if e["concept_a"] not in allowed or e["concept_b"] not in allowed or e["concept_a"] == e["concept_b"]:
            raise IdentityTableInvalid("IDENTITY_ENTRY_CONCEPT")
        if e["status"] not in ("APPROVED", "REVOKED") or _strict_date(e["approved_on"]) is None:
            raise IdentityTableInvalid("IDENTITY_ENTRY_FIELD")
        scope = e.get("scope")
        if not isinstance(scope, dict) or "cik" not in scope:
            raise IdentityTableInvalid("IDENTITY_ENTRY_SCOPE")
        cik = scope["cik"]
        if not (cik == "ALL" or (isinstance(cik, int) and not isinstance(cik, bool))):
            raise IdentityTableInvalid("IDENTITY_ENTRY_SCOPE")
        bounds = []
        for k in ("period_end_from", "period_end_to"):
            v = scope.get(k)
            if v is None:
                bounds.append(None)
            else:
                d = _strict_date(v)
                if d is None:
                    raise IdentityTableInvalid("IDENTITY_ENTRY_SCOPE")
                bounds.append(d)
        if bounds[0] is not None and bounds[1] is not None and bounds[0] > bounds[1]:
            raise IdentityTableInvalid("IDENTITY_ENTRY_SCOPE")
        if e["status"] == "APPROVED":
            pair = tuple(sorted((e["concept_a"], e["concept_b"])))
            approved.append({"id": e["id"], "pair": pair, "cik": cik, "from": bounds[0], "to": bounds[1]})
    for i, a in enumerate(approved):
        for b in approved[i + 1:]:
            if a["pair"] != b["pair"]:
                continue
            cik_overlap = a["cik"] == "ALL" or b["cik"] == "ALL" or a["cik"] == b["cik"]
            lo = max([d for d in (a["from"], b["from"]) if d is not None], default=None)
            hi = min([d for d in (a["to"], b["to"]) if d is not None], default=None)
            if cik_overlap and (lo is None or hi is None or lo <= hi):
                raise IdentityTableInvalid("IDENTITY_ENTRY_OVERLAP")
    return {"version": table["version"], "approved": approved}


def _identity_entry(identity: dict, pair: tuple, cik: Any, period_end: date | None):
    for e in identity["approved"]:
        if e["pair"] != pair:
            continue
        if e["cik"] != "ALL" and e["cik"] != cik:
            continue
        if period_end is None:
            continue
        if (e["from"] is None or e["from"] <= period_end) and (e["to"] is None or period_end <= e["to"]):
            return e
    return None


# ------------------------------------------------------------ field checks
def _field_defects(obs: dict) -> tuple[list[str], list[str]]:
    """Design 5-2. Returns (missing, malformed) field names; no early return."""
    missing, bad = [], []
    form = obs.get("form")
    if form is None:
        missing.append("form")
        possible_10k = True
    elif not (isinstance(form, str) and form != "" and form == form.strip()):
        bad.append("form")
        possible_10k = True
    else:
        possible_10k = form in TEN_K_FAMILY
    if not possible_10k or "start" not in obs:
        return missing, bad
    for k in ("start", "end", "filed"):
        v = obs.get(k)
        if v is None:
            missing.append(k)
        elif _strict_date(v) is None:
            bad.append(k)
    fp = obs.get("fp")
    if fp is None:
        missing.append("fp")
    elif not (isinstance(fp, str) and fp != "" and fp == fp.strip()):
        bad.append("fp")
    fy = obs.get("fy")
    if fy is None:
        missing.append("fy")
    elif not _valid_fy(fy):
        bad.append("fy")
    return missing, bad


# ------------------------------------------------------------- FY chain
def _frp_map(observations: Iterable[dict], tag_names: dict | None = None, tag: str | None = None) -> dict:
    m: dict = {}
    for obs in observations:
        if _is_frp(obs):
            m.setdefault(_pdate(obs["end"]), {}).setdefault(_pdate(obs["start"]), set()).add(tag)
    return m


def _merge_frp(*maps: dict) -> dict:
    out: dict = {}
    for m in maps:
        for end, starts in m.items():
            for start, tags in starts.items():
                out.setdefault(end, {}).setdefault(start, set()).update(tags)
    return out


def _fy_chain(frp: dict, latest_end: date, window: tuple, transition: bool) -> dict:
    """Design 8-2. frp: {end: {start: {tags}}}."""
    periods, cur = [], latest_end
    failure = None
    status = None
    for step in (3, 2, 1, 0):
        starts = frp.get(cur, {})
        if len(starts) > 1:
            cands = sorted(starts)
            status = "AMBIGUOUS"
            failure = {"kind": "AMBIGUOUS", "step": step, "expected_end": cur.isoformat(),
                       "candidate_starts": [s.isoformat() for s in cands[:LIST_LIMIT]],
                       "candidate_start_count": len(cands), "candidate_starts_truncated": len(cands) > LIST_LIMIT}
            break
        if not starts:
            zero = bool(periods) and (_pdate(periods[-1]["start"]) in frp)
            status = "ZERO_DAY_GAP" if zero else "BROKEN_NO_CANDIDATE"
            failure = {"kind": status, "step": step, "expected_end": cur.isoformat(),
                       "candidate_starts": [], "candidate_start_count": 0, "candidate_starts_truncated": False}
            break
        start, tags = next(iter(starts.items()))
        periods.append({"start": start.isoformat(), "end": cur.isoformat(),
                        "source_tags": sorted(t for t in tags if t)})
        cur = start - timedelta(days=1)
    if status is None:
        p0_end = _pdate(periods[-1]["end"])
        if not window[0] <= p0_end <= window[1]:
            status = "BROKEN_P0_OUTSIDE_WINDOW"
        elif not CHAIN_MIN_DAYS <= (latest_end - p0_end).days <= CHAIN_MAX_DAYS:
            status = "BROKEN_DATE_DIFF"
        else:
            status = "PASS"
        if status != "PASS":
            failure = {"kind": status, "step": 0, "expected_end": None, "candidate_starts": [],
                       "candidate_start_count": 0, "candidate_starts_truncated": False}
    if transition:
        status = "TRANSITION_FILING_FOUND"
        failure = {"kind": "TRANSITION_FILING_FOUND", "step": None, "expected_end": None, "candidate_starts": [],
                   "candidate_start_count": 0, "candidate_starts_truncated": False}
    p0 = (periods[-1]["start"], periods[-1]["end"]) if len(periods) == 4 else None
    return {"status": status, "periods": periods, "failure": failure, "p0": p0}


# ------------------------------------------------------------ R2 groups
def _groups_by_period(observations: Iterable[dict]) -> dict:
    g: dict = {}
    for obs in observations:
        if _is_frp(obs) or (obs.get("form") == "10-K/A" and _pdate(obs.get("start")) and _pdate(obs.get("end"))):
            g.setdefault((_pdate(obs["start"]), _pdate(obs["end"])), []).append(obs)
    return g


def _group_values(rows: list[dict]):
    vals = set()
    for obs in rows:
        v = _norm_val(obs.get("val"))
        if v is None:
            return None
        vals.add(v)
    return vals


# ----------------------------------------------------------- R3 helpers
def _unverifiable_may_hide_annual(obs: dict, window: tuple) -> bool:
    """Design 10-3 rules 1..6."""
    if obs.get("end") is None:
        return True
    e = _pdate(obs.get("end"))
    if e is None:
        return True
    if not window[0] <= e <= window[1]:
        return False
    if "start" not in obs:
        return False
    if _pdate(obs.get("start")) is None:
        return True
    return _in_annual_range(_annual_days(obs))


def _r3_scan(gated_rows: list, window: tuple, filed_unverifiable: int) -> dict:
    causes = {"end_missing": 0, "end_null": 0, "end_malformed": 0, "start_null": 0, "start_malformed": 0,
              "filed_unverifiable": filed_unverifiable}
    groups, tags, units = set(), set(), set()
    for namespace, concept, unit, obs in gated_rows:
        if not isinstance(unit, str) or not CURRENCY_LIKE_UNIT.match(unit):
            continue
        if "end" not in obs:
            causes["end_missing"] += 1
            continue
        if obs.get("end") is None:
            causes["end_null"] += 1
            continue
        e = _pdate(obs.get("end"))
        if e is None:
            causes["end_malformed"] += 1
            continue
        if not window[0] <= e <= window[1] or "start" not in obs:
            continue
        if obs.get("start") is None:
            causes["start_null"] += 1
            continue
        s = _pdate(obs.get("start"))
        if s is None:
            causes["start_malformed"] += 1
            continue
        if _in_annual_range(_annual_days(obs)):
            groups.add((namespace, concept, unit, s, e))
            tags.add((namespace, concept))
            units.add(unit)
    inconclusive = sum(causes.values())
    result = "FOUND" if groups else ("INCONCLUSIVE" if inconclusive else "NONE_FOUND")
    unit_list = sorted(units)
    return {
        "result": result,
        "matched_group_count": len(groups),
        "matched_tag_count": len(tags),
        "matched_unit_count": len(units),
        "matched_unit_strings": unit_list[:LIST_LIMIT],
        "matched_unit_strings_truncated": len(unit_list) > LIST_LIMIT,
        "inconclusive_observation_count": inconclusive,
        "inconclusive_causes": causes,
        "governance_exclusion": "NOT_APPLIED",
        "governance_exclusion_complete": None,
        "excluded_tag_match_count": None,
    }


# ---------------------------------------------------------------- main
def _precondition(growth_result: Any, revenue_metric: Any):
    """Design 2 (P-1..P-5, plus the selected tag must be known). Returns
    (latest_end, selected) or None when the ticker is not diagnosed."""
    comps = (growth_result or {}).get("components") if isinstance(growth_result, dict) else None
    comp = comps.get(METRIC) if isinstance(comps, dict) else None
    if not isinstance(comp, dict) or comp.get("status") != "MISSING":
        return None
    if "end_period_end" not in comp or "start_period_end" in comp:
        return None
    latest_end = _pdate(comp.get("end_period_end"))
    if latest_end is None:
        return None
    if not isinstance(revenue_metric, dict) or revenue_metric.get("status") != "OK":
        return None
    sel = (revenue_metric.get("namespace"), revenue_metric.get("concept"), revenue_metric.get("unit"))
    if not all(isinstance(x, str) and x for x in sel):
        return None
    return latest_end, sel


def should_diagnose(growth_result: Any, revenue_metric: Any) -> bool:
    return _precondition(growth_result, revenue_metric) is not None


def diagnose_revenue_cagr_history_gap(
    *,
    growth_result: dict,
    revenue_metric: dict,
    gated_companyfacts: dict,
    raw_companyfacts: dict,
    sec_cutoff: date,
    revenue_history: Any,
    cik: Any = None,
    identity_table: dict | None = None,
) -> dict | None:
    """Return the diagnostic block, or None when the ticker is not diagnosed.
    Raises on internal errors (the caller isolates them as rule ERROR)."""
    pre = _precondition(growth_result, revenue_metric)
    if pre is None:
        return None
    latest_end, (sel_ns, sel_concept, sel_unit) = pre
    identity = validate_identity_table(EMPTY_IDENTITY_TABLE if identity_table is None else identity_table)

    target = _minus_three_years(latest_end)
    window = (target - timedelta(days=WINDOW_DAYS), target + timedelta(days=WINDOW_DAYS))
    relevant_range = (window[0], latest_end)

    gated_rows = list(_iter_facts(gated_companyfacts))
    for _, _, _, obs in gated_rows:
        filed = _gate_date(obs.get("filed"))
        if filed is None or filed > sec_cutoff:
            raise InputContractViolation("GATED_FACT_AFTER_CUTOFF")
    unverifiable = [r for r in _iter_facts(raw_companyfacts) if _gate_date(r[3].get("filed")) is None]

    sel_key = (sel_ns, sel_concept)
    rev_keys = [sel_key] + [(ALTERNATIVE_NAMESPACE, t) for t in ALTERNATIVE_TAGS if (ALTERNATIVE_NAMESPACE, t) != sel_key]
    rev_obs = {k: [o for ns, c, u, o in gated_rows if (ns, c) == k and u == sel_unit] for k in rev_keys}
    sel_obs = rev_obs[sel_key]

    def in_range(obs, rng=relevant_range):
        e = _pdate(obs.get("end"))
        return e is not None and rng[0] <= e <= rng[1]

    def relevant(obs):
        return _pdate(obs.get("end")) is None or in_range(obs)

    # 6. foreign issuer gate / transition signal (company-wide)
    foreign_gate = any(o.get("form") in FOREIGN_FORMS and relevant(o) for _, _, _, o in gated_rows)
    transition_counts = {f: sum(1 for _, _, _, o in gated_rows if o.get("form") == f and relevant(o))
                         for f in TRANSITION_FORMS}
    transition = sum(transition_counts.values()) > 0

    # 5. required fields (a)
    missing_fields: dict = {}
    malformed_fields: dict = {}
    defect_obs = 0
    for k in rev_keys:
        for o in rev_obs[k]:
            if relevant(o):
                m_, b_ = _field_defects(o)
                defect_obs += bool(m_ or b_)
                for f in m_:
                    missing_fields[f] = missing_fields.get(f, 0) + 1
                for f in b_:
                    malformed_fields[f] = malformed_fields.get(f, 0) + 1
    rev_key_set = set(rev_keys)
    pit_unverifiable = 0
    for ns, c, u, o in unverifiable:
        if (ns, c) in rev_key_set and u == sel_unit:
            e = _pdate(o.get("end"))
            if e is None or e >= window[0]:
                pit_unverifiable += 1
                defect_obs += 1
                tgt = missing_fields if o.get("filed") is None else malformed_fields
                tgt["filed"] = tgt.get("filed", 0) + 1
    defect_block = defect_obs > 0

    amendment_obs = [o for k in rev_keys for o in rev_obs[k] if o.get("form") == "10-K/A" and in_range(o)]

    # 7. selected-tag target state
    sel_frp = _frp_map(sel_obs, tag=f"{sel_ns}:{sel_concept}")
    tgt_frp = {e: s for e, s in sel_frp.items() if window[0] <= e <= window[1]}
    nonrep = [o for o in sel_obs if o.get("form") in TEN_K_FAMILY and "start" in o and _pdate(o.get("end"))
              and window[0] <= _pdate(o["end"]) <= window[1] and not _is_frp(o)]
    state = "S_FRP" if tgt_frp else ("S_NONREP" if nonrep else "S_NONE")

    f_checks: dict = {}
    failed_checks: list = []
    fiscal = {"latest_fy": None, "target_fy": None, "pipeline_latest_fy": None}
    chain = None
    target_period = None
    target_obs: list = []
    r1 = {"amend": 0, "within": 0, "all_r1": False}
    alternatives_ev: list = []
    cross_checks: list = []
    t_alt: list = []
    accepted: list = []
    conflict = False
    identity_block_reason = None
    full_scan = None

    def fail(check, detail):
        f_checks[check] = False
        kind = DETAIL[detail][0]
        if {"check": check, "detail_code": detail, "kind": kind} not in failed_checks:
            failed_checks.append({"check": check, "detail_code": detail, "kind": kind})

    if state == "S_FRP":
        # F1 / F2
        latest_orig = [o for o in sel_obs if _is_frp(o) and _pdate(o["end"]) == latest_end and _within_365(o)]
        if not latest_orig:
            fail("F1", "LATEST_ORIGINAL_NOT_FOUND")
        else:
            f_checks["F1"] = True
            valid = {o["fy"] for o in latest_orig if _valid_fy(o.get("fy"))}
            invalid = sum(1 for o in latest_orig if not _valid_fy(o.get("fy")))
            if invalid:
                fail("F2", "LATEST_FY_INVALID")
            elif len(valid) != 1:
                fail("F2", "LATEST_FY_MULTIPLE")
            else:
                f_checks["F2"] = True
                fiscal["latest_fy"] = next(iter(valid))
        # F3 (D-7 public wrappers)
        latest_rec, _ = growth_module.select_three_year_revenue_pair(revenue_history)
        pipeline_fy = growth_module.year_value(latest_rec) if isinstance(latest_rec, dict) else None
        fiscal["pipeline_latest_fy"] = pipeline_fy
        if pipeline_fy is None:
            fail("F3", "PIPELINE_FY_UNAVAILABLE")
        elif fiscal["latest_fy"] is not None:
            if pipeline_fy != fiscal["latest_fy"]:
                fail("F3", "PIPELINE_FY_MISMATCH")
            else:
                f_checks["F3"] = True
        if f_checks.get("F1") and f_checks.get("F2") and f_checks.get("F3"):
            fiscal["target_fy"] = fiscal["latest_fy"] - 3
        # F4
        periods = sorted((s, e) for e, starts in tgt_frp.items() for s in starts)
        if len(periods) == 1:
            f_checks["F4"] = True
            target_period = periods[0]
        else:
            fail("F4", "TARGET_PERIOD_MULTIPLE")
        # F5
        chain = _fy_chain(sel_frp, latest_end, window, transition)
        cs = chain["status"]
        if cs == "TRANSITION_FILING_FOUND":
            fail("F5", "TRANSITION_SIGNAL")
        elif cs != "PASS":
            fail("F5", cs)
        elif target_period is not None:
            if chain["p0"] != (target_period[0].isoformat(), target_period[1].isoformat()):
                fail("F5", "P0_NOT_TARGET_PERIOD")
            else:
                f_checks["F5"] = True
        if target_period is not None:
            target_obs = [o for o in sel_obs
                          if (_pdate(o.get("start")), _pdate(o.get("end"))) == target_period]
            r1["amend"] = sum(1 for o in target_obs if o.get("form") == "10-K/A")
            r1["within"] = sum(1 for o in target_obs if _within_365(o))
            tfy = fiscal["target_fy"]
            r1["all_r1"] = bool(target_obs) and tfy is not None and all(
                o.get("form") == "10-K" and not _within_365(o) and _valid_fy(o.get("fy")) and o["fy"] > tfy
                for o in target_obs)

    elif state == "S_NONE":
        sel_end_ok = latest_end in sel_frp
        for tag in ALTERNATIVE_TAGS:
            key = (ALTERNATIVE_NAMESPACE, tag)
            if key == sel_key:
                continue
            name = f"{ALTERNATIVE_NAMESPACE}:{tag}"
            a_obs = rev_obs[key]
            a_frp = _frp_map(a_obs, tag=name)
            a_tgt = sorted((s, e) for e, starts in a_frp.items() if window[0] <= e <= window[1] for s in starts)
            item = {"tag": name, "unit": sel_unit, "target_period_count": len(a_tgt),
                    "target_group": None, "overlap_groups": None, "qualified_individually": False,
                    "accepted": False, "rejected_reason": None}
            if not a_tgt:
                item["rejected_reason"] = "NO_TARGET_FRP"
                alternatives_ev.append(item)
                continue
            t_alt.append((name, a_obs, a_tgt))
            reason = None
            if sel_ns != ALTERNATIVE_NAMESPACE:
                reason = "NAMESPACE_MISMATCH"
            ga, gs = _groups_by_period(a_obs), _groups_by_period(sel_obs)
            tgroup = ga.get(a_tgt[0]) if len(a_tgt) == 1 else None
            tvals = _group_values(tgroup) if tgroup else None
            tw365 = any(o.get("form") == "10-K" and _within_365(o) for o in (tgroup or []))
            item["target_group"] = {"observation_count": len(tgroup or []),
                                    "distinct_value_count": None if tvals is None else len(tvals),
                                    "has_within_365d": tw365}
            if reason is None and not (len(a_tgt) == 1 and tw365 and tvals is not None and len(tvals) == 1):
                reason = "ALT_TARGET_NOT_QUALIFIED"
            match = mism = nc = 0
            for k in set(ga) & set(gs):
                va, vs = _group_values(ga[k]), _group_values(gs[k])
                if va is None or vs is None:
                    nc += 1
                elif va == vs and len(va) == 1:
                    match += 1
                else:
                    mism += 1
            item["overlap_groups"] = {"match": match, "mismatch": mism, "not_comparable": nc}
            if reason is None and not (match >= 2 and mism == 0 and nc == 0):
                reason = "ALT_OVERLAP_NOT_CONTINUOUS"
            if reason is None and not sel_end_ok:
                reason = "ALT_SELECTED_BASIS_NOT_FY_PERIOD"
            if reason is None:
                merged = _fy_chain(_merge_frp(sel_frp, a_frp), latest_end, window, transition)
                if merged["status"] != "PASS":
                    reason = "ALT_FY_CHAIN_" + merged["status"]
                elif merged["p0"] != (a_tgt[0][0].isoformat(), a_tgt[0][1].isoformat()):
                    reason = "ALT_FY_CHAIN_P0_NOT_TARGET"
            item["qualified_individually"] = reason is None
            item["rejected_reason"] = reason
            alternatives_ev.append(item)
        # cross-alternative identity check over T_alt (design 9-2, v2.4.2)
        for i, (na, oa, ta) in enumerate(t_alt):
            for nb, ob, tb in t_alt[i + 1:]:
                pair = tuple(sorted((na, nb)))
                pe = ta[0][1] if ta else None
                entry = _identity_entry(identity, pair, cik, pe)
                if entry is None:
                    status = "NOT_COMPARED_IDENTITY_UNESTABLISHED"
                else:
                    va = _group_values(_groups_by_period(oa).get(ta[0], [])) if len(ta) == 1 else None
                    vb = _group_values(_groups_by_period(ob).get(tb[0], [])) if len(tb) == 1 else None
                    if va is None or vb is None:
                        status = "NOT_COMPARABLE"
                    elif len(va) != 1 or len(vb) != 1:
                        status = "NOT_DETERMINABLE_MULTIVALUE"
                    elif va != vb:
                        status = "CONFLICT"
                    else:
                        status = "MATCH"
                cross_checks.append({"pair": list(pair), "status": status,
                                     "identity_basis": None if entry is None else entry["id"]})
        cross_checks.sort(key=lambda x: x["pair"])
        statuses = {c["status"] for c in cross_checks}
        conflict = "CONFLICT" in statuses
        if "NOT_COMPARABLE" in statuses:
            identity_block_reason = "IDENTITY_PAIR_NOT_COMPARABLE"
        elif "NOT_DETERMINABLE_MULTIVALUE" in statuses:
            identity_block_reason = "IDENTITY_PAIR_MULTIVALUE"
        qualified = [a for a in alternatives_ev if a["qualified_individually"]]
        if qualified and not conflict and identity_block_reason is None:
            accepted = qualified
        if not t_alt:
            filed_unver = sum(1 for ns, c, u, o in unverifiable
                              if isinstance(u, str) and CURRENCY_LIKE_UNIT.match(u)
                              and _unverifiable_may_hide_annual(o, window))
            full_scan = _r3_scan(gated_rows, window, filed_unver)

    # 11-2 reason predicates (each independent)
    f_all = all(f_checks.get(k) for k in ("F1", "F2", "F3", "F4", "F5"))
    details = {fc["detail_code"] for fc in failed_checks}
    preds = {
        "OUT_OF_SCOPE_FOREIGN_ISSUER_FORMS": foreign_gate,
        "REQUIRED_FIELD_MISSING": defect_block,
        "TRANSITION_SIGNAL_PRESENT": state == "S_FRP" and "TRANSITION_SIGNAL" in details,
        "FY_ZERO_DAY_GAP": state == "S_FRP" and "ZERO_DAY_GAP" in details,
        "FY_BASIS_UNVERIFIED": state == "S_FRP" and any(
            DETAIL[d][1] == "FY_BASIS_UNVERIFIED" for d in details),
        "TARGET_PERIOD_AMBIGUOUS": state == "S_FRP" and "TARGET_PERIOD_MULTIPLE" in details,
        "AMENDMENT_IN_TARGET": state == "S_FRP" and target_period is not None and r1["amend"] > 0,
        "SELECTED_TARGET_NON_REPRESENTATIVE": state == "S_NONREP",
        "R1_PARTIAL": state == "S_FRP" and f_all and r1["amend"] == 0 and r1["within"] == 0 and not r1["all_r1"],
        "ALTERNATIVE_VALUE_CONFLICT": state == "S_NONE" and conflict,
        "NO_ALTERNATIVE_ACCEPTED": state == "S_NONE" and bool(t_alt) and not accepted,
        "R3_INCONCLUSIVE": state == "S_NONE" and not t_alt and full_scan is not None
        and full_scan["result"] == "INCONCLUSIVE",
        "R3_FOUND": state == "S_NONE" and not t_alt and full_scan is not None and full_scan["result"] == "FOUND",
    }
    collected = [r for r in REASON_PRIORITY if preds[r]]
    for fc in failed_checks:  # cause invariant
        if DETAIL[fc["detail_code"]][1] not in collected:
            raise HistoryGapDiagnosticError("CAUSE_WITHOUT_REASON")

    # 11-1 decision tree
    if foreign_gate or defect_block:
        rule = "R5"
    elif state == "S_NONREP":
        rule = "R5"
    elif state == "S_FRP":
        if not f_all or r1["amend"]:
            rule = "R5"
        elif r1["within"]:
            rule = "R4"
        elif r1["all_r1"]:
            rule = "R1"
        else:
            rule = "R5"
    elif t_alt:
        rule = "R2" if accepted else "R5"
    else:
        rule = "R3" if full_scan["result"] == "NONE_FOUND" else "R5"
    if rule == "R5" and not collected:
        raise HistoryGapDiagnosticError("R5_WITHOUT_REASON")

    if accepted and rule == "R2":
        accepted[0]["accepted"] = True
    also = [a["tag"] for a in accepted[1:]] if rule == "R2" else []

    obs_sorted = sorted(target_obs, key=lambda o: (str(o.get("end")), str(o.get("filed")), str(o.get("accn"))))
    evidence = {
        "latest_period_end": latest_end.isoformat(),
        "target_window": {"from": window[0].isoformat(), "to": window[1].isoformat()},
        "selected_state": state,
        "foreign_gate": foreign_gate,
        "field_defects": {"missing_fields": dict(sorted(missing_fields.items())),
                          "malformed_fields": dict(sorted(malformed_fields.items())),
                          "defect_observation_count": defect_obs, "pit_unverifiable": pit_unverifiable},
        "fiscal_year_basis": {**fiscal,
                              "checks": {k: f_checks.get(k) for k in ("F1", "F2", "F3", "F4", "F5")},
                              "failed_checks": sorted(failed_checks, key=lambda x: (x["check"], x["detail_code"]))},
        "fy_chain": None if chain is None else {
            "tags": [f"{sel_ns}:{sel_concept}"], "status": chain["status"], "periods": chain["periods"],
            "failure": chain["failure"]},
        "transition_signal_count": transition_counts,
        "amendment_signal_count": len(amendment_obs),
        "amendment_signal_group_count": len({(o.get("start"), o.get("end")) for o in amendment_obs}),
        "selected_tag": {"namespace": sel_ns, "tag": sel_concept, "unit": sel_unit},
        "target_period": None if target_period is None else {"start": target_period[0].isoformat(),
                                                             "end": target_period[1].isoformat()},
        "target_observations": [
            {"start": o.get("start"), "end": o.get("end"), "filed": o.get("filed"), "form": o.get("form"),
             "fy": o.get("fy"), "fp": o.get("fp"), "accn": o.get("accn"),
             "filing_window": "within_365d" if _within_365(o) else "beyond_365d"}
            for o in obs_sorted[:OBSERVATION_LIMIT]],
        "observation_count": len(target_obs),
        "observations_truncated": len(target_obs) > OBSERVATION_LIMIT,
        "alternative_tags": alternatives_ev,
        "also_qualified": also,
        "cross_alternative_checks": cross_checks,
        "identity_table_version": identity["version"],
        "identity_block_reason": identity_block_reason,
        "full_scan": full_scan,
        "collected_reasons": collected,
        "error_class": None,
    }
    block = {
        "diagnostic_version": DIAGNOSTIC_VERSION,
        "classification": {
            "code": CODE_BY_RULE[rule],
            "rule": rule,
            "reason": collected[0] if rule == "R5" else None,
            "secondary_reasons": collected[1:] if rule == "R5" else [],
        },
        "evidence": evidence,
    }
    try:
        json.dumps(block, allow_nan=False)
    except (TypeError, ValueError):
        raise EvidenceNotSerializable("EVIDENCE_NOT_SERIALIZABLE") from None
    return block


def error_block(exc: BaseException) -> dict:
    """Rule ERROR block (design 13): class name only, no message or values."""
    return {
        "diagnostic_version": DIAGNOSTIC_VERSION,
        "classification": {"code": CODE_BY_RULE["ERROR"], "rule": "ERROR", "reason": None, "secondary_reasons": []},
        "evidence": {"error_class": type(exc).__name__},
    }
