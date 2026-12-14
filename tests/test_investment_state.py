"""Investment State v1 (design v1.2) -- tables, readings, expansion, invariants."""
from __future__ import annotations

import copy
import decimal as D
import itertools
import json
import subprocess
import sys
from pathlib import Path

import pytest

from src.state import constants as C
from src.state import investment_state as S

EV = "2026-12-12"
ROOT = Path(__file__).resolve().parents[1]

# ---------------------------------------------------------------------------
# Independent reference tables (written from the design text, not the code)
# ---------------------------------------------------------------------------
SUP, NEU, ADV = "SUPPORTIVE", "NEUTRAL", "ADVERSE"
BUY_EXPECTED = {
    # F = WEAK -> B-01 / 0 for every V, T
    **{("WEAK", v, t): ("B-01", 0) for v in C.V_VALUES for t in C.T_BUY_VALUES},
    ("STRONG", "ATTRACTIVE", SUP): ("B-02", 3), ("STRONG", "ATTRACTIVE", NEU): ("B-03", 2),
    ("STRONG", "ATTRACTIVE", ADV): ("B-04", 1),
    ("STRONG", "FAIR", SUP): ("B-05", 2), ("STRONG", "FAIR", NEU): ("B-06", 1),
    ("STRONG", "FAIR", ADV): ("B-07", 0),
    ("STRONG", "STRETCHED", SUP): ("B-08", 1), ("STRONG", "STRETCHED", NEU): ("B-09", 0),
    ("STRONG", "STRETCHED", ADV): ("B-09", 0),
    ("STRONG", "NOT_EVALUABLE", SUP): ("B-10", 1), ("STRONG", "NOT_EVALUABLE", NEU): ("B-11", 0),
    ("STRONG", "NOT_EVALUABLE", ADV): ("B-11", 0),
    ("ADEQUATE", "ATTRACTIVE", SUP): ("B-12", 2), ("ADEQUATE", "ATTRACTIVE", NEU): ("B-13", 1),
    ("ADEQUATE", "ATTRACTIVE", ADV): ("B-14", 0),
    ("ADEQUATE", "FAIR", SUP): ("B-15", 1), ("ADEQUATE", "FAIR", NEU): ("B-16", 0),
    ("ADEQUATE", "FAIR", ADV): ("B-16", 0),
    **{("ADEQUATE", v, t): ("B-17", 0) for v in ("STRETCHED", "NOT_EVALUABLE")
       for t in C.T_BUY_VALUES},
}


def sell_expected(f, v, tr, r):
    if f == "WEAK":
        return ("S-01", 3) if tr == "DOWN" else ("S-02", 2)
    stretched_ob = v == "STRETCHED" and r == "OVERBOUGHT"
    if f == "ADEQUATE":
        if stretched_ob:
            return ("S-03", 2)
        if tr == "DOWN":
            return ("S-04", 2)
    else:  # STRONG
        if stretched_ob:
            return ("S-05", 1)
        if tr == "DOWN":
            return ("S-06", 1)
    if v == "STRETCHED" or r == "OVERBOUGHT":
        return ("S-07", 1)
    return ("S-08", 0)


T_BUY_EXPECTED = {
    ("UP", "OVERSOLD"): SUP, ("UP", "NORMAL"): SUP, ("UP", "OVERBOUGHT"): NEU,
    ("MIXED", "OVERSOLD"): NEU, ("MIXED", "NORMAL"): NEU, ("MIXED", "OVERBOUGHT"): NEU,
    ("DOWN", "OVERSOLD"): ADV, ("DOWN", "NORMAL"): ADV, ("DOWN", "OVERBOUGHT"): ADV,
}


# ---------------------------------------------------------------------------
# 1. Rule tables
# ---------------------------------------------------------------------------
def test_buy_table_36_combinations_exactly_one_rule_each():
    assert len(BUY_EXPECTED) == 36
    for (f, v, t), exp in BUY_EXPECTED.items():
        matches = [rid for rid, pred, _ in S.BUY_RULES if pred(f, v, t)]
        assert len(matches) == 1, (f, v, t, matches)
        assert S.buy_rule(f, v, t) == exp


def test_sell_table_108_combinations():
    n = 0
    for f, v, tr, r in itertools.product(C.F_VALUES, C.V_VALUES, C.TREND_VALUES, C.RSI_VALUES):
        assert S.sell_rule(f, v, tr, r) == sell_expected(f, v, tr, r), (f, v, tr, r)
        n += 1
    assert n == 108


def test_sell_table_exactly_one_rule_each():
    for f, v, tr, r in itertools.product(C.F_VALUES, C.V_VALUES, C.TREND_VALUES, C.RSI_VALUES):
        matches = [rid for rid, pred, _ in S.SELL_RULES if pred(f, v, tr, r)]
        assert len(matches) == 1, (f, v, tr, r, matches)


# design v1 order (first match): S-01 S-02, STR&OB&ADEQUATE, STR&OB&STRONG,
# DOWN&ADEQUATE, DOWN&STRONG, STR or OB, else.  v1.1 renumbered rows 4 and 5.
def _sell_v1(f, v, tr, r):
    rows = (
        ("S-01", f == "WEAK" and tr == "DOWN", 3), ("S-02", f == "WEAK", 2),
        ("S-03", v == "STRETCHED" and r == "OVERBOUGHT" and f == "ADEQUATE", 2),
        ("S-04", v == "STRETCHED" and r == "OVERBOUGHT" and f == "STRONG", 1),
        ("S-05", tr == "DOWN" and f == "ADEQUATE", 2),
        ("S-06", tr == "DOWN" and f == "STRONG", 1),
        ("S-07", v == "STRETCHED" or r == "OVERBOUGHT", 1), ("S-08", True, 0))
    return next((rid, lvl) for rid, ok, lvl in rows if ok)


V1_TO_V11 = {"S-01": "S-01", "S-02": "S-02", "S-03": "S-03", "S-04": "S-05", "S-05": "S-04",
             "S-06": "S-06", "S-07": "S-07", "S-08": "S-08"}


def test_sell_order_change_is_a_pure_renumbering_of_v1():
    for f, v, tr, r in itertools.product(C.F_VALUES, C.V_VALUES, C.TREND_VALUES, C.RSI_VALUES):
        rid1, lvl1 = _sell_v1(f, v, tr, r)
        assert S.sell_rule(f, v, tr, r) == (V1_TO_V11[rid1], lvl1), (f, v, tr, r)


def test_t_buy_mapping():
    for (tr, r), exp in T_BUY_EXPECTED.items():
        assert S.t_buy(tr, r) == exp


@pytest.mark.parametrize("args", [("UNKNOWN", "FAIR", SUP), ("STRONG", "UNKNOWN", SUP),
                                  ("STRONG", "FAIR", "UNKNOWN")])
def test_buy_rule_rejects_unknown(args):
    with pytest.raises(ValueError):
        S.buy_rule(*args)


def test_sell_rule_rejects_unknown():
    with pytest.raises(ValueError):
        S.sell_rule("STRONG", "FAIR", "UNKNOWN", "NORMAL")


# ---------------------------------------------------------------------------
# 2. 320-combination expansion (F 4 x V 5 x trend 4 x RSI 4)
# ---------------------------------------------------------------------------
def _ref_side(side, f, v, tr, r):
    vs = C.V_VALUES if v == "UNKNOWN" else (v,)
    trs = C.TREND_VALUES if tr == "UNKNOWN" else (tr,)
    rs = C.RSI_VALUES if r == "UNKNOWN" else (r,)
    res = []
    for vv, tt, rr in itertools.product(vs, trs, rs):
        if side == "buy":
            res.append(BUY_EXPECTED[(f, vv, T_BUY_EXPECTED[(tt, rr)])])
        else:
            res.append(sell_expected(f, vv, tt, rr))
    lo = min(l for _, l in res)
    hi = max(l for _, l in res)
    return lo, hi, sorted({rid for rid, l in res if l == lo}), sorted({rid for rid, _ in res})


def test_expansion_320_combinations_against_reference():
    count = 0
    for f, v, tr, r in itertools.product(C.PILLAR_READINGS, C.V_READINGS,
                                          C.TREND_READINGS, C.RSI_READINGS):
        count += 1
        if f == "UNKNOWN":
            continue  # blocked before the tables (FUNDAMENTALS_UNKNOWN)
        for side in ("buy", "sell"):
            got = S.expand_side(side, f, v, tr, r)
            lo, hi, limiting, applicable = _ref_side(side, f, v, tr, r)
            assert got["level"] == lo and got["level_range"] == [lo, hi], (side, f, v, tr, r)
            assert got["limiting_rule_ids"] == limiting
            assert got["applicable_rule_ids"] == applicable
            assert got["rule_id"] == limiting[0]
            assert got["level_is_lower_bound"] == (lo != hi)
            exp_inputs = [n for n, x in (("valuation", v), ("trend", tr), ("rsi", r))
                          if x == "UNKNOWN"]
            assert got["expanded_inputs"] == exp_inputs
    assert count == 320


def test_lower_bound_weak_trend_unknown_resolves_s01_s02_ambiguity():
    got = S.expand_side("sell", "WEAK", "FAIR", "UNKNOWN", "NORMAL")
    assert got["level"] == 2 and got["level_range"] == [2, 3]
    assert got["level_is_lower_bound"] is True
    assert got["limiting_rule_ids"] == ["S-02"]
    assert got["applicable_rule_ids"] == ["S-01", "S-02"]


def test_known_down_trend_is_used_even_if_rsi_unknown():
    buy = S.expand_side("buy", "STRONG", "ATTRACTIVE", "DOWN", "UNKNOWN")
    assert buy["level_range"] == [1, 1] and buy["rule_id"] == "B-04"
    sell = S.expand_side("sell", "STRONG", "FAIR", "DOWN", "UNKNOWN")
    assert sell["level_range"] == [1, 1]


def test_v_unknown_expands_over_all_four_values():
    for f in C.F_VALUES:
        for side in ("buy", "sell"):
            got = S.expand_side(side, f, "UNKNOWN", "UP", "NORMAL")
            assert got["expanded_inputs"] == ["valuation"]
            levels = [S.expand_side(side, f, v, "UP", "NORMAL")["level"] for v in C.V_VALUES]
            assert got["level_range"] == [min(levels), max(levels)]
            assert set(got["applicable_rule_ids"]) == {
                S.expand_side(side, f, v, "UP", "NORMAL")["rule_id"] for v in C.V_VALUES}


def test_unknown_never_promoted_above_any_completion():
    for f, v, tr, r in itertools.product(C.F_VALUES, C.V_READINGS, C.TREND_READINGS,
                                          C.RSI_READINGS):
        for side in ("buy", "sell"):
            got = S.expand_side(side, f, v, tr, r)
            lo, _, _, _ = _ref_side(side, f, v, tr, r)
            assert got["level"] <= lo


# ---------------------------------------------------------------------------
# 3. Readings
# ---------------------------------------------------------------------------
def test_quality_bands_and_boundaries():
    def q(score, flow="2026-09-30", cash="2026-09-30", debt=None):
        return S.read_quality("OK", score, flow, cash, debt, EV)[0]
    assert q(4.0) == "STRONG" and q(3.99) == "ADEQUATE"
    assert q(2.5) == "ADEQUATE" and q(2.49) == "WEAK"
    assert S.read_quality("MISSING", 4.5, "2026-09-30", None, None, EV)[0] == "UNKNOWN"
    assert S.read_quality("WITHHELD", 4.5, "2026-09-30", None, None, EV) == (
        "UNKNOWN", ["INPUT_WITHHELD:quality"])
    assert S.read_quality("OK", "4.5", "2026-09-30", None, None, EV)[0] == "UNKNOWN"
    assert S.read_quality("OK", True, "2026-09-30", None, None, EV)[0] == "UNKNOWN"


def _ago(days):
    from datetime import date, timedelta
    return (date(2026, 12, 12) - timedelta(days=days)).isoformat()


def test_quality_flow_is_annual_and_balance_is_quarterly():
    # flows are ANNUAL_FY (Quality v0.2 periods.flow_basis): annual limit 380 days
    assert S.read_quality("OK", 4.5, _ago(346), None, None, EV)[0] == "STRONG"
    assert S.read_quality("OK", 4.5, _ago(380), None, None, EV)[0] == "STRONG"
    assert S.read_quality("OK", 4.5, _ago(381), None, None, EV) == (
        "UNKNOWN", ["FILING_STALE:quality.flow"])
    # balance-sheet instants: quarterly limit 135 days, oldest date decides
    assert S.read_quality("OK", 4.5, _ago(300), _ago(135), [_ago(10)], EV)[0] == "STRONG"
    assert S.read_quality("OK", 4.5, _ago(300), _ago(10), [_ago(10), _ago(136)], EV) == (
        "UNKNOWN", ["FILING_STALE:quality.balance"])
    assert S.read_quality("OK", 4.5, None, None, None, EV) == (
        "UNKNOWN", ["PERIOD_END_MISSING:quality.flow"])
    assert S.read_quality("OK", 4.5, "not-a-date", None, None, EV)[0] == "UNKNOWN"
    assert S.read_quality("OK", 4.5, _ago(10), "bad", None, EV) == (
        "UNKNOWN", ["INPUT_CONTRACT_MISMATCH:quality.balance_date"])
    assert S.read_quality("OK", 4.5, _ago(10), None, "2026-09-30", EV) == (
        "UNKNOWN", ["INPUT_CONTRACT_MISMATCH:quality.debt_as_of"])


def test_quality_mixed_periods_recorded():
    # Quality nulls flow_period_end when its flows are from different periods
    assert S.read_quality("OK", 4.5, None, None, None, EV, flow_inputs_consistent=False) == (
        "UNKNOWN", ["MIXED_PERIODS:quality.flow"])
    # different cash and debt dates: Quality still scores; reading kept, reason recorded
    reading, reasons = S.read_quality("OK", 4.5, _ago(300), _ago(10), [_ago(40)], EV,
                                      flow_inputs_consistent=True, balance_dates_consistent=False)
    assert reading == "STRONG" and reasons == ["MIXED_PERIODS:quality.balance"]
    assert S.read_quality("OK", 4.5, _ago(300), _ago(10), [_ago(10)], EV, True, True) == ("STRONG", [])


def comp(value, end="2026-09-30", status="OK"):
    return {"status": status, "value": value, "period_end": end, "base_period_end": None}


def growth(**kw):
    base = {m: comp(0.05) for m in C.GROWTH_METRICS}
    base["revenue_cagr_3y"] = comp(0.05, end="2025-12-31")
    base.update(kw)
    return base


def test_growth_readings_g1_to_g4():
    assert S.read_growth(growth(revenue_yoy=comp(None, status="MISSING")), None, EV).reading == "UNKNOWN"
    assert S.read_growth(growth(revenue_yoy=comp(-0.01), eps_yoy=comp(-0.2)), None, EV).reading == "WEAK"
    assert S.read_growth(growth(revenue_yoy=comp(-0.01), operating_income_yoy=comp(-0.2)), None, EV).reading == "WEAK"
    assert S.read_growth(growth(revenue_yoy=comp(0.15), revenue_cagr_3y=comp(0.15, "2025-12-31")), None, EV).reading == "STRONG"
    assert S.read_growth(growth(revenue_yoy=comp(0.1499), revenue_cagr_3y=comp(0.2, "2025-12-31")), None, EV).reading == "ADEQUATE"
    assert S.read_growth(growth(revenue_yoy=comp(0.2), revenue_cagr_3y=comp(0.1499, "2025-12-31")), None, EV).reading == "ADEQUATE"
    assert S.read_growth(growth(revenue_yoy=comp(0.2), operating_income_yoy=comp(-0.01),
                                revenue_cagr_3y=comp(0.2, "2025-12-31")), None, EV).reading == "ADEQUATE"
    assert S.read_growth(growth(revenue_yoy=comp(0.0)), None, EV).reading == "ADEQUATE"  # 0 is not < 0


def test_growth_partial_when_oi_and_eps_missing():
    g = S.read_growth(growth(revenue_yoy=comp(-0.1), operating_income_yoy=comp(None, status="MISSING"),
                             eps_yoy=comp(None, status="MISSING")), None, EV)
    assert g.reading == "ADEQUATE" and "GROWTH_PARTIAL:growth" in g.reasons


def test_growth_gcd_changed_excludes_cagr_then_strong_allowed():
    g = S.read_growth(growth(revenue_yoy=comp(0.3), revenue_cagr_3y=comp(0.01, "2025-12-31")), "CHANGED", EV)
    assert g.reading == "STRONG"
    assert g.excluded == ["revenue_cagr_3y:COMPARABILITY_EXCLUDED"]
    assert "COMPARABILITY_EXCLUDED:growth.revenue_cagr_3y" in g.reasons
    g2 = S.read_growth(growth(revenue_yoy=comp(0.3), revenue_cagr_3y=comp(0.01, "2025-12-31")), "ERROR", EV)
    assert g2.excluded == ["revenue_cagr_3y:COMPARABILITY_EXCLUDED"]
    g3 = S.read_growth(growth(revenue_yoy=comp(0.3), revenue_cagr_3y=comp(0.01, "2025-12-31")), "UNCHANGED", EV)
    assert g3.reading == "ADEQUATE" and g3.excluded == []


def test_growth_staleness_and_low_base():
    g = S.read_growth(growth(revenue_yoy=comp(0.3, end="2026-07-29")), None, EV)  # 136 days
    assert g.reading == "UNKNOWN" and "FILING_STALE:growth.revenue_yoy" in g.reasons
    g = S.read_growth(growth(revenue_cagr_3y=comp(0.3, end="2025-11-26")), None, EV)  # 381 days
    assert "revenue_cagr_3y:FILING_STALE" in g.excluded
    g = S.read_growth(growth(revenue_cagr_3y=comp(0.3, end="2025-11-27")), None, EV)  # 380 days
    assert g.excluded == []
    g = S.read_growth(growth(revenue_yoy=comp(4.0)), None, EV)  # 1+v = 5 -> LOW_BASE
    assert g.reading == "ADEQUATE" and "LOW_BASE_USED:growth" in g.reasons
    g = S.read_growth(growth(revenue_yoy=comp(float("nan"))), None, EV)
    assert g.reading == "UNKNOWN" and "INPUT_CONTRACT_MISMATCH:growth.revenue_yoy" in g.reasons
    g = S.read_growth(growth(eps_yoy=comp(None, status="WITHHELD")), None, EV)
    assert "INPUT_WITHHELD:growth.eps_yoy" in g.reasons


# ---- LOW_BASE parity with routine v2.7 Step 2b ----------------------------
def routine_L(m, c):
    """Copied from routine v2.7 Step 2b (`L`), unchanged."""
    return 'NA' if c['status'] != 'OK' or c.get('value') is None else (
        'LOW_BASE' if ((1 + D.Decimal(c['value'])) ** 3 if m == 'revenue_cagr_3y'
                       else 1 + D.Decimal(c['value'])) >= 5 else 'NA')


@pytest.mark.parametrize("text", ["3.99", "4.0", "4.00", "4.01", "-0.5", "0", "0.7099",
                                  "0.7100", "0.70997594", "0.70997595", "12.3", "-3.0"])
@pytest.mark.parametrize("metric", ["revenue_yoy", "revenue_cagr_3y"])
def test_low_base_parity_with_routine(text, metric):
    routine_c = json.loads('{"status":"OK","value":%s}' % text, parse_float=D.Decimal)
    ours_c = json.loads('{"status":"OK","value":%s}' % text)
    assert S.low_base_flag(metric, ours_c["status"], ours_c["value"]) == routine_L(metric, routine_c)


LOW_BASE_EXPECTED = [  # (metric, value, expected) fixed by hand from the rule text
    ("revenue_yoy", 3.99, "NA"), ("revenue_yoy", 4.0, "LOW_BASE"), ("revenue_yoy", 4.01, "LOW_BASE"),
    ("eps_yoy", 0.0, "NA"), ("eps_yoy", -0.5, "NA"), ("eps_yoy", -1.0, "NA"), ("eps_yoy", -6.0, "NA"),
    ("fcf_yoy", 25.0, "LOW_BASE"), ("operating_income_yoy", 1, "NA"), ("operating_income_yoy", 4, "LOW_BASE"),
    ("revenue_cagr_3y", 0.7099, "NA"), ("revenue_cagr_3y", 0.70997594, "NA"),
    ("revenue_cagr_3y", 0.70997595, "LOW_BASE"), ("revenue_cagr_3y", 0.71, "LOW_BASE"),
    ("revenue_cagr_3y", 0.0, "NA"), ("revenue_cagr_3y", -0.5, "NA"), ("revenue_cagr_3y", -2.5, "NA"),
    # unit: values are ratios (0.15 == 15%); a percent-scaled 15.0 would read as LOW_BASE
    ("revenue_yoy", 0.15, "NA"), ("revenue_yoy", 15.0, "LOW_BASE"),
]


@pytest.mark.parametrize("metric,value,expected", LOW_BASE_EXPECTED)
def test_low_base_explicit_expectations(metric, value, expected):
    assert S.low_base_flag(metric, "OK", value) == expected


@pytest.mark.parametrize("value", [None, float("nan"), float("inf"), float("-inf"), True, "4.5", [4]])
def test_low_base_invalid_values_are_never_low_base(value):
    assert S.low_base_flag("revenue_yoy", "OK", value) == "NA"
    assert S.low_base_flag("revenue_yoy", "MISSING", 9.0) == "NA"


# ---- F combination ---------------------------------------------------------
def test_f_combination_table():
    assert S.combine_f("STRONG", "WEAK") == ("ADEQUATE", [])
    assert S.combine_f("WEAK", "STRONG") == ("ADEQUATE", [])
    assert S.combine_f("ADEQUATE", "WEAK") == ("WEAK", [])
    assert S.combine_f("STRONG", "UNKNOWN") == ("ADEQUATE", ["PILLAR_PARTIAL:F"])
    assert S.combine_f("UNKNOWN", "WEAK") == ("WEAK", ["PILLAR_PARTIAL:F"])
    assert S.combine_f("UNKNOWN", "UNKNOWN") == ("UNKNOWN", [])
    for q, g in itertools.product(C.PILLAR_READINGS, C.PILLAR_READINGS):
        f, _ = S.combine_f(q, g)
        if "UNKNOWN" in (q, g) and (q, g) != ("UNKNOWN", "UNKNOWN"):
            assert f != "STRONG"


# ---- Valuation -------------------------------------------------------------
def pe(value, status="OK", interp="MEANINGFUL", metric="PE_TTM"):
    return {"metric": metric, "calc_status": status, "interpretability": interp, "value": value,
            "reasons": []}


@pytest.mark.parametrize("g,value,exp", [
    ("STRONG", 25, "ATTRACTIVE"), ("STRONG", 25.01, "FAIR"), ("STRONG", 50, "FAIR"),
    ("STRONG", 50.01, "STRETCHED"),
    ("ADEQUATE", 15, "ATTRACTIVE"), ("ADEQUATE", 15.01, "FAIR"), ("ADEQUATE", 30, "FAIR"),
    ("ADEQUATE", 30.01, "STRETCHED"),
    ("UNKNOWN", 15, "ATTRACTIVE"), ("UNKNOWN", 30.01, "STRETCHED"),
    ("WEAK", 10, "ATTRACTIVE"), ("WEAK", 10.01, "FAIR"), ("WEAK", 20, "FAIR"),
    ("WEAK", 20.01, "STRETCHED"),
])
def test_pe_band_boundaries(g, value, exp):
    assert S.read_valuation(pe(value), None, g) == (exp, "PE_TTM", [])


def test_valuation_special_states():
    assert S.read_valuation(pe(None, interp="NOT_MEANINGFUL"), None, "ADEQUATE")[0] == "NOT_EVALUABLE"
    assert S.read_valuation(pe(None, status="INVALID", interp=None), None, "ADEQUATE") == (
        "UNKNOWN", "NONE", [])
    v, basis, r = S.read_valuation(pe(None, status="MISSING", interp=None),
                                   pe(12, metric="PE_FY"), "ADEQUATE")
    assert (v, basis) == ("ATTRACTIVE", "PE_FY") and "PE_FY_FALLBACK:valuation" in r
    for bad in (0, -5, float("nan"), "abc", "1e3", "0.00"):
        v, basis, r = S.read_valuation(pe(bad), None, "ADEQUATE")
        assert v == "UNKNOWN" and "INPUT_CONTRACT_MISMATCH:PE_TTM" in r
    assert S.read_valuation(pe("12.00"), None, "ADEQUATE")[0] == "ATTRACTIVE"   # engine string
    v, _, r = S.read_valuation(pe(20, interp=None), None, "ADEQUATE")
    assert v == "UNKNOWN"


# ---- Trend / RSI -----------------------------------------------------------
def pct(v, status="OK", interp=None):
    return {"calc_status": status, "value": v, "interpretability": interp, "reasons": []}


@pytest.mark.parametrize("a,b,exp", [
    (3, 10, "UP"), (12, 10, "MIXED"), (-1, 2, "UP"), (0, 0.01, "UP"),
    (-3, -10, "DOWN"), (-12, -10, "MIXED"), (1, -2, "DOWN"),
    (5, 0, "MIXED"), (-5, 0, "MIXED"), (4, 4, "MIXED"), (-4, -4, "MIXED"),
])
def test_trend_from_two_ratios(a, b, exp):
    assert S.read_trend(pct(a), pct(b)) == exp


def test_trend_unknown_cases():
    assert S.read_trend(pct(1), None) == "UNKNOWN"
    assert S.read_trend(pct(1), pct(None, interp="NOT_MEANINGFUL")) == "UNKNOWN"
    assert S.read_trend(pct(1, status="MISSING"), pct(2)) == "UNKNOWN"


@pytest.mark.parametrize("v,exp", [(30, "OVERSOLD"), (30.1, "NORMAL"), (69.9, "NORMAL"),
                                   (70, "OVERBOUGHT")])
def test_rsi_zones(v, exp):
    assert S.read_rsi(pct(v))[0] == exp


def test_rsi_warmup_reason():
    f = pct(50)
    f["reasons"] = ["RSI_WARMUP"]
    assert S.read_rsi(f) == ("NORMAL", ["RSI_WARMUP:momentum"])


# ---------------------------------------------------------------------------
# 4. Confidence and conflicts
# ---------------------------------------------------------------------------
def test_confidence_deterministic_and_capped():
    assert S.confidence(["REGIME_UNAVAILABLE"], False) == {"level": "MEDIUM", "reasons": ["REGIME_UNAVAILABLE"]}
    two = S.confidence(["REGIME_UNAVAILABLE", "FILING_STALE:growth.eps_yoy"], False)
    assert two["level"] == "LOW"
    # same category twice lowers once
    same = S.confidence(["REGIME_UNAVAILABLE", "REGIME_UNAVAILABLE"], False)
    assert same["level"] == "MEDIUM"
    stale = S.confidence(["FILING_STALE:a", "FILING_STALE:b"], False)
    assert stale["level"] == "MEDIUM" and stale["reasons"] == ["FILING_STALE:a", "FILING_STALE:b"]
    assert S.confidence([], False)["level"] == "HIGH"
    assert S.confidence(["X:1", "A:2"], True) == {"level": "INSUFFICIENT", "reasons": ["A:2", "X:1"]}
    assert S.confidence(["B", "A", "C"], False)["reasons"] == ["A", "B", "C"]


def test_conflict_predicates():
    cf = S.conflicts
    assert cf("WEAK", "ADEQUATE", "WEAK", "ATTRACTIVE", "MIXED", "NORMAL", 0, 2) == ["CF-01"]
    assert "CF-02" in cf("STRONG", "STRONG", "STRONG", "STRETCHED", "UP", "NORMAL", 1, 1)
    assert "CF-03" in cf("STRONG", "STRONG", "STRONG", "FAIR", "DOWN", "NORMAL", 0, 1)
    assert cf("ADEQUATE", "ADEQUATE", "ADEQUATE", "FAIR", "DOWN", "OVERSOLD", 0, 2) == ["CF-04"]
    assert "CF-05" in cf("STRONG", "WEAK", "ADEQUATE", "FAIR", "MIXED", "NORMAL", 0, 0)
    assert "CF-06" in cf("WEAK", "WEAK", "WEAK", "FAIR", "UP", "NORMAL", 0, 2)
    # CF-07 is independent of every other value
    for f, tr, r in itertools.product(C.F_VALUES, C.TREND_READINGS, C.RSI_READINGS):
        assert "CF-07" in cf("ADEQUATE", "ADEQUATE", f, "NOT_EVALUABLE", tr, r, 0, 0)
    assert cf("ADEQUATE", "ADEQUATE", "ADEQUATE", "FAIR", "MIXED", "NORMAL", 1, 1) == ["CF-08"]
    assert cf("ADEQUATE", "ADEQUATE", "ADEQUATE", "FAIR", "MIXED", "NORMAL", 1, 0) == []
    # unknown values create no conflict
    assert cf("UNKNOWN", "UNKNOWN", "STRONG", "UNKNOWN", "UNKNOWN", "UNKNOWN", 0, 0) == []
    out = cf("STRONG", "WEAK", "STRONG", "STRETCHED", "DOWN", "OVERSOLD", 1, 1)
    assert out == sorted(out) and len(out) == len(set(out))


# ---------------------------------------------------------------------------
# 5. Whole-ticker evaluation
# ---------------------------------------------------------------------------
def good_inputs(**kw):
    base = dict(
        ticker="AAA", evaluation_date=EV, price_present=True, price_fresh=True,
        corporate_action="NO_EVENT_VERIFIED", price_session="2026-12-11",
        pe_ttm=pe(20), pe_fy=pe(22, metric="PE_FY"),
        sma50_pct=pct(3), sma200_pct=pct(10), rsi=pct(55),
        quality_status="OK", quality_score=4.5, quality_flow_period_end="2026-09-30",
        quality_cash_as_of="2026-09-30", quality_debt_as_of=["2026-09-30"],
        growth_components=growth(revenue_yoy=comp(0.3), revenue_cagr_3y=comp(0.2, "2025-12-31")),
        gcd_status="UNCHANGED",
    )
    base.update(kw)
    return S.StateInputs(**base)


def test_evaluate_happy_path():
    st = S.evaluate(good_inputs())
    assert st["status"] == "EVALUATED" and st["blockers"] == []
    assert st["pillars"]["fundamentals"]["raw_state"] == "STRONG"
    assert st["pillars"]["valuation"] == {"raw_state": "ATTRACTIVE", "basis": "PE_TTM", "band_set": "STRONG"}
    assert st["buy"]["level"] == 3 and st["buy"]["rule_id"] == "B-02"
    assert st["sell"]["level"] == 0 and st["sell"]["rule_id"] == "S-08"
    assert st["confidence"] == {"level": "MEDIUM", "reasons": ["REGIME_UNAVAILABLE"]}
    assert st["as_of"]["price_session"] == "2026-12-11"


@pytest.mark.parametrize("kw,blocker", [
    (dict(price_present=False), "PRICE_RESULT_MISSING"),
    (dict(price_fresh=False), "PRICE_NOT_FRESH"),
    (dict(corporate_action="CANDIDATE"), "CORPORATE_ACTION_UNCONFIRMED"),
    (dict(corporate_action="UNVERIFIED"), "CORPORATE_ACTION_UNCONFIRMED"),
    (dict(corporate_action=None), "CORPORATE_ACTION_UNCONFIRMED"),
    (dict(quality_status="MISSING", growth_components={}), "FUNDAMENTALS_UNKNOWN"),
    (dict(pe_ttm=None, pe_fy=None, sma50_pct=None, rsi=None), "TWO_PILLARS_UNKNOWN"),
])
def test_blockers(kw, blocker):
    st = S.evaluate(good_inputs(**kw))
    assert st["status"] == "UNDETERMINED" and blocker in st["blockers"]
    assert st["buy"]["level"] is None and st["sell"]["level"] is None
    assert st["buy"]["label"] == "UNDETERMINED" and st["conflicts"] == []
    assert st["confidence"]["level"] == "INSUFFICIENT"


def test_pending_sec_is_not_a_blocker_but_valuation_unknown():
    st = S.evaluate(good_inputs(corporate_action="PENDING_SEC",
                                pe_ttm=pe(None, status="INVALID", interp=None),
                                pe_fy=pe(None, status="INVALID", interp=None, metric="PE_FY")))
    assert st["status"] == "EVALUATED"
    assert st["pillars"]["valuation"]["raw_state"] == "UNKNOWN"
    assert st["buy"]["expanded_inputs"] == ["valuation"]
    assert "PILLAR_UNKNOWN:valuation" in st["confidence"]["reasons"]


def test_partial_t_unknown_is_not_whole_t_unknown():
    # trend unknown, RSI known
    st = S.evaluate(good_inputs(sma50_pct=None))
    assert st["status"] == "EVALUATED" and st["pillars"]["rsi"]["raw_state"] == "NORMAL"
    assert st["buy"]["expanded_inputs"] == ["trend"] and st["sell"]["expanded_inputs"] == ["trend"]
    # trend UP, RSI unknown
    st = S.evaluate(good_inputs(rsi=None))
    assert st["pillars"]["trend"]["raw_state"] == "UP"
    assert st["buy"]["expanded_inputs"] == ["rsi"] and st["buy"]["level_range"] == [2, 3]
    # trend DOWN, RSI unknown: the known DOWN fixes T_buy=ADVERSE
    st = S.evaluate(good_inputs(sma50_pct=pct(-3), sma200_pct=pct(-10), rsi=None))
    assert st["pillars"]["trend"]["raw_state"] == "DOWN"
    assert st["buy"]["level_range"] == [1, 1] and st["buy"]["level_is_lower_bound"] is False
    assert "CF-03" in st["conflicts"] and "CF-04" not in st["conflicts"]
    # V unknown + trend unknown but RSI known: not blocked
    st = S.evaluate(good_inputs(pe_ttm=None, pe_fy=None, sma50_pct=None))
    assert st["status"] == "EVALUATED" and st["blockers"] == []
    # V unknown + trend and RSI unknown: blocked
    st = S.evaluate(good_inputs(pe_ttm=None, pe_fy=None, sma50_pct=None, rsi=None))
    assert st["blockers"] == ["TWO_PILLARS_UNKNOWN"]


def test_lower_bound_adds_reason():
    st = S.evaluate(good_inputs(sma50_pct=None))
    assert st["buy"]["level_is_lower_bound"] is True
    assert "LEVEL_LOWER_BOUND:levels" in st["confidence"]["reasons"]
    assert st["confidence"]["level"] == "LOW"


# ---------------------------------------------------------------------------
# 6. Invariants
# ---------------------------------------------------------------------------
def test_confidence_only_inputs_do_not_change_levels():
    base = S.evaluate(good_inputs())
    warm = pct(55)
    warm["reasons"] = ["RSI_WARMUP"]
    for variant in (good_inputs(rsi=warm), good_inputs(extra_reasons=("INPUT_CONTRACT_MISMATCH:x",)),
                    good_inputs(pe_ttm=pe(None, status="MISSING", interp=None))):
        st = S.evaluate(variant)
        assert st["confidence"] != base["confidence"]
        assert (st["buy"]["level"], st["sell"]["level"]) == (base["buy"]["level"], base["sell"]["level"])


def test_buy_and_sell_computed_independently(monkeypatch):
    calls = []
    orig_buy, orig_sell = S.buy_rule, S.sell_rule
    monkeypatch.setattr(S, "buy_rule", lambda *a: calls.append(("buy", a)) or orig_buy(*a))
    monkeypatch.setattr(S, "sell_rule", lambda *a: calls.append(("sell", a)) or orig_sell(*a))
    S.evaluate(good_inputs())
    # each side's table receives only pillar readings, never the other side's level
    assert all(isinstance(x, str) for _, args in calls for x in args)


def test_deterministic_output():
    a = json.dumps(S.evaluate(good_inputs()), sort_keys=True)
    b = json.dumps(S.evaluate(copy.deepcopy(good_inputs())), sort_keys=True)
    assert a == b


def test_no_numbers_except_levels():
    st = S.evaluate(good_inputs())

    def walk(o, path):
        if isinstance(o, bool) or o is None or isinstance(o, str):
            return
        if isinstance(o, (int, float)):
            assert path in {"buy.level", "sell.level", "buy.level_range", "sell.level_range"}, path
            return
        if isinstance(o, dict):
            for k, v in o.items():
                walk(v, f"{path}.{k}" if path else k)
        elif isinstance(o, list):
            for v in o:
                walk(v, path)
    walk(st, "")


def test_module_imports_no_src_packages():
    code = ("import sys; import src.state.investment_state, src.state.record, src.state.inputs;"
            "bad=[m for m in sys.modules if m.startswith(('src.fundamentals','src.price','src.sec'))];"
            "print(bad); sys.exit(1 if bad else 0)")
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
