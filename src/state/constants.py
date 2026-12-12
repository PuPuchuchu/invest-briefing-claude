"""Frozen v1 constants (design v1.2 §3, S1: fixed before the shadow run).

Changing any value here is a threshold change: it needs a separately
validated v2 and a separate owner approval (DEC-070, S1). Bump
THRESHOLDS_VERSION with any change.
"""
from __future__ import annotations

from decimal import Decimal

STATE_SCHEMA_VERSION = "investment_state_v1.1"
RECORD_SCHEMA_VERSION = "daily_state_record_v1"
# v2 = v1 thresholds unchanged + P6 Market Regime rules (RG-01..05, M-01).
THRESHOLDS_VERSION = "p5_thresholds_v2"

# --- Quality v0.2 element score (1..5) --------------------------------------
QUALITY_STRONG_MIN = Decimal("4.0")
QUALITY_ADEQUATE_MIN = Decimal("2.5")

# --- Growth (values are ratios: 0.15 == 15%) --------------------------------
GROWTH_STRONG_REVENUE_YOY_MIN = Decimal("0.15")
GROWTH_STRONG_CAGR_MIN = Decimal("0.15")
GROWTH_METRICS = ("revenue_yoy", "operating_income_yoy", "eps_yoy",
                  "fcf_yoy", "revenue_cagr_3y")
YOY_METRICS = ("revenue_yoy", "operating_income_yoy", "eps_yoy", "fcf_yoy")

# LOW_BASE: same rule as routine v2.7 Step 2b (YoY: 1+v >= 5; CAGR: (1+v)^3 >= 5)
LOW_BASE_MULTIPLE = Decimal("5")

# --- Filing recency (days from period end to evaluation date) ---------------
STALE_QUARTERLY_DAYS = 135
STALE_ANNUAL_DAYS = 380
# Quality v0.2 flows are annual fiscal-year flows (periods.flow_basis
# "ANNUAL_FY"), so their recency uses the annual limit; its balance-sheet
# dates (cash, debt) are instants and use the quarterly limit.
STALE_QUALITY_FLOW_DAYS = STALE_ANNUAL_DAYS
STALE_QUALITY_BALANCE_DAYS = STALE_QUARTERLY_DAYS

# --- Valuation: growth-adjusted absolute PER screening heuristic ------------
# (attractive_max, fair_max): ATTRACTIVE if PE <= a; FAIR if a < PE <= f;
# STRETCHED if PE > f. Not PEG, not a peer or intrinsic-value judgement.
PE_BANDS = {
    "STRONG": (Decimal("25"), Decimal("50")),
    "ADEQUATE": (Decimal("15"), Decimal("30")),
    "UNKNOWN": (Decimal("15"), Decimal("30")),
    "WEAK": (Decimal("10"), Decimal("20")),
}

# --- Momentum ---------------------------------------------------------------
RSI_OVERSOLD_MAX = Decimal("30")
RSI_OVERBOUGHT_MIN = Decimal("70")

# --- P6 Market Regime (v1: index trend + universe breadth) -----------------
REGIME_TICKER = "SPY"
REGIME_BREADTH_MIN_N = 10                 # trend-known, fresh universe tickers
REGIME_BREADTH_SHARE = Decimal("0.5")     # share of UP (or DOWN) tickers
REGIME_BUY_CAP_RISK_OFF = 2               # M-01: RISK_OFF caps the buy level at 2

# --- Enumerations -----------------------------------------------------------
PILLAR_READINGS = ("STRONG", "ADEQUATE", "WEAK", "UNKNOWN")
F_VALUES = ("STRONG", "ADEQUATE", "WEAK")
V_VALUES = ("ATTRACTIVE", "FAIR", "STRETCHED", "NOT_EVALUABLE")
V_READINGS = V_VALUES + ("UNKNOWN",)
TREND_VALUES = ("UP", "MIXED", "DOWN")
TREND_READINGS = TREND_VALUES + ("UNKNOWN",)
RSI_VALUES = ("OVERSOLD", "NORMAL", "OVERBOUGHT")
RSI_READINGS = RSI_VALUES + ("UNKNOWN",)
T_BUY_VALUES = ("SUPPORTIVE", "NEUTRAL", "ADVERSE")
REGIME_READINGS = ("RISK_ON", "NEUTRAL", "RISK_OFF", "UNKNOWN")
REGIME_RULES = ("RG-01", "RG-02", "RG-03", "RG-04", "RG-05")
BREADTH_READINGS = ("UP", "DOWN", "MIXED", "UNKNOWN")
ADJUSTMENT_CODES = ("M-01",)
V_BASIS_VALUES = ("PE_TTM", "PE_FY", "NONE")

BUY_LABELS = {3: "STRONG_CANDIDATE", 2: "CANDIDATE", 1: "WATCH", 0: "NONE"}
SELL_LABELS = {3: "EXIT_REVIEW", 2: "TRIM_REVIEW", 1: "WATCH", 0: "NONE"}
UNDETERMINED = "UNDETERMINED"

CONFLICT_CODES = ("CF-01", "CF-02", "CF-03", "CF-04", "CF-05", "CF-06",
                  "CF-07", "CF-08")

CONFIDENCE_LEVELS = ("HIGH", "MEDIUM", "LOW")
CONFIDENCE_INSUFFICIENT = "INSUFFICIENT"
# v1: no Market Regime (P6) -> always present, caps Confidence at MEDIUM (S4)
REGIME_UNAVAILABLE = "REGIME_UNAVAILABLE"
CONFIDENCE_CAP_WITHOUT_REGIME = "MEDIUM"

# Reason-code categories (the part before ':'); each lowers Confidence once.
REASON_CATEGORIES = (
    "COMPARABILITY_EXCLUDED",
    "FILING_STALE",
    "GROWTH_PARTIAL",
    "INPUT_CONTRACT_MISMATCH",
    "INPUT_WITHHELD",
    "LEVEL_LOWER_BOUND",
    "LOW_BASE_USED",
    "MIXED_PERIODS",
    "PE_FY_FALLBACK",
    "PERIOD_END_MISSING",
    "PILLAR_PARTIAL",
    "PILLAR_UNKNOWN",
    "REGIME_UNAVAILABLE",
    "RSI_WARMUP",
)

BLOCKER_CODES = (
    "CORPORATE_ACTION_UNCONFIRMED",
    "FUNDAMENTALS_UNKNOWN",
    "PRICE_NOT_FRESH",
    "PRICE_RESULT_MISSING",
    "TWO_PILLARS_UNKNOWN",
)

BLOCKING_CORPORATE_ACTION = ("CANDIDATE", "UNVERIFIED")
