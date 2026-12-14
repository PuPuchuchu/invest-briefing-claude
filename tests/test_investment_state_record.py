"""Allow-list validation, record writing, input adapter, CLI and B7 manifest."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from src.state import investment_state as S
from src.state.inputs import build_inputs, index_price_results, index_summary
from src.state.record import (ForbiddenContent, build_record, serialize_record,
                              validate_record, validate_state, write_record)

from tests.test_investment_state import good_inputs

ROOT = Path(__file__).resolve().parents[1]
SHA40 = "5aae7c181df3263685dd40e1c49839960be17be2"
SHA64 = "c79d29502b3c32a2f39291cdf1bab395951789447e37b0c8a52ff4a216a9baa4"


def record_of(*states):
    return build_record(run_id="shadow_2026-12-12", evaluation_date="2026-12-12", code_sha=SHA40,
                        prompt_version="daily_v2.7", prompt_sha256=SHA64, states=list(states))


def test_valid_states_and_record_pass():
    ok = S.evaluate(good_inputs())
    blocked = S.evaluate(good_inputs(ticker="BBB", price_present=False))
    lower = S.evaluate(good_inputs(ticker="CCC", sma50_pct=None))
    for st in (ok, blocked, lower):
        validate_state(st)
    text = serialize_record(record_of(lower, ok, blocked))
    assert [s["ticker"] for s in json.loads(text)["states"]] == ["AAA", "BBB", "CCC"]
    assert serialize_record(record_of(ok, blocked, lower)) == text  # deterministic


@pytest.mark.parametrize("mutate", [
    lambda s: s.__setitem__("price", 123.45),                                 # extra key
    lambda s: s["pillars"]["valuation"].__setitem__("pe", 20.0),              # PER number
    lambda s: s["pillars"]["rsi"].__setitem__("raw_state", 55.0),             # RSI number
    lambda s: s["as_of"].__setitem__("price_session", "175.20"),              # price as text
    lambda s: s["buy"].__setitem__("level", 2.0),                             # float level
    lambda s: s["buy"].__setitem__("level", True),                            # bool level
    lambda s: s["buy"].__setitem__("level", 4),                               # out of range
    lambda s: s["confidence"]["reasons"].append("EPS 3.21"),                  # free text
    lambda s: s["confidence"].__setitem__("level", "VERY_HIGH"),
    lambda s: s["conflicts"].append("CF-99"),
    lambda s: s["as_of"]["period_ends"].__setitem__("close", "2026-12-11"),   # unknown key
    lambda s: s["pillars"]["growth"]["excluded"].append("revenue_yoy:12.5"),
    lambda s: s.__setitem__("ticker", "aapl; 1"),
    lambda s: s["buy"].__setitem__("label", "NONE"),                          # label/level mismatch
    lambda s: s["buy"].__setitem__("level_range", [3, 1]),
    lambda s: s.__setitem__("blockers", ["PRICE_NOT_FRESH"]),                 # status mismatch
])
def test_forbidden_content_is_rejected(mutate):
    st = S.evaluate(good_inputs())
    bad = copy.deepcopy(st)
    mutate(bad)
    with pytest.raises(ForbiddenContent):
        validate_state(bad)
    with pytest.raises(ForbiddenContent):
        serialize_record(record_of(bad))


@pytest.mark.parametrize("field,value", [("code_sha", "abc"), ("prompt_sha256", "x" * 64),
                                         ("prompt_version", "v2.7")])
def test_record_identity_checked(field, value):
    rec = record_of(S.evaluate(good_inputs()))
    rec["identity"][field] = value
    with pytest.raises(ForbiddenContent):
        validate_record(rec)


def test_record_rejects_duplicate_tickers_and_date_mismatch():
    st = S.evaluate(good_inputs())
    with pytest.raises(ForbiddenContent):
        validate_record(record_of(st, copy.deepcopy(st)))
    other = S.evaluate(good_inputs(ticker="ZZZ", evaluation_date="2026-12-13"))
    with pytest.raises(ForbiddenContent):
        validate_record(record_of(st, other))


def test_write_record_owner_only_and_no_overwrite(tmp_path):
    path = tmp_path / "state.json"
    write_record(record_of(S.evaluate(good_inputs())), str(path))
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    with pytest.raises(FileExistsError):
        write_record(record_of(S.evaluate(good_inputs())), str(path))
    bad = record_of(S.evaluate(good_inputs()))
    bad["states"][0]["price"] = 1.0
    with pytest.raises(ForbiddenContent):
        write_record(bad, str(tmp_path / "other.json"))
    assert not (tmp_path / "other.json").exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["state.json"]


def test_levels_reproducible_from_recorded_states_only():
    """Raw pillar states + versions in the record are enough to recompute every
    level, range and rule set (no expanded_states stored)."""
    variants = [good_inputs(), good_inputs(ticker="B", sma50_pct=None),
                good_inputs(ticker="C", rsi=None, pe_ttm=None, pe_fy=None),
                good_inputs(ticker="D", quality_score=2.0)]
    rec = json.loads(serialize_record(record_of(*[S.evaluate(v) for v in variants])))
    assert rec["identity"]["thresholds_version"] == "p5_thresholds_v2"
    for st in rec["states"]:
        p = st["pillars"]
        for side in ("buy", "sell"):
            again = S.expand_side(side, p["fundamentals"]["raw_state"], p["valuation"]["raw_state"],
                                  p["trend"]["raw_state"], p["rsi"]["raw_state"])
            if side == "buy":
                again = S.apply_regime(again, p["regime"]["raw_state"])
            assert again == st[side]


def test_write_failure_leaves_no_partial_file(tmp_path, monkeypatch):
    import src.state.record as R
    def boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(R.os, "link", boom)
    with pytest.raises(OSError):
        write_record(record_of(S.evaluate(good_inputs())), str(tmp_path / "s.json"))
    assert list(tmp_path.iterdir()) == []


# ---------------------------------------------------------------------------
# Input adapter (synthetic documents shaped like main 5aae7c1 outputs)
# ---------------------------------------------------------------------------
def fact(metric, value, status="OK", interp="MEANINGFUL", reasons=()):
    return {"metric": metric, "calc_status": status, "interpretability": interp,
            "value": value, "unit": "X", "rounding": "R", "state": None, "reasons": list(reasons)}


def price_doc(ticker="AAA", **over):
    r = {
        "ticker": ticker,
        "facts": [fact("RSI_14D", 55.0, interp=None), fact("PRICE_VS_SMA50_PCT", 3.0, interp=None),
                  fact("PRICE_VS_SMA200_PCT", 10.0, interp=None), fact("PE_TTM", 20.0),
                  fact("PE_FY", 22.0), fact("EPS_TTM", None), fact("EPS_FY", None)],
        "status": {"corporate_action": "NO_EVENT_VERIFIED", "raw_price": "OK"},
        "freshness": {"status": "FRESH", "expected_session": "2026-12-11",
                      "actual_session": "2026-12-11"},
    }
    r.update(over)
    return {"run": {}, "results": [r, {"ticker": "ERR", "error": "MALFORMED_RESPONSE:X"}]}


def summary_doc():
    comps = {m: {"status": "OK", "value": 0.05, "reason_code": None, "period_end": "2026-09-30",
                 "base_period_end": "2025-09-30"} for m in
             ("revenue_yoy", "operating_income_yoy", "eps_yoy", "fcf_yoy")}
    comps["revenue_yoy"]["value"] = 0.3
    comps["revenue_cagr_3y"] = {"status": "OK", "value": 0.2, "reason_code": None,
                                "period_end": "2025-12-31", "base_period_end": "2022-12-31"}
    return {"records": [
        {"ticker": "AAA", "status": "OK", "quality": {"status": "OK", "score": 4.5},
         "growth": {"_available": True, "components": comps},
         "growth_comparability": {"revenue_cagr_3y": {"status": "CHANGED", "flag": "X"}}},
        {"ticker": "EXC", "status": "EXCLUDED_COMPANY_TYPE"},
    ]}


TICKER_JSON = {"stages": {"quality": {"quality": {"periods": {
    "flow_basis": "ANNUAL_FY", "flow_inputs_consistent": True, "flow_period_end": "2025-12-31",
    "cash_as_of": "2026-09-30", "debt_as_of": ["2026-09-30"], "balance_sheet_as_of": "2026-09-30",
    "balance_dates_consistent": True}}}}}


def test_adapter_maps_contract_fields():
    summ = index_summary(summary_doc())
    prices = index_price_results([price_doc()])
    inp = build_inputs("AAA", "2026-12-12", summ["AAA"], TICKER_JSON, prices["AAA"])
    st = S.evaluate(inp)
    assert st["status"] == "EVALUATED"
    assert st["pillars"]["growth"]["excluded"] == ["revenue_cagr_3y:COMPARABILITY_EXCLUDED"]
    assert st["pillars"]["quality"]["raw_state"] == "STRONG"
    assert st["buy"]["rule_id"] == "B-02"
    validate_state(st)


def test_adapter_passes_quality_consistency_flags():
    tj = copy.deepcopy(TICKER_JSON)
    tj["stages"]["quality"]["quality"]["periods"]["balance_dates_consistent"] = False
    st = S.evaluate(build_inputs("AAA", "2026-12-12", index_summary(summary_doc())["AAA"], tj,
                                 index_price_results([price_doc()])["AAA"]))
    assert "MIXED_PERIODS:quality.balance" in st["confidence"]["reasons"]
    validate_state(st)


def test_adapter_error_and_excluded_tickers_are_blocked():
    summ = index_summary(summary_doc())
    prices = index_price_results([price_doc()])
    err = S.evaluate(build_inputs("ERR", "2026-12-12", None, None, prices["ERR"]))
    assert err["blockers"] == ["FUNDAMENTALS_UNKNOWN", "PRICE_RESULT_MISSING", "TWO_PILLARS_UNKNOWN"]
    exc = S.evaluate(build_inputs("EXC", "2026-12-12", summ["EXC"], None, None))
    assert "FUNDAMENTALS_UNKNOWN" in exc["blockers"]


def test_adapter_contract_mismatch_is_recorded_not_guessed():
    prices = index_price_results([price_doc(facts="oops", status={})])
    st = S.evaluate(build_inputs("AAA", "2026-12-12", index_summary(summary_doc())["AAA"],
                                 {"stages": {}}, prices["AAA"]))
    reasons = st["confidence"]["reasons"]
    assert "INPUT_CONTRACT_MISMATCH:price.facts" in reasons
    assert "INPUT_CONTRACT_MISMATCH:price.corporate_action" in reasons
    assert "INPUT_CONTRACT_MISMATCH:quality.periods" in reasons
    assert "CORPORATE_ACTION_UNCONFIRMED" in st["blockers"]


def test_cli_end_to_end_prints_counts_only(tmp_path):
    (tmp_path / "sec").mkdir()
    (tmp_path / "sec" / "summary.json").write_text(json.dumps(summary_doc()))
    (tmp_path / "sec" / "AAA.json").write_text(json.dumps(TICKER_JSON))
    (tmp_path / "price_1.json").write_text(json.dumps(price_doc()))
    out = tmp_path / "state.json"
    r = subprocess.run([sys.executable, "scripts/run_investment_state.py",
                        "--summary", str(tmp_path / "sec" / "summary.json"),
                        "--sec-dir", str(tmp_path / "sec"),
                        "--price-json", str(tmp_path / "price_1.json"),
                        "--evaluation-date", "2026-12-12", "--run-id", "t1",
                        "--code-sha", SHA40, "--prompt-version", "daily_v2.7",
                        "--prompt-sha256", SHA64, "--out", str(out)],
                       cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "STATE_RECORD tickers=3 evaluated=1 undetermined=2 regime_known=no contract_mismatch=0"
    rec = json.loads(out.read_text())
    validate_record(rec)
    assert [s["ticker"] for s in rec["states"]] == ["AAA", "ERR", "EXC"]


# ---------------------------------------------------------------------------
# B7: routine prompt copy and manifest
# ---------------------------------------------------------------------------
def test_routine_manifest_hash_matches_prompt_copy():
    m = json.loads((ROOT / "ops/routine/manifest.json").read_text(encoding="utf-8"))
    body = (ROOT / "ops/routine" / m["prompt_file"]).read_bytes()
    assert hashlib.sha256(body).hexdigest() == m["prompt_sha256"]
    assert m["prompt_version"] in body.decode("utf-8").splitlines()[0]
    assert m["pinned_code_sha"] in body.decode("utf-8")


def test_routine_v28_template_manifest():
    import re
    m = json.loads((ROOT / "ops/routine/manifest_v2.8.json").read_text(encoding="utf-8"))
    body = (ROOT / "ops/routine" / m["template_file"]).read_bytes()
    assert hashlib.sha256(body).hexdigest() == m["template_sha256"]
    text = body.decode("utf-8")
    assert "PROMPT_VERSION=daily_v2.8" in text.splitlines()[0]
    assert re.search(r"\b[0-9a-f]{40}\b", text) is None          # no pinned SHA inside
    assert re.search(r"\b[0-9a-f]{64}\b", text) is None          # no own hash inside
    for ph in m["placeholders"]:
        assert ph in text
    # the shadow step calls the runner with the allowed identity format
    assert "scripts/run_investment_state.py" in text and "--prompt-version daily_v2.8" in text
