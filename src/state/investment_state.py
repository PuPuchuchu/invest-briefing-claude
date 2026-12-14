"""Investment State v1: P5 pillar readings and P7 buy/sell levels.

Design: claude/p7/2026-12-12-p5-p7-investment-state-design-v1.2.md (DEC-070).

* Buy and sell are separate axes; no Composite, no weighted sum.
* Levels come only from the explicit rule tables below (``rule_id``).
* Confidence never changes a level.
* UNKNOWN is never promoted: unknown trend / RSI / valuation inputs are
  expanded over every possible value and the minimum level is reported
  (``level_range`` and ``level_is_lower_bound`` record the spread).
* Output carries reading states, codes, dates and integer levels only --
  never prices, EPS, amounts, PER or RSI numbers.

Standard library only; no ``src.*`` imports.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from itertools import product
from typing import Any, Mapping, Optional, Sequence

from . import constants as C

# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def to_decimal(value: Any) -> Optional[Decimal]:
    """A finite JSON number as Decimal, else None (bool and strings rejected)."""
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    try:
        d = Decimal(str(value)) if isinstance(value, float) else Decimal(value)
    except (InvalidOperation, ValueError):
        return None
    return d if d.is_finite() else None


_ENGINE_DECIMAL = re.compile(r"^-?[0-9]+(\.[0-9]+)?$")


def fact_decimal(value: Any) -> Optional[Decimal]:
    """A price-engine fact value as Decimal.

    The price engine serializes fact values as fixed-point decimal strings
    (``src.price.result._round`` -> e.g. "40.6", "-2.12"); JSON numbers are
    also accepted. Anything else (other text, exponents, NaN, bool) is None.
    """
    if isinstance(value, str):
        return Decimal(value) if _ENGINE_DECIMAL.match(value) else None
    return to_decimal(value)


def parse_iso_date(value: Any) -> Optional[date]:
    if not isinstance(value, str) or len(value) != 10:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def age_days(period_end: Any, evaluation_date: str) -> Optional[int]:
    end, ev = parse_iso_date(period_end), parse_iso_date(evaluation_date)
    if end is None or ev is None:
        return None
    return (ev - end).days


def reason_category(code: str) -> str:
    return code.split(":", 1)[0]


# ---------------------------------------------------------------------------
# LOW_BASE (routine v2.7 Step 2b parity)
# ---------------------------------------------------------------------------


def is_low_base(metric: str, value: Decimal) -> bool:
    ratio = Decimal(1) + value
    if metric == "revenue_cagr_3y":
        ratio = ratio ** 3
    return ratio >= C.LOW_BASE_MULTIPLE


def low_base_flag(metric: str, status: Any, value: Any) -> str:
    """'LOW_BASE' or 'NA' exactly as the routine's L(m, c) for valid input.

    Invalid values (non-finite, non-numeric, bool) are never LOW_BASE.
    """
    if status != "OK":
        return "NA"
    d = to_decimal(value)
    if d is None:
        return "NA"
    return "LOW_BASE" if is_low_base(metric, d) else "NA"


# ---------------------------------------------------------------------------
# P5 readings
# ---------------------------------------------------------------------------


def read_quality(status: Any, score: Any, flow_period_end: Any, cash_as_of: Any,
                 debt_as_of: Any, evaluation_date: str, flow_inputs_consistent: Any = None,
                 balance_dates_consistent: Any = None) -> tuple[str, list[str]]:
    """Quality reading from the v0.2 element. The score itself is never
    recomputed; mixed-period inputs (Quality's own consistency flags) are
    recorded as Confidence reasons, not re-judged here."""
    reasons: list[str] = []
    if status != "OK":
        if status == "WITHHELD":
            reasons.append("INPUT_WITHHELD:quality")
        return "UNKNOWN", reasons
    s = to_decimal(score)
    if s is None:
        return "UNKNOWN", ["INPUT_CONTRACT_MISMATCH:quality.score"]
    if flow_inputs_consistent is False:
        # Quality itself leaves flow_period_end null when its flow inputs
        # come from different periods; record why instead of "missing".
        return "UNKNOWN", ["MIXED_PERIODS:quality.flow"]
    if flow_period_end is None:
        return "UNKNOWN", ["PERIOD_END_MISSING:quality.flow"]
    flow_age = age_days(flow_period_end, evaluation_date)
    if flow_age is None:
        return "UNKNOWN", ["INPUT_CONTRACT_MISMATCH:quality.flow_period_end"]
    if flow_age > C.STALE_QUALITY_FLOW_DAYS:
        return "UNKNOWN", ["FILING_STALE:quality.flow"]
    balance: list[Any] = []
    if cash_as_of is not None:
        balance.append(cash_as_of)
    if debt_as_of is not None:
        if not isinstance(debt_as_of, list):
            return "UNKNOWN", ["INPUT_CONTRACT_MISMATCH:quality.debt_as_of"]
        balance.extend(d for d in debt_as_of if d is not None)
    ages = []
    for d in balance:
        a = age_days(d, evaluation_date)
        if a is None:
            return "UNKNOWN", ["INPUT_CONTRACT_MISMATCH:quality.balance_date"]
        ages.append(a)
    if ages and max(ages) > C.STALE_QUALITY_BALANCE_DAYS:
        return "UNKNOWN", ["FILING_STALE:quality.balance"]
    if balance_dates_consistent is False:
        reasons.append("MIXED_PERIODS:quality.balance")
    if s >= C.QUALITY_STRONG_MIN:
        return "STRONG", reasons
    if s >= C.QUALITY_ADEQUATE_MIN:
        return "ADEQUATE", reasons
    return "WEAK", reasons


@dataclass
class GrowthReading:
    reading: str
    reasons: list[str] = field(default_factory=list)
    excluded: list[str] = field(default_factory=list)


def _usable_component(metric: str, comp: Any, gcd_status: Any,
                      evaluation_date: str) -> tuple[Optional[Decimal], list[str], Optional[str]]:
    """(value or None, reasons, excluded-category or None)."""
    if not isinstance(comp, Mapping):
        return None, [], None
    status = comp.get("status")
    if status == "WITHHELD":
        return None, [f"INPUT_WITHHELD:growth.{metric}"], "INPUT_WITHHELD"
    if status != "OK":
        return None, [], None
    v = to_decimal(comp.get("value"))
    if v is None:
        return None, [f"INPUT_CONTRACT_MISMATCH:growth.{metric}"], "INPUT_CONTRACT_MISMATCH"
    end = comp.get("period_end")
    if end is None:
        return None, [f"PERIOD_END_MISSING:growth.{metric}"], "PERIOD_END_MISSING"
    a = age_days(end, evaluation_date)
    if a is None:
        return None, [f"INPUT_CONTRACT_MISMATCH:growth.{metric}"], "INPUT_CONTRACT_MISMATCH"
    limit = C.STALE_ANNUAL_DAYS if metric == "revenue_cagr_3y" else C.STALE_QUARTERLY_DAYS
    if a > limit:
        return None, [f"FILING_STALE:growth.{metric}"], "FILING_STALE"
    if metric == "revenue_cagr_3y" and gcd_status in ("CHANGED", "ERROR"):
        return None, [f"COMPARABILITY_EXCLUDED:growth.{metric}"], "COMPARABILITY_EXCLUDED"
    return v, [], None


def read_growth(components: Any, gcd_status: Any, evaluation_date: str) -> GrowthReading:
    comps = components if isinstance(components, Mapping) else {}
    vals: dict[str, Optional[Decimal]] = {}
    out = GrowthReading("UNKNOWN")
    for m in C.GROWTH_METRICS:
        v, reasons, excl = _usable_component(m, comps.get(m), gcd_status, evaluation_date)
        vals[m] = v
        out.reasons.extend(reasons)
        if excl is not None:
            out.excluded.append(f"{m}:{excl}")
    rev, oi, eps, cagr = (vals["revenue_yoy"], vals["operating_income_yoy"],
                          vals["eps_yoy"], vals["revenue_cagr_3y"])
    lb = {m: (vals[m] is not None and is_low_base(m, vals[m]))
          for m in ("revenue_yoy", "operating_income_yoy", "eps_yoy", "revenue_cagr_3y")}
    if any(lb.values()):
        out.reasons.append("LOW_BASE_USED:growth")
    if rev is None:                                             # G-1
        out.reading = "UNKNOWN"
        return out
    if oi is None and eps is None:
        out.reasons.append("GROWTH_PARTIAL:growth")
    if rev < 0 and ((oi is not None and oi < 0) or (eps is not None and eps < 0)):
        out.reading = "WEAK"                                    # G-2
        return out
    cagr_ok = cagr is None or (cagr >= C.GROWTH_STRONG_CAGR_MIN and not lb["revenue_cagr_3y"])
    if (rev >= C.GROWTH_STRONG_REVENUE_YOY_MIN and not lb["revenue_yoy"]
            and cagr_ok and (oi is None or oi >= 0)):
        out.reading = "STRONG"                                  # G-3
        return out
    out.reading = "ADEQUATE"                                    # G-4
    return out


_F_TABLE = {
    ("STRONG", "STRONG"): "STRONG", ("STRONG", "ADEQUATE"): "STRONG",
    ("STRONG", "WEAK"): "ADEQUATE",
    ("ADEQUATE", "STRONG"): "STRONG", ("ADEQUATE", "ADEQUATE"): "ADEQUATE",
    ("ADEQUATE", "WEAK"): "WEAK",
    ("WEAK", "STRONG"): "ADEQUATE", ("WEAK", "ADEQUATE"): "WEAK",
    ("WEAK", "WEAK"): "WEAK",
    ("STRONG", "UNKNOWN"): "ADEQUATE", ("ADEQUATE", "UNKNOWN"): "ADEQUATE",
    ("WEAK", "UNKNOWN"): "WEAK",
    ("UNKNOWN", "STRONG"): "ADEQUATE", ("UNKNOWN", "ADEQUATE"): "ADEQUATE",
    ("UNKNOWN", "WEAK"): "WEAK",
    ("UNKNOWN", "UNKNOWN"): "UNKNOWN",
}


def combine_f(quality: str, growth: str) -> tuple[str, list[str]]:
    f = _F_TABLE[(quality, growth)]
    reasons = []
    if (quality == "UNKNOWN") != (growth == "UNKNOWN"):
        reasons.append("PILLAR_PARTIAL:F")
    return f, reasons


def _read_pe(fact: Any) -> tuple[str, Optional[Decimal], list[str]]:
    """('VALUE', pe) | ('NOT_MEANINGFUL', None) | ('UNAVAILABLE', None)."""
    if not isinstance(fact, Mapping) or fact.get("calc_status") != "OK":
        return "UNAVAILABLE", None, []
    interp = fact.get("interpretability")
    if interp == "NOT_MEANINGFUL":
        return "NOT_MEANINGFUL", None, []
    pe = fact_decimal(fact.get("value"))
    if interp != "MEANINGFUL" or pe is None or pe <= 0:
        return "UNAVAILABLE", None, [f"INPUT_CONTRACT_MISMATCH:{fact.get('metric', 'PE')}"]
    return "VALUE", pe, []


def read_valuation(pe_ttm: Any, pe_fy: Any, growth: str) -> tuple[str, str, list[str]]:
    """(V reading, basis, reasons). Bands depend on the Growth reading."""
    kind, pe, reasons = _read_pe(pe_ttm)
    basis = "PE_TTM"
    if kind == "UNAVAILABLE":
        kind_fy, pe_fy_v, reasons_fy = _read_pe(pe_fy)
        reasons += reasons_fy
        if kind_fy == "UNAVAILABLE":
            return "UNKNOWN", "NONE", reasons
        kind, pe, basis = kind_fy, pe_fy_v, "PE_FY"
        reasons.append("PE_FY_FALLBACK:valuation")
    if kind == "NOT_MEANINGFUL":
        return "NOT_EVALUABLE", basis, reasons
    attractive_max, fair_max = C.PE_BANDS[growth]
    if pe <= attractive_max:
        return "ATTRACTIVE", basis, reasons
    if pe <= fair_max:
        return "FAIR", basis, reasons
    return "STRETCHED", basis, reasons


def _fact_value(fact: Any) -> Optional[Decimal]:
    if not isinstance(fact, Mapping) or fact.get("calc_status") != "OK":
        return None
    if fact.get("interpretability") == "NOT_MEANINGFUL":
        return None
    return fact_decimal(fact.get("value"))


def read_trend(sma50_pct: Any, sma200_pct: Any) -> str:
    a, b = _fact_value(sma50_pct), _fact_value(sma200_pct)
    if a is None or b is None:
        return "UNKNOWN"
    if b > 0 and b > a:          # close > SMA200 and SMA50 > SMA200
        return "UP"
    if b < 0 and b < a:          # close < SMA200 and SMA50 < SMA200
        return "DOWN"
    return "MIXED"


def read_rsi(rsi_fact: Any) -> tuple[str, list[str]]:
    v = _fact_value(rsi_fact)
    if v is None:
        return "UNKNOWN", []
    reasons = []
    if "RSI_WARMUP" in (rsi_fact.get("reasons") or []):
        reasons.append("RSI_WARMUP:momentum")
    if v <= C.RSI_OVERSOLD_MAX:
        return "OVERSOLD", reasons
    if v >= C.RSI_OVERBOUGHT_MIN:
        return "OVERBOUGHT", reasons
    return "NORMAL", reasons


# ---------------------------------------------------------------------------
# P7 tables (known values only; UNKNOWN is handled by expansion)
# ---------------------------------------------------------------------------


def t_buy(trend: str, rsi: str) -> str:
    if trend == "DOWN":
        return "ADVERSE"
    if trend == "UP":
        return "NEUTRAL" if rsi == "OVERBOUGHT" else "SUPPORTIVE"
    return "NEUTRAL"             # MIXED


BUY_RULES: tuple[tuple[str, Any, int], ...] = (
    ("B-01", lambda f, v, t: f == "WEAK", 0),
    ("B-02", lambda f, v, t: (f, v, t) == ("STRONG", "ATTRACTIVE", "SUPPORTIVE"), 3),
    ("B-03", lambda f, v, t: (f, v, t) == ("STRONG", "ATTRACTIVE", "NEUTRAL"), 2),
    ("B-04", lambda f, v, t: (f, v, t) == ("STRONG", "ATTRACTIVE", "ADVERSE"), 1),
    ("B-05", lambda f, v, t: (f, v, t) == ("STRONG", "FAIR", "SUPPORTIVE"), 2),
    ("B-06", lambda f, v, t: (f, v, t) == ("STRONG", "FAIR", "NEUTRAL"), 1),
    ("B-07", lambda f, v, t: (f, v, t) == ("STRONG", "FAIR", "ADVERSE"), 0),
    ("B-08", lambda f, v, t: (f, v, t) == ("STRONG", "STRETCHED", "SUPPORTIVE"), 1),
    ("B-09", lambda f, v, t: f == "STRONG" and v == "STRETCHED" and t != "SUPPORTIVE", 0),
    ("B-10", lambda f, v, t: (f, v, t) == ("STRONG", "NOT_EVALUABLE", "SUPPORTIVE"), 1),
    ("B-11", lambda f, v, t: f == "STRONG" and v == "NOT_EVALUABLE" and t != "SUPPORTIVE", 0),
    ("B-12", lambda f, v, t: (f, v, t) == ("ADEQUATE", "ATTRACTIVE", "SUPPORTIVE"), 2),
    ("B-13", lambda f, v, t: (f, v, t) == ("ADEQUATE", "ATTRACTIVE", "NEUTRAL"), 1),
    ("B-14", lambda f, v, t: (f, v, t) == ("ADEQUATE", "ATTRACTIVE", "ADVERSE"), 0),
    ("B-15", lambda f, v, t: (f, v, t) == ("ADEQUATE", "FAIR", "SUPPORTIVE"), 1),
    ("B-16", lambda f, v, t: f == "ADEQUATE" and v == "FAIR" and t != "SUPPORTIVE", 0),
    ("B-17", lambda f, v, t: f == "ADEQUATE" and v in ("STRETCHED", "NOT_EVALUABLE"), 0),
)

def _stretched_overbought(v: str, r: str) -> bool:
    return v == "STRETCHED" and r == "OVERBOUGHT"


# Written so that every fully known combination matches exactly one row
# (results identical to the first-match reading of design v1.2 §6).
SELL_RULES: tuple[tuple[str, Any, int], ...] = (
    ("S-01", lambda f, v, tr, r: f == "WEAK" and tr == "DOWN", 3),
    ("S-02", lambda f, v, tr, r: f == "WEAK" and tr != "DOWN", 2),
    ("S-03", lambda f, v, tr, r: f == "ADEQUATE" and _stretched_overbought(v, r), 2),
    ("S-04", lambda f, v, tr, r: (f == "ADEQUATE" and tr == "DOWN"
                                  and not _stretched_overbought(v, r)), 2),
    ("S-05", lambda f, v, tr, r: f == "STRONG" and _stretched_overbought(v, r), 1),
    ("S-06", lambda f, v, tr, r: (f == "STRONG" and tr == "DOWN"
                                  and not _stretched_overbought(v, r)), 1),
    ("S-07", lambda f, v, tr, r: (f != "WEAK" and tr != "DOWN" and (v == "STRETCHED" or r == "OVERBOUGHT")
                                  and not _stretched_overbought(v, r)), 1),
    ("S-08", lambda f, v, tr, r: (f != "WEAK" and v != "STRETCHED" and r != "OVERBOUGHT"
                                  and tr != "DOWN"), 0),
)


class RuleTableGap(RuntimeError):
    """No rule matched a fully known combination (must never happen)."""


def buy_rule(f: str, v: str, tb: str) -> tuple[str, int]:
    if f not in C.F_VALUES or v not in C.V_VALUES or tb not in C.T_BUY_VALUES:
        raise ValueError(f"buy_rule needs known values, got {(f, v, tb)}")
    for rid, pred, level in BUY_RULES:
        if pred(f, v, tb):
            return rid, level
    raise RuleTableGap((f, v, tb))


def sell_rule(f: str, v: str, trend: str, rsi: str) -> tuple[str, int]:
    if (f not in C.F_VALUES or v not in C.V_VALUES or trend not in C.TREND_VALUES
            or rsi not in C.RSI_VALUES):
        raise ValueError(f"sell_rule needs known values, got {(f, v, trend, rsi)}")
    for rid, pred, level in SELL_RULES:
        if pred(f, v, trend, rsi):
            return rid, level
    raise RuleTableGap((f, v, trend, rsi))


def expand_side(side: str, f: str, v: str, trend: str, rsi: str) -> dict:
    """Evaluate one side over every completion of the UNKNOWN inputs."""
    expanded = []
    vs = C.V_VALUES if v == "UNKNOWN" else (v,)
    if v == "UNKNOWN":
        expanded.append("valuation")
    trs = C.TREND_VALUES if trend == "UNKNOWN" else (trend,)
    if trend == "UNKNOWN":
        expanded.append("trend")
    rs = C.RSI_VALUES if rsi == "UNKNOWN" else (rsi,)
    if rsi == "UNKNOWN":
        expanded.append("rsi")
    results = []
    for vv, tt, rr in product(vs, trs, rs):
        if side == "buy":
            results.append(buy_rule(f, vv, t_buy(tt, rr)))
        else:
            results.append(sell_rule(f, vv, tt, rr))
    levels = [lvl for _, lvl in results]
    lo, hi = min(levels), max(levels)
    limiting = sorted({rid for rid, lvl in results if lvl == lo})
    labels = C.BUY_LABELS if side == "buy" else C.SELL_LABELS
    return {
        "level": lo,
        "label": labels[lo],
        "rule_id": limiting[0],
        "applicable_rule_ids": sorted({rid for rid, _ in results}),
        "limiting_rule_ids": limiting,
        "level_range": [lo, hi],
        "level_is_lower_bound": lo != hi,
        "expanded_inputs": expanded,
        "adjustments": [],
    }


def undetermined_side() -> dict:
    return {
        "level": None, "label": C.UNDETERMINED, "rule_id": None,
        "applicable_rule_ids": [], "limiting_rule_ids": [], "level_range": None,
        "level_is_lower_bound": False, "expanded_inputs": [], "adjustments": [],
    }


def conflicts(quality: str, growth: str, f: str, v: str, trend: str, rsi: str,
              buy_level: Optional[int], sell_level: Optional[int]) -> list[str]:
    out = []
    if f == "WEAK" and v == "ATTRACTIVE":
        out.append("CF-01")
    if f == "STRONG" and v == "STRETCHED":
        out.append("CF-02")
    if f == "STRONG" and trend == "DOWN":
        out.append("CF-03")
    if trend == "DOWN" and rsi == "OVERSOLD":
        out.append("CF-04")
    if {quality, growth} == {"STRONG", "WEAK"}:
        out.append("CF-05")
    if f == "WEAK" and trend == "UP":
        out.append("CF-06")
    if v == "NOT_EVALUABLE":
        out.append("CF-07")
    if buy_level is not None and sell_level is not None and buy_level >= 1 and sell_level >= 1:
        out.append("CF-08")
    return out


def confidence(reasons: Sequence[str], blocked: bool) -> dict:
    ordered = sorted(set(reasons))
    if blocked:
        return {"level": C.CONFIDENCE_INSUFFICIENT, "reasons": ordered}
    steps = len({reason_category(r) for r in ordered})
    level = C.CONFIDENCE_LEVELS[min(steps, len(C.CONFIDENCE_LEVELS) - 1)]
    if C.REGIME_UNAVAILABLE in {reason_category(r) for r in ordered} and level == "HIGH":
        level = C.CONFIDENCE_CAP_WITHOUT_REGIME          # safety cap (S4)
    return {"level": level, "reasons": ordered}


# ---------------------------------------------------------------------------
# P6 Market Regime (v1): index trend + universe breadth, explicit rules
# ---------------------------------------------------------------------------


def read_breadth(universe_trends: Sequence[str]) -> str:
    """UP/DOWN when at least half of the trend-known tickers share it."""
    known = [t for t in universe_trends if t in C.TREND_VALUES]
    n = len(known)
    if n < C.REGIME_BREADTH_MIN_N:
        return "UNKNOWN"
    up = Decimal(known.count("UP")) / n
    down = Decimal(known.count("DOWN")) / n
    if up >= C.REGIME_BREADTH_SHARE and down < C.REGIME_BREADTH_SHARE:
        return "UP"
    if down >= C.REGIME_BREADTH_SHARE and up < C.REGIME_BREADTH_SHARE:
        return "DOWN"
    return "MIXED"


def regime_rule(index_trend: str, breadth: str) -> tuple[str, str]:
    """(rule_id, regime). Rows are mutually exclusive and cover every input."""
    if index_trend not in C.TREND_VALUES:
        return "RG-01", "UNKNOWN"
    if index_trend == "DOWN" and breadth in ("DOWN", "UNKNOWN"):
        return "RG-02", "RISK_OFF"
    if index_trend == "UP" and breadth == "UP":
        return "RG-03", "RISK_ON"
    if index_trend == "DOWN":
        return "RG-04", "NEUTRAL"           # index down, breadth UP or MIXED
    return "RG-05", "NEUTRAL"               # index UP (breadth not UP) or MIXED


def apply_regime(buy: dict, regime: str) -> dict:
    """M-01: RISK_OFF caps every buy completion at REGIME_BUY_CAP_RISK_OFF.
    Sell levels are never changed by the regime."""
    cap = C.REGIME_BUY_CAP_RISK_OFF
    if regime != "RISK_OFF" or buy["level_range"][1] <= cap:
        return buy
    out = dict(buy)
    lo, hi = min(buy["level_range"][0], cap), min(buy["level_range"][1], cap)
    out["level"], out["level_range"] = lo, [lo, hi]
    out["label"] = C.BUY_LABELS[lo]
    out["level_is_lower_bound"] = lo != hi
    out["adjustments"] = ["M-01"]
    return out


# ---------------------------------------------------------------------------
# Whole-ticker evaluation
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class StateInputs:
    ticker: str
    evaluation_date: str
    # price result (None when the ticker has no price result)
    price_present: bool = False
    price_fresh: bool = False
    corporate_action: Optional[str] = None
    price_session: Optional[str] = None
    pe_ttm: Optional[Mapping] = None
    pe_fy: Optional[Mapping] = None
    sma50_pct: Optional[Mapping] = None
    sma200_pct: Optional[Mapping] = None
    rsi: Optional[Mapping] = None
    # fundamentals
    quality_status: Optional[str] = None
    quality_score: Any = None
    quality_flow_period_end: Any = None
    quality_cash_as_of: Any = None
    quality_debt_as_of: Any = None
    quality_flow_inputs_consistent: Any = None
    quality_balance_dates_consistent: Any = None
    growth_components: Optional[Mapping] = None
    gcd_status: Optional[str] = None
    # P6 (computed once per run from the index and the universe)
    regime: str = "UNKNOWN"
    regime_rule_id: Optional[str] = None
    regime_index_trend: str = "UNKNOWN"
    regime_breadth: str = "UNKNOWN"
    extra_reasons: tuple = ()


def evaluate(inp: StateInputs) -> dict:
    reasons: list[str] = list(inp.extra_reasons)
    q, r = read_quality(inp.quality_status, inp.quality_score, inp.quality_flow_period_end,
                        inp.quality_cash_as_of, inp.quality_debt_as_of, inp.evaluation_date,
                        inp.quality_flow_inputs_consistent, inp.quality_balance_dates_consistent)
    reasons += r
    g = read_growth(inp.growth_components, inp.gcd_status, inp.evaluation_date)
    reasons += g.reasons
    f, r = combine_f(q, g.reading)
    reasons += r
    v, basis, r = read_valuation(inp.pe_ttm, inp.pe_fy, g.reading)
    reasons += r
    trend = read_trend(inp.sma50_pct, inp.sma200_pct)
    rsi, r = read_rsi(inp.rsi)
    reasons += r
    if v == "UNKNOWN":
        reasons.append("PILLAR_UNKNOWN:valuation")
    if trend == "UNKNOWN":
        reasons.append("PILLAR_UNKNOWN:trend")
    if rsi == "UNKNOWN":
        reasons.append("PILLAR_UNKNOWN:rsi")
    # Regime classification and regime-input completeness are kept apart:
    # REGIME_UNAVAILABLE is removed only when the regime is known AND both
    # of its inputs (index trend, breadth) are known (GPT P6 review A).
    if inp.regime not in C.REGIME_READINGS or inp.regime == "UNKNOWN":
        reasons.append(C.REGIME_UNAVAILABLE)
    elif inp.regime_index_trend not in C.TREND_VALUES:
        reasons.append(f"{C.REGIME_UNAVAILABLE}:index_trend")
    elif inp.regime_breadth not in ("UP", "DOWN", "MIXED"):
        reasons.append(f"{C.REGIME_UNAVAILABLE}:breadth")

    blockers = []
    if not inp.price_present:
        blockers.append("PRICE_RESULT_MISSING")
    else:
        if not inp.price_fresh:
            blockers.append("PRICE_NOT_FRESH")
        if inp.corporate_action is None or inp.corporate_action in C.BLOCKING_CORPORATE_ACTION:
            blockers.append("CORPORATE_ACTION_UNCONFIRMED")
    if f == "UNKNOWN":
        blockers.append("FUNDAMENTALS_UNKNOWN")
    if v == "UNKNOWN" and trend == "UNKNOWN" and rsi == "UNKNOWN":
        blockers.append("TWO_PILLARS_UNKNOWN")
    blockers = sorted(set(blockers))
    blocked = bool(blockers)

    if blocked:
        buy, sell, cfs = undetermined_side(), undetermined_side(), []
    else:
        buy = apply_regime(expand_side("buy", f, v, trend, rsi), inp.regime)
        sell = expand_side("sell", f, v, trend, rsi)
        if buy["level_is_lower_bound"] or sell["level_is_lower_bound"]:
            reasons.append("LEVEL_LOWER_BOUND:levels")
        cfs = conflicts(q, g.reading, f, v, trend, rsi, buy["level"], sell["level"])

    period_ends = {}
    comps = inp.growth_components if isinstance(inp.growth_components, Mapping) else {}
    for m in C.GROWTH_METRICS:
        c = comps.get(m)
        if isinstance(c, Mapping) and parse_iso_date(c.get("period_end")) is not None:
            period_ends[m] = c["period_end"]
    if parse_iso_date(inp.quality_flow_period_end) is not None:
        period_ends["quality_flow"] = inp.quality_flow_period_end

    return {
        "schema_version": C.STATE_SCHEMA_VERSION,
        "thresholds_version": C.THRESHOLDS_VERSION,
        "ticker": inp.ticker,
        "evaluation_date": inp.evaluation_date,
        "status": C.UNDETERMINED if blocked else "EVALUATED",
        "blockers": blockers,
        "pillars": {
            "quality": {"raw_state": q},
            "growth": {"raw_state": g.reading, "excluded": sorted(g.excluded)},
            "fundamentals": {"raw_state": f},
            "valuation": {"raw_state": v, "basis": basis,
                          "band_set": g.reading if basis != "NONE" else "NONE"},
            "trend": {"raw_state": trend},
            "rsi": {"raw_state": rsi},
            "regime": {"raw_state": inp.regime if inp.regime in C.REGIME_READINGS else "UNKNOWN",
                       "rule_id": inp.regime_rule_id,
                       "index_trend": inp.regime_index_trend,
                       "breadth": inp.regime_breadth},
        },
        "buy": buy,
        "sell": sell,
        "conflicts": cfs,
        "confidence": confidence(reasons, blocked),
        "as_of": {
            "price_session": inp.price_session if parse_iso_date(inp.price_session) else None,
            "period_ends": dict(sorted(period_ends.items())),
        },
    }
