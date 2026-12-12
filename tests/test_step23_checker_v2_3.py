"""STEP 23 Checker v2.3: synthetic adversarial tests (stdlib unittest; synthetic fixtures only).

The checker is loaded from scripts/ by file path (like the verify_sec_snapshot tests). No production module
is imported; the production registry is only read as text by the M1 / mapping-sync checks.
"""
import contextlib, copy, hashlib, importlib.util, io, json, os, sys, tempfile, unittest, zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("step23_checker_v2_3", REPO / "scripts" / "step23_checker_v2_3.py")
ck = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = ck
_spec.loader.exec_module(ck)

DATE, CUT = "2026-11-03", "2026-11-02"
SHA_N, SHA_B = "a" * 40, "b" * 40
W = ["operating_income", "cfo", "capex"]
SECRET = {"cfo": 5_123_000_000, "capex": -1_234_000_000, "operating_income": 7_777_000_000}
RUN_N, RUN_B = "222", "111"
PROFILE = {
    "profile_version": 1, "name": "SYNTH",
    "applies_to": {"evaluation_date": DATE,
                   "base": {"github_run_id": RUN_B, "github_sha": SHA_B, "governance_policy_version": ck.POLICY_V1},
                   "new": {"github_run_id": RUN_N, "github_sha": SHA_N, "governance_policy_version": ck.POLICY_V2}},
    "gate": {"GE": {"withheld": W, "scoped": ["total_debt"], "not_yet_available": [], "no_record": []}},
    "relabelled": {"GE": {"derived": ["fcf", "fcf_margin", "cfo_yoy", "capex_yoy", "operating_margin", "operating_income_yoy"],
                          "growth": ["fcf_yoy", "operating_income_yoy"], "data_sufficiency": ["fcf_yoy", "operating_income_yoy"]}},
    "materialization": {"GE": {"derived": {"cfo_yoy": [False, None], "fcf": [True, "MISSING"]}}},
    "derived_totals": {"cfo_yoy": [2, 3], "operating_income_yoy": [1, 2]},
    "derived_status_new": {"cfo_yoy": {"OK": 2, "WITHHELD": 1}},
    "non_governance_gaps": {"LLY": {"derived": {"operating_income_yoy": "ABSENT"},
                                    "data_sufficiency": {"operating_income_yoy": "MISSING/CONCEPT_NOT_FOUND"}}},
    "diff_classes": {"GE": ["RUN_METADATA", "GOVERNANCE_MARKER"], "AAPL": ["RUN_METADATA", "FRAME_METADATA_ONLY"], "*": ["RUN_METADATA"]},
    "raw_changed": ["AAPL"],
    "post_cutoff_cases": [{"ticker": "AAPL", "accession": "0000000001-26-000099", "form": "10-K", "metric": "revenue"}],
}


def metric(name, value, accn="0000000001-26-000010", frame=None, **kw):
    m = {"metric": name, "status": "OK", "namespace": "us-gaap", "concept": name.title(), "unit": "USD", "value": value,
         "period_start": "2025-01-01", "period_end": "2025-12-31", "filing_date": "2026-02-01", "form": "10-K",
         "fy": 2025, "fp": "FY", "accession": accn, "frame": frame}
    m.update(kw); return m


def total_debt_composite(status="OK"):
    """Production shape (sec_normalizer.calculate_total_debt): parent without SEC identity, exactly two components."""
    return {"metric": "total_debt", "status": status, "value": 20_000 if status == "OK" else None, "unit": "USD",
            "components": {"current_debt": metric("current_debt", 5_000), "noncurrent_debt": metric("noncurrent_debt", 15_000)}}


def v1_marker(inputs, orig="MISSING"):
    return {"status": "WITHHELD", "value": None, "withheld_inputs": inputs, "original_status": orig, "reason": "dep"}


def v2_marker(inputs, mat, orig, stage="derived", name=None):
    if stage == "data_sufficiency":
        return {"metric": name, "calculation_status": "WITHHELD", "reason_code": "GOVERNANCE_WITHHELD", "withheld_inputs": inputs,
                "materialized": mat, "original_status": orig, "set_by": "DEC055_GATE", "detail": "dep"}
    return {"status": "WITHHELD", "value": None, "reason_code": "GOVERNANCE_WITHHELD", "withheld_inputs": inputs,
            "materialized": mat, "original_status": orig, "set_by": "DEC055_GATE", "reason": "dep"}


def ok(v=0.1): return {"status": "OK", "value": v}


def ticker(t, policy, frame="CY2025"):
    v2 = policy == "V2"
    metrics = {"revenue": metric("revenue", 100_000 + len(t), frame=frame if t == "AAPL" else None),
               "cash": metric("cash", 50_000), "total_debt": total_debt_composite(),
               "cfo": metric("cfo", 30_000), "capex": metric("capex", -5_000), "operating_income": metric("operating_income", 40_000)}
    gate = {"status": "OK", "withheld": [], "scoped": [], "not_yet_available": [], "no_record": ["cfo"],
            "unmasked_originals": {}, "relabelled": {"derived": [], "growth": [], "data_sufficiency": []}}
    derived = {"fcf": ok(), "fcf_margin": ok(), "cfo_yoy": ok(), "capex_yoy": ok(), "operating_margin": ok(),
               "operating_income_yoy": ok(), "net_debt": ok(), "debt_to_cash": ok()}
    comps = {"fcf_yoy": ok(), "operating_income_yoy": ok()}
    suff = {"fcf_yoy": {"metric": "fcf_yoy", "calculation_status": "OK"}, "operating_income_yoy": {"metric": "operating_income_yoy", "calculation_status": "OK"}}
    agg = {"status": "OK"}
    if t == "LLY":
        derived.pop("operating_income_yoy")
        comps["operating_income_yoy"] = {"status": "MISSING", "value": None}
        suff["operating_income_yoy"] = {"metric": "operating_income_yoy", "calculation_status": "MISSING", "reason_code": "CONCEPT_NOT_FOUND"}
    if t == "GE":
        uo = {m: metric(m, SECRET[m]) for m in W}
        for m in W: metrics[m] = {"metric": m, "status": "WITHHELD", "value": None}
        metrics["total_debt"]["eligibility"] = {"governance_status": "ELIGIBLE", "use_scope": "CONSOLIDATED_REPORTED"}
        gate = {"status": "OK", "withheld": list(W), "scoped": ["total_debt"], "not_yet_available": [], "no_record": [],
                "unmasked_originals": uo}
        derived["net_debt"] = {"status": "MISSING", "value": None}
        derived["debt_to_cash"] = {"status": "MISSING", "value": None}
        for n in ("cfo_yoy", "capex_yoy", "operating_income_yoy"): derived.pop(n)
        if v2:
            derived.update(fcf=v2_marker(["cfo", "capex"], True, "MISSING"), fcf_margin=v2_marker(["cfo", "capex"], True, "MISSING"),
                           operating_margin=v2_marker(["operating_income"], True, "MISSING"),
                           cfo_yoy=v2_marker(["cfo"], False, None), capex_yoy=v2_marker(["capex"], False, None),
                           operating_income_yoy=v2_marker(["operating_income"], False, None))
            comps = {"fcf_yoy": v2_marker(["cfo", "capex"], True, "MISSING"), "operating_income_yoy": v2_marker(["operating_income"], True, "MISSING")}
            suff = {"fcf_yoy": v2_marker(["cfo", "capex"], True, "MISSING", "data_sufficiency", "fcf_yoy"),
                    "operating_income_yoy": v2_marker(["operating_income"], True, "MISSING", "data_sufficiency", "operating_income_yoy")}
            gate["relabelled"] = copy.deepcopy(PROFILE["relabelled"]["GE"])
        else:
            derived.update(fcf=v1_marker(["cfo", "capex"]), fcf_margin=v1_marker(["cfo", "capex"]), operating_margin=v1_marker(["operating_income"]))
            comps = {"fcf_yoy": v1_marker(["cfo", "capex"]), "operating_income_yoy": v1_marker(["operating_income"])}
            suff = {n: {"metric": n, "calculation_status": "WITHHELD", "reason_code": "GOVERNANCE_WITHHELD", "detail": "d"} for n in comps}
            gate["relabelled"] = {"derived": ["fcf", "fcf_margin", "operating_margin"], "growth": ["fcf_yoy", "operating_income_yoy"],
                                  "data_sufficiency": ["fcf_yoy", "operating_income_yoy"]}
        agg = {"status": "OK", "withheld_components": ["fcf_yoy", "operating_income_yoy"]}
    return {"schema_version": "orchestrator_v0.2", "ticker": t, "evaluation_date": DATE, "sec_filed_cutoff_date": CUT,
            "stages": {"pit_gating": {"status": "OK", "sec_filed_cutoff_date": CUT},
                       "normalization": {"normalized": {"metrics": metrics, "normalized_at": f"2026-11-03T1{policy[-1]}:00:00Z"}},
                       "eligibility_gate": gate,
                       "derived_metrics": {"status": "OK", "derived": {"derived_metrics": derived}},
                       "growth": {"status": "OK", "growth": {"components": comps, "growth": agg}},
                       "data_sufficiency": {"status": "OK", "sufficiency": suff}}}


def raw_file(t, policy):
    facts = [{"accn": "0000000001-26-000010", "filed": "2026-02-01", "form": "10-K", "val": 1, "end": "2025-12-31"}]
    if t == "AAPL" and policy == "V2":
        facts.append({"accn": "0000000001-26-000099", "filed": "2026-11-03", "form": "10-K", "val": 2, "end": "2026-09-30"})
    return json.dumps({"cik": 1, "facts": {"us-gaap": {"Revenue": {"units": {"USD": facts}}}}}).encode()


def canon(o): return json.dumps(o, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


class Pair:
    """Builds BASE (V1) and NEW (V2) runs as {name: bytes}; tests mutate the dicts, then finish()."""

    def __init__(self):
        self.tickers = ["AAPL", "GE", "LLY"]
        self.res = {"NEW": {t: ticker(t, "V2", frame=None) for t in self.tickers}, "BASE": {t: ticker(t, "V1") for t in self.tickers}}
        self.raw = {lab: {f"{t}_companyfacts.json": raw_file(t, "V2" if lab == "NEW" else "V1") for t in self.tickers} for lab in ("NEW", "BASE")}
        self.cov_mut = {"NEW": None, "BASE": None}
        self.summary_mut = {"NEW": None, "BASE": None}
        self.md_extra = {"NEW": "", "BASE": ""}
        self.policy = {"NEW": ck.POLICY_V2, "BASE": ck.POLICY_V1}
        self.manifest_mut = {"NEW": None, "BASE": None}

    def files(self, lab):
        res, raw = self.res[lab], self.raw[lab]
        entries = [{"path": p, "ticker": p.split("_")[0], "cik": "0000000001", "source": "FETCHED", "size_bytes": len(b),
                    "sha256": hashlib.sha256(b).hexdigest()} for p, b in sorted(raw.items())]
        records_entries = [dict(e) for e in entries]
        if self.manifest_mut[lab]: self.manifest_mut[lab](entries)
        man = {"manifest_version": "SEC_SNAPSHOT_MANIFEST_V1", "status": "OK", "file_count": len(entries), "files": entries,
               "inputs_without_stored_file": []}
        mb = canon(man)
        content = hashlib.sha256(canon([{k: e.get(k) for k in ("path", "size_bytes", "sha256")} for e in entries if isinstance(e, dict)])).hexdigest()
        msha = hashlib.sha256(mb).hexdigest()
        sha = SHA_N if lab == "NEW" else SHA_B
        records = [{"ticker": t, "cik": "0000000001", "status": "OK", "company_type": "NON_FINANCIAL", "raw_source": "FETCHED",
                    "raw_input": {"path": f"{t}_companyfacts.json", "sha256": records_entries[i]["sha256"], "size_bytes": records_entries[i]["size_bytes"],
                                  "fetched_at_utc": lab, "loaded_at_utc": lab}} for i, t in enumerate(self.tickers)]
        summary = {"schema_version": "fundamentals_batch.v2", "evaluation_date": DATE, "generated_at_utc": lab, "records": records,
                   "operational_review": {"status": "PASS", "reasons": []},
                   "reproducibility": {"sec_filed_cutoff_date": CUT, "sec_cutoff_consistency": {"status": "MATCH", "mismatched_tickers": []},
                                       "governance_policy_version": self.policy[lab],
                                       "provenance": {"github_run_id": RUN_N if lab == "NEW" else RUN_B, "github_sha": sha, "checkout_head_sha": sha, "github_workflow_sha": sha, "commit_sha_consistency": "MATCH"},
                                       "sec_snapshot": {"status": "OK", "manifest_sha256": msha, "snapshot_content_sha256": content,
                                                        "self_verification": {"verification_status": "OK", "manifest_file_status": "WRITTEN_AND_REREAD",
                                                                              "expected_manifest_sha256": msha, "actual_manifest_sha256": msha,
                                                                              "expected_snapshot_content_sha256": content, "actual_snapshot_content_sha256": content,
                                                                              "missing_files": [], "mismatched_files": [], "validation_errors": []}}}}
        if self.summary_mut[lab]: self.summary_mut[lab](summary)

        class R: pass
        r = R(); r.summary = summary; r.results = res
        cov = {"evaluation_date": DATE, "normalized_metrics": {}}
        for m in ("revenue", "cash", "cfo"):
            r1n, r1d, r2n, r2d, s = ck.recompute_normalized(r, m)
            cov["normalized_metrics"][m] = {"r1_data_acquisition_rate": {"numerator": r1n, "denominator": r1d},
                                            "r2_runtime_non_withheld_ok_rate": {"numerator": r2n, "denominator": r2d, "calculation_status": s}}
        cov.update(ck.recompute_stage_coverage(r))
        if self.cov_mut[lab]: self.cov_mut[lab](cov)
        out = {f"{t}.json": json.dumps(v).encode() for t, v in res.items()}
        out.update({"summary.json": json.dumps(summary).encode(), "coverage.json": json.dumps(cov).encode(),
                    "summary.md": b"# summary\n", "coverage.md": ("# coverage\n" + self.md_extra[lab]).encode(),
                    "sec_snapshot_manifest.json": mb})
        return out


def write_dir(d, files):
    os.makedirs(d, exist_ok=True)
    for n, b in files.items():
        with open(os.path.join(d, n), "wb") as fh: fh.write(b)


def run_pair(p: Pair, profile=PROFILE, zip_new_members=None, extra=(), shas=True):
    with tempfile.TemporaryDirectory() as tmp:
        dirs = {}
        for lab in ("NEW", "BASE"):
            write_dir(os.path.join(tmp, lab), p.files(lab)); write_dir(os.path.join(tmp, lab + "_raw"), p.raw[lab])
        new_arg = os.path.join(tmp, "NEW")
        if zip_new_members is not None:
            new_arg = os.path.join(tmp, "new.zip")
            with zipfile.ZipFile(new_arg, "w") as z:
                for n, b in zip_new_members(p.files("NEW")): z.writestr(n, b)
        prof = "none"
        if profile is not None:
            prof = os.path.join(tmp, "profile.json")
            with open(prof, "w") as fh: json.dump(profile, fh)
        args = ["--new", new_arg, "--new-raw", os.path.join(tmp, "NEW_raw"), "--base", os.path.join(tmp, "BASE"),
                "--base-raw", os.path.join(tmp, "BASE_raw"), "--expect-date", DATE,
                *(["--new-sha", SHA_N, "--base-sha", SHA_B] if shas else []), "--profile", prof, *extra]
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf): code = ck.main(args)
        return code, buf.getvalue()


VERDICT_RE = __import__("re").compile(r"^\[(PASS|FAIL|REVIEW|INFO)\s*\]\s+(\S+)\s+(\S+)")
def verdict(out, check_id, layer=None):
    for line in out.splitlines():
        m = VERDICT_RE.match(line)
        if m and m.group(3) == check_id and (layer is None or m.group(2) == layer):
            return m.group(1)
    return None


class Baseline(unittest.TestCase):
    def test_clean_pair_passes(self):
        code, out = run_pair(Pair())
        self.assertEqual(code, 0, out)
        self.assertIn("OVERALL PASS", out)
        for s in map(str, SECRET.values()): self.assertNotIn(s, out)

    def test_zip_input_equivalent(self):
        code, out = run_pair(Pair(), zip_new_members=lambda f: sorted(f.items()))
        self.assertEqual(code, 0, out)


class Frame(unittest.TestCase):
    def _frame(self, fn):
        p = Pair(); fn(p.res["NEW"]["AAPL"]["stages"]["normalization"]["normalized"]["metrics"]["revenue"]); return run_pair(p)

    def test01_frame_to_null_is_metadata_only(self):
        code, out = self._frame(lambda m: m.update(frame=None))
        self.assertEqual(code, 0, out)
        self.assertIn("FRAME_METADATA_ONLY", out); self.assertEqual(verdict(out, "D2"), "PASS")

    def test02_frame_field_removed_is_metadata_only(self):
        code, out = self._frame(lambda m: m.pop("frame"))
        self.assertEqual(code, 0, out); self.assertIn("(field removed)", out)

    def test03_frame_and_value(self):
        code, out = self._frame(lambda m: m.update(frame=None, value=m["value"] + 1))
        self.assertEqual(code, 1); self.assertEqual(verdict(out, "D2"), "FAIL"); self.assertEqual(verdict(out, "D3"), "FAIL")

    def test04_frame_and_accession(self):
        code, out = self._frame(lambda m: m.update(frame=None, accession="0000000001-26-000011"))
        self.assertEqual(code, 1); self.assertEqual(verdict(out, "D3"), "FAIL")

    def test05_frame_and_period_end(self):
        code, out = self._frame(lambda m: m.update(frame=None, period_end="2025-12-30"))
        self.assertEqual(code, 1); self.assertEqual(verdict(out, "D3"), "FAIL")

    def test05b_frame_kept_in_comparison_for_unmasked_originals(self):
        p = Pair(); p.res["NEW"]["GE"]["stages"]["eligibility_gate"]["unmasked_originals"]["cfo"]["value"] += 1
        code, out = run_pair(p)
        self.assertEqual(verdict(out, "D2"), "FAIL")
        for s in map(str, SECRET.values()): self.assertNotIn(s, out)


class RunMeta(unittest.TestCase):
    def test06_normalized_at_only_is_not_data(self):
        p = Pair(); p.res["NEW"]["LLY"]["stages"]["normalization"]["normalized"]["normalized_at"] = "2099-01-01T00:00:00Z"
        code, out = run_pair(p)
        self.assertEqual(code, 0, out); self.assertEqual(verdict(out, "D2"), "PASS")

    def test06b_other_value_change_is_data(self):
        p = Pair(); p.res["NEW"]["LLY"]["stages"]["derived_metrics"]["derived"]["derived_metrics"]["fcf"]["value"] = 0.2
        code, out = run_pair(p); self.assertEqual(verdict(out, "D2"), "FAIL")


class Materialization(unittest.TestCase):
    def _ge(self, p, stage="derived"):
        r = p.res["NEW"]["GE"]["stages"]
        return {"derived": r["derived_metrics"]["derived"]["derived_metrics"], "growth": r["growth"]["growth"]["components"],
                "data_sufficiency": r["data_sufficiency"]["sufficiency"]}[stage]

    def test07_not_materialized_but_original_status(self):
        p = Pair(); self._ge(p)["cfo_yoy"]["original_status"] = "MISSING"
        code, out = run_pair(p); self.assertEqual(code, 1); self.assertEqual(verdict(out, "B2-B4"), "FAIL")

    def test07c_marker_rule_without_base(self):
        mp = ck.Checker._marker_problems
        self.assertEqual(mp("derived", "cfo_yoy", v2_marker(["cfo"], False, None), ["cfo"]), [])
        self.assertTrue(mp("derived", "cfo_yoy", v2_marker(["cfo"], False, "MISSING"), ["cfo"]))
        self.assertTrue(mp("derived", "fcf", v2_marker(["cfo", "capex"], True, None), ["cfo", "capex"]))
        m = v2_marker(["cfo"], True, "MISSING"); del m["original_status"]
        self.assertTrue(mp("growth", "fcf_yoy", m, ["cfo"]))
        self.assertTrue(mp("derived", "cfo_yoy", dict(v2_marker(["cfo"], False, None), materialized="false"), ["cfo"]))
        self.assertTrue(mp("derived", "cfo_yoy", dict(v2_marker(["cfo"], False, None), value=0), ["cfo"]))

    def test08_materialized_but_original_status_missing(self):
        p = Pair(); del self._ge(p)["fcf"]["original_status"]
        code, out = run_pair(p); self.assertEqual(verdict(out, "B2-B4"), "FAIL")

    def test08b_sufficiency_materialized_without_original(self):
        p = Pair(); self._ge(p, "data_sufficiency")["fcf_yoy"]["original_status"] = None
        code, out = run_pair(p); self.assertEqual(verdict(out, "B2-B4"), "FAIL")

    def test09_withheld_inputs_mismatch(self):
        p = Pair(); self._ge(p)["fcf"]["withheld_inputs"] = ["cfo"]
        code, out = run_pair(p); self.assertEqual(verdict(out, "B2-B4"), "FAIL")

    def test09b_withheld_inputs_order_must_follow_map(self):
        p = Pair(); self._ge(p, "growth")["fcf_yoy"]["withheld_inputs"] = ["capex", "cfo"]
        code, out = run_pair(p); self.assertEqual(verdict(out, "B2-B4"), "FAIL")

    def test09c_dependent_dropped(self):
        p = Pair(); del self._ge(p)["capex_yoy"]
        p.res["NEW"]["GE"]["stages"]["eligibility_gate"]["relabelled"]["derived"].remove("capex_yoy")
        code, out = run_pair(p); self.assertEqual(verdict(out, "B2-B4"), "FAIL")

    def test09d_materialized_flag_contradicts_base(self):
        p = Pair(); m = self._ge(p)["cfo_yoy"]; m["materialized"] = True; m["original_status"] = "OK"
        code, out = run_pair(p); self.assertEqual(verdict(out, "B2-B4"), "FAIL")

    def test10_lly_missing_relabelled_as_withheld(self):
        p = Pair()
        p.res["NEW"]["LLY"]["stages"]["data_sufficiency"]["sufficiency"]["operating_income_yoy"] = v2_marker(["operating_income"], True, "MISSING", "data_sufficiency", "operating_income_yoy")
        code, out = run_pair(p)
        self.assertEqual(code, 1); self.assertEqual(verdict(out, "B5"), "FAIL"); self.assertEqual(verdict(out, "B6"), "FAIL")

    def test10b_lly_absent_derived_materialized(self):
        p = Pair()
        p.res["NEW"]["LLY"]["stages"]["derived_metrics"]["derived"]["derived_metrics"]["operating_income_yoy"] = v2_marker(["operating_income"], False, None)
        code, out = run_pair(p); self.assertEqual(verdict(out, "B5"), "FAIL")

    def test10c_net_debt_governance_contamination(self):
        p = Pair(); self._ge(p)["net_debt"] = v2_marker(["total_debt"], True, "MISSING")
        code, out = run_pair(p); self.assertEqual(code, 1)
        self.assertIn("FAIL", verdict(out, "B2-B4") + verdict(out, "B7"))


class Coverage(unittest.TestCase):
    def test11_coverage_count_tampered(self):
        p = Pair(); p.cov_mut["NEW"] = lambda c: c["derived_metrics"]["cfo_yoy"]["by_status"].update(OK=99)
        code, out = run_pair(p); self.assertEqual(verdict(out, "C1", "NEW"), "FAIL")

    def test11b_sufficiency_reason_tampered(self):
        p = Pair()
        def mut(c):
            b = c["data_sufficiency"]["operating_income_yoy"]["by_reason_code"]
            b["INSUFFICIENT_HISTORY"] = b.pop("CONCEPT_NOT_FOUND")
        p.cov_mut["NEW"] = mut
        code, out = run_pair(p); self.assertEqual(verdict(out, "C1", "NEW"), "FAIL")

    def test11c_profile_totals_mismatch(self):
        prof = copy.deepcopy(PROFILE); prof["derived_totals"]["cfo_yoy"] = [2, 4]
        code, out = run_pair(Pair(), profile=prof); self.assertEqual(verdict(out, "C4"), "FAIL")


class PIT(unittest.TestCase):
    def test12_post_cutoff_filing_in_results(self):
        p = Pair(); p.res["NEW"]["AAPL"]["stages"]["normalization"]["normalized"]["metrics"]["revenue"].update(
            accession="0000000001-26-000099", filing_date="2026-11-03")
        code, out = run_pair(p)
        self.assertEqual(code, 1)
        for cid in ("E1", "E2", "E3"): self.assertEqual(verdict(out, cid), "FAIL", cid)

    def test12b_case_not_exercised_without_post_cutoff_raw(self):
        p = Pair(); p.raw["NEW"]["AAPL_companyfacts.json"] = raw_file("AAPL", "V1")
        code, out = run_pair(p); self.assertEqual(verdict(out, "E3"), "FAIL")

    def test12c_wrong_cutoff(self):
        p = Pair(); p.res["NEW"]["LLY"]["sec_filed_cutoff_date"] = DATE
        code, out = run_pair(p); self.assertEqual(verdict(out, "A1", "NEW"), "FAIL")


class Inputs(unittest.TestCase):
    def _zip(self, members):
        code, out = run_pair(Pair(), zip_new_members=members); return code, out

    def test13_path_traversal(self):
        code, out = self._zip(lambda f: list(f.items()) + [("../evil.json", b"{}")])
        self.assertEqual(code, 3); self.assertIn("unsafe member", out)

    def test13b_duplicate_member(self):
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            code, out = self._zip(lambda f: list(f.items()) + [("GE.json", b"{}")])
        self.assertEqual(code, 3); self.assertIn("duplicate", out)

    def test13c_absolute_backslash_drive(self):
        for bad in ("/abs.json", "a\\b.json", "C:x.json"):
            code, out = self._zip(lambda f, bad=bad: list(f.items()) + [(bad, b"{}")])
            self.assertEqual(code, 3, bad)

    def test13d_symlink_member(self):
        def members(f):
            return list(f.items())
        with tempfile.TemporaryDirectory() as tmp:
            zp = os.path.join(tmp, "s.zip")
            with zipfile.ZipFile(zp, "w") as z:
                for n, b in Pair().files("NEW").items(): z.writestr(n, b)
                zi = zipfile.ZipInfo("link.json"); zi.external_attr = (0o120777 << 16); z.writestr(zi, "GE.json")
            with self.assertRaises(ck.InputError): ck.Archive(zp, "summary.json")

    def test13e_corrupt_zip(self):
        with tempfile.TemporaryDirectory() as tmp:
            zp = os.path.join(tmp, "c.zip")
            with zipfile.ZipFile(zp, "w", compression=zipfile.ZIP_STORED) as z: z.writestr("summary.json", b"{" * 200)
            data = bytearray(open(zp, "rb").read()); i = data.find(b"{{{{"); data[i:i + 4] = b"XXXX"
            open(zp, "wb").write(bytes(data))
            with self.assertRaises(ck.InputError): ck.Archive(zp, "summary.json")
            open(zp, "wb").write(b"not a zip")
            with self.assertRaises(ck.InputError): ck.Archive(zp, "summary.json")

    def test13f_symlink_in_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_dir(tmp, Pair().files("NEW")); os.symlink("/etc/passwd", os.path.join(tmp, "x.json"))
            with self.assertRaises(ck.InputError): ck.Archive(tmp, "summary.json")


class Leak(unittest.TestCase):
    def test14_withheld_original_in_coverage_md(self):
        p = Pair(); p.md_extra["NEW"] = f"| cfo | {SECRET['cfo']:,} |\n"
        code, out = run_pair(p)
        self.assertEqual(code, 1); self.assertEqual(verdict(out, "F1", "NEW"), "FAIL")
        self.assertNotIn(f"{SECRET['cfo']:,}", out); self.assertNotIn(str(SECRET["cfo"]), out)

    def test14b_withheld_original_in_summary_json(self):
        p = Pair(); p.summary_mut["NEW"] = lambda s: s.update(debug=SECRET["capex"])
        code, out = run_pair(p); self.assertEqual(verdict(out, "F1", "NEW"), "FAIL")

    def test14c_json_report_has_no_secret(self):
        with tempfile.TemporaryDirectory() as tmp:
            jp = os.path.join(tmp, "r.json"); code, out = run_pair(Pair(), extra=("--json-out", jp))
            blob = open(jp).read()
            for s in map(str, SECRET.values()): self.assertNotIn(s, blob)


class Integrity(unittest.TestCase):
    def test_short_sha_is_review(self):
        with tempfile.TemporaryDirectory():
            p = Pair(); code, out = run_pair(p, extra=("--new-sha", SHA_N[:7]))
            self.assertEqual(verdict(out, "A4", "NEW"), "REVIEW"); self.assertEqual(code, 2)

    def test_wrong_sha_fails(self):
        code, out = run_pair(Pair(), extra=("--new-sha", "c" * 40)); self.assertEqual(verdict(out, "A4", "NEW"), "FAIL")

    def test_raw_tamper_fails(self):
        p = Pair(); files = p.files("NEW")
        p.raw["NEW"]["LLY_companyfacts.json"] += b" "
        orig = p.files
        p.files = lambda lab: files if lab == "NEW" else orig(lab)
        code, out = run_pair(p); self.assertEqual(verdict(out, "A7", "NEW"), "FAIL")

    def test_policy_version_wrong(self):
        p = Pair(); p.summary_mut["NEW"] = lambda s: s["reproducibility"].update(governance_policy_version=ck.POLICY_V1)
        code, out = run_pair(p)
        self.assertEqual(code, 1)
        self.assertEqual(verdict(out, "P0"), "FAIL")               # policy is bound to the run by the profile
        self.assertEqual(verdict(out, "B2-B4", "NEW"), "FAIL")     # V2-shaped output fails the V1 rule it claims

    def test_operational_fail(self):
        p = Pair(); p.summary_mut["NEW"] = lambda s: s["operational_review"].update(status="FAIL")
        code, out = run_pair(p); self.assertEqual(verdict(out, "A3", "NEW"), "FAIL")


def ge(p, lab="NEW", stage="derived"):
    r = p.res[lab]["GE"]["stages"]
    return {"derived": r["derived_metrics"]["derived"]["derived_metrics"], "growth": r["growth"]["growth"]["components"],
            "data_sufficiency": r["data_sufficiency"]["sufficiency"]}[stage]


class ProfileBinding(unittest.TestCase):
    def _prof(self, fn):
        prof = copy.deepcopy(PROFILE); fn(prof); return prof

    def test_p0_wrong_run_id_fails(self):
        code, out = run_pair(Pair(), profile=self._prof(lambda p: p["applies_to"]["new"].update(github_run_id="999")))
        self.assertEqual(code, 1); self.assertEqual(verdict(out, "P0"), "FAIL")

    def test_p0_wrong_sha_fails(self):
        code, out = run_pair(Pair(), profile=self._prof(lambda p: p["applies_to"]["base"].update(github_sha="c" * 40)), shas=False)
        self.assertEqual(verdict(out, "P0"), "FAIL"); self.assertEqual(verdict(out, "A4", "BASE"), "FAIL")

    def test_p0_wrong_date_fails(self):
        code, out = run_pair(Pair(), profile=self._prof(lambda p: p["applies_to"].update(evaluation_date="2026-11-04")))
        self.assertEqual(verdict(out, "P0"), "FAIL")

    def test_p0_wrong_policy_fails(self):
        code, out = run_pair(Pair(), profile=self._prof(lambda p: p["applies_to"]["base"].update(governance_policy_version=ck.POLICY_V2)))
        self.assertEqual(verdict(out, "P0"), "FAIL")

    def test_p0_cli_sha_contradicts_profile(self):
        code, out = run_pair(Pair(), extra=("--new-sha", "d" * 40))
        self.assertEqual(verdict(out, "P0"), "FAIL")

    def test_profile_sha_used_when_cli_sha_absent(self):
        code, out = run_pair(Pair(), shas=False)
        self.assertEqual(code, 0, out); self.assertEqual(verdict(out, "A4", "NEW"), "PASS")

    def test_invalid_profile_is_input_error(self):
        for bad in (lambda p: p["applies_to"]["new"].update(github_sha="abc1234"), lambda p: p.pop("applies_to"),
                    lambda p: p.update(profile_version=2), lambda p: p["applies_to"]["new"].update(governance_policy_version="X")):
            code, out = run_pair(Pair(), profile=self._prof(bad))
            self.assertEqual(code, 3, out)

    def test_profile_is_required(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            ck.main(["--new", "x", "--base", "y", "--expect-date", DATE])


class ProfileNone(unittest.TestCase):
    def test_none_clean_pair_passes_without_profile_checks(self):
        code, out = run_pair(Pair(), profile=None)
        self.assertEqual(code, 0, out)
        self.assertNotIn("] PROF ", out)
        for cid in ("B0", "B2-B4", "B5", "B7", "C1", "C3", "D2", "D3", "E1", "E2", "F1", "M1"):
            self.assertEqual(verdict(out, cid), "PASS", cid)

    def test_none_still_catches_governance_and_security(self):
        p = Pair(); ge(p)["cfo_yoy"]["original_status"] = "MISSING"
        p.res["NEW"]["LLY"]["stages"]["derived_metrics"]["derived"]["derived_metrics"]["fcf"] = v2_marker(["cfo"], True, "OK")
        p.md_extra["NEW"] = f"{SECRET['cfo']}\n"
        code, out = run_pair(p, profile=None)
        self.assertEqual(code, 1)
        for cid in ("B2-B4", "B5", "F1"): self.assertEqual(verdict(out, cid), "FAIL", cid)

    def test_none_without_sha_or_raw_is_not_pass(self):
        p = Pair()
        with tempfile.TemporaryDirectory() as tmp:
            for lab in ("NEW", "BASE"): write_dir(os.path.join(tmp, lab), p.files(lab))
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = ck.main(["--new", os.path.join(tmp, "NEW"), "--base", os.path.join(tmp, "BASE"), "--expect-date", DATE, "--profile", "none"])
        self.assertEqual(code, 2, buf.getvalue())


class MappingDrift(unittest.TestCase):
    def _registry(self, tmp, derived=None, growth=None, raw=None, composite_tail=None):
        d = os.path.join(tmp, "src", "fundamentals"); os.makedirs(d)
        # v2.10: the production registry also carries the F-7 composite constants (M3 reads them)
        tail = composite_tail if composite_tail is not None else (
            f"COMPOSITE_GOVERNED_METRICS = {dict(ck.COMPOSITE_COMPONENTS)!r}\nCOMPOSITE_WITHHELD_BASIS = {ck.COMPOSITE_WITHHELD_BASIS!r}\n")
        text = raw if raw is not None else (f"DERIVED_DEPENDENCIES = {derived if derived is not None else dict(ck.DERIVED_DEPS)!r}\n"
                                            f"GROWTH_DEPENDENCIES = {growth if growth is not None else dict(ck.GROWTH_DEPS)!r}\n" + tail)
        with open(os.path.join(d, "metric_eligibility_registry.py"), "w") as fh: fh.write(text)
        return tmp

    def test_m1_identical_maps_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, out = run_pair(Pair(), extra=("--repo-root", self._registry(tmp)))
        self.assertEqual(code, 0, out); self.assertEqual(verdict(out, "M1"), "PASS")

    def test_m1_stale_map_is_review_and_names_entry_and_file(self):
        derived = dict(ck.DERIVED_DEPS); derived["new_metric_yoy"] = ("cfo",)
        with tempfile.TemporaryDirectory() as tmp:
            code, out = run_pair(Pair(), extra=("--repo-root", self._registry(tmp, derived=derived)))
        self.assertEqual(code, 2, out); self.assertEqual(verdict(out, "M1"), "REVIEW")
        self.assertIn("new_metric_yoy", out); self.assertIn("metric_eligibility_registry.py", out)

    def test_m1_changed_inputs_is_review(self):
        growth = dict(ck.GROWTH_DEPS); growth["fcf_yoy"] = ("cfo",)
        with tempfile.TemporaryDirectory() as tmp:
            code, out = run_pair(Pair(), extra=("--repo-root", self._registry(tmp, growth=growth)))
        self.assertEqual(verdict(out, "M1"), "REVIEW"); self.assertIn("fcf_yoy", out)

    def test_m1_unverifiable_is_review(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, out = run_pair(Pair(), extra=("--repo-root", tmp))                       # file missing
            self.assertEqual(verdict(out, "M1"), "REVIEW")
        with tempfile.TemporaryDirectory() as tmp:
            reg = self._registry(tmp, raw="DERIVED_DEPENDENCIES = build()\nGROWTH_DEPENDENCIES = {}\n")
            code, out = run_pair(Pair(), extra=("--repo-root", reg))                       # not a literal
            self.assertEqual(verdict(out, "M1"), "REVIEW")

    def test_checker_maps_match_production_registry(self):
        """Repository guard: a production map change must update the checker in the same PR."""
        path = REPO / "src" / "fundamentals" / "metric_eligibility_registry.py"
        prod_d = ck.static_dict(str(path), "DERIVED_DEPENDENCIES"); prod_g = ck.static_dict(str(path), "GROWTH_DEPENDENCIES")
        self.assertEqual({k: tuple(v) for k, v in prod_d.items()}, ck.DERIVED_DEPS)
        self.assertEqual({k: tuple(v) for k, v in prod_g.items()}, ck.GROWTH_DEPS)


class SchemaSeparation(unittest.TestCase):
    def test_absent_vs_null_original_status(self):
        mp = ck.Checker._marker_problems
        m = v2_marker(["cfo"], False, None)
        self.assertEqual(mp("derived", "cfo_yoy", m, ["cfo"]), [])                       # null: allowed
        del m["original_status"]
        self.assertIn("original_status key absent", mp("derived", "cfo_yoy", m, ["cfo"]))  # absent: not allowed

    def test_new_v2_marker_missing_field_not_excused_by_base_v1(self):
        p = Pair(); del ge(p, "NEW", "data_sufficiency")["fcf_yoy"]["original_status"]
        self.assertNotIn("original_status", ge(p, "BASE", "data_sufficiency")["fcf_yoy"])
        code, out = run_pair(p)
        self.assertEqual(verdict(out, "B2-B4", "NEW"), "FAIL"); self.assertEqual(verdict(out, "B2-B4", "BASE"), "PASS")

    def test_base_v1_rule_rejects_unproduced_relabel(self):
        p = Pair(); p.res["BASE"]["GE"]["stages"]["eligibility_gate"]["relabelled"]["derived"].append("cfo_yoy")
        code, out = run_pair(p); self.assertEqual(verdict(out, "B2-B4", "BASE"), "FAIL")

    def test_base_v1_rule_rejects_v2_marker(self):
        p = Pair(); ge(p, "BASE")["fcf"]["set_by"] = "DEC055_GATE"
        code, out = run_pair(p); self.assertEqual(verdict(out, "B2-B4", "BASE"), "FAIL")

    def test_base_v1_withheld_inputs_checked(self):
        p = Pair(); ge(p, "BASE", "growth")["fcf_yoy"]["withheld_inputs"] = ["cfo"]
        code, out = run_pair(p); self.assertEqual(verdict(out, "B2-B4", "BASE"), "FAIL")

    def _v2_pair(self):
        p = Pair(); p.policy["BASE"] = ck.POLICY_V2
        p.res["BASE"] = {t: ticker(t, "V2") for t in p.tickers}
        p.res["BASE"]["AAPL"] = ticker("AAPL", "V2", frame=None)
        for t in p.tickers: p.res["BASE"][t]["stages"]["normalization"]["normalized"]["normalized_at"] = "2026-11-03T10:00:00Z"
        return p

    def test_v2_vs_v2_markers_carry_over(self):
        code, out = run_pair(self._v2_pair(), profile=None)
        self.assertEqual(verdict(out, "B2-B4", "NEW"), "PASS", out); self.assertEqual(verdict(out, "B2-B4", "BASE"), "PASS")

    def test_v2_vs_v2_flip_detected(self):
        p = self._v2_pair(); m = ge(p)["cfo_yoy"]; m["materialized"] = True; m["original_status"] = "OK"
        code, out = run_pair(p, profile=None); self.assertEqual(verdict(out, "B2-B4", "NEW"), "FAIL")

    def test_b4_absent_at_base_without_profile(self):
        """capex_yoy did not exist at BASE: NEW must say materialized=false even with no profile expectations."""
        p = Pair(); m = ge(p)["capex_yoy"]; m["materialized"] = True; m["original_status"] = "OK"
        code, out = run_pair(p, profile=None)
        self.assertEqual(verdict(out, "B2-B4", "NEW"), "FAIL"); self.assertIn("BASE implies False/None", out)

    def test_unknown_policy_is_review(self):
        p = Pair(); p.policy["NEW"] = "DEC055_GATE_V9_SOMETHING"
        code, out = run_pair(p, profile=None)
        self.assertEqual(verdict(out, "A2", "NEW"), "REVIEW"); self.assertEqual(verdict(out, "B2-B4", "NEW"), "REVIEW")



class RequiredStages(unittest.TestCase):
    STAGES = {"derived": "derived_metrics", "growth": "growth", "data_sufficiency": "data_sufficiency"}

    def test_each_stage_removed_fails_with_and_without_profile(self):
        for label, key in self.STAGES.items():
            for prof in (PROFILE, None):
                for ticker_ in ("GE", "LLY"):
                    with self.subTest(stage=key, profile=bool(prof), ticker=ticker_):
                        p = Pair(); del p.res["NEW"][ticker_]["stages"][key]
                        code, out = run_pair(p, profile=prof)
                        self.assertEqual(code, 1, out)
                        self.assertEqual(verdict(out, "S1", "NEW"), "FAIL")
                        self.assertIn(f"{ticker_}.{key}", out)
                        if ticker_ == "GE":
                            self.assertEqual(verdict(out, "B2-B4", "NEW"), "FAIL")
                            self.assertIn("stage output missing (required)", out)

    def test_stage_removed_in_base_v1_fails(self):
        p = Pair(); del p.res["BASE"]["GE"]["stages"]["growth"]
        code, out = run_pair(p, profile=None)
        self.assertEqual(verdict(out, "S1", "BASE"), "FAIL"); self.assertEqual(verdict(out, "B2-B4", "BASE"), "FAIL")

    def test_base_v1_missing_sufficiency_reported_by_rule(self):
        p = Pair(); del p.res["BASE"]["GE"]["stages"]["data_sufficiency"]
        code, out = run_pair(p, profile=None)
        line = [l for l in out.splitlines() if "] BASE B2-B4" in l][0]
        self.assertIn("FAIL", line); self.assertIn("data_sufficiency: stage output missing (required)", line)

    def test_stage_status_not_ok_or_container_missing_fails(self):
        p = Pair(); p.res["NEW"]["AAPL"]["stages"]["data_sufficiency"]["status"] = "ERROR"
        p.res["NEW"]["LLY"]["stages"]["growth"]["growth"].pop("growth")
        code, out = run_pair(p, profile=None)
        self.assertEqual(verdict(out, "S1", "NEW"), "FAIL")
        self.assertIn("AAPL.data_sufficiency", out); self.assertIn("LLY.growth", out)


class RawInputManifest(unittest.TestCase):
    def test_manifest_drops_a_ticker(self):
        p = Pair(); p.manifest_mut["NEW"] = lambda es: es.pop(0)
        code, out = run_pair(p, profile=None)
        self.assertEqual(verdict(out, "A8", "NEW"), "FAIL"); self.assertIn("missing from manifest", out)

    def test_summary_raw_input_removed_only(self):
        p = Pair(); p.summary_mut["NEW"] = lambda s: s["records"][1].pop("raw_input")
        code, out = run_pair(p, profile=None)
        self.assertEqual(verdict(out, "A8", "NEW"), "FAIL"); self.assertIn("OK without raw_input", out)

    def test_manifest_duplicate_ticker(self):
        def dup(es):
            e = dict(es[0]); e["path"] = "AAPL_copy.json"; es.append(e)
        p = Pair(); p.manifest_mut["NEW"] = dup
        code, out = run_pair(p, profile=None)
        self.assertEqual(verdict(out, "A8", "NEW"), "FAIL"); self.assertIn("duplicate ticker in manifest", out)

    def test_summary_manifest_ticker_mismatch(self):
        p = Pair(); p.manifest_mut["NEW"] = lambda es: es[2].update(ticker="ZZZ")
        code, out = run_pair(p, profile=None)
        self.assertEqual(verdict(out, "A8", "NEW"), "FAIL")
        self.assertIn("without a summary raw_input", out); self.assertIn("missing from manifest", out)

    def test_cik_or_source_mismatch(self):
        p = Pair(); p.manifest_mut["NEW"] = lambda es: es[0].update(source="CACHE")
        code, out = run_pair(p, profile=None); self.assertEqual(verdict(out, "A8", "NEW"), "FAIL")

    def test_raw_input_incomplete(self):
        for field, bad in (("sha256", None), ("size_bytes", "10"), ("path", None)):
            with self.subTest(field=field):
                p = Pair(); p.summary_mut["NEW"] = lambda s, f=field, b=bad: s["records"][0]["raw_input"].update({f: b})
                code, out = run_pair(p, profile=None)
                self.assertEqual(verdict(out, "A8", "NEW"), "FAIL"); self.assertIn("AAPL: raw_input incomplete", out)

    def _with_extra_records(self, p, recs):
        def add(s): s["records"].extend(copy.deepcopy(recs))
        p.summary_mut["NEW"] = add; p.summary_mut["BASE"] = add

    def test_allowed_exceptions_pass(self):
        """ERROR before the input was loaded and EXCLUDED records carry no raw_input and no manifest entry."""
        p = Pair()
        self._with_extra_records(p, [{"ticker": "ERRX", "cik": "0000000009", "status": "ERROR", "company_type": "NON_FINANCIAL", "error_type": "HTTPError"},
                                     {"ticker": "EXCL", "cik": "0000000008", "status": "EXCLUDED_COMPANY_TYPE"},
                                     {"ticker": "NOWL", "cik": "0000000007", "status": "EXCLUDED_NOT_IN_WATCHLIST"}])
        code, out = run_pair(p, profile=None)
        self.assertEqual(verdict(out, "A8", "NEW"), "PASS", out); self.assertEqual(code, 0, out)
        self.assertIn("ERROR without raw_input (allowed)=1", out)

    def test_error_after_load_must_be_in_manifest(self):
        p = Pair()
        self._with_extra_records(p, [{"ticker": "ERRL", "cik": "0000000009", "status": "ERROR", "company_type": "NON_FINANCIAL", "raw_source": "FETCHED",
                                      "raw_input": {"path": "ERRL_companyfacts.json", "sha256": "0" * 64, "size_bytes": 10}}])
        code, out = run_pair(p, profile=None)
        self.assertEqual(verdict(out, "A8", "NEW"), "FAIL"); self.assertIn("ERRL", out)

    def test_excluded_with_raw_input_fails(self):
        p = Pair()
        self._with_extra_records(p, [{"ticker": "EXCL", "cik": "0000000008", "status": "EXCLUDED_COMPANY_TYPE",
                                      "raw_input": {"path": "EXCL_companyfacts.json", "sha256": "0" * 64, "size_bytes": 1}}])
        code, out = run_pair(p, profile=None); self.assertEqual(verdict(out, "A8", "NEW"), "FAIL")


class LeakBoundaries(unittest.TestCase):
    VALUES = (999, 1000, -999, -1000, 0, 3.25, -0.5)

    def _pair(self, v):
        p = Pair()
        for lab in ("NEW", "BASE"):
            p.res[lab]["GE"]["stages"]["eligibility_gate"]["unmasked_originals"]["cfo"]["value"] = v
        return p

    def test_clean_pair_passes_for_every_boundary_value(self):
        for v in self.VALUES:
            with self.subTest(v=v):
                code, out = run_pair(self._pair(v), profile=None)
                self.assertEqual(verdict(out, "F1", "NEW"), "PASS", out)

    def test_value_context_leak_fails_for_every_magnitude(self):
        for v in self.VALUES:
            with self.subTest(v=v):
                p = self._pair(v)
                p.summary_mut["NEW"] = lambda s, v=v: [r.setdefault("metrics", {}).update(cfo={"value": v}) for r in s["records"] if r["ticker"] == "GE"]
                code, out = run_pair(p, profile=None)
                self.assertEqual(verdict(out, "F1", "NEW"), "FAIL", v)
                self.assertIn("/metrics/cfo/value", out)

    def test_dependent_name_counts_as_context(self):
        p = self._pair(3.25)
        p.summary_mut["NEW"] = lambda s: [r.setdefault("metrics", {}).update(fcf_yoy={"value": 3.25}) for r in s["records"] if r["ticker"] == "GE"]
        code, out = run_pair(p, profile=None); self.assertEqual(verdict(out, "F1", "NEW"), "FAIL")

    def test_same_small_number_in_another_ticker_record_is_not_a_leak_but_is_reviewed(self):
        p = self._pair(3.25)
        p.summary_mut["NEW"] = lambda s: [r.setdefault("metrics", {}).update(cfo={"value": 3.25}) for r in s["records"] if r["ticker"] == "LLY"]
        code, out = run_pair(p, profile=None); self.assertEqual(verdict(out, "F1", "NEW"), "REVIEW")

    def test_uncontexted_matches(self):
        expect = {999: "REVIEW", 1000: "FAIL", -999: "REVIEW", -1000: "FAIL", 0: "PASS", 3.25: "REVIEW", -0.5: "REVIEW"}
        for v, want in expect.items():
            with self.subTest(v=v):
                p = self._pair(v); p.cov_mut["NEW"] = lambda c, v=v: c.update(unrelated_count=v)
                code, out = run_pair(p, profile=None)
                self.assertEqual(verdict(out, "F1", "NEW"), want, out)

    def test_rounding_slack_only_from_1000(self):
        """|v| >= 1000 tolerates +-0.5 (rounded display); below 1000 the match is exact."""
        for v, tok, want in ((1000, 1000.4, "FAIL"), (-1000, -999.6, "FAIL"), (999, 999.4, "PASS"), (-999, -998.6, "PASS")):
            with self.subTest(v=v, tok=tok):
                p = self._pair(v); p.cov_mut["NEW"] = lambda c, tok=tok: c.update(unrelated=tok)
                code, out = run_pair(p, profile=None); self.assertEqual(verdict(out, "F1", "NEW"), want, out)

    def test_small_value_must_match_exactly(self):
        p = self._pair(3.25); p.cov_mut["NEW"] = lambda c: c.update(unrelated=3.0, other=3.5)
        code, out = run_pair(p, profile=None); self.assertEqual(verdict(out, "F1", "NEW"), "PASS")

    def test_markdown_small_value_on_named_line_is_review(self):
        p = self._pair(3.25); p.md_extra["NEW"] = "| cfo | 3.25 |\n"
        code, out = run_pair(p, profile=None); self.assertEqual(verdict(out, "F1", "NEW"), "REVIEW")
        p = self._pair(3.25); p.md_extra["NEW"] = "| revenue | 3.25 |\n"
        code, out = run_pair(p, profile=None); self.assertEqual(verdict(out, "F1", "NEW"), "PASS")

    def test_nested_original_stale_observation_is_a_target(self):
        p = Pair(); hidden = 4_444_000_000
        for lab in ("NEW", "BASE"):
            p.res[lab]["GE"]["stages"]["eligibility_gate"]["unmasked_originals"]["operating_income"] = {
                "metric": "operating_income", "status": "INCOMPLETE", "value": None, "stale_observation": {"value": hidden, "fy": 2024}}
        self.assertEqual(verdict(run_pair(p, profile=None)[1], "F1", "NEW"), "PASS")
        p.md_extra["NEW"] = f"{hidden:,}\n"
        code, out = run_pair(p, profile=None)
        self.assertEqual(verdict(out, "F1", "NEW"), "FAIL"); self.assertNotIn(f"{hidden:,}", out); self.assertNotIn(str(hidden), out)

    def test_fy_is_not_a_target(self):
        targets = ck.withheld_targets(type("R", (), {"results": {"GE": ticker("GE", "V2")}})())
        self.assertEqual(sorted(t["value"] for t in targets), sorted(float(v) for v in SECRET.values()))

    def test_values_never_printed(self):
        for v in (999, -999, 3.25):
            p = self._pair(v)
            p.summary_mut["NEW"] = lambda s, v=v: [r.setdefault("metrics", {}).update(cfo={"value": v}) for r in s["records"] if r["ticker"] == "GE"]
            p.cov_mut["NEW"] = lambda c, v=v: c.update(unrelated_count=v)
            code, out = run_pair(p, profile=None)
            self.assertNotIn(str(v), out)

    def test_report_self_check(self):
        t = [{"ticker": "GE", "metric": "cfo", "value": 3.25, "names": {"cfo"}}]
        self.assertTrue(ck.report_leaks("x value: 3.25", t))
        self.assertTrue(ck.report_leaks('"value": 3.25', t))
        self.assertFalse(ck.report_leaks("count 3 and 25 paths", t))
        self.assertTrue(ck.report_leaks("total 5,123,000,000", [{"value": 5_123_000_000.0}]))



class LeakNumericStrings(unittest.TestCase):
    """Round 3: small originals written as JSON strings."""

    def _pair(self, v):
        p = Pair()
        for lab in ("NEW", "BASE"):
            p.res[lab]["GE"]["stages"]["eligibility_gate"]["unmasked_originals"]["cfo"]["value"] = v
        return p

    def _put(self, p, ticker_, metric_, key, val):
        p.summary_mut["NEW"] = lambda s: [r.setdefault("metrics", {}).update({metric_: {key: val}}) for r in s["records"] if r["ticker"] == ticker_]

    def test_clean_pair_with_37_passes(self):
        """Guard for the tests below: the target collides with nothing in the fixture."""
        code, out = run_pair(self._pair(37), profile=None); self.assertEqual(verdict(out, "F1", "NEW"), "PASS", out)

    def test_value_string_same_ticker_same_metric_fails(self):
        p = self._pair(37); self._put(p, "GE", "cfo", "value", "37")
        code, out = run_pair(p, profile=None); self.assertEqual(verdict(out, "F1", "NEW"), "FAIL"); self.assertIn("/metrics/cfo/value#str", out)

    def test_zero_string_in_context_fails(self):
        p = self._pair(0); self._put(p, "GE", "cfo", "value", "0")
        code, out = run_pair(p, profile=None); self.assertEqual(verdict(out, "F1", "NEW"), "FAIL")

    def test_amount_string_on_dependent_path_fails(self):
        p = self._pair(37); self._put(p, "GE", "fcf_yoy", "amount", "37")
        code, out = run_pair(p, profile=None); self.assertEqual(verdict(out, "F1", "NEW"), "FAIL")

    def test_value_string_in_other_ticker_record_keeps_review(self):
        p = self._pair(37); self._put(p, "LLY", "cfo", "value", "37")
        code, out = run_pair(p, profile=None); self.assertEqual(verdict(out, "F1", "NEW"), "REVIEW")

    def test_value_string_on_unrelated_path_is_review(self):
        p = self._pair(37); p.cov_mut["NEW"] = lambda c: c.update(misc={"value": "37"})
        code, out = run_pair(p, profile=None); self.assertEqual(verdict(out, "F1", "NEW"), "REVIEW")

    def test_zero_string_without_context_is_not_flagged(self):
        p = self._pair(0); p.cov_mut["NEW"] = lambda c: c.update(misc={"value": "0"})
        code, out = run_pair(p, profile=None); self.assertEqual(verdict(out, "F1", "NEW"), "PASS")

    def test_numeric_and_string_exact_match_equivalence(self):
        # 37 collides with nothing in the fixture (3 would: ticker counts, the "03" of the date)
        for val, want in ((37, "FAIL"), ("37", "FAIL"), ("37.00", "FAIL"), (" 37 ", "FAIL"), ("37.5", "PASS"), (37.0000001, "PASS"),
                          ("about 37 USD", "REVIEW")):
            with self.subTest(val=val):
                p = self._pair(37); self._put(p, "GE", "cfo", "value", val)
                code, out = run_pair(p, profile=None); self.assertEqual(verdict(out, "F1", "NEW"), want, out)

    def test_decimal_string(self):
        p = self._pair(-0.5); self._put(p, "GE", "cfo", "value", "-0.5")
        code, out = run_pair(p, profile=None); self.assertEqual(verdict(out, "F1", "NEW"), "FAIL")
        self.assertNotIn("-0.5", out)

    def test_large_string_tolerance_unchanged(self):
        p = self._pair(5_123_000_000); self._put(p, "LLY", "x", "note", "5,123,000,000.4")
        code, out = run_pair(p, profile=None); self.assertEqual(verdict(out, "F1", "NEW"), "FAIL")

    def test_report_self_check_quoted_value(self):
        t = [{"ticker": "GE", "metric": "cfo", "value": 3.0, "names": {"cfo"}}]
        self.assertTrue(ck.report_leaks('"value": "3"', t)); self.assertTrue(ck.report_leaks("amount='3'", t))
        self.assertFalse(ck.report_leaks('"count": "3"', t))


class RawInputIndependentValidity(unittest.TestCase):
    """Round 3: each side validated on its own, so identical wrong values on both sides cannot pass."""

    def _both(self, rec_fn, man_fn):
        p = Pair()
        p.summary_mut["NEW"] = lambda s: rec_fn(s["records"][0])
        p.manifest_mut["NEW"] = lambda es: man_fn(es[0])
        return run_pair(p, profile=None)

    def _assert_fail(self, out, text):
        self.assertEqual(verdict(out, "A8", "NEW"), "FAIL", out); self.assertIn(text, out)

    def test_cik_missing_both_sides(self):
        code, out = self._both(lambda r: r.pop("cik"), lambda e: e.update(cik=None)); self._assert_fail(out, "invalid cik")

    def test_cik_same_but_not_10_digits(self):
        for bad in ("12345", "000032019X", 320193, "00003201930"):
            with self.subTest(cik=bad):
                code, out = self._both(lambda r, b=bad: r.update(cik=b), lambda e, b=bad: e.update(cik=b)); self._assert_fail(out, "invalid cik")

    def test_source_missing_both_sides(self):
        code, out = self._both(lambda r: r.pop("raw_source"), lambda e: e.update(source=None)); self._assert_fail(out, "invalid source")

    def test_source_same_but_unknown(self):
        code, out = self._both(lambda r: r.update(raw_source="LIVE"), lambda e: e.update(source="LIVE")); self._assert_fail(out, "invalid source")

    def test_sha_format(self):
        for bad in (lambda h: h.upper(), lambda h: h[:63], lambda h: h + "0", lambda h: "g" * 64):
            with self.subTest():
                p = Pair(); h = {}
                p.manifest_mut["NEW"] = lambda es, b=bad: [es[0].update(sha256=b(es[0]["sha256"])), h.update(v=es[0]["sha256"])]
                p.summary_mut["NEW"] = lambda s, b=bad: s["records"][0]["raw_input"].update(sha256=b(s["records"][0]["raw_input"]["sha256"]))
                code, out = run_pair(p, profile=None); self._assert_fail(out, "invalid sha256")

    def test_size_bool_or_negative(self):
        for bad in (True, -1, 1.5, "10"):
            with self.subTest(size=bad):
                code, out = self._both(lambda r, b=bad: r["raw_input"].update(size_bytes=b), lambda e, b=bad: e.update(size_bytes=b))
                self._assert_fail(out, "invalid size_bytes")

    def test_unsafe_path_both_sides(self):
        code, out = self._both(lambda r: r["raw_input"].update(path="../AAPL_companyfacts.json"),
                               lambda e: e.update(path="../AAPL_companyfacts.json"))
        self._assert_fail(out, "path empty, '.' or '..' segment"); self.assertEqual(verdict(out, "A6", "NEW"), "FAIL")

    def test_cache_and_fetched_each_pass(self):
        for src in ("CACHE", "FETCHED"):
            with self.subTest(source=src):
                p = Pair()
                for lab in ("NEW", "BASE"):
                    p.summary_mut[lab] = lambda s, v=src: [r.update(raw_source=v) for r in s["records"]]
                    p.manifest_mut[lab] = lambda es, v=src: [e.update(source=v) for e in es]
                code, out = run_pair(p, profile=None)
                self.assertEqual(verdict(out, "A8", "NEW"), "PASS", out); self.assertEqual(code, 0, out)

    def test_manifest_only_invalid_is_named_as_such(self):
        """Only the manifest is wrong: A6 (structure) fails and A8 names the manifest entry, not just a mismatch."""
        code, out = self._both(lambda r: None, lambda e: e.update(cik="12345"))
        self._assert_fail(out, "manifest 'AAPL': invalid (invalid cik")
        self.assertEqual(verdict(out, "A6", "NEW"), "FAIL")

    def test_mismatch_still_fails(self):
        code, out = self._both(lambda r: r.update(cik="0000000002"), lambda e: None)
        self._assert_fail(out, "summary raw_input/cik/raw_source != manifest entry")


class ManifestStructure(unittest.TestCase):
    """Round 3: independent mirror of sec_snapshot.validate_manifest_structure + completeness rule."""

    def _man(self, **kw):
        e = {"path": "AAPL_companyfacts.json", "ticker": "AAPL", "cik": "0000320193", "source": "FETCHED", "size_bytes": 10, "sha256": "a" * 64}
        m = {"manifest_version": "SEC_SNAPSHOT_MANIFEST_V1", "status": "OK", "file_count": 1, "files": [e], "inputs_without_stored_file": []}
        m.update(kw); return m

    def test_valid_manifest(self):
        self.assertEqual(ck.manifest_structure_problems(self._man()), [])

    def test_subdirectory_path_allowed_like_production(self):
        m = self._man(); m["files"][0]["path"] = "raw/AAPL_companyfacts.json"
        self.assertEqual(ck.manifest_structure_problems(m), [])

    def test_structural_violations(self):
        cases = {
            "unexpected manifest fields": lambda m: m.update(extra=1),
            "missing manifest fields": lambda m: m.pop("status"),
            "unsupported manifest_version": lambda m: m.update(manifest_version="V2"),
            "file_count": lambda m: m.update(file_count=True),
            "unexpected fields": lambda m: m["files"][0].update(note="x"),
            "missing fields": lambda m: m["files"][0].pop("source"),
            "invalid ticker": lambda m: m["files"][0].update(ticker="aapl"),
            "not sorted by path": lambda m: m.update(files=[dict(m["files"][0], path="B.json", ticker="B"), dict(m["files"][0], path="A.json", ticker="A")], file_count=2),
            "duplicate path": lambda m: m.update(files=[m["files"][0], dict(m["files"][0], ticker="AAPX")], file_count=2),
            "inputs_without_stored_file is not a list of strings": lambda m: m.update(inputs_without_stored_file=[1]),
        }
        for text, fn in cases.items():
            with self.subTest(text):
                m = self._man(); fn(m)
                self.assertTrue(any(text in e for e in ck.manifest_structure_problems(m)), ck.manifest_structure_problems(m))

    def test_incomplete_or_empty_snapshot_rejected(self):
        for kw in ({"status": "INCOMPLETE", "inputs_without_stored_file": ["AAPL"]}, {"status": "NO_SEC_INPUTS", "files": [], "file_count": 0},
                   {"inputs_without_stored_file": ["AAPL"]}):
            with self.subTest(kw=kw):
                self.assertTrue(any("not complete" in e for e in ck.manifest_structure_problems(self._man(**kw))))

    def test_incomplete_snapshot_end_to_end_fails(self):
        p = Pair()
        p.summary_mut["NEW"] = lambda s: s["records"][0].update(raw_input={"path": None, "sha256": None, "size_bytes": None})
        p.manifest_mut["NEW"] = lambda es: es.pop(0)
        code, out = run_pair(p, profile=None)
        self.assertEqual(code, 1); self.assertEqual(verdict(out, "A8", "NEW"), "FAIL")



class LeakTickerScope(unittest.TestCase):
    """Round 4: the outermost record's ticker fixes the scope; a nested "ticker" cannot re-scope a leak."""

    def _pair(self, v):
        p = Pair()
        for lab in ("NEW", "BASE"):
            p.res[lab]["GE"]["stages"]["eligibility_gate"]["unmasked_originals"]["cfo"]["value"] = v
        return p

    def _nested(self, p, outer, inner, val):
        p.summary_mut["NEW"] = lambda s: [r.setdefault("metrics", {}).update(cfo={"ticker": inner, "value": val})
                                          for r in s["records"] if r["ticker"] == outer]

    def test_nested_lly_inside_ge_record_zero_fails(self):
        p = self._pair(0); self._nested(p, "GE", "LLY", "0")
        code, out = run_pair(p, profile=None); self.assertEqual(verdict(out, "F1", "NEW"), "FAIL", out)

    def test_nested_lly_inside_ge_record_37_fails(self):
        for val in ("37", 37):
            with self.subTest(val=val):
                p = self._pair(37); self._nested(p, "GE", "LLY", val)
                code, out = run_pair(p, profile=None); self.assertEqual(verdict(out, "F1", "NEW"), "FAIL", out)

    def test_nested_ge_inside_ge_record_fails(self):
        p = self._pair(37); self._nested(p, "GE", "GE", "37")
        code, out = run_pair(p, profile=None); self.assertEqual(verdict(out, "F1", "NEW"), "FAIL")

    def test_independent_lly_record_keeps_review(self):
        for inner in (None, "GE"):          # a nested "GE" inside the LLY record cannot pull it into GE scope either
            with self.subTest(inner=inner):
                p = self._pair(37)
                if inner is None:
                    p.summary_mut["NEW"] = lambda s: [r.setdefault("metrics", {}).update(cfo={"value": "37"}) for r in s["records"] if r["ticker"] == "LLY"]
                else:
                    self._nested(p, "LLY", inner, "37")
                code, out = run_pair(p, profile=None); self.assertEqual(verdict(out, "F1", "NEW"), "REVIEW", out)

    def test_first_ticker_below_an_unscoped_root_sets_scope(self):
        for tk, want in (("GE", "FAIL"), ("LLY", "REVIEW")):
            with self.subTest(tk=tk):
                p = self._pair(37); p.cov_mut["NEW"] = lambda c, tk=tk: c.update(misc={"ticker": tk, "cfo": {"value": "37", "ticker": "GE" if tk == "LLY" else "LLY"}})
                code, out = run_pair(p, profile=None); self.assertEqual(verdict(out, "F1", "NEW"), want, out)

    def test_scope_unit(self):
        leaves = ck._json_leaves({"records": [{"ticker": "GE", "m": {"ticker": "LLY", "x": {"value": 1}}}, {"ticker": "LLY", "value": 2}]})
        scope = {x: tk for _, _, x, tk, _ in leaves}
        self.assertEqual(scope[1.0], "GE"); self.assertEqual(scope[2.0], "LLY")

    def test_clean_inputs_without_nested_ticker_regression(self):
        code, out = run_pair(self._pair(37), profile=None); self.assertEqual(verdict(out, "F1", "NEW"), "PASS", out)
        code, out = run_pair(Pair()); self.assertEqual(code, 0, out)


class RawSourceWithoutInput(unittest.TestCase):
    """Round 4: batch_runner writes raw_input before raw_source, and never fetches EXCLUDED tickers."""

    def _extra(self, p, rec):
        def add(s): s["records"].append(copy.deepcopy(rec))
        p.summary_mut["NEW"] = add; p.summary_mut["BASE"] = add

    def _run(self, rec):
        p = Pair(); self._extra(p, rec); return run_pair(p, profile=None)

    def test_error_without_input_or_source_passes(self):
        for rec in ({"ticker": "ERRX", "cik": "0000000009", "status": "ERROR", "company_type": "NON_FINANCIAL"},
                    {"ticker": "ERRX", "cik": "0000000009", "status": "ERROR", "company_type": "NON_FINANCIAL", "raw_source": None}):
            with self.subTest(rec=rec):
                code, out = self._run(rec); self.assertEqual(verdict(out, "A8", "NEW"), "PASS", out); self.assertEqual(code, 0, out)

    def test_error_with_source_but_no_input_fails(self):
        for src in ("FETCHED", "CACHE"):
            with self.subTest(src=src):
                code, out = self._run({"ticker": "AAPX", "cik": "0000000009", "status": "ERROR", "company_type": "NON_FINANCIAL", "raw_source": src})
                self.assertEqual(code, 1); self.assertEqual(verdict(out, "A8", "NEW"), "FAIL")
                self.assertIn(f"ERROR has raw_source '{src}' but no raw_input", out)

    def test_excluded_with_source_fails(self):
        for status, src in (("EXCLUDED_COMPANY_TYPE", "FETCHED"), ("EXCLUDED_COMPANY_TYPE", "CACHE"),
                            ("EXCLUDED_NOT_IN_WATCHLIST", "FETCHED"), ("EXCLUDED_NOT_IN_WATCHLIST", "CACHE")):
            with self.subTest(status=status, src=src):
                code, out = self._run({"ticker": "EXCL", "cik": "0000000008", "status": status, "raw_source": src})
                self.assertEqual(verdict(out, "A8", "NEW"), "FAIL"); self.assertIn("but has raw_source", out)

    def test_excluded_without_source_passes(self):
        for status in ("EXCLUDED_COMPANY_TYPE", "EXCLUDED_NOT_IN_WATCHLIST"):
            with self.subTest(status=status):
                code, out = self._run({"ticker": "EXCL", "cik": "0000000008", "status": status})
                self.assertEqual(verdict(out, "A8", "NEW"), "PASS", out)

    def test_error_after_load_with_manifest_passes(self):
        p = Pair(); body = raw_file("ERRL", "V1")
        for lab in ("NEW", "BASE"): p.raw[lab]["ERRL_companyfacts.json"] = body
        self._extra(p, {"ticker": "ERRL", "cik": "0000000001", "status": "ERROR", "company_type": "NON_FINANCIAL", "raw_source": "FETCHED",
                        "raw_input": {"path": "ERRL_companyfacts.json", "sha256": hashlib.sha256(body).hexdigest(), "size_bytes": len(body)}})
        code, out = run_pair(p, profile=None)
        self.assertEqual(verdict(out, "A8", "NEW"), "PASS", out); self.assertEqual(code, 0, out)

    def test_error_after_load_without_manifest_fails(self):
        code, out = self._run({"ticker": "ERRL", "cik": "0000000001", "status": "ERROR", "company_type": "NON_FINANCIAL", "raw_source": "FETCHED",
                               "raw_input": {"path": "ERRL_companyfacts.json", "sha256": "0" * 64, "size_bytes": 10}})
        self.assertEqual(verdict(out, "A8", "NEW"), "FAIL"); self.assertIn("missing from manifest", out)



class MalformedTypesNeverCrash(unittest.TestCase):
    """Final hardening: malformed JSON types produce a FAIL report, never a traceback (and never hash a bad value)."""

    def _assert_fail_report(self, code, out):
        self.assertEqual(code, 1, out)
        self.assertIn("OVERALL FAIL", out); self.assertNotIn("Traceback", out)

    def test_manifest_ticker_non_string(self):
        for label, bad in (("list", ["AAPL"]), ("dict", {"t": "AAPL"}), ("null", None), ("int", 7), ("bool", True), ("float", 1.5)):
            with self.subTest(ticker=label):
                p = Pair(); p.manifest_mut["NEW"] = lambda es, b=bad: es[0].update(ticker=copy.deepcopy(b))
                code, out = run_pair(p, profile=None)
                self._assert_fail_report(code, out)
                self.assertEqual(verdict(out, "A6", "NEW"), "FAIL"); self.assertEqual(verdict(out, "A8", "NEW"), "FAIL")
                self.assertIn("non-string ticker", out); self.assertNotIn(" X0 ", out)

    def test_string_ticker_normal_and_duplicate(self):
        code, out = run_pair(Pair(), profile=None); self.assertEqual(code, 0, out)
        def dup(es):
            e = dict(es[0]); e["path"] = "AAPL_dup.json"; es.append(e); es.sort(key=lambda x: x["path"])
        p = Pair(); p.manifest_mut["NEW"] = dup
        code, out = run_pair(p, profile=None)
        self._assert_fail_report(code, out); self.assertIn("duplicate ticker in manifest: ['AAPL']", out)

    def test_other_manifest_fields_unhashable(self):
        for field in ("path", "source", "cik", "sha256", "size_bytes"):
            for bad in (["x"], {"x": 1}):
                with self.subTest(field=field, bad=type(bad).__name__):
                    p = Pair(); p.manifest_mut["NEW"] = lambda es, f=field, b=bad: es[0].update({f: copy.deepcopy(b)})
                    code, out = run_pair(p, profile=None)
                    self._assert_fail_report(code, out); self.assertEqual(verdict(out, "A6", "NEW"), "FAIL")
                    self.assertNotIn(" X0 ", out)          # handled by the owning checks, not by group isolation

    def test_manifest_entry_not_an_object(self):
        for bad in (["AAPL"], "AAPL", None, 3):
            with self.subTest(entry=type(bad).__name__):
                p = Pair(); p.manifest_mut["NEW"] = lambda es, b=bad: es.__setitem__(0, copy.deepcopy(b))
                code, out = run_pair(p, profile=None)
                self._assert_fail_report(code, out); self.assertEqual(verdict(out, "A6", "NEW"), "FAIL")

    def test_summary_raw_source_unhashable(self):
        for bad in (["FETCHED"], {"s": "FETCHED"}):
            with self.subTest(bad=type(bad).__name__):
                p = Pair(); p.summary_mut["NEW"] = lambda s, b=bad: s["records"][0].update(raw_source=copy.deepcopy(b))
                code, out = run_pair(p, profile=None)
                self._assert_fail_report(code, out); self.assertEqual(verdict(out, "A8", "NEW"), "FAIL")

    def test_gate_and_stage_values_malformed(self):
        cases = {
            "withheld item list": lambda p: ge_gate(p)["withheld"].append(["cfo"]),
            "scoped not a list": lambda p: ge_gate(p).update(scoped=3),
            "relabelled item dict": lambda p: ge_gate(p)["relabelled"]["derived"].append({"x": 1}),
            "unmasked_originals not an object": lambda p: ge_gate(p).update(unmasked_originals=[1]),
            "derived status list": lambda p: ge(p)["fcf"].update(status=["WITHHELD"]),
            "sufficiency status dict": lambda p: ge(p, stage="data_sufficiency")["fcf_yoy"].update(calculation_status={"s": 1}),
            "withheld_components int": lambda p: p.res["NEW"]["GE"]["stages"]["growth"]["growth"]["growth"].update(withheld_components=5),
            "stages is a list": lambda p: p.res["NEW"]["LLY"].update(stages=[1]),
            "pit_gating is a list": lambda p: p.res["NEW"]["LLY"]["stages"].update(pit_gating=[1]),
        }
        for label, fn in cases.items():
            with self.subTest(case=label):
                p = Pair(); fn(p)
                code, out = run_pair(p, profile=None); self._assert_fail_report(code, out)

    def test_unhashable_status_counted_not_crashed(self):
        p = Pair(); ge(p)["fcf"].update(status=["WITHHELD"])
        code, out = run_pair(p, profile=None)
        self.assertIsNotNone(verdict(out, "C1", "NEW")); self.assertNotIn("X0 coverage", out)

    def test_gate_malformed_is_named_by_b0(self):
        p = Pair(); ge_gate(p)["withheld"].append(["cfo"])
        code, out = run_pair(p, profile=None)
        self.assertEqual(verdict(out, "B0", "NEW"), "FAIL"); self.assertIn("gate structure malformed (withheld is a list with non-string items", out)

    def test_check_group_isolation(self):
        """An unexpected exception in one group is FAIL for that group only; the others still report."""
        orig = ck.Checker.check_diff
        def boom(self): raise KeyError(SECRET["cfo"])
        ck.Checker.check_diff = boom
        try:
            code, out = run_pair(Pair(), profile=None)
        finally:
            ck.Checker.check_diff = orig
        self._assert_fail_report(code, out)
        self.assertIn("X0 run comparison (D) checks aborted on malformed input", out); self.assertIn("KeyError in boom", out)
        for cid in ("A1", "B2-B4", "C1", "E1", "F1"): self.assertEqual(verdict(out, cid), "PASS", cid)
        self.assertNotIn(str(SECRET["cfo"]), out)              # exception text (here: a WITHHELD value) is never printed

    def test_targets_collected_before_any_group(self):
        orig = ck.Checker.check_integrity
        seen = {}
        def probe(self): seen["targets"] = list(self.targets); raise RuntimeError("x")
        ck.Checker.check_integrity = probe
        try:
            run_pair(Pair(), profile=None)
        finally:
            ck.Checker.check_integrity = orig
        self.assertEqual(sorted(t["value"] for t in seen["targets"]) , sorted(float(v) for v in list(SECRET.values()) * 2))

    def test_main_last_line_of_defence(self):
        orig = ck.Checker.run
        def boom(self): raise ValueError(SECRET["capex"])
        ck.Checker.run = boom
        try:
            code, out = run_pair(Pair(), profile=None)
        finally:
            ck.Checker.run = orig
        self.assertEqual(code, 1); self.assertIn("[FAIL] checker could not complete: ValueError", out)
        self.assertNotIn(str(SECRET["capex"]), out); self.assertNotIn("Traceback", out)


def ge_gate(p, lab="NEW"):
    return p.res[lab]["GE"]["stages"]["eligibility_gate"]



def stg(p, lab, t="AAPL"):
    return p.res[lab][t]["stages"]


class SymmetricSchema(unittest.TestCase):
    """Round 5: identical damage in BASE and NEW must still FAIL, in the owning per-run check (T0/B0/B5), not X0."""

    def _sym(self, fn, labs=("NEW", "BASE")):
        p = Pair()
        for lab in labs: fn(p, lab)
        return run_pair(p, profile=None)

    def _owner_fail(self, out, code, check, labs=("NEW", "BASE"), text=None):
        self.assertEqual(code, 1, out); self.assertIn("OVERALL FAIL", out); self.assertNotIn(" X0 ", out)
        for lab in labs: self.assertEqual(verdict(out, check, lab), "FAIL", f"{check}[{lab}]\n{out}")
        if text: self.assertIn(text, out)

    def test_gpt_case_a_status_list_both_runs(self):
        """GPT repro: fcf.status = ["MALFORMED_STATUS"] in both runs, coverage consistent with it -> was PASS."""
        code, out = self._sym(lambda p, lab: stg(p, lab)["derived_metrics"]["derived"]["derived_metrics"]["fcf"].update(status=["MALFORMED_STATUS"]))
        self._owner_fail(out, code, "T0", text="derived_metrics.fcf.status is list, not a string")

    def test_containers_not_objects(self):
        """normalized.metrics has no other owner than T0 (S1 covers only the three computed stages)."""
        for label, fn in (("normalized.metrics", lambda p, lab: stg(p, lab)["normalization"]["normalized"].update(metrics=[{"metric": "cash"}])),
                          ("eligibility_gate.unmasked_originals.cfo", lambda p, lab: stg(p, lab, "GE")["eligibility_gate"]["unmasked_originals"].update(cfo=["x"]))):
            with self.subTest(container=label):
                code, out = self._sym(fn)
                self._owner_fail(out, code, "T0", text=label)

    def test_derived_item_not_object(self):
        code, out = self._sym(lambda p, lab: stg(p, lab)["derived_metrics"]["derived"]["derived_metrics"].update(fcf=["x"]))
        self._owner_fail(out, code, "T0", text="derived_metrics.fcf is list, not an object")

    def test_derived_status_list_or_dict(self):
        for bad in (["OK"], {"s": "OK"}):
            with self.subTest(bad=type(bad).__name__):
                code, out = self._sym(lambda p, lab, b=bad: stg(p, lab)["derived_metrics"]["derived"]["derived_metrics"]["fcf"].update(status=copy.deepcopy(b)))
                self._owner_fail(out, code, "T0")

    def test_normalized_status_list_or_dict(self):
        for bad in (["OK"], {"s": "OK"}):
            with self.subTest(bad=type(bad).__name__):
                code, out = self._sym(lambda p, lab, b=bad: stg(p, lab)["normalization"]["normalized"]["metrics"]["revenue"].update(status=copy.deepcopy(b)))
                self._owner_fail(out, code, "T0", text="normalized.metrics.revenue.status is")

    def test_growth_component_not_object(self):
        code, out = self._sym(lambda p, lab: stg(p, lab)["growth"]["growth"]["components"].update(fcf_yoy=["x"]))
        self._owner_fail(out, code, "T0", text="growth.components.fcf_yoy is list")

    def test_growth_aggregate_status_not_string(self):
        for bad in (1, ["OK"], None):
            with self.subTest(bad=repr(bad)):
                code, out = self._sym(lambda p, lab, b=bad: stg(p, lab)["growth"]["growth"]["growth"].update(status=copy.deepcopy(b)))
                self._owner_fail(out, code, "T0", text="growth aggregate status is")

    def test_withheld_components_dict_or_int(self):
        """GPT Case B: {"bad": 1} was silently treated as an empty list -> PASS."""
        for t in ("AAPL", "GE"):
            for bad in ({"bad": 1}, 5):
                with self.subTest(ticker=t, bad=repr(bad)):
                    code, out = self._sym(lambda p, lab, b=bad, t=t: stg(p, lab, t)["growth"]["growth"]["growth"].update(withheld_components=copy.deepcopy(b)))
                    self._owner_fail(out, code, "T0", text="withheld_components is")
                    if t == "GE":                       # the dependent rule says it cannot evaluate, rather than passing
                        line = [l for l in out.splitlines() if "] NEW  B2-B4 GE" in l][0]
                        self.assertIn("FAIL", line); self.assertIn("growth.withheld_components malformed (see T0)", line)

    def test_sufficiency_item_not_object(self):
        code, out = self._sym(lambda p, lab: stg(p, lab)["data_sufficiency"]["sufficiency"].update(fcf_yoy=["x"]))
        self._owner_fail(out, code, "T0", text="data_sufficiency.sufficiency.fcf_yoy is list")

    def test_calculation_status_dict_or_list(self):
        for bad in ({"s": "OK"}, ["OK"]):
            with self.subTest(bad=type(bad).__name__):
                code, out = self._sym(lambda p, lab, b=bad: stg(p, lab)["data_sufficiency"]["sufficiency"]["fcf_yoy"].update(calculation_status=copy.deepcopy(b)))
                self._owner_fail(out, code, "T0", text="calculation_status is")

    def test_frame_bad_types_new_only(self):
        """GPT Case C (frame = []) plus non-empty containers, which a flattened scan would miss."""
        for bad in ([], ["CY2025"], {}, {"a": 1}, 2025, True):
            with self.subTest(bad=repr(bad)):
                code, out = self._sym(lambda p, lab, b=bad: stg(p, lab)["normalization"]["normalized"]["metrics"]["revenue"].update(frame=copy.deepcopy(b)), labs=("NEW",))
                self._owner_fail(out, code, "T0", labs=("NEW",), text="/frame is")
                self.assertEqual(verdict(out, "T0", "BASE"), "PASS")

    def test_frame_bad_type_both_runs(self):
        code, out = self._sym(lambda p, lab: stg(p, lab)["normalization"]["normalized"]["metrics"]["revenue"].update(frame=["CY2025"]))
        self._owner_fail(out, code, "T0")

    def test_frame_string_or_null_change_still_allowed(self):
        for val in ("CY2024", None):
            with self.subTest(val=val):
                code, out = self._sym(lambda p, lab, v=val: stg(p, lab)["normalization"]["normalized"]["metrics"]["revenue"].update(frame=v), labs=("NEW",))
                self.assertEqual(code, 0, out); self.assertEqual(verdict(out, "T0", "NEW"), "PASS"); self.assertIn("FRAME_METADATA_ONLY", out)

    def test_identity_field_types_both_runs(self):
        for field, bad in (("filing_date", []), ("accession", {"a": 1}), ("period_end", 20251231), ("fy", "2025"), ("value", "100"), ("unit", True)):
            with self.subTest(field=field):
                code, out = self._sym(lambda p, lab, f=field, b=bad: stg(p, lab)["normalization"]["normalized"]["metrics"]["revenue"].update({f: copy.deepcopy(b)}))
                self._owner_fail(out, code, "T0", text=f"normalized.metrics.revenue.{field} is")

    def test_ok_observation_without_source_identity(self):
        """An OK value with no filing date could never be PIT-checked (E1 only compares strings)."""
        for field in ("filing_date", "accession", "period_end", "value"):
            with self.subTest(field=field):
                code, out = self._sym(lambda p, lab, f=field: stg(p, lab)["normalization"]["normalized"]["metrics"]["revenue"].update({f: None}))
                self._owner_fail(out, code, "T0", text="status OK without valid source identity")

    def test_non_ok_observation_may_lack_identity(self):
        def fn(p, lab):
            m = stg(p, lab)["normalization"]["normalized"]["metrics"]["cash"]
            m.update(status="MISSING", value=None, filing_date=None, accession=None, period_end=None)
        code, out = self._sym(fn)
        self.assertEqual(verdict(out, "T0", "NEW"), "PASS"); self.assertEqual(verdict(out, "T0", "BASE"), "PASS")

    def test_composite_components_checked(self):
        def comp(p, lab, bad):
            m = stg(p, lab)["normalization"]["normalized"]["metrics"]["total_debt"]
            m["components"] = {"current_debt": dict(metric("current_debt", 5_000)), "noncurrent_debt": bad}
            for k in ("filing_date", "accession", "period_end"): m.pop(k, None)
        code, out = self._sym(lambda p, lab: comp(p, lab, dict(metric("noncurrent_debt", 15_000))))
        self.assertEqual(verdict(out, "T0", "NEW"), "PASS", out)          # composite without top-level identity is valid
        code, out = self._sym(lambda p, lab: comp(p, lab, ["x"]))
        self._owner_fail(out, code, "T0", text="components.noncurrent_debt is list")
        code, out = self._sym(lambda p, lab: comp(p, lab, dict(metric("noncurrent_debt", 15_000), filing_date=None)))
        self._owner_fail(out, code, "T0", text="components.noncurrent_debt: status OK without valid source identity")

    def test_non_governed_withheld_components_both_runs(self):
        """Well-typed but impossible: a ticker with no withheld input lists withheld growth components."""
        code, out = self._sym(lambda p, lab: stg(p, lab)["growth"]["growth"]["growth"].update(withheld_components=["fcf_yoy"]))
        self._owner_fail(out, code, "B5", text="AAPL: growth.withheld_components non-empty")

    def test_gate_malformed_both_runs_named_not_isolated(self):
        code, out = self._sym(lambda p, lab: stg(p, lab, "GE")["eligibility_gate"]["withheld"].append(["cfo"]))
        self._owner_fail(out, code, "B0", text="gate structure malformed (withheld is a list with non-string items")
        self.assertIn("not evaluated: gate fields malformed (see B0)", out)

    def test_t0_is_independent_of_comparison(self):
        """Same damage on both sides: D2 sees no change and C1 agrees with itself; only T0 can fail it."""
        code, out = self._sym(lambda p, lab: stg(p, lab)["derived_metrics"]["derived"]["derived_metrics"]["fcf"].update(status=["X"]))
        self.assertEqual(verdict(out, "D2"), "PASS"); self.assertEqual(verdict(out, "C1", "NEW"), "PASS")
        self.assertEqual(verdict(out, "T0", "NEW"), "FAIL")



class PitIdentityAndGateClosure(unittest.TestCase):
    """Round 6: PIT source identity is validated semantically, composite components need a status, and an applied
    gate has its exact production structure. Symmetric damage must FAIL in the owning check (T0 / B0), not X0."""

    def _sym(self, fn, labs=("NEW", "BASE")):
        p = Pair()
        for lab in labs: fn(p, lab)
        return run_pair(p, profile=None)

    def _owner_fail(self, out, code, check, labs=("NEW", "BASE"), text=None):
        self.assertEqual(code, 1, out); self.assertIn("OVERALL FAIL", out); self.assertNotIn(" X0 ", out)
        for lab in labs: self.assertEqual(verdict(out, check, lab), "FAIL", f"{check}[{lab}]\n{out}")
        if text: self.assertIn(text, out)

    def _rev(self, p, lab): return stg(p, lab)["normalization"]["normalized"]["metrics"]["revenue"]

    # ---- PIT identity: normalized OK observation
    def test_gpt_f1_filing_date_and_accession(self):
        for upd in ({"filing_date": "0000"}, {"accession": "bad"}, {"filing_date": "0000", "accession": "bad"}):
            with self.subTest(upd=upd):
                code, out = self._sym(lambda p, lab, u=upd: self._rev(p, lab).update(u))
                self._owner_fail(out, code, "T0", text="status OK without valid source identity")

    def test_invalid_dates_semantic_not_lexicographic(self):
        """'2025-13-01', '2025-02-30', '20251231', '2025-1-01' would all survive a string comparison."""
        for field in ("filing_date", "period_end", "period_start"):
            for bad in ("2025-13-01", "2025-02-30", "20251231", "2025-1-01", "2025-12-31T00:00", "0000"):
                with self.subTest(field=field, bad=bad):
                    code, out = self._sym(lambda p, lab, f=field, b=bad: self._rev(p, lab).update({f: b}))
                    self._owner_fail(out, code, "T0", text=field)

    def test_accession_format(self):
        for bad in ("bad", "0000000001-26-00001", "000000001-26-000010", "0000000001_26_000010", "0000000001-26-0000100", " 0000000001-26-000010"):
            with self.subTest(bad=bad):
                code, out = self._sym(lambda p, lab, b=bad: self._rev(p, lab).update(accession=b))
                self._owner_fail(out, code, "T0", text="accession")

    def test_value_bool_nan_infinity(self):
        for bad in (True, float("nan"), float("inf"), float("-inf")):
            with self.subTest(bad=repr(bad)):
                code, out = self._sym(lambda p, lab, b=bad: self._rev(p, lab).update(value=b))
                self._owner_fail(out, code, "T0")

    def test_valid_identity_passes(self):
        def fn(p, lab):
            self._rev(p, lab).update(filing_date="2024-02-29", period_end="2023-12-31", period_start="2023-01-01",
                                     accession="0000320193-24-000123", value=-1.5)
        code, out = self._sym(fn)
        self.assertEqual(verdict(out, "T0", "NEW"), "PASS", out); self.assertEqual(verdict(out, "T0", "BASE"), "PASS")

    def test_null_period_start_allowed_for_instant(self):
        code, out = self._sym(lambda p, lab: self._rev(p, lab).update(period_start=None))
        self.assertEqual(verdict(out, "T0", "NEW"), "PASS", out)

    def test_non_ok_statuses_still_allowed(self):
        for status in ("MISSING", "NOT_APPLICABLE", "INCOMPLETE"):
            with self.subTest(status=status):
                def fn(p, lab, st_=status):
                    stg(p, lab)["normalization"]["normalized"]["metrics"]["cash"].update(
                        status=st_, value=None, filing_date=None, accession=None, period_end=None, period_start=None, frame=None)
                code, out = self._sym(fn)
                self.assertEqual(verdict(out, "T0", "NEW"), "PASS", out); self.assertEqual(verdict(out, "T0", "BASE"), "PASS")
        code, out = run_pair(Pair(), profile=None)          # GE's masked WITHHELD metrics (value null) are valid
        self.assertEqual(verdict(out, "T0", "NEW"), "PASS", out)

    def test_identity_keys_validated_anywhere(self):
        """E1/E2 read every filing_date / accession in the result, so T0 checks them wherever they occur."""
        def fn(p, lab):
            stg(p, lab).setdefault("debt_tiers", {})["total_debt_including_finance_leases"] = {"status": "INCOMPLETE", "accession": "bad", "period_end": "2025-99-99"}
        code, out = self._sym(fn)
        self._owner_fail(out, code, "T0", text="debt_tiers/total_debt_including_finance_leases/accession is not an SEC accession")

    def test_identity_dates_validated_anywhere_alone(self):
        """A malformed date on its own, outside normalized metrics and history (where only the walk sees it)."""
        for where, fn in (("debt_tiers", lambda p, lab: stg(p, lab).__setitem__("debt_tiers", {"tier2": {"status": "INCOMPLETE", "period_end": "2025-99-99"}})),
                          ("derived", lambda p, lab: stg(p, lab)["derived_metrics"]["derived"]["derived_metrics"]["fcf"].update(filing_date="0000"))):
            with self.subTest(where=where):
                code, out = self._sym(fn)
                self._owner_fail(out, code, "T0", text="is not an ISO date (YYYY-MM-DD) or null")

    def test_unmasked_original_identity_checked(self):
        code, out = self._sym(lambda p, lab: stg(p, lab, "GE")["eligibility_gate"]["unmasked_originals"]["cfo"].update(filing_date="0000"))
        self._owner_fail(out, code, "T0", text="eligibility_gate.unmasked_originals.cfo: status OK without valid source identity")
        self.assertNotIn(str(SECRET["cfo"]), out)

    # ---- annual history rows
    def _hist_rows(self, p, lab):
        rows = [{"accn": "0000000001-25-000010", "end": "2024-12-31", "filed": "2025-02-01", "form": "10-K", "fp": "FY",
                 "fy": 2024, "start": "2024-01-01", "val": 90_000, "_unit": "USD"}]
        stg(p, lab)["annual_history"] = {"status": "OK", "history": {"revenue": rows}}
        return rows

    def test_history_valid_rows_pass(self):
        code, out = self._sym(lambda p, lab: self._hist_rows(p, lab))
        self.assertEqual(verdict(out, "T0", "NEW"), "PASS", out)

    def test_history_invalid_identity(self):
        for field, bad in (("filed", "2025-02-30"), ("filed", None), ("accn", "bad"), ("accn", None), ("end", "2024-12-32"),
                           ("start", "x"), ("val", float("nan")), ("val", True)):
            with self.subTest(field=field, bad=repr(bad)):
                code, out = self._sym(lambda p, lab, f=field, b=bad: self._hist_rows(p, lab)[0].update({f: b}))
                self._owner_fail(out, code, "T0", text="annual_history.revenue[0]")

    def test_history_required_fields_absent(self):
        for field in ("filed", "accn"):
            with self.subTest(field=field):
                code, out = self._sym(lambda p, lab, f=field: self._hist_rows(p, lab)[0].pop(f))
                self._owner_fail(out, code, "T0", text=f"invalid source identity ['{field}']")

    # ---- composite components
    def _composite(self, p, lab, comps, status="OK"):
        m = stg(p, lab)["normalization"]["normalized"]["metrics"]["total_debt"]
        for k in ("filing_date", "accession", "period_end", "period_start", "form", "concept", "namespace", "fy", "fp", "frame"): m.pop(k, None)
        m["status"] = status; m["components"] = comps

    def test_gpt_f2_component_status_missing(self):
        comp = {"value": 100, "filing_date": "2026-02-01", "accession": "0000000001-26-000010", "period_end": "2025-12-31"}
        code, out = self._sym(lambda p, lab: self._composite(p, lab, {"component_1": dict(comp)}))
        self._owner_fail(out, code, "T0", text="components.component_1.status is absent, not a string")

    def test_component_status_null_dict_list(self):
        for bad in (None, {"s": "OK"}, ["OK"]):
            with self.subTest(bad=repr(bad)):
                code, out = self._sym(lambda p, lab, b=bad: self._composite(p, lab, {"c": dict(metric("current_debt", 5), status=copy.deepcopy(b))}))
                self._owner_fail(out, code, "T0", text="components.c.status is")

    def test_component_ok_without_identity(self):
        for field in ("filing_date", "accession", "period_end", "value"):
            with self.subTest(field=field):
                code, out = self._sym(lambda p, lab, f=field: self._composite(p, lab, {"c": dict(metric("current_debt", 5), **{f: None})}))
                self._owner_fail(out, code, "T0", text="components.c: status OK without valid source identity")

    def test_valid_composite_without_parent_identity_passes(self):
        def fn(p, lab):
            self._composite(p, lab, {"current_debt": dict(metric("current_debt", 5_000)),
                                     "noncurrent_debt": dict(metric("noncurrent_debt", 15_000), accession="0000000002-26-000011")})
        code, out = self._sym(fn)
        self.assertEqual(verdict(out, "T0", "NEW"), "PASS", out); self.assertEqual(verdict(out, "T0", "BASE"), "PASS")

    def test_ok_composite_with_no_components(self):
        code, out = self._sym(lambda p, lab: self._composite(p, lab, {}))
        self._owner_fail(out, code, "T0", text="total_debt.components keys [] != ['current_debt', 'noncurrent_debt']")
        # calculate_total_debt() builds both components for every status, so an empty set is never valid
        code, out = self._sym(lambda p, lab: self._composite(p, lab, {}, status="INCOMPLETE"))
        self._owner_fail(out, code, "T0", text="components keys [] !=")

    # ---- governance gate exact structure
    def test_gpt_f3_each_gate_field_removed(self):
        for field in ("withheld", "scoped", "not_yet_available", "no_record", "unmasked_originals", "relabelled"):
            for t in ("AAPL", "GE"):
                with self.subTest(field=field, ticker=t):
                    code, out = self._sym(lambda p, lab, f=field, t=t: stg(p, lab, t)["eligibility_gate"].pop(f))
                    self._owner_fail(out, code, "B0", text=f"{t}: gate structure malformed ({field} is absent")

    def test_gate_fields_null(self):
        for field in ("withheld", "no_record", "unmasked_originals", "relabelled"):
            with self.subTest(field=field):
                code, out = self._sym(lambda p, lab, f=field: stg(p, lab)["eligibility_gate"].update({f: None}))
                self._owner_fail(out, code, "B0", text=f"{field} is NoneType")

    def test_relabelled_stage_missing_or_extra_or_nonstring(self):
        cases = {"stage missing": lambda r: r.pop("growth"), "extra stage": lambda r: r.update(other=[]),
                 "non-string item": lambda r: r["derived"].append(3), "stage not a list": lambda r: r.update(derived="fcf")}
        for label, fn in cases.items():
            with self.subTest(case=label):
                code, out = self._sym(lambda p, lab, f=fn: f(stg(p, lab)["eligibility_gate"]["relabelled"]))
                self._owner_fail(out, code, "B0", text="relabelled")

    def test_empty_lists_and_objects_are_valid(self):
        code, out = run_pair(Pair(), profile=None)          # AAPL/LLY: empty lists, {} originals, empty relabelled lists
        self.assertEqual(code, 0, out); self.assertEqual(verdict(out, "B0", "NEW"), "PASS")

    def test_gate_skipped_rule(self):
        """SKIPPED is the production record when no eligibility rows were supplied: allowed only under that policy."""
        skipped = {"status": "SKIPPED", "reason": "No metric_eligibility_rows provided."}
        code, out = self._sym(lambda p, lab: stg(p, lab)["eligibility_gate"].clear() or stg(p, lab)["eligibility_gate"].update(skipped))
        self._owner_fail(out, code, "B0", text="AAPL: gate status 'SKIPPED' under policy")
        p = Pair()
        for lab in ("NEW", "BASE"):
            p.policy[lab] = ck.POLICY_NOT_APPLIED
            for t in p.tickers:
                stg(p, lab, t)["eligibility_gate"] = dict(skipped)
                for k in ("cfo", "capex", "operating_income"):
                    if stg(p, lab, t)["normalization"]["normalized"]["metrics"].get(k, {}).get("status") == "WITHHELD":
                        stg(p, lab, t)["normalization"]["normalized"]["metrics"][k] = metric(k, 1_000)
        code, out = run_pair(p, profile=None)
        self.assertEqual(verdict(out, "B0", "NEW"), "PASS", out); self.assertIn("3 SKIPPED under NO_METRIC_ELIGIBILITY_GATE", out)
        self.assertNotIn(" X0 ", out)



class Round61CompositeSkippedFinite(unittest.TestCase):
    """Round 6.1: exact total_debt composite contract, exact SKIPPED gate record, overflow-safe numbers.
    Every damage case is run NEW only, BASE only and symmetric; the owner (T0/B0) must FAIL directly, no X0."""
    MODES = (("NEW",), ("BASE",), ("NEW", "BASE"))

    def _run(self, fn, labs):
        p = Pair()
        for lab in labs: fn(p, lab)
        return run_pair(p, profile=None)

    def _all_modes_fail(self, fn, check, text=None):
        for labs in self.MODES:
            with self.subTest(mode="+".join(labs)):
                code, out = self._run(fn, labs)
                self.assertEqual(code, 1, out); self.assertIn("OVERALL FAIL", out); self.assertNotIn(" X0 ", out)
                for lab in labs: self.assertEqual(verdict(out, check, lab), "FAIL", f"{check}[{lab}]\n{out}")
                for lab in {"NEW", "BASE"} - set(labs): self.assertEqual(verdict(out, check, lab), "PASS", f"{check}[{lab}] untouched")
                if text: self.assertIn(text, out)

    def _td(self, p, lab, t="AAPL"): return stg(p, lab, t)["normalization"]["normalized"]["metrics"]["total_debt"]

    # ---- A. composite completeness
    def test_component_deleted(self):
        for comp in ("current_debt", "noncurrent_debt"):
            with self.subTest(component=comp):
                self._all_modes_fail(lambda p, lab, c=comp: self._td(p, lab)["components"].pop(c), "T0", text="total_debt.components keys")

    def test_components_key_deleted_even_with_parent_identity(self):
        def fn(p, lab):
            m = self._td(p, lab); m.pop("components")
            m.update(filing_date="2026-02-01", accession="0000000001-26-000010", period_end="2025-12-31", value=20_000)
        self._all_modes_fail(fn, "T0", text="total_debt: components missing")

    def test_components_empty_or_extra(self):
        self._all_modes_fail(lambda p, lab: self._td(p, lab).update(components={}), "T0", text="components keys [] !=")
        self._all_modes_fail(lambda p, lab: self._td(p, lab)["components"].update(lease=metric("lease", 1)), "T0", text="components keys ['current_debt', 'lease', 'noncurrent_debt']")

    def test_components_wrong_type(self):
        for bad in ([], None, "current_debt,noncurrent_debt", 3):
            with self.subTest(bad=repr(bad)):
                self._all_modes_fail(lambda p, lab, b=bad: self._td(p, lab).update(components=copy.deepcopy(b)), "T0", text="total_debt.components is")

    def test_components_on_other_metric(self):
        """Claude: an OK value with "components" used to skip its own identity check."""
        def fn(p, lab):
            stg(p, lab)["normalization"]["normalized"]["metrics"]["revenue"] = {"metric": "revenue", "status": "OK", "value": 1,
                                                                               "components": {"x": metric("x", 1)}}
        self._all_modes_fail(fn, "T0", text="components are not allowed on 'revenue'")

    def test_ok_composite_value_must_be_finite(self):
        for bad in (None, True, float("nan")):
            with self.subTest(bad=repr(bad)):
                self._all_modes_fail(lambda p, lab, b=bad: self._td(p, lab).update(value=b), "T0", text="status OK composite without a finite value")

    def test_component_status_and_identity_rules_kept(self):
        self._all_modes_fail(lambda p, lab: self._td(p, lab)["components"]["current_debt"].pop("status"), "T0", text="current_debt.status is absent")
        self._all_modes_fail(lambda p, lab: self._td(p, lab)["components"]["current_debt"].update(accession="bad"), "T0",
                             text="current_debt: status OK without valid source identity")

    def test_valid_composites_pass(self):
        def incomplete(p, lab):
            m = self._td(p, lab); m.update(status="INCOMPLETE", value=None)
            m["components"]["noncurrent_debt"] = {"metric": "noncurrent_debt", "status": "MISSING", "value": None}
        def missing_both(p, lab):
            m = self._td(p, lab); m.update(status="INCOMPLETE", value=None)
            m["components"]["current_debt"] = {"metric": "current_debt", "status": "INCOMPLETE", "value": None}
            m["components"]["noncurrent_debt"] = {"metric": "noncurrent_debt", "status": "MISSING", "value": None}
        for label, fn in (("both OK", lambda p, lab: None), ("one MISSING", incomplete), ("INCOMPLETE+MISSING", missing_both)):
            with self.subTest(case=label):
                code, out = self._run(fn, ("NEW", "BASE"))
                self.assertEqual(verdict(out, "T0", "NEW"), "PASS", out); self.assertEqual(verdict(out, "T0", "BASE"), "PASS")

    def test_gate_masked_total_debt_is_not_a_composite(self):
        """apply_metric_eligibility_gate() replaces a WITHHELD metric with a mask that has no components; the
        original composite moves to unmasked_originals and is checked there."""
        def withhold(p, lab, original):
            g = stg(p, lab, "GE")["eligibility_gate"]; m = stg(p, lab, "GE")["normalization"]["normalized"]["metrics"]
            g["scoped"] = []; g["withheld"].append("total_debt"); g["unmasked_originals"]["total_debt"] = original
            m["total_debt"] = {"status": "WITHHELD", "value": None, "unit": "USD", "reason": "Governance eligibility WITHHELD.",
                               "eligibility": {"governance_status": "WITHHELD"}, "original_status": "OK"}
        code, out = self._run(lambda p, lab: withhold(p, lab, total_debt_composite()), ("NEW", "BASE"))
        self.assertEqual(verdict(out, "T0", "NEW"), "PASS", out); self.assertEqual(verdict(out, "T0", "BASE"), "PASS")
        bad = total_debt_composite(); bad["components"].pop("noncurrent_debt")
        code, out = self._run(lambda p, lab: withhold(p, lab, copy.deepcopy(bad)), ("NEW", "BASE"))
        self.assertEqual(verdict(out, "T0", "NEW"), "FAIL", out); self.assertIn("unmasked_originals.total_debt.components keys", out)
        self.assertNotIn(" X0 ", out)
        # a WITHHELD record without the gate's eligibility signature is not a mask
        self._all_modes_fail(lambda p, lab: self._td(p, lab).__setitem__("total_debt", None) or self._td(p, lab).clear() or
                             self._td(p, lab).update(status="WITHHELD", value=None), "T0", text="total_debt: components missing")

    # ---- B. SKIPPED gate record
    def _skipped_pair(self, labs, record):
        p = Pair()
        for lab in ("NEW", "BASE"):
            p.policy[lab] = ck.POLICY_NOT_APPLIED
            for t in p.tickers:
                stg(p, lab, t)["eligibility_gate"] = copy.deepcopy(record if (lab in labs and t == "AAPL") else
                                                                   {"status": "SKIPPED", "reason": "No metric_eligibility_rows provided."})
                for k in ("cfo", "capex", "operating_income"):
                    if stg(p, lab, t)["normalization"]["normalized"]["metrics"].get(k, {}).get("status") == "WITHHELD":
                        stg(p, lab, t)["normalization"]["normalized"]["metrics"][k] = metric(k, 1_000)
        return run_pair(p, profile=None)

    def test_skipped_reason_required(self):
        for label, rec in (("reason deleted", {"status": "SKIPPED"}), ("reason null", {"status": "SKIPPED", "reason": None}),
                           ("reason number", {"status": "SKIPPED", "reason": 3}), ("reason object", {"status": "SKIPPED", "reason": {"x": 1}}),
                           ("reason empty", {"status": "SKIPPED", "reason": "  "}), ("extra key", {"status": "SKIPPED", "reason": "x", "withheld": []})):
            for labs in self.MODES:
                with self.subTest(case=label, mode="+".join(labs)):
                    code, out = self._skipped_pair(labs, rec)
                    self.assertNotIn(" X0 ", out)
                    for lab in labs: self.assertEqual(verdict(out, "B0", lab), "FAIL", out)
                    self.assertIn("AAPL: SKIPPED gate malformed", out)

    def test_skipped_valid_reason_passes(self):
        code, out = self._skipped_pair((), {})
        self.assertEqual(verdict(out, "B0", "NEW"), "PASS", out); self.assertEqual(verdict(out, "B0", "BASE"), "PASS")
        self.assertIn("3 SKIPPED under NO_METRIC_ELIGIBILITY_GATE", out)

    def test_skipped_under_applied_policy_still_fails(self):
        self._all_modes_fail(lambda p, lab: stg(p, lab)["eligibility_gate"].clear() or
                             stg(p, lab)["eligibility_gate"].update(status="SKIPPED", reason="No metric_eligibility_rows provided."),
                             "B0", text="AAPL: gate status 'SKIPPED' under policy")

    # ---- C. finite numbers without OverflowError (round 7: production contract = float()-representable and finite)
    def test_is_finite_number_unit(self):
        f = ck.is_finite_number
        for v in (0, 7, -3, 10**308, -(10**308), 1.5, -0.0, 1e308):
            with self.subTest(v=repr(v)[:20]): self.assertTrue(f(v))
        for v in (True, False, float("nan"), float("inf"), float("-inf"), 10**309, -(10**309), 10**400, "1", None, [1], {"v": 1}):
            with self.subTest(v=repr(v)[:20]): self.assertFalse(f(v))      # never raises

    def test_huge_int_never_crashes(self):
        """10**400 is beyond what production can use: T0 FAILs it directly; no OverflowError anywhere (T0, leak scan,
        self-check), no X0, no abort."""
        cases = {"revenue": lambda p, lab: stg(p, lab)["normalization"]["normalized"]["metrics"]["revenue"].update(value=10**400),
                 "history val": lambda p, lab: stg(p, lab).update(annual_history={"status": "OK", "history": {"revenue": [
                     {"accn": "0000000001-25-000010", "end": "2024-12-31", "filed": "2025-02-01", "val": 10**400}]}}),
                 "GE original (leak target)": lambda p, lab: stg(p, lab, "GE")["eligibility_gate"]["unmasked_originals"]["cfo"].update(value=10**400)}
        for label, fn in cases.items():
            for labs in self.MODES:
                with self.subTest(case=label, mode="+".join(labs)):
                    code, out = self._run(fn, labs)
                    self.assertNotIn(" X0 ", out); self.assertNotIn("could not complete", out); self.assertNotIn("Traceback", out)
                    self.assertEqual(code, 1, out)
                    for lab in labs: self.assertEqual(verdict(out, "T0", lab), "FAIL", out)

    def test_huge_int_leak_still_detected_exactly(self):
        p = Pair()
        for lab in ("NEW", "BASE"): stg(p, lab, "GE")["eligibility_gate"]["unmasked_originals"]["cfo"]["value"] = 10**400
        p.summary_mut["NEW"] = lambda s: s.update(debug=10**400)
        code, out = run_pair(p, profile=None)
        self.assertEqual(verdict(out, "F1", "NEW"), "FAIL", out); self.assertNotIn(" X0 ", out)
        self.assertNotIn(str(10**400), out)

    def test_nan_inf_bool_value_still_fail(self):
        for bad in (float("nan"), float("inf"), float("-inf"), True, False):
            with self.subTest(bad=repr(bad)):
                self._all_modes_fail(lambda p, lab, b=bad: stg(p, lab)["normalization"]["normalized"]["metrics"]["revenue"].update(value=b),
                                     "T0", text="status OK without valid source identity")



class Round7ExtremeInteger(unittest.TestCase):
    """Round 7: is_finite_number() follows production derived_metrics._is_number() (finite float()), never raises,
    and an extreme integer in an artifact is a direct T0 FAIL (no X0, no traceback)."""
    MODES = (("NEW",), ("BASE",), ("NEW", "BASE"))

    def test_unit_cases(self):
        f = ck.is_finite_number
        accepted = {"positive int": 12_345, "negative int": -12_345, "float": 3.25, "negative float": -0.5, "zero": 0, "zero float": 0.0,
                    "large finite float-representable int": 10**308}
        rejected = {"True": True, "False": False, "NaN": float("nan"), "+Infinity": float("inf"), "-Infinity": float("-inf"),
                    "10**309": 10**309, "-(10**309)": -(10**309), "string": "100", "null": None}
        for name, v in accepted.items():
            with self.subTest(accepted=name): self.assertIs(f(v), True)
        for name, v in rejected.items():
            with self.subTest(rejected=name): self.assertIs(f(v), False)

    def _run(self, fn, labs, zip_new=False):
        p = Pair()
        for lab in labs: fn(p, lab)
        return run_pair(p, profile=None, zip_new_members=(lambda f: sorted(f.items())) if zip_new else None)

    def _direct_t0_fail(self, code, out, labs):
        self.assertEqual(code, 1, out); self.assertIn("OVERALL FAIL", out)
        self.assertNotIn(" X0 ", out); self.assertNotIn("Traceback", out); self.assertNotIn("could not complete", out)
        for lab in labs: self.assertEqual(verdict(out, "T0", lab), "FAIL", f"T0[{lab}]\n{out}")
        for lab in {"NEW", "BASE"} - set(labs): self.assertEqual(verdict(out, "T0", lab), "PASS")
        self.assertIn("status OK without valid source identity ['value']", out)

    def test_extreme_integers_in_a_checker_run(self):
        for v in (10**309, -(10**309)):
            for labs in self.MODES:
                with self.subTest(v="10**309" if v > 0 else "-(10**309)", mode="+".join(labs)):
                    code, out = self._run(lambda p, lab, v=v: stg(p, lab)["normalization"]["normalized"]["metrics"]["revenue"].update(value=v), labs)
                    self._direct_t0_fail(code, out, labs)
                    self.assertNotIn(str(abs(v))[:40], out)          # the value itself is never printed

    def test_extreme_integer_serialized_in_json_artifact(self):
        """The fixture writes real JSON files (and a real ZIP for NEW): the 310-digit literal is parsed back as an int."""
        v = 10**309
        literal = json.dumps({"value": v})
        self.assertIn("1" + "0" * 309, literal); self.assertEqual(json.loads(literal)["value"], v)
        for zip_new in (False, True):
            with self.subTest(input="zip" if zip_new else "directory"):
                code, out = self._run(lambda p, lab: stg(p, lab)["normalization"]["normalized"]["metrics"]["revenue"].update(value=v),
                                      ("NEW", "BASE"), zip_new=zip_new)
                self._direct_t0_fail(code, out, ("NEW", "BASE"))

    def test_large_finite_float_representable_integer_passes(self):
        code, out = self._run(lambda p, lab: stg(p, lab)["normalization"]["normalized"]["metrics"]["revenue"].update(value=10**308), ("NEW", "BASE"))
        self.assertEqual(verdict(out, "T0", "NEW"), "PASS", out); self.assertNotIn(" X0 ", out)

    def test_extreme_integer_in_history_and_composite(self):
        def hist(p, lab):
            stg(p, lab)["annual_history"] = {"status": "OK", "history": {"revenue": [
                {"accn": "0000000001-25-000010", "end": "2024-12-31", "filed": "2025-02-01", "val": -(10**309)}]}}
        def comp(p, lab):
            stg(p, lab)["normalization"]["normalized"]["metrics"]["total_debt"]["value"] = 10**309
        for label, fn, text in (("history val", hist, "invalid source identity ['val']"),
                                ("composite value", comp, "status OK composite without a finite value")):
            with self.subTest(case=label):
                code, out = self._run(fn, ("NEW", "BASE"))
                self.assertEqual(code, 1); self.assertNotIn(" X0 ", out); self.assertIn(text, out)
                self.assertEqual(verdict(out, "T0", "NEW"), "FAIL"); self.assertEqual(verdict(out, "T0", "BASE"), "FAIL")


# ---------------------------------------------------------------- v2.4: D2 migration allowance (STEP 24.3 A-0)
INV_P = "Previous value must be greater than zero for conventional YoY calculation."
MIG = [("AAPL", "fcf_yoy", "NONPOSITIVE_PRIOR_BASE"), ("AAPL", "operating_income_yoy", "ZERO_PRIOR_BASE"), ("LLY", "fcf_yoy", "NONPOSITIVE_CURRENT")]


def mig_profile(entries=MIG, **binding_override):
    prof = copy.deepcopy(PROFILE)
    b = {"evaluation_date": DATE, "base_github_run_id": RUN_B, "base_github_sha": SHA_B, "new_github_run_id": RUN_N, "new_github_sha": SHA_N}
    b.update(binding_override)
    prof["allowed_added_paths"] = {"migration_id": "TEST_A1_REASON_CODE", "binding": b, "value_set": "GROWTH_REASON_CODES",
                                   "paths": [{"ticker": t, "path": f"/stages/growth/growth/components/{m}/reason_code"} for t, m, _ in entries]}
    prof["diff_classes"] = {"GE": ["RUN_METADATA", "GOVERNANCE_MARKER"], "AAPL": ["RUN_METADATA", "FRAME_METADATA_ONLY", "ALLOWED_ADDITION"],
                            "LLY": ["RUN_METADATA", "ALLOWED_ADDITION"], "*": ["RUN_METADATA"]}
    return prof


def mig_pair(entries=MIG, add=True):
    """INVALID components in BASE and NEW; NEW additionally carries reason_code (the A-1 change)."""
    p = Pair()
    for t, m, code in MIG:
        for lab in ("BASE", "NEW"):
            p.res[lab][t]["stages"]["growth"]["growth"]["components"][m] = {"status": "INVALID", "metric": m, "value": None, "reason": INV_P}
    if add:
        for t, m, code in entries:
            p.res["NEW"][t]["stages"]["growth"]["growth"]["components"][m]["reason_code"] = code
    return p


def comp(p, lab, t, m): return p.res[lab][t]["stages"]["growth"]["growth"]["components"][m]


class MigrationAllowanceV24(unittest.TestCase):
    def test_version_is_current(self):
        self.assertEqual(ck.VERSION, "checker_v2.14")            # GCD_V1 migration (explicit revision; was v2.13)

    def test_exact_expected_additions_pass(self):
        code, out = run_pair(mig_pair(), profile=mig_profile())
        self.assertEqual(verdict(out, "D2"), "PASS", out)
        self.assertIn("allowed additions 3/3", out)
        self.assertEqual(code, 0, out)

    def test_unexpected_addition_fails(self):
        p = mig_pair(); comp(p, "NEW", "LLY", "fcf_yoy")["extra_flag"] = "X"
        code, out = run_pair(p, profile=mig_profile())
        self.assertEqual(verdict(out, "D2"), "FAIL"); self.assertEqual(code, 1)

    def test_unexpected_reason_code_on_unlisted_component_fails(self):
        p = mig_pair(); comp(p, "BASE", "LLY", "operating_income_yoy").update(status="INVALID")
        comp(p, "NEW", "LLY", "operating_income_yoy").update(status="INVALID", reason_code="NONPOSITIVE_PRIOR_BASE")
        code, out = run_pair(p, profile=mig_profile())
        self.assertEqual(verdict(out, "D2"), "FAIL")

    def test_expected_path_missing_fails(self):
        p = mig_pair(); comp(p, "NEW", "LLY", "fcf_yoy").pop("reason_code")
        code, out = run_pair(p, profile=mig_profile())
        self.assertEqual(verdict(out, "D2"), "FAIL"); self.assertIn("expected addition(s) not found", out)

    def test_field_deletion_fails(self):
        p = mig_pair(); comp(p, "NEW", "AAPL", "fcf_yoy").pop("reason")
        code, out = run_pair(p, profile=mig_profile())
        self.assertEqual(verdict(out, "D2"), "FAIL")

    def test_existing_value_change_fails(self):
        p = mig_pair(); comp(p, "NEW", "AAPL", "fcf_yoy")["reason"] = "Reworded message."
        code, out = run_pair(p, profile=mig_profile())
        self.assertEqual(verdict(out, "D2"), "FAIL")

    def test_reason_code_value_change_is_not_an_addition(self):
        p = mig_pair(); comp(p, "BASE", "AAPL", "fcf_yoy")["reason_code"] = "NONPOSITIVE_CURRENT"   # present in BASE already
        code, out = run_pair(p, profile=mig_profile())
        self.assertEqual(verdict(out, "D2"), "FAIL")

    def test_unregistered_reason_code_fails(self):
        p = mig_pair(); comp(p, "NEW", "LLY", "fcf_yoy")["reason_code"] = "SOMETHING_NEW"
        code, out = run_pair(p, profile=mig_profile())
        self.assertEqual(verdict(out, "D2"), "FAIL")

    def test_non_string_reason_code_fails(self):
        p = mig_pair(); comp(p, "NEW", "LLY", "fcf_yoy")["reason_code"] = ["NONPOSITIVE_CURRENT"]
        code, out = run_pair(p, profile=mig_profile())
        self.assertEqual(verdict(out, "D2"), "FAIL")

    def test_addition_on_non_invalid_component_fails(self):
        p = mig_pair()
        for lab in ("BASE", "NEW"): comp(p, lab, "LLY", "fcf_yoy").update(status="OK", value=0.1)
        code, out = run_pair(p, profile=mig_profile())
        self.assertEqual(verdict(out, "D2"), "FAIL")

    def test_profile_not_bound_to_pair_fails(self):
        for k, v in (("new_github_run_id", "999"), ("base_github_sha", "c" * 40), ("evaluation_date", "2026-11-04")):
            with self.subTest(k=k):
                code, out = run_pair(mig_pair(), profile=mig_profile(**{k: v}))
                self.assertEqual(verdict(out, "D2"), "FAIL"); self.assertIn("not bound to this BASE/NEW pair", out)

    def test_no_profile_keeps_v23_d2(self):
        code, out = run_pair(mig_pair(), profile=None)
        self.assertEqual(verdict(out, "D2"), "FAIL"); self.assertIn("D2 ticker JSON: no data change (same evaluation date)", out)

    def test_profile_without_allowance_keeps_v23_d2(self):
        prof = mig_profile(); prof.pop("allowed_added_paths")
        code, out = run_pair(mig_pair(), profile=prof)
        self.assertEqual(verdict(out, "D2"), "FAIL"); self.assertNotIn("ALLOWED_ADDITION", out.split("D5")[0])

    def test_clean_pair_with_allowance_but_no_additions_fails(self):
        code, out = run_pair(mig_pair(add=False), profile=mig_profile())
        self.assertEqual(verdict(out, "D2"), "FAIL"); self.assertIn("expected addition(s) not found", out)

    def test_malformed_allowance_is_input_error(self):
        bad_paths = ["/stages/growth/growth/components/*/reason_code", "/stages/growth/growth/components/fcf_yoy",
                     "/stages/growth/growth/components/fcf_yoy/reason", "/stages/growth/growth/components/fcf_yoy/reason_code/x",
                     "/stages/derived_metrics/derived/derived_metrics/fcf/reason_code", "/stages/growth/growth/components/ebitda_yoy/reason_code"]
        for pa in bad_paths:
            with self.subTest(path=pa):
                prof = mig_profile(); prof["allowed_added_paths"]["paths"][0]["path"] = pa
                code, out = run_pair(mig_pair(), profile=prof)
                self.assertEqual(code, 3, out)
        mutations = [lambda a: a.pop("binding"), lambda a: a.update(value_set="ANY"), lambda a: a.update(paths=[]),
                     lambda a: a["paths"].append(dict(a["paths"][0])), lambda a: a.update(extra=1), lambda a: a.update(migration_id=""),
                     lambda a: a["binding"].update(new_github_sha="abc"), lambda a: a["paths"].__setitem__(0, {"ticker": "AAPL"}),
                     lambda a: a["paths"].__setitem__(0, {"ticker": "aapl", "path": "/stages/growth/growth/components/fcf_yoy/reason_code"})]
        for i, mut in enumerate(mutations):
            with self.subTest(mutation=i):
                prof = mig_profile(); mut(prof["allowed_added_paths"])
                code, out = run_pair(mig_pair(), profile=prof)
                self.assertEqual(code, 3, out)

    def test_unhashable_value_set_is_input_error_not_crash(self):
        for bad in ([], {}):
            with self.subTest(value_set=bad):
                prof = mig_profile(); prof["allowed_added_paths"]["value_set"] = bad
                code, out = run_pair(mig_pair(), profile=prof)
                self.assertEqual(code, 3, out); self.assertIn("[INPUT ERROR]", out); self.assertIn("value_set", out)
                self.assertNotIn("Traceback", out); self.assertNotIn("TypeError", out); self.assertNotIn("could not complete", out)
                with self.assertRaises(ck.InputError):
                    with tempfile.TemporaryDirectory() as tmp:
                        fn = os.path.join(tmp, "profile.json")
                        with open(fn, "w", encoding="utf-8") as fh: json.dump(prof, fh)
                        ck.load_profile(fn)

    def test_allowance_values_are_the_registered_set(self):
        self.assertEqual(ck.ALLOWANCE_VALUE_SETS["GROWTH_REASON_CODES"], ck.GROWTH_REASON_CODES)
        self.assertEqual(len(ck.GROWTH_REASON_CODES), 9)         # STEP 24.6-N P1: + SAME_FILING_COMPARATIVE_UNAVAILABLE (explicit revision)

    def test_c3_accepts_only_the_allowed_coverage_shift(self):
        code, out = run_pair(mig_pair(), profile=mig_profile())
        self.assertEqual(verdict(out, "C3"), "PASS", out); self.assertIn("3 accepted allowance addition(s)", out)
        p = mig_pair(); comp(p, "NEW", "AAPL", "fcf_yoy")["status"] = "MISSING"          # extra coverage shift
        code, out = run_pair(p, profile=mig_profile())
        self.assertEqual(verdict(out, "C3"), "FAIL"); self.assertEqual(verdict(out, "D2"), "FAIL")

    def test_without_allowance_c3_still_fails_on_reason_code_shift(self):
        prof = mig_profile(); prof.pop("allowed_added_paths")
        code, out = run_pair(mig_pair(), profile=prof)
        self.assertEqual(verdict(out, "C3"), "FAIL")

    def test_empty_container_reason_code_fails_without_crash(self):
        for bad in ([], {}, None, 7, True):
            with self.subTest(value=bad):
                p = mig_pair(); comp(p, "NEW", "LLY", "fcf_yoy")["reason_code"] = bad
                code, out = run_pair(p, profile=mig_profile())
                self.assertEqual(verdict(out, "D2"), "FAIL", out); self.assertNotIn(" X0 ", out)



# ---------------------------------------------------------------- v2.5: expected_patch (STEP 24.4 P0)
P25_MIG = "STEP24_4_NEGATIVE_PRIOR_BASE"
P25_PROFILE = {"profile_version": 1, "name": "P25",
               "applies_to": {"evaluation_date": DATE,
                              "base": {"github_run_id": RUN_B, "github_sha": SHA_B, "governance_policy_version": ck.POLICY_V1},
                              "new": {"github_run_id": RUN_N, "github_sha": SHA_N, "governance_policy_version": ck.POLICY_V1}}}
P25_BIND = {"evaluation_date": DATE, "base_github_run_id": RUN_B, "base_github_sha": SHA_B, "new_github_run_id": RUN_N, "new_github_sha": SHA_N}
INV_TEXT = "Previous value must be greater than zero for conventional YoY calculation."
LIM_TEXT = "YoY growth is not defined when the prior-year comparable-quarter value is not positive."
ABS = {"$absent": True}
G = "/stages/growth/growth"
OPI = f"{G}/components/operating_income_yoy"


D9_STRICT = "D9 coverage.json: no change outside the C1/C3-delegated stage blocks (same evaluation date)"


def p25_pair(change=True):
    """Same-policy BASE/NEW pair; AAPL carries a realistic Growth block. With change=True NEW applies the STEP 24.4
    policy to AAPL operating_income_yoy (OK -> INVALID) together with its full cascade."""
    p = Pair()
    for lab in ("BASE",):
        g = p.res[lab]["AAPL"]["stages"]["growth"]["growth"]
        g["components"]["operating_income_yoy"] = {"status": "OK", "metric": "operating_income_yoy", "value": -0.067742147,
                                                   "source": ["historical", "quarterly"], "current_period_end": "2026-09-30",
                                                   "previous_period_end": "2025-09-30", "stars": 1}
        g["components"]["revenue_yoy"] = {"status": "OK", "metric": "revenue_yoy", "value": 0.2314, "stars": 5}
        g["growth"] = {"status": "OK", "score": 3.0, "stars": 3, "available_components": 3, "valid_components": 3,
                       "total_components": 5, "coverage": 0.6}
        g["warnings"] = ["revenue_operating_income_divergence"]
        g["limitations"] = {}
        p.res[lab]["AAPL"]["stages"]["data_sufficiency"]["sufficiency"]["operating_income_yoy"] = {
            "metric": "operating_income_yoy", "calculation_status": "OK", "reason_code": None, "detail": None}
    p.res["NEW"] = copy.deepcopy(p.res["BASE"]); p.policy["NEW"] = ck.POLICY_V1; p.raw["NEW"] = copy.deepcopy(p.raw["BASE"])
    if change:
        g = p.res["NEW"]["AAPL"]["stages"]["growth"]["growth"]
        g["components"]["operating_income_yoy"] = {"status": "INVALID", "metric": "operating_income_yoy", "value": None,
                                                   "reason": INV_TEXT, "reason_code": "NONPOSITIVE_PRIOR_BASE", "stars": None}
        g["growth"] = {"status": "MISSING", "score": None, "stars": None, "available_components": 2, "valid_components": 2,
                       "total_components": 5, "coverage": 0.4}
        g["warnings"] = []
        g["limitations"] = {"operating_income_yoy": LIM_TEXT}
        p.res["NEW"]["AAPL"]["stages"]["data_sufficiency"]["sufficiency"]["operating_income_yoy"].update(
            calculation_status="INVALID", detail=INV_TEXT)
    return p


def p25_entries(p):
    """Every leaf difference of the pair as patch entries (test oracle; the real generator never reads NEW)."""
    out = []
    docs = [(f"{t}.json", p.res["BASE"][t], p.res["NEW"][t]) for t in p.tickers]
    docs.append(("coverage.json", json.loads(p.files("BASE")["coverage.json"]), json.loads(p.files("NEW")["coverage.json"])))
    for f, a, b in docs:
        fa, fb = ck.flat(a), ck.flat(b)
        for path in sorted(set(fa) | set(fb)):
            if path in (ck.COVERAGE_RUN_TS_PATHS if f == "coverage.json" else ck.TICKER_RUN_TS_PATHS): continue   # v2.8: exact paths
            va, vb = fa.get(path, ABS), fb.get(path, ABS)
            if ck.same_leaf(va, vb): continue
            op = "add" if va is ABS else ("remove" if vb is ABS else "replace")
            out.append({"file": f, "path": path, "op": op, "base": copy.deepcopy(va), "new": copy.deepcopy(vb)})
    return out


def p25_profile(entries, **bind):
    prof = copy.deepcopy(P25_PROFILE)
    prof["expected_patch"] = {"migration_id": P25_MIG, "binding": dict(P25_BIND, **bind), "entries": copy.deepcopy(entries)}
    return prof


class ExpectedPatchV25(unittest.TestCase):
    def setUp(self):
        self.p = p25_pair(); self.E = p25_entries(self.p)

    def _run(self, entries=None, p=None, **bind):
        return run_pair(p or self.p, profile=p25_profile(self.E if entries is None else entries, **bind))

    # -- positive path
    def test_oracle_covers_the_full_cascade(self):
        paths = {(e["file"], e["path"]) for e in self.E}
        for leaf in (f"{OPI}/status", f"{OPI}/value", f"{OPI}/stars", f"{OPI}/reason", f"{OPI}/reason_code", f"{OPI}/source[0]",
                     f"{OPI}/current_period_end", f"{G}/growth/score", f"{G}/growth/valid_components", f"{G}/warnings[0]", f"{G}/warnings",
                     f"{G}/limitations", f"{G}/limitations/operating_income_yoy",
                     "/stages/data_sufficiency/sufficiency/operating_income_yoy/calculation_status"):
            self.assertIn(("AAPL.json", leaf), paths)
        self.assertTrue(any(f == "coverage.json" for f, _ in paths))

    def test_exact_patch_passes_d2_d9_c3(self):
        code, out = self._run()
        self.assertEqual(code, 0, out)
        for c in ("D2", "D9", "C3", "P0"): self.assertEqual(verdict(out, c), "PASS", out)
        self.assertIn(f"expected_patch {P25_MIG}", out); self.assertIn("EXPECTED_PATCH", out)

    def test_diff_classes_profile_accepts_expected_patch_class(self):
        prof = p25_profile(self.E); prof["diff_classes"] = {"AAPL": ["EXPECTED_PATCH"], "*": []}
        code, out = run_pair(self.p, profile=prof)
        self.assertEqual(verdict(out, "D6"), "PASS", out)

    # -- regression: no expected_patch -> v2.3 / v2.4 behaviour
    def test_without_patch_the_change_fails_like_v23(self):
        code, out = run_pair(self.p, profile=P25_PROFILE)
        self.assertEqual(verdict(out, "D2"), "FAIL"); self.assertEqual(verdict(out, "C3"), "FAIL")
        # v2.7 (explicit revision): without expected_patch D9 now runs in its strict form. The change lives only in the
        # delegated growth block, so strict D9 PASSes and C3 / D2 still FAIL it (was: no D9 line at all)
        self.assertIn("D2 ticker JSON: no data change (same evaluation date)", out); self.assertEqual(verdict(out, "D9"), "PASS", out)
        self.assertIn(D9_STRICT, out); self.assertNotIn("except expected_patch", out)
        code, out = run_pair(self.p, profile=None)
        self.assertEqual(verdict(out, "D2"), "FAIL"); self.assertEqual(verdict(out, "C3"), "FAIL"); self.assertIn(D9_STRICT, out)

    def test_without_patch_clean_pair_output_has_no_v25_lines(self):
        code, out = run_pair(p25_pair(change=False), profile=P25_PROFILE)
        # v2.7 (explicit revision): the strict D9 line is present and PASSes (was: no D9 line)
        self.assertEqual(code, 0, out); self.assertNotIn("expected_patch", out)
        self.assertEqual(verdict(out, "D9"), "PASS", out); self.assertIn(D9_STRICT, out)

    def test_v24_allowance_untouched(self):
        code, out = run_pair(mig_pair(), profile=mig_profile())
        # v2.7 (explicit revision): allowance mode now also runs strict D9 (was: no D9 line); C3 still governs growth
        self.assertEqual(verdict(out, "D2"), "PASS", out); self.assertEqual(verdict(out, "C3"), "PASS", out)
        self.assertEqual(verdict(out, "D9"), "PASS", out); self.assertIn(D9_STRICT, out)

    # -- binding
    def test_binding_mismatch_fails(self):
        for k, v in (("evaluation_date", "2026-11-04"), ("base_github_run_id", "999"), ("new_github_run_id", "998"),
                     ("base_github_sha", "c" * 40), ("new_github_sha", "d" * 40)):
            with self.subTest(binding=k):
                code, out = self._run(**{k: v})
                self.assertEqual(code, 1, out); self.assertEqual(verdict(out, "D2"), "FAIL"); self.assertEqual(verdict(out, "D9"), "FAIL")
                self.assertIn("not bound to this BASE/NEW pair", out)

    # -- value mismatches
    def _mut(self, path, f="AAPL.json", **kv):
        E = copy.deepcopy(self.E)
        e = next(x for x in E if x["file"] == f and x["path"] == path); e.update(kv)
        return E

    def test_base_value_mismatch_fails(self):
        code, out = self._run(self._mut(f"{OPI}/value", base=-0.5))
        self.assertEqual(code, 1); self.assertEqual(verdict(out, "D2"), "FAIL"); self.assertIn("BASE leaf differs", out)

    def test_new_value_mismatch_fails(self):
        code, out = self._run(self._mut(f"{G}/growth/valid_components", new=1))
        self.assertEqual(code, 1); self.assertIn("NEW leaf differs", out); self.assertEqual(verdict(out, "D2"), "FAIL")

    def test_coverage_value_mismatch_fails_d9(self):
        cov = next(e for e in self.E if e["file"] == "coverage.json" and e["op"] == "replace")
        code, out = self._run(self._mut(cov["path"], f="coverage.json", new=cov["new"] + 5))
        self.assertEqual(code, 1); self.assertEqual(verdict(out, "D9"), "FAIL")

    def test_type_strict_values(self):
        for path, field, val in ((f"{G}/growth/valid_components", "new", 2.0), (f"{G}/growth/score", "base", 3),
                                 (f"{G}/growth/stars", "base", True), (f"{OPI}/reason_code", "new", None)):
            with self.subTest(path=path, val=val):
                code, out = self._run(self._mut(path, **{field: val}))
                self.assertEqual(code, 1, out); self.assertEqual(verdict(out, "D2"), "FAIL")

    # -- unregistered / unrealized changes
    def test_unregistered_ticker_change_fails(self):
        p = p25_pair(); p.res["NEW"]["AAPL"]["stages"]["growth"]["growth"]["components"]["revenue_yoy"]["value"] = 0.3
        code, out = run_pair(p, profile=p25_profile(self.E))
        self.assertEqual(code, 1); self.assertEqual(verdict(out, "D2"), "FAIL"); self.assertIn("revenue_yoy/value", out)

    def test_unregistered_other_ticker_change_fails(self):
        p = p25_pair(); p.res["NEW"]["LLY"]["stages"]["growth"]["growth"]["components"]["fcf_yoy"]["value"] = 0.9
        code, out = run_pair(p, profile=p25_profile(self.E))
        self.assertEqual(code, 1); self.assertEqual(verdict(out, "D2"), "FAIL")

    def test_omitted_entry_fails(self):
        for drop in (f"{OPI}/reason_code", f"{G}/warnings[0]", "/stages/data_sufficiency/sufficiency/operating_income_yoy/detail"):
            with self.subTest(drop=drop):
                code, out = self._run([e for e in self.E if e["path"] != drop])
                self.assertEqual(code, 1); self.assertEqual(verdict(out, "D2"), "FAIL")

    def test_omitted_coverage_entry_fails_d9(self):
        cov = [e for e in self.E if e["file"] == "coverage.json"]
        code, out = self._run([e for e in self.E if e is not cov[0]])
        self.assertEqual(code, 1); self.assertEqual(verdict(out, "D9"), "FAIL"); self.assertIn("unregistered coverage", out)

    def test_registered_change_that_did_not_happen_fails(self):
        code, out = run_pair(p25_pair(change=False), profile=p25_profile(self.E))
        self.assertEqual(code, 1); self.assertEqual(verdict(out, "D2"), "FAIL"); self.assertEqual(verdict(out, "D9"), "FAIL")

    def test_partial_implementation_fails(self):
        p = p25_pair(); p.res["NEW"]["AAPL"]["stages"]["growth"]["growth"]["warnings"] = ["revenue_operating_income_divergence"]
        code, out = run_pair(p, profile=p25_profile(self.E))
        self.assertEqual(code, 1); self.assertEqual(verdict(out, "D2"), "FAIL")

    # -- ABSENT vs null
    def test_absent_is_not_null(self):
        code, out = self._run(self._mut(f"{OPI}/reason_code", base=None, op="replace"))
        self.assertEqual(code, 1, out); self.assertIn("BASE leaf differs", out)
        p = p25_pair(); p.res["NEW"]["AAPL"]["stages"]["growth"]["growth"]["components"]["operating_income_yoy"]["source"] = None
        code, out = run_pair(p, profile=p25_profile(self.E))
        self.assertEqual(code, 1); self.assertEqual(verdict(out, "D2"), "FAIL")

    def test_add_declared_but_leaf_already_in_base_fails(self):
        p = p25_pair()
        p.res["BASE"]["AAPL"]["stages"]["growth"]["growth"]["components"]["operating_income_yoy"]["reason_code"] = "NONPOSITIVE_PRIOR_BASE"
        code, out = run_pair(p, profile=p25_profile(self.E))
        self.assertEqual(code, 1); self.assertIn("BASE leaf differs", out)

    # -- governance / scope at runtime
    def test_governed_ticker_cannot_be_patched(self):
        E = copy.deepcopy(self.E) + [{"file": "GE.json", "path": f"{G}/growth/score", "op": "replace", "base": 1.0, "new": 2.0}]
        p = p25_pair()
        p.res["BASE"]["GE"]["stages"]["growth"]["growth"]["growth"]["score"] = 1.0
        p.res["NEW"]["GE"]["stages"]["growth"]["growth"]["growth"]["score"] = 2.0
        code, out = run_pair(p, profile=p25_profile(E))
        self.assertEqual(code, 1); self.assertIn("governed ticker", out)

    def test_unknown_ticker_entry_fails(self):
        E = copy.deepcopy(self.E) + [{"file": "ZZZ.json", "path": f"{G}/growth/score", "op": "replace", "base": 1.0, "new": 2.0}]
        code, out = self._run(E)
        self.assertEqual(code, 1); self.assertIn("ZZZ: not an OK ticker", out)

    # -- structural input errors (exit 3)
    def _exit3(self, entries=None, mutate=None):
        prof = p25_profile(self.E if entries is None else entries)
        if mutate: mutate(prof)
        code, out = run_pair(self.p, profile=prof)
        self.assertEqual(code, 3, out); self.assertIn("[INPUT ERROR]", out)
        self.assertNotIn("Traceback", out); self.assertNotIn("could not complete", out)

    def test_paths_outside_the_migration_allowlist_are_input_errors(self):
        bad = [("AAPL.json", f"{G}/components/eps_yoy/status"), ("AAPL.json", f"{G}/components/fcf_yoy/value"),
               ("AAPL.json", f"{G}/components/revenue_cagr_3y/status"), ("AAPL.json", OPI),
               ("AAPL.json", f"{G}/components"), ("AAPL.json", f"{G}/growth"), ("AAPL.json", f"{OPI}/*"),
               ("AAPL.json", f"{G}/components/*/status"), ("AAPL.json", "/stages/derived_metrics/derived/derived_metrics/fcf/value"),
               ("AAPL.json", "/stages/data_sufficiency/sufficiency/operating_income_yoy/reason_code"),
               ("AAPL.json", "/stages/data_sufficiency/sufficiency/eps_yoy/calculation_status"), ("AAPL.json", f"{G}/warnings[3]"),
               ("AAPL.json", f"{OPI}/status/x"), ("AAPL.json", f"{OPI}/status "), ("AAPL.json", f"{OPI}/status\n"), ("AAPL.json", f"{OPI}/source[2]"),
               ("AAPL.json", "/stages/growth/status"), ("summary.json", "/generated_at_utc"), ("aapl.json", f"{OPI}/status"),
               ("AAPL", f"{OPI}/status"), ("../AAPL.json", f"{OPI}/status"),
               ("coverage.json", "/growth/components/eps_yoy/by_status/OK"), ("coverage.json", "/normalized_metrics/revenue"),
               ("coverage.json", "/growth/components/operating_income_yoy/by_reason_code/ZERO_PRIOR_BASE"),
               ("coverage.json", "/growth/components/operating_income_yoy/by_status"), ("coverage.json", f"{OPI}/status"),
               ("AAPL.json", "/growth/aggregate_status_counts/OK")]
        for f, pa in bad:
            with self.subTest(file=f, path=pa):
                self._exit3([{"file": f, "path": pa, "op": "replace", "base": 1, "new": 2}])

    def test_malformed_structure_is_input_error(self):
        e0 = {"file": "AAPL.json", "path": f"{OPI}/stars", "op": "replace", "base": 1, "new": 2}
        cases = {
            "unknown migration": lambda pr: pr["expected_patch"].update(migration_id="OTHER"),
            "migration list": lambda pr: pr["expected_patch"].update(migration_id=[]),
            "migration dict": lambda pr: pr["expected_patch"].update(migration_id={}),
            "extra key": lambda pr: pr["expected_patch"].update(extra=1),
            "missing key": lambda pr: pr["expected_patch"].pop("entries"),
            "not a dict": lambda pr: pr.update(expected_patch=[]),
            "entries empty": lambda pr: pr["expected_patch"].update(entries=[]),
            "entries dict": lambda pr: pr["expected_patch"].update(entries={}),
            "binding missing key": lambda pr: pr["expected_patch"]["binding"].pop("new_github_sha"),
            "binding short sha": lambda pr: pr["expected_patch"]["binding"].update(base_github_sha="abc"),
            "binding bad date": lambda pr: pr["expected_patch"]["binding"].update(evaluation_date="2026-13-01"),
            "binding run id": lambda pr: pr["expected_patch"]["binding"].update(new_github_run_id=5),
            "combined with v2.4": lambda pr: pr.update(allowed_added_paths=mig_profile()["allowed_added_paths"]),
            "entry extra key": lambda pr: pr["expected_patch"].update(entries=[dict(e0, extra=1)]),
            "entry missing new": lambda pr: pr["expected_patch"].update(entries=[{k: v for k, v in e0.items() if k != "new"}]),
            "entry not dict": lambda pr: pr["expected_patch"].update(entries=["x"]),
            "file list": lambda pr: pr["expected_patch"].update(entries=[dict(e0, file=[])]),
            "path dict": lambda pr: pr["expected_patch"].update(entries=[dict(e0, path={})]),
            "bad op": lambda pr: pr["expected_patch"].update(entries=[dict(e0, op="move")]),
            "op list": lambda pr: pr["expected_patch"].update(entries=[dict(e0, op=[])]),
            "add with base present": lambda pr: pr["expected_patch"].update(entries=[dict(e0, op="add")]),
            "add with new absent": lambda pr: pr["expected_patch"].update(entries=[dict(e0, op="add", base=ABS, new=ABS)]),
            "remove with new present": lambda pr: pr["expected_patch"].update(entries=[dict(e0, op="remove")]),
            "remove with base absent": lambda pr: pr["expected_patch"].update(entries=[dict(e0, op="remove", base=ABS, new=ABS)]),
            "replace with absent": lambda pr: pr["expected_patch"].update(entries=[dict(e0, new=ABS)]),
            "replace identical": lambda pr: pr["expected_patch"].update(entries=[dict(e0, new=1)]),
            "non-empty object value": lambda pr: pr["expected_patch"].update(entries=[dict(e0, new={"status": "INVALID"})]),
            "non-empty list value": lambda pr: pr["expected_patch"].update(entries=[dict(e0, new=[1])]),
            "empty container at scalar path": lambda pr: pr["expected_patch"].update(entries=[dict(e0, new={})]),
            "scalar at container path": lambda pr: pr["expected_patch"].update(entries=[dict(e0, path=f"{G}/warnings", op="replace", base=[], new="x")]),
            "wrong container type": lambda pr: pr["expected_patch"].update(entries=[dict(e0, path=f"{G}/warnings", op="add", base=ABS, new={})]),
            "non-finite": lambda pr: pr["expected_patch"].update(entries=[dict(e0, new=float("nan"))]),
            "absent tag int": lambda pr: pr["expected_patch"].update(entries=[dict(e0, op="add", base={"$absent": 1})]),
            "absent tag extra": lambda pr: pr["expected_patch"].update(entries=[dict(e0, op="add", base={"$absent": True, "x": 1})]),
            "absent tag false": lambda pr: pr["expected_patch"].update(entries=[dict(e0, op="add", base={"$absent": False})]),
            "duplicate": lambda pr: pr["expected_patch"].update(entries=[e0, dict(e0)]),
            "nested parent/child (scalar parent)": lambda pr: pr["expected_patch"].update(entries=[
                dict(e0, path=f"{G}/limitations", op="replace", base={}, new={}),
                {"file": "AAPL.json", "path": f"{G}/limitations/operating_income_yoy", "op": "add", "base": ABS, "new": "t"}]),
            "container add with child add": lambda pr: pr["expected_patch"].update(entries=[
                {"file": "AAPL.json", "path": f"{G}/warnings", "op": "add", "base": ABS, "new": []},
                {"file": "AAPL.json", "path": f"{G}/warnings[0]", "op": "add", "base": ABS, "new": "w"}]),
            "container replace with child": lambda pr: pr["expected_patch"].update(entries=[
                {"file": "AAPL.json", "path": f"{G}/limitations", "op": "remove", "base": {}, "new": ABS},
                {"file": "AAPL.json", "path": f"{G}/limitations/operating_income_yoy", "op": "remove", "base": "t", "new": ABS}]),
        }
        for name, mut in cases.items():
            with self.subTest(case=name):
                self._exit3(mutate=mut)

    def test_emptiness_pairs_are_the_only_allowed_overlap(self):
        names = {(e["path"], e["op"]) for e in self.E if e["file"] == "AAPL.json"}
        self.assertIn((f"{G}/warnings", "add"), names); self.assertIn((f"{G}/warnings[0]", "remove"), names)
        self.assertIn((f"{G}/limitations", "remove"), names); self.assertIn((f"{G}/limitations/operating_income_yoy", "add"), names)
        self.assertEqual(ck.patch_problems({"migration_id": P25_MIG, "binding": P25_BIND, "entries": self.E}), [])

    def test_random_garbage_never_crashes(self):
        import random
        rnd = random.Random(24)
        pool = [None, True, 0, 1.5, "x", [], {}, [1], {"a": 1}, ABS, {"$absent": "yes"}, float("inf"), "AAPL.json", "add", P25_MIG]
        for i in range(300):
            entry = {k: rnd.choice(pool) for k in ("file", "path", "op", "base", "new")}
            pt = {"migration_id": rnd.choice(pool + [P25_MIG] * 3), "binding": rnd.choice([P25_BIND, pool[i % len(pool)]]),
                  "entries": rnd.choice([[entry], entry, [], [entry, entry]])}
            with self.subTest(i=i):
                probs = ck.patch_problems(pt)          # never raises
                self.assertTrue(probs, pt)

    # -- unflatten (C3 support)
    def test_unflatten_round_trips_and_rejects_inconsistency(self):
        for doc in (self.p.res["BASE"]["AAPL"], self.p.res["NEW"]["GE"], {"a": [], "b": {}, "c": [{"d": [1, {"e": None}]}]}):
            self.assertEqual(ck.unflatten(ck.flat(doc)), doc)
        for bad in ({"/a[1]": 1}, {"/a": {}, "/a/b": 1}, {"/a": 1, "/a/b": 2}, {"/a[0]": 1, "/a/b": 2}, {"": 1}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ck.unflatten(bad)

    def test_c3_uses_patched_base_only(self):
        p = p25_pair()
        p.res["NEW"]["LLY"]["stages"]["data_sufficiency"]["sufficiency"]["fcf_yoy"]["calculation_status"] = "INVALID"
        code, out = run_pair(p, profile=p25_profile(self.E))
        self.assertEqual(verdict(out, "C3"), "FAIL"); self.assertEqual(verdict(out, "D2"), "FAIL")

    def test_output_never_prints_patch_values(self):
        code, out = self._run(self._mut(f"{OPI}/reason", new="SECRET-VALUE-123"))
        self.assertNotIn("SECRET-VALUE-123", out)


# ---------------------------------------------------------------- STEP 24.6-N P0: same-filing comparative allowlist
N_MIG = "STEP24_6_N_SAME_FILING_COMPARATIVE"
EPS = f"{G}/components/eps_yoy"
N_UNAVAILABLE = "SAME_FILING_COMPARATIVE_UNAVAILABLE"


def n_eps(value, stars):
    return {"status": "OK", "metric": "eps_yoy", "value": value, "source": ["historical", "quarterly"],
            "current_period_end": "2026-09-30", "previous_period_end": "2025-09-30", "stars": stars}


def n_pair(mode="split"):
    """BASE: AAPL eps_yoy computed against a pre-split prior (1 star); LLY eps_yoy normal.
    NEW (STEP 24.6-N): every eps_yoy with a pair gains previous_value_basis.
      mode="split":       AAPL value/stars re-computed from the same-filing comparative (OK -> OK), score cascade.
      mode="failclosed":  AAPL comparative unavailable -> INVALID / SAME_FILING_COMPARATIVE_UNAVAILABLE (full cascade).
      mode="basis_only":  values unchanged everywhere, only the provenance leaf is added."""
    p = Pair()
    for t, comp_ in (("AAPL", n_eps(-0.8517887564, 1)), ("LLY", n_eps(0.1626409018, 4))):
        g = p.res["BASE"][t]["stages"]["growth"]["growth"]
        g["components"]["eps_yoy"] = comp_
        g["components"]["revenue_yoy"] = {"status": "OK", "metric": "revenue_yoy", "value": 0.1185, "stars": 4}
        g["components"]["operating_income_yoy"] = {"status": "OK", "metric": "operating_income_yoy", "value": 0.37, "stars": 5}
        g["growth"] = {"status": "OK", "score": 3.25, "stars": 3, "available_components": 3, "valid_components": 3,
                       "total_components": 5, "coverage": 0.6}
        g["warnings"] = []; g["limitations"] = {}
        p.res["BASE"][t]["stages"]["data_sufficiency"]["sufficiency"]["eps_yoy"] = {
            "metric": "eps_yoy", "calculation_status": "OK", "reason_code": None, "detail": None}
    p.res["NEW"] = copy.deepcopy(p.res["BASE"]); p.policy["NEW"] = ck.POLICY_V1; p.raw["NEW"] = copy.deepcopy(p.raw["BASE"])
    for t in ("AAPL", "LLY"):
        comp(p, "NEW", t, "eps_yoy")["previous_value_basis"] = "same_filing_comparative"
    a = p.res["NEW"]["AAPL"]["stages"]["growth"]["growth"]
    if mode == "split":
        a["components"]["eps_yoy"].update(value=0.4745762712, stars=5)
        a["growth"].update(score=4.25, stars=4)
    elif mode == "failclosed":
        a["components"]["eps_yoy"] = {"status": "INVALID", "metric": "eps_yoy", "value": None, "stars": None,
                                      "reason": "No same-filing comparative.", "reason_code": N_UNAVAILABLE,
                                      "previous_value_basis": "same_filing_comparative_missing"}
        a["growth"].update(status="MISSING", score=None, stars=None, available_components=2, valid_components=2, coverage=0.4)
        a["limitations"] = {"eps_yoy": "EPS growth requires positive current and prior-year comparable-quarter values."}
        p.res["NEW"]["AAPL"]["stages"]["data_sufficiency"]["sufficiency"]["eps_yoy"].update(
            calculation_status="INVALID", detail="No same-filing comparative.")
    return p


def n_profile(entries, mig=N_MIG):
    prof = copy.deepcopy(P25_PROFILE)
    prof["expected_patch"] = {"migration_id": mig, "binding": dict(P25_BIND), "entries": copy.deepcopy(entries)}
    return prof


class ExpectedPatchStep246N(unittest.TestCase):
    """STEP 24.6-N P0: allowlist only. The reason-code registry/mirror is deliberately unchanged here (N-P1)."""

    def _run(self, p, entries):
        return run_pair(p, profile=n_profile(entries))

    def test_registered_and_mirror_updated_with_production(self):
        self.assertIn(N_MIG, ck.PATCH_MIGRATIONS)
        # v2.9 (explicit revision): the registry gains P2_QUALITY_V02_STAGE; the two earlier migrations are unchanged
        # v2.12 (explicit revision): the registry gains F5_FY_LABEL_COLLISION; the earlier migrations are unchanged
        # v2.13 (explicit revision): the registry gains B2_HGD_V1_HISTORY_GAP; the earlier migrations are unchanged
        # v2.14 (explicit revision): the registry gains GCD_V1_GROWTH_COMPARABILITY; the earlier migrations are unchanged
        self.assertEqual(sorted(ck.PATCH_MIGRATIONS), sorted([P25_MIG, N_MIG, "P2_QUALITY_V02_STAGE", "F5_FY_LABEL_COLLISION",
                                                              "B2_HGD_V1_HISTORY_GAP", "GCD_V1_GROWTH_COMPARABILITY"]))
        # N-P1 (explicit revision of the N-P0 test): the mirror gains the code together with production growth.py
        self.assertIn(N_UNAVAILABLE, ck.GROWTH_REASON_CODES)
        self.assertEqual(len(ck.GROWTH_REASON_CODES), 9)

    def test_exact_patch_passes_for_each_mode(self):
        for mode in ("split", "failclosed", "basis_only"):
            with self.subTest(mode=mode):
                p = n_pair(mode); E = p25_entries(p)
                self.assertTrue(E)
                code, out = self._run(p, E)
                self.assertEqual(code, 0, out)
                for c in ("D2", "D9", "C3", "P0"): self.assertEqual(verdict(out, c), "PASS", out)
                self.assertIn(f"expected_patch {N_MIG}", out)

    def test_oracle_contents(self):
        paths = {(e["file"], e["path"], e["op"]) for e in p25_entries(n_pair("split"))}
        self.assertIn(("LLY.json", f"{EPS}/previous_value_basis", "add"), paths)
        self.assertIn(("AAPL.json", f"{EPS}/value", "replace"), paths)
        self.assertIn(("AAPL.json", f"{G}/growth/score", "replace"), paths)
        fc = {(e["file"], e["path"]) for e in p25_entries(n_pair("failclosed"))}
        for leaf in (f"{EPS}/current_period_end", f"{EPS}/source[0]", f"{EPS}/reason_code", f"{G}/limitations/eps_yoy",
                     "/stages/data_sufficiency/sufficiency/eps_yoy/calculation_status"):
            self.assertIn(("AAPL.json", leaf), fc)
        self.assertIn(("coverage.json", f"/growth/components/eps_yoy/by_reason_code/{N_UNAVAILABLE}"), fc)

    def test_unregistered_change_still_fails(self):
        p = n_pair("split"); E = [e for e in p25_entries(p) if not e["path"].endswith("/score")]
        code, out = self._run(p, E)
        self.assertEqual(verdict(out, "D2"), "FAIL", out)
        p = n_pair("split"); E = p25_entries(p)
        comp(p, "NEW", "AAPL", "eps_yoy")["previous_period_end"] = "2025-06-30"     # period moved, not registered
        code, out = self._run(p, E)
        self.assertEqual(verdict(out, "D2"), "FAIL", out)

    def test_paths_outside_the_n_allowlist_are_input_errors(self):
        bad = [("AAPL.json", f"{G}/components/operating_income_yoy/status"), ("AAPL.json", f"{G}/components/revenue_yoy/value"),
               ("AAPL.json", f"{G}/components/fcf_yoy/value"), ("AAPL.json", f"{G}/components/fcf_yoy/previous_value_basis"),
               ("AAPL.json", f"{G}/components/revenue_yoy/previous_value_basis"), ("AAPL.json", f"{EPS}/previous_value_basis/x"),
               ("AAPL.json", f"{EPS}/basis"), ("AAPL.json", f"{EPS}/source[2]"), ("AAPL.json", EPS), ("AAPL.json", f"{G}/limitations/fcf_yoy"),
               ("AAPL.json", "/stages/data_sufficiency/sufficiency/eps_yoy/reason_code"),
               ("AAPL.json", "/stages/data_sufficiency/sufficiency/fcf_yoy/detail"), ("AAPL.json", f"{G}/warnings[3]"),
               ("coverage.json", "/growth/components/operating_income_yoy/by_status/OK"),
               ("coverage.json", "/growth/components/eps_yoy/by_reason_code/NONPOSITIVE_CURRENT"),
               ("coverage.json", "/growth/components/eps_yoy/by_reason_code/OTHER_CODE"),
               ("coverage.json", "/growth/components/eps_yoy/by_status/MISSING"),
               ("coverage.json", "/data_sufficiency/fcf_yoy/by_calculation_status/OK"), ("summary.json", "/generated_at_utc")]
        p = n_pair("split")
        for f, pa in bad:
            with self.subTest(file=f, path=pa):
                code, out = self._run(p, [{"file": f, "path": pa, "op": "replace", "base": 1, "new": 2}])
                self.assertEqual(code, 3, out); self.assertIn("[INPUT ERROR]", out); self.assertNotIn("Traceback", out)

    def test_migrations_are_isolated(self):
        # the STEP 24.4 migration cannot register eps leaves, the N migration cannot register operating-income leaves
        p = n_pair("split")
        code, out = run_pair(p, profile=n_profile(p25_entries(p), mig=P25_MIG))
        self.assertEqual(code, 3, out)
        p4 = p25_pair()
        code, out = run_pair(p4, profile=n_profile(p25_entries(p4)))
        self.assertEqual(code, 3, out)

    def test_without_patch_the_n_change_fails_like_v23(self):
        code, out = run_pair(n_pair("basis_only"), profile=P25_PROFILE)
        # v2.7 (explicit revision): strict D9 runs and PASSes (ticker-only change); D2 still FAILs (was: no D9 line)
        self.assertEqual(verdict(out, "D2"), "FAIL", out); self.assertEqual(verdict(out, "D9"), "PASS", out); self.assertIn(D9_STRICT, out)



# ---------------------------------------------------------------- v2.6 (STEP 24.6-N P0b): governed component-scoped patch
def gov_pair(ge_change="basis"):
    """n_pair('basis_only') plus a GE (governed: withheld operating_income/cfo/capex) eps_yoy component and eps
    sufficiency in both runs. ge_change: 'basis' (NEW adds previous_value_basis), 'value' (value/stars move too),
    'sufficiency' (eps sufficiency detail moves too), None (GE unchanged)."""
    p = n_pair("basis_only")
    for lab in ("BASE", "NEW"):
        st = p.res[lab]["GE"]["stages"]
        st["growth"]["growth"]["components"]["eps_yoy"] = n_eps(0.0891089109, 3)
        st["data_sufficiency"]["sufficiency"]["eps_yoy"] = {"metric": "eps_yoy", "calculation_status": "OK",
                                                            "reason_code": None, "detail": None}
    ge = p.res["NEW"]["GE"]["stages"]
    if ge_change in ("basis", "value", "sufficiency"):
        ge["growth"]["growth"]["components"]["eps_yoy"]["previous_value_basis"] = "same_filing_comparative"
    if ge_change == "value":
        ge["growth"]["growth"]["components"]["eps_yoy"].update(value=0.2, stars=4)
    if ge_change == "sufficiency":
        ge["data_sufficiency"]["sufficiency"]["eps_yoy"]["detail"] = "changed detail"
    return p


def d5_classes(out):
    line = next(l for l in out.splitlines() if " D5 change classes per ticker" in l)
    return json.loads(line[line.index("{"):])


class GovernedComponentPatchV26(unittest.TestCase):
    """Governed tickers may carry ONLY component-scoped, independent-component leaves of a migration listed in
    GOVERNED_PATCH_SCOPE; everything else on a governed ticker stays rejected (fail closed), through patch() and D2."""

    def _run(self, p, entries, mig=N_MIG):
        return run_pair(p, profile=n_profile(entries, mig=mig))

    def _ge(self, e): return e["file"] == "GE.json"

    # -- positive
    def test_ge_eps_provenance_is_an_expected_patch(self):
        p = gov_pair("basis"); E = p25_entries(p)
        self.assertIn(("GE.json", f"{EPS}/previous_value_basis"), {(e["file"], e["path"]) for e in E})
        code, out = self._run(p, E)
        self.assertEqual(code, 0, out)
        for c in ("D2", "D9", "C3", "P0"): self.assertEqual(verdict(out, c), "PASS", out)
        self.assertEqual(d5_classes(out)["GE"].get("EXPECTED_PATCH"), 1, out)
        self.assertNotIn("DATA_CHANGE", d5_classes(out)["GE"])

    def test_ge_eps_value_and_stars_within_grammar(self):
        p = gov_pair("value"); E = p25_entries(p)
        code, out = self._run(p, E)
        self.assertEqual((code, verdict(out, "D2")), (0, "PASS"), out)
        self.assertEqual(d5_classes(out)["GE"].get("EXPECTED_PATCH"), 3, out)

    def test_ge_eps_sufficiency_leaf_within_grammar(self):
        p = gov_pair("sufficiency"); E = p25_entries(p)
        self.assertIn(("GE.json", "/stages/data_sufficiency/sufficiency/eps_yoy/detail"), {(e["file"], e["path"]) for e in E})
        code, out = self._run(p, E)
        self.assertEqual((code, verdict(out, "D2")), (0, "PASS"), out)

    def test_non_governed_behaviour_unchanged(self):
        for mode in ("split", "failclosed", "basis_only"):
            p = n_pair(mode); code, out = self._run(p, p25_entries(p))
            self.assertEqual((code, verdict(out, "D2")), (0, "PASS"), (mode, out))

    # -- negative: governed paths outside the component scope (grammar-valid, so the governed rule is what rejects)
    def _governed_reject(self, path, base, new, mig=N_MIG, p=None):
        p = p or gov_pair(None)
        st = p.res["NEW"]["GE"]
        fl = ck.flat(st); fl[path] = new; p.res["NEW"]["GE"] = ck.unflatten(fl)
        fb = ck.flat(p.res["BASE"]["GE"]); fb[path] = base; p.res["BASE"]["GE"] = ck.unflatten(fb)
        code, out = self._run(p, [{"file": "GE.json", "path": path, "op": "replace", "base": base, "new": new}], mig=mig)
        self.assertEqual(verdict(out, "D2"), "FAIL", out)
        self.assertIn("GE", out); self.assertIn("governed ticker", out)
        return out

    def test_ge_growth_aggregate_score_rejected(self):
        self._governed_reject(f"{G}/growth/score", 3.0, 3.5)

    def test_ge_growth_aggregate_stars_rejected(self):
        self._governed_reject(f"{G}/growth/stars", 3, 4)

    def test_ge_growth_aggregate_status_and_counts_rejected(self):
        for leaf, b, n in (("status", "OK", "MISSING"), ("valid_components", 3, 2), ("available_components", 3, 2), ("coverage", 0.6, 0.4)):
            with self.subTest(leaf=leaf):
                self._governed_reject(f"{G}/growth/{leaf}", b, n)

    def test_ge_warnings_rejected(self):
        self._governed_reject(f"{G}/warnings[0]", "a", "b")

    def test_ge_limitations_rejected(self):
        self._governed_reject(f"{G}/limitations/eps_yoy", "a", "b")

    def test_other_migration_gets_no_governed_exception(self):
        # STEP 24.4 grammar allows operating_income_yoy leaves, but that migration has no governed scope
        out = self._governed_reject(f"{G}/components/operating_income_yoy/value", 0.1, 0.2, mig=P25_MIG)
        self.assertIn("cannot carry expected_patch entries for this migration", out)
        out = self._governed_reject(f"{G}/components/revenue_yoy/value", 0.1, 0.2, mig=P25_MIG)

    def test_paths_outside_grammar_stay_input_errors_on_governed_ticker(self):
        for path in (f"{G}/components/fcf_yoy/value", f"{G}/components/operating_income_yoy/value",
                     "/stages/derived_metrics/derived/derived_metrics/fcf/value", f"{EPS}/foo", f"{G}/components/revenue_yoy/value",
                     "/stages/data_sufficiency/sufficiency/fcf_yoy/detail"):
            with self.subTest(path=path):
                code, out = self._run(gov_pair(None), [{"file": "GE.json", "path": path, "op": "replace", "base": 1, "new": 2}])
                self.assertEqual(code, 3, out); self.assertIn("[INPUT ERROR]", out)

    def test_mixed_allowed_and_forbidden_fails_as_a_whole(self):
        p = gov_pair("basis")
        fb = ck.flat(p.res["BASE"]["GE"]); fb[f"{G}/growth/score"] = 3.0; p.res["BASE"]["GE"] = ck.unflatten(fb)
        fn = ck.flat(p.res["NEW"]["GE"]); fn[f"{G}/growth/score"] = 3.5; p.res["NEW"]["GE"] = ck.unflatten(fn)
        E = p25_entries(p)
        self.assertTrue(any(e["path"] == f"{G}/growth/score" for e in E))
        code, out = self._run(p, E)
        self.assertEqual(verdict(out, "D2"), "FAIL", out)                 # the eps leaf alone does not make D2 pass
        self.assertIn("governed ticker", out)

    def test_binding_mismatch_still_fails(self):
        p = gov_pair("basis"); prof = n_profile(p25_entries(p)); prof["expected_patch"]["binding"]["new_github_run_id"] = "999"
        code, out = run_pair(p, profile=prof)
        self.assertEqual(verdict(out, "D2"), "FAIL", out)

    def test_value_mismatch_still_fails(self):
        p = gov_pair("basis"); E = p25_entries(p)
        for e in E:
            if self._ge(e): e["new"] = "same_filing_comparative_missing"
        code, out = self._run(p, E)
        self.assertEqual(verdict(out, "D2"), "FAIL", out)

    def test_dropped_or_extra_entry_still_fails(self):
        p = gov_pair("basis"); E = p25_entries(p)
        code, out = self._run(p, [e for e in E if not self._ge(e)])                 # GE change left unregistered
        self.assertEqual(verdict(out, "D2"), "FAIL", out); self.assertIn("GE", out)
        extra = E + [{"file": "GE.json", "path": f"{EPS}/stars", "op": "replace", "base": 3, "new": 4}]   # never realized
        code, out = self._run(gov_pair("basis"), extra)
        self.assertEqual(verdict(out, "D2"), "FAIL", out)

    # -- helper rule (dependency on withheld inputs, unknown components, leaf shape)
    def test_rule_helper(self):
        W = {"operating_income", "cfo", "capex"}
        self.assertIsNone(ck.governed_entry_problem(N_MIG, f"{EPS}/previous_value_basis", W))
        self.assertIsNone(ck.governed_entry_problem(N_MIG, "/stages/data_sufficiency/sufficiency/eps_yoy/detail", W))
        self.assertIsNone(ck.governed_entry_problem(N_MIG, f"{EPS}/source[0]", W))
        for path in (f"{G}/growth/score", f"{G}/warnings[0]", f"{G}/limitations/eps_yoy", f"{G}/components/fcf_yoy/value",
                     f"{G}/components/operating_income_yoy/value", f"{G}/components/revenue_yoy/value", EPS, f"{EPS}/",
                     f"{EPS}/a/b", "/stages/derived_metrics/derived/derived_metrics/fcf/value", "/stages/data_sufficiency/sufficiency/eps_yoy",
                     f"{G}/components/eps_yoy_x/value", f"{G}/eps_yoy/value", "/stages/growth/eps_yoy/value",
                     "/stages/data_sufficiency/eps_yoy/detail"):
            with self.subTest(path=path):
                self.assertIsInstance(ck.governed_entry_problem(N_MIG, path, W), str)
        self.assertIn("depends on withheld", ck.governed_entry_problem(N_MIG, f"{EPS}/value", W | {"diluted_eps"}))
        for mig in (P25_MIG, "UNKNOWN", None, [], {}):
            self.assertIsInstance(ck.governed_entry_problem(mig, f"{EPS}/value", W), str)

    def test_input_withheld_in_new_only_still_blocks(self):
        # withheld inputs are taken from BOTH runs: diluted_eps withheld only in NEW must block the eps entry
        p = gov_pair("basis")
        p.res["NEW"]["GE"]["stages"]["eligibility_gate"]["withheld"] = list(W) + ["diluted_eps"]
        E = [e for e in p25_entries(p) if "/eligibility_gate/" not in e["path"]]
        code, out = self._run(p, E)
        self.assertEqual(verdict(out, "D2"), "FAIL", out)
        self.assertIn("depends on withheld metric(s) ['diluted_eps']", out)

    # -- static parity with production (AST only: no production import, no execution)
    def test_scope_matches_production_dependency_map(self):
        """Repository guard: production _GROWTH_METRIC_CONCEPT_DEPENDENCIES and GOVERNED_PATCH_SCOPE must agree."""
        path = REPO / "src" / "fundamentals" / "orchestrator.py"
        self.assertEqual(ck.governed_scope_parity_problems(str(path)), [])
        self.assertEqual(ck.static_dict(str(path), "_GROWTH_METRIC_CONCEPT_DEPENDENCIES")["eps_yoy"], ("diluted_eps",))

    # The "no production import" property is checked in a fresh interpreter: in the full suite other test
    # files import production modules into this process, so a global sys.modules check here is not meaningful.
    _NO_IMPORT_PROBE = r"""
import importlib.util, json, sys
attempts = []
class _BlockSrc:
    def find_spec(self, name, path=None, target=None):
        if name == "src" or name.startswith("src."):
            attempts.append(name)
            raise ImportError("production import blocked: " + name)
        return None
sys.meta_path.insert(0, _BlockSrc())
spec = importlib.util.spec_from_file_location("step23_checker_v2_3", sys.argv[1])
ck = importlib.util.module_from_spec(spec); sys.modules[spec.name] = ck; spec.loader.exec_module(ck)
problems = ck.governed_scope_parity_problems(sys.argv[2])
print(json.dumps({"problems": problems, "attempts": attempts,
                  "src_modules": sorted(m for m in sys.modules if m == "src" or m.startswith("src."))}))
"""

    def _no_import_probe(self, checker_path):
        import subprocess
        with tempfile.TemporaryDirectory() as tmp:                     # neutral cwd; -I: isolated, no cwd on sys.path
            r = subprocess.run([sys.executable, "-I", "-c", self._NO_IMPORT_PROBE, str(checker_path),
                                str(REPO / "src" / "fundamentals" / "orchestrator.py")],
                               cwd=tmp, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout.strip().splitlines()[-1])

    def test_parity_check_never_imports_production(self):
        out = self._no_import_probe(REPO / "scripts" / "step23_checker_v2_3.py")
        self.assertEqual(out, {"problems": [], "attempts": [], "src_modules": []})

    def test_no_import_probe_detects_a_production_import(self):
        # probe self-test: a checker copy whose parity check tries to import production must be caught
        # (the import is blocked by the probe, so no production code runs)
        src = (REPO / "scripts" / "step23_checker_v2_3.py").read_text(encoding="utf-8")
        hook = "def governed_scope_parity_problems(path, scope=None) -> list[str]:\n"
        self.assertEqual(src.count(hook), 1)
        bad = src.replace(hook, hook + "    try:\n        import src.fundamentals.orchestrator  # noqa\n"
                                         "    except ImportError:\n        pass\n")
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "step23_checker_v2_3.py"; f.write_text(bad, encoding="utf-8")
            out = self._no_import_probe(f)
        self.assertEqual(out["problems"], [])
        self.assertIn("src", out["attempts"])
        self.assertEqual(out["src_modules"], [])

    def _parity(self, source, scope=None):
        with tempfile.TemporaryDirectory() as tmp:
            f = os.path.join(tmp, "orchestrator.py")
            if source is not None:
                with open(f, "w", encoding="utf-8") as fh: fh.write(source)
            return ck.governed_scope_parity_problems(f, scope)

    # v2.13 (explicit revision): production's map also declares revenue_cagr_3y (scoped by B2_HGD_V1_HISTORY_GAP)
    PROD_OK = ('_GROWTH_METRIC_CONCEPT_DEPENDENCIES = {\n    "revenue_yoy": ("revenue",),\n'
               '    "eps_yoy": ("diluted_eps",),\n    "fcf_yoy": ("cfo", "capex"),\n'
               '    "revenue_cagr_3y": ("revenue",),\n}\n')

    def test_parity_matching_mapping_passes(self):
        self.assertEqual(self._parity(self.PROD_OK), [])
        self.assertEqual(self._parity(self.PROD_OK.replace('("diluted_eps",)', '["diluted_eps"]')), [])   # list literal ok

    def test_parity_changed_production_input_fails(self):
        for changed in ('("diluted_eps", "shares_outstanding")', '("basic_eps",)', '()'):
            with self.subTest(changed=changed):
                probs = self._parity(self.PROD_OK.replace('("diluted_eps",)', changed))
                self.assertEqual(len(probs), 1); self.assertIn("inputs", probs[0])

    def test_parity_missing_production_component_fails(self):
        probs = self._parity(self.PROD_OK.replace('    "eps_yoy": ("diluted_eps",),\n', ""))
        self.assertEqual(len(probs), 1); self.assertIn("not declared in production", probs[0])

    def test_parity_checker_only_component_fails(self):
        scope = {N_MIG: {"eps_yoy": ("diluted_eps",), "dividend_yoy": ("dividends",)}}
        probs = self._parity(self.PROD_OK, scope)
        self.assertEqual(len(probs), 1); self.assertIn("'dividend_yoy' is not declared", probs[0])

    def test_parity_stale_checker_after_production_change_fails(self):
        stale = {N_MIG: {"eps_yoy": ("diluted_eps",)}}
        prod = self.PROD_OK.replace('("diluted_eps",)', '("diluted_eps", "weighted_shares")')
        self.assertTrue(self._parity(prod, stale))

    def test_parity_unverifiable_fails_closed(self):
        cases = {
            "file missing": None,
            "syntax error": "_GROWTH_METRIC_CONCEPT_DEPENDENCIES = {\n",
            "name absent": "OTHER = {}\n",
            "not a literal": "_GROWTH_METRIC_CONCEPT_DEPENDENCIES = build()\n",
            "assigned twice": self.PROD_OK + self.PROD_OK,
            "not a dict": "_GROWTH_METRIC_CONCEPT_DEPENDENCIES = [1, 2]\n",
            "bad value type": '_GROWTH_METRIC_CONCEPT_DEPENDENCIES = {"eps_yoy": "diluted_eps"}\n',
            "non-literal value": '_GROWTH_METRIC_CONCEPT_DEPENDENCIES = {"eps_yoy": tuple(["diluted_eps"])}\n',
        }
        for label, src in cases.items():
            with self.subTest(case=label):
                probs = self._parity(src)
                self.assertEqual(len(probs), 1, probs); self.assertTrue(probs[0].startswith("_GROWTH_METRIC_CONCEPT_DEPENDENCIES"), probs)

    def test_dependency_maps_unchanged(self):
        self.assertEqual(ck.GROWTH_DEPS, {"fcf_yoy": ("cfo", "capex"), "operating_income_yoy": ("operating_income",)})
        self.assertNotIn("eps_yoy", ck.GROWTH_DEPS)
        # v2.13 (explicit revision): revenue_cagr_3y's reason code may move on a governed ticker unless revenue is withheld
        self.assertEqual(ck.GOVERNED_PATCH_SCOPE, {N_MIG: {"eps_yoy": ("diluted_eps",)},
                                                   "B2_HGD_V1_HISTORY_GAP": {"revenue_cagr_3y": ("revenue",)}})



# ---------------------------------------------------------------- v2.7 (STEP 24.6): strict D9 without expected_patch
def _set(path, value):
    def f(c):
        keys = path.strip("/").split("/"); o = c
        for k in keys[:-1]: o = o.setdefault(k, {})
        o[keys[-1]] = value
    return f


def _real_blocks(c):
    """The coverage.json blocks the synthetic fixture lacks, shaped like a real run (2026-11-17 BASE)."""
    c.update({"schema_version": "coverage.v1", "batch_schema_version": "fundamentals_batch.v2", "generated_at_utc": "T",
              "inputs": {"metric_eligibility_rows_supplied": True, "finance_lease_evidence_rows_supplied": True, "tickers_filter": None},
              "universe": {"active_watchlist_rows_considered": 3, "pit_watchlist_members": 3, "requested_not_in_watchlist": [],
                           "by_execution_status": {"OK": 3}, "tickers_by_execution_status": {"OK": ["AAPL", "GE", "LLY"]},
                           "watchlist_lookup_status_counts": {}, "evaluated_tickers": 3},
              "stage_status_counts": {"growth": {"OK": 3}, "debt_tiers": {"OK": 3}},
              "debt_tiers": {"total_debt_including_finance_leases": {"by_status": {"INCOMPLETE": 2, "OK": 1}, "by_reason_code": {"TIER1_INCOMPLETE": 2}}},
              "notes": ["Execution OK means the pipeline returned; it does not mean metric data is OK.", "R1/R2 apply to normalized metrics only."]})


G_TAMPERS = {
    "G1 universe execution-status count": _set("/universe/by_execution_status/OK", 4),
    "G2 universe ticker list addition": lambda c: c["universe"]["tickers_by_execution_status"]["OK"].append("ZZZ"),
    "G3 stage_status_counts": _set("/stage_status_counts/growth", {"OK": 2, "ERROR": 1}),
    "G4 debt_tiers": _set("/debt_tiers/total_debt_including_finance_leases/by_status/OK", 2),
    "G5 inputs flag": _set("/inputs/finance_lease_evidence_rows_supplied", False),
    "G6 notes": lambda c: c["notes"].__setitem__(0, "tampered"),
    "G7 schema_version": _set("/schema_version", "coverage.v2"),
}


class StrictD9V27(unittest.TestCase):
    MODES = ("no_change", "no_profile", "allowance")

    def _pair(self, mode, new_mut=None, base_mut=None):
        p = mig_pair() if mode == "allowance" else p25_pair(change=False)
        def mk(extra):
            def f(c):
                _real_blocks(c)
                if extra: extra(c)
            return f
        p.cov_mut["BASE"] = mk(base_mut); p.cov_mut["NEW"] = mk(new_mut)
        prof = {"no_change": P25_PROFILE, "no_profile": None, "allowance": mig_profile()}[mode]
        return run_pair(p, profile=prof)

    def _d9(self, mode, new_mut=None, base_mut=None):
        code, out = self._pair(mode, new_mut, base_mut)
        self.assertIn(D9_STRICT, out)
        return code, out, verdict(out, "D9")

    # -- clean pairs
    def test_clean_pairs_pass_in_every_mode(self):
        for mode in self.MODES:
            with self.subTest(mode=mode):
                code, out, v = self._d9(mode)
                self.assertEqual(v, "PASS", out); self.assertEqual(code, 0, out)
                self.assertIn("delegated to C1/C3: /derived_metrics, /growth, /data_sufficiency", out)
                self.assertIn("run-varying excluded: /generated_at_utc", out)

    # -- G1-G7 in every non-patch mode
    def test_g1_to_g7_fail_in_no_change_and_allowance_modes(self):
        for mode in self.MODES:
            for name, mut in G_TAMPERS.items():
                with self.subTest(mode=mode, tamper=name):
                    code, out, v = self._d9(mode, new_mut=mut)
                    self.assertEqual(v, "FAIL", out); self.assertEqual(code, 1, out)
                    self.assertEqual(verdict(out, "D2"), "PASS", out)             # ticker files are untouched

    def test_tamper_in_base_only_also_fails(self):
        code, out, v = self._d9("no_change", base_mut=G_TAMPERS["G1 universe execution-status count"])
        self.assertEqual(v, "FAIL", out)

    # -- leaf shape
    def test_leaf_added_and_removed_fail(self):
        for name, mut in (("added", _set("/universe/new_counter", 1)),
                          ("removed", lambda c: c["universe"].pop("evaluated_tickers")),
                          ("top-level added", _set("/extra_block", {"x": 1})),
                          ("top-level removed", lambda c: c.pop("notes"))):
            with self.subTest(change=name):
                self.assertEqual(self._d9("no_change", new_mut=mut)[2], "FAIL")

    def test_list_order_change_fails(self):
        mut = lambda c: c["universe"]["tickers_by_execution_status"].__setitem__("OK", ["GE", "AAPL", "LLY"])
        self.assertEqual(self._d9("no_change", new_mut=mut)[2], "FAIL")

    def test_type_strict(self):
        for name, base_v, new_v, path in (("int vs float", 3, 3.0, "/universe/evaluated_tickers"),
                                          ("true vs 1", True, 1, "/inputs/metric_eligibility_rows_supplied"),
                                          ("empty dict vs scalar", {}, 0, "/universe/watchlist_lookup_status_counts"),
                                          ("empty list vs empty dict", [], {}, "/universe/requested_not_in_watchlist"),
                                          ("None vs absent-like string", None, "None", "/inputs/tickers_filter")):
            with self.subTest(case=name):
                code, out, v = self._d9("no_change", base_mut=_set(path, base_v), new_mut=_set(path, new_v))
                self.assertEqual(v, "FAIL", out)

    # -- run-varying timestamp: exact path only
    def test_generated_at_utc_change_passes(self):
        code, out, v = self._d9("no_change", base_mut=_set("/generated_at_utc", "2026-11-17T11:18:26Z"),
                                new_mut=_set("/generated_at_utc", "2026-11-17T11:33:22Z"))
        self.assertEqual(v, "PASS", out)

    def test_timestamp_named_leaf_elsewhere_fails(self):
        for path in ("/universe/generated_at_utc", "/inputs/run_started_at_utc", "/notes_meta/normalized_at",
                     "/debt_tiers/fetched_at_utc"):
            with self.subTest(path=path):
                self.assertEqual(self._d9("no_change", new_mut=_set(path, "2026-11-17T00:00:00Z"))[2], "FAIL")
        self.assertEqual(self._d9("no_change", base_mut=_set("/universe/generated_at_utc", "A"),
                                  new_mut=_set("/universe/generated_at_utc", "B"))[2], "FAIL")

    def test_run_ts_paths_are_exact(self):
        self.assertEqual(ck.COVERAGE_RUN_TS_PATHS, frozenset({"/generated_at_utc"}))

    # -- delegation: segment-exact
    def test_change_inside_delegated_blocks_is_left_to_c1_c3(self):
        for path in ("/growth/aggregate_status_counts/OK", "/derived_metrics/fcf/by_status/OK", "/data_sufficiency/eps_yoy/by_calculation_status/OK"):
            with self.subTest(path=path):
                code, out, v = self._d9("no_change", new_mut=_set(path, 99))
                self.assertEqual(v, "PASS", out)                                # D9 delegates ...
                self.assertEqual(verdict(out, "C1", "NEW"), "FAIL", out)        # ... and C1 catches the inconsistency

    def test_sibling_of_delegated_block_fails(self):
        for path in ("/growth_extra", "/growthx/a", "/derived_metrics_v2/x", "/data_sufficiency2", "/universe/growth"):
            with self.subTest(path=path):
                self.assertEqual(self._d9("no_change", new_mut=_set(path, 1))[2], "FAIL")

    def test_delegation_helper(self):
        for p in ("/growth", "/growth/components", "/growth[0]", "/derived_metrics/fcf", "/data_sufficiency"):
            self.assertTrue(ck.d9_delegated(p), p)
        for p in ("/growth_extra", "/growthx", "/g", "/universe/growth", "", "/derived", "/data_sufficiency_x/a"):
            self.assertFalse(ck.d9_delegated(p), p)

    # -- allowance: the legitimate by_reason_code shift stays C3's job
    def test_allowance_reason_code_shift_passes_d9_and_c3_still_governs_it(self):
        b, n = mig_pair(), mig_pair()
        r = {}
        for lab, pp in (("BASE", b), ("NEW", n)):
            class R: pass
            x = R(); x.summary = {"records": [{"ticker": t, "status": "OK"} for t in pp.tickers]}; x.results = pp.res[lab]
            r[lab] = ck.recompute_stage_coverage(x)["growth"]
        changed = [k for k in set(ck.flat(r["BASE"])) | set(ck.flat(r["NEW"])) if "by_reason_code" in k
                   and not ck.same_leaf(ck.flat_get(ck.flat(r["BASE"]), k), ck.flat_get(ck.flat(r["NEW"]), k))]
        self.assertTrue(changed)                                             # the allowance really moves by_reason_code
        code, out, v = self._d9("allowance")
        self.assertEqual(v, "PASS", out); self.assertEqual(verdict(out, "C3"), "PASS", out)
        # an extra, unaccepted by_reason_code shift in NEW's coverage is still caught (C1), D9 stays out of it
        mut = lambda c: c["growth"]["components"].setdefault("revenue_yoy", {}).setdefault("by_reason_code", {}).__setitem__("ZERO_PRIOR_BASE", 7)
        code, out, v = self._d9("allowance", new_mut=mut)
        self.assertEqual(v, "PASS", out); self.assertEqual(verdict(out, "C1", "NEW"), "FAIL", out); self.assertEqual(code, 1)
        # C3 still decides the shift: allow only 2 of the 3 additions -> BASE+accepted no longer matches NEW
        p = mig_pair()
        p.cov_mut["BASE"] = _real_blocks; p.cov_mut["NEW"] = _real_blocks
        code, out = run_pair(p, profile=mig_profile(entries=MIG[:2]))
        self.assertEqual(verdict(out, "C3"), "FAIL", out); self.assertEqual(verdict(out, "D9"), "PASS", out); self.assertEqual(code, 1)

    # -- patch mode untouched
    def test_patch_mode_keeps_v25_d9(self):
        p = p25_pair(); code, out = run_pair(p, profile=p25_profile(p25_entries(p)))
        self.assertEqual(verdict(out, "D9"), "PASS", out); self.assertNotIn(D9_STRICT, out)
        self.assertIn("D9 coverage.json: no change except expected_patch", out)


# ---------------------------------------------------------------- v2.8 (STEP 24.6 Phase A): exact-path timestamp exclusions
TS_NAMES = ("normalized_at", "fetched_at_utc", "loaded_at_utc", "generated_at_utc", "run_started_at_utc", "run_started_at_kst")


class ExactPathTimestampsV28(unittest.TestCase):
    def test_constants_are_exact_paths(self):
        self.assertEqual(ck.TICKER_RUN_TS_PATHS, frozenset({"/stages/normalization/normalized/normalized_at"}))
        self.assertEqual(ck.COVERAGE_RUN_TS_PATHS, frozenset({"/generated_at_utc"}))
        self.assertFalse(hasattr(ck, "RUN_TS_KEYS"))                    # no leaf-name rule left anywhere

    # -- ticker JSON (D2 classification, every mode)
    def _ticker_tamper(self, mode, mut):
        if mode == "patch":
            p = p25_pair(); E = p25_entries(p)
            mut(p.res["NEW"]["AAPL"]); return run_pair(p, profile=p25_profile(E))
        p = mig_pair() if mode == "allowance" else p25_pair(change=False)
        mut(p.res["NEW"]["AAPL"])
        return run_pair(p, profile={"no_change": P25_PROFILE, "allowance": mig_profile()}[mode])

    def test_real_normalized_at_change_is_run_metadata(self):
        for mode in ("no_change", "allowance", "patch"):
            with self.subTest(mode=mode):
                code, out = self._ticker_tamper(mode, lambda d: d["stages"]["normalization"]["normalized"].__setitem__("normalized_at", "2099-01-01T00:00:00Z"))
                self.assertEqual(verdict(out, "D2"), "PASS", out); self.assertEqual(code, 0, out)

    def test_timestamp_named_leaf_elsewhere_in_ticker_is_data(self):
        spots = (lambda d: d["stages"]["growth"]["growth"]["growth"],
                 lambda d: d["stages"]["growth"]["growth"]["components"]["fcf_yoy"],
                 lambda d: d["stages"]["normalization"],
                 lambda d: d)
        for mode in ("no_change", "allowance", "patch"):
            for i, spot in enumerate(spots):
                for name in TS_NAMES:
                    with self.subTest(mode=mode, spot=i, name=name):
                        code, out = self._ticker_tamper(mode, lambda d: spot(d).__setitem__(name, 7))
                        self.assertEqual(verdict(out, "D2"), "FAIL", out); self.assertEqual(code, 1, out)

    def test_identity_stage_normalized_at_is_data(self):
        # orchestrator writes the identity stage's normalized_at from the evaluation date: not run-varying
        def mut(d): d["stages"].setdefault("identity", {})["normalized_at"] = "2026-11-04"
        code, out = self._ticker_tamper("no_change", mut)
        self.assertEqual(verdict(out, "D2"), "FAIL", out)

    # -- coverage.json in expected_patch mode (v2.5 D9)
    def _patch_cov(self, base_mut=None, new_mut=None):
        p = p25_pair(); E = p25_entries(p)
        def wrap(extra):
            def f(c):
                _real_blocks(c)
                if extra: extra(c)
            return f
        p.cov_mut["BASE"], p.cov_mut["NEW"] = wrap(base_mut), wrap(new_mut)
        code, out = run_pair(p, profile=p25_profile(E))
        self.assertIn("D9 coverage.json: no change except expected_patch", out)
        return code, out

    def test_patch_mode_generated_at_utc_change_passes(self):
        code, out = self._patch_cov(_set("/generated_at_utc", "A"), _set("/generated_at_utc", "B"))
        self.assertEqual(verdict(out, "D9"), "PASS", out); self.assertEqual(code, 0, out)

    def test_patch_mode_timestamp_named_leaf_elsewhere_fails(self):
        for path in ("/universe/generated_at_utc", "/debt_tiers/fetched_at_utc", "/inputs/run_started_at_kst", "/notes_meta/normalized_at"):
            with self.subTest(path=path, how="added"):
                code, out = self._patch_cov(new_mut=_set(path, "x"))
                self.assertEqual(verdict(out, "D9"), "FAIL", out); self.assertIn(path, out)
        code, out = self._patch_cov(_set("/universe/generated_at_utc", "A"), _set("/universe/generated_at_utc", "B"))
        self.assertEqual(verdict(out, "D9"), "FAIL", out)

    def test_patch_mode_still_accepts_registered_entries(self):
        code, out = self._patch_cov()
        for c in ("D2", "D9", "C3", "P0"): self.assertEqual(verdict(out, c), "PASS", out)
        self.assertEqual(code, 0, out)



# ---------------------------------------------------------------- v2.9: characterization of v2.8 behaviour (written first)
D7_ID = "D7"
# sha256 of the check lines (header excluded) with ONLY the checker's repo-root string replaced by "<REPO>" (it appears
# once, in M1's detail, and differs per checkout / CI runner). Recomputed on the v2.8 commit ececdd9 with this same
# normalization; v2.9's normalized body is byte-identical.
V28_BODY_SHA = {"profile": "4aef2f0c4fc75fa009c5fed1cfa845aa65d4dd71ae7a96781b38e72b7442bc30",
                "none": "83f9e9b12d4cb60b122262e5a70a56f84de7c4fc0e919b44e61eea4e97fc560c"}


V210_ADDED_IDS = ("B8", "F2", "M3")


def v28_view(out):
    """v2.10 only ADDS check lines (B8, F2, M3). The v2.8 view of an output: those lines removed and the OVERALL line
    recounted from the remaining verdicts; every other line (padding included) must stay byte-identical."""
    keep = [l for l in out.splitlines()[3:] if not ((m := VERDICT_RE.match(l)) and m.group(3) in V210_ADDED_IDS)]
    vs = [m.group(1) for l in keep if (m := VERDICT_RE.match(l))]
    nf, nr = vs.count("FAIL"), vs.count("REVIEW")
    overall = f"OVERALL {'FAIL' if nf else ('REVIEW' if nr else 'PASS')}: PASS {vs.count('PASS')} / FAIL {nf} / REVIEW {nr} / INFO {vs.count('INFO')}"
    return "\n".join(overall if l.startswith("OVERALL ") else l for l in keep)


class CharacterizationV28(unittest.TestCase):
    """Pinned before any v2.9 change: a pair without any Quality output must produce byte-identical check lines
    (header aside), and D7 keeps its exact v2.8 allow-list when no summary expected_patch entry exists."""

    def test_no_quality_output_identical_to_v28(self):
        for key, prof in (("profile", PROFILE), ("none", None)):
            code, out = run_pair(Pair(), profile=prof)
            body = v28_view(out)
            repo = ck.default_repo_root()
            self.assertTrue(repo and body.count(repo) == 1, out)          # exactly the M1 detail; nothing else normalized
            self.assertEqual(code, 0, out)
            self.assertEqual(hashlib.sha256(body.replace(repo, "<REPO>").encode()).hexdigest(), V28_BODY_SHA[key], out)

    def _d7(self, mut):
        p = Pair(); p.summary_mut["NEW"] = mut
        return verdict(run_pair(p)[1], D7_ID)

    def test_d7_run_metadata_and_provenance_allowed(self):
        self.assertEqual(self._d7(lambda s: s["reproducibility"].update(extra_note="x")), "PASS")
        self.assertEqual(self._d7(lambda s: s["records"][0]["raw_input"].update(sha256="0" * 64)), "PASS")
        self.assertEqual(self._d7(lambda s: s["records"][0]["raw_input"].update(size_bytes=1)), "PASS")

    def test_d7_record_field_added_or_changed_fails(self):
        self.assertEqual(self._d7(lambda s: s["records"][0].update(foo=1)), "FAIL")
        self.assertEqual(self._d7(lambda s: s["records"][0].update(company_type="FINANCIAL")), "FAIL")
        self.assertEqual(self._d7(lambda s: s["records"][0]["raw_input"].update(path="x.json")), "FAIL")
        self.assertEqual(self._d7(lambda s: s.update(operational_review={"status": "FAIL", "reasons": []})), "FAIL")

    def test_d7_record_order_change_fails(self):
        self.assertEqual(self._d7(lambda s: s["records"].reverse()), "FAIL")

    def test_summary_entry_rejected_for_existing_migrations(self):
        for mig in ("STEP24_4_NEGATIVE_PRIOR_BASE", "STEP24_6_N_SAME_FILING_COMPARATIVE"):
            pt = {"migration_id": mig, "binding": {"evaluation_date": DATE, "base_github_run_id": RUN_B, "base_github_sha": SHA_B,
                                                   "new_github_run_id": RUN_N, "new_github_sha": SHA_N},
                  "entries": [{"file": "summary.json", "path": "/records[0]/foo", "op": "add", "base": {"$absent": True}, "new": 1}]}
            self.assertTrue(ck.patch_problems(pt), mig)


# ---------------------------------------------------------------- v2.9: P2 Quality v0.2 stage (synthetic)
# q_oracle() is a third, test-only rendering of the P2 design rules (production v0.2 and the checker being the other
# two) used to build CLEAN synthetic fixtures; every test then mutates a fixture and asserts the checker's verdict.
# Ratings are fixed at 3.0 (the checker never re-derives value -> rating thresholds; production unit tests do).
QW = {m: b / 0.90 for m, b in {"operating_margin": 0.20, "net_margin": 0.10, "fcf_margin": 0.20, "fcf_conversion": 0.20,
                               "net_debt_to_fcf": 0.15, "debt_to_cash": 0.05}.items()}
QIN = {"operating_margin": (("operating_income", "revenue"), ("operating_margin",)), "net_margin": (("net_income", "revenue"), ("net_margin",)),
       "fcf_margin": (("cfo", "capex", "revenue"), ("fcf", "fcf_margin")), "fcf_conversion": (("net_income", "cfo", "capex"), ("fcf",)),
       "net_debt_to_fcf": (("total_debt", "cash", "cfo", "capex"), ("net_debt", "fcf")), "debt_to_cash": (("total_debt", "cash"), ("debt_to_cash",)),
       "profit_to_cash_consistency": (("net_income", "cfo", "capex", "revenue"), ("fcf_margin", "net_margin"))}
QM = tuple(QIN)
QIND = QM[:6]
PRE = {"WITHHELD": ("WITHHELD", "INPUT_WITHHELD"), "INVALID": ("INVALID", "INPUT_INVALID"),
       "INCOMPLETE": ("MISSING", "INPUT_INCOMPLETE"), "MISSING": ("MISSING", "INPUT_MISSING")}
QP = "/stages/quality/quality"


def _cls(st):
    return None if st == "OK" else (st if st in ("MISSING", "INCOMPLETE", "WITHHELD", "INVALID") else "INVALID")


def _band(x): return 5 if x >= 4.5 else 4 if x >= 3.5 else 3 if x >= 2.5 else 2 if x >= 1.5 else 1


def q_oracle(doc):
    st = doc["stages"]; nm = st["normalization"]["normalized"]["metrics"]; dm = st["derived_metrics"]["derived"]["derived_metrics"]
    ev = doc["evaluation_date"]
    lim = {k: {"status": "NOT_IMPLEMENTED", "reason": "x"} for k in ("liquidity_basis", "roic", "roe", "relative_evaluation",
                                                                      "historical_evaluation", "staleness_policy")}
    days = lambda a, b: None if a is None or b is None else (__import__("datetime").date.fromisoformat(a) - __import__("datetime").date.fromisoformat(b)).days
    okf = [nm[n] for n in ("revenue", "operating_income", "net_income", "cfo", "capex") if (nm.get(n) or {}).get("status") == "OK"]
    sigs = {tuple(m.get(k) for k in ("period_start", "period_end", "fy", "fp", "period_kind", "period_class")) for m in okf}
    cons = (len(sigs) <= 1 and len({m.get("unit") for m in okf}) <= 1) if okf else None
    fend = okf[0]["period_end"] if okf and cons else None
    fstart = okf[0]["period_start"] if okf and cons else None
    acc = [m.get("accession") for m in okf]
    cash = nm.get("cash") or {}
    cash_as_of = cash.get("period_end") if cash.get("status") == "OK" else None
    td = nm.get("total_debt") or {}
    debt = []
    if td.get("status") == "OK":
        debt = sorted({c["period_end"] for c in (td.get("component_sum") or {}).get("components", [])} if "component_sum" in td
                      else {td["components"][k]["period_end"] for k in ("current_debt", "noncurrent_debt")})
    bdc = (set(debt) == {cash_as_of}) if cash_as_of and debt else None
    bsa = cash_as_of if bdc else None
    periods = {"flow_basis": "ANNUAL_FY", "flow_inputs_consistent": cons, "flow_period_start": fstart, "flow_period_end": fend,
               "flow_age_days": days(ev, fend), "flow_accession_consistent": (None if not okf or not all(isinstance(a, str) and a for a in acc) else len(set(acc)) == 1),
               "cash_as_of": cash_as_of, "cash_age_days": days(ev, cash_as_of), "debt_as_of": debt, "debt_age_days": [days(ev, d) for d in debt],
               "balance_sheet_as_of": bsa, "balance_dates_consistent": bdc}
    comps = {}
    for m in QM:
        c = {"metric": m, "status": None, "value": None, "rating": None, "stars": None, "weight": QW.get(m, 0.0), "reason_code": None,
             "upstream_reason_code": None, "upstream_inputs": [], "role": "INFORMATIONAL" if m == "profit_to_cash_consistency" else "INDEPENDENT"}
        if m == "profit_to_cash_consistency": c["duplicate_of"] = "fcf_conversion"
        if m in ("net_debt_to_fcf", "debt_to_cash"): c["liquidity_basis"] = "CASH_AND_CASH_EQUIVALENTS_ONLY"
        if m == "net_debt_to_fcf":
            nd = dm.get("net_debt") or {}
            c.update(net_debt_sign=(("ZERO" if nd["value"] == 0 else "NEGATIVE" if nd["value"] < 0 else "POSITIVE")
                                    if nd.get("status") == "OK" else None), mixed_period_ratio=True,
                     cash_flow_gap_days=days(cash_as_of, fend), debt_flow_gap_days=[days(d, fend) for d in debt] if fend else [],
                     balance_flow_gap_days=days(bsa, fend) if bsa else None)
        comps[m] = c
        items = [(x, nm.get(x) or {}) for x in QIN[m][0]] + [(x, dm.get(x) or {}) for x in QIN[m][1]]
        bad = [(x, it, _cls(it.get("status"))) for x, it in items if _cls(it.get("status"))]
        if bad:
            c["upstream_inputs"] = [{"metric": x, "status": it.get("status"), "reason_code": it.get("reason_code")} for x, it, _k in bad]
            bad.sort(key=lambda b: ("WITHHELD", "INVALID", "INCOMPLETE", "MISSING").index(b[2]))
            x, it, k = bad[0]
            c["status"], pre = PRE[k]; c["reason_code"] = f"{pre}:{x}"; c["upstream_reason_code"] = it.get("reason_code") or "UPSTREAM_REASON_UNSPECIFIED"
            continue
        v = {x: it.get("value") for x, it in items}
        if m == "fcf_conversion" and v["net_income"] <= 0: c.update(status="NOT_MEANINGFUL", reason_code="NONPOSITIVE_NET_INCOME"); continue
        if m == "profit_to_cash_consistency" and v["net_margin"] <= 0: c.update(status="NOT_MEANINGFUL", reason_code="NONPOSITIVE_NET_INCOME"); continue
        if m == "net_debt_to_fcf" and v["fcf"] <= 0:
            if v["net_debt"] > 0: c.update(status="OK", rating=1.0, stars=1, reason_code="NONPOSITIVE_FCF_WITH_NET_DEBT")
            else: c.update(status="NOT_MEANINGFUL", reason_code="NONPOSITIVE_FCF_WITH_NONPOSITIVE_NET_DEBT")
            continue
        val = {"fcf_conversion": lambda: v["fcf"] / v["net_income"], "profit_to_cash_consistency": lambda: v["fcf_margin"] / v["net_margin"],
               "net_debt_to_fcf": lambda: v["net_debt"] / v["fcf"]}.get(m, lambda: float(v[m]))()
        c.update(status="OK", value=float(val), rating=3.0, stars=3)
    rated = [m for m in QIND if comps[m]["status"] == "OK"]; nmc = [m for m in QIND if comps[m]["status"] == "NOT_MEANINGFUL"]
    e = {"status": None, "reason_code": None, "score": None, "stars": None, "scored_weight_fraction": None, "normalized_score_weights": None,
         "rated_count": len(rated), "not_meaningful_count": len(nmc), "independent_total": 6,
         "assessed_dimensions": {d: (lambda n, t: "ASSESSED" if n == t else ("PARTIALLY_ASSESSED" if n else "NOT_ASSESSED"))(
             sum(comps[x]["status"] in ("OK", "NOT_MEANINGFUL") for x in ms), len(ms))
             for d, ms in {"profitability": ("operating_margin", "net_margin", "fcf_margin"), "cash_conversion": ("fcf_conversion",),
                           "leverage": ("net_debt_to_fcf", "debt_to_cash")}.items()},
         "unavailable_components": [{k: comps[m][k] for k in ("metric", "status", "reason_code", "upstream_reason_code")}
                                    for m in QIND if comps[m]["status"] not in ("OK", "NOT_MEANINGFUL")], "flags": []}
    fcf, ndi = dm.get("fcf") or {}, dm.get("net_debt") or {}
    if fcf.get("status") == "OK" and fcf["value"] <= 0 and ndi.get("status") != "OK": e["flags"].append("NONPOSITIVE_FCF_LEVERAGE_UNASSESSED")
    if len(rated) >= 3 and len(rated) + len(nmc) >= 4:
        f = sum(QW[m] for m in rated); w = {m: QW[m] / f for m in rated}; sc = sum(comps[m]["rating"] * w[m] for m in rated)
        e.update(status="OK", score=sc, stars=_band(sc), scored_weight_fraction=f, normalized_score_weights=w)
    else:
        e.update(status="MISSING", reason_code="INSUFFICIENT_INDEPENDENT_COMPONENTS")
    return {"schema_version": "quality_v0.2", "ticker": doc["ticker"], "company_type": doc["company_type"], "evaluation_date": ev,
            "element": e, "components": comps, "periods": periods, "limitations": lim}


def q_ticker(t, policy):
    doc = ticker(t, policy, frame=None if policy == "V2" else "CY2025")
    doc["company_type"] = "NON_FINANCIAL"
    nm = doc["stages"]["normalization"]["normalized"]["metrics"]
    nm["net_income"] = metric("net_income", 25_000)
    for k in ("current_debt", "noncurrent_debt"): nm["total_debt"]["components"][k]["period_end"] = "2025-12-31"
    dm = doc["stages"]["derived_metrics"]["derived"]["derived_metrics"]
    dm["net_margin"] = ok(0.25)
    return doc


def add_quality(doc):
    doc["stages"]["quality"] = {"status": "OK", "quality": q_oracle(doc)}
    return doc


class QPair(Pair):
    """Pair whose tickers carry the inputs Quality reads; with_quality = labels whose tickers carry the Quality stage,
    summary Quality fields (13 keys) and coverage Quality block (all derived from the ticker files)."""

    def __init__(self, with_quality=("NEW", "BASE")):
        super().__init__()
        new = {t: q_ticker(t, "V2") for t in self.tickers}
        self.res = {"NEW": new, "BASE": copy.deepcopy(new)}          # steady state: same policy (V2) in both runs
        self.policy["BASE"] = ck.POLICY_V2
        self.with_quality = with_quality
        for lab in with_quality:
            for doc in self.res[lab].values(): add_quality(doc)
        self.q_sum_mut = {"NEW": None, "BASE": None}
        self.q_cov_mut = {"NEW": None, "BASE": None}

    def files(self, lab):
        out = super().files(lab)
        if lab not in self.with_quality: return out
        summary = json.loads(out["summary.json"]); cov = json.loads(out["coverage.json"])

        class R: pass
        r = R(); r.summary = summary; r.results = self.res[lab]; r.coverage = cov; r.label = lab
        for rec in summary["records"]:
            if rec["status"] == "OK":
                rec["stage_statuses"] = {"quality": self.res[lab][rec["ticker"]]["stages"]["quality"].get("status")}
                rec["quality"] = ck.q_summary_expected(self.res[lab][rec["ticker"]])
        ss, qc = ck.recompute_quality_coverage(r)
        cov.setdefault("stage_status_counts", {})["quality"] = ss
        cov["quality"] = qc
        if self.q_sum_mut[lab]: self.q_sum_mut[lab](summary)
        if self.q_cov_mut[lab]: self.q_cov_mut[lab](cov)
        out["summary.json"] = json.dumps(summary).encode(); out["coverage.json"] = json.dumps(cov).encode()
        return out


Q_IDS = ("Q1", "Q2", "Q3", "Q4", "Q5", "Q6", "Q7")


def qv(out, cid, lab="NEW"): return verdict(out, cid, lab)


class QualityCleanV29(unittest.TestCase):
    def test_oracle_ge_shape(self):
        q = q_oracle(q_ticker("GE", "V2"))
        c = q["components"]
        self.assertEqual({m: c[m]["status"] for m in QM},
                         {"operating_margin": "WITHHELD", "net_margin": "OK", "fcf_margin": "WITHHELD", "fcf_conversion": "WITHHELD",
                          "net_debt_to_fcf": "WITHHELD", "debt_to_cash": "MISSING", "profit_to_cash_consistency": "WITHHELD"})
        self.assertEqual(c["fcf_margin"]["reason_code"], "INPUT_WITHHELD:cfo")
        self.assertEqual(c["debt_to_cash"]["reason_code"], "INPUT_MISSING:debt_to_cash")
        self.assertEqual(q["element"]["status"], "MISSING")

    def test_clean_steady_state_passes(self):
        code, out = run_pair(QPair(), profile=None)
        self.assertEqual(code, 0, out)
        for lab in ("NEW", "BASE"):
            for c in Q_IDS: self.assertEqual(qv(out, c, lab), "PASS", f"{lab} {c}\n{out}")
        for c in ("D2", "D7", "D9"): self.assertEqual(verdict(out, c), "PASS", out)
        self.assertIsNone(verdict(out, "Q0"))

    def test_component_debt_gap_fails(self):
        # v2.10 (F-7 decided): a withheld debt component with total_debt still in use is a policy violation, not a gap
        p = QPair()
        for lab in ("NEW", "BASE"):
            g = p.res[lab]["GE"]["stages"]["eligibility_gate"]
            g["withheld"] = g["withheld"] + ["current_debt"]
            g["unmasked_originals"]["current_debt"] = metric("current_debt", 5_000)
            p.res[lab]["GE"]["stages"]["normalization"]["normalized"]["metrics"]["current_debt"] = {"metric": "current_debt", "status": "WITHHELD", "value": None}
        out = run_pair(p, profile=None)[1]
        self.assertEqual(qv(out, "Q5"), "FAIL", out)
        self.assertIn("composite closure violated", out)
        for lab in ("NEW", "BASE"):
            self.assertEqual(verdict(out, "B8", lab), "FAIL", out)
            self.assertEqual(verdict(out, "F2", lab), "FAIL", out)      # total_debt.components.current_debt still carries it


def p2_profile(base_files, new_files, tickers):
    """Exact add-only expected_patch from two runs' files (test twin of the scratch generator)."""
    entries = []
    def diff(f, kind, a, b, skip):
        fa, fb = ck.flat(a), ck.flat(b)
        for pth in sorted(set(fa) | set(fb)):
            if skip(pth): continue
            va, vb = ck.flat_get(fa, pth), ck.flat_get(fb, pth)
            if not ck.same_leaf(va, vb):
                entries.append({"file": f, "path": pth, "op": "add", "base": va, "new": vb})
    for t in tickers:
        diff(f"{t}.json", "ticker", json.loads(base_files[f"{t}.json"]), json.loads(new_files[f"{t}.json"]), lambda x: x in ck.TICKER_RUN_TS_PATHS)
    diff("coverage.json", "coverage", json.loads(base_files["coverage.json"]), json.loads(new_files["coverage.json"]), lambda x: x in ck.COVERAGE_RUN_TS_PATHS)
    diff("summary.json", "summary", json.loads(base_files["summary.json"]), json.loads(new_files["summary.json"]), lambda x: bool(ck.SUMMARY_RUN_PATHS.fullmatch(x)))
    prof = {"profile_version": 1, "name": "SYNTH_P2", "applies_to": copy.deepcopy(PROFILE["applies_to"])}
    prof["applies_to"]["base"]["governance_policy_version"] = ck.POLICY_V2
    prof["expected_patch"] = {"migration_id": "P2_QUALITY_V02_STAGE",
                              "binding": {"evaluation_date": DATE, "base_github_run_id": RUN_B, "base_github_sha": SHA_B,
                                          "new_github_run_id": RUN_N, "new_github_sha": SHA_N}, "entries": entries}
    return prof


class P2MigrationV29(unittest.TestCase):
    def _pair_prof(self):
        p = QPair(with_quality=("NEW",))
        return p, p2_profile(p.files("BASE"), p.files("NEW"), p.tickers)

    def test_migration_run_passes(self):
        p, prof = self._pair_prof()
        self.assertEqual(ck.patch_problems(prof["expected_patch"]), [])
        code, out = run_pair(p, profile=prof)
        self.assertEqual(code, 0, out)
        for c in ("D2", "D9", "D7", "C3", "Q0"): self.assertEqual(verdict(out, c), "PASS", f"{c}\n{out}")
        self.assertIn("expected_patch P2_QUALITY_V02_STAGE", out)
        self.assertEqual(verdict(out, "Q", "INFO"), "INFO")      # BASE: pre-P2 run

    def test_summary_entry_unrealized_fails_d7(self):
        p, prof = self._pair_prof()
        e = next(x for x in prof["expected_patch"]["entries"] if x["file"] == "summary.json" and x["path"].endswith("/quality/rated_count"))
        e["new"] = e["new"] + 1
        self.assertEqual(verdict(run_pair(p, profile=prof)[1], "D7"), "FAIL")

    def test_unregistered_summary_change_fails_d7(self):
        p, prof = self._pair_prof()
        prof["expected_patch"]["entries"] = [x for x in prof["expected_patch"]["entries"] if not x["path"].endswith("/quality/score")]
        self.assertEqual(verdict(run_pair(p, profile=prof)[1], "D7"), "FAIL")

    def test_q0_no_valid_ticker_fails(self):
        p, prof = self._pair_prof()
        for doc in p.res["NEW"].values():
            doc["stages"]["quality"]["quality"]["company_type"] = "FINANCIAL"      # in grammar, but not a valid P0 ticker
        prof = p2_profile(p.files("BASE"), p.files("NEW"), p.tickers)
        self.assertEqual(verdict(run_pair(p, profile=prof)[1], "Q0"), "FAIL")

    def test_governed_entry_outside_quality_stage_rejected(self):
        self.assertIsNone(ck.governed_entry_problem("P2_QUALITY_V02_STAGE", f"{QP}/components/fcf_margin/value", {"cfo"}))
        self.assertIsNotNone(ck.governed_entry_problem("P2_QUALITY_V02_STAGE", "/stages/growth/growth/growth/score", {"cfo"}))
        self.assertIsNotNone(ck.governed_entry_problem("P2_QUALITY_V02_STAGE", "/stages/qualityX/status", {"cfo"}))


def p2_pt(entries):
    return {"migration_id": "P2_QUALITY_V02_STAGE", "binding": {"evaluation_date": DATE, "base_github_run_id": RUN_B, "base_github_sha": SHA_B,
                                                                 "new_github_run_id": RUN_N, "new_github_sha": SHA_N}, "entries": entries}


def add_e(f, pth, new): return {"file": f, "path": pth, "op": "add", "base": {"$absent": True}, "new": new}


class P2GrammarV29(unittest.TestCase):
    def ok(self, *entries): self.assertEqual(ck.patch_problems(p2_pt(list(entries))), [])
    def bad(self, *entries): self.assertTrue(ck.patch_problems(p2_pt(list(entries))))

    def test_add_only(self):
        e = add_e("AAPL.json", "/stages/quality/status", "OK")
        self.ok(e)
        self.bad(dict(e, op="replace", base="ERROR"))
        self.bad(dict(e, op="remove", base="OK", new={"$absent": True}))

    def test_list_bounds_match_maxlen(self):
        for m, n in ck.P2_LIST_MAXLEN["upstream_inputs"].items():
            self.ok(add_e("AAPL.json", f"{QP}/components/{m}/upstream_inputs[{n - 1}]/metric", "x"))
            self.bad(add_e("AAPL.json", f"{QP}/components/{m}/upstream_inputs[{n}]/metric", "x"))
        for k in ("debt_as_of", "debt_age_days"):
            self.ok(add_e("AAPL.json", f"{QP}/periods/{k}[1]", 1)); self.bad(add_e("AAPL.json", f"{QP}/periods/{k}[2]", 1))
        self.ok(add_e("AAPL.json", f"{QP}/element/unavailable_components[5]/metric", "x"))
        self.bad(add_e("AAPL.json", f"{QP}/element/unavailable_components[6]/metric", "x"))
        self.bad(add_e("AAPL.json", f"{QP}/element/flags[1]", "x"))
        self.bad(add_e("summary.json", "/records[0]/quality/flags[1]", "x"))

    def test_containers_exact_path_and_type(self):
        self.ok(add_e("AAPL.json", f"{QP}/element/flags", []))
        self.ok(add_e("coverage.json", "/quality/components/net_margin/by_reason_code", {}))
        self.ok(add_e("summary.json", "/records[3]/quality/flags", []))
        self.bad(add_e("AAPL.json", f"{QP}/element/flags", {}))                                # wrong type
        self.bad(add_e("coverage.json", "/quality/element_status_counts/OK", {}))              # not a container path
        self.bad(add_e("AAPL.json", f"{QP}/element/normalized_score_weights", {}))             # grammar path, not a container
        self.bad(add_e("AAPL.json", f"{QP}/element/flags", "x"))                               # scalar at a container path
        self.bad(add_e("coverage.json", "/quality/element_status_counts", {}))                 # unregistered empty block
        self.bad(add_e("AAPL.json", f"{QP}/element/flags", []), add_e("AAPL.json", f"{QP}/element/flags[0]", "x"))

    def test_error_and_financial_paths_outside_grammar(self):
        self.bad(add_e("AAPL.json", "/stages/quality/error/type", "ValueError"))
        self.bad(add_e("AAPL.json", "/stages/quality/quality", None))
        self.bad(add_e("coverage.json", "/stage_status_counts/quality/ERROR", 1))
        self.bad(add_e("coverage.json", "/quality/element_status_counts/NOT_APPLICABLE", 1))
        self.bad(add_e("AAPL.json", f"{QP}/components", {}))

    def test_summary_and_coverage_paths(self):
        self.ok(add_e("summary.json", "/records[0]/stage_statuses/quality", "OK"), add_e("summary.json", "/records[0]/quality/error_type", None),
                add_e("coverage.json", "/quality/stage_error_count", 0), add_e("coverage.json", "/quality/stage_error_tickers", []),
                add_e("coverage.json", "/quality/components/debt_to_cash/by_reason_code/INPUT_INCOMPLETE:cash", 1))
        self.bad(add_e("summary.json", "/records[0]/quality/extra", 1))
        self.bad(add_e("summary.json", "/records[0]/raw_input/sha256", "x"))
        self.bad(add_e("coverage.json", "/quality/components/debt_to_cash/by_reason_code/INPUT_INCOMPLETE:cfo", 1))   # not an input of debt_to_cash


def _mut_new(fn, lab="NEW"):
    p = QPair()
    fn(p.res[lab])
    for doc in (p.res["BASE"] if lab == "NEW" else p.res["NEW"]).values(): pass
    return p


def q_of(res, t): return res[t]["stages"]["quality"]["quality"]


class QualityChecksV29(unittest.TestCase):
    """Mutate NEW (and BASE identically where a run-to-run change would only add D2 noise), assert the Q verdict."""

    def _both(self, fn, profile=None):
        p = QPair()
        for lab in ("NEW", "BASE"): fn(p, lab)
        return run_pair(p, profile=profile)[1]

    def test_q1_structure_extra_key(self):
        out = self._both(lambda p, lab: q_of(p.res[lab], "AAPL")["components"]["net_margin"].update(raw=1))
        self.assertEqual(qv(out, "Q1"), "FAIL")

    def test_q2_error_stage(self):
        def f(p, lab):
            p.res[lab]["LLY"]["stages"]["quality"] = {"status": "ERROR", "quality": None, "error": {"type": "ValueError"}}
        out = self._both(f)
        self.assertEqual(qv(out, "Q2"), "FAIL"); self.assertEqual(qv(out, "Q1"), "PASS", out)
        self.assertEqual(qv(out, "Q6"), "PASS", out); self.assertEqual(qv(out, "Q7"), "PASS", out)

    def test_q2_malformed_error_shape(self):
        out = self._both(lambda p, lab: p.res[lab]["LLY"]["stages"].update(quality={"status": "ERROR", "quality": None, "error": {"type": "X", "message": "m"}}))
        self.assertEqual(qv(out, "Q1"), "FAIL")

    def test_q3_tolerance_boundaries(self):
        for delta, want in ((1e-13, "PASS"), (1e-11, "FAIL")):
            out = self._both(lambda p, lab: q_of(p.res[lab], "AAPL")["element"].update(score=q_of(p.res[lab], "AAPL")["element"]["score"] + delta))
            self.assertEqual(qv(out, "Q3"), want, f"{delta}\n{out}")

    def test_q3_stars_band_boundary(self):
        self.assertEqual(ck.q_band(3.5), 4); self.assertEqual(ck.q_band(3.4999999999999996), 3)
        self.assertEqual(ck.q_band(4.5), 5); self.assertEqual(ck.q_band(1.4999999999999998), 1)

    def test_q3_mutations(self):
        cases = {
            "weight": lambda q: q["components"]["net_margin"].update(weight=0.2),
            "ptc weight": lambda q: q["components"]["profit_to_cash_consistency"].update(weight=0.1),
            "fraction": lambda q: q["element"].update(scored_weight_fraction=0.9),
            "weights keys": lambda q: q["element"]["normalized_score_weights"].pop("net_margin"),
            "stars": lambda q: q["element"].update(stars=1),
            "rating range": lambda q: q["components"]["debt_to_cash"].update(rating=5.5, stars=5),
            "dims": lambda q: q["element"]["assessed_dimensions"].update(leverage="NOT_ASSESSED"),
            "counts": lambda q: q["element"].update(rated_count=5),
            "flags": lambda q: q["element"].update(flags=["NONPOSITIVE_FCF_LEVERAGE_UNASSESSED"]),
            "unavailable": lambda q: q["element"]["unavailable_components"].append({"metric": "net_margin", "status": "OK", "reason_code": None, "upstream_reason_code": None}),
            "net_debt_sign": lambda q: q["components"]["net_debt_to_fcf"].update(net_debt_sign="NEGATIVE"),
            "ok with reason": lambda q: q["components"]["net_margin"].update(reason_code="NON_FINITE_INPUT"),
            "non-ok with value": lambda q: q["components"]["net_margin"].update(status="INVALID", reason_code="NON_FINITE_INPUT"),
        }
        for name, fn in cases.items():
            with self.subTest(name):
                out = self._both(lambda p, lab: fn(q_of(p.res[lab], "AAPL")))
                self.assertEqual(qv(out, "Q3"), "FAIL", out)

    def test_q4_periods(self):
        cases = {
            "flow end": lambda q: q["periods"].update(flow_period_end="2025-06-30"),
            "age": lambda q: q["periods"].update(flow_age_days=1),
            "debt extra": lambda q: (q["periods"]["debt_as_of"].append("2024-12-31"), q["periods"]["debt_age_days"].append(1)),
            "gap": lambda q: q["components"]["net_debt_to_fcf"].update(cash_flow_gap_days=5),
            "accession": lambda q: q["periods"].update(flow_accession_consistent=False),
        }
        for name, fn in cases.items():
            with self.subTest(name):
                self.assertEqual(qv(self._both(lambda p, lab: fn(q_of(p.res[lab], "AAPL"))), "Q4"), "FAIL")

    def test_q4_invalid_input_date_is_structure_fail(self):
        def f(p, lab):
            p.res[lab]["AAPL"]["stages"]["normalization"]["normalized"]["metrics"]["total_debt"]["components"]["current_debt"]["period_end"] = "2025-02-30"
        self.assertEqual(qv(self._both(f), "Q4"), "FAIL")

    def test_q6_coverage(self):
        cases = {"count": lambda c: c["quality"]["element_status_counts"].update(OK=99),
                 "zero key": lambda c: c["quality"]["flag_counts"].update(X=0),
                 "missing N3 key": lambda c: c["quality"].pop("stage_error_tickers"),
                 "stage counts": lambda c: c["stage_status_counts"]["quality"].update(OK=1),
                 "empty instead of absent": lambda c: c["quality"]["components"]["net_margin"]["by_reason_code"].update(NO_REASON_CODE=1)}
        for name, fn in cases.items():
            with self.subTest(name):
                p = QPair(); p.q_cov_mut["NEW"] = fn
                self.assertEqual(qv(run_pair(p, profile=None)[1], "Q6"), "FAIL")

    def test_q6_recompute_edge_rules(self):
        class R: pass
        r = R(); p = QPair()
        r.results = copy.deepcopy(p.res["NEW"])
        r.results["LLY"]["stages"]["quality"] = {"status": "ERROR", "quality": None, "error": {"type": "ValueError"}}
        r.results["AAPL"]["stages"]["quality"]["status"] = None
        r.summary = {"records": [{"ticker": t, "status": "OK"} for t in p.tickers] + [{"ticker": "ZZZ", "status": "ERROR"}]}
        ss, qc = ck.recompute_quality_coverage(r)
        self.assertEqual(ss, {"null": 1, "OK": 1, "ERROR": 1})
        self.assertEqual((qc["stage_error_count"], qc["stage_error_tickers"]), (1, ["LLY"]))
        self.assertEqual(sum(qc["element_status_counts"].values()), 2)          # ERROR ticker not in element counts

    def test_q7_summary(self):
        def rec(s, t): return next(x for x in s["records"] if x["ticker"] == t)
        cases = {"value": lambda s: rec(s, "AAPL")["quality"].update(score=1.0),
                 "type": lambda s: rec(s, "AAPL")["quality"].update(stars=float(rec(s, "AAPL")["quality"]["stars"])),
                 "missing key": lambda s: rec(s, "AAPL")["quality"].pop("error_type"),
                 "swap": lambda s: rec(s, "AAPL").update(quality=copy.deepcopy(rec(s, "GE")["quality"])),
                 "stage status": lambda s: rec(s, "AAPL")["stage_statuses"].update(quality="ERROR"),
                 "duplicate": lambda s: s["records"].append(copy.deepcopy(rec(s, "AAPL"))),
                 "flags null": lambda s: rec(s, "AAPL")["quality"].update(flags=None)}
        for name, fn in cases.items():
            with self.subTest(name):
                p = QPair(); p.q_sum_mut["NEW"] = fn
                self.assertEqual(qv(run_pair(p, profile=None)[1], "Q7"), "FAIL")

    def test_q7_error_row(self):
        p = QPair()
        for lab in ("NEW", "BASE"):
            p.res[lab]["LLY"]["stages"]["quality"] = {"status": "ERROR", "quality": None, "error": {"type": "KeyError"}}
        s = json.loads(p.files("NEW")["summary.json"])
        row = next(x for x in s["records"] if x["ticker"] == "LLY")["quality"]
        self.assertEqual((row["_available"], row["stage_status"], row["error_type"], row["flags"], row["score"]), (False, "ERROR", "KeyError", [], None))


class QGapsV29(unittest.TestCase):
    """Rules found unexercised by the v2.9 code-mutant run (accession null semantics, upstream item copy)."""

    def test_accession_unknown_is_null(self):
        for recorded, want in ((True, "FAIL"), (None, "PASS")):
            p = QPair()
            for lab in ("NEW", "BASE"):
                p.res[lab]["AAPL"]["stages"]["normalization"]["normalized"]["metrics"]["net_income"]["accession"] = None
                q_of(p.res[lab], "AAPL")["periods"]["flow_accession_consistent"] = recorded
            self.assertEqual(qv(run_pair(p, profile=None)[1], "Q4"), want, recorded)

    def test_upstream_item_must_copy_gated_item(self):
        p = QPair()
        for lab in ("NEW", "BASE"):
            ui = q_of(p.res[lab], "GE")["components"]["operating_margin"]["upstream_inputs"]
            next(x for x in ui if x["metric"] == "operating_margin")["reason_code"] = "STALE_PERIOD"
        self.assertEqual(qv(run_pair(p, profile=None)[1], "Q3"), "FAIL")


class QLeakV29(unittest.TestCase):
    def _ge(self, fn, both=True):
        p = QPair()
        for lab in (("NEW", "BASE") if both else ("NEW",)): fn(p.res[lab]["GE"], q_of(p.res[lab], "GE"))
        return qv(run_pair(p, profile=None)[1], "Q5")

    def test_clean_ge_sources_reported(self):
        out = run_pair(QPair(), profile=None)[1]
        self.assertIn("GE.fcf_margin: cfo=DIRECT", out)

    def test_l0_gate_status_mismatch(self):
        self.assertEqual(self._ge(lambda d, q: d["stages"]["normalization"]["normalized"]["metrics"]["total_debt"].update(status="WITHHELD")), "FAIL")

    def test_l1_l2(self):
        self.assertEqual(self._ge(lambda d, q: q["components"]["fcf_margin"].update(value=0.3)), "FAIL")
        self.assertEqual(self._ge(lambda d, q: q["components"]["fcf_margin"].update(status="MISSING")), "FAIL")

    def test_l3a_derived_not_withheld(self):
        def f(d, q):
            d["stages"]["derived_metrics"]["derived"]["derived_metrics"]["fcf"] = ok(0.2)
        self.assertEqual(self._ge(f), "FAIL")

    def test_l3b_reason_names_non_withheld_source(self):
        self.assertEqual(self._ge(lambda d, q: q["components"]["fcf_margin"].update(reason_code="INPUT_WITHHELD:revenue")), "FAIL")

    def test_l7_tainted_weight(self):
        self.assertEqual(self._ge(lambda d, q: q["element"].update(normalized_score_weights={"fcf_margin": 1.0})), "FAIL")

    def test_aux_large_amount(self):
        self.assertEqual(self._ge(lambda d, q: q["limitations"]["roe"].update(reason=f"x {SECRET['cfo']}")), "FAIL")

    def test_upstream_reason_from_unmasked_original_fails_q3(self):
        p = QPair()
        for lab in ("NEW", "BASE"): q_of(p.res[lab], "GE")["components"]["operating_margin"]["upstream_reason_code"] = "STALE_PERIOD"
        self.assertEqual(qv(run_pair(p, profile=None)[1], "Q3"), "FAIL")


def _vec_r(normalized, derived):
    """A minimal ticker for net_debt_to_fcf reason-code vectors: unspecified inputs are OK."""
    nm = {k: {"status": "OK", "value": 1.0} for k in ("total_debt", "cash", "cfo", "capex")}
    dm = {"net_debt": {"status": "OK", "value": 10.0}, "fcf": {"status": "OK", "value": 5.0}}
    for k, v in normalized.items(): nm[k] = v
    for k, v in derived.items(): dm[k] = v
    return {"stages": {"normalization": {"normalized": {"metrics": nm}}, "derived_metrics": {"derived": {"derived_metrics": dm}}}}


def _vec_c(status, rc, ui=None, urc=None, value=None, rating=None, stars=None):
    return {"metric": "net_debt_to_fcf", "status": status, "value": value, "rating": rating, "stars": stars, "weight": QW["net_debt_to_fcf"],
            "reason_code": rc, "upstream_reason_code": urc, "upstream_inputs": ui or [], "role": "INDEPENDENT", "net_debt_sign": None,
            "liquidity_basis": "CASH_AND_CASH_EQUIVALENTS_ONLY", "mixed_period_ratio": True, "cash_flow_gap_days": None,
            "debt_flow_gap_days": [], "balance_flow_gap_days": None}


def _u(m, st, rc=None): return {"metric": m, "status": st, "reason_code": rc}


WH = {"status": "WITHHELD", "value": None}
INV = {"status": "INVALID", "value": None, "reason_code": "X_INV"}
INC_TD = {"status": "INCOMPLETE", "value": None, "reason_code": "STALE_PERIOD"}
INC_C = {"status": "INCOMPLETE", "value": None, "reason_code": "STALE_PERIOD"}
MIS = {"status": "MISSING", "value": None}
U = "UPSTREAM_REASON_UNSPECIFIED"
# id: (normalized, derived, component, expected verdict, rule id expected in the problem text when FAIL)
VECTORS = {
    "T1": ({"cfo": WH, "cash": INV}, {}, _vec_c("WITHHELD", "INPUT_WITHHELD:cfo", [_u("cash", "INVALID", "X_INV"), _u("cfo", "WITHHELD")], U), "PASS", None),
    "T1'": ({"cfo": WH, "cash": INV}, {}, _vec_c("INVALID", "INPUT_INVALID:cash", [_u("cash", "INVALID", "X_INV"), _u("cfo", "WITHHELD")], "X_INV"), "FAIL", "I7-precedence"),
    "T2": ({"cash": INV, "total_debt": INC_TD}, {}, _vec_c("INVALID", "INPUT_INVALID:cash", [_u("total_debt", "INCOMPLETE", "STALE_PERIOD"), _u("cash", "INVALID", "X_INV")], "X_INV"), "PASS", None),
    "T2'": ({"cash": INV, "total_debt": INC_TD}, {}, _vec_c("MISSING", "INPUT_INCOMPLETE:total_debt", [_u("total_debt", "INCOMPLETE", "STALE_PERIOD"), _u("cash", "INVALID", "X_INV")], "STALE_PERIOD"), "FAIL", "I7-precedence"),
    "T3": ({"total_debt": INC_TD, "cash": MIS}, {}, _vec_c("MISSING", "INPUT_INCOMPLETE:total_debt", [_u("total_debt", "INCOMPLETE", "STALE_PERIOD"), _u("cash", "MISSING")], "STALE_PERIOD"), "PASS", None),
    "T3'": ({"total_debt": INC_TD, "cash": MIS}, {}, _vec_c("MISSING", "INPUT_MISSING:cash", [_u("total_debt", "INCOMPLETE", "STALE_PERIOD"), _u("cash", "MISSING")], U), "FAIL", "I7-prefix"),
    "T4a": ({"total_debt": INC_TD, "cash": INC_C}, {}, _vec_c("MISSING", "INPUT_INCOMPLETE:total_debt", [_u("total_debt", "INCOMPLETE", "STALE_PERIOD"), _u("cash", "INCOMPLETE", "STALE_PERIOD")], "STALE_PERIOD"), "PASS", None),
    "T4b": ({"total_debt": INC_TD, "cash": INC_C}, {}, _vec_c("MISSING", "INPUT_INCOMPLETE:cash", [_u("total_debt", "INCOMPLETE", "STALE_PERIOD"), _u("cash", "INCOMPLETE", "STALE_PERIOD")], "STALE_PERIOD"), "PASS", None),
    "T4'": ({"total_debt": INC_TD, "cash": INC_C}, {}, _vec_c("MISSING", "INPUT_MISSING:cash", [_u("total_debt", "INCOMPLETE", "STALE_PERIOD"), _u("cash", "INCOMPLETE", "STALE_PERIOD")], "STALE_PERIOD"), "FAIL", "I7-prefix"),
    "T5": ({"cash": INV}, {}, _vec_c("INVALID", "NON_FINITE_INPUT"), "FAIL", "I7-upstream-set"),
    "T6": ({}, {"fcf": {"status": "OK", "value": -5.0}, "net_debt": {"status": "OK", "value": 10.0}}, _vec_c("OK", None, value=-2.0, rating=1.0, stars=1), "FAIL", "E1-required"),
    "T6'": ({}, {"fcf": {"status": "OK", "value": -5.0}, "net_debt": {"status": "OK", "value": 10.0}}, _vec_c("OK", "NONPOSITIVE_FCF_WITH_NET_DEBT", rating=1.0, stars=1), "PASS", None),
    "T7": ({}, {"fcf": {"status": "OK", "value": 5.0}, "net_debt": {"status": "OK", "value": 10.0}}, _vec_c("OK", "NONPOSITIVE_FCF_WITH_NET_DEBT", rating=1.0, stars=1), "FAIL", "E1-condition"),
    "T7'": ({}, {"fcf": {"status": "OK", "value": -5.0}, "net_debt": {"status": "OK", "value": -3.0}}, _vec_c("OK", "NONPOSITIVE_FCF_WITH_NET_DEBT", rating=1.0, stars=1), "FAIL", "E1-condition"),
    "T8": ({"cash": {"status": "STALE", "value": None}}, {}, _vec_c("INVALID", "INPUT_INVALID:cash", [_u("cash", "STALE")], U), "PASS", None),
    "T9": ({"cfo": WH, "total_debt": INC_TD}, {}, _vec_c("WITHHELD", "INPUT_WITHHELD:cfo", [_u("cfo", "WITHHELD")], U), "FAIL", "I7-upstream-set"),
}


class ReasonCodeVectorsV29(unittest.TestCase):
    def test_sixteen_vectors(self):
        self.assertEqual(len(VECTORS), 16)
        for vid, (nm, dm, comp, want, rule) in VECTORS.items():
            with self.subTest(vid):
                got = ck.q_component_problems("T", _vec_r(nm, dm), "net_debt_to_fcf", comp)
                if want == "PASS": self.assertEqual(got, [], vid)
                else:
                    self.assertTrue(got, vid)
                    self.assertTrue(any(rule in x for x in got), f"{vid}: {got}")


class DebtDatesV29(unittest.TestCase):
    def td(self, **kw):
        t = {"status": "OK", "value": 20_000, "components": {
            "current_debt": {"status": "OK", "value": 5_000, "concept": "LongTermDebtCurrent", "period_end": "2026-09-26"},
            "noncurrent_debt": {"status": "OK", "value": 15_000, "concept": "LongTermDebtNoncurrent", "period_end": "2026-09-26"}}}
        t.update(kw); return t

    def applied(self, over=None):
        rows = [{"role": "current_debt", "concept": "LongTermDebtCurrent", "value": 5_000, "period_end": "2026-09-26"},
                {"role": "short_term_component", "concept": "CommercialPaper", "value": 1_000, "period_end": "2026-09-26"},
                {"role": "noncurrent_debt", "concept": "LongTermDebtNoncurrent", "value": 15_000, "period_end": "2026-09-26"}]
        for i, kv in (over or {}).items(): rows[i].update(kv)
        return self.td(value=sum(r["value"] for r in rows), component_sum={"applied": True, "components": rows})

    def test_not_applied(self):
        self.assertEqual(ck.q_debt_dates(self.td()), (["2026-09-26"], []))
        t = self.td(); t["components"]["noncurrent_debt"]["period_end"] = "2026-06-30"
        self.assertEqual(ck.q_debt_dates(t)[0], ["2026-06-30", "2026-09-26"])
        self.assertTrue(ck.q_debt_dates(self.td(value=1))[1])

    def test_applied(self):
        self.assertEqual(ck.q_debt_dates(self.applied()), (["2026-09-26"], []))
        self.assertTrue(ck.q_debt_dates(self.applied({0: {"concept": "DebtCurrent"}}))[1])           # same date, different concept
        self.assertTrue(ck.q_debt_dates(self.applied({1: {"period_end": "2026-06-30"}}))[1])          # A-5
        t = self.applied(); t["component_sum"]["applied"] = False
        self.assertTrue(ck.q_debt_dates(t)[1])
        t = self.applied(); t["component_sum"]["components"].pop(1)
        self.assertTrue(ck.q_debt_dates(t)[1])

    def test_scope_alignment_and_formats(self):
        self.assertEqual(ck.q_debt_dates(self.td(scope_alignment={"period_end": "2026-09-26"}))[1], [])
        self.assertTrue(ck.q_debt_dates(self.td(scope_alignment={"period_end": "2026-06-30"}))[1])
        t = self.td(); t["components"]["current_debt"]["period_end"] = "2026-09-26T00:00:00"
        self.assertTrue(ck.q_debt_dates(t)[1])
        self.assertEqual(ck.q_debt_dates({"status": "INCOMPLETE", "scope_alignment": {"period_end": "bad"}}), ([], []))


class DirectRuleTestsV29(unittest.TestCase):
    """Audit F-8: rules that had no test of their own. Each asserts the rule's own message (not just any FAIL)."""

    def test_l3d_no_withheld_source(self):
        # Normal: the clean GE fixture -> no L3d message.
        doc = add_quality(q_ticker("GE", "V2"))
        fail, _r, _i = ck.q_leak_problems("GE", doc, [])
        self.assertFalse([x for x in fail if "L3d" in x], fail)
        # Abnormal: operating_income is withheld by the gate, but the gated normalized item and the derived
        # operating_margin are left un-withheld -> operating_margin is tainted with no WITHHELD source. (L3d is only
        # reachable together with L0 / L3a, which is why it is a defensive rule; its own message must still appear.)
        bad = copy.deepcopy(doc)
        bad["stages"]["normalization"]["normalized"]["metrics"]["operating_income"] = metric("operating_income", 40_000)
        bad["stages"]["derived_metrics"]["derived"]["derived_metrics"]["operating_margin"] = ok(0.4)
        fail, _r, _i = ck.q_leak_problems("GE", bad, [])
        self.assertIn("GE.operating_margin: L3d no withheld input among direct/derived sources", fail)
        self.assertFalse([x for x in fail if "L3d" in x and "operating_margin" not in x], fail)

    def _td(self, **kw):
        t = {"status": "OK", "value": 20_000, "components": {
            "current_debt": {"status": "OK", "value": 5_000, "concept": "LongTermDebtCurrent", "period_end": "2026-09-26"},
            "noncurrent_debt": {"status": "OK", "value": 15_000, "concept": "LongTermDebtNoncurrent", "period_end": "2026-09-26"}}}
        t.update(kw); return t

    def test_i9d_b1_component_key_set(self):
        B1 = ["I9-D B-1/A-4 components must be exactly current_debt and noncurrent_debt, both OK"]
        self.assertEqual(ck.q_debt_dates(self._td()), (["2026-09-26"], []))
        extra = self._td(); extra["components"]["short_term_debt"] = {"status": "OK", "value": 0, "period_end": "2026-09-26"}
        missing = self._td(); missing["components"].pop("noncurrent_debt")
        not_ok = self._td(); not_ok["components"]["current_debt"]["status"] = "INCOMPLETE"
        not_dict = self._td(components=[])
        for name, td in (("extra key", extra), ("missing key", missing), ("component not OK", not_ok), ("not an object", not_dict)):
            with self.subTest(name):
                self.assertEqual(ck.q_debt_dates(td), ([], B1))

    def test_i9d_a3_component_sum_total(self):
        rows = [{"role": "current_debt", "concept": "LongTermDebtCurrent", "value": 5_000, "period_end": "2026-09-26"},
                {"role": "short_term_component", "concept": "CommercialPaper", "value": 1_000, "period_end": "2026-09-26"},
                {"role": "noncurrent_debt", "concept": "LongTermDebtNoncurrent", "value": 15_000, "period_end": "2026-09-26"}]
        good = self._td(value=21_000, component_sum={"applied": True, "components": copy.deepcopy(rows)})
        self.assertEqual(ck.q_debt_dates(good), (["2026-09-26"], []))
        off = self._td(value=21_001, component_sum={"applied": True, "components": copy.deepcopy(rows)})
        self.assertEqual(ck.q_debt_dates(off), ([], ["I9-D A-3 component_sum total != total_debt value"]))
        nonfinite = copy.deepcopy(rows); nonfinite[1]["value"] = "1000"
        self.assertEqual(ck.q_debt_dates(self._td(value=21_000, component_sum={"applied": True, "components": nonfinite})),
                         ([], ["I9-D A-3 component_sum values"]))


class ValidP0V29(unittest.TestCase):
    def test_conditions(self):
        good = add_quality(q_ticker("AAPL", "V2"))
        self.assertTrue(ck.q_valid_p0(good))
        missing = copy.deepcopy(good); missing["stages"]["quality"]["quality"]["element"]["status"] = "MISSING"
        self.assertTrue(ck.q_valid_p0(missing))
        for name, fn in {"financial": lambda d: (d.update(company_type="FINANCIAL"), d["stages"]["quality"]["quality"].update(company_type="FINANCIAL")),
                         "empty": lambda d: (d.update(company_type=""), d["stages"]["quality"]["quality"].update(company_type="")),
                         "unregistered": lambda d: (d.update(company_type="BANK"), d["stages"]["quality"]["quality"].update(company_type="BANK")),
                         "mismatch": lambda d: d["stages"]["quality"]["quality"].update(company_type="FINANCIAL"),
                         "error": lambda d: d["stages"].update(quality={"status": "ERROR", "quality": None, "error": {"type": "X"}}),
                         "component missing": lambda d: d["stages"]["quality"]["quality"]["components"].pop("debt_to_cash"),
                         "component keys": lambda d: d["stages"]["quality"]["quality"]["components"]["debt_to_cash"].pop("liquidity_basis")}.items():
            with self.subTest(name):
                d = copy.deepcopy(good); fn(d)
                self.assertFalse(ck.q_valid_p0(d))




# ---------------------------------------------------------------- v2.10: F-7 composite closure (B8), in-ticker leak (F2), M3
def close_debt(r, parts=("current_debt",), composite=True, **mask_extra):
    """Apply the F-7 gate outcome to one fixture ticker: parts withheld (masked, originals kept) and, if composite,
    total_debt masked with the composite basis (moved out of the other lists, original kept)."""
    st = r["stages"]; g = st["eligibility_gate"]; nm = st["normalization"]["normalized"]["metrics"]
    for x in parts:
        g["withheld"].append(x); g["unmasked_originals"][x] = metric(x, 5_000 if x == "current_debt" else 15_000)
        nm[x] = {"metric": x, "status": "WITHHELD", "value": None}
    if composite:
        for k in ("scoped", "no_record", "not_yet_available"):
            if "total_debt" in g[k]: g[k].remove("total_debt")
        g["unmasked_originals"]["total_debt"] = nm["total_debt"]; g["withheld"].append("total_debt")
        e = {"governance_status": "WITHHELD", "basis": ck.COMPOSITE_WITHHELD_BASIS,
             "withheld_components": [x for x in ("current_debt", "noncurrent_debt") if x in parts]}
        e.update(mask_extra)
        nm["total_debt"] = {"status": "WITHHELD", "value": None, "unit": "USD", "reason": "composite", "eligibility": e, "original_status": "OK"}
    return nm


def b8_pair(fn, labs=("NEW", "BASE"), t="GE"):
    p = Pair()
    for lab in labs: fn(p.res[lab][t])
    return run_pair(p, profile=None)[1]


class CompositeClosureV210(unittest.TestCase):
    def test_clean_pair_passes_and_counts(self):
        out = run_pair(Pair(), profile=None)[1]
        for lab in ("NEW", "BASE"): self.assertEqual(verdict(out, "B8", lab), "PASS", out)
        self.assertIn("3 ticker(s) checked, 0 composite mask(s); excluded: none", out)

    def test_closure_each_part_passes(self):
        for parts in (("current_debt",), ("noncurrent_debt",), ("current_debt", "noncurrent_debt")):
            out = b8_pair(lambda r: close_debt(r, parts))
            for lab in ("NEW", "BASE"): self.assertEqual(verdict(out, "B8", lab), "PASS", f"{parts}\n{out}")
            self.assertIn("1 composite mask(s)", out)
            self.assertNotIn("composite closure violated", out)

    def test_c1_component_without_composite_fails(self):
        out = b8_pair(lambda r: close_debt(r, ("noncurrent_debt",), composite=False))
        for lab in ("NEW", "BASE"): self.assertEqual(verdict(out, "B8", lab), "FAIL", out)
        self.assertIn("C1 total_debt not withheld while component(s) ['noncurrent_debt'] are withheld", out)

    def test_violation_in_base_only_fails_base(self):
        out = b8_pair(lambda r: close_debt(r, composite=False), labs=("BASE",))
        self.assertEqual(verdict(out, "B8", "BASE"), "FAIL", out); self.assertEqual(verdict(out, "B8", "NEW"), "PASS", out)

    def test_c2_withheld_components_must_match_in_order(self):
        both = ("current_debt", "noncurrent_debt")
        for parts, wc in ((("current_debt",), ["noncurrent_debt"]), (both, ["noncurrent_debt", "current_debt"]),
                          (both, ["current_debt"]), (("current_debt",), []), (("current_debt",), "current_debt"), (("current_debt",), None)):
            out = b8_pair(lambda r: close_debt(r, parts, withheld_components=wc))
            self.assertEqual(verdict(out, "B8", "NEW"), "FAIL", f"{parts} {wc}\n{out}"); self.assertIn("C2 total_debt withheld_components", out)

    def test_c2_row_references_on_composite_mask_fail(self):
        for k in ck.COMPOSITE_MASK_ROW_REFS:
            out = b8_pair(lambda r: close_debt(r, **{k: "X"}))
            self.assertEqual(verdict(out, "B8", "NEW"), "FAIL", out); self.assertIn(f"composite mask carries row reference(s) ['{k}']", out)

    def test_c3_basis_only_on_withheld_composite_with_known_value(self):
        out = b8_pair(lambda r: close_debt(r, basis="SOMETHING_ELSE"))
        self.assertEqual(verdict(out, "B8", "NEW"), "FAIL", out); self.assertIn("C3 total_debt", out)
        def basis_on_eligible(r):   # total_debt stays ELIGIBLE (no component withheld) but carries a composite basis
            r["stages"]["normalization"]["normalized"]["metrics"]["total_debt"]["eligibility"]["basis"] = ck.COMPOSITE_WITHHELD_BASIS
        out = b8_pair(basis_on_eligible)
        self.assertEqual(verdict(out, "B8", "NEW"), "FAIL", out); self.assertIn("C3 total_debt", out)
        def basis_on_cfo(r):
            r["stages"]["normalization"]["normalized"]["metrics"]["cfo"]["eligibility"] = {"governance_status": "WITHHELD", "basis": ck.COMPOSITE_WITHHELD_BASIS}
        out = b8_pair(basis_on_cfo)
        self.assertEqual(verdict(out, "B8", "NEW"), "FAIL", out); self.assertIn("C3 cfo", out)

    def test_c4_masked_record_keeping_components_fails(self):
        def keep(r):
            nm = close_debt(r); nm["total_debt"]["components"] = {"current_debt": {"status": "WITHHELD", "value": None},
                                                                  "noncurrent_debt": {"status": "WITHHELD", "value": None}}
        out = b8_pair(keep)
        self.assertEqual(verdict(out, "B8", "NEW"), "FAIL", out); self.assertIn("C4 total_debt masked record keeps components", out)

    def test_own_row_withheld_total_debt_passes(self):
        def own(r):
            st = r["stages"]; g = st["eligibility_gate"]; nm = st["normalization"]["normalized"]["metrics"]
            g["scoped"].remove("total_debt"); g["withheld"].append("total_debt"); g["unmasked_originals"]["total_debt"] = nm["total_debt"]
            nm["total_debt"] = {"status": "WITHHELD", "value": None, "unit": "USD", "reason": "row",
                                "eligibility": {"governance_status": "WITHHELD", "outcome": "3", "decision_ref": "D", "policy_version": "V1"}}
        out = b8_pair(own)
        for lab in ("NEW", "BASE"): self.assertEqual(verdict(out, "B8", lab), "PASS", out)

    def test_exclusions_are_counted_not_passed(self):
        out = b8_pair(lambda r: r["stages"]["eligibility_gate"].pop("relabelled"), t="LLY")
        self.assertEqual(verdict(out, "B0", "NEW"), "FAIL", out)
        self.assertIn("2 ticker(s) checked, 0 composite mask(s); excluded: gate malformed (B0) 1", out)

    def test_nothing_checked_is_info_not_pass(self):
        p = Pair()
        for lab in ("NEW", "BASE"):
            for t in p.tickers: p.res[lab][t]["stages"]["eligibility_gate"]["status"] = "BROKEN"
        out = run_pair(p, profile=None)[1]
        for lab in ("NEW", "BASE"): self.assertEqual(verdict(out, "B8", lab), "INFO", out)
        self.assertIn("0 ticker(s) checked, 0 composite mask(s); excluded: gate status not OK 3", out)

    def test_unit_problems_name_rules_and_metrics_only(self):
        r = ticker("GE", "V2"); close_debt(r, composite=False)
        p = ck.composite_closure_problems(r)
        self.assertEqual(p, ["C1 total_debt not withheld while component(s) ['current_debt'] are withheld"])
        self.assertFalse(any(ch.isdigit() for ch in __import__("re").sub(r"\bC[1-4]\b", "", "".join(p))))   # rule ids aside: no amounts


class TickerLeakV210(unittest.TestCase):
    def test_clean_pair_passes_with_targets(self):
        out = run_pair(Pair(), profile=None)[1]
        for lab in ("NEW", "BASE"): self.assertEqual(verdict(out, "F2", lab), "PASS", out)
        self.assertIn("1 ticker(s) with originals, 3 amount(s) scanned", out)

    def test_audit_copy_is_the_only_exclusion(self):
        r = ticker("GE", "V2"); before = copy.deepcopy(r)
        self.assertEqual(ck.ticker_leak_scan("GE", r), ([], [], 3))       # targets live only in the audit copy
        self.assertEqual(r, before)                                       # the scan never mutates the result
        r["stages"]["eligibility_gate"]["note"] = {"value": SECRET["cfo"]}
        self.assertEqual(ck.ticker_leak_scan("GE", r)[0], ["/stages/eligibility_gate/note/value"])
        r = ticker("GE", "V2"); r["stages"]["unmasked_originals"] = {"cfo": metric("cfo", SECRET["cfo"])}   # same key elsewhere
        self.assertEqual(ck.ticker_leak_scan("GE", r)[0], ["/stages/unmasked_originals/cfo/value"])

    def test_no_originals_is_not_scanned(self):
        self.assertIsNone(ck.ticker_leak_scan("AAPL", ticker("AAPL", "V2")))

    def test_nested_component_leak_fails_location_only(self):
        out = b8_pair(lambda r: close_debt(r, composite=False))
        for lab in ("NEW", "BASE"): self.assertEqual(verdict(out, "F2", lab), "FAIL", out)
        line = next(l for l in out.splitlines() if " F2 " in l and "NEW" in l)
        self.assertIn("GE/stages/normalization/normalized/metrics/total_debt/components/current_debt/value", line)
        self.assertNotIn("5000", line.replace(",", ""))

    def test_composite_mask_removes_the_leak(self):
        out = b8_pair(lambda r: close_debt(r))
        for lab in ("NEW", "BASE"): self.assertEqual(verdict(out, "F2", lab), "PASS", out)

    def test_other_ticker_value_is_not_attributed(self):
        def aapl(r): r["stages"]["normalization"]["normalized"]["metrics"]["cfo"] = metric("cfo", SECRET["cfo"])
        out = b8_pair(aapl, t="AAPL")
        for lab in ("NEW", "BASE"): self.assertEqual(verdict(out, "F2", lab), "PASS", out)

    def test_precision_boundaries_reuse_scan_json_rules(self):
        def scan(target, doc_value, key="value", where="cfo_yoy"):
            r = ticker("GE", "V2"); r["stages"]["eligibility_gate"]["unmasked_originals"] = {"cfo": metric("cfo", target)}
            r["stages"]["probe"] = {where: {key: doc_value}}
            f, rv, _ = ck.ticker_leak_scan("GE", r); return ("FAIL" if f else "REVIEW" if rv else "PASS")
        self.assertEqual(scan(5_123_000_000, 5_123_000_000.4), "FAIL")       # large: rounded display (+-0.5) matches
        self.assertEqual(scan(5_123_000_000, 5_123_000_000.6), "PASS")
        self.assertEqual(scan(5_123_000_000, "5,123,000,000"), "FAIL")      # formatted string
        self.assertEqual(scan(-1_234_000_000, -1_234_000_000.0), "FAIL")    # int target vs float token
        self.assertEqual(scan(7, 7.0), "FAIL")                              # small, value key, path names the metric
        self.assertEqual(scan(7, 7.0000001), "PASS")                        # small values: exact only
        self.assertEqual(scan(7, 7, key="count", where="misc"), "REVIEW")   # small elsewhere: ambiguous
        self.assertEqual(scan(0, 0, key="count", where="misc"), "PASS")     # zero elsewhere is never flagged


class CompositeMapV210(unittest.TestCase):
    _registry = MappingDrift._registry

    def _m3(self, tail):
        with tempfile.TemporaryDirectory() as tmp:
            return ck.composite_mapping_drift(self._registry(tmp, composite_tail=tail))

    def test_identical_passes_and_real_checkout_passes(self):
        self.assertEqual(self._m3(None)[0], "PASS")
        self.assertEqual(ck.composite_mapping_drift(ck.default_repo_root())[0], "PASS")   # production b5bcb27+ registry
        with tempfile.TemporaryDirectory() as tmp:
            code, out = run_pair(Pair(), extra=("--repo-root", MappingDrift._registry(self, tmp)))
        self.assertEqual(verdict(out, "M3"), "PASS", out)

    def test_no_repo_is_review(self):
        self.assertEqual(ck.composite_mapping_drift(None)[0], "REVIEW")

    def test_drift_and_unverifiable_are_review(self):
        b = repr(ck.COMPOSITE_WITHHELD_BASIS)
        cases = {
            "parts order": f"COMPOSITE_GOVERNED_METRICS = {{'total_debt': ('noncurrent_debt', 'current_debt')}}\nCOMPOSITE_WITHHELD_BASIS = {b}\n",
            "extra composite": f"COMPOSITE_GOVERNED_METRICS = {{'total_debt': ('current_debt', 'noncurrent_debt'), 'x': ('a',)}}\nCOMPOSITE_WITHHELD_BASIS = {b}\n",
            "basis": "COMPOSITE_GOVERNED_METRICS = {'total_debt': ('current_debt', 'noncurrent_debt')}\nCOMPOSITE_WITHHELD_BASIS = 'OTHER'\n",
            "missing": f"COMPOSITE_WITHHELD_BASIS = {b}\n",
            "non-literal": f"COMPOSITE_GOVERNED_METRICS = dict(total_debt=('current_debt', 'noncurrent_debt'))\nCOMPOSITE_WITHHELD_BASIS = {b}\n",
            "basis type": "COMPOSITE_GOVERNED_METRICS = {'total_debt': ('current_debt', 'noncurrent_debt')}\nCOMPOSITE_WITHHELD_BASIS = 3\n",
            "parts type": f"COMPOSITE_GOVERNED_METRICS = {{'total_debt': 'current_debt'}}\nCOMPOSITE_WITHHELD_BASIS = {b}\n",
            "duplicate": f"COMPOSITE_GOVERNED_METRICS = {{}}\nCOMPOSITE_GOVERNED_METRICS = {{}}\nCOMPOSITE_WITHHELD_BASIS = {b}\n",
        }
        for name, tail in cases.items():
            v, d = self._m3(tail)
            self.assertEqual(v, "REVIEW", f"{name}: {d}")



# ---------------------------------------------------------------- v2.11: M2 Quality v0.2 production constants parity
M2_FILES = tuple(ck.QUALITY_PARITY_SOURCES.values())


def m2_repo(tmp, edits=(), drop=()):
    """Copy the four production sources (read as text, never imported) into tmp; apply edits
    (file, anchor, old, new): the first `old` after `anchor` (which must occur exactly once) becomes `new`."""
    texts = {f: (REPO / f).read_text(encoding="utf-8") for f in M2_FILES}
    for f, anchor, old, new in edits:
        t = texts[f]; assert t.count(anchor) == 1, (f, anchor)
        i = t.index(anchor); j = t.index(old, i)
        texts[f] = t[:j] + new + t[j + len(old):]
    for f, t in texts.items():
        if f in drop: continue
        d = os.path.join(tmp, os.path.dirname(f)); os.makedirs(d, exist_ok=True)
        with open(os.path.join(tmp, f), "w", encoding="utf-8") as fh: fh.write(t)
    return tmp


def m2(edits=(), drop=()):
    with tempfile.TemporaryDirectory() as tmp:
        return ck.quality_parity(m2_repo(tmp, edits, drop))


QF, BF, CF, EF = M2_FILES
M2_DRIFTS = {   # one per comparison row; the detail must name the constant
    "schema": ((QF, "QUALITY_V02_SCHEMA_VERSION = ", '"quality_v0.2"', '"quality_v0.3"'), "QUALITY_V02_SCHEMA_VERSION"),
    "base weight value": ((QF, "_QUALITY_V02_BASE_WEIGHTS = {", '"net_margin": 0.10', '"net_margin": 0.11'), "_QUALITY_V02_BASE_WEIGHTS['net_margin']"),
    "base weight key": ((QF, "_QUALITY_V02_BASE_WEIGHTS = {", '"debt_to_cash": 0.05,', '"debt_to_cash": 0.05, "roe": 0.0,'), "_QUALITY_V02_BASE_WEIGHTS['roe']"),
    "independent order": ((QF, "QUALITY_V02_INDEPENDENT_METRICS = (", '"operating_margin",\n    "net_margin",', '"net_margin",\n    "operating_margin",'), "QUALITY_V02_INDEPENDENT_METRICS"),
    "informational": ((QF, "QUALITY_V02_INFORMATIONAL_METRICS = {", '"fcf_conversion"', '"fcf_margin"'), "QUALITY_V02_INFORMATIONAL_METRICS['profit_to_cash_consistency']"),
    "dimensions": ((QF, "QUALITY_V02_DIMENSIONS = {", '("fcf_conversion",)', '("fcf_conversion", "net_margin")'), "QUALITY_V02_DIMENSIONS['cash_conversion']"),
    "min rated": ((QF, "QUALITY_V02_MIN_RATED = 3", "= 3", "= 2"), "QUALITY_V02_MIN_RATED:"),
    "min rated type": ((QF, "QUALITY_V02_MIN_RATED = 3", "= 3", "= 3.0"), "QUALITY_V02_MIN_RATED:"),
    "min rated + nm": ((QF, "QUALITY_V02_MIN_RATED_PLUS_NOT_MEANINGFUL = 4", "= 4", "= 5"), "QUALITY_V02_MIN_RATED_PLUS_NOT_MEANINGFUL"),
    "reason code added": ((QF, "QUALITY_REASON_CODES = frozenset({", '"COMPANY_TYPE_FINANCIAL",', '"COMPANY_TYPE_FINANCIAL",\n    "STALE_INPUT",'), "QUALITY_REASON_CODES: production-only ['STALE_INPUT']"),
    "reason code removed": ((QF, "QUALITY_REASON_CODES = frozenset({", '    "FLOW_UNIT_MISMATCH",\n', ''), "checker-only ['FLOW_UNIT_MISMATCH']"),
    "flags": ((QF, "QUALITY_V02_FLAGS = frozenset({", '"NONPOSITIVE_FCF_LEVERAGE_UNASSESSED",', '"NONPOSITIVE_FCF_LEVERAGE_UNASSESSED", "X_FLAG",'), "QUALITY_V02_FLAGS"),
    "liquidity basis": ((QF, "LIQUIDITY_BASIS_CASH_ONLY = ", '"CASH_AND_CASH_EQUIVALENTS_ONLY"', '"CASH_AND_SHORT_TERM_INVESTMENTS"'), "LIQUIDITY_BASIS_CASH_ONLY"),
    "flow basis": ((QF, "FLOW_BASIS_ANNUAL_FY = ", '"ANNUAL_FY"', '"TTM"'), "FLOW_BASIS_ANNUAL_FY"),
    "component statuses": ((QF, "_V02_COMPONENT_STATUSES = frozenset({", '"NOT_MEANINGFUL",', '"NOT_MEANINGFUL", "STALE",'), "_V02_COMPONENT_STATUSES"),
    "flow inputs order": ((QF, "_FLOW_INPUTS = (", '"revenue", "operating_income"', '"operating_income", "revenue"'), "_FLOW_INPUTS"),
    "flow signature order": ((QF, "_FLOW_SIGNATURE_KEYS = (", '"period_start", "period_end"', '"period_end", "period_start"'), "_FLOW_SIGNATURE_KEYS"),
    "inputs normalized": ((QF, "_V02_INPUTS = {", '"debt_to_cash": (("total_debt", "cash")', '"debt_to_cash": (("total_debt", "cash", "revenue")'), "_V02_INPUTS['debt_to_cash'][0]"),
    "inputs derived": ((QF, "_V02_INPUTS = {", '("debt_to_cash",), False', '("debt_to_cash", "net_debt"), False'), "_V02_INPUTS['debt_to_cash'][1]"),
    "inputs uses flow": ((QF, "_V02_INPUTS = {", '("debt_to_cash",), False', '("debt_to_cash",), True'), "_V02_INPUTS['debt_to_cash'][2]"),
    "metric set": ((QF, "_V02_INPUTS = {", '    "net_margin": (', '    "roe": (("net_income",), (), True, False),\n    "net_margin": ('), "_V02_INPUTS keys (Q_METRICS, order)"),
    "upstream order": ((QF, "_UPSTREAM_PRECEDENCE = (", '"WITHHELD", "INVALID"', '"INVALID", "WITHHELD"'), "_UPSTREAM_PRECEDENCE"),
    "upstream map": ((QF, "_UPSTREAM_TO_V02 = {", '"INCOMPLETE": ("MISSING"', '"INCOMPLETE": ("INVALID"'), "_UPSTREAM_TO_V02['INCOMPLETE']"),
    "star threshold": ((QF, "def _stars_from_rating(", "rating >= 3.5", "rating >= 3.0"), "_stars_from_rating bands"),
    "star stars": ((QF, "def _stars_from_rating(", "return 4", "return 3"), "_stars_from_rating bands"),
    "star floor": ((QF, "def _stars_from_rating(", "    return 1\n", "    return 0\n"), "_stars_from_rating floor"),
    "summary keys order": ((BF, "QUALITY_SUMMARY_KEYS = (", '"stage_status", "error_type"', '"error_type", "stage_status"'), "QUALITY_SUMMARY_KEYS"),
    "company types": ((CF, "COMPANY_TYPE_VALUES = frozenset({", '"FINANCIAL"})', '"FINANCIAL", "REIT"})'), "COMPANY_TYPE_VALUES"),
    "governed inputs": ((EF, "GOVERNED_METRICS = (", '"total_debt",\n)', '"total_debt",\n    "revenue",\n)'), "Q_GOVERNED_INPUTS"),
    "debt components": ((EF, "COMPOSITE_GOVERNED_METRICS = ", '("current_debt", "noncurrent_debt")', '("noncurrent_debt", "current_debt")'), "Q_DEBT_COMPONENTS"),
}


class QualityParityV211(unittest.TestCase):
    def test_real_checkout_passes_every_comparison(self):
        v, d = ck.quality_parity(ck.default_repo_root())
        self.assertEqual(v, "PASS", d); self.assertIn("44 comparison(s) equal", d)
        self.assertEqual(m2()[0], "PASS")

    # "No production import" is checked in a fresh interpreter with every `src` import blocked: in the full suite
    # other test files import production modules into this process, so a global sys.modules check is not meaningful.
    _M2_NO_IMPORT_PROBE = r"""
import importlib.util, json, sys
attempts = []
class _BlockSrc:
    def find_spec(self, name, path=None, target=None):
        if name == "src" or name.startswith("src."):
            attempts.append(name)
            raise ImportError("production import blocked: " + name)
        return None
sys.meta_path.insert(0, _BlockSrc())
spec = importlib.util.spec_from_file_location("step23_checker_v2_3", sys.argv[1])
ck = importlib.util.module_from_spec(spec); sys.modules[spec.name] = ck; spec.loader.exec_module(ck)
v, d = ck.quality_parity(sys.argv[2])
print(json.dumps({"verdict": v, "attempts": attempts,
                  "src_modules": sorted(m for m in sys.modules if m == "src" or m.startswith("src."))}))
"""

    def test_parity_reads_production_as_text_only(self):
        import subprocess
        with tempfile.TemporaryDirectory() as tmp:                     # neutral cwd; -I: isolated, no cwd on sys.path
            r = subprocess.run([sys.executable, "-I", "-c", self._M2_NO_IMPORT_PROBE, str(REPO / "scripts" / "step23_checker_v2_3.py"), str(REPO)],
                               cwd=tmp, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        got = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(got, {"verdict": "PASS", "attempts": [], "src_modules": []})

    def test_emitted_only_with_quality(self):
        out = run_pair(QPair(), profile=None)[1]
        self.assertEqual(verdict(out, "M2", "MAP"), "PASS", out)
        self.assertEqual(sum(1 for l in out.splitlines() if (m := VERDICT_RE.match(l)) and m.group(3) == "M2"), 1)
        self.assertIsNone(verdict(run_pair(Pair(), profile=None)[1], "M2"))

    def test_each_drift_is_review_and_named(self):
        for name, (edit, needle) in M2_DRIFTS.items():
            v, d = m2((edit,))
            self.assertEqual(v, "REVIEW", f"{name}: {d}"); self.assertIn(needle, d, name)

    def test_unverifiable_is_review(self):
        cases = {
            "name absent": ((QF, "QUALITY_V02_FLAGS = ", "QUALITY_V02_FLAGS = ", "QUALITY_V02_FLAGZ = "),),
            "duplicate": ((QF, "QUALITY_V02_MIN_RATED = 3", "QUALITY_V02_MIN_RATED = 3", "QUALITY_V02_MIN_RATED = 3\nQUALITY_V02_MIN_RATED = 3"),),
            "augmented": ((QF, "QUALITY_V02_MIN_RATED = 3", "QUALITY_V02_MIN_RATED = 3", "QUALITY_V02_MIN_RATED = 3\nQUALITY_V02_MIN_RATED += 0"),),
            "unpacking": ((QF, "QUALITY_V02_MIN_RATED = 3", "QUALITY_V02_MIN_RATED = 3", "QUALITY_V02_MIN_RATED = 3\n_A, QUALITY_V02_MIN_RATED = 1, 3"),),
            "annotation only": ((QF, "QUALITY_V02_MIN_RATED = 3", "QUALITY_V02_MIN_RATED = 3", "QUALITY_V02_MIN_RATED = 3\nQUALITY_V02_MIN_RATED: int"),),
            "frozenset(name)": ((QF, "QUALITY_V02_FLAGS = frozenset({", "frozenset({", "frozenset(_FLAGS or {"),),
            "dict(...) call, same value": ((QF, "QUALITY_V02_INFORMATIONAL_METRICS = {", '{\n    "profit_to_cash_consistency": "fcf_conversion",\n}',
                                            'dict(profit_to_cash_consistency="fcf_conversion")'),),
            "name reference": ((QF, "LIQUIDITY_BASIS_CASH_ONLY = ", '"CASH_AND_CASH_EQUIVALENTS_ONLY"', "FLOW_BASIS_ANNUAL_FY"),),
            "wrong type str->int": ((QF, "QUALITY_V02_SCHEMA_VERSION = ", '"quality_v0.2"', "2"),),
            "wrong type set->tuple": ((QF, "QUALITY_V02_FLAGS = frozenset({", "frozenset({", "tuple(("), (QF, "QUALITY_V02_FLAGS = tuple((", "})", "))")),
            "_V02_INPUTS shape": ((QF, "_V02_INPUTS = {", '("debt_to_cash",), False, True)', '("debt_to_cash",), False)'),),
            "star: > not >=": ((QF, "def _stars_from_rating(", "rating >= 2.5", "rating > 2.5"),),
            "star: elif chain": ((QF, "def _stars_from_rating(", "\n    if rating >= 3.5:", "\n    elif rating >= 3.5:"),),
            "star: other name": ((QF, "def _stars_from_rating(", "rating >= 1.5", "2 * rating >= 3.0"),),
            "star: return variable": ((QF, "def _stars_from_rating(", "return 5", "return rating"),),
            "star: float return": ((QF, "def _stars_from_rating(", "return 5", "return 5.0"),),
            "star: else branch, same bands": ((QF, "def _stars_from_rating(", "        return 5\n", "        return 5\n    else:\n        pass\n"),),
            "star: extra statement": ((QF, "def _stars_from_rating(", "    if rating >= 4.5:", "    rating = rating\n    if rating >= 4.5:"),),
            "star: duplicate def": ((QF, "def _rating_from_thresholds(", "def _rating_from_thresholds(", "def _stars_from_rating(rating):\n    return 1\n\n\ndef _rating_from_thresholds("),),
        }
        for name, edits in cases.items():
            v, d = m2(edits)
            self.assertEqual(v, "REVIEW", f"{name}: {d}")
        for f in M2_FILES:
            v, d = m2(drop=(f,)); self.assertEqual(v, "REVIEW", f"missing {f}: {d}"); self.assertIn("not statically verifiable", d)
        self.assertEqual(ck.quality_parity(None)[0], "REVIEW")

    def test_tolerated_forms_still_pass(self):
        v, d = m2(((QF, "QUALITY_V02_MIN_RATED = 3", "QUALITY_V02_MIN_RATED = 3", "QUALITY_V02_MIN_RATED = _MR_ALIAS = 3"),))
        self.assertEqual(v, "PASS", d)                                       # several targets on one plain assignment
        v, d = m2(((QF, "def _rating_from_thresholds(", "def _rating_from_thresholds(",
                    "def _local_only():\n    QUALITY_V02_MIN_RATED = 9\n    return QUALITY_V02_MIN_RATED\n\n\ndef _rating_from_thresholds("),))
        self.assertEqual(v, "PASS", d)                                       # a function local is not a module binding
        v, d = m2(((QF, "QUALITY_V02_MIN_RATED = 3", "QUALITY_V02_MIN_RATED = 3", "QUALITY_V02_MIN_RATED: int = 3"),))
        self.assertEqual(v, "PASS", d)                                       # annotated plain binding

    def test_ok_cond_boundary_three_rated_is_ok(self):
        # exactly Q_MIN_RATED rated (+2 NOT_MEANINGFUL): production marks the element OK; the Checker must agree
        def mod(doc):
            st = doc["stages"]; nm = st["normalization"]["normalized"]["metrics"]; dm = st["derived_metrics"]["derived"]["derived_metrics"]
            nm["net_income"] = metric("net_income", -2_000); dm["net_margin"] = ok(-0.02)
            nm["operating_income"] = {"metric": "operating_income", "status": "MISSING", "value": None}; dm["operating_margin"] = {"status": "MISSING", "value": None}
            nm["cfo"] = metric("cfo", 1_000); dm["fcf"] = ok(-4_000); dm["fcf_margin"] = ok(-0.04); dm["net_debt"] = ok(-30_000); dm["debt_to_cash"] = ok(0.4)
        p = QPair(with_quality=())
        for lab in ("NEW", "BASE"):
            mod(p.res[lab]["AAPL"])
            for d in p.res[lab].values(): add_quality(d)
        p.with_quality = ("NEW", "BASE")
        e = q_of(p.res["NEW"], "AAPL")["element"]
        self.assertEqual((e["status"], e["rated_count"], e["not_meaningful_count"]), ("OK", 3, 2))
        code, out = run_pair(p, profile=None)
        self.assertEqual(code, 0, out)
        for c in Q_IDS: self.assertEqual(qv(out, c), "PASS", f"{c}\n{out}")

    def test_q_band_and_ok_cond_behaviour_unchanged(self):
        old = lambda x: 5 if x >= 4.5 else 4 if x >= 3.5 else 3 if x >= 2.5 else 2 if x >= 1.5 else 1   # v2.10 q_band, verbatim
        for x in (5, 4.5, 4.4999, 4.49999999999, 3.5, 3.4999, 2.5, 2.4999, 1.5, 1.4999, 0, -1, 0.0, float("nan"), float("inf"), float("-inf")):
            self.assertEqual(ck.q_band(x), old(x), x)
        self.assertEqual((ck.Q_MIN_RATED, ck.Q_MIN_RATED_PLUS_NM), (3, 4))
        self.assertEqual(ck.static_star_bands(str(REPO / QF)), (ck.Q_STAR_BANDS, ck.Q_STAR_FLOOR))



# ---------------------------------------------------------------- v2.12: F5 SEC fy-label collision (synthetic)
F5_MIG = "F5_FY_LABEL_COLLISION"
SUFF = "/stages/data_sufficiency/sufficiency"


def f5_comp(metric, value, stars, cur, prev, basis=None):
    c = {"status": "OK", "metric": metric, "value": value, "source": ["historical", "quarterly"],
         "current_period_end": cur, "previous_period_end": prev, "stars": stars}
    if basis: c["previous_value_basis"] = basis
    return c


def f5_pair(mode="recover"):
    """BASE: AAPL carries the ORCL 2026-11-17 shape (latest quarter dropped: revenue / operating income on 2026-05-31,
    EPS on 2026-02-28). NEW: mode="recover" -- the relabelled filing brings back 2026-08-31 for the three components
    and the aggregate moves; mode="missing" -- the recovered latest revenue quarter has no prior-year pair (OK -> MISSING,
    with the aggregate, sufficiency and coverage cascade)."""
    p = Pair()
    for t in ("AAPL", "LLY"):
        st = p.res["BASE"][t]["stages"]; g = st["growth"]["growth"]
        g["components"]["revenue_yoy"] = f5_comp("revenue_yoy", 0.2063132742, 5, "2026-05-31", "2025-05-31")
        g["components"]["operating_income_yoy"] = f5_comp("operating_income_yoy", 0.2004306126, 4, "2026-05-31", "2025-05-31")
        g["components"]["eps_yoy"] = f5_comp("eps_yoy", 0.2450980392, 4, "2026-02-28", "2025-02-28", "same_filing_comparative")
        g["growth"] = {"status": "OK", "score": 4.3125, "stars": 4, "available_components": 4, "valid_components": 4,
                       "total_components": 5, "coverage": 0.8}
        g["warnings"] = []; g["limitations"] = {}
        for m in ("revenue_yoy", "operating_income_yoy", "eps_yoy"):
            st["data_sufficiency"]["sufficiency"][m] = {"metric": m, "calculation_status": "OK", "reason_code": None, "detail": None}
    p.res["NEW"] = copy.deepcopy(p.res["BASE"]); p.policy["NEW"] = ck.POLICY_V1; p.raw["NEW"] = copy.deepcopy(p.raw["BASE"])
    st = p.res["NEW"]["AAPL"]["stages"]; g = st["growth"]["growth"]
    if mode == "recover":
        g["components"]["revenue_yoy"] = f5_comp("revenue_yoy", 0.2960605655, 5, "2026-08-31", "2025-08-31")
        g["components"]["operating_income_yoy"] = f5_comp("operating_income_yoy", 0.5730652326, 5, "2026-08-31", "2025-08-31")
        g["components"]["eps_yoy"] = f5_comp("eps_yoy", 0.5445544554, 5, "2026-08-31", "2025-08-31", "same_filing_comparative")
        g["growth"].update(score=4.6, stars=5)
    elif mode == "missing":
        g["components"]["revenue_yoy"] = {"status": "MISSING", "metric": "revenue_yoy", "value": None,
                                          "reason": "No prior-year comparable quarter found.", "stars": None}
        g["growth"].update(score=4.0, stars=4, available_components=3, valid_components=3, coverage=0.6)
        st["data_sufficiency"]["sufficiency"]["revenue_yoy"].update(calculation_status="MISSING", reason_code="CONCEPT_NOT_FOUND")
    return p


def f5_profile(entries, mig=F5_MIG):
    return n_profile(entries, mig=mig)


class F5MigrationV212(unittest.TestCase):
    def _run(self, p, entries, mig=F5_MIG):
        return run_pair(p, profile=f5_profile(entries, mig))

    def test_registered(self):
        self.assertIn(F5_MIG, ck.PATCH_MIGRATIONS)
        self.assertNotIn("summary", ck.PATCH_MIGRATIONS[F5_MIG])
        self.assertNotIn(F5_MIG, ck.GOVERNED_PATCH_SCOPE); self.assertNotIn(F5_MIG, ck.GOVERNED_PATCH_STAGE)

    def test_exact_patch_passes_for_each_mode(self):
        for mode in ("recover", "missing"):
            with self.subTest(mode=mode):
                p = f5_pair(mode); E = p25_entries(p)
                self.assertTrue(E)
                code, out = self._run(p, E)
                self.assertEqual(code, 0, out)
                for c in ("D2", "D9", "C3", "P0"): self.assertEqual(verdict(out, c), "PASS", out)
                self.assertIn(f"expected_patch {F5_MIG}", out)

    def test_oracle_contents(self):
        rec = {(e["file"], e["path"], e["op"]) for e in p25_entries(f5_pair("recover"))}
        for m in ("revenue_yoy", "operating_income_yoy", "eps_yoy"):
            self.assertIn(("AAPL.json", f"{G}/components/{m}/current_period_end", "replace"), rec)
            self.assertIn(("AAPL.json", f"{G}/components/{m}/value", "replace"), rec)
        self.assertIn(("AAPL.json", f"{G}/growth/score", "replace"), rec)
        self.assertFalse(any(f == "coverage.json" for f, _, _ in rec))           # OK -> OK: no counter moves
        mis = {(e["file"], e["path"], e["op"]) for e in p25_entries(f5_pair("missing"))}
        for leaf, op in ((f"{G}/components/revenue_yoy/reason", "add"), (f"{G}/components/revenue_yoy/source[0]", "remove"),
                         (f"{G}/components/revenue_yoy/current_period_end", "remove"),
                         (f"{SUFF}/revenue_yoy/calculation_status", "replace"), (f"{SUFF}/revenue_yoy/reason_code", "replace")):
            self.assertIn(("AAPL.json", leaf, op), mis)
        self.assertTrue(any(f == "coverage.json" and "/revenue_yoy/by_status/MISSING" in pa for f, pa, _ in mis))

    def test_unregistered_or_omitted_change_fails(self):
        p = f5_pair(); E = [e for e in p25_entries(p) if not e["path"].endswith("eps_yoy/previous_period_end")]
        code, out = self._run(p, E)
        self.assertEqual(code, 1, out); self.assertEqual(verdict(out, "D2"), "FAIL", out)
        p = f5_pair(); E = p25_entries(p)
        comp(p, "NEW", "LLY", "revenue_yoy")["current_period_end"] = "2026-08-31"    # another ticker moved, not registered
        code, out = self._run(p, E)
        self.assertEqual(code, 1, out); self.assertEqual(verdict(out, "D2"), "FAIL", out)

    def test_value_mismatch_fails(self):
        p = f5_pair(); E = p25_entries(p)
        e = next(x for x in E if x["path"] == f"{G}/components/revenue_yoy/value"); e["new"] = 0.3
        code, out = self._run(p, E)
        self.assertEqual(code, 1, out); self.assertIn("NEW leaf differs", out)

    def test_paths_outside_the_f5_grammar_are_input_errors(self):
        bad = [("AAPL.json", f"{G}/components/revenue_cagr_3y/value"), ("AAPL.json", f"{G}/components/revenue_cagr_3y/status"),
               ("AAPL.json", f"{G}/components/fcf_yoy/input_scope/capex/current_period/basis"),
               ("AAPL.json", f"{G}/components/fcf_yoy/peer_comparison_eligibility"),
               ("AAPL.json", f"{G}/components/revenue_yoy/previous_value_basis"), ("AAPL.json", f"{G}/components/revenue_yoy/source[2]"),
               ("AAPL.json", f"{G}/components/revenue_yoy"), ("AAPL.json", f"{G}/growth/total_components"),
               ("AAPL.json", f"{G}/warnings[3]"), ("AAPL.json", f"{G}/limitations/revenue_cagr_3y"),
               ("AAPL.json", f"{SUFF}/revenue_cagr_3y/calculation_status"), ("AAPL.json", f"{SUFF}/revenue_yoy/metric"),
               ("AAPL.json", "/stages/quality/quality/element/score"), ("AAPL.json", "/stages/derived_metrics/derived/derived_metrics/fcf/value"),
               ("AAPL.json", "/stages/annual_history/history/revenue[0]/fy"),
               ("coverage.json", "/growth/components/revenue_cagr_3y/by_status/OK"),
               ("coverage.json", "/growth/components/revenue_yoy/by_status/WITHHELD"),
               ("coverage.json", "/growth/components/revenue_yoy/by_status"),
               ("coverage.json", "/growth/components/eps_yoy/by_reason_code/GOVERNANCE_WITHHELD"),
               ("coverage.json", "/growth/withheld_component_counts/fcf_yoy"), ("coverage.json", "/quality/flag_counts"),
               ("coverage.json", "/data_sufficiency/revenue_cagr_3y/by_calculation_status/OK"),
               ("coverage.json", "/growth/components/eps_yoy/by_reason_code/OTHER_CODE"),
               ("coverage.json", "/data_sufficiency/eps_yoy/by_reason_code/OTHER_CODE"),
               ("coverage.json", "/data_sufficiency/eps_yoy/by_reason_code/GOVERNANCE_WITHHELD"),
               ("summary.json", "/records[0]/quality/score"), ("summary.json", "/generated_at_utc")]
        p = f5_pair()
        for f, pa in bad:
            with self.subTest(file=f, path=pa):
                code, out = self._run(p, [{"file": f, "path": pa, "op": "replace", "base": 1, "new": 2}])
                self.assertEqual(code, 3, out); self.assertIn("[INPUT ERROR]", out); self.assertNotIn("Traceback", out)

    def test_every_allowed_leaf_family_is_accepted(self):
        bind = dict(P25_BIND)
        ok = [("AAPL.json", f"{G}/components/{m}/{leaf}") for m in ("revenue_yoy", "operating_income_yoy", "eps_yoy", "fcf_yoy")
              for leaf in ("status", "value", "stars", "reason", "reason_code", "current_period_end", "previous_period_end",
                           "source[0]", "source[1]")]
        ok += [("AAPL.json", f"{G}/components/eps_yoy/previous_value_basis"), ("AAPL.json", f"{G}/warnings[2]")]
        ok += [("AAPL.json", f"{G}/growth/{k}") for k in ("status", "score", "stars", "available_components", "valid_components", "coverage")]
        ok += [("AAPL.json", f"{G}/limitations/{m}") for m in ("revenue_yoy", "operating_income_yoy", "eps_yoy", "fcf_yoy")]
        ok += [("AAPL.json", f"{SUFF}/{m}/{k}") for m in ("revenue_yoy", "fcf_yoy") for k in ("calculation_status", "reason_code", "detail")]
        ok += [("coverage.json", f"/growth/components/{m}/by_status/{s}") for m in ("revenue_yoy", "fcf_yoy") for s in ("OK", "INVALID", "MISSING")]
        ok += [("coverage.json", f"/growth/components/eps_yoy/by_reason_code/{c}") for c in
               ("NONPOSITIVE_PRIOR_BASE", "NONPOSITIVE_CURRENT", "NO_REASON_CODE", "SAME_FILING_COMPARATIVE_UNAVAILABLE")]
        ok += [("coverage.json", f"/growth/aggregate_status_counts/{s}") for s in ("OK", "MISSING")]
        ok += [("coverage.json", f"/data_sufficiency/fcf_yoy/by_calculation_status/{s}") for s in ("OK", "INVALID", "MISSING")]
        ok += [("coverage.json", f"/data_sufficiency/eps_yoy/by_reason_code/{c}") for c in ("NO_REASON_CODE", "CONCEPT_NOT_FOUND", "INSUFFICIENT_HISTORY")]
        for f, pa in ok:
            with self.subTest(file=f, path=pa):
                pt = {"migration_id": F5_MIG, "binding": bind, "entries": [{"file": f, "path": pa, "op": "replace", "base": 1, "new": 2}]}
                self.assertEqual(ck.patch_problems(pt), [])

    def test_governed_ticker_cannot_be_patched(self):
        p = f5_pair()
        p.res["BASE"]["GE"]["stages"]["growth"]["growth"]["growth"]["score"] = 1.0
        p.res["NEW"]["GE"]["stages"]["growth"]["growth"]["growth"]["score"] = 2.0
        E = p25_entries(p)
        self.assertTrue(any(e["file"] == "GE.json" for e in E))
        code, out = self._run(p, E)
        self.assertEqual(code, 1, out); self.assertIn("governed ticker", out)

    def test_migrations_are_isolated(self):
        p = f5_pair(); E = p25_entries(p)
        for other in (P25_MIG, N_MIG, "P2_QUALITY_V02_STAGE"):
            with self.subTest(mig=other):
                code, out = self._run(p, E, mig=other)
                self.assertEqual(code, 3, out)

    def test_without_patch_the_change_fails(self):
        code, out = run_pair(f5_pair(), profile=P25_PROFILE)
        self.assertEqual(code, 1, out); self.assertEqual(verdict(out, "D2"), "FAIL", out)

    def test_clean_pair_output_has_no_f5_lines(self):
        p = f5_pair(mode=None)
        code, out = run_pair(p, profile=P25_PROFILE)
        self.assertEqual(code, 0, out); self.assertNotIn(F5_MIG, out)


if __name__ == "__main__":
    unittest.main(verbosity=2)


# ---------------------------------------------------------------- v2.13: B-2 HGD_V1 history-gap diagnostic (synthetic)
HGD_MIG = "B2_HGD_V1_HISTORY_GAP"
HGD_P = "/stages/data_sufficiency/history_gap_diagnostics/revenue_cagr_3y"
HGD_R = "/stages/data_sufficiency/sufficiency/revenue_cagr_3y/reason_code"
HGD_SUMM = "/data_sufficiency/components/revenue_cagr_3y/reason_code"


def hgd_evidence(state="S_FRP", **kw):
    """A design-shaped HGD_V1 evidence object (no amounts). state S_FRP = R1/R4 shape, S_NONE = R3 shape."""
    frp = state == "S_FRP"
    ev = {"latest_period_end": "2025-12-31", "target_window": {"from": "2022-12-10", "to": "2023-01-21"},
          "selected_state": state, "foreign_gate": False,
          "field_defects": {"missing_fields": {}, "malformed_fields": {}, "defect_observation_count": 0, "pit_unverifiable": 0},
          "fiscal_year_basis": {"latest_fy": 2025 if frp else None, "target_fy": 2022 if frp else None,
                                "pipeline_latest_fy": 2025 if frp else None,
                                "checks": {k: (True if frp else None) for k in ("F1", "F2", "F3", "F4", "F5")}, "failed_checks": []},
          "fy_chain": None if not frp else {
              "tags": ["us-gaap:Revenues"], "status": "PASS", "failure": None,
              "periods": [{"start": f"{y}-01-01", "end": f"{y}-12-31", "source_tags": ["us-gaap:Revenues"]} for y in (2025, 2024, 2023, 2022)]},
          "transition_signal_count": {"10-KT": 0, "10-KT/A": 0}, "amendment_signal_count": 0, "amendment_signal_group_count": 0,
          "selected_tag": {"namespace": "us-gaap", "tag": "Revenues", "unit": "USD"},
          "target_period": {"start": "2022-01-01", "end": "2022-12-31"} if frp else None,
          "target_observations": [{"start": "2022-01-01", "end": "2022-12-31", "filed": "2023-02-01", "form": "10-K", "fy": 2022,
                                   "fp": "FY", "accn": "0000000001-23-000001", "filing_window": "within_365d"}] if frp else [],
          "observation_count": 1 if frp else 0, "observations_truncated": False, "alternative_tags": [], "also_qualified": [],
          "cross_alternative_checks": [], "identity_table_version": "HGD_V1-EMPTY", "identity_block_reason": None,
          "full_scan": None if frp else {"result": "NONE_FOUND", "matched_group_count": 0, "matched_tag_count": 0,
                                         "matched_unit_count": 0, "matched_unit_strings": [], "matched_unit_strings_truncated": False,
                                         "inconclusive_observation_count": 0,
                                         "inconclusive_causes": {c: 0 for c in ("end_missing", "end_null", "end_malformed", "start_null",
                                                                                "start_malformed", "filed_unverifiable")},
                                         "governance_exclusion": "NOT_APPLIED", "governance_exclusion_complete": None,
                                         "excluded_tag_match_count": None},
          "collected_reasons": [], "error_class": None}
    ev.update(kw)
    return ev


def hgd_block(rule, **kw):
    code = {"R1": "COMPARATIVE_ONLY", "R2": "TAG_DISCONTINUITY", "R3": "INSUFFICIENT_HISTORY"}.get(rule, "HISTORY_GAP_UNRESOLVED")
    if rule == "ERROR":
        return {"diagnostic_version": "HGD_V1", "classification": {"code": code, "rule": "ERROR", "reason": None, "secondary_reasons": []},
                "evidence": {"error_class": "HistoryGapDiagnosticError"}}
    reasons = kw.pop("reasons", [])
    ev = hgd_evidence("S_NONE" if rule == "R3" else "S_FRP", collected_reasons=list(reasons), **kw)
    return {"diagnostic_version": "HGD_V1",
            "classification": {"code": code, "rule": rule, "reason": reasons[0] if reasons else None, "secondary_reasons": list(reasons[1:])},
            "evidence": ev}


def hgd_set(p, lab, t, block, code, status="MISSING"):
    st = p.res[lab][t]["stages"]["data_sufficiency"]
    st["sufficiency"]["revenue_cagr_3y"] = {"metric": "revenue_cagr_3y", "calculation_status": status, "reason_code": code, "detail": None}
    if block is not None:
        st["history_gap_diagnostics"] = {"revenue_cagr_3y": block}


def hgd_summary_mut(p, lab):
    def mut(summary):
        for rec in summary["records"]:
            item = p.res[lab][rec["ticker"]]["stages"]["data_sufficiency"]["sufficiency"].get("revenue_cagr_3y")
            if item:
                rec["data_sufficiency"] = {"components": {"revenue_cagr_3y": {"calculation_status": item["calculation_status"],
                                                                              "reason_code": item["reason_code"]}}}
    return mut


def hgd_cov_mut(p, lab, ops_extra=None):
    def mut(cov):
        blocks = [r["stages"]["data_sufficiency"].get("history_gap_diagnostics", {}).get("revenue_cagr_3y") for r in p.res[lab].values()]
        blocks = [b for b in blocks if b]
        if blocks or ops_extra == "force":
            by = {k: sum(1 for b in blocks if b["classification"]["rule"] == k) for k in ("R1", "R2", "R3", "R4", "R5", "ERROR")}
            cov["history_gap_diagnostics"] = {"diagnosed": len(blocks), "by_rule": by}
        if callable(ops_extra): ops_extra(cov)
    return mut


def hgd_pair(new=True, base_blocks=False):
    """Same-policy pair. BASE: AAPL / LLY / GE revenue_cagr_3y MISSING/INSUFFICIENT_HISTORY (pre-B2). NEW: AAPL R4
    (-> HISTORY_GAP_UNRESOLVED), LLY R3 (keeps INSUFFICIENT_HISTORY), GE (governed; revenue not withheld) R1
    (-> COMPARATIVE_ONLY), plus the coverage block and the summary mirror."""
    p = Pair()
    for t in p.tickers: hgd_set(p, "BASE", t, None, "INSUFFICIENT_HISTORY")
    p.res["NEW"] = copy.deepcopy(p.res["BASE"]); p.policy["NEW"] = ck.POLICY_V1; p.raw["NEW"] = copy.deepcopy(p.raw["BASE"])
    if new:
        hgd_set(p, "NEW", "AAPL", hgd_block("R4"), "HISTORY_GAP_UNRESOLVED")
        hgd_set(p, "NEW", "LLY", hgd_block("R3"), "INSUFFICIENT_HISTORY")
        hgd_set(p, "NEW", "GE", hgd_block("R1"), "COMPARATIVE_ONLY")
    if base_blocks:
        p.res["BASE"] = copy.deepcopy(p.res["NEW"])
    for lab in ("BASE", "NEW"):
        p.summary_mut[lab] = hgd_summary_mut(p, lab); p.cov_mut[lab] = hgd_cov_mut(p, lab)
    return p


def hgd_entries(p):
    """p25_entries plus summary.json leaf differences (test oracle)."""
    out = p25_entries(p)
    fa, fb = ck.flat(json.loads(p.files("BASE")["summary.json"])), ck.flat(json.loads(p.files("NEW")["summary.json"]))
    for path in sorted(set(fa) | set(fb)):
        if ck.SUMMARY_RUN_PATHS.fullmatch(path): continue
        va, vb = fa.get(path, ABS), fb.get(path, ABS)
        if ck.same_leaf(va, vb): continue
        op = "add" if va is ABS else ("remove" if vb is ABS else "replace")
        out.append({"file": "summary.json", "path": path, "op": op, "base": copy.deepcopy(va), "new": copy.deepcopy(vb)})
    return out


H_IDS = ("H0", "H1", "H2", "H3", "H5")


class HgdMigrationV213(unittest.TestCase):
    def _run(self, p, entries=None, mig=HGD_MIG):
        return run_pair(p, profile=n_profile(hgd_entries(p) if entries is None else entries, mig))

    def test_registered(self):
        self.assertEqual(ck.VERSION, "checker_v2.14")                       # v2.14 (explicit revision; was v2.13)
        self.assertIn(HGD_MIG, ck.PATCH_MIGRATIONS)
        self.assertEqual(ck.GOVERNED_PATCH_SCOPE[HGD_MIG], {"revenue_cagr_3y": ("revenue",)})
        self.assertNotIn(HGD_MIG, ck.GOVERNED_PATCH_STAGE)

    def test_exact_patch_passes(self):
        p = hgd_pair(); E = hgd_entries(p)
        self.assertTrue(any(e["file"] == "summary.json" for e in E))
        self.assertTrue(any(e["file"] == "GE.json" for e in E))
        code, out = self._run(p, E)
        self.assertEqual(code, 0, out)
        for c in ("D2", "D9", "C3", "P0", "H4", "H6"): self.assertEqual(verdict(out, c), "PASS", out)
        for c in H_IDS: self.assertEqual(verdict(out, c, "NEW"), "PASS", out)
        self.assertIsNone(verdict(out, "H0", "BASE"))          # BASE is pre-B2: no H lines for it
        self.assertIn("INSUFFICIENT_HISTORY->HISTORY_GAP_UNRESOLVED: 1", out)
        self.assertIn("INSUFFICIENT_HISTORY->COMPARATIVE_ONLY: 1", out)
        self.assertIn("diagnosed 3 = R1..R5 3 + ERROR 0", out)

    def test_oracle_contents_and_ops(self):
        E = hgd_entries(hgd_pair())
        ops = {(e["file"], e["path"]): e["op"] for e in E}
        self.assertEqual(ops[("AAPL.json", HGD_R)], "replace")
        self.assertNotIn(("LLY.json", HGD_R), ops)                             # R3 keeps INSUFFICIENT_HISTORY
        self.assertEqual(ops[("LLY.json", HGD_P + "/classification/rule")], "add")
        # a key holding "/" is one path token, escaped RFC 6901 style ("10-KT/A" -> "10-KT~1A")
        self.assertEqual(ops[("AAPL.json", HGD_P + "/evidence/transition_signal_count/10-KT~1A")], "add")
        self.assertNotIn(("AAPL.json", HGD_P + "/evidence/transition_signal_count/10-KT/A"), ops)
        self.assertEqual(ops[("AAPL.json", HGD_P + "/evidence/alternative_tags")], "add")   # registered empty container
        self.assertEqual(ops[("coverage.json", "/history_gap_diagnostics/by_rule/R4")], "add")
        self.assertTrue(all(o == "add" for (f, pa), o in ops.items() if pa.startswith(HGD_P)))
        self.assertIn(("summary.json", "/records[0]" + HGD_SUMM), ops)

    def test_unregistered_or_omitted_change_fails(self):
        p = hgd_pair(); E = [e for e in hgd_entries(p) if e["path"] != HGD_R or e["file"] != "AAPL.json"]
        code, out = self._run(p, E)
        self.assertEqual(code, 1, out); self.assertEqual(verdict(out, "D2"), "FAIL", out)

    def test_paths_outside_the_grammar_are_input_errors(self):
        bad = [("AAPL.json", HGD_P), ("AAPL.json", HGD_P + "/evidence"), ("AAPL.json", HGD_P + "/evidence/val"),
               ("AAPL.json", HGD_P + "/evidence/target_observations[10]/accn"),
               ("AAPL.json", HGD_P + "/evidence/target_observations[0]/val"),
               ("AAPL.json", HGD_P + "/evidence/field_defects/missing_fields/val"),
               ("AAPL.json", "/stages/data_sufficiency/history_gap_diagnostics/revenue_yoy/classification/rule"),
               ("AAPL.json", "/stages/data_sufficiency/sufficiency/revenue_cagr_3y/calculation_status"),
               ("AAPL.json", "/stages/data_sufficiency/sufficiency/revenue_yoy/reason_code"),
               ("AAPL.json", f"{G}/components/revenue_cagr_3y/status"), ("AAPL.json", "/stages/quality/quality/element/score"),
               ("coverage.json", "/history_gap_diagnostics"), ("coverage.json", "/history_gap_diagnostics/by_rule"),
               ("coverage.json", "/history_gap_diagnostics/by_rule/R6"),
               ("coverage.json", "/data_sufficiency/revenue_cagr_3y/by_reason_code"),
               ("coverage.json", "/data_sufficiency/revenue_cagr_3y/by_reason_code/OTHER_CODE"),
               ("coverage.json", "/data_sufficiency/revenue_cagr_3y/by_calculation_status/MISSING"),
               ("coverage.json", "/data_sufficiency/revenue_yoy/by_reason_code/COMPARATIVE_ONLY"),
               ("summary.json", "/records[0]/data_sufficiency/components/revenue_cagr_3y/calculation_status"),
               ("summary.json", "/records[0]/growth/components/revenue_cagr_3y/reason_code")]
        p = hgd_pair()
        for f, pa in bad:
            with self.subTest(file=f, path=pa):
                code, out = self._run(p, [{"file": f, "path": pa, "op": "replace", "base": 1, "new": 2}])
                self.assertEqual(code, 3, out); self.assertIn("[INPUT ERROR]", out); self.assertNotIn("Traceback", out)

    def test_per_leaf_ops(self):
        B = dict(P25_BIND)
        def probs(f, pa, op, b, n):
            return ck.patch_problems({"migration_id": HGD_MIG, "binding": B, "entries": [{"file": f, "path": pa, "op": op, "base": b, "new": n}]})
        self.assertEqual(probs("AAPL.json", HGD_P + "/classification/rule", "add", ABS, "R4"), [])
        self.assertTrue(probs("AAPL.json", HGD_P + "/classification/rule", "replace", "R3", "R4"))
        self.assertTrue(probs("AAPL.json", HGD_P + "/classification/rule", "remove", "R3", ABS))
        self.assertEqual(probs("AAPL.json", HGD_R, "replace", "INSUFFICIENT_HISTORY", "COMPARATIVE_ONLY"), [])
        self.assertTrue(probs("AAPL.json", HGD_R, "add", ABS, "COMPARATIVE_ONLY"))
        self.assertTrue(probs("coverage.json", "/history_gap_diagnostics/diagnosed", "replace", 1, 2))
        for op, b, n in (("add", ABS, 1), ("remove", 1, ABS), ("replace", 1, 2)):
            self.assertEqual(probs("coverage.json", "/data_sufficiency/revenue_cagr_3y/by_reason_code/INSUFFICIENT_HISTORY", op, b, n), [])
        self.assertTrue(probs("summary.json", "/records[0]" + HGD_SUMM, "add", ABS, "X"))
        # empty containers only at registered container paths; never a parent object
        self.assertEqual(probs("AAPL.json", HGD_P + "/evidence/collected_reasons", "add", ABS, []), [])
        self.assertEqual(probs("AAPL.json", HGD_P + "/evidence/field_defects/malformed_fields", "add", ABS, {}), [])
        self.assertTrue(probs("AAPL.json", HGD_P + "/evidence/collected_reasons", "add", ABS, {}))
        self.assertTrue(probs("AAPL.json", HGD_P + "/evidence/target_period", "add", ABS, {"start": "x"}))
        self.assertTrue(probs("AAPL.json", HGD_P + "/evidence/selected_state", "add", ABS, []))

    def test_governed_scope(self):
        mig = HGD_MIG
        self.assertIsNone(ck.governed_entry_problem(mig, HGD_P + "/classification/rule", {"cfo"}))
        self.assertIsNone(ck.governed_entry_problem(mig, HGD_P + "/classification/rule", {"revenue"}))   # block: H0 + F2
        self.assertIsNone(ck.governed_entry_problem(mig, HGD_R, {"cfo", "capex"}))
        self.assertIn("revenue", ck.governed_entry_problem(mig, HGD_R, {"revenue"}))
        self.assertIsNotNone(ck.governed_entry_problem(mig, "/stages/data_sufficiency/sufficiency/fcf_yoy/reason_code", {"cfo"}))
        self.assertIsNotNone(ck.governed_entry_problem(mig, HGD_P + "x/classification/rule", {"cfo"}))

    def test_h0_schema_and_invariants(self):
        cases = {
            "extra evidence field": lambda b: b["evidence"].update(val=123456789),
            "amount in an observation": lambda b: b["evidence"]["target_observations"][0].update(val=123456789),
            "missing key": lambda b: b["evidence"].pop("full_scan"),
            "wrong type": lambda b: b["evidence"].update(observation_count="1"),
            "negative count": lambda b: b["evidence"].update(amendment_signal_count=-1),
            "bad enum": lambda b: b["evidence"].update(selected_state="S_OTHER"),
            "bad date": lambda b: b["evidence"].update(latest_period_end="2025-02-30"),
            "bad accession": lambda b: b["evidence"]["target_observations"][0].update(accn="123"),
            "list too long": lambda b: b["evidence"].update(target_observations=b["evidence"]["target_observations"] * 11),
            "code not of rule": lambda b: b["classification"].update(code="COMPARATIVE_ONLY"),
            "reasons on R4": lambda b: b["classification"].update(reason="R1_PARTIAL"),
            "extra block key": lambda b: b.update(note="x"),
            "version": lambda b: b.update(diagnostic_version="HGD_V2"),
        }
        for name, mut in cases.items():
            with self.subTest(case=name):
                p = hgd_pair(); mut(p.res["NEW"]["AAPL"]["stages"]["data_sufficiency"]["history_gap_diagnostics"]["revenue_cagr_3y"])
                code, out = run_pair(p, profile=P25_PROFILE)
                self.assertEqual(verdict(out, "H0", "NEW"), "FAIL", out); self.assertNotIn("Traceback", out)
                self.assertNotIn("123456789", out)

    def test_h0_r5_and_error_shapes(self):
        ok_r5 = hgd_block("R5", reasons=["FY_BASIS_UNVERIFIED", "R1_PARTIAL"])
        self.assertEqual(ck.hgd_block_problems(ok_r5), [])
        self.assertEqual(ck.hgd_block_problems(hgd_block("ERROR")), [])
        bad = copy.deepcopy(ok_r5); bad["classification"]["reason"], bad["classification"]["secondary_reasons"] = "R1_PARTIAL", ["FY_BASIS_UNVERIFIED"]
        self.assertTrue(ck.hgd_block_problems(bad))                                    # out of priority order
        bad = copy.deepcopy(ok_r5); bad["evidence"]["collected_reasons"] = ["R1_PARTIAL"]
        self.assertTrue(ck.hgd_block_problems(bad))                                    # differs from collected_reasons
        bad = hgd_block("R5"); self.assertTrue(ck.hgd_block_problems(bad))             # R5 without a reason
        bad = hgd_block("ERROR"); bad["evidence"]["detail"] = "x"
        self.assertTrue(ck.hgd_block_problems(bad))
        bad = hgd_block("ERROR"); bad["evidence"]["error_class"] = "bad message: 12"
        self.assertTrue(ck.hgd_block_problems(bad))

    def test_h1_h2_h3_h4(self):
        p = hgd_pair(); hgd_set(p, "NEW", "AAPL", hgd_block("R4"), "COMPARATIVE_ONLY")
        code, out = run_pair(p, profile=P25_PROFILE)
        self.assertEqual(verdict(out, "H2", "NEW"), "FAIL", out); self.assertEqual(verdict(out, "H4"), "FAIL", out)
        p = hgd_pair(); hgd_set(p, "NEW", "AAPL", hgd_block("R4"), "HISTORY_GAP_UNRESOLVED", status="INVALID")
        code, out = run_pair(p, profile=P25_PROFILE)
        self.assertEqual(verdict(out, "H1", "NEW"), "FAIL", out)
        p = hgd_pair(); del p.res["NEW"]["LLY"]["stages"]["data_sufficiency"]["history_gap_diagnostics"]
        hgd_set(p, "NEW", "LLY", None, "TAG_DISCONTINUITY")
        code, out = run_pair(p, profile=P25_PROFILE)
        self.assertEqual(verdict(out, "H3", "NEW"), "FAIL", out); self.assertEqual(verdict(out, "H4"), "FAIL", out)

    def test_concept_not_found_keeps_precedence(self):
        p = hgd_pair()
        hgd_set(p, "BASE", "AAPL", None, "CONCEPT_NOT_FOUND"); hgd_set(p, "NEW", "AAPL", hgd_block("R4"), "CONCEPT_NOT_FOUND")
        code, out = self._run(p)
        self.assertEqual(code, 0, out)
        for c in ("H4", "H6"): self.assertEqual(verdict(out, c), "PASS", out)
        self.assertEqual(verdict(out, "H2", "NEW"), "PASS", out)
        p = hgd_pair()
        hgd_set(p, "BASE", "AAPL", None, "CONCEPT_NOT_FOUND"); hgd_set(p, "NEW", "AAPL", hgd_block("R4"), "HISTORY_GAP_UNRESOLVED")
        # the CONCEPT_NOT_FOUND coverage counter would move: not a leaf of the migration -> rejected before any check
        code, out = self._run(p)
        self.assertNotEqual(code, 0, out)
        self.assertIn("by_reason_code/CONCEPT_NOT_FOUND' is not an allowed leaf of B2_HGD_V1_HISTORY_GAP", out)
        # without that coverage entry (patch limited to the ticker files) H4 itself flags the transition
        ents = [e for e in hgd_entries(p) if not e["path"].endswith("/CONCEPT_NOT_FOUND")]
        code, out = self._run(p, entries=ents)
        self.assertEqual(verdict(out, "H4"), "FAIL", out)

    def test_h5_coverage_block(self):
        def wrong(cov): cov["history_gap_diagnostics"]["by_rule"]["R4"] = 0; cov["history_gap_diagnostics"]["by_rule"]["R5"] = 1
        p = hgd_pair(); p.cov_mut["NEW"] = hgd_cov_mut(p, "NEW", wrong)
        code, out = run_pair(p, profile=P25_PROFILE)
        self.assertEqual(verdict(out, "H5", "NEW"), "FAIL", out)
        def extra(cov): cov["history_gap_diagnostics"]["total"] = 3
        p = hgd_pair(); p.cov_mut["NEW"] = hgd_cov_mut(p, "NEW", extra)
        code, out = run_pair(p, profile=P25_PROFILE)
        self.assertEqual(verdict(out, "H5", "NEW"), "FAIL", out)
        p = hgd_pair(); p.cov_mut["NEW"] = lambda cov: None                     # NEW carries blocks, coverage block missing
        code, out = run_pair(p, profile=P25_PROFILE)
        self.assertEqual(verdict(out, "H5", "NEW"), "FAIL", out)

    def test_h5_error_rule_needs_operational_review(self):
        p = hgd_pair(); hgd_set(p, "NEW", "AAPL", hgd_block("ERROR"), "HISTORY_GAP_UNRESOLVED")
        code, out = run_pair(p, profile=P25_PROFILE)
        self.assertEqual(verdict(out, "H5", "NEW"), "FAIL", out)
        self.assertEqual(verdict(out, "H0", "NEW"), "PASS", out)
        base_mut = p.summary_mut["NEW"]
        def with_review(summary):
            base_mut(summary)
            summary["operational_review"] = {"status": "REVIEW", "reasons": [
                {"level": "REVIEW", "code": "HISTORY_GAP_DIAGNOSTIC_ERROR", "detail": "1 ticker(s): diagnostic exception isolated."}]}
        p.summary_mut["NEW"] = with_review
        code, out = run_pair(p, profile=P25_PROFILE)
        self.assertEqual(verdict(out, "H5", "NEW"), "PASS", out)
        self.assertIn("diagnosed 3 = R1..R5 2 + ERROR 1", out)

    def test_h6_counter_delta(self):
        def skew(cov):
            b = cov["data_sufficiency"]["revenue_cagr_3y"]["by_reason_code"]
            b["INSUFFICIENT_HISTORY"] = b.get("INSUFFICIENT_HISTORY", 0) + 1
        p = hgd_pair(); p.cov_mut["NEW"] = hgd_cov_mut(p, "NEW", skew)
        code, out = run_pair(p, profile=P25_PROFILE)
        self.assertEqual(verdict(out, "H6"), "FAIL", out)

    def test_post_b2_pair_without_change(self):
        p = hgd_pair(base_blocks=True)
        code, out = run_pair(p, profile=P25_PROFILE)
        self.assertEqual(code, 0, out)
        for lab in ("BASE", "NEW"):
            for c in H_IDS: self.assertEqual(verdict(out, c, lab), "PASS", out)
        self.assertIsNone(verdict(out, "H4"))
        self.assertEqual(verdict(out, "H6"), "PASS", out)

    def test_pre_b2_pair_prints_no_h_lines(self):
        for p in (Pair(), hgd_pair(new=False)):
            code, out = run_pair(p, profile=P25_PROFILE if p.policy["NEW"] == ck.POLICY_V1 else PROFILE)
            self.assertEqual(code, 0, out)
            for c in ("H0", "H1", "H2", "H3", "H4", "H5", "H6"): self.assertIsNone(verdict(out, c), out)
            self.assertNotIn(HGD_MIG, out)

    def test_without_patch_the_change_fails(self):
        code, out = run_pair(hgd_pair(), profile=P25_PROFILE)
        self.assertEqual(code, 1, out); self.assertEqual(verdict(out, "D2"), "FAIL", out)

    def test_migrations_are_isolated(self):
        p = hgd_pair(); E = hgd_entries(p)
        for other in (P25_MIG, N_MIG, "P2_QUALITY_V02_STAGE", "F5_FY_LABEL_COLLISION"):
            with self.subTest(mig=other):
                code, out = self._run(p, E, mig=other)
                self.assertEqual(code, 3, out)


class PathKeyEscapeV213(unittest.TestCase):
    """v2.13: object keys holding "/" or "~" are single path tokens (RFC 6901 escaping); other keys are unchanged."""
    DOC = {"a": {"10-KT": 1, "10-KT/A": 2, "x~y": [3, {"p/q": 4}]}, "b": {}}

    def test_flat_escapes_and_round_trips(self):
        fl = ck.flat(self.DOC)
        self.assertEqual(sorted(fl), ["/a/10-KT", "/a/10-KT~1A", "/a/x~0y[0]", "/a/x~0y[1]/p~1q", "/b"])
        self.assertEqual(ck.unflatten(fl), self.DOC)
        self.assertEqual(ck.get_path(self.DOC, "/a/10-KT~1A"), 2)
        self.assertEqual(ck.get_path(self.DOC, "/a/x~0y[1]/p~1q"), 4)
        self.assertIsNone(ck.get_path(self.DOC, "/a/10-KT/A"))

    def test_plain_keys_unchanged(self):
        d = {"stages": {"growth": {"components": {"revenue_yoy": {"status": "OK"}}}}, "l": [1, {"k": None}]}
        self.assertEqual(sorted(ck.flat(d)), ["/l[0]", "/l[1]/k", "/stages/growth/components/revenue_yoy/status"])
