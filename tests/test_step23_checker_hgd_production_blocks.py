"""v2.13 cross-check: every HGD_V1 block the production diagnostic emits in its own unit-test scenarios satisfies the
checker's independent schema (H0). The checker itself never imports production code; only this test joins the two,
so a schema drift on either side fails here instead of in the first real E1 run."""
import importlib.util, inspect, sys
from pathlib import Path

from src.fundamentals import history_gap_diagnostics as hgd

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("step23_checker_v2_3", REPO / "scripts" / "step23_checker_v2_3.py")
ck = sys.modules.get(_spec.name)
if ck is None:
    ck = importlib.util.module_from_spec(_spec)
    sys.modules[_spec.name] = ck
    _spec.loader.exec_module(ck)

import tests.test_history_gap_diagnostics as scen  # noqa: E402  (production scenarios)


def _collect_blocks(monkeypatch):
    seen = []
    real = hgd.diagnose_revenue_cagr_history_gap

    def rec(**kw):
        b = real(**kw)
        if b is not None:
            seen.append(b)
        return b
    monkeypatch.setattr(hgd, "diagnose_revenue_cagr_history_gap", rec)
    real_obs = scen.obs

    def sec_obs(*a, **kw):          # the scenarios' placeholder accession ids -> SEC format (T0 / H0 require it)
        o = real_obs(*a, **kw)
        if "accn" not in kw:
            o["accn"] = "%010d-%02d-%06d" % (320193, int(o["fy"]) % 100 if str(o["fy"]).isdigit() else 0,
                                           abs(hash((o["start"], o["end"], o["filed"], o["form"]))) % 10**6)
        return o
    monkeypatch.setattr(scen, "obs", sec_obs)
    for name, fn in sorted(vars(scen).items()):
        if not (name.startswith("test_") and callable(fn)) or inspect.signature(fn).parameters:
            continue
        try:
            fn()
        except Exception:     # a scenario that expects an exception still leaves its earlier blocks
            pass
    return seen


def test_production_blocks_pass_checker_schema(monkeypatch):
    blocks = _collect_blocks(monkeypatch)
    rules = {b["classification"]["rule"] for b in blocks}
    assert len(blocks) >= 20 and {"R1", "R2", "R3", "R4", "R5"} <= rules
    bad = {i: ck.hgd_block_problems(b) for i, b in enumerate(blocks)}
    assert {i: p for i, p in bad.items() if p} == {}


def test_production_error_block_passes_checker_schema():
    b = hgd.error_block(ValueError("x"))
    assert b["classification"]["rule"] == "ERROR"
    assert ck.hgd_block_problems(b) == []


def test_production_codes_and_rules_match_checker_copies():
    assert dict(hgd.CODE_BY_RULE) == ck.HGD_CODE_BY_RULE
    assert set(hgd.DIAGNOSTIC_CODES) == ck.HGD_NEW_CODES | {ck.HGD_INSUFFICIENT}
    assert tuple(hgd.REASON_PRIORITY) == ck.HGD_REASONS
