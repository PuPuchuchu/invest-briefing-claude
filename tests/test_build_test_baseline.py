"""R4: regression-gate baseline generator (DEC-071)."""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / ".github" / "scripts" / "build_test_baseline.py"
_spec = importlib.util.spec_from_file_location("build_test_baseline", SCRIPT)
bb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bb)

SHA40 = "4aec16cced59e4a726203840e211f7bc84d70a82"
ZIP = "5946120e171793e295133333774a3664184f513636558f79634249c7414aa585"
MARK = "test_sec_history_eps_direct_only"


def xml(cases):
    """cases: (classname, name, status) with status passed/failure/error/skipped."""
    body = []
    for cls, name, st in cases:
        inner = {"passed": "", "skipped": '<skipped message="s"/>',
                 "failure": '<failure message="AssertionError: x">t.py:1: AssertionError</failure>',
                 "error": '<error message="E">t.py:1: E</error>'}[st]
        body.append(f'<testcase classname="{cls}" name="{name}">{inner}</testcase>')
    return '<?xml version="1.0"?><testsuites><testsuite name="pytest">' + "".join(body) + \
        "</testsuite></testsuites>"


def previous(tests, ptests=11, pfailed=2):
    return {"schema_version": 2, "baseline_commit": "8c1cf41ab3e1eabb40cd31c077ee4e655f35428e",
            "known_failures": {}, "tests": tests,
            "protected": {"classname_markers": [MARK], "tests": ptests, "failed": pfailed,
                          "note": "n"}}


PROT = [(f"tests.{MARK}", f"p{i}", "failure" if i < 2 else "passed") for i in range(11)]
OLD = {"tests.a::t1": "passed", "tests.a::t2": "passed", "tests.a::t3": "skipped"}
CASES = [("tests.a", "t1", "passed"), ("tests.a", "t2", "passed"), ("tests.a", "t3", "skipped"),
         ("tests.b", "n1", "passed"), ("tests.b", "n2", "skipped")] + PROT


def run_build(tmp_path, cases, prev, **kw):
    rep = tmp_path / "r.xml"
    rep.write_text(xml(cases))
    args = dict(baseline_commit=SHA40, source_run_id="48984331533", report_zip_sha256=ZIP)
    args.update(kw)
    return bb.build(str(rep), prev, **args)


def test_happy_path_classifies_and_records_provenance(tmp_path):
    b = run_build(tmp_path, CASES, previous(OLD))
    c = b["provenance"]["counts"]
    assert (c["previous_tests"], c["retained"], c["added"], c["removed"], c["total"], c["skipped"]) \
        == (3, 3, 2, 0, 5, 2)
    assert b["protected"] == {"classname_markers": [MARK], "tests": 11, "failed": 2,
                              "note": bb.PROTECTED_NOTE}
    assert b["provenance"]["source_run_id"] == "48984331533"
    assert b["provenance"]["report_zip_sha256"] == ZIP
    assert b["baseline_commit"] == SHA40 and b["known_failures"] == {}
    assert list(b["tests"]) == sorted(b["tests"])
    assert not any(MARK in t for t in b["tests"])            # protected never named


def test_generated_baseline_passes_the_unchanged_gate(tmp_path):
    b = run_build(tmp_path, CASES, previous(OLD))
    rep = bb.gate.parse_report(str(tmp_path / "r.xml"), [MARK])
    res = bb.gate.evaluate(rep, b)
    assert res["verdict"] == "PASS" and res["added_tests"] == {} and res["missing_baseline_tests"] == []


def test_deterministic_bytes(tmp_path):
    a = bb.dumps(run_build(tmp_path, CASES, previous(OLD)))
    b = bb.dumps(run_build(tmp_path, list(reversed(CASES)), previous(OLD)))
    assert a == b and a.endswith("\n")


@pytest.mark.parametrize("mutate,msg", [
    (lambda c: c + [("tests.b", "n3", "failure")], "fail or error"),
    (lambda c: c + [("tests.b", "n3", "error")], "fail or error"),
    (lambda c: [x for x in c if x[1] != "t2"], "missing"),
    (lambda c: [("tests.a", "t1", "skipped")] + [x for x in c if x[1] != "t1"], "now skipped"),
    (lambda c: c + [("tests.b", "n1", "passed")], "duplicate"),
    (lambda c: [x for x in c if x[1] != "p5"], "protected test count fell"),
    (lambda c: [("tests." + MARK, "p5", "failure")] + [x for x in c if x[1] != "p5"],
     "protected failure count rose"),
    (lambda c: [], "no test cases"),
])
def test_refuses_anything_that_would_loosen_or_misstate(tmp_path, mutate, msg):
    with pytest.raises(bb.BaselineError, match=msg):
        run_build(tmp_path, mutate(list(CASES)), previous(OLD))


@pytest.mark.parametrize("kw", [dict(baseline_commit="abc"), dict(source_run_id="run1"),
                                dict(report_zip_sha256="x" * 64)])
def test_refuses_bad_provenance(tmp_path, kw):
    with pytest.raises(bb.BaselineError):
        run_build(tmp_path, CASES, previous(OLD), **kw)


def test_cli_ok_and_refused(tmp_path):
    rep = tmp_path / "r.xml"
    rep.write_text(xml(CASES))
    prev = tmp_path / "prev.json"
    prev.write_text(json.dumps(previous(OLD)))
    out = tmp_path / "new.json"
    args = [sys.executable, str(SCRIPT), "--report", str(rep), "--previous", str(prev),
            "--baseline-commit", SHA40, "--source-run-id", "48984331533",
            "--report-zip-sha256", ZIP, "--out", str(out)]
    r = subprocess.run(args, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == ("BASELINE_OK previous=3 retained=3 added=2 removed=0 total=5 "
                                "protected=11/2")
    assert json.loads(out.read_text())["provenance"]["counts"]["added"] == 2
    bad = tmp_path / "bad.xml"
    bad.write_text("<not-xml")
    out2 = tmp_path / "new2.json"
    r = subprocess.run(args[:3] + [str(bad)] + args[4:-1] + [str(out2)], capture_output=True, text=True)
    assert r.returncode == 1 and "BASELINE_REFUSED" in r.stderr and not out2.exists()


def test_current_committed_baseline_is_a_valid_previous():
    """Structural check only -- the size grows with each reviewed refresh, so it
    is not pinned here (DEC-071 R4). It must stay a usable 'previous'."""
    prev = json.loads((ROOT / ".github/ci/full_suite_baseline.json").read_text())
    assert prev["schema_version"] == 2 and isinstance(prev["known_failures"], dict)
    assert prev["protected"]["tests"] == 11 and prev["protected"]["failed"] == 2
    assert len(prev["tests"]) >= 1139                         # never smaller than DEC-031
    assert not any(MARK in t for t in prev["tests"])          # protected never named
    prov = prev.get("provenance")
    if prov is not None:                                      # generated baselines
        c = prov["counts"]
        assert c["total"] == len(prev["tests"]) and c["removed"] == 0
        assert c["retained"] + c["added"] == c["total"]
        assert prov["source_run_id"].isdigit() and len(prov["report_zip_sha256"]) == 64
