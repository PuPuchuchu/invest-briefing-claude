"""
B5 (Stage 1 design v3.3): Growth and Data Sufficiency summaries for the
fundamentals batch record (summary.json), next to the existing Quality
summary.

Contract (claude/2026-12-05-stage1-design-v2/v3.x, B5 sections):
  * The summary is BUILT from an allow-list of keys -- never a filtered
    copy of the stage output. Growth stars, aggregate score / stars /
    weights, warnings, limitations and every free-text field (reason,
    detail) are never present.
  * Growth and Data Sufficiency stay separate axes (two blocks).
  * A WITHHELD (governance) component always carries value None; the
    original value is never read. Only stages["growth"] and
    stages["data_sufficiency"] are read -- never stages["eligibility_gate"]
    (it keeps unmasked originals).
  * Fail closed: on an OK ticker both stages always exist with status OK
    (orchestrator builds them unconditionally; any pipeline exception makes
    the whole ticker ERROR). A missing / non-OK / malformed stage, a missing
    or extra metric, or a status / reason_code outside the registered sets
    raises SummaryContractError. Its message carries codes only, never a
    value. The batch's per-ticker exception handler then records the
    ticker as ERROR.

No I/O, no rounding, no derivation. Imports only growth.py and
data_sufficiency.py (neither imports the SEC history module).
"""

from __future__ import annotations

import math
from typing import Any

from src.fundamentals.data_sufficiency import REASON_CODES as SUFFICIENCY_REASON_CODES
from src.fundamentals.data_sufficiency import HISTORY_GAP_REASON_CODES
from src.fundamentals.growth import GROWTH_METRICS, GROWTH_REASON_CODES

# Mirrors metric_eligibility_registry.STATUS_WITHHELD and its
# DEPENDENT_REASON_WITHHELD / SUFFICIENCY_REASON_WITHHELD; equality is
# asserted in tests/test_batch_runner.py (that registry is not imported
# here to keep this module's import chain minimal).
STATUS_WITHHELD = "WITHHELD"
REASON_GOVERNANCE_WITHHELD = "GOVERNANCE_WITHHELD"
STAGE_STATUS_OK = "OK"

GROWTH_SUMMARY_KEYS = ("_available", "schema_version", "stage_status", "components")
GROWTH_COMPONENT_KEYS = ("status", "value", "reason_code", "period_end", "base_period_end")
SUFFICIENCY_SUMMARY_KEYS = ("_available", "stage_status", "components")
SUFFICIENCY_COMPONENT_KEYS = ("calculation_status", "reason_code")

GROWTH_STATUSES = frozenset({"OK", "MISSING", "INVALID", STATUS_WITHHELD})
SUFFICIENCY_STATUSES = frozenset({"OK", "MISSING", "INVALID", STATUS_WITHHELD})

# (period_end source field, base_period_end source field) per metric
_PERIOD_FIELDS = {m: ("current_period_end", "previous_period_end") for m in GROWTH_METRICS}
_PERIOD_FIELDS["revenue_cagr_3y"] = ("end_period_end", "start_period_end")


class SummaryContractError(Exception):
    """Raised when a stage output violates the B5 summary contract. The
    message is a fixed code plus metric / field names -- never a value."""

    def __init__(self, code: str, *names: str) -> None:
        super().__init__(":".join((code,) + tuple(str(n) for n in names)))
        self.code = code


def _stage(result: Any, name: str, inner: str) -> dict:
    stages = result.get("stages") if isinstance(result, dict) else None
    stage = stages.get(name) if isinstance(stages, dict) else None
    if not isinstance(stage, dict):
        raise SummaryContractError("STAGE_MISSING", name)
    if stage.get("status") != STAGE_STATUS_OK:
        raise SummaryContractError("STAGE_NOT_OK", name)
    body = stage.get(inner)
    if not isinstance(body, dict):
        raise SummaryContractError("STAGE_MALFORMED", name)
    return body


def _components(body: dict, name: str) -> dict:
    components = body.get("components") if name == "growth" else body
    if not isinstance(components, dict):
        raise SummaryContractError("COMPONENTS_MALFORMED", name)
    if set(components) != set(GROWTH_METRICS):
        raise SummaryContractError("METRIC_SET_MISMATCH", name)
    for metric in GROWTH_METRICS:
        if not isinstance(components[metric], dict):
            raise SummaryContractError("COMPONENT_MALFORMED", name, metric)
    return components


def _date_or_none(value: Any, metric: str, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise SummaryContractError("PERIOD_NOT_STRING", metric, field)
    return value


def _growth_component(metric: str, comp: dict) -> dict:
    status = comp.get("status")
    # type check first: an unhashable / non-string value must become a
    # contract violation, not a TypeError from the set membership test
    if not isinstance(status, str) or status not in GROWTH_STATUSES:
        raise SummaryContractError("GROWTH_STATUS_UNREGISTERED", metric)
    code = comp.get("reason_code")
    if code is not None and not isinstance(code, str):
        raise SummaryContractError("GROWTH_REASON_UNREGISTERED", metric)
    out = dict.fromkeys(GROWTH_COMPONENT_KEYS)
    out["status"] = status
    if status == STATUS_WITHHELD:
        # never read comp["value"]; the marker's value is None by
        # construction, the summary writes the constant regardless
        if code != REASON_GOVERNANCE_WITHHELD:
            raise SummaryContractError("GROWTH_REASON_UNREGISTERED", metric)
        out["reason_code"] = REASON_GOVERNANCE_WITHHELD
        return out
    if status == "OK":
        value = comp.get("value")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise SummaryContractError("GROWTH_OK_VALUE_INVALID", metric)
        try:
            finite = math.isfinite(value)
        except (OverflowError, TypeError, ValueError):  # e.g. an int beyond float range
            finite = False
        if not finite:
            raise SummaryContractError("GROWTH_OK_VALUE_INVALID", metric)
        if code is not None:
            raise SummaryContractError("GROWTH_REASON_UNREGISTERED", metric)
        out["value"] = value
        _copy_periods(out, comp, metric)
        return out
    if comp.get("value") is not None:
        raise SummaryContractError("GROWTH_NON_OK_HAS_VALUE", metric)
    if status == "MISSING":
        if code is not None:
            raise SummaryContractError("GROWTH_REASON_UNREGISTERED", metric)
        _copy_periods(out, comp, metric)
        return out
    # INVALID
    if code not in GROWTH_REASON_CODES:
        raise SummaryContractError("GROWTH_REASON_UNREGISTERED", metric)
    out["reason_code"] = code
    _copy_periods(out, comp, metric)
    return out


def _copy_periods(out: dict, comp: dict, metric: str) -> None:
    """B5.1 (contract §3.3 rev.): period metadata is passed through whenever
    the Growth stage provides it, regardless of the calculation status. Never
    called for WITHHELD (its periods stay None). Same check as before
    (_date_or_none): an absent / None field is None, a present one must be a
    string, else SummaryContractError."""
    cur, base = _PERIOD_FIELDS[metric]
    out["period_end"] = _date_or_none(comp.get(cur), metric, cur)
    out["base_period_end"] = _date_or_none(comp.get(base), metric, base)


def _sufficiency_component(metric: str, comp: dict) -> dict:
    status = comp.get("calculation_status")
    code = comp.get("reason_code")
    if not isinstance(status, str) or status not in SUFFICIENCY_STATUSES:
        raise SummaryContractError("SUFFICIENCY_STATUS_UNREGISTERED", metric)
    if code is not None and not isinstance(code, str):
        raise SummaryContractError("SUFFICIENCY_REASON_UNREGISTERED", metric)
    allowed = {
        "OK": {None},
        "INVALID": {None},
        "MISSING": set(SUFFICIENCY_REASON_CODES) | set(HISTORY_GAP_REASON_CODES),
        STATUS_WITHHELD: {REASON_GOVERNANCE_WITHHELD},
    }[status]
    if code not in allowed:
        raise SummaryContractError("SUFFICIENCY_REASON_UNREGISTERED", metric)
    return {"calculation_status": status, "reason_code": code}


def growth_summary(result: Any) -> dict:
    """Allow-listed Growth summary of one OK ticker's pipeline result."""
    body = _stage(result, "growth", "growth")
    components = _components(body, "growth")
    schema_version = body.get("schema_version")
    if not isinstance(schema_version, str):
        raise SummaryContractError("GROWTH_SCHEMA_VERSION_MISSING")
    return {
        "_available": True,
        "schema_version": schema_version,
        "stage_status": STAGE_STATUS_OK,
        "components": {m: _growth_component(m, components[m]) for m in GROWTH_METRICS},
    }


def sufficiency_summary(result: Any) -> dict:
    """Allow-listed Data Sufficiency summary of one OK ticker's pipeline result."""
    body = _stage(result, "data_sufficiency", "sufficiency")
    components = _components(body, "data_sufficiency")
    return {
        "_available": True,
        "stage_status": STAGE_STATUS_OK,
        "components": {m: _sufficiency_component(m, components[m]) for m in GROWTH_METRICS},
    }


__all__ = [
    "GROWTH_SUMMARY_KEYS",
    "GROWTH_COMPONENT_KEYS",
    "SUFFICIENCY_SUMMARY_KEYS",
    "SUFFICIENCY_COMPONENT_KEYS",
    "GROWTH_STATUSES",
    "SUFFICIENCY_STATUSES",
    "STATUS_WITHHELD",
    "REASON_GOVERNANCE_WITHHELD",
    "SummaryContractError",
    "growth_summary",
    "sufficiency_summary",
]


# GCD_V1 summary mirror (DEC-069, spec v2.4 sections 8.1 and 9). Mirrors
# growth_comparability_diagnostics' constants (equality asserted in tests).
GCD_STATUSES = frozenset({"INSUFFICIENT_PROVENANCE", "AMBIGUOUS_PERIOD", "BASE_NONPOSITIVE", "BASE_MISMATCH",
                          "NO_LATER_FILINGS", "CHANGED", "UNCHANGED", "ERROR"})
GCD_FLAG = "PRIOR_PERIOD_VALUE_CHANGED"


def growth_comparability_summary(result: Any) -> dict | None:
    """{"revenue_cagr_3y": {"status", "flag"}} for a ticker that carries a GCD
    block, else None (no key in the record). Governance first: when the final
    (post-relabel) revenue_cagr_3y status is WITHHELD the mirror is
    {"status": "WITHHELD", "flag": None}; the ticker-file block is never
    changed. Fail closed on an unregistered status / flag pairing."""
    stages = result.get("stages") if isinstance(result, dict) else None
    stage = stages.get("growth_comparability") if isinstance(stages, dict) else None
    if stage is None:
        return None
    block = stage.get("revenue_cagr_3y") if isinstance(stage, dict) else None
    if not isinstance(block, dict):
        raise SummaryContractError("GROWTH_COMPARABILITY_BLOCK_MALFORMED")
    status, flag = block.get("primary_status"), block.get("flag")
    if status not in GCD_STATUSES:
        raise SummaryContractError("GROWTH_COMPARABILITY_STATUS_UNREGISTERED")
    if (flag is not None or status == "CHANGED") and not (status == "CHANGED" and flag == GCD_FLAG):
        raise SummaryContractError("GROWTH_COMPARABILITY_FLAG_INVALID")
    final = ((((stages.get("growth") or {}).get("growth") or {}).get("components") or {}).get("revenue_cagr_3y"))
    if isinstance(final, dict) and final.get("status") == STATUS_WITHHELD:
        return {"revenue_cagr_3y": {"status": STATUS_WITHHELD, "flag": None}}
    return {"revenue_cagr_3y": {"status": status, "flag": flag}}
