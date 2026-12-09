from __future__ import annotations

from datetime import date, datetime
import math
from typing import Any

from src.fundamentals import per_share_comparatives as psc


# ============================================================
# CONFIGURATION
# ============================================================

SCHEMA_VERSION = "growth_v0.1"

GROWTH_METRICS = [
    "revenue_yoy",
    "operating_income_yoy",
    "eps_yoy",
    "fcf_yoy",
    "revenue_cagr_3y",
]

GROWTH_WEIGHTS = {
    "revenue_yoy": 0.25,
    "operating_income_yoy": 0.20,
    "eps_yoy": 0.25,
    "fcf_yoy": 0.20,
    "revenue_cagr_3y": 0.10,
}

MIN_VALID_COMPONENTS = 3

# STEP 24.3 A-1: structured codes for every INVALID result built in this
# module. Each code is fixed at its branch; it is never derived from the
# human-readable "reason" text (which stays unchanged). Kept separate from
# data_sufficiency.REASON_CODES (that vocabulary never applies to INVALID).
GROWTH_REASON_CODES = frozenset({
    "NON_NUMERIC_INPUT",
    "NON_FINITE_INPUT",          # A-2: a numeric input that is NaN / +-inf / an int beyond float range
    "NONPOSITIVE_PRIOR_BASE",
    "NONPOSITIVE_CURRENT",
    "ZERO_PRIOR_BASE",
    "NEGATIVE_END_VALUE",
    "INVALID_PERIOD_PARAMETER",
    "NON_FINITE_RESULT",         # A-2: finite inputs whose computed growth is not finite (overflow)
    "SAME_FILING_COMPARATIVE_UNAVAILABLE",  # STEP 24.6-N: per-share prior-year comparative absent/ambiguous
})

# STEP 24.6-N: eps_yoy limitation texts, one per state (calculate_growth). The NONPOSITIVE_* text is the
# pre-existing one and stays accurate: under S2a both values must still be positive (H1 is a separate step).
EPS_LIMITATION_NONPOSITIVE = (
    "EPS growth requires positive current and prior-year comparable-quarter values."
)
EPS_LIMITATION_MISSING = (
    "EPS growth requires a current and a prior-year comparable-quarter value; none is available."
)
EPS_LIMITATION_COMPARATIVE_MISSING = (           # neutral: also covers unidentified filing / unit / annotation
    "EPS growth requires a verifiable prior-year comparative from the current quarter's filing."
)
EPS_LIMITATION_COMPARATIVE_AMBIGUOUS = (
    "EPS growth requires a single prior-year comparative in the current quarter's filing; it reports several."
)
EPS_LIMITATION_OTHER = (
    "EPS growth could not be computed from the available values."
)


# ============================================================
# GENERIC HELPERS
# ============================================================

def _is_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
    )


def _is_finite_input(value: Any) -> bool:
    """A-2: True when a numeric value is representable as a finite float.

    NaN, +/-inf and ints beyond float range are not. Never raises. Used only at
    the growth-calculation boundary and the rating guard; _is_number (which also
    filters history records) is deliberately unchanged.
    """
    try:
        return math.isfinite(float(value))
    except (OverflowError, TypeError, ValueError):
        return False


def _round_growth(value: float) -> float:
    """
    Normalize floating-point noise.

    Example:
        120 / 100 - 1
        -> 0.19999999999999996

    becomes:
        0.2
    """
    return round(float(value), 10)


def _build_ok_metric(
    metric: str,
    value: float,
    source: list[str] | None = None,
) -> dict[str, Any]:
    result = {
        "status": "OK",
        "metric": metric,
        "value": value,
    }

    if source:
        result["source"] = source

    return result


# B5.1: statuses whose compared pair is known and therefore carries the
# period metadata. MISSING never gets a pair (only revenue_cagr_3y may carry
# end_period_end when the latest fiscal year is known).
_PAIR_PERIOD_STATUSES = frozenset({"OK", "INVALID"})
_PERIOD_KEYS = (
    "current_period_end",
    "previous_period_end",
    "start_period_end",
    "end_period_end",
)


def _build_missing_metric(
    metric: str,
    reason: str,
) -> dict[str, Any]:
    return {
        "status": "MISSING",
        "metric": metric,
        "value": None,
        "reason": reason,
    }


def _build_invalid_metric(
    metric: str,
    reason: str,
    reason_code: str,
) -> dict[str, Any]:
    if reason_code not in GROWTH_REASON_CODES:
        raise ValueError(f"unregistered growth reason_code: {reason_code!r}")

    return {
        "status": "INVALID",
        "metric": metric,
        "value": None,
        "reason": reason,
        "reason_code": reason_code,
    }


def _date_string(value: Any) -> str | None:
    if isinstance(value, datetime):
        return value.date().isoformat()

    if isinstance(value, date):
        return value.isoformat()

    if isinstance(value, str):
        return value

    return None


def _year_value(record: dict[str, Any]) -> int | None:
    value = record.get("fy")

    if isinstance(value, int):
        return value

    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return None

    return None


def _quarter_value(record: dict[str, Any]) -> str | None:
    value = record.get("quarter")

    if value is None:
        return None

    return str(value)


def _record_period_end(
    record: dict[str, Any],
) -> str | None:
    for key in ("period_end", "end", "date"):
        value = _date_string(record.get(key))

        if value:
            return value

    return None


# ============================================================
# HISTORY STRUCTURE HELPERS
# ============================================================

def _extract_history_records(
    history: Any,
    period: str = "quarterly",
) -> list[dict[str, Any]]:
    """
    Accept both:

        [
            {...},
            {...},
        ]

    and Historical Extraction's:

        {
            "status": "OK",
            "quarterly": [...],
            "annual": [...],
        }
    """

    if isinstance(history, dict):
        records = history.get(period, [])

    elif isinstance(history, list):
        records = history

    else:
        return []

    if not isinstance(records, list):
        return []

    return records


def _valid_history_records(
    history: Any,
    period: str = "quarterly",
) -> list[dict[str, Any]]:
    records = _extract_history_records(
        history,
        period=period,
    )

    result = []

    for record in records:
        if not isinstance(record, dict):
            continue

        if record.get("status") not in (None, "OK"):
            continue

        if not _is_number(record.get("value")):
            continue

        if _record_period_end(record) is None:
            continue

        result.append(record)

    return result


# ============================================================
# GROWTH CALCULATIONS
# ============================================================

def calculate_positive_yoy(
    metric_name: str,
    current: Any,
    previous: Any,
) -> dict[str, Any]:
    """
    Conventional YoY calculation for metrics where both
    current and prior values must be positive.

    Used for:
        - EPS
        - FCF
    """

    if not _is_number(current) or not _is_number(previous):
        return _build_invalid_metric(
            metric_name,
            "Current and previous values must be numeric.",
            "NON_NUMERIC_INPUT",
        )

    if not _is_finite_input(current) or not _is_finite_input(previous):
        return _build_invalid_metric(
            metric_name,
            "Current and previous values must be finite numbers.",
            "NON_FINITE_INPUT",
        )

    if previous <= 0:
        return _build_invalid_metric(
            metric_name,
            "Previous value must be greater than zero "
            "for conventional YoY calculation.",
            "NONPOSITIVE_PRIOR_BASE",
        )

    if current <= 0:
        return _build_invalid_metric(
            metric_name,
            "Current value must be greater than zero "
            "for conventional YoY calculation.",
            "NONPOSITIVE_CURRENT",
        )

    # A-2: finite inputs can still overflow (e.g. 1e308 / 1e-10).
    try:
        raw = (current / previous) - 1.0
    except OverflowError:
        raw = float("inf")
    if not math.isfinite(raw):
        return _build_invalid_metric(
            metric_name,
            "Computed growth is not a finite number.",
            "NON_FINITE_RESULT",
        )

    growth = _round_growth(raw)

    return _build_ok_metric(
        metric_name,
        growth,
    )


def calculate_standard_yoy(
    metric_name: str,
    current: Any,
    previous: Any,
) -> dict[str, Any]:
    """
    Standard YoY calculation.

    Used for:
        - Revenue
        - Operating Income

    Negative growth is allowed.

    STEP 24.4 P1: a negative previous value makes the ratio's sign the
    opposite of the economic direction (loss -> profit reads as decline,
    a widening loss as growth), so it is INVALID / NONPOSITIVE_PRIOR_BASE,
    for numeric inputs that pass the existing validation, regardless of the current value's sign. Zero keeps ZERO_PRIOR_BASE; a positive
    previous value keeps the formula (current / previous) - 1.

    A-2 (all three growth functions): a numeric but non-finite input
    returns NON_FINITE_INPUT right after the NON_NUMERIC_INPUT check;
    a non-finite computed result returns NON_FINITE_RESULT.
    """

    if not _is_number(current) or not _is_number(previous):
        return _build_invalid_metric(
            metric_name,
            "Current and previous values must be numeric.",
            "NON_NUMERIC_INPUT",
        )

    if not _is_finite_input(current) or not _is_finite_input(previous):
        return _build_invalid_metric(
            metric_name,
            "Current and previous values must be finite numbers.",
            "NON_FINITE_INPUT",
        )

    if previous == 0:
        return _build_invalid_metric(
            metric_name,
            "Previous value cannot be zero.",
            "ZERO_PRIOR_BASE",
        )

    if previous < 0:
        return _build_invalid_metric(
            metric_name,
            "Previous value must be greater than zero "
            "for conventional YoY calculation.",
            "NONPOSITIVE_PRIOR_BASE",
        )

    # A-2: finite inputs can still overflow (e.g. 1e308 / 1e-10).
    try:
        raw = (current / previous) - 1.0
    except OverflowError:
        raw = float("inf")
    if not math.isfinite(raw):
        return _build_invalid_metric(
            metric_name,
            "Computed growth is not a finite number.",
            "NON_FINITE_RESULT",
        )

    growth = _round_growth(raw)

    return _build_ok_metric(
        metric_name,
        growth,
    )


def calculate_cagr_3y(
    metric_name: str,
    start_value: Any,
    end_value: Any,
    years: int = 3,
) -> dict[str, Any]:
    """
    Calculate CAGR.
    """

    if not _is_number(start_value) or not _is_number(end_value):
        return _build_invalid_metric(
            metric_name,
            "Start and end values must be numeric.",
            "NON_NUMERIC_INPUT",
        )

    if not _is_finite_input(start_value) or not _is_finite_input(end_value):
        return _build_invalid_metric(
            metric_name,
            "Start and end values must be finite numbers.",
            "NON_FINITE_INPUT",
        )

    if start_value <= 0:
        return _build_invalid_metric(
            metric_name,
            "Starting value must be greater than zero.",
            "NONPOSITIVE_PRIOR_BASE",
        )

    if end_value < 0:
        return _build_invalid_metric(
            metric_name,
            "Ending value cannot be negative.",
            "NEGATIVE_END_VALUE",
        )

    # A-2: the period parameter itself must be a finite number (not bool / str / NaN / +-inf / ints beyond float
    # range); otherwise 1 / years can turn into 0 and give a "normal" 0.0 CAGR (years=+inf), or raise.
    if not _is_number(years) or not _is_finite_input(years):
        return _build_invalid_metric(
            metric_name,
            "Years must be a finite number greater than zero.",
            "INVALID_PERIOD_PARAMETER",
        )

    if years <= 0:
        return _build_invalid_metric(
            metric_name,
            "Years must be greater than zero.",
            "INVALID_PERIOD_PARAMETER",
        )

    # A-2: finite inputs can still overflow (e.g. 1e300 / 1e-300).
    try:
        raw = (end_value / start_value) ** (1.0 / years) - 1.0
    except OverflowError:
        raw = float("inf")
    if not math.isfinite(raw):
        return _build_invalid_metric(
            metric_name,
            "Computed growth is not a finite number.",
            "NON_FINITE_RESULT",
        )

    return _build_ok_metric(
        metric_name,
        _round_growth(raw),
    )


# ============================================================
# QUARTER PAIR SELECTION
# ============================================================

# F2 (DEC-060): a prior-year comparable quarter ends 365 +- 14 days before the
# latest one (52-week year: 364, 53-week year: 371; calendar: 365/366).
_PRIOR_YEAR_MIN_DAYS = 351
_PRIOR_YEAR_MAX_DAYS = 379


def _select_latest_quarter_pair(
    history: Any,
) -> tuple[
    dict[str, Any] | None,
    dict[str, Any] | None,
]:
    """
    Select latest quarterly observation and prior-year
    comparable quarter.

    Priority (F2, DEC-060, 2026-11-24):
        1. Same quarter label + prior fiscal-year label, and the period
           ends are one year apart: 351 <= (latest_end - prior_end).days
           <= 379 (365 +- 14 days, both ends included; covers 52- and
           53-week fiscal years).
        2. Otherwise the single earlier record whose period end is in
           that same 351-379-day window.

    No pair (None) when no candidate qualifies or when the qualifying
    candidates are not one unambiguous record: a wrong comparison
    quarter is worse than a missing one. The previous fallback (the
    record nearest the latest date within the prior calendar year) could
    pair a quarter with a different quarter, e.g. Q1 with the prior Q4.
    """

    records = _valid_history_records(
        history,
        period="quarterly",
    )

    if not records:
        return None, None

    records = sorted(
        records,
        key=lambda x: _record_period_end(x) or "",
    )

    latest = records[-1]

    latest_quarter = _quarter_value(latest)
    latest_fy = _year_value(latest)

    latest_end = _record_period_end(latest)

    if not latest_end:
        return latest, None

    try:
        latest_date = date.fromisoformat(
            latest_end
        )
    except ValueError:
        return latest, None

    def _one_year_earlier(record: dict[str, Any]) -> bool:
        period_end = _record_period_end(record)

        if not period_end:
            return False

        try:
            record_date = date.fromisoformat(
                period_end
            )
        except ValueError:
            return False

        return (
            _PRIOR_YEAR_MIN_DAYS
            <= (latest_date - record_date).days
            <= _PRIOR_YEAR_MAX_DAYS
        )

    def _unique(candidates: list[dict[str, Any]]) -> dict[str, Any] | None:
        # The same period reported twice with the same value is one
        # candidate; anything else is ambiguous and is never resolved by
        # list order or by "nearest".
        identities = {
            (
                _record_period_end(record),
                record.get("value"),
            )
            for record in candidates
        }

        if len(identities) != 1:
            return None

        return candidates[-1]

    labelled = [
        record
        for record in records[:-1]
        if (
            latest_quarter is not None
            and _quarter_value(record) == latest_quarter
            and latest_fy is not None
            and _year_value(record) == latest_fy - 1
            and _one_year_earlier(record)
        )
    ]

    if labelled:
        return latest, _unique(labelled)

    window = [
        record
        for record in records[:-1]
        if _one_year_earlier(record)
    ]

    if not window:
        return latest, None

    return latest, _unique(window)


# ============================================================
# THREE-YEAR CAGR SELECTION
# ============================================================

def _select_three_year_revenue_pair(
    history: Any,
) -> tuple[
    dict[str, Any] | None,
    dict[str, Any] | None,
]:
    """
    Select annual revenue observations exactly three fiscal
    years apart.
    """

    records = _valid_history_records(
        history,
        period="annual",
    )

    if not records:
        return None, None

    records = sorted(
        records,
        key=lambda x: _year_value(x) or 0,
    )

    latest = records[-1]
    latest_fy = _year_value(latest)

    if latest_fy is None:
        return None, None

    target_fy = latest_fy - 3

    candidates = [
        record
        for record in records
        if _year_value(record) == target_fy
    ]

    if not candidates:
        return latest, None

    previous = sorted(
        candidates,
        key=lambda x: _record_period_end(x) or "",
    )[-1]

    return latest, previous


# ============================================================
# PUBLIC WRAPPERS (B-2 HGD_V1, design v2.4.2 D-7)
# ============================================================
# Read-only entry points for the history-gap diagnostic: it must use the
# SAME selection rule Growth uses, without importing private names.
# The wrapped functions' bodies are unchanged.

def select_three_year_revenue_pair(history):
    return _select_three_year_revenue_pair(history)


def year_value(record):
    return _year_value(record)


# ============================================================
# FCF HISTORY
# ============================================================

def _build_fcf_history(
    cfo_history: Any,
    capex_history: Any,
) -> list[dict[str, Any]]:
    """
    FCF = CFO - abs(CapEx)

    Historical CapEx may be reported as positive or negative; the raw SEC
    CapEx sign is not assumed. abs() treats either sign as the same cash
    outflow, matching derived_metrics.calculate_fcf (2026-10-18). The
    CapEx history records themselves are not modified.

    STEP 23-FCF (2026-11-01): previously FCF = CFO + CapEx, which was
    correct only for negative CapEx and overstated FCF for positive CapEx.
    """

    cfo_records = _valid_history_records(
        cfo_history,
        period="quarterly",
    )

    capex_records = _valid_history_records(
        capex_history,
        period="quarterly",
    )

    if not cfo_records or not capex_records:
        return []

    capex_map = {}

    for record in capex_records:
        key = (
            _record_period_end(record),
            _quarter_value(record),
            _year_value(record),
            record.get("period_type"),
        )

        capex_map[key] = record

    result = []

    for cfo in cfo_records:
        key = (
            _record_period_end(cfo),
            _quarter_value(cfo),
            _year_value(cfo),
            cfo.get("period_type"),
        )

        capex = capex_map.get(key)

        if capex is None:
            continue

        fcf = (
            cfo["value"]
            - abs(capex["value"])
        )

        fcf_record = {
            "status": "OK",
            "period_end": _record_period_end(cfo),
            "quarter": _quarter_value(cfo),
            "fy": _year_value(cfo),
            "period_type": cfo.get(
                "period_type"
            ),
            "value": fcf,
        }

        # STEP 15 (2026-10-27): metadata only. Carry a CapEx record's own
        # scope label, when it has one, so fcf_yoy can report it per period.
        if capex.get("concept_scope"):
            fcf_record["capex_concept_scope"] = capex.get("concept_scope")
            fcf_record["capex_concept"] = capex.get("concept")

        result.append(fcf_record)

    return result


# ============================================================
# COMPONENT CALCULATIONS
# ============================================================

def _calculate_history_yoy(
    metric_name: str,
    history: Any,
    positive_only: bool,
) -> dict[str, Any]:
    latest, previous = _select_latest_quarter_pair(
        history
    )

    if latest is None:
        return _build_missing_metric(
            metric_name,
            "No usable quarterly history found.",
        )

    if previous is None:
        return _build_missing_metric(
            metric_name,
            "No prior-year comparable quarter found.",
        )

    if positive_only:
        result = calculate_positive_yoy(
            metric_name,
            latest["value"],
            previous["value"],
        )
    else:
        result = calculate_standard_yoy(
            metric_name,
            latest["value"],
            previous["value"],
        )

    if result["status"] == "OK":
        result["source"] = [
            "historical",
            "quarterly",
        ]

    # B5.1: the compared pair is known for OK and INVALID alike, so both
    # carry the period metadata (metadata only -- value / status / reason /
    # reason_code are untouched). calculate_*_yoy returns only OK / INVALID.
    if result["status"] in _PAIR_PERIOD_STATUSES:
        result["current_period_end"] = (
            _record_period_end(latest)
        )

        result["previous_period_end"] = (
            _record_period_end(previous)
        )

    return result


def _calculate_eps_yoy_same_filing(
    history: Any,
) -> dict[str, Any]:
    """
    STEP 24.6-N (S2a): eps_yoy with the prior-year value taken from the
    current quarter's own filing (per_share_comparatives.match_comparative).

    Same pair selection and same calculate_positive_yoy() as the legacy
    path; only the prior-year VALUE differs. Fail-closed: when the
    comparative is absent, ambiguous or unverifiable the component is
    INVALID / SAME_FILING_COMPARATIVE_UNAVAILABLE -- never the own-filing
    value. previous_value_basis is set whenever a pair exists; with no pair
    the result is the legacy MISSING without the field.
    """
    latest, previous = _select_latest_quarter_pair(history)

    if latest is None:
        return _build_missing_metric("eps_yoy", "No usable quarterly history found.")

    if previous is None:
        return _build_missing_metric("eps_yoy", "No prior-year comparable quarter found.")

    status, comparative, reason = psc.match_comparative(latest, previous)

    if status != psc.FOUND:
        result = _build_invalid_metric("eps_yoy", reason, "SAME_FILING_COMPARATIVE_UNAVAILABLE")
        result["previous_value_basis"] = psc.BASIS_MISSING
        # B5.1: the pair is known even though its comparative is not
        result["current_period_end"] = _record_period_end(latest)
        result["previous_period_end"] = _record_period_end(previous)
        return result

    result = calculate_positive_yoy("eps_yoy", latest["value"], comparative)

    if result["status"] == "OK":
        result["source"] = ["historical", "quarterly"]

    if result["status"] in _PAIR_PERIOD_STATUSES:     # B5.1
        result["current_period_end"] = _record_period_end(latest)
        result["previous_period_end"] = _record_period_end(previous)

    result["previous_value_basis"] = psc.BASIS_FOUND
    return result


def _eps_limitation(component: dict[str, Any]) -> str:
    """STEP 24.6-N: limitation text matching the eps_yoy state (only called when status != OK)."""
    status = component.get("status")
    code = component.get("reason_code")
    if code in ("NONPOSITIVE_PRIOR_BASE", "NONPOSITIVE_CURRENT"):
        return EPS_LIMITATION_NONPOSITIVE
    if code == "SAME_FILING_COMPARATIVE_UNAVAILABLE":
        if component.get("reason") == psc.REASONS[psc.AMBIGUOUS]:
            return EPS_LIMITATION_COMPARATIVE_AMBIGUOUS
        return EPS_LIMITATION_COMPARATIVE_MISSING
    if status == "MISSING":
        return EPS_LIMITATION_MISSING
    if status == "INVALID":
        return EPS_LIMITATION_OTHER
    return EPS_LIMITATION_NONPOSITIVE        # any other non-OK status (e.g. WITHHELD): pre-existing text, unchanged


def _calculate_revenue_cagr(
    revenue_history: Any,
) -> dict[str, Any]:
    latest, previous = (
        _select_three_year_revenue_pair(
            revenue_history
        )
    )

    if latest is None:
        return _build_missing_metric(
            "revenue_cagr_3y",
            "No usable annual revenue history found.",
        )

    if previous is None:
        result = _build_missing_metric(
            "revenue_cagr_3y",
            "Exact three-year annual revenue history "
            "is not available.",
        )
        # B5.1: the latest fiscal year is known; only its end is reported
        # (no start: the FY-3 record does not exist)
        end = _record_period_end(latest)
        if end is not None:
            result["end_period_end"] = end
        return result

    result = calculate_cagr_3y(
        "revenue_cagr_3y",
        previous["value"],
        latest["value"],
        years=3,
    )

    if result["status"] == "OK":
        result["source"] = [
            "historical",
            "annual",
        ]

    if result["status"] in _PAIR_PERIOD_STATUSES:     # B5.1 (calculate_cagr_3y: OK / INVALID only)
        result["start_period_end"] = (
            _record_period_end(previous)
        )

        result["end_period_end"] = (
            _record_period_end(latest)
        )

    return result


# ============================================================
# STAR RATING
# ============================================================

def _rate_growth_value(
    metric_name: str,
    value: Any,
) -> dict[str, Any]:
    if not _is_number(value):
        return {
            "status": "INVALID",
            "metric": metric_name,
            "value": None,
            "stars": None,
        }

    # A-2 rating guard (second line of defence): NaN / +inf / -inf / ints beyond float range must never be
    # turned into a star. Unreachable through the public calculate_* functions (they stop such values first).
    if not _is_finite_input(value):
        return {
            "status": "INVALID",
            "metric": metric_name,
            "value": None,
            "stars": None,
            "reason": "Computed growth is not a finite number.",
            "reason_code": "NON_FINITE_RESULT",
        }

    value = _round_growth(value)

    if metric_name == "revenue_yoy":
        thresholds = (
            0.00,
            0.05,
            0.10,
            0.20,
        )

    elif metric_name == "operating_income_yoy":
        thresholds = (
            0.00,
            0.05,
            0.15,
            0.30,
        )

    elif metric_name == "eps_yoy":
        thresholds = (
            0.00,
            0.05,
            0.15,
            0.30,
        )

    elif metric_name == "fcf_yoy":
        thresholds = (
            0.00,
            0.05,
            0.15,
            0.30,
        )

    elif metric_name == "revenue_cagr_3y":
        thresholds = (
            0.00,
            0.05,
            0.10,
            0.20,
        )

    else:
        return {
            "status": "INVALID",
            "metric": metric_name,
            "value": value,
            "stars": None,
            "reason": "Unknown growth metric.",
        }

    if value < thresholds[0]:
        stars = 1
    elif value < thresholds[1]:
        stars = 2
    elif value < thresholds[2]:
        stars = 3
    elif value < thresholds[3]:
        stars = 4
    else:
        stars = 5

    return {
        "status": "OK",
        "metric": metric_name,
        "value": value,
        "stars": stars,
    }


# ------------------------------------------------------------
# Public rating functions
# ------------------------------------------------------------

def rate_revenue_yoy(
    value: Any,
) -> dict[str, Any]:
    return _rate_growth_value(
        "revenue_yoy",
        value,
    )


def rate_operating_income_yoy(
    value: Any,
) -> dict[str, Any]:
    return _rate_growth_value(
        "operating_income_yoy",
        value,
    )


def rate_eps_yoy(
    value: Any,
) -> dict[str, Any]:
    return _rate_growth_value(
        "eps_yoy",
        value,
    )


def rate_fcf_yoy(
    value: Any,
) -> dict[str, Any]:
    return _rate_growth_value(
        "fcf_yoy",
        value,
    )


def rate_revenue_cagr_3y(
    value: Any,
) -> dict[str, Any]:
    return _rate_growth_value(
        "revenue_cagr_3y",
        value,
    )


# ============================================================
# WARNINGS
# ============================================================

def detect_growth_warnings(
    components: dict[str, dict[str, Any]],
) -> list[str]:
    """
    Return machine-readable warning codes.

    Codes:
        revenue_operating_income_divergence
        revenue_fcf_divergence
        eps_revenue_divergence
    """

    warnings: list[str] = []

    revenue = components.get(
        "revenue_yoy",
        {},
    )

    operating_income = components.get(
        "operating_income_yoy",
        {},
    )

    eps = components.get(
        "eps_yoy",
        {},
    )

    fcf = components.get(
        "fcf_yoy",
        {},
    )

    revenue_value = revenue.get("value")
    operating_income_value = (
        operating_income.get("value")
    )
    eps_value = eps.get("value")
    fcf_value = fcf.get("value")

    if (
        _is_number(revenue_value)
        and _is_number(operating_income_value)
        and revenue_value >= 0.10
        and operating_income_value < 0
    ):
        warnings.append(
            "revenue_operating_income_divergence"
        )

    if (
        _is_number(revenue_value)
        and _is_number(fcf_value)
        and revenue_value >= 0.10
        and fcf_value < 0
    ):
        warnings.append(
            "revenue_fcf_divergence"
        )

    if (
        _is_number(eps_value)
        and _is_number(revenue_value)
        and eps_value >= 0.30
        and revenue_value < 0.05
    ):
        warnings.append(
            "eps_revenue_divergence"
        )

    return warnings


# ============================================================
# WEIGHTED SCORE
# ============================================================

def _calculate_weighted_score(
    components: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    weighted_sum = 0.0
    weight_sum = 0.0
    valid_components = 0

    for metric_name, weight in GROWTH_WEIGHTS.items():
        component = components.get(
            metric_name,
            {},
        )

        if (
            component.get("status") != "OK"
            or not _is_number(
                component.get("stars")
            )
        ):
            continue

        weighted_sum += (
            component["stars"] * weight
        )

        weight_sum += weight
        valid_components += 1

    if valid_components < MIN_VALID_COMPONENTS:
        return {
            "status": "MISSING",
            "score": None,
            "stars": None,
            "available_components": valid_components,
            "valid_components": valid_components,
            "total_components": len(
                GROWTH_METRICS
            ),
            "coverage": round(
                valid_components
                / len(GROWTH_METRICS),
                4,
            ),
        }

    score = weighted_sum / weight_sum

    stars = int(
        score + 0.5
    )

    stars = max(
        1,
        min(5, stars),
    )

    return {
        "status": "OK",
        "score": round(score, 4),
        "stars": stars,
        "available_components": valid_components,
        "valid_components": valid_components,
        "total_components": len(
            GROWTH_METRICS
        ),
        "coverage": round(
            valid_components
            / len(GROWTH_METRICS),
            4,
        ),
    }


# ============================================================
# MAIN CALCULATION
# ============================================================

def _fcf_yoy_scope_metadata(
    fcf_history: list[dict[str, Any]],
    normalized: dict[str, Any],
) -> dict[str, Any]:
    """
    STEP 15 (2026-10-27): scope restriction for fcf_yoy, per compared
    period. A period is restricted when its CapEx came from a broader-scope
    concept (e.g. PaymentsToAcquireProductiveAssets):

    - the FCF history record carries capex_concept_scope (taken from the
      CapEx history record itself), or, failing that,
    - the normalized CapEx metric has concept_scope. The orchestrator
      builds CapEx history from that same selected concept, so its scope
      applies to every history period that has no label of its own.

    Returns {} when neither compared period is restricted, so unrestricted
    output is unchanged.
    """
    latest, previous = _select_latest_quarter_pair(fcf_history)

    capex = (normalized.get("metrics") or {}).get("capex") if isinstance(normalized, dict) else None
    selected = None
    if isinstance(capex, dict) and capex.get("status") == "OK" and capex.get("concept_scope"):
        selected = {
            "concept": capex.get("concept"),
            "concept_scope": capex.get("concept_scope"),
            "basis": "SELECTED_CAPEX_CONCEPT",
        }

    def _period_scope(record):
        if not isinstance(record, dict):
            return None
        if record.get("capex_concept_scope"):
            return {
                "concept": record.get("capex_concept"),
                "concept_scope": record.get("capex_concept_scope"),
                "basis": "HISTORY_RECORD",
                "period_end": _record_period_end(record),
            }
        if selected:
            return dict(selected, period_end=_record_period_end(record))
        return None

    current_scope = _period_scope(latest)
    previous_scope = _period_scope(previous)

    if current_scope is None and previous_scope is None:
        return {}

    return {
        "input_scope": {
            "capex": {
                "current_period": current_scope,
                "previous_period": previous_scope,
            }
        },
        "peer_comparison_eligibility": "RESTRICTED_INPUT_SCOPE",
    }


def calculate_growth(
    normalized: dict[str, Any],
    derived: dict[str, Any],
    historical: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Growth Factor v0.1

    Components:
        Revenue YoY              25%
        Operating Income YoY     20%
        EPS YoY                  25%
        FCF YoY                  20%
        Revenue 3Y CAGR          10%

    Minimum valid components:
        3 / 5
    """

    if not isinstance(normalized, dict):
        raise TypeError(
            "normalized must be a dictionary."
        )

    if not isinstance(derived, dict):
        raise TypeError(
            "derived must be a dictionary."
        )

    if historical is None:
        historical = {}

    if not isinstance(historical, dict):
        raise TypeError(
            "historical must be a dictionary."
        )

    ticker = normalized.get("ticker")

    revenue_history = historical.get(
        "revenue",
        {},
    )

    operating_income_history = historical.get(
        "operating_income",
        {},
    )

    eps_history = historical.get(
        "diluted_eps",
        {},
    )

    cfo_history = historical.get(
        "cfo",
        {},
    )

    capex_history = historical.get(
        "capex",
        {},
    )

    components: dict[str, dict[str, Any]] = {}

    # --------------------------------------------------------
    # Revenue YoY
    # --------------------------------------------------------

    components["revenue_yoy"] = (
        _calculate_history_yoy(
            "revenue_yoy",
            revenue_history,
            positive_only=False,
        )
    )

    # --------------------------------------------------------
    # Operating Income YoY
    # --------------------------------------------------------

    components["operating_income_yoy"] = (
        _calculate_history_yoy(
            "operating_income_yoy",
            operating_income_history,
            positive_only=False,
        )
    )

    # --------------------------------------------------------
    # EPS YoY
    # --------------------------------------------------------

    # STEP 24.6-N: the production orchestrator opts in to the same-filing
    # comparative policy on the EPS history; callers that pass plain history
    # (no policy key) keep the legacy computation. An unknown policy value is
    # a programming error, never a silent fallback.
    eps_policy = (
        eps_history.get(psc.POLICY_KEY)
        if isinstance(eps_history, dict)
        else None
    )

    if eps_policy is None:
        components["eps_yoy"] = (
            _calculate_history_yoy(
                "eps_yoy",
                eps_history,
                positive_only=True,
            )
        )
    elif eps_policy == psc.POLICY_SAME_FILING_COMPARATIVE:
        components["eps_yoy"] = _calculate_eps_yoy_same_filing(eps_history)
    else:
        raise ValueError(f"Unknown per-share comparative policy: {eps_policy!r}")

    # --------------------------------------------------------
    # FCF YoY
    # --------------------------------------------------------

    fcf_history = _build_fcf_history(
        cfo_history,
        capex_history,
    )

    components["fcf_yoy"] = (
        _calculate_history_yoy(
            "fcf_yoy",
            fcf_history,
            positive_only=True,
        )
    )

    # STEP 15 (2026-10-27): metadata only; value and status unchanged.
    if components["fcf_yoy"].get("status") == "OK":
        components["fcf_yoy"].update(
            _fcf_yoy_scope_metadata(fcf_history, normalized)
        )

    # --------------------------------------------------------
    # Revenue 3Y CAGR
    # --------------------------------------------------------

    components["revenue_cagr_3y"] = (
        _calculate_revenue_cagr(
            revenue_history
        )
    )

    # --------------------------------------------------------
    # Apply ratings
    # --------------------------------------------------------

    for metric_name in GROWTH_METRICS:
        component = components[
            metric_name
        ]

        if component.get("status") != "OK":
            component["stars"] = None
            continue

        rated = _rate_growth_value(
            metric_name,
            component.get("value"),
        )

        # A-2: a non-finite value that reached the rating guard makes the
        # component INVALID (not "OK without stars"); it is then excluded by
        # the unchanged weighted-score rule.
        if rated.get("reason_code") == "NON_FINITE_RESULT":
            basis = component.get("previous_value_basis")
            component = _build_invalid_metric(
                metric_name,
                rated["reason"],
                "NON_FINITE_RESULT",
            )
            component["stars"] = None
            if basis is not None:                 # STEP 24.6-N: provenance survives the A-2 replacement
                component["previous_value_basis"] = basis
            for key in _PERIOD_KEYS:              # B5.1: so does the period metadata of the known pair
                if key in components[metric_name]:
                    component[key] = components[metric_name][key]
            components[metric_name] = component
            continue

        component["stars"] = rated.get(
            "stars"
        )

    # --------------------------------------------------------
    # Warnings
    # --------------------------------------------------------

    warnings = detect_growth_warnings(
        components
    )

    # --------------------------------------------------------
    # Score
    # --------------------------------------------------------

    score_result = _calculate_weighted_score(
        components
    )

    # --------------------------------------------------------
    # Limitations
    # --------------------------------------------------------

    limitations: dict[str, Any] = {}

    if (
        components["eps_yoy"].get("status")
        != "OK"
    ):
        limitations["eps_yoy"] = (
            _eps_limitation(components["eps_yoy"])
            if eps_policy is not None
            else EPS_LIMITATION_NONPOSITIVE      # legacy callers: text unchanged
        )

    if (
        components["fcf_yoy"].get("status")
        != "OK"
    ):
        limitations["fcf_yoy"] = (
            "FCF growth requires positive current "
            "and prior-year comparable-quarter values."
        )

    if (
        components["revenue_cagr_3y"].get(
            "status"
        )
        != "OK"
    ):
        limitations["revenue_cagr_3y"] = (
            "Revenue CAGR requires exact "
            "three-fiscal-year annual history."
        )

    # STEP 24.4 P1: only for the negative-prior-base INVALID of the two
    # standard-YoY metrics (MISSING / WITHHELD / other INVALID add nothing).
    for metric_name in ("revenue_yoy", "operating_income_yoy"):
        component = components[metric_name]
        if (
            component.get("status") == "INVALID"
            and component.get("reason_code") == "NONPOSITIVE_PRIOR_BASE"
        ):
            limitations[metric_name] = (
                "YoY growth is not defined when the prior-year "
                "comparable-quarter value is not positive."
            )

    result = {
        "schema_version": SCHEMA_VERSION,
        "ticker": ticker,
        "growth": score_result,
        "components": components,
        "warnings": warnings,
        "limitations": limitations,
    }

    # --------------------------------------------------------
    # Self-validation (2026-09-19): validate_growth() below already
    # existed and was already exercised by tests/test_growth.py, but
    # was never actually called from within calculate_growth() itself
    # -- so a real bug that produced malformed output would have gone
    # uncaught outside of the specific fixtures the test suite happens
    # to cover. A validate_growth() failure here means this function's
    # OWN output doesn't match its own documented schema, which is a
    # programming defect, not a data-availability question (those are
    # already handled per-component via OK/MISSING status) -- so it
    # fails loudly rather than silently returning malformed data.
    validation_failures = validate_growth(result)

    if validation_failures:
        raise ValueError(
            f"calculate_growth() produced invalid output for "
            f"{ticker!r}: {validation_failures}"
        )

    return result


# ============================================================
# VALIDATION
# ============================================================

def validate_growth(
    data: dict[str, Any],
) -> list[str]:
    """
    Validate Growth Factor output.

    Returns:
        [] when valid
        list[str] containing field paths when invalid
    """

    errors: list[str] = []

    if not isinstance(data, dict):
        return ["growth"]

    if data.get("schema_version") != SCHEMA_VERSION:
        errors.append(
            "schema_version"
        )

    if "ticker" not in data:
        errors.append(
            "ticker"
        )

    growth = data.get("growth")

    if not isinstance(growth, dict):
        errors.append(
            "growth"
        )
    else:
        status = growth.get("status")

        if status not in (
            "OK",
            "MISSING",
        ):
            errors.append(
                "growth.status"
            )

        if status == "OK":
            if not _is_number(
                growth.get("score")
            ):
                errors.append(
                    "growth.score"
                )

            stars = growth.get("stars")

            if not isinstance(
                stars,
                int,
            ):
                errors.append(
                    "growth.stars"
                )
            elif stars < 1 or stars > 5:
                errors.append(
                    "growth.stars"
                )

            available = growth.get(
                "available_components"
            )

            if not isinstance(
                available,
                int,
            ):
                errors.append(
                    "growth.available_components"
                )

    components = data.get(
        "components"
    )

    if not isinstance(
        components,
        dict,
    ):
        errors.append(
            "components"
        )
    else:
        for metric_name in GROWTH_METRICS:
            if metric_name not in components:
                errors.append(
                    f"components.{metric_name}"
                )
                continue

            component = components[
                metric_name
            ]

            if not isinstance(
                component,
                dict,
            ):
                errors.append(
                    f"components.{metric_name}"
                )
                continue

            status = component.get(
                "status"
            )

            if status not in (
                "OK",
                "MISSING",
                "INVALID",
            ):
                errors.append(
                    f"components.{metric_name}.status"
                )

            if status == "OK":
                if not _is_number(
                    component.get("value")
                ):
                    errors.append(
                        f"components.{metric_name}.value"
                    )

                stars = component.get(
                    "stars"
                )

                if not isinstance(
                    stars,
                    int,
                ):
                    errors.append(
                        f"components.{metric_name}.stars"
                    )

                elif stars < 1 or stars > 5:
                    errors.append(
                        f"components.{metric_name}.stars"
                    )

    warnings = data.get(
        "warnings"
    )

    if not isinstance(
        warnings,
        list,
    ):
        errors.append(
            "warnings"
        )

    limitations = data.get(
        "limitations"
    )

    if not isinstance(
        limitations,
        dict,
    ):
        errors.append(
            "limitations"
        )

    return errors