"""Checker v2.14: C-1 add-only migration GCD_V1_GROWTH_COMPARABILITY (DEC-069; spec v2.4 section 10).

The NEW run carries real production GCD blocks (built by growth_comparability_diagnostics on synthetic facts), so the
grammar is checked against what production actually emits. No content check group exists (C-2 not approved).
"""

from __future__ import annotations

import copy
import json
import unittest

from test_step23_checker_v2_3 import ABS, Pair, ck, n_profile, p25_entries, run_pair, verdict
from test_growth_comparability_diagnostics import base_rows, obs, run as gcd_run, SP

from src.fundamentals import growth_comparability_diagnostics as g

GCD_MIG = "GCD_V1_GROWTH_COMPARABILITY"


def _blocks():
    unchanged = gcd_run(base_rows())
    changed = gcd_run(base_rows()[:3] + [obs(SP, "2025-02-10", 1100, accn="0000000001-25-000001")])
    ambiguous = gcd_run(base_rows(), raw_extra=[obs(SP, "bad", 1000, accn="0000000001-23-000099")])
    error = g.error_block(ValueError("x"))
    return {"UNCHANGED": unchanged, "CHANGED": changed, "AMBIGUOUS_PERIOD": ambiguous, "ERROR": error}


def gcd_pair(assign=None):
    """BASE: pre-GCD. NEW: AAPL UNCHANGED, GE (governed) CHANGED, LLY not applicable -- plus coverage and summary."""
    blocks = _blocks()
    assign = assign or {"AAPL": blocks["UNCHANGED"], "GE": blocks["CHANGED"]}
    p = Pair()
    p.res["NEW"] = copy.deepcopy(p.res["BASE"]); p.policy["NEW"] = ck.POLICY_V1; p.raw["NEW"] = copy.deepcopy(p.raw["BASE"])
    for t, b in assign.items():
        p.res["NEW"][t]["stages"]["growth_comparability"] = {"status": "OK", "revenue_cagr_3y": copy.deepcopy(b)}

    def summary_mut(summary):
        for rec in summary["records"]:
            b = assign.get(rec["ticker"])
            if b is not None:
                rec["growth_comparability"] = {"revenue_cagr_3y": {"status": b["primary_status"], "flag": b["flag"]}}

    def cov_mut(cov):
        by = {s: sum(1 for b in assign.values() if b["primary_status"] == s) for s in g.STATUSES}
        cov["growth_comparability_diagnostics"] = {
            "diagnostic_version": "GCD_V1", "eligible_record_count": len(p.tickers),
            "not_applicable_count": len(p.tickers) - len(assign), "diagnosed": len(assign),
            "flagged": by["CHANGED"], "by_status": by, "summary_withheld_count": 0}

    p.summary_mut["NEW"] = summary_mut; p.cov_mut["NEW"] = cov_mut
    return p


def gcd_entries(p):
    out = p25_entries(p)
    fa, fb = ck.flat(json.loads(p.files("BASE")["summary.json"])), ck.flat(json.loads(p.files("NEW")["summary.json"]))
    for path in sorted(set(fa) | set(fb)):
        if ck.SUMMARY_RUN_PATHS.fullmatch(path): continue
        va, vb = fa.get(path, ABS), fb.get(path, ABS)
        if ck.same_leaf(va, vb): continue
        op = "add" if va is ABS else ("remove" if vb is ABS else "replace")
        out.append({"file": "summary.json", "path": path, "op": op, "base": copy.deepcopy(va), "new": copy.deepcopy(vb)})
    return out


class GcdMigrationV214(unittest.TestCase):
    def _run(self, p, entries):
        return run_pair(p, profile=n_profile(entries, GCD_MIG))

    def test_registered(self):
        self.assertEqual(ck.VERSION, "checker_v2.14")
        self.assertIn(GCD_MIG, ck.PATCH_MIGRATIONS)
        self.assertEqual(ck.PATCH_MIGRATIONS[GCD_MIG]["ops"], ("add",))
        self.assertEqual(ck.GOVERNED_PATCH_STAGE[GCD_MIG], "/stages/growth_comparability/")
        self.assertEqual(ck.GCD_STATUSES, g.STATUSES)
        self.assertEqual(ck.GCD_SECONDARY, g.SECONDARY_CHECKS)
        self.assertEqual(ck.GCD_LATER_LIMIT, g.LATER_LIST_LIMIT)
        self.assertFalse(hasattr(ck, "GCD_ALT_LIMIT"))                          # no limit beyond the spec

    def test_same_day_alternates_has_no_limit(self):
        alts = [{"accn": f"0000000001-24-{i:06d}", "form": "10-K/A"} for i in range(250)]
        b = _blocks()["UNCHANGED"]; b["evidence"]["start"]["same_day_alternates"] = alts
        self.assertEqual(ck.hgd_schema_problems(b, ck.GCD_BLOCK), [])
        rx = ck.PATCH_MIGRATIONS[GCD_MIG]["ticker"]
        self.assertTrue(rx.fullmatch(ck.GCD_PREFIX + "/evidence/start/same_day_alternates[249]/accn"))
        self.assertFalse(rx.fullmatch(ck.GCD_PREFIX + "/evidence/start/same_day_alternates[01]/accn"))
        self.assertFalse(rx.fullmatch(ck.GCD_PREFIX + "/evidence/later[20]/accn"))       # later keeps its spec limit 20

    def test_nullable_containers_only_for_gcd(self):
        gcd = ck.PATCH_MIGRATIONS[GCD_MIG]["containers"]
        later = ck.GCD_PREFIX + "/evidence/later"
        alts = ck.GCD_PREFIX + "/evidence/start/same_day_alternates"
        sec = ck.GCD_PREFIX + "/secondary_reasons"
        for path in (later, alts):
            self.assertIsNone(ck._patch_value_problem(None, path, gcd, "ticker"), path)     # null = not evaluated
            self.assertIsNone(ck._patch_value_problem([], path, gcd, "ticker"), path)       # [] = evaluated, empty
            self.assertIsNotNone(ck._patch_value_problem({}, path, gcd, "ticker"), path)
            self.assertIsNotNone(ck._patch_value_problem([1], path, gcd, "ticker"), path)
        self.assertIsNone(ck._patch_value_problem([], sec, gcd, "ticker"))
        self.assertIsNotNone(ck._patch_value_problem(None, sec, gcd, "ticker"))             # not nullable in the schema
        for mig, grammar in ck.PATCH_MIGRATIONS.items():                                    # no other migration declares it
            if mig != GCD_MIG:
                self.assertNotIn("nullable", grammar.get("containers") or {}, mig)
        hgd = ck.PATCH_MIGRATIONS["B2_HGD_V1_HISTORY_GAP"]["containers"]
        self.assertIsNotNone(ck._patch_value_problem(None, ck.HGD_PREFIX + "/evidence/alternative_tags", hgd, "ticker"))

    def test_null_and_empty_list_are_different_leaves(self):
        b = _blocks()
        p = gcd_pair({"AAPL": b["AMBIGUOUS_PERIOD"], "GE": gcd_run(base_rows()[:2])})          # later null vs later []
        E = gcd_entries(p)
        val = {(e["file"], e["path"]): e["new"] for e in E}
        self.assertIsNone(val[("AAPL.json", ck.GCD_PREFIX + "/evidence/later")])
        self.assertEqual(val[("GE.json", ck.GCD_PREFIX + "/evidence/later")], [])
        self.assertEqual(self._run(p, E)[0], 0)
        swapped = [dict(e, new=[]) if (e["file"], e["path"]) == ("AAPL.json", ck.GCD_PREFIX + "/evidence/later") else e for e in E]
        self.assertNotEqual(self._run(p, swapped)[0], 0)                                   # [] registered where null was produced

    def test_omitted_container_entry_fails(self):
        b = _blocks()
        p = gcd_pair({"AAPL": b["AMBIGUOUS_PERIOD"], "GE": gcd_run(base_rows()[:2])})          # later null and later []
        full = gcd_entries(p)
        E = [e for e in full if not e["path"].endswith("/evidence/later")]
        self.assertEqual(len(full) - len(E), 2)
        code, out = self._run(p, E)
        self.assertEqual(code, 1, out); self.assertEqual(verdict(out, "D2"), "FAIL", out)

    def test_production_blocks_pass_the_mini_schema(self):
        for name, b in _blocks().items():
            self.assertEqual(ck.hgd_schema_problems(b, ck.GCD_BLOCK), [], name)

    def test_exact_patch_passes(self):
        p = gcd_pair(); E = gcd_entries(p)
        self.assertTrue(any(e["file"] == "GE.json" for e in E))
        self.assertTrue(any(e["file"] == "summary.json" for e in E))
        self.assertTrue(all(e["op"] == "add" for e in E))
        code, out = self._run(p, E)
        self.assertEqual(code, 0, out)
        for c in ("D2", "D9", "P0"): self.assertEqual(verdict(out, c), "PASS", out)

    def test_all_statuses_pass(self):
        b = _blocks()
        p = gcd_pair({"AAPL": b["AMBIGUOUS_PERIOD"], "GE": b["ERROR"], "LLY": b["CHANGED"]})
        code, out = self._run(p, gcd_entries(p))
        self.assertEqual(code, 0, out)

    def test_omitted_entry_fails(self):
        p = gcd_pair(); E = [e for e in gcd_entries(p) if not e["path"].endswith("/primary_status")]
        code, out = self._run(p, E)
        self.assertEqual(code, 1, out); self.assertEqual(verdict(out, "D2"), "FAIL", out)

    def test_paths_outside_the_grammar_are_rejected(self):
        p = gcd_pair()
        for path in ("/stages/growth_comparability/revenue_cagr_3y/evidence/val",
                     "/stages/growth_comparability/revenue_cagr_3y/evidence/later[20]/accn",
                     "/stages/growth_comparability/revenue_yoy/primary_status",
                     "/stages/growth/growth/components/revenue_cagr_3y/value"):
            E = gcd_entries(p) + [{"file": "AAPL.json", "path": path, "op": "add", "base": ABS, "new": 1}]
            code, out = self._run(p, E)
            self.assertNotEqual(code, 0, path)

    def test_replace_or_remove_is_rejected(self):
        p = gcd_pair(); E = gcd_entries(p)
        E[0] = dict(E[0], op="replace", base=0)
        code, out = self._run(p, E)
        self.assertNotEqual(code, 0, out)


if __name__ == "__main__":
    unittest.main()
