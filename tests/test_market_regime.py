"""P6 Market Regime v1: breadth, RG-01..05, M-01 cap, record and CLI."""
from __future__ import annotations

import itertools
import json
import subprocess
import sys
from pathlib import Path

import pytest

from src.state import constants as C
from src.state import investment_state as S
from src.state.inputs import compute_regime, with_regime
from src.state.record import ForbiddenContent, validate_state

from tests.test_investment_state import good_inputs, pct, pe
from tests.test_investment_state_record import (SHA40, SHA64, TICKER_JSON, fact, price_doc,
                                                summary_doc)

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("trends,exp", [
    (["UP"] * 9, "UNKNOWN"),                                   # n < 10
    (["UP"] * 5 + ["DOWN"] * 5, "MIXED"),                       # exactly 50/50
    (["UP"] * 5 + ["MIXED"] * 5, "UP"),                         # 50% boundary
    (["UP"] * 4 + ["MIXED"] * 6, "MIXED"),
    (["DOWN"] * 6 + ["UP"] * 4, "DOWN"),
    (["DOWN"] * 5 + ["MIXED"] * 4 + ["UP"], "DOWN"),
    (["UP"] * 10 + ["UNKNOWN"] * 30, "UP"),                     # unknown ignored
    (["UP"] * 9 + ["UNKNOWN"], "UNKNOWN"),
])
def test_breadth(trends, exp):
    assert S.read_breadth(trends) == exp


REGIME_EXPECTED = {  # (index trend, breadth) -> (rule, regime), written from the design
    **{("UNKNOWN", b): ("RG-01", "UNKNOWN") for b in C.BREADTH_READINGS},
    ("DOWN", "DOWN"): ("RG-02", "RISK_OFF"), ("DOWN", "UNKNOWN"): ("RG-02", "RISK_OFF"),
    ("DOWN", "UP"): ("RG-04", "NEUTRAL"), ("DOWN", "MIXED"): ("RG-04", "NEUTRAL"),
    ("UP", "UP"): ("RG-03", "RISK_ON"),
    ("UP", "DOWN"): ("RG-05", "NEUTRAL"), ("UP", "MIXED"): ("RG-05", "NEUTRAL"),
    ("UP", "UNKNOWN"): ("RG-05", "NEUTRAL"),
    **{("MIXED", b): ("RG-05", "NEUTRAL") for b in C.BREADTH_READINGS},
}


def test_regime_table_all_16_combinations():
    assert len(REGIME_EXPECTED) == 16
    for (t, b), exp in REGIME_EXPECTED.items():
        assert S.regime_rule(t, b) == exp, (t, b)


def test_m01_caps_buy_only_under_risk_off():
    for f, v, tr, r in itertools.product(C.F_VALUES, C.V_READINGS, C.TREND_READINGS,
                                          C.RSI_READINGS):
        buy = S.expand_side("buy", f, v, tr, r)
        for regime in C.REGIME_READINGS:
            out = S.apply_regime(buy, regime)
            if regime == "RISK_OFF":
                assert out["level"] == min(buy["level"], 2)
                assert out["level_range"] == [min(x, 2) for x in buy["level_range"]]
                assert out["adjustments"] == (["M-01"] if buy["level_range"][1] > 2 else [])
                assert out["label"] == C.BUY_LABELS[out["level"]]
            else:
                assert out == buy


def regime(**kw):
    base = {"regime": "RISK_OFF", "regime_rule_id": "RG-02", "regime_index_trend": "DOWN",
            "regime_breadth": "DOWN"}
    base.update(kw)
    return base


def test_evaluate_with_regime_known_and_risk_off_cap():
    st = S.evaluate(with_regime(good_inputs(), regime()))
    assert st["buy"]["level"] == 2 and st["buy"]["adjustments"] == ["M-01"]
    assert st["buy"]["rule_id"] == "B-02"                     # table rule kept for the trace
    assert st["sell"]["adjustments"] == []
    assert "REGIME_UNAVAILABLE" not in st["confidence"]["reasons"]
    assert st["confidence"]["level"] == "HIGH"                 # cap lifted when regime known
    assert st["pillars"]["regime"] == {"raw_state": "RISK_OFF", "rule_id": "RG-02",
                                       "index_trend": "DOWN", "breadth": "DOWN"}
    validate_state(st)


def test_evaluate_without_regime_keeps_v1_behaviour():
    st = S.evaluate(good_inputs())
    assert st["buy"]["level"] == 3 and st["buy"]["adjustments"] == []
    assert st["confidence"]["level"] == "MEDIUM" and "REGIME_UNAVAILABLE" in st["confidence"]["reasons"]
    assert st["pillars"]["regime"]["raw_state"] == "UNKNOWN"


def test_regime_never_changes_sell_or_blocked_states():
    for rg in (regime(), regime(regime="RISK_ON", regime_rule_id="RG-03", regime_index_trend="UP",
                                regime_breadth="UP")):
        a = S.evaluate(good_inputs(sma50_pct=pct(-3), sma200_pct=pct(-10)))
        b = S.evaluate(with_regime(good_inputs(sma50_pct=pct(-3), sma200_pct=pct(-10)), rg))
        assert a["sell"] == b["sell"]
        blocked = S.evaluate(with_regime(good_inputs(price_present=False), rg))
        assert blocked["status"] == "UNDETERMINED" and blocked["buy"]["adjustments"] == []


def test_record_rejects_bad_regime_fields():
    st = S.evaluate(with_regime(good_inputs(), regime()))
    for path, val in ((("pillars", "regime", "raw_state"), "PANIC"),
                      (("pillars", "regime", "rule_id"), "RG-99"),
                      (("pillars", "regime", "breadth"), 0.6),
                      (("sell", "adjustments"), ["M-01"]),
                      (("buy", "adjustments"), ["M-02"])):
        bad = json.loads(json.dumps(st))
        obj = bad
        for k in path[:-1]:
            obj = obj[k]
        obj[path[-1]] = val
        with pytest.raises(ForbiddenContent):
            validate_state(bad)


def _result(ticker, a, b, fresh="FRESH"):
    return {"ticker": ticker, "facts": [fact("PRICE_VS_SMA50_PCT", a, interp=None),
                                        fact("PRICE_VS_SMA200_PCT", b, interp=None)],
            "status": {"corporate_action": "NO_EVENT_VERIFIED"},
            "freshness": {"status": fresh, "actual_session": "2026-12-11"}}


def test_compute_regime_from_results():
    down = {f"T{i}": _result(f"T{i}", -3, -10) for i in range(10)}
    assert compute_regime(_result("SPY", -3, -10), down)["regime"] == "RISK_OFF"
    up = {f"T{i}": _result(f"T{i}", 3, 10) for i in range(10)}
    assert compute_regime(_result("SPY", 3, 10), up) == {
        "regime": "RISK_ON", "regime_rule_id": "RG-03", "regime_index_trend": "UP",
        "regime_breadth": "UP"}
    stale = {f"T{i}": _result(f"T{i}", 3, 10, fresh="STALE") for i in range(10)}
    assert compute_regime(_result("SPY", 3, 10), stale)["regime_breadth"] == "UNKNOWN"
    assert compute_regime(None, up)["regime"] == "UNKNOWN"
    assert compute_regime({"ticker": "SPY", "error": "X"}, up)["regime_rule_id"] == "RG-01"
    assert compute_regime(_result("SPY", 3, 10, fresh="STALE"), up)["regime"] == "UNKNOWN"


def test_cli_with_regime_json(tmp_path):
    (tmp_path / "sec").mkdir()
    (tmp_path / "sec" / "summary.json").write_text(json.dumps(summary_doc()))
    (tmp_path / "sec" / "AAA.json").write_text(json.dumps(TICKER_JSON))
    (tmp_path / "price_1.json").write_text(json.dumps(price_doc()))
    (tmp_path / "spy.json").write_text(json.dumps({"results": [_result("SPY", 3, 10)]}))
    out = tmp_path / "state.json"
    r = subprocess.run([sys.executable, "scripts/run_investment_state.py",
                        "--summary", str(tmp_path / "sec" / "summary.json"),
                        "--sec-dir", str(tmp_path / "sec"),
                        "--price-json", str(tmp_path / "price_1.json"),
                        "--regime-json", str(tmp_path / "spy.json"),
                        "--evaluation-date", "2026-12-12", "--run-id", "t1",
                        "--code-sha", SHA40, "--prompt-version", "daily_v2.9",
                        "--prompt-sha256", SHA64, "--out", str(out)],
                       cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    # breadth needs 10 fresh tickers -> UNKNOWN; index UP -> RG-05 NEUTRAL (known)
    assert "regime_known=yes" in r.stdout and r.stdout.strip().endswith("contract_mismatch=0")
    rec = json.loads(out.read_text())
    assert "SPY" not in [s["ticker"] for s in rec["states"]]
    assert rec["states"][0]["pillars"]["regime"]["rule_id"] == "RG-05"


def test_routine_v29_template_manifest():
    import hashlib
    import re
    m = json.loads((ROOT / "ops/routine/manifest_v2.9.json").read_text(encoding="utf-8"))
    body = (ROOT / "ops/routine" / m["template_file"]).read_bytes()
    assert hashlib.sha256(body).hexdigest() == m["template_sha256"]
    text = body.decode("utf-8")
    assert "PROMPT_VERSION=daily_v2.9" in text.splitlines()[0]
    assert re.search(r"\b[0-9a-f]{40}\b", text) is None and re.search(r"\b[0-9a-f]{64}\b", text) is None
    assert "--tickers SPY" in text and "--regime-json /tmp/out/regime/price_spy.json" in text
    assert "price_spy.json" not in text.split("Step 4 (validate)")[1].split("Step 4b")[0]  # not globbed


# ---- GPT P6 review A: regime result vs. input completeness ----------------
@pytest.mark.parametrize("index_trend", ["UP", "MIXED", "DOWN"])
def test_partial_regime_inputs_keep_regime_unavailable_and_no_high(index_trend):
    rid, rg = S.regime_rule(index_trend, "UNKNOWN")
    st = S.evaluate(with_regime(good_inputs(), {
        "regime": rg, "regime_rule_id": rid, "regime_index_trend": index_trend,
        "regime_breadth": "UNKNOWN"}))
    assert "REGIME_UNAVAILABLE:breadth" in st["confidence"]["reasons"]
    assert st["confidence"]["level"] != "HIGH"
    validate_state(st)


def test_full_regime_inputs_allow_high():
    st = S.evaluate(with_regime(good_inputs(), regime(regime="NEUTRAL", regime_rule_id="RG-05",
                                                       regime_index_trend="UP",
                                                       regime_breadth="MIXED")))
    assert not any(r.startswith("REGIME_UNAVAILABLE") for r in st["confidence"]["reasons"])
    assert st["confidence"]["level"] == "HIGH"


def test_unknown_breadth_regime_is_the_conservative_completion():
    """With breadth UNKNOWN, the M-01 effect equals the most restrictive
    completion over breadth in {UP, DOWN, MIXED} -- so a buy level 3 is only
    allowed when no completion would be RISK_OFF."""
    for t in ("UP", "MIXED", "DOWN"):
        _, rg_unknown = S.regime_rule(t, "UNKNOWN")
        completions = [S.regime_rule(t, b)[1] for b in ("UP", "DOWN", "MIXED")]
        for f, v, tr, r in itertools.product(C.F_VALUES, C.V_READINGS, C.TREND_READINGS,
                                              C.RSI_READINGS):
            buy = S.expand_side("buy", f, v, tr, r)
            got = S.apply_regime(buy, rg_unknown)["level"]
            assert got == min(S.apply_regime(buy, c)["level"] for c in completions)
