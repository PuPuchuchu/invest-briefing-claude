"""Gate B G2b orchestration (pre-registration v6.9 final §5.0, §5.2, §6.4, §6.7, §7.2, §7.5).

Merge, selection and report logic is tested on fabricated records (no simulation and
no area-2 random numbers). One end-to-end test runs a real shard on the G2a tuples
(area 4, v 0, s 0, g 7) with a small inner bootstrap.
"""
import copy
import math
import json
import pathlib
import random

import pytest

np = pytest.importorskip("numpy")

from src.gateb import constants as C      # noqa: E402
from src.gateb import g2b                  # noqa: E402
from src.gateb import sim                  # noqa: E402
from src.gateb import sim69 as M           # noqa: E402
from src.gateb import stats as S           # noqa: E402
from src.gateb import v69 as V             # noqa: E402

STAT = V.stat_modules_sha256(g2b.pkg_dir())
ORCH = g2b.orchestrator_sha256(g2b.pkg_dir())
PROCS = M.PROCEDURE_ORDER
ENV = {"numpy": "2.2.6", "python": "3.12.16", "bitgenerator": "PCG64", "tuple_rule": M.TUPLE_RULE,
       "runner_image_os": "ubuntu24", "runner_image_version": "20261214.1",
       "cpu_model": "AMD EPYC 7763", "cpu_features": "SSE42,AVX,FMA3,AVX2",
       "probe_event": "1" * 64, "probe_float": "2" * 64}
ENV2 = dict(ENV, runner_image_version="20261221.2", cpu_model="Intel Xeon 8370C",
            cpu_features="SSE42,AVX,FMA3,AVX2,AVX512F", probe_float="3" * 64)   # another host
NUM0 = {k: 0 for k in g2b.NUMERICAL_KEYS}
PV0 = {"git_sha": "a" * 40, "workflow_ref": "o/r/.github/workflows/gateb-g2b.yml@refs/heads/x",
       "workflow_sha": "a" * 40, "run_id": "1001", "run_attempt": "1",
       "cli_sha256": "c" * 64, "workflow_file_sha256": "d" * 64}   # complete Actions-like
PV_STAGE = {k: PV0[k] for k in g2b.PROVENANCE_STAGE_KEYS}
FIRST_SAMPLE = {"type": "excess_nonfinite", "sample": 5, "dataset": 7, "stock": 3, "session": 40,
                "direction": 1}
SI0 = {"invalid_evaluations": {ph: 0 for ph in g2b.INTEGRITY_PHASES},
       "invalid_samples": {t: 0 for t in M.INTEGRITY_TYPES}, "first": None}


def undefined(*_a, **_k):
    """Stands in for pilot_d_log: the skipped candidate has no value from log returns either."""
    return {q: float("nan") for q in C.QUESTIONS}


# ---------------------------------------------------------------------------
# fabricated calibration

def cal_record(s, g, cls="FEASIBLE"):
    sc = sim.SCENARIOS[s]
    null = not any(sc.targets)
    p = {"mu_b": 0.0, "mu_s": 0.0, "lam_s": 1.0} if null else \
        {"mu_b": 0.001 * (1 + s), "mu_s": 0.0005 * (1 + g), "lam_s": 1.5}
    return {"kind": g2b.CAL_KIND, "schema": g2b.SCHEMA, "prereg": C.PREREG_VERSION, "s": s,
            "sid": sc.sid, "g": g, "combo": g2b.combo_dict(g), "targets": list(sc.targets),
            "params": p, "classification": cls,
            "residual_max": 0.02 if cls == "GRID_INFEASIBLE" else 0.001,
            "exact_null_d": {q: 0.0 for q in M.question_sets(sc.targets)[1]},
            "newton_iters": 0 if null else (5 if cls == "GRID_INFEASIBLE" else 2),
            "restarted": cls == "GRID_INFEASIBLE",
            "chunks": [10, 8 if cls == "GRID_INFEASIBLE" else 0],
            "numerical": dict(NUM0), "kappa": sim.KAPPA, "env": dict(ENV),
            "numeric_spec": g2b.NUMERIC_SPEC, "provenance": dict(PV0),
            "sample_integrity": copy.deepcopy(SI0), "skipped": {"newton": [], "restart": []},
            "numerical_rules": M.NUMERICAL_RULES,
            "newton_windows": sim.CALIB_MIN_WINDOWS, "grid_windows": 200_000,
            "stat_modules_sha256": STAT, "orchestrator_sha256": ORCH}


def cal_records(excluded=()):
    ex = set(map(tuple, excluded))
    return [cal_record(s, g, "GRID_INFEASIBLE" if (s, g) in ex else "FEASIBLE")
            for s, g in g2b.candidate_cells()]


def make_cal(excluded=()):
    return g2b.merge_calibration(cal_records(excluded), expected_stat_sha=STAT,
                                 expected_orch_sha=ORCH)


# ---------------------------------------------------------------------------
# fabricated shards

def fake_shard(cal, s, g, r0, r1, md=None, branch=None, area=2, v=0):
    n = r1 - r0
    md = md or {}
    branch = branch or {}
    rng = random.Random(f"{s},{g},{r0}")
    cells, bits, dig = {}, {}, {}
    for p in PROCS:
        m = md.get(p, 0)
        bn, bm = branch.get(p, (0, 0))
        mb = "1" * m + "0" * (n - m)
        bb = "1" * bm + "0" * (m - bm) + "1" * (bn - bm) + "0" * (n - m - (bn - bm))
        cells[p] = {"s": s, "g": g, "procedure": p, "reps": n, "md": m, "dir_err": 0,
                    "power": {q: 0 for q in C.QUESTIONS}, "rejected_effect": 0,
                    "wrong_effect": 0, "branch_n": bn, "branch_md": bm,
                    "status": {"EVALUATED": n}}
        bits[p] = {"md": mb, "branch": bb}
        dig[p] = [f"{rng.getrandbits(64):016x}" for _ in range(n)]
    return {"kind": g2b.SHARD_KIND, "schema": g2b.SCHEMA, "prereg": C.PREREG_VERSION,
            "area": area, "v": v, "s": s, "g": g, "r_from": r0, "r_to": r1,
            "b_inner": C.SIM_INNER_REPS, "block_len": C.BLOCK_LENGTH,
            "calibration_sha256": cal["calibration_sha256"],
            "params": g2b._params_dict(g2b.params_for(cal, s, g)),
            "stat_modules_sha256": STAT, "orchestrator_sha256": ORCH, "env": dict(ENV),
            "numeric_spec": g2b.NUMERIC_SPEC, "provenance": dict(PV0),
            "cells": cells, "bits": bits, "digests": dig,
            "boot_seeds": [f"{rng.getrandbits(64):016x}" for _ in range(n)]}


def all_shards(cal, size=1000, special=None):
    special = special or {}
    out = []
    for s, g, a, b in plan(cal, shard_size=size):
        kw = special.get((s, g, a), {})
        out.append(fake_shard(cal, s, g, a, b, **kw))
    return out


def plan(cal, **kw):
    return g2b.plan_stage1(cal, expected_stat_sha=STAT, expected_orch_sha=ORCH, **kw)


def auto_manifests(shards, cal, max_jobs=250):
    """Job manifests as s1-run would write them for exactly these files: normal shards
    round-robin over up to `max_jobs` completed jobs, each failure record in its own
    failed job. Used so that tests of other merge rules see consistent manifests."""
    norm = [x for x in shards if isinstance(x, dict) and x.get("kind") != g2b.SHARD_FAILURE_KIND]
    fail = [x for x in shards if isinstance(x, dict) and x.get("kind") == g2b.SHARD_FAILURE_KIND]
    k = min(len(norm), max_jobs)
    groups = [(norm[j::k], None) for j in range(k)] + [([], f) for f in fail]
    n = len(groups)
    proto = (norm or fail or [{}])[0]
    out = []
    for j, (done, f) in enumerate(groups):
        rng = lambda x: [x.get("s"), x.get("g"), x.get("r_from"), x.get("r_to")]   # noqa: E731
        man = {"kind": g2b.JOB_MANIFEST_KIND, "schema": g2b.SCHEMA, "numeric_spec": g2b.NUMERIC_SPEC,
               "job": j, "n_jobs": n, "shard_size": 1000,
               "calibration_sha256": cal["calibration_sha256"],
               "assigned": [rng(x) for x in done] + ([rng(f)] if f else []),
               "completed": [rng(x) for x in done], "not_run": [],
               "failed": {"shard": rng(f), "r": f["where"]["r"]} if f else None,
               "error_shard": None, "error": None, "error_stage": None,
               "status": "failed" if f else "completed",
               "stat_modules_sha256": proto.get("stat_modules_sha256", STAT),
               "orchestrator_sha256": proto.get("orchestrator_sha256", ORCH),
               "env": dict(proto.get("env", ENV)), "provenance": dict(proto.get("provenance", PV0))}
        out.append(man)
    return out


def merge(shards, cal, **kw):
    kw.setdefault("manifests", auto_manifests(list(shards), cal))
    return g2b.merge_stage1(shards, cal, expected_stat_sha=STAT, expected_orch_sha=ORCH, **kw)


@pytest.fixture(scope="module")
def cal():
    return make_cal()


@pytest.fixture(scope="module")
def shards(cal):
    return all_shards(cal)


# ---------------------------------------------------------------------------
# planning

def test_assign_jobs_partition_and_limits():
    tasks = g2b.calibration_tasks()
    for n in (1, 7, 76, 228):
        jobs = g2b.assign_jobs(tasks, n)
        flat = [t for j in jobs for t in j]
        assert sorted(flat) == sorted(tasks) and len(flat) == len(tasks) == 228
        assert jobs == g2b.assign_jobs(tasks, n)
    for bad in (0, 257, 229):
        with pytest.raises(ValueError):
            g2b.assign_jobs(tasks, bad)


@pytest.mark.parametrize("size", [2000, 1000, 333, 1])
def test_plan_stage1_covers_each_cell_exactly_once(cal, size):
    cover = {}
    for s, g, a, b in plan(cal, shard_size=size):
        cover.setdefault((s, g), []).extend(range(a, b))
    assert sorted(cover) == sorted(map(tuple, cal["K"]))
    assert all(sorted(v) == list(range(1000, 3000)) for v in cover.values())


# ---------------------------------------------------------------------------
# calibration merge

def test_calibration_merge_k_and_checksums(cal):
    assert cal["K_size"] == 228 and cal["subsets_ok"] and cal["excluded"] == []
    assert cal["k_sha256"] == M.k_sha256(M.k_cells([]))
    g2b.verify_calibration(cal)
    shuffled = cal_records()
    random.Random(1).shuffle(shuffled)
    again = g2b.merge_calibration(shuffled, expected_stat_sha=STAT, expected_orch_sha=ORCH)
    assert again["calibration_sha256"] == cal["calibration_sha256"]


def test_calibration_exclusions_change_k():
    c2 = make_cal(excluded=[(8, 0), (14, 4)])
    assert c2["K_size"] == 226 and [8, 0] not in c2["K"]
    assert {e["s"] for e in c2["excluded"]} == {8, 14}
    assert c2["k_sha256"] != make_cal()["k_sha256"]


def test_calibration_subset_coverage_failure_blocks_stage1():
    ex = [(s, g) for s in (7, 8) for g in range(12)]           # every {B3}-only cell (S4)
    c2 = make_cal(excluded=ex)
    assert not c2["subsets_ok"] and c2["subset_coverage"]["B3"] == 0
    with pytest.raises(g2b.MergeError) as e:
        plan(c2)
    assert e.value.code == "SUBSETS"
    with pytest.raises(g2b.MergeError) as e:
        merge([], c2)
    assert e.value.code == "SUBSETS"


@pytest.mark.parametrize("mutate,code", [
    (lambda rs: rs.pop(17), "MISSING_CELL"),
    (lambda rs: rs.append(copy.deepcopy(rs[3])), "DUPLICATE"),
    (lambda rs: rs[5].update(stat_modules_sha256="0" * 64), "PROVENANCE"),
    (lambda rs: rs[5].update(orchestrator_sha256="0" * 64), "PROVENANCE"),
    (lambda rs: rs[0].update(params={"mu_b": 0.01, "mu_s": 0.0, "lam_s": 1.0}), "MALFORMED"),
    (lambda rs: rs[30].update(residual_max=0.0051), "CLASS_INCONSISTENT"),
    (lambda rs: rs[30].update(classification="MAYBE"), "MALFORMED"),
    (lambda rs: rs[30].update(sid="S0"), "MALFORMED"),
    (lambda rs: rs[30].update(g=12), "UNEXPECTED_CELL"),
    (lambda rs: rs[30]["params"].update(lam_s=float("nan")), "MALFORMED"),
])
def test_calibration_merge_rejects(mutate, code):
    rs = cal_records()
    mutate(rs)
    with pytest.raises(g2b.MergeError) as e:
        g2b.merge_calibration(rs, expected_stat_sha=STAT, expected_orch_sha=ORCH)
    assert e.value.code == code


def test_calibration_tamper_detected(cal):
    bad = copy.deepcopy(cal)
    bad["cells"][40]["params"]["mu_b"] += 1e-9
    with pytest.raises(g2b.MergeError):
        g2b.verify_calibration(bad)


# ---------------------------------------------------------------------------
# stage-1 merge

def test_merge_complete_and_deterministic(cal, shards):
    m1 = merge(shards, cal)
    rev = list(reversed(shards))
    random.Random(7).shuffle(rev)
    m2 = merge(rev, cal)
    assert m1["merged_sha256"] == m2["merged_sha256"]
    assert m1["K_size"] == 228 and m1["shards"] == 456
    assert all(row["procedures"][p]["reps"] == 2000 for row in m1["cells"] for p in PROCS)
    assert m1["boot_seed_duplicates"] == 0
    g2b.verify_merged(m1, cal)


def _split(full, cut):
    """Split full-range shards at r = cut into two shards with identical per-replicate content."""
    out = []
    for x in full:
        for a, b in ((x["r_from"], cut), (cut, x["r_to"])):
            y = copy.deepcopy(x)
            i, j = a - x["r_from"], b - x["r_from"]
            y["r_from"], y["r_to"] = a, b
            for p in PROCS:
                md, br = x["bits"][p]["md"][i:j], x["bits"][p]["branch"][i:j]
                c = y["cells"][p]
                c.update(reps=j - i, md=md.count("1"), branch_n=br.count("1"),
                         branch_md=sum(1 for u, v in zip(md, br) if u == v == "1"),
                         status={"EVALUATED": j - i})
                y["bits"][p] = {"md": md, "branch": br}
                y["digests"][p] = x["digests"][p][i:j]
            y["boot_seeds"] = x["boot_seeds"][i:j]
            out.append(y)
    return out


def test_partition_changes_run_sha_but_not_statistical_content(cal):
    """D-1: the same replicates sharded 1 x 2000 or 2 x 1000 (cut at 1700) give identical
    cells, cells_sha256 and selection; merged_sha256 differs because it also identifies
    the shard list of the particular run."""
    full = all_shards(cal, size=2000,
                      special={(5, 3, 1000): {"md": {"C_MAXT": 103}, "branch": {"C_MAXT": (40, 30)}}})
    m1, m2 = merge(full, cal), merge(_split(full, 1700), cal)
    assert m1["cells"] == m2["cells"] and m1["cells_sha256"] == m2["cells_sha256"]
    assert m1["merged_sha256"] != m2["merged_sha256"] and m2["shards"] == 2 * m1["shards"]
    r1, r2 = g2b.select(m1, cal), g2b.select(m2, cal)
    assert r1["procedure"] == r2["procedure"] == "A_HOLM"
    assert r1["stage1_cells_sha256"] == r2["stage1_cells_sha256"] == m1["cells_sha256"]
    assert r1["stage1_results_sha256"] != r2["stage1_results_sha256"]


@pytest.mark.parametrize("mutate,code", [
    (lambda sh: sh.pop(11), "MISSING_SHARD"),                                   # one half missing
    (lambda sh: [sh.pop(0), sh.pop(0)], "MISSING_CELL"),                        # whole cell
    (lambda sh: sh.append(copy.deepcopy(sh[4])), "DUPLICATE"),                  # same file twice
    (lambda sh: sh[1].update(r_from=999), "MALFORMED"),                         # outside area-2 r
    (lambda sh: sh[1]["cells"]["C_MAXT"].update(md=1), "MALFORMED"),            # counts vs bits
    (lambda sh: sh[1]["cells"]["A_HOLM"].update(reps=999), "MALFORMED"),
    (lambda sh: sh[1]["cells"].pop("A_BONF"), "MALFORMED"),
    (lambda sh: sh[1]["cells"]["C_MAXT"]["status"].update(EVALUATED=999), "MALFORMED"),
    (lambda sh: sh[1]["bits"]["C_MAXT"].update(md="2" + sh[1]["bits"]["C_MAXT"]["md"][1:]), "MALFORMED"),
    (lambda sh: sh[1]["digests"]["C_MAXT"].pop(), "MALFORMED"),
    (lambda sh: sh[1]["boot_seeds"].pop(), "MALFORMED"),
    (lambda sh: sh[1].update(calibration_sha256="0" * 64), "PROVENANCE"),
    (lambda sh: sh[1].update(stat_modules_sha256="0" * 64), "PROVENANCE"),
    (lambda sh: sh[1].update(orchestrator_sha256="0" * 64), "PROVENANCE"),
    (lambda sh: sh[1]["params"].update(mu_b=0.5), "PROVENANCE"),
    (lambda sh: sh[1].update(area=4), "PROVENANCE"),
    (lambda sh: sh[1].update(b_inner=99), "PROVENANCE"),
    (lambda sh: sh[1]["env"].update(numpy="2.5.3"), "ENV_MISMATCH"),
    (lambda sh: sh[1].update(kind="other"), "MALFORMED"),
])
def test_merge_rejects(cal, shards, mutate, code):
    sh = copy.deepcopy(shards)
    mutate(sh)
    with pytest.raises(g2b.MergeError) as e:
        merge(sh, cal)
    assert e.value.code == code


def test_merge_rejects_overlap_and_gap(cal):
    sh = all_shards(cal, size=1000)
    over = copy.deepcopy(sh) + [fake_shard(cal, 0, 0, 1500, 2500)]
    with pytest.raises(g2b.MergeError) as e:
        merge(over, cal)
    assert e.value.code == "DUPLICATE"
    gap = [x for x in sh if not (x["s"] == 0 and x["g"] == 0)]
    gap += [fake_shard(cal, 0, 0, 1000, 1999), fake_shard(cal, 0, 0, 2000, 3000)]
    with pytest.raises(g2b.MergeError) as e:
        merge(gap, cal)
    assert e.value.code == "MISSING_SHARD"


def test_merge_rejects_cell_outside_k():
    c2 = make_cal(excluded=[(8, 0)])
    sh = all_shards(c2)
    sh.append(fake_shard(c2, 8, 0, 1000, 2000))
    with pytest.raises(g2b.MergeError) as e:
        merge(sh, c2)
    assert e.value.code == "UNEXPECTED_CELL"


def test_merged_tamper_detected(cal, shards):
    m = merge(shards, cal)
    bad = copy.deepcopy(m)
    bad["cells"][3]["procedures"]["C_MAXT"]["md"] += 5
    with pytest.raises(g2b.MergeError) as e:
        g2b.verify_merged(bad, cal)
    assert e.value.code == "PROVENANCE"


# ---------------------------------------------------------------------------
# selection (§6.7) and report (§7.5, §6.4)

def _sel(cal, special):
    return g2b.select(merge(all_shards(cal, special=special), cal), cal)


def test_select_boundary_102_passes_103_fails(cal):
    # 102 errors in 2000 -> pass; 103 -> fail. Split across the two shards of a cell.
    ok = {(5, 3, 1000): {"md": {"C_MAXT": 51}}, (5, 3, 2000): {"md": {"C_MAXT": 51}}}
    assert _sel(cal, ok)["procedure"] == "C_MAXT"
    bad = {(5, 3, 1000): {"md": {"C_MAXT": 52}}, (5, 3, 2000): {"md": {"C_MAXT": 51}}}
    assert _sel(cal, bad)["procedure"] == "A_HOLM"
    assert S.clopper_pearson_upper(102, 2000) <= 0.06 < S.clopper_pearson_upper(103, 2000)


def test_select_fixed_order_and_descriptive(cal):
    fail_c_h = {(0, 0, 1000): {"md": {"C_MAXT": 103, "A_HOLM": 103}}}
    assert _sel(cal, fail_c_h)["procedure"] == "A_BONF"
    fail_all = {(0, 0, 1000): {"md": {p: 103 for p in PROCS}}}
    assert _sel(cal, fail_all)["procedure"] == "DESCRIPTIVE"


def test_branch_errors_are_counted(cal):
    # 103 errors of which 60 inside the outcome-dependent branch: still a failing cell.
    sp = {(9, 1, 1000): {"md": {"C_MAXT": 103}, "branch": {"C_MAXT": (80, 60)}}}
    m = merge(all_shards(cal, special=sp), cal)
    assert g2b.select(m, cal)["procedure"] == "A_HOLM"
    rep = g2b.report(m, cal)
    row = next(r for r in rep["procedures"]["C_MAXT"]["cells"] if (r["s"], r["g"]) == (9, 1))
    assert row["errors"] == 103 and row["branch_n"] == 80 and row["branch_md"] == 60
    assert not row["passes"] and isinstance(row["branch_ub95"], float)
    other = next(r for r in rep["procedures"]["C_MAXT"]["cells"] if (r["s"], r["g"]) == (0, 0))
    assert other["branch_ub95"] == g2b.NOT_VERIFIED
    assert rep["procedures"]["C_MAXT"]["subset_branch"]["B2"] == {
        "n_br": 80, "x_br": 60, "ub95": S.clopper_pearson_upper(60, 80)}
    assert rep["procedures"]["C_MAXT"]["cells_failing"] == 1


def test_selection_record_and_stage2_preflight(cal, shards):
    m = merge(shards, cal)
    rec = g2b.select(m, cal)
    assert rec["k_sha256"] == cal["k_sha256"]
    assert rec["calibration_sha256"] == cal["calibration_sha256"]
    assert rec["stage1_results_sha256"] == m["merged_sha256"]
    assert rec["orchestrator_sha256"] == ORCH and rec["stat_modules_sha256"] == STAT
    k = [tuple(c) for c in cal["K"]]
    M.stage2_preflight(rec, g2b.pkg_dir(), k, [], orchestrator_sha=ORCH)
    with pytest.raises(S.InvariantViolation):
        M.stage2_preflight(rec, g2b.pkg_dir(), k, [], orchestrator_sha="0" * 64)


def test_select_refuses_non_stage1_merge(cal):
    sh = [fake_shard(cal, s, g, 0, 10, area=4) for s, g in map(tuple, cal["K"])]
    m = merge(sh, cal, area=4, r_range=(0, 10))
    with pytest.raises(g2b.MergeError):
        g2b.select(m, cal)


def test_report_has_required_fields(cal, shards):
    rep = g2b.report(merge(shards, cal), cal)
    row = rep["procedures"]["A_HOLM"]["cells"][0]
    for f in ("s", "sid", "g", "T", "rho", "D", "reps", "errors", "rate", "ub95",
              "ub_simultaneous", "passes", "dir_err", "branch_n", "branch_md", "branch_ub95",
              "status", "power", "de_cond", "calibration"):
        assert f in row
    assert rep["K_size"] == 228 and len(rep["procedures"]["C_MAXT"]["subset_max_ub95"]) == 8


def test_repro_pick_is_fixed(cal):
    a = g2b.repro_pick("ab" * 32, cal["K"])
    assert a == g2b.repro_pick("ab" * 32, cal["K"]) and len(a) == 3
    assert a != g2b.repro_pick("cd" * 32, cal["K"])


# ---------------------------------------------------------------------------
# end to end on the G2a tuples (area 4, v 0, s 0, g 7)

def _cal_with_env(env):
    """Calibration recorded in `env` with this checkout's provenance (CLI/workflow shas)."""
    rs = cal_records()
    for r in rs:
        r["env"] = dict(env)
        r["provenance"] = g2b._provenance()
    return _merge_cal(rs)


def test_real_shard_validates_and_reproduces(monkeypatch):
    cal = _cal_with_env(g2b._env())                    # calibration recorded in this environment
    real = g2b.run_shard(cal, 0, 7, 0, 100, area=4, v=0, b_inner=99)
    others = [fake_shard(cal, s, g, 0, 100, area=4) for s, g in map(tuple, cal["K"])
              if (s, g) != (0, 7)]
    for o in others:
        o["env"] = dict(real["env"])
        o["provenance"] = dict(real["provenance"])
        o["b_inner"] = 99
    m = merge(others + [real], cal, area=4, r_range=(0, 100), b_inner=99)
    row = next(c for c in m["cells"] if (c["s"], c["g"]) == (0, 7))
    for p in PROCS:
        assert row["procedures"][p]["md"] == real["cells"][p]["md"]
    monkeypatch.setattr(g2b, "repro_pick", lambda sha, k, n=3: [[0, 7]])
    assert g2b.repro_check(m, cal, b_inner=99)["all_identical"]
    bad = copy.deepcopy(real)
    bad["digests"]["A_BONF"][5] = "0" * 16
    m2 = merge(others + [bad], cal, area=4, r_range=(0, 100), b_inner=99)
    assert not g2b.repro_check(m2, cal, b_inner=99)["all_identical"]


def test_calibration_task_records_timing():
    rec, rt = g2b.run_calibration_task(0, 10)          # S0: nothing to calibrate
    assert rec["classification"] == "FEASIBLE" and rec["params"] == {
        "mu_b": 0.0, "mu_s": 0.0, "lam_s": 1.0}
    for f in ("seconds", "newton_s", "grid_s", "restart_s", "grid_points", "pilot_calls"):
        assert f in rt
    assert "seconds" not in rec


# ---------------------------------------------------------------------------
# CLI fails closed

def test_cli_stage1_needs_confirm_and_merge_fails_closed(tmp_path, cal, shards):
    import importlib.util
    import pathlib
    spec = importlib.util.spec_from_file_location(
        "rg2b", pathlib.Path(__file__).resolve().parents[1] / "scripts" / "run_gateb_g2b.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    cp = tmp_path / "cal.json"
    cp.write_text(json.dumps(cal))
    with pytest.raises(SystemExit):
        mod.main(["s1-run", "--cal", str(cp), "--job", "0", "--n-jobs", "228",
                  "--out-dir", str(tmp_path / "o")])
    d = tmp_path / "in"
    d.mkdir()
    for x in shards[:-1]:
        (d / f"shard_s{x['s']:02d}_g{x['g']:02d}_r{x['r_from']}.json").write_text(json.dumps(x))
    out = tmp_path / "merged.json"
    assert mod.main(["s1-merge", "--cal", str(cp), "--in-dir", str(d), "--out", str(out)]) == 3
    assert not out.exists()
    (d / "shard_bad.json").write_text("{not json")
    assert mod.main(["s1-merge", "--cal", str(cp), "--in-dir", str(d), "--out", str(out)]) == 3


# ---------------------------------------------------------------------------
# calibration control flow on a synthetic pilot (no simulation)

def _fake_pilot(kind):
    def pilot(g, v, n, p, size=100, kappa=sim.KAPPA, integrity=None):
        if kind == "nan_grid" and v == 1:
            return {q: float("nan") for q in C.QUESTIONS}
        if kind == "linear":
            return {"B1": 10.0 * p.mu_b, "B2": 0.0, "B3": 0.0}
        return {"B1": 0.1 * math.tanh(100.0 * p.mu_b), "B2": 0.0, "B3": 0.0}   # caps at 0.1
    return pilot


def test_calibrate_newton_converges_on_linear_pilot(monkeypatch):
    monkeypatch.setattr(M, "chunk_count", lambda *a, **k: 1)
    monkeypatch.setattr(M, "pilot_d", _fake_pilot("linear"))
    tm = {}
    cal = M.calibrate("S1a", 7, timing=tm)
    assert cal.classification == "FEASIBLE" and abs(cal.params.mu_b - 0.015) < 5e-4
    assert not cal.restarted and tm["grid_points"] == 0


def test_calibrate_unreachable_target_is_grid_infeasible(monkeypatch):
    monkeypatch.setattr(M, "chunk_count", lambda *a, **k: 1)
    monkeypatch.setattr(M, "pilot_d", _fake_pilot("capped"))
    tm = {}
    cal = M.calibrate("S1b", 0, timing=tm)                 # target 0.30 > cap 0.1
    assert cal.classification == "GRID_INFEASIBLE" and cal.restarted
    assert tm["grid_points"] == 13 and tm["grid_nonfinite"] == 0


def test_merge_rejects_branch_bits_inconsistent_with_branch_md(cal):
    sp = {(9, 1, 1000): {"md": {"C_MAXT": 10}, "branch": {"C_MAXT": (20, 5)}}}
    sh = all_shards(cal, special=sp)
    x = next(r for r in sh if (r["s"], r["g"], r["r_from"]) == (9, 1, 1000))
    br = x["bits"]["C_MAXT"]["branch"]
    assert br[:25] == "1" * 5 + "0" * 5 + "1" * 15
    # same n_br (20) but only 4 of them on error replicates (branch_md says 5)
    x["bits"]["C_MAXT"]["branch"] = "0" + "1" * 4 + "0" * 5 + "1" * 16 + br[26:]
    assert x["bits"]["C_MAXT"]["branch"].count("1") == 20
    with pytest.raises(g2b.MergeError) as e:
        merge(sh, cal)
    assert e.value.code == "MALFORMED"


def test_moment_violation_is_excluded():
    rs = cal_records()
    rs[5 * 12 + 2]["classification"] = "MOMENT_VIOLATION"
    rs[5 * 12 + 2]["params"]["lam_s"] = 40.0                  # beyond the moment limit
    c2 = g2b.merge_calibration(rs, expected_stat_sha=STAT, expected_orch_sha=ORCH)
    assert [5, 2] not in c2["K"] and c2["K_size"] == 227


def test_merged_bits_are_checked(cal, shards):
    m = merge(shards, cal)
    row = m["cells"][0]["procedures"]["C_MAXT"]
    assert len(row["md_bits"]) == 2000 and row["md_bits"].count("1") == row["md"]
    bad = copy.deepcopy(m)
    bad["cells"][0]["procedures"]["C_MAXT"]["md_bits"] = ""
    bad["cells_sha256"] = g2b.sha256_of(bad["cells"])         # checksums recomputed by a forger
    body = {x: bad[x] for x in bad if x != "merged_sha256"}
    bad["merged_sha256"] = g2b.sha256_of(body)
    with pytest.raises(g2b.MergeError) as e:
        g2b.verify_merged(bad, cal)
    assert e.value.code == "MALFORMED"


def test_run_cell_branch_tally_matches_trace(monkeypatch):
    def fake_eval(days, testable, *, procedure, **kw):
        res = {q: {"rejected": q == "B1", "d_hat": 0.1, "decision": "SUPPORTED" if q == "B1"
                   else "INCONCLUSIVE"} for q in C.QUESTIONS}
        return {"results": res, "status": "EVALUATED", "branch": procedure == "C_MAXT"}
    monkeypatch.setattr(M.V, "evaluate_v69", fake_eval)
    trace = []
    cells, _u, _s = M.run_cell(0, 7, sim.NULL_PARAMS, range(0, 3), area=4, v=0, trace=trace)
    c = cells["C_MAXT"]
    assert c.md == 3 and c.branch_n == 3 and c.branch_md == 3
    assert cells["A_HOLM"].branch_n == cells["A_HOLM"].branch_md == 0
    assert [row["C_MAXT"][:2] for _r, row in trace] == [(True, True)] * 3


# ---------------------------------------------------------------------------
# R2: classification cross-checks (A-2), numerical failures (B-1/B-2),
# environments (A-1/D-3), calibration code check (E-2)

def _merge_cal(rs):
    return g2b.merge_calibration(rs, expected_stat_sha=STAT, expected_orch_sha=ORCH)


def _expect(rs, code):
    with pytest.raises(g2b.MergeError) as e:
        _merge_cal(rs)
    assert e.value.code == code


EFFECT = 5 * 12 + 2          # S3a, g2 (effect cell)


def test_grid_infeasible_with_passing_residual_is_rejected():
    rs = cal_records(excluded=[(5, 2)])
    rs[EFFECT]["residual_max"] = 0.004
    _expect(rs, "CLASS_INCONSISTENT")


def test_grid_infeasible_without_restart_or_with_fallback_events_is_rejected():
    rs = cal_records(excluded=[(5, 2)])
    rs[EFFECT]["restarted"] = False
    _expect(rs, "CLASS_INCONSISTENT")
    for k in g2b.FALLBACK_NUMERICAL:
        rs = cal_records(excluded=[(5, 2)])
        rs[EFFECT]["numerical"][k] = 1
        _expect(rs, "CLASS_INCONSISTENT")
    rs = cal_records(excluded=[(5, 2)])
    rs[EFFECT]["numerical"]["newton_jacobian_nonfinite"] = 1   # first-Newton events: allowed
    assert _merge_cal(rs)["K_size"] == 227


def test_moment_violation_with_compliant_params_is_rejected():
    rs = cal_records()
    rs[EFFECT]["classification"] = "MOMENT_VIOLATION"
    assert sim.moment_ok(sim.EffectParams(**rs[EFFECT]["params"]), sim.COMBOS[2][1])
    _expect(rs, "CLASS_INCONSISTENT")


def test_feasible_with_moment_violating_params_is_rejected():
    rs = cal_records()
    rs[EFFECT]["params"]["lam_s"] = 40.0
    assert not sim.moment_ok(sim.EffectParams(**rs[EFFECT]["params"]), sim.COMBOS[2][1])
    _expect(rs, "CLASS_INCONSISTENT")


def test_numerical_failure_stops_calibration_and_never_excludes():
    rs = cal_records()
    rs[EFFECT].update(classification=M.NUMERICAL_FAILURE, residual_max=None,
                      params={"mu_b": None, "mu_s": 0.0, "lam_s": 1.0})
    _expect(rs, "NUMERICAL_FAILURE")
    assert M.NUMERICAL_FAILURE not in g2b.EXCLUDING


def test_mixed_calibration_environments_fail_closed():
    rs = cal_records()
    rs[100]["env"]["numpy"] = "2.5.3"
    _expect(rs, "ENV_MISMATCH")
    for key in ("python", "probe_event"):              # every strict key (bitgenerator and
        rs = cal_records()                             # tuple_rule are fixed by _check_env)
        rs[100]["env"][key] = "x"
        _expect(rs, "ENV_MISMATCH")
    rs = cal_records()
    del rs[100]["env"]["runner_image_os"]
    _expect(rs, "PROVENANCE")
    rs = cal_records()
    rs[100]["kappa"] = 0.15
    _expect(rs, "PROVENANCE")


def test_calibration_env_is_kept_in_merged_file(cal):
    assert cal["env"] == g2b.generator_env(ENV) and cal["kappa"] == sim.KAPPA
    assert all("numerical" in c for c in cal["cells"])


def test_wrong_calibration_stat_sha_refused_before_stage1(tmp_path, monkeypatch):
    rs = cal_records()
    for r in rs:
        r["stat_modules_sha256"] = "1" * 64
    other = g2b.merge_calibration(rs, expected_stat_sha="1" * 64, expected_orch_sha=ORCH)
    with pytest.raises(g2b.MergeError) as e:
        plan(other)
    assert e.value.code == "PROVENANCE"
    with pytest.raises(g2b.MergeError) as e:
        g2b.run_shard(other, 0, 7, 0, 1, area=4, v=0, b_inner=9)
    assert e.value.code == "PROVENANCE"
    rs = cal_records()
    for r in rs:
        r["orchestrator_sha256"] = "2" * 64
    other = g2b.merge_calibration(rs, expected_stat_sha=STAT, expected_orch_sha="2" * 64)
    with pytest.raises(g2b.MergeError):
        plan(other)
    import importlib.util
    import pathlib
    spec = importlib.util.spec_from_file_location(
        "rg2b2", pathlib.Path(__file__).resolve().parents[1] / "scripts" / "run_gateb_g2b.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    cp = tmp_path / "cal.json"
    cp.write_text(json.dumps(other))
    assert mod.main(["s1-plan", "--cal", str(cp)]) == 3


def test_shard_env_needs_runner_fields(cal, shards):
    sh = copy.deepcopy(shards)
    del sh[3]["env"]["runner_image_version"]
    with pytest.raises(g2b.MergeError) as e:
        merge(sh, cal)
    assert e.value.code == "PROVENANCE"
    sh = copy.deepcopy(shards)
    sh[3]["env"]["probe_event"] = "9" * 64              # decides events differently
    with pytest.raises(g2b.MergeError) as e:
        merge(sh, cal)
    assert e.value.code == "ENV_MISMATCH"


def test_env_records_runner_image(monkeypatch):
    monkeypatch.setenv("ImageOS", "ubuntu24")
    monkeypatch.setenv("ImageVersion", "20261214.1")
    env = g2b._env()
    assert env["runner_image_os"] == "ubuntu24" and env["runner_image_version"] == "20261214.1"
    monkeypatch.delenv("ImageOS")
    monkeypatch.delenv("ImageVersion")
    assert g2b._env()["runner_image_os"] is None
    g2b._check_env(g2b._env())


# --- calibrate on synthetic pilots (no simulation) ---------------------------

def _patch(monkeypatch, fn):
    monkeypatch.setattr(M, "chunk_count", lambda *a, **k: 1)
    monkeypatch.setattr(M, "pilot_d", lambda g, v, n, p, size=100, kappa=sim.KAPPA, integrity=None: fn(v, p))
    monkeypatch.setattr(M, "pilot_d_log", undefined)


def _d(x):
    return {"B1": x, "B2": 0.0, "B3": 0.0}


NAN = float("nan")


def _kinked(v, p):
    """d1 = 0 below mu_b 0.002 (first Newton sees a zero Jacobian and stops), 10*(mu-0.002) above."""
    return _d(0.0 if p.mu_b < 0.002 else 10.0 * (p.mu_b - 0.002))


def test_all_nan_grid_is_numerical_failure(monkeypatch):
    _patch(monkeypatch, lambda v, p: _d(NAN) if v == 1 else _kinked(v, p))
    tm = {}
    c = M.calibrate("S1a", 0, timing=tm)
    assert c.classification == M.NUMERICAL_FAILURE and not c.restarted
    assert c.numerical["grid_nonfinite"] == tm["grid_points"] == 13


def test_partially_nonfinite_grid_with_solution_is_feasible(monkeypatch):
    _patch(monkeypatch, lambda v, p: _d(NAN) if (v == 1 and p.mu_b > 0.1) else _kinked(v, p))
    c = M.calibrate("S1a", 0)
    assert c.classification == "FEASIBLE" and c.restarted
    assert c.numerical["grid_nonfinite"] == 2          # mu_b grid points above 0.1
    assert abs(c.params.mu_b - 0.017) < 1e-3


def test_partially_nonfinite_grid_without_solution_is_numerical_failure(monkeypatch):
    capped = lambda v, p: _d(0.1 * math.tanh(100.0 * p.mu_b))              # noqa: E731
    _patch(monkeypatch, lambda v, p: _d(NAN) if (v == 1 and p.mu_b > 0.1) else capped(v, p))
    c = M.calibrate("S1b", 0)
    assert c.classification == M.NUMERICAL_FAILURE and c.restarted
    # the same unreachable target without non-finite points stays GRID_INFEASIBLE
    _patch(monkeypatch, capped)
    assert M.calibrate("S1b", 0).classification == "GRID_INFEASIBLE"


def test_nonfinite_jacobian_in_restart_is_numerical_failure(monkeypatch):
    capped = lambda p: _d(0.1 * math.tanh(100.0 * p.mu_b))                 # noqa: E731
    _patch(monkeypatch, lambda v, p: _d(NAN) if (v == 0 and p.mu_b > 0.05) else capped(p))
    c = M.calibrate("S1b", 0)
    assert c.classification == M.NUMERICAL_FAILURE
    assert c.numerical["restart_residual_nonfinite"] == 1          # restart point itself is NaN


def test_nonfinite_jacobian_in_first_newton_is_resolved_by_grid(monkeypatch):
    lin = lambda p: _d(10.0 * p.mu_b)                                       # noqa: E731
    _patch(monkeypatch, lambda v, p: _d(NAN) if (v == 0 and 0.0005 < p.mu_b < 0.0015) else lin(p))
    c = M.calibrate("S1a", 0)
    assert c.numerical["newton_jacobian_nonfinite"] == 1
    assert c.classification == "FEASIBLE" and c.restarted


def test_lstsq_failure_is_counted_not_raised(monkeypatch):
    _patch(monkeypatch, lambda v, p: _d(10.0 * p.mu_b))
    def boom(*a, **k):
        raise np.linalg.LinAlgError("SVD did not converge")
    monkeypatch.setattr(M.np.linalg, "lstsq", boom)
    c = M.calibrate("S1a", 0)
    assert c.numerical["newton_lstsq_error"] >= 1 and c.numerical["restart_lstsq_error"] >= 1
    assert c.numerical["newton_jacobian_nonfinite"] == c.numerical["restart_jacobian_nonfinite"] == 0
    assert c.classification == M.NUMERICAL_FAILURE


def test_linesearch_ending_on_nonfinite_is_counted(monkeypatch):
    def f(v, p):
        if v == 0 and p.mu_b > 0.00105:
            return _d(NAN)
        return _d(10.0 * p.mu_b if 0.00095 <= p.mu_b <= 0.00105 else 0.0)
    _patch(monkeypatch, f)
    c = M.calibrate("S1a", 0)
    assert c.numerical["newton_linesearch_nonfinite"] == 1


def test_nonfinite_exact_null_is_numerical_failure(monkeypatch):
    _patch(monkeypatch, lambda v, p: {"B1": NAN, "B2": 0.0, "B3": 0.0})
    assert M.calibrate("S0", 7).classification == M.NUMERICAL_FAILURE      # B1 is an exact null


def test_record_stores_nonfinite_as_null(monkeypatch):
    monkeypatch.setattr(M, "calibrate", lambda sid, g, **k: M.Calib(
        sid, g, sim.EffectParams(NAN, 0.0, 1.0), NAN, {"B2": NAN, "B3": 0.0},
        M.NUMERICAL_FAILURE, 3, True, (1, 1), {"grid_nonfinite": 13}))
    rec, _rt = g2b.run_calibration_task(1, 0)
    assert rec["residual_max"] is None and rec["params"]["mu_b"] is None
    assert rec["exact_null_d"]["B2"] is None and rec["numerical"]["grid_nonfinite"] == 13
    json.dumps(rec, allow_nan=False)


def test_cells_checksum_catches_partial_forgery(cal, shards):
    m = merge(shards, cal)
    bad = copy.deepcopy(m)
    bad["cells"][7]["procedures"]["A_HOLM"]["dir_err"] += 1      # content change ...
    body = {x: bad[x] for x in bad if x != "merged_sha256"}
    bad["merged_sha256"] = g2b.sha256_of(body)                    # ... outer checksum redone only
    with pytest.raises(g2b.MergeError) as e:
        g2b.verify_merged(bad, cal)
    assert e.value.code == "PROVENANCE"


def test_nonfinite_exact_null_in_effect_scenario_is_numerical_failure(monkeypatch):
    _patch(monkeypatch, lambda v, p: {"B1": 10.0 * p.mu_b, "B2": NAN, "B3": 0.0})
    c = M.calibrate("S1a", 0)                          # B1 converges; B2 is an exact null
    assert c.classification == M.NUMERICAL_FAILURE and c.residual_max <= sim.CALIB_TOLERANCE



# ---------------------------------------------------------------------------
# R2.1: event names by cause; stage-1 vs calibration environment

def test_nonfinite_step_is_counted_under_its_own_name(monkeypatch):
    _patch(monkeypatch, lambda v, p: _d(10.0 * p.mu_b))
    monkeypatch.setattr(M.np.linalg, "lstsq",
                        lambda a, b, rcond=None: (np.array([np.nan]), None, 1, None))
    c = M.calibrate("S1a", 0)
    assert c.numerical["newton_step_nonfinite"] == 1 and c.numerical["restart_step_nonfinite"] == 1
    assert c.numerical["newton_lstsq_error"] == c.numerical["newton_jacobian_nonfinite"] == 0
    assert c.classification == M.NUMERICAL_FAILURE


def test_event_names_cover_every_newton_exit():
    assert set(g2b.NUMERICAL_KEYS) == {f"{ph}_{ev}" for ph in ("newton", "restart")
                                       for ev in M.NEWTON_EVENTS} | {"grid_nonfinite"}
    assert len(g2b.NUMERICAL_KEYS) == 15
    assert set(g2b.FALLBACK_NUMERICAL) == {"grid_nonfinite"} | {
        f"restart_{ev}" for ev in M.NEWTON_EVENTS
        if ev not in ("linesearch_outside_moment", "linesearch_not_better")}


@pytest.mark.parametrize("key,value", [("numpy", "0.0.0-other"), ("python", "0.0.0-other"),
                                       ("tuple_rule", "other")])
def test_stage1_refuses_environment_different_from_calibration(key, value):
    env = dict(g2b._env())
    env[key] = value
    if key == "tuple_rule":
        with pytest.raises(g2b.MergeError):
            _cal_with_env(env)                          # foreign tuple rule never merges
        return
    cal = _cal_with_env(env)
    with pytest.raises(g2b.MergeError) as e:
        g2b.run_shard(cal, 0, 7, 0, 1, area=4, v=0, b_inner=9)
    assert e.value.code == "ENV_MISMATCH"


def test_stage1_merge_compares_shard_env_with_calibration(cal):
    other = dict(ENV, numpy="2.5.3")
    sh = all_shards(cal)
    for x in sh:
        x["env"] = dict(other)
    with pytest.raises(g2b.MergeError) as e:
        merge(sh, cal)
    assert e.value.code == "ENV_MISMATCH"


def test_runner_image_difference_is_reported_not_blocking(cal):
    sh = all_shards(cal)
    for x in sh:
        x["env"] = dict(ENV, runner_image_version="20261228.1")
    m = merge(sh, cal)
    assert m["env"] == m["env_calibration"] and m["hosts"] != m["hosts_calibration"]
    rep = g2b.report(m, cal)
    assert rep["runner_image_same_as_calibration"] is False and rep["cpu_same_as_calibration"] is True
    assert g2b.report(merge(all_shards(cal), cal), cal)["runner_image_same_as_calibration"] is True


# ---------------------------------------------------------------------------
# R2.2: job counts, code provenance of merged files, record structure, bit generator

@pytest.mark.parametrize("n_tasks", [1, 7, 113, 114, 115, 228])
def test_default_jobs_never_exceed_tasks(n_tasks):
    n = g2b.resolve_jobs(n_tasks, None, g2b.STAGE1_N_JOBS)
    assert n == min(114, n_tasks)
    jobs = g2b.assign_jobs(list(range(n_tasks)), n)
    assert sorted(t for j in jobs for t in j) == list(range(n_tasks)) and all(jobs)
    assert g2b.resolve_jobs(n_tasks, None, g2b.CAL_N_JOBS) == min(228, n_tasks)


@pytest.mark.parametrize("n_tasks,requested", [(7, 8), (113, 114), (228, 257), (228, 0), (10, -1)])
def test_invalid_explicit_jobs_still_fail(n_tasks, requested):
    with pytest.raises(ValueError):
        g2b.resolve_jobs(n_tasks, requested, g2b.STAGE1_N_JOBS)
    assert g2b.resolve_jobs(228, 76, g2b.STAGE1_N_JOBS) == 76


def _small_k_cal():
    """Smallest possible K: the 48 null cells (S0, R1-R3 never need calibration and are
    always FEASIBLE) plus one effect cell for each remaining subset (S1a, S2a, S3a, S4a,
    S5a, S6a at g 0) = 54 cells, below the recommended 114 jobs."""
    keep = {(s, 0) for s in (1, 3, 5, 7, 9, 11)}
    ex = [(s, g) for s, g in g2b.candidate_cells()
          if any(sim.SCENARIOS[s].targets) and (s, g) not in keep]
    c = make_cal(excluded=ex)
    assert c["K_size"] == 54 and c["subsets_ok"]
    return c


def _cli():
    import importlib.util
    import pathlib
    spec = importlib.util.spec_from_file_location(
        "rg2b3", pathlib.Path(__file__).resolve().parents[1] / "scripts" / "run_gateb_g2b.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_cli_plan_caps_default_jobs_for_small_k(tmp_path, capsys):
    mod, cp = _cli(), tmp_path / "cal.json"
    cp.write_text(json.dumps(_small_k_cal()))
    assert mod.main(["s1-plan", "--cal", str(cp)]) == 0
    assert json.loads(capsys.readouterr().out) == {"job": list(range(54)), "n_jobs": 54}
    assert mod.main(["s1-plan", "--cal", str(cp), "--shard-size", "1000"]) == 0
    assert json.loads(capsys.readouterr().out)["n_jobs"] == 108
    assert mod.main(["s1-plan", "--cal", str(cp), "--shard-size", "500"]) == 0
    assert json.loads(capsys.readouterr().out)["n_jobs"] == 114               # 216 tasks: capped
    assert mod.main(["s1-plan", "--cal", str(cp), "--n-jobs", "55"]) == 2     # explicit, invalid
    assert mod.main(["cal-plan"]) == 0
    assert json.loads(capsys.readouterr().out)["n_jobs"] == 228


def _foreign_code_run(stat, orch):
    rs = cal_records()
    for r in rs:
        r["stat_modules_sha256"], r["orchestrator_sha256"] = stat, orch
    cal = g2b.merge_calibration(rs, expected_stat_sha=stat, expected_orch_sha=orch)
    sh = []
    for s, g in map(tuple, cal["K"]):
        for a in (1000, 2000):
            x = fake_shard(cal, s, g, a, a + 1000)
            x["stat_modules_sha256"], x["orchestrator_sha256"] = stat, orch
            sh.append(x)
    mans = auto_manifests(sh, cal)
    return cal, g2b.merge_stage1(sh, cal, expected_stat_sha=stat, expected_orch_sha=orch,
                                 manifests=mans)


@pytest.mark.parametrize("which", ["orch", "stat"])
def test_merged_from_older_code_is_refused(which):
    stat, orch = (STAT, "0" * 64) if which == "orch" else ("0" * 64, ORCH)
    cal, merged = _foreign_code_run(stat, orch)
    for fn in (g2b.select, g2b.report):
        with pytest.raises(g2b.MergeError) as e:
            fn(merged, cal)
        assert e.value.code == "PROVENANCE"
    with pytest.raises(g2b.MergeError):
        g2b.repro_check(merged, cal)
    g2b.verify_merged(merged, cal, expected_stat_sha=stat, expected_orch_sha=orch)   # own code: ok


def test_merge_stage1_checks_calibration_orchestrator(shards):
    rs = cal_records()
    for r in rs:
        r["orchestrator_sha256"] = "3" * 64
    cal = g2b.merge_calibration(rs, expected_stat_sha=STAT, expected_orch_sha="3" * 64)
    sh = copy.deepcopy(shards)
    for x in sh:
        x["calibration_sha256"] = cal["calibration_sha256"]
    with pytest.raises(g2b.MergeError) as e:
        merge(sh, cal)
    assert e.value.code == "PROVENANCE"


GI = 5 * 12 + 2          # S3a, g2 used as a GRID_INFEASIBLE record below


@pytest.mark.parametrize("field,value,code", [
    ("newton_iters", -1, "MALFORMED"), ("newton_iters", 25, "MALFORMED"),
    ("newton_iters", "2", "MALFORMED"), ("newton_iters", True, "MALFORMED"),
    ("restarted", 1, "MALFORMED"), ("restarted", "true", "MALFORMED"),
    ("chunks", [10], "MALFORMED"), ("chunks", [0, 0], "MALFORMED"), ("chunks", [10, -1], "MALFORMED"),
    ("chunks", [10.0, 0], "MALFORMED"), ("chunks", "10,0", "MALFORMED"),
    ("exact_null_d", {}, "MALFORMED"), ("exact_null_d", {"B1": 0.0, "B2": 0.0, "B3": 0.0}, "MALFORMED"),
])
def test_malformed_calibration_record_fields(field, value, code):
    rs = cal_records()
    rs[EFFECT][field] = value
    _expect(rs, code)


def test_numerical_counter_structure():
    rs = cal_records(excluded=[(5, 2)])
    rs[GI]["numerical"]["newton_jacobian_nonfinite"] = 1
    rs[GI]["numerical"]["newton_lstsq_error"] = 1              # Newton cannot end twice
    _expect(rs, "MALFORMED")
    rs = cal_records(excluded=[(5, 2)])
    rs[GI]["numerical"]["newton_step_nonfinite"] = 2
    _expect(rs, "MALFORMED")
    rs = cal_records()
    rs[EFFECT]["numerical"]["grid_nonfinite"] = 26              # S3a grid has 25 x 13 = 325 points
    rs[EFFECT]["restarted"], rs[EFFECT]["chunks"] = True, [10, 8]
    assert _merge_cal(rs)["K_size"] == 228      # grid events with a solution: allowed (N5)
    rs = cal_records()
    rs[EFFECT]["numerical"]["grid_nonfinite"] = 326
    _expect(rs, "MALFORMED")


@pytest.mark.parametrize("mutate", [
    lambda r: r.update(restarted=True),                                   # restart without grid
    lambda r: r.update(chunks=[10, 8]),                                   # grid without restart
    lambda r: r["numerical"].update(newton_jacobian_nonfinite=1),         # event, no fallback
    lambda r: r.update(newton_iters=13),                                  # > 12 without restart
])
def test_feasible_record_flow_inconsistencies(mutate):
    rs = cal_records()
    mutate(rs[EFFECT])
    _expect(rs, "CLASS_INCONSISTENT")


def test_solution_with_restart_event_is_inconsistent():
    rs = cal_records()
    rs[EFFECT].update(restarted=True, chunks=[10, 8], newton_iters=14)
    assert _merge_cal(rs)["K_size"] == 228                          # restarted solution: fine
    rs[EFFECT]["numerical"]["restart_linesearch_nonfinite"] = 1
    _expect(rs, "CLASS_INCONSISTENT")


def test_null_cell_must_not_have_run_a_calibration():
    rs = cal_records()
    rs[0]["newton_iters"] = 1
    _expect(rs, "CLASS_INCONSISTENT")


def test_real_records_pass_the_new_checks(monkeypatch):
    """Records produced by run_calibration_task (synthetic pilots for speed) satisfy the
    structural and flow checks for every class the algorithm can produce."""
    _patch(monkeypatch, _kinked)                                # first Newton fails, grid solves
    out = {}
    for s, g in ((1, 0), (0, 0)):
        rec, _rt = g2b.run_calibration_task(s, g)
        out[(s, g)] = rec
    assert out[(1, 0)]["classification"] == "FEASIBLE" and out[(1, 0)]["restarted"]
    for (s, g), rec in out.items():
        sc = sim.SCENARIOS[s]
        g2b._check_cal_structure(rec, sc, g, rec["numerical"])
        g2b._check_cal_flow(rec, sc, rec["numerical"])


def test_bitgenerator_is_read_from_the_implementation():
    assert g2b._env()["bitgenerator"] == M.BIT_GENERATOR.__name__ == "PCG64"
    assert type(M.data_rng(4, 0, 0, 7, 0).bit_generator) is M.BIT_GENERATOR


@pytest.mark.parametrize("field", ["stat_modules_sha256", "orchestrator_sha256"])
def test_merged_code_sha_checked_independently_of_calibration(cal, shards, field):
    """Current calibration, but a merged file claiming other code: refused on its own."""
    m = copy.deepcopy(merge(shards, cal))
    m[field] = "9" * 64
    body = {x: m[x] for x in m if x != "merged_sha256"}
    m["merged_sha256"] = g2b.sha256_of(body)
    with pytest.raises(g2b.MergeError) as e:
        g2b.verify_merged(m, cal)
    assert e.value.code == "PROVENANCE"


# ---------------------------------------------------------------------------
# R3: sample-level numerical integrity (gateb-numeric-integrity-v1), provenance (D-2),
# repro environment reporting (D-4). No area-2 / area-3 tuples are used.

def _market_and_samples(params=sim.NULL_PARAMS):
    """One G2a-tuple data set (area 4, v 0, s 0, g 7, r 0), built like make_dataset."""
    rng = M.data_rng(4, 0, 0, 7, 0)
    t_len, rho, d = sim.COMBOS[7]
    n_lv = t_len + C.HOLD_DAYS - 1
    buy, sell = sim.level_paths(rng, 1, n_lv, d), sim.level_paths(rng, 1, n_lv, d)
    mkt = sim.prices(sim.draw_shocks(rng, 1, sim.PRE + n_lv), buy, sell, rho, params, sim.KAPPA)
    return mkt, sim.build_samples(mkt, buy, sell, t_len)


def test_clean_data_has_no_integrity_findings():
    mkt, sm = _market_and_samples()
    counts, first = M.integrity_counts(mkt, sm)
    assert counts == {t: 0 for t in M.INTEGRITY_TYPES} and first is None
    assert np.isnan(mkt.opens[..., 0]).all() and np.isnan(mkt.spy_open[..., 0]).all()  # by design


@pytest.mark.parametrize("bad", [np.nan, np.inf, -np.inf])
@pytest.mark.parametrize("array,index", [("closes", (0, 3, 300)), ("opens", (0, 5, 1)),
                                         ("spy_close", (0, 10)), ("spy_open", (0, 7))])
def test_injected_price_values_are_detected(bad, array, index):
    mkt, sm = _market_and_samples()
    getattr(mkt, array)[index] = bad
    counts, first = M.integrity_counts(mkt, sm)
    assert counts["price_nonfinite"] == 1 and sum(counts.values()) == 1
    assert first["type"] == "price_nonfinite" and first["array"] == array
    assert first["index"] == list(index)


@pytest.mark.parametrize("value", [0.0, -1.0])
def test_nonpositive_prices_are_detected(value):
    mkt, sm = _market_and_samples()
    mkt.closes[0, 2, 100] = value
    counts, first = M.integrity_counts(mkt, sm)
    assert counts["price_nonpositive"] == 1 and first["type"] == "price_nonpositive"


@pytest.mark.parametrize("bad", [np.nan, np.inf, -np.inf])
@pytest.mark.parametrize("field", ["excess", "mdd", "sigma"])
def test_injected_sample_values_are_detected(bad, field):
    mkt, sm = _market_and_samples()
    getattr(sm, field)[17] = bad
    counts, first = M.integrity_counts(mkt, sm)
    assert counts[f"{field}_nonfinite"] == 1 and sum(counts.values()) == 1
    assert first["type"] == f"{field}_nonfinite" and first["sample"] == 17
    assert first["stock"] == int(sm.stock[17]) and first["session"] == int(sm.session[17])


def test_nan_would_otherwise_be_a_silent_non_event():
    """The gap this closes: NaN compares False, so the sample looks like a non-event."""
    mkt, sm = _market_and_samples()
    sm.excess[0] = np.nan
    out, under, _b3, _v = sim.events(sm)
    assert not out[0] and not under[0]


def _poisoned_prices(bad=np.inf):
    real = sim.prices

    def prices(*a, **k):
        mkt = real(*a, **k)
        mkt.closes[..., -1] = bad
        return mkt
    return prices


@pytest.mark.parametrize("bad", [np.nan, np.inf, -np.inf])
def test_make_dataset_refuses_invalid_samples(monkeypatch, bad):
    monkeypatch.setattr(M.sim, "prices", _poisoned_prices(bad))
    with pytest.raises(M.SampleIntegrityError) as e:
        M.make_dataset(sim.SCENARIOS[0], 7, 0, sim.NULL_PARAMS, area=4, v=0)
    assert e.value.where == {"area": 4, "v": 0, "s": 0, "g": 7, "r": 0}
    assert e.value.counts["price_nonfinite"] > 0
    assert isinstance(e.value, S.InvariantViolation)


def test_pilot_returns_nan_and_counts_on_invalid_samples(monkeypatch):
    ok = M.pilot_d(7, 0, 1, sim.NULL_PARAMS, size=3)
    assert all(math.isfinite(v) for v in ok.values())
    monkeypatch.setattr(M.sim, "prices", _poisoned_prices())
    found = {}
    d = M.pilot_d(7, 0, 2, sim.NULL_PARAMS, size=3, integrity=found)
    assert all(math.isnan(v) for v in d.values())
    assert found["price_nonfinite"] > 0 and found["first"]["chunk"] == 0


def _integrity_pilot(bad_when):
    def pilot(g, v, n, p, size=100, kappa=sim.KAPPA, integrity=None):
        if bad_when(v, p):
            if integrity is not None:
                integrity["excess_nonfinite"] = integrity.get("excess_nonfinite", 0) + 4
                integrity.setdefault("first", {"type": "excess_nonfinite", "chunk": 0, "v": v})
            return {q: float("nan") for q in C.QUESTIONS}
        return _kinked(v, p)
    return pilot


def test_invalid_grid_samples_with_solution_are_recorded(monkeypatch):
    monkeypatch.setattr(M, "chunk_count", lambda *a, **k: 1)
    monkeypatch.setattr(M, "pilot_d", _integrity_pilot(lambda v, p: v == 1 and p.mu_b > 0.1))
    c = M.calibrate("S1a", 0)
    assert c.classification == "FEASIBLE"
    assert c.integrity["invalid_evaluations"]["grid"] == c.numerical["grid_nonfinite"] == 2
    assert c.integrity["invalid_samples"]["excess_nonfinite"] == 8
    assert c.integrity["first"]["phase"] == "grid"


def test_invalid_samples_without_solution_are_numerical_failure(monkeypatch):
    monkeypatch.setattr(M, "chunk_count", lambda *a, **k: 1)
    capped = lambda v, p: _d(0.1 * math.tanh(100.0 * p.mu_b))              # noqa: E731
    def pilot(g, v, n, p, size=100, kappa=sim.KAPPA, integrity=None):
        if v == 1 and p.mu_b > 0.1:
            return _integrity_pilot(lambda *_: True)(g, v, n, p, integrity=integrity)
        return capped(v, p)
    monkeypatch.setattr(M, "pilot_d", pilot)
    c = M.calibrate("S1b", 0)
    assert c.classification == M.NUMERICAL_FAILURE                    # never GRID_INFEASIBLE


def test_invalid_null_cell_is_numerical_failure(monkeypatch):
    monkeypatch.setattr(M, "chunk_count", lambda *a, **k: 1)
    monkeypatch.setattr(M, "pilot_d", _integrity_pilot(lambda v, p: True))
    c = M.calibrate("S0", 7)
    assert c.classification == M.NUMERICAL_FAILURE
    assert c.integrity["invalid_evaluations"]["null"] == 1


def test_calibration_record_carries_integrity_and_merge_checks_it(monkeypatch):
    monkeypatch.setattr(M, "chunk_count", lambda *a, **k: 1)
    monkeypatch.setattr(M, "pilot_d", _integrity_pilot(lambda v, p: v == 1 and p.mu_b > 0.1))
    rec, _rt = g2b.run_calibration_task(1, 0)
    assert rec["sample_integrity"]["invalid_evaluations"]["grid"] == 2
    assert rec["numeric_spec"] == g2b.NUMERIC_SPEC and set(rec["provenance"]) == set(g2b.PROVENANCE_KEYS)
    json.dumps(rec, allow_nan=False)


@pytest.mark.parametrize("mutate,code", [
    (lambda r: r["sample_integrity"]["invalid_evaluations"].update(newton=1), "MALFORMED"),
    (lambda r: r["sample_integrity"]["invalid_samples"].update(mdd_nonfinite=3), "MALFORMED"),
    (lambda r: r["sample_integrity"].pop("first"), "MALFORMED"),
    (lambda r: r["sample_integrity"]["invalid_samples"].update(price_nonfinite=-1), "MALFORMED"),
    (lambda r: r.update(numeric_spec="other"), "PROVENANCE"),
    (lambda r: r.update(provenance={"git_sha": "x"}), "PROVENANCE"),
])
def test_merge_rejects_malformed_integrity(mutate, code):
    rs = cal_records()
    mutate(rs[EFFECT])
    _expect(rs, code)


def test_grid_invalid_evaluations_must_be_nonfinite_grid_points():
    rs = cal_records()
    r = rs[EFFECT]
    r.update(restarted=True, chunks=[10, 8], newton_iters=4)
    r["sample_integrity"]["invalid_evaluations"]["grid"] = 2
    r["sample_integrity"]["invalid_samples"]["excess_nonfinite"] = 5
    r["sample_integrity"]["first"] = dict(FIRST_SAMPLE, phase="grid", v=1, chunk=3)
    _expect(rs, "CLASS_INCONSISTENT")                    # grid_nonfinite is 0
    r["numerical"]["grid_nonfinite"] = 2
    assert _merge_cal(rs)["integrity_totals"]["invalid_evaluations"]["grid"] == 2


def test_settled_null_cell_with_invalid_samples_is_inconsistent():
    rs = cal_records()
    rs[0]["sample_integrity"]["invalid_evaluations"]["null"] = 1
    rs[0]["sample_integrity"]["invalid_samples"]["sigma_nonfinite"] = 1
    rs[0]["sample_integrity"]["first"] = dict(FIRST_SAMPLE, type="sigma_nonfinite", phase="null",
                                              v=0, chunk=2)
    _expect(rs, "CLASS_INCONSISTENT")


def test_stage1_shard_with_invalid_samples_becomes_failure_record(monkeypatch):
    cal = _cal_with_env(g2b._env())
    monkeypatch.setattr(M.sim, "prices", _poisoned_prices(np.nan))
    rec = g2b.run_shard(cal, 0, 7, 0, 3, area=4, v=0, b_inner=9)        # G2a tuples only
    assert rec["kind"] == g2b.SHARD_FAILURE_KIND and rec["where"]["r"] == 0
    assert rec["counts"]["price_nonfinite"] > 0 and "cells" not in rec
    json.dumps(rec, allow_nan=False)
    rec = dict(rec, area=2, v=0, r_from=1000, r_to=2000, where=dict(rec["where"], area=2, r=1000))
    sh = [x for x in all_shards(cal) if (x["s"], x["g"], x["r_from"]) != (0, 7, 1000)]
    for x in sh:
        x.update(env=dict(rec["env"]), provenance=dict(rec["provenance"]))
    with pytest.raises(g2b.MergeError) as e:
        merge(sh + [rec], cal)
    assert e.value.code == "SAMPLE_INTEGRITY"
    assert e.value.diagnostics["integrity_failures"][0]["r"] == 1000
    assert not e.value.diagnostics["gaps"] and not e.value.diagnostics["overlaps"]


def test_cli_stage1_writes_failure_and_exits(monkeypatch, tmp_path, capsys):
    mod, cp = _cli(), tmp_path / "cal.json"
    cp.write_text(json.dumps(_small_k_cal()))
    fail = {"kind": g2b.SHARD_FAILURE_KIND, "where": {"r": 1000}, "counts": {"price_nonfinite": 1},
            "first": {"type": "price_nonfinite", "array": "closes", "index": [0, 1, 300]}}
    monkeypatch.setattr(mod.g2b, "run_shard", lambda *a, **k: fail)      # no random numbers drawn
    with pytest.raises(SystemExit) as e:
        mod.main(["s1-run", "--cal", str(cp), "--job", "0", "--out-dir", str(tmp_path / "o"),
                  "--confirm", "STAGE1"])
    assert e.value.code == 5
    assert len(list((tmp_path / "o").glob("shard_*.json"))) == 1


def test_repro_reports_integrity_failure_and_environment(monkeypatch):
    cal = _cal_with_env(g2b._env())
    real = g2b.run_shard(cal, 0, 7, 0, 100, area=4, v=0, b_inner=99)
    others = [fake_shard(cal, s, g, 0, 100, area=4) for s, g in map(tuple, cal["K"]) if (s, g) != (0, 7)]
    for o in others:
        o.update(env=dict(real["env"]), provenance=dict(real["provenance"]), b_inner=99)
    m = merge(others + [real], cal, area=4, r_range=(0, 100), b_inner=99)
    monkeypatch.setattr(g2b, "repro_pick", lambda sha, k, n=3: [[0, 7]])
    ok = g2b.repro_check(m, cal, b_inner=99)
    assert ok["all_identical"] and ok["generator_env_same"] and ok["runner_image_same"]
    assert ok["env_stage1"] == m["env"]
    monkeypatch.setattr(M.sim, "prices", _poisoned_prices())
    bad = g2b.repro_check(m, cal, b_inner=99)
    assert not bad["all_identical"] and "integrity_failure" in bad["cells"][0]


def test_provenance_is_recorded_and_must_agree_within_a_stage(monkeypatch, cal, shards):
    monkeypatch.setenv("GITHUB_SHA", "a" * 40)
    monkeypatch.setenv("GITHUB_RUN_ID", "123")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    pv = g2b._provenance()
    assert pv["git_sha"] == "a" * 40 and pv["run_id"] == "123"
    assert pv["cli_sha256"] and pv["workflow_file_sha256"]               # files of this checkout
    sh = copy.deepcopy(shards)
    sh[5]["provenance"] = dict(PV0, git_sha="b" * 40)
    with pytest.raises(g2b.MergeError) as e:
        merge(sh, cal)
    assert e.value.code == "PROVENANCE"
    sh = copy.deepcopy(shards)
    sh[5]["provenance"] = dict(PV0, run_attempt="2")                      # re-run of a failed job
    assert merge(sh, cal)["provenance"] == PV_STAGE
    rs = cal_records()
    rs[9]["provenance"] = dict(PV0, run_id="999")
    _expect(rs, "PROVENANCE")


def test_report_compares_provenance_of_both_stages(cal, shards):
    rep = g2b.report(merge(shards, cal), cal)
    assert rep["provenance_cross_stage"] == {"same_commit": True, "complete": True}
    assert "provenance_stage1" in rep and "provenance_calibration" in rep


@pytest.mark.parametrize("mutate", [
    lambda x: x.update(numeric_spec="gateb-numeric-integrity-v0"),
    lambda x: x.pop("numeric_spec"),
    lambda x: x.update(provenance={"git_sha": "x"}),
    lambda x: x["provenance"].update(cli_sha256=7),
])
def test_shard_numeric_spec_and_provenance_are_validated(cal, shards, mutate):
    sh = copy.deepcopy(shards)
    mutate(sh[11])
    with pytest.raises(g2b.MergeError) as e:
        merge(sh, cal)
    assert e.value.code == "PROVENANCE"


def test_repro_flags_a_different_runner_image(monkeypatch):
    cal = _cal_with_env(g2b._env())
    real = g2b.run_shard(cal, 0, 7, 0, 100, area=4, v=0, b_inner=99)
    others = [fake_shard(cal, s, g, 0, 100, area=4) for s, g in map(tuple, cal["K"]) if (s, g) != (0, 7)]
    for o in others:
        o.update(env=dict(real["env"]), provenance=dict(real["provenance"]), b_inner=99)
    m = merge(others + [real], cal, area=4, r_range=(0, 100), b_inner=99)
    monkeypatch.setattr(g2b, "repro_pick", lambda sha, k, n=3: [[0, 7]])
    monkeypatch.setenv("ImageVersion", "29991231.1")          # generator env unchanged
    out = g2b.repro_check(m, cal, b_inner=99)
    assert out["generator_env_same"] and not out["runner_image_same"]
    assert out["all_identical"]                                 # shown next to the result


# ---------------------------------------------------------------------------
# R3.1: failure-record validation, job manifests, partition diagnostics,
# first-location validation, merged-file spec/provenance policy

def fail_rec(cal, s=0, g=0, r0=1000, r1=2000, r=1500, **over):
    rec = {"kind": g2b.SHARD_FAILURE_KIND, "schema": g2b.SCHEMA, "prereg": C.PREREG_VERSION,
           "numeric_spec": g2b.NUMERIC_SPEC, "area": 2, "v": 0, "s": s, "g": g,
           "r_from": r0, "r_to": r1, "where": {"area": 2, "v": 0, "s": s, "g": g, "r": r},
           "counts": {t: (3 if t == "price_nonfinite" else 0) for t in M.INTEGRITY_TYPES},
           "first": {"type": "price_nonfinite", "array": "closes", "index": [0, 4, 300]},
           "calibration_sha256": cal["calibration_sha256"], "stat_modules_sha256": STAT,
           "orchestrator_sha256": ORCH, "env": dict(ENV), "provenance": dict(PV0)}
    rec.update(over)
    return rec


def _shards_without(cal, s, g, r0):
    return [x for x in all_shards(cal) if (x["s"], x["g"], x["r_from"]) != (s, g, r0)]


def _merge_code(sh, cal, **kw):
    with pytest.raises(g2b.MergeError) as e:
        merge(sh, cal, **kw)
    return e.value


def test_valid_failure_record_gives_sample_integrity(cal):
    e = _merge_code(_shards_without(cal, 0, 0, 1000) + [fail_rec(cal)], cal)
    assert e.code == "SAMPLE_INTEGRITY"
    d = e.diagnostics
    assert d["integrity_failures"] == [{"s": 0, "g": 0, "r_from": 1000, "r_to": 2000, "r": 1500,
                                        "counts": fail_rec(cal)["counts"],
                                        "first": fail_rec(cal)["first"]}]
    assert d["gaps"] == d["overlaps"] == d["missing_cells"] == [] and d["identical_files"] == 0


@pytest.mark.parametrize("over,code", [
    ({"kind": g2b.SHARD_FAILURE_KIND, "schema": 99}, "MALFORMED"),                     # 1
    ({"counts": None}, "MALFORMED"),
    ({"where": {"r": 1500}}, "MALFORMED"),
    ({"prereg": "v6.8"}, "PROVENANCE"),
    ({"numeric_spec": "gateb-numeric-integrity-v0"}, "PROVENANCE"),
    ({"calibration_sha256": "e" * 64}, "PROVENANCE"),                                   # 2
    ({"stat_modules_sha256": "f" * 64}, "PROVENANCE"),                                  # 3
    ({"orchestrator_sha256": "f" * 64}, "PROVENANCE"),
    ({"area": 4}, "PROVENANCE"),
    ({"env": {"numpy": "2.2.6"}}, "PROVENANCE"),
    ({"provenance": None}, "PROVENANCE"),
])
def test_malformed_or_foreign_failure_records_are_rejected(cal, over, code):
    e = _merge_code(_shards_without(cal, 0, 0, 1000) + [fail_rec(cal, **over)], cal)
    assert e.code == code and e.code != "SAMPLE_INTEGRITY"


@pytest.mark.parametrize("kw", [
    {"r": 2000}, {"r": 999}, {"r": 2500},                                               # 4
    {"r0": 1000, "r1": 3001}, {"s": 1, "g": 0, "r0": 1000, "r1": 2000, "r": 1500, "where": None},
])
def test_failure_location_outside_its_shard_is_rejected(cal, kw):
    where = kw.pop("where", "keep")
    rec = fail_rec(cal, **kw)
    if where is None:
        rec["where"]["s"] = 5                                     # names another cell
    assert _merge_code(_shards_without(cal, rec["s"], rec["g"], 1000) + [rec], cal).code == "MALFORMED"


@pytest.mark.parametrize("counts", [
    {"price_nonfinite": "3"}, {"price_nonfinite": 3.0}, {"price_nonfinite": -3},          # 5
    {"price_nonfinite": True}, {"price_nonfinite": 0},
])
def test_failure_count_types_are_strict(cal, counts):
    c = {t: 0 for t in M.INTEGRITY_TYPES}
    c.update(counts)
    rec = fail_rec(cal, counts=c)
    assert _merge_code(_shards_without(cal, 0, 0, 1000) + [rec], cal).code == "MALFORMED"


def test_calibration_integrity_count_types_are_strict():
    for bad in ("2", 2.0, True, None):
        rs = cal_records()
        rs[EFFECT]["sample_integrity"]["invalid_samples"]["mdd_nonfinite"] = bad
        _expect(rs, "MALFORMED")


BAD_FIRSTS = [                                                                          # 6
    None, [], {"type": "other"},
    {"type": "price_nonfinite", "array": "closes"},
    {"type": "price_nonfinite", "array": "volume", "index": [0, 1, 300]},
    {"type": "price_nonfinite", "array": "closes", "index": [0, 1]},
    {"type": "price_nonfinite", "array": "closes", "index": [0, 18, 300]},
    {"type": "price_nonfinite", "array": "closes", "index": [0, 1, 99999]},
    {"type": "price_nonfinite", "array": "opens", "index": [0, 1, 0]},                   # index 0 is by design NaN
    {"type": "price_nonfinite", "array": "spy_open", "index": [0, 0]},
    {"type": "price_nonfinite", "array": "closes", "index": [0, 1, -1]},
    {"type": "price_nonfinite", "array": "closes", "index": [1, 1, 300]},               # stage 1 has one data set
    {"type": "price_nonfinite", "array": "closes", "index": [0, 1, 300], "extra": 1},
    {"type": "excess_nonfinite", "sample": 1, "dataset": 0, "stock": 1, "session": 2},  # missing direction
    {"type": "price_nonpositive", "array": "closes", "index": [0, 1, 300]},             # type without count
]


@pytest.mark.parametrize("first", BAD_FIRSTS)
def test_malformed_first_location_in_failure_record(cal, first):
    rec = fail_rec(cal, first=first)
    assert _merge_code(_shards_without(cal, 0, 0, 1000) + [rec], cal).code == "MALFORMED"


def test_sample_first_location_ranges(cal):
    ok = {"type": "excess_nonfinite", "sample": 9, "dataset": 0, "stock": 17, "session": 98,
          "direction": 1}
    c = {t: (1 if t == "excess_nonfinite" else 0) for t in M.INTEGRITY_TYPES}
    rec = fail_rec(cal, counts=c, first=ok)                       # g 0: T = 100, session < 99
    assert _merge_code(_shards_without(cal, 0, 0, 1000) + [rec], cal).code == "SAMPLE_INTEGRITY"
    for k, v in (("session", 99), ("direction", 2), ("stock", 18), ("dataset", 1), ("sample", -1)):
        rec = fail_rec(cal, counts=c, first=dict(ok, **{k: v}))
        assert _merge_code(_shards_without(cal, 0, 0, 1000) + [rec], cal).code == "MALFORMED"


def _cal_with_first(first, ev=None, samples=None, g_chunks=(10, 8), restarted=True):
    rs = cal_records()
    r = rs[EFFECT]
    r.update(restarted=restarted, chunks=list(g_chunks), newton_iters=4)
    si = r["sample_integrity"]
    si["invalid_evaluations"].update(ev or {"grid": 1})
    si["invalid_samples"].update(samples or {"excess_nonfinite": 2})
    si["first"] = first
    r["numerical"]["grid_nonfinite"] = si["invalid_evaluations"]["grid"]
    return rs


def test_calibration_first_location_valid_case_merges():
    rs = _cal_with_first(dict(FIRST_SAMPLE, phase="grid", v=1, chunk=7))
    assert _merge_cal(rs)["integrity_totals"]["invalid_samples"]["excess_nonfinite"] == 2


@pytest.mark.parametrize("first", [                                                     # 7
    dict(FIRST_SAMPLE, phase="newton", v=0, chunk=1),       # phase without invalid evaluation
    dict(FIRST_SAMPLE, phase="grid", v=0, chunk=1),         # grid uses sample variant v 1
    dict(FIRST_SAMPLE, phase="grid", v=1, chunk=8),         # chunk outside the 8 grid chunks
    dict(FIRST_SAMPLE, phase="grid", v=1, chunk=-1),
    dict(FIRST_SAMPLE, phase="other", v=1, chunk=1),
    dict(FIRST_SAMPLE, type="mdd_nonfinite", phase="grid", v=1, chunk=1),   # type without count
    dict(FIRST_SAMPLE, dataset=100, phase="grid", v=1, chunk=1),            # pilot chunks hold 100
    {k: v for k, v in dict(FIRST_SAMPLE, phase="grid", v=1, chunk=1).items() if k != "chunk"},
    dict(FIRST_SAMPLE, phase="grid", v=1, chunk=1, extra=0),
])
def test_calibration_first_location_inconsistencies(first):
    _expect(_cal_with_first(first), "MALFORMED")


def test_calibration_first_price_location():
    f = {"type": "price_nonfinite", "array": "spy_close", "index": [99, 371], "phase": "grid",
         "v": 1, "chunk": 0}
    assert _merge_cal(_cal_with_first(f, samples={"price_nonfinite": 1}))
    for bad in ({"index": [100, 371]}, {"index": [5, 372]}, {"array": "spy_open", "index": [0, 0]}):
        _expect(_cal_with_first(dict(f, **bad), samples={"price_nonfinite": 1}), "MALFORMED")


def test_job_manifest_records_completed_failed_and_not_run(monkeypatch, tmp_path):     # 8
    mod, cp = _cli(), tmp_path / "cal.json"
    cal = _small_k_cal()
    cp.write_text(json.dumps(cal))
    calls = []

    def fake_run_shard(c, s, g, r0, r1):                         # draws no random numbers
        calls.append((s, g, r0, r1))
        if len(calls) == 3:
            return fail_rec(cal, s=s, g=g, r0=r0, r1=r1, r=r0 + 7)
        return {"kind": g2b.SHARD_KIND, "s": s, "g": g, "r_from": r0}
    monkeypatch.setattr(mod.g2b, "run_shard", fake_run_shard)
    out = tmp_path / "o"
    with pytest.raises(SystemExit) as e:
        mod.main(["s1-run", "--cal", str(cp), "--job", "0", "--n-jobs", "2", "--out-dir", str(out),
                  "--confirm", "STAGE1"])
    assert e.value.code == 5
    man = json.loads((out / "manifest_job000.json").read_text())
    assert man["status"] == "failed" and man["job"] == 0 and man["n_jobs"] == 2
    assert man["calibration_sha256"] == cal["calibration_sha256"]
    assert len(man["assigned"]) == 27 and len(man["completed"]) == 2 and len(man["not_run"]) == 24
    assert man["failed"]["shard"] == list(calls[2]) and man["failed"]["r"] == calls[2][2] + 7
    assert man["completed"] == [list(c) for c in calls[:2]] and man["not_run"] == man["assigned"][3:]
    assert man["error_shard"] is None and man["error"] is None and man["error_stage"] is None
    for key in ("env", "provenance", "stat_modules_sha256", "orchestrator_sha256", "shard_size"):
        assert key in man
    g2b.validate_manifest(man, cal)
    assert len(list(out.glob("shard_*.json"))) == 3


def test_job_manifest_on_success_and_on_error(monkeypatch, tmp_path):
    mod, cp = _cli(), tmp_path / "cal.json"
    cal = _small_k_cal()
    cp.write_text(json.dumps(cal))
    monkeypatch.setattr(mod.g2b, "run_shard",
                        lambda c, s, g, r0, r1: {"kind": g2b.SHARD_KIND, "s": s})
    assert mod.main(["s1-run", "--cal", str(cp), "--job", "1", "--n-jobs", "2",
                     "--out-dir", str(tmp_path / "a"), "--confirm", "STAGE1"]) == 0
    man = json.loads((tmp_path / "a" / "manifest_job001.json").read_text())
    assert man["status"] == "completed" and man["not_run"] == [] and man["failed"] is None
    assert man["error_shard"] is None and man["error"] is None and man["error_stage"] is None
    g2b.validate_manifest(man, cal)
    def boom(*a):
        raise MemoryError()
    monkeypatch.setattr(mod.g2b, "run_shard", boom)
    with pytest.raises(MemoryError):
        mod.main(["s1-run", "--cal", str(cp), "--job", "1", "--n-jobs", "2",
                  "--out-dir", str(tmp_path / "b"), "--confirm", "STAGE1"])
    man = json.loads((tmp_path / "b" / "manifest_job001.json").read_text())
    assert man["status"] == "error" and man["error"] == "MemoryError" and man["completed"] == []
    assert man["error_shard"] == man["assigned"][0] and man["error_stage"] == "run"
    assert man["not_run"] == man["assigned"][1:]                 # only never-attempted shards
    g2b.validate_manifest(man, cal)


def test_manifest_validation(cal):
    A, B, C = [0, 0, 1000, 2000], [0, 1, 1000, 2000], [0, 2, 1000, 2000]
    base = {"kind": g2b.JOB_MANIFEST_KIND, "schema": g2b.SCHEMA, "numeric_spec": g2b.NUMERIC_SPEC,
            "calibration_sha256": cal["calibration_sha256"], "assigned": [A, B, C],
            "completed": [A], "failed": None, "error_shard": B, "error": "OSError",
            "error_stage": "write", "not_run": [C], "status": "error", "job": 0, "n_jobs": 1,
            "shard_size": 1000, "env": dict(ENV), "provenance": dict(PV0)}
    g2b.validate_manifest(base, cal)
    ok_failed = dict(base, status="failed", failed={"shard": B, "r": 1500}, error_shard=None,
                     error=None, error_stage=None)
    g2b.validate_manifest(ok_failed, cal)
    ok_done = dict(ok_failed, status="completed", failed=None, completed=[A, B, C], not_run=[])
    g2b.validate_manifest(ok_done, cal)
    missing_key = dict(base)
    del missing_key["error_shard"]
    for bad, code in ((dict(base, calibration_sha256="e" * 64), "PROVENANCE"),
                      (dict(base, not_run=[]), "MALFORMED"),                    # C unaccounted
                      (dict(base, not_run=[B, C]), "MALFORMED"),                # attempted shard in not_run
                      (dict(base, error_shard=None), "MALFORMED"),              # error without shard
                      (dict(base, error_shard=[0, 1, "x", 2]), "MALFORMED"),
                      (dict(base, error_shard=5), "MALFORMED"),
                      (dict(base, error_shard=C, not_run=[B]), "MALFORMED"),    # order broken
                      (dict(base, error_shard=A), "MALFORMED"),                 # also completed
                      (dict(base, error_stage="other"), "MALFORMED"),
                      (dict(base, error=None), "MALFORMED"),
                      (dict(base, error=""), "MALFORMED"),
                      (missing_key, "MALFORMED"),
                      (dict(base, assigned=[A, B, B], not_run=[B]), "MALFORMED"),   # assigned twice
                      (dict(base, failed={"shard": B, "r": 1}), "MALFORMED"),   # failed and error
                      (dict(ok_failed, error="OSError"), "MALFORMED"),          # stray error fields
                      (dict(ok_done, error_stage="run"), "MALFORMED"),
                      (dict(ok_done, error_shard=C), "MALFORMED"),
                      (dict(base, status="failed"), "MALFORMED"),
                      (dict(base, completed=[[0, 0, 1000]]), "MALFORMED"),
                      (dict(base, numeric_spec="x"), "MALFORMED"),
                      (dict(base, status="bogus"), "MALFORMED"),
                      (dict(ok_failed, failed={"shard": 5}), "MALFORMED"),
                      (dict(ok_failed, failed={"shard": [0, 1, "x", 2]}), "MALFORMED"),
                      (dict(ok_failed, failed=[0, 1, 1000, 2000]), "MALFORMED"),
                      (dict(ok_done, not_run=[C], completed=[A, B]), "MALFORMED")):   # completed + not_run
        with pytest.raises(g2b.MergeError) as e:
            g2b.validate_manifest(bad, cal)
        assert e.value.code == code


def _error_job(cal, keep_file=False):
    """A job that wrote some shards and then failed on the next one (error manifest as
    s1-run writes it); the failed shard's file is absent unless keep_file."""
    sh, m = _mans(cal)
    m = copy.deepcopy(m)
    j = next(i for i, x in enumerate(m) if len(x["completed"]) >= 2)
    x = m[j]["completed"].pop()
    m[j].update(status="error", error_shard=x, error="OSError", error_stage="write")
    if not keep_file:
        sh = [y for y in sh if [y["s"], y["g"], y["r_from"], y["r_to"]] != x]
    return sh, m, x


def test_error_manifest_blocks_merge_as_job_incomplete(cal):
    sh, m, x = _error_job(cal)
    e = _merge_code(sh, cal, manifests=m)
    assert e.code == "JOB_INCOMPLETE" and str(tuple(x)) in str(e)
    # the error shard is accounted for: the only finding is the unfinished job
    assert [f[0] for f in e.diagnostics["manifest_findings"]] == ["JOB_INCOMPLETE"]
    assert x in e.diagnostics["gaps"] or [x[0], x[1]] in e.diagnostics["missing_cells"]


def test_error_shard_with_a_file_is_a_mismatch(cal):
    sh, m, x = _error_job(cal, keep_file=True)
    e = _merge_code(sh, cal, manifests=m)
    assert e.code == "JOB_INCOMPLETE"
    assert any(f[0] == "MANIFEST_MISMATCH" and "error shard with a file" in f[1]
               for f in e.diagnostics["manifest_findings"])


def test_error_shard_claimed_by_two_jobs(cal):
    sh, m, x = _error_job(cal)
    other = next(y for y in m if y["status"] == "completed")
    other["assigned"].append(x)
    other.update(status="error", error_shard=x, error="OSError", error_stage="run")
    e = _merge_code(sh, cal, manifests=m)
    assert any(f[0] == "DUPLICATE" for f in e.diagnostics["manifest_findings"])


def test_legacy_error_manifest_with_attempted_shard_in_not_run_is_rejected(cal):
    sh, m, x = _error_job(cal)
    j = next(i for i, y in enumerate(m) if y["status"] == "error")
    m[j].update(error_shard=None)
    m[j]["not_run"] = [x]                                    # the R3.3 representation
    assert _merge_code(sh, cal, manifests=m).code == "MALFORMED"


def test_completed_manifests_still_merge(cal, shards):
    assert merge(shards, cal)["kind"]

def test_sample_integrity_with_gap_overlap_and_not_run_is_fully_reported(cal):           # 9
    sh = _shards_without(cal, 0, 0, 1000)
    sh = [x for x in sh if (x["s"], x["g"], x["r_from"]) != (3, 4, 2000)]        # gap
    sh.append(fake_shard(cal, 5, 5, 1500, 2500))                                  # overlap
    sh = [x for x in sh if (x["s"], x["g"]) != (6, 6)]                            # missing cell
    man = {"kind": g2b.JOB_MANIFEST_KIND, "schema": g2b.SCHEMA, "numeric_spec": g2b.NUMERIC_SPEC,
           "calibration_sha256": cal["calibration_sha256"], "assigned": [[0, 0, 1000, 2000],
           [3, 4, 2000, 3000]], "completed": [], "status": "failed", "not_run": [[3, 4, 2000, 3000]],
           "error_shard": None, "error": None, "error_stage": None,
           "failed": {"shard": [0, 0, 1000, 2000], "r": 1500}, "job": 0, "n_jobs": 1,
           "shard_size": 1000, "env": dict(ENV), "provenance": dict(PV0),
           "stat_modules_sha256": STAT, "orchestrator_sha256": ORCH}
    e = _merge_code(sh + [fail_rec(cal)], cal, manifests=[man])
    assert e.code == "SAMPLE_INTEGRITY"
    d = e.diagnostics
    assert [3, 4, 2000, 3000] in d["gaps"] and [5, 5, 1500] in d["overlaps"]
    assert [6, 6] in d["missing_cells"] and (3, 4, 2000, 3000) in d["not_run"]
    assert len(d["integrity_failures"]) == 1


def test_partition_problems_without_integrity_failure_keep_their_codes(cal):
    sh = [x for x in all_shards(cal) if (x["s"], x["g"], x["r_from"]) != (3, 4, 2000)]
    e = _merge_code(sh, cal)
    assert e.code == "MISSING_SHARD" and e.diagnostics["gaps"] == [[3, 4, 2000, 3000]]


def test_cli_merge_with_integrity_failure_writes_only_diagnostics(cal, tmp_path):
    mod, cp = _cli(), tmp_path / "cal.json"
    cp.write_text(json.dumps(cal))
    d = tmp_path / "in"
    d.mkdir()
    for x in _shards_without(cal, 0, 0, 1000) + [fail_rec(cal)]:
        (d / f"shard_s{x['s']:02d}_g{x['g']:02d}_r{x['r_from']}.json").write_text(json.dumps(x))
    out, diag = tmp_path / "merged.json", tmp_path / "diag" / "d.json"
    assert mod.main(["s1-merge", "--cal", str(cp), "--in-dir", str(d), "--out", str(out),
                     "--diagnostics-out", str(diag)]) == 3
    assert not out.exists()                                  # no merged result, so no selection
    rep = json.loads(diag.read_text())
    assert rep["code"] == "SAMPLE_INTEGRITY" and "merged_sha256" not in rep and "cells" not in rep


def _rechecksum(m):
    body = {x: m[x] for x in m if x != "merged_sha256"}
    m["merged_sha256"] = g2b.sha256_of(body)
    return m


@pytest.mark.parametrize("mutate", [                                                    # 10
    lambda m: m.pop("numeric_spec"),
    lambda m: m.update(numeric_spec="gateb-numeric-integrity-v0"),
])
def test_verify_merged_requires_numeric_spec(cal, shards, mutate):
    m = copy.deepcopy(merge(shards, cal))
    mutate(m)
    with pytest.raises(g2b.MergeError) as e:
        g2b.verify_merged(_rechecksum(m), cal)
    assert e.value.code == "PROVENANCE"


@pytest.mark.parametrize("mutate", [                                                    # 11
    lambda m: m.update(provenance=None),
    lambda m: m.update(provenance={"git_sha": "a" * 40}),
    lambda m: m["provenance"].update(run_id=1001),
    lambda m: m["provenance"].update(run_attempt="1"),
    lambda m: m.update(provenance_calibration=None),
    lambda m: m["provenance_calibration"].update(run_id="7"),       # names another calibration run
])
def test_verify_merged_rejects_malformed_provenance(cal, shards, mutate):
    m = copy.deepcopy(merge(shards, cal))
    mutate(m)
    with pytest.raises(g2b.MergeError) as e:
        g2b.verify_merged(_rechecksum(m), cal)
    assert e.value.code == "PROVENANCE"


def test_cross_stage_provenance_policy(cal):                                            # 12
    def stage1(**pv):
        sh = all_shards(cal)
        for x in sh:
            x["provenance"] = dict(PV0, **pv)
        return merge(sh, cal)
    # another commit / run for stage 1 is expected (calibration file committed in between)
    m = stage1(git_sha="b" * 40, run_id="2002", workflow_sha="b" * 40)
    assert g2b.select(m, cal)["procedure"] == "C_MAXT"
    assert g2b.report(m, cal)["provenance_cross_stage"] == {"same_commit": False, "complete": True}
    # different CLI or workflow file: different code -> blocked everywhere
    for key in g2b.CROSS_STAGE_EQUAL:
        m = stage1(**{key: "9" * 64})
        for fn in (g2b.select, g2b.report, g2b.verify_merged):
            with pytest.raises(g2b.MergeError) as e:
                fn(m, cal)
            assert e.value.code == "PROVENANCE"
    # null on one side only is a mismatch, never "verified"
    m = stage1(cli_sha256=None)
    with pytest.raises(g2b.MergeError):
        g2b.verify_merged(m, cal)
    # complete code identity but missing Actions provenance: report allowed, selection not
    m = stage1(git_sha=None)
    assert g2b.report(m, cal)["provenance_cross_stage"]["complete"] is False
    with pytest.raises(g2b.MergeError) as e:
        g2b.select(m, cal)
    assert e.value.code == "PROVENANCE"


def test_real_pilot_first_location_passes_validation(monkeypatch):
    """The first-location object produced by the real code is accepted by the merge checks."""
    assert M.integrity_counts(*_market_and_samples()) == ({t: 0 for t in M.INTEGRITY_TYPES}, None)
    monkeypatch.setattr(M.sim, "prices", _poisoned_prices())
    found = {}
    M.pilot_d(2, 1, 1, sim.NULL_PARAMS, size=3, integrity=found)
    first = dict(found["first"], phase="grid")
    counts = {t: found.get(t, 0) for t in M.INTEGRITY_TYPES}
    g2b._check_first(first, counts, 2, context="calibration")


def test_inner_gap_is_reported(cal):
    sh = [x for x in all_shards(cal) if (x["s"], x["g"], x["r_from"]) != (3, 4, 1000)]
    e = _merge_code(sh, cal)                                    # second half present, first missing
    assert e.code == "MISSING_SHARD" and e.diagnostics["gaps"] == [[3, 4, 1000, 2000]]
    sh = [x for x in sh if (x["s"], x["g"], x["r_from"]) != (0, 0, 1000)]
    e = _merge_code(sh + [fail_rec(cal, s=0, g=0)], cal)
    assert e.code == "SAMPLE_INTEGRITY" and [3, 4, 1000, 2000] in e.diagnostics["gaps"]


def test_cli_calibration_merge_then_stage1_plan(tmp_path, capsys):
    """cal-merge on 228 record files -> calibration file usable by s1-plan; a missing
    record makes cal-merge fail closed without writing the calibration file."""
    mod = _cli()
    d = tmp_path / "in"
    d.mkdir()
    for r in cal_records(excluded=[(8, 0)]):
        (d / f"cal_s{r['s']:02d}_g{r['g']:02d}.json").write_text(json.dumps(r))
        (d / f"rt_s{r['s']:02d}_g{r['g']:02d}.json").write_text(json.dumps(
            {"s": r["s"], "g": r["g"], "sid": r["sid"], "seconds": 1.0, "grid_s": 0.0,
             "grid_points": 0, "max_rss_kb_so_far": 1000}))
    out, rt = tmp_path / "cal.json", tmp_path / "rt.json"
    assert mod.main(["cal-merge", "--in-dir", str(d), "--out", str(out), "--runtime-out", str(rt)]) == 0
    cal = json.loads(out.read_text())
    g2b.verify_calibration(cal)
    assert cal["K_size"] == 227 and json.loads(rt.read_text())["tasks"] == 228
    capsys.readouterr()
    assert mod.main(["s1-plan", "--cal", str(out)]) == 0
    assert json.loads(capsys.readouterr().out)["n_jobs"] == 114
    (d / "cal_s08_g00.json").unlink()
    out2 = tmp_path / "cal2.json"
    assert mod.main(["cal-merge", "--in-dir", str(d), "--out", str(out2),
                     "--runtime-out", str(tmp_path / "rt2.json")]) == 3
    assert not out2.exists()


# ---------------------------------------------------------------------------
# R3.3: manifests must account for every file (merge), and shard writing is audited

def _mans(cal, sh=None):
    sh = all_shards(cal) if sh is None else sh
    return sh, auto_manifests(sh, cal)


def test_merge_requires_manifests(cal):
    sh, _m = _mans(cal)
    e = _merge_code(sh, cal, manifests=[])
    assert e.code == "MISSING_MANIFEST"


def test_missing_duplicate_and_inconsistent_job_manifests(cal):
    sh, m = _mans(cal)
    assert _merge_code(sh, cal, manifests=m[:-1]).code == "MISSING_MANIFEST"
    assert _merge_code(sh, cal, manifests=m + [copy.deepcopy(m[3])]).code == "DUPLICATE"
    m2 = copy.deepcopy(m)
    m2[0]["n_jobs"] = len(m) + 1
    assert _merge_code(sh, cal, manifests=m2).code == "MANIFEST_MISMATCH"


def test_unfinished_job_blocks_even_when_all_files_exist(cal):
    sh, m = _mans(cal)
    m = copy.deepcopy(m)
    x = m[5]["completed"].pop()                         # its file is present
    m[5].update(status="error", error="OSError", error_stage="write", error_shard=x)
    e = _merge_code(sh, cal, manifests=m)
    assert e.code == "JOB_INCOMPLETE"
    assert any(f[0] == "MANIFEST_MISMATCH" for f in e.diagnostics["manifest_findings"])


def test_file_not_listed_in_any_manifest_blocks(cal):
    sh, m = _mans(cal)
    m = copy.deepcopy(m)
    gone = m[7]["completed"].pop()
    m[7]["assigned"].remove(gone)                      # the file exists but no job ran it
    e = _merge_code(sh, cal, manifests=m)
    assert e.code == "MANIFEST_MISMATCH" and str(tuple(gone)) in str(e)


def test_shard_assigned_to_two_jobs_blocks(cal):
    sh, m = _mans(cal)
    m = copy.deepcopy(m)
    m[1]["assigned"].append(m[2]["assigned"][0])
    m[1].update(status="error", error_shard=m[2]["assigned"][0], error="OSError", error_stage="run")
    e = _merge_code(sh, cal, manifests=m)
    assert e.code in ("JOB_INCOMPLETE", "DUPLICATE")
    assert any(f[0] == "DUPLICATE" for f in e.diagnostics["manifest_findings"])


def test_failed_manifest_without_failure_record_blocks(cal):
    sh, m = _mans(cal)
    m = copy.deepcopy(m)
    x = m[4]["completed"].pop(0)
    m[4]["assigned"] = m[4]["completed"] + [x]          # execution order: completed, then failed
    m[4].update(status="failed", failed={"shard": x, "r": x[2]})
    m[4]["not_run"] = []
    e = _merge_code(sh, cal, manifests=m)
    assert e.code == "JOB_INCOMPLETE"
    codes = [f[0] for f in e.diagnostics["manifest_findings"]]
    assert codes.count("MANIFEST_MISMATCH") == 2      # file not completed; failed without record


@pytest.mark.parametrize("mutate,code", [
    (lambda m: m.update(stat_modules_sha256="f" * 64), "PROVENANCE"),
    (lambda m: m.update(orchestrator_sha256="f" * 64), "PROVENANCE"),
    (lambda m: m.update(calibration_sha256="e" * 64), "PROVENANCE"),
    (lambda m: m.update(provenance=dict(PV0, run_id="777")), "PROVENANCE"),
    (lambda m: m.update(env={"numpy": "2.2.6"}), "PROVENANCE"),
    (lambda m: m.update(job=999), "MALFORMED"),
    (lambda m: m.update(shard_size=0), "MALFORMED"),
])
def test_foreign_or_malformed_manifest_blocks(cal, mutate, code):
    sh, m = _mans(cal)
    m = copy.deepcopy(m)
    mutate(m[6])
    assert _merge_code(sh, cal, manifests=m).code == code


def test_integrity_failure_diagnostics_include_manifest_findings(cal):
    sh = _shards_without(cal, 0, 0, 1000) + [fail_rec(cal)]
    m = auto_manifests(sh, cal)[:-1]                   # the failed job's manifest is missing
    e = _merge_code(sh, cal, manifests=m)
    assert e.code == "SAMPLE_INTEGRITY"
    assert any(f[0] == "MISSING_MANIFEST" for f in e.diagnostics["manifest_findings"])


def test_cli_merge_without_manifests_fails_closed(cal, tmp_path):
    mod, cp = _cli(), tmp_path / "cal.json"
    cp.write_text(json.dumps(cal))
    d = tmp_path / "in"
    d.mkdir()
    for x in all_shards(cal):
        (d / f"shard_s{x['s']:02d}_g{x['g']:02d}_r{x['r_from']}.json").write_text(json.dumps(x))
    out, diag = tmp_path / "merged.json", tmp_path / "d.json"
    assert mod.main(["s1-merge", "--cal", str(cp), "--in-dir", str(d), "--out", str(out),
                     "--diagnostics-out", str(diag)]) == 3
    assert not out.exists() and json.loads(diag.read_text())["code"] == "MISSING_MANIFEST"
    for i, man in enumerate(auto_manifests(all_shards(cal), cal)):
        (d / f"manifest_job{i:03d}.json").write_text(json.dumps(man))
    assert mod.main(["s1-merge", "--cal", str(cp), "--in-dir", str(d), "--out", str(out)]) == 0
    assert out.exists()


def test_shard_write_failure_leaves_error_manifest(monkeypatch, tmp_path):
    mod, cp = _cli(), tmp_path / "cal.json"
    cal = _small_k_cal()
    cp.write_text(json.dumps(cal))
    monkeypatch.setattr(mod.g2b, "run_shard",
                        lambda c, s, g, r0, r1: {"kind": g2b.SHARD_KIND, "s": s, "g": g})
    real_write, n = mod._write, {"shard": 0}

    def flaky_write(path, obj):
        if pathlib.Path(path).name.startswith("shard_"):
            n["shard"] += 1
            if n["shard"] == 2:
                raise OSError("disk full")
        return real_write(path, obj)
    monkeypatch.setattr(mod, "_write", flaky_write)
    out = tmp_path / "o"
    with pytest.raises(OSError):
        mod.main(["s1-run", "--cal", str(cp), "--job", "0", "--n-jobs", "2",
                  "--out-dir", str(out), "--confirm", "STAGE1"])
    man = json.loads((out / "manifest_job000.json").read_text())
    assert man["status"] == "error" and man["error"] == "OSError" and man["error_stage"] == "write"
    assert man["completed"] == man["assigned"][:1]               # only the shard that was written
    assert man["error_shard"] == man["assigned"][1]              # attempted, write failed
    assert man["not_run"] == man["assigned"][2:]                 # never attempted
    assert len(list(out.glob("shard_*.json"))) == 1     # the failed write left no file
    g2b.validate_manifest(man, cal)


def test_shard_run_failure_is_labelled_run(monkeypatch, tmp_path):
    mod, cp = _cli(), tmp_path / "cal.json"
    cp.write_text(json.dumps(_small_k_cal()))
    def boom(*a):
        raise RuntimeError("x")
    monkeypatch.setattr(mod.g2b, "run_shard", boom)
    with pytest.raises(RuntimeError):
        mod.main(["s1-run", "--cal", str(cp), "--job", "0", "--n-jobs", "2",
                  "--out-dir", str(tmp_path / "o"), "--confirm", "STAGE1"])
    man = json.loads((tmp_path / "o" / "manifest_job000.json").read_text())
    assert man["error_stage"] == "run" and man["error"] == "RuntimeError" and man["completed"] == []
    assert man["error_shard"] == man["assigned"][0] and man["not_run"] == man["assigned"][1:]
    assert not list((tmp_path / "o").glob("shard_*.json"))
    g2b.validate_manifest(man, _small_k_cal())


def test_two_manifests_claiming_the_same_job_index(cal):
    sh, m = _mans(cal)
    m = copy.deepcopy(m)
    m[3]["job"] = m[4]["job"]                          # distinct shards, same job index
    e = _merge_code(sh, cal, manifests=m)
    assert e.code == "DUPLICATE" and e.diagnostics["manifest_findings"][0][1] == "two manifests for one job"


# ---------------------------------------------------------------------------
# R3.5: hosts (runner image, CPU) may differ and are recorded; the generator environment
# including the event probe may not; two calibration runs are compared level by level

def test_mixed_hosts_calibration_merges_and_is_recorded():
    rs = cal_records()
    for i in (3, 100, 227):
        rs[i]["env"] = dict(ENV2)
    rs[100]["provenance"] = dict(PV0, run_attempt="2")            # a re-run job
    m, plain = _merge_cal(rs), _merge_cal(cal_records())
    assert m["host_mix"] == {"runner_images": 2, "cpu_types": 2, "float_results": 2}
    by_cpu = {h["cpu_model"]: h["cells"] for h in m["hosts"]}
    assert by_cpu == {ENV["cpu_model"]: 225, ENV2["cpu_model"]: 3}
    idx = next(i for i, h in enumerate(m["hosts"]) if h["cpu_model"] == ENV2["cpu_model"])
    assert [i for i, h in enumerate(m["cell_hosts"]) if h[0] == idx] == [3, 100, 227]
    assert m["cell_hosts"][100] == [idx, "2"] and m["cell_hosts"][99][1] == "1"
    # numerical content and K are unaffected; the run identity is not
    assert m["cells_sha256"] == plain["cells_sha256"] and m["K"] == plain["K"]
    assert m["calibration_sha256"] != plain["calibration_sha256"]
    assert plain["host_mix"] == {"runner_images": 1, "cpu_types": 1, "float_results": 1}


@pytest.mark.parametrize("key", ["cpu_model", "cpu_features", "probe_event", "probe_float"])
def test_env_needs_cpu_and_probe_fields(key):
    rs = cal_records()
    del rs[5]["env"][key]
    _expect(rs, "PROVENANCE")
    rs = cal_records()
    rs[5]["env"][key] = 7
    _expect(rs, "PROVENANCE")


def test_probe_fields_are_never_null():
    for key in ("probe_event", "probe_float"):
        rs = cal_records()
        rs[5]["env"][key] = None
        _expect(rs, "PROVENANCE")


def test_mixed_hosts_stage1_merges_with_job_counts(cal, shards):
    sh = copy.deepcopy(shards)
    sh[0]["env"] = dict(ENV2)
    mans = auto_manifests(sh, cal)
    for x in mans:
        x["env"] = dict(ENV)
    mans[0]["env"] = dict(ENV2)
    m = merge(sh, cal, manifests=mans)
    plain = merge(shards, cal)
    got = {h["cpu_model"]: (h["shards"], h["jobs"]) for h in m["hosts"]}
    assert got == {ENV2["cpu_model"]: (1, 1), ENV["cpu_model"]: (len(sh) - 1, len(mans) - 1)}
    assert m["cells_sha256"] == plain["cells_sha256"]
    rep = g2b.report(m, cal)
    assert rep["host_mix_stage1"]["cpu_types"] == 2 and rep["host_mix_calibration"]["cpu_types"] == 1
    assert rep["cpu_same_as_calibration"] is False


def test_event_probe_must_match_the_calibration(cal, shards):
    sh = copy.deepcopy(shards)
    for x in sh:
        x["env"]["probe_event"] = "9" * 64                          # uniform within stage 1
    assert _merge_code(sh, cal).code == "ENV_MISMATCH"


def test_manifest_from_a_different_generator_env_blocks(cal, shards):
    mans = auto_manifests(shards, cal)
    mans[2]["env"]["numpy"] = "2.5.3"
    assert _merge_code(shards, cal, manifests=mans).code == "ENV_MISMATCH"


def test_numeric_probe_levels(monkeypatch):
    """Last-digit changes alter only probe_float; a changed event alters probe_event."""
    g2b._numeric_probe.cache_clear()
    ev, fl = g2b._numeric_probe()
    assert len(ev) == len(fl) == 64
    g2b._numeric_probe.cache_clear()
    assert g2b._numeric_probe() == (ev, fl)
    real_p, real_e = sim.prices, sim.events

    def nudged(*a, **k):
        m = real_p(*a, **k)
        m.closes[0, 0, 5] = np.nextafter(m.closes[0, 0, 5], np.inf)
        return m
    monkeypatch.setattr(sim, "prices", nudged)
    g2b._numeric_probe.cache_clear()
    e2, f2 = g2b._numeric_probe()
    assert e2 == ev and f2 != fl
    monkeypatch.setattr(sim, "prices", real_p)

    real_l = np.linalg.lstsq                                       # solver differences count too
    monkeypatch.setattr(np.linalg, "lstsq", lambda *a, **k: (
        np.nextafter(real_l(*a, **k)[0], np.inf),))
    g2b._numeric_probe.cache_clear()
    e4, f4 = g2b._numeric_probe()
    assert e4 == ev and f4 != fl
    monkeypatch.setattr(np.linalg, "lstsq", real_l)

    def flipped(sm):
        out = list(real_e(sm))
        out[0] = out[0].copy()
        out[0][0] = ~out[0][0]
        return tuple(out)
    monkeypatch.setattr(sim, "events", flipped)
    g2b._numeric_probe.cache_clear()
    e3, f3 = g2b._numeric_probe()
    assert e3 != ev and f3 == fl
    monkeypatch.undo()
    g2b._numeric_probe.cache_clear()


def _cal_b(edit=None, excluded=()):
    rs = cal_records(excluded)
    for r in rs:
        r["env"] = dict(ENV2)
        r["provenance"] = dict(PV0, run_id="2002")
    if edit:
        edit(rs)
    return _merge_cal(rs)


def test_compare_identical_runs_on_different_hosts():
    out = g2b.compare_calibrations(_merge_cal(cal_records()), _cal_b())
    assert out["verdict"] == "IDENTICAL" and out["cells_on_a_different_cpu_type"] == 228
    assert out["cells_sha256"][0] == out["cells_sha256"][1]
    assert out["calibration_sha256"][0] != out["calibration_sha256"][1]
    assert len(out["nearest_to_tolerance_a"]) == 5


def test_compare_separates_values_path_classification_and_k():
    a = _merge_cal(cal_records())
    i = 1 * g2b.N_G + 7

    def last_digit(rs):
        rs[i]["params"]["mu_b"] = float(np.nextafter(rs[i]["params"]["mu_b"], 1))
    out = g2b.compare_calibrations(a, _cal_b(last_digit))
    assert out["verdict"] == "VALUES_DIFFER" and [v["cell"] for v in out["values_differ"]] == [[1, 7]]
    assert 0 < out["max_rel"] < 1e-15 and 0 < out["max_abs"] < 1e-15
    assert out["K_differs"] == {"only_a": [], "only_b": []}

    out = g2b.compare_calibrations(a, _cal_b(lambda rs: rs[i].update(newton_iters=3)))
    assert out["verdict"] == "PATH_DIFFERS" and out["path_differs"] == [[1, 7]]

    out = g2b.compare_calibrations(a, _cal_b(excluded=[(1, 7)]))
    assert out["verdict"] == "K_DIFFERS" and out["K_differs"] == {"only_a": [[1, 7]], "only_b": []}
    assert out["classification_differs"] == [{"cell": [1, 7], "a": "FEASIBLE", "b": "GRID_INFEASIBLE"}]


def test_compare_classification_difference_without_k_difference():
    def moment(rs):
        j = 1 * g2b.N_G + 7
        rs[j].update(classification="MOMENT_VIOLATION", residual_max=0.001)
        rs[j]["params"]["lam_s"] = 1e6
    out = g2b.compare_calibrations(_merge_cal(cal_records([(1, 7)])), _cal_b(moment))
    assert out["verdict"] == "CLASSIFICATION_DIFFERS" and not any(out["K_differs"].values())


def test_compare_rejects_other_code_or_generator():
    a = _merge_cal(cal_records())
    b = _cal_b()
    for key, val, code in (("orchestrator_sha256", "f" * 64, "PROVENANCE"),
                           ("env", dict(b["env"], numpy="2.5.3"), "ENV_MISMATCH")):
        x = {k: v for k, v in b.items() if k != "calibration_sha256"}
        x[key] = val
        x["calibration_sha256"] = g2b.sha256_of(x)
        with pytest.raises(g2b.MergeError) as e:
            g2b.compare_calibrations(a, x)
        assert e.value.code == code
    with pytest.raises(g2b.MergeError):
        g2b.compare_calibrations(a, dict(b, K_size=1))              # tampered


def test_cli_cal_compare_exit_codes(tmp_path):
    mod = _cli()
    f = {n: tmp_path / f"{n}.json" for n in ("a", "b", "c", "out")}
    f["a"].write_text(json.dumps(_merge_cal(cal_records())))
    f["b"].write_text(json.dumps(_cal_b()))
    f["c"].write_text(json.dumps(_cal_b(excluded=[(1, 7)])))
    assert mod.main(["cal-compare", "--a", str(f["a"]), "--b", str(f["b"]), "--out", str(f["out"])]) == 0
    with pytest.raises(SystemExit) as e:
        mod.main(["cal-compare", "--a", str(f["a"]), "--b", str(f["c"]), "--out", str(f["out"])])
    assert e.value.code == 4 and json.loads(f["out"].read_text())["verdict"] == "K_DIFFERS"


def test_runtime_summary_counts_jobs_by_host():
    rows = [{"s": 0, "g": g, "seconds": 1.0, "job": g // 2,
             "host": g2b.host_env(ENV2 if g < 2 else ENV)} for g in range(6)]
    out = g2b.runtime_summary(rows)["jobs_by_host"]
    assert {h["cpu_model"]: h["jobs"] for h in out} == {ENV2["cpu_model"]: 1, ENV["cpu_model"]: 2}


def test_cal_run_writes_job_and_host(monkeypatch, tmp_path):
    mod = _cli()
    monkeypatch.setattr(mod.g2b, "run_calibration_task",
                        lambda s, g: ({"env": dict(ENV)}, {"s": s, "g": g, "seconds": 0.0}))
    assert mod.main(["cal-run", "--job", "3", "--out-dir", str(tmp_path)]) == 0
    rt = json.loads(next(tmp_path.glob("rt_*.json")).read_text())
    assert rt["job"] == 3 and rt["host"] == g2b.host_env(ENV)


# ---------------------------------------------------------------------------
# Numerical rules v2 (N2/N5): a restart line search whose skipped candidates all validly
# violate the moment condition does not decide the class; everything else still does

RHO0 = sim.COMBOS[0][1]
LMAX = math.log(M.lam_max(RHO0) / 0.999)             # moment condition: log lambda < LMAX


def test_moment_status_separates_violated_from_undefined():
    st = lambda *a: M.moment_status(*a, RHO0)                               # noqa: E731
    assert st(0.0, 0.0, 0.0) == st(0.0, 0.0, LMAX - 1e-9) == M.MOMENT_OK
    assert st(0.0, 0.0, LMAX + 1e-9) == st(5.0, -5.0, 190.0) == M.MOMENT_VIOLATED
    assert st(0.0, 0.0, 800.0) == st(0.0, 0.0, 1e300) == M.MOMENT_VIOLATED  # exp overflows
    assert st(-27.0, 34.0, -213.0) == st(0.0, 0.0, -1e4) == M.MOMENT_OK     # mu is not in a_max
    for bad in (NAN, math.inf, -math.inf, None, "x"):
        for i in range(3):
            a = [0.0, 0.0, 190.0]
            a[i] = bad
            assert st(*a) == M.MOMENT_UNDEFINED
    # why moment_ok alone is not enough: it gives a definite answer for NaN
    assert sim.moment_ok(sim.EffectParams(0.0, 0.0, NAN), RHO0) is True


def test_moment_status_failed_evaluation_is_undefined(monkeypatch):
    for f in (lambda *a, **k: NAN, lambda *a, **k: math.inf, lambda *a, **k: 1 / 0):
        monkeypatch.setattr(sim, "moment_components", f)
        assert M.moment_status(0.0, 0.0, 190.0, RHO0) == M.MOMENT_UNDEFINED


def _restart_search(monkeypatch, step, bad=lambda p: True, good=None, log_space=undefined):
    """S7b/g0 with synthetic pilots: first Newton and restart both reach a line search with
    the given full step; `bad` candidates are non-finite, others do not improve."""
    monkeypatch.setattr(M, "chunk_count", lambda *a, **k: 1)
    monkeypatch.setattr(M, "grids", lambda t, rho: {"mu_b": (0.3,), "mu_s": (-0.3,),
                                                    "log_lam_s": (0.0,)})
    calls = []

    def pilot(g, v, n, p, size=100, kappa=sim.KAPPA, integrity=None):
        calls.append(p)
        near = (abs(p.mu_b) < 0.01 or abs(p.mu_b - 0.3) < 0.01) and abs(math.log(p.lam_s or 1)) < 0.1
        if not near and good is not None and good(p):
            return {q: 0.3 for q in C.QUESTIONS}
        x = NAN if not near and bad(p) else 0.25
        return {q: x for q in C.QUESTIONS}
    monkeypatch.setattr(M, "pilot_d", pilot)
    monkeypatch.setattr(M, "pilot_d_log", log_space)
    monkeypatch.setattr(M.np.linalg, "lstsq",
                        lambda a, b, rcond=None: (np.array(step, dtype=float), None, 3, None))
    return M.calibrate("S7b", 0), calls


def test_all_skipped_outside_moment_is_grid_infeasible(monkeypatch):
    c, _ = _restart_search(monkeypatch, [15.0, -15.0, 192.0])
    assert c.classification == "GRID_INFEASIBLE" and c.restarted
    assert c.numerical["restart_linesearch_outside_moment"] == 1
    assert c.numerical["restart_linesearch_nonfinite"] == 0
    assert len(c.skipped["restart"]) == 6 and {x[3] for x in c.skipped["restart"]} == {"violated"}
    assert c.skipped["restart"][0][:3] == [15.3, -15.3, 192.0]


def test_one_skipped_candidate_inside_moment_keeps_numerical_failure(monkeypatch):
    c, _ = _restart_search(monkeypatch, [15.0, -15.0, 60.0])         # 60/32 = 1.9 < LMAX = 3.13
    st = [x[3] for x in c.skipped["restart"]]
    assert "ok" in st and "violated" in st
    assert c.classification == M.NUMERICAL_FAILURE
    assert c.numerical["restart_linesearch_nonfinite"] == 1
    assert c.numerical["restart_linesearch_outside_moment"] == 0


def test_undefined_moment_status_keeps_numerical_failure(monkeypatch):
    monkeypatch.setattr(sim, "moment_components", lambda *a, **k: NAN)
    c, _ = _restart_search(monkeypatch, [15.0, -15.0, 192.0])
    assert {x[3] for x in c.skipped["restart"]} == {"undefined"}
    assert c.classification == M.NUMERICAL_FAILURE


def test_mixed_finite_and_outside_candidates(monkeypatch):
    c, _ = _restart_search(monkeypatch, [15.0, -15.0, 192.0], bad=lambda p: p.lam_s > 1e4)
    assert 0 < len(c.skipped["restart"]) < 6 and c.classification == "GRID_INFEASIBLE"


def test_unrelated_events_still_decide(monkeypatch):
    """A non-finite grid point is not excused by an outside-moment restart search."""
    _restart_search(monkeypatch, [15.0, -15.0, 192.0])
    inner = M.pilot_d
    monkeypatch.setattr(M, "grids", lambda t, rho: {"mu_b": (0.3,), "mu_s": (-0.3, -0.2),
                                                    "log_lam_s": (0.0,)})
    monkeypatch.setattr(M, "pilot_d", lambda g, v, n, p, *a, **k: {q: NAN for q in C.QUESTIONS}
                        if v == 1 and p.mu_s == -0.2 else inner(g, v, n, p, *a, **k))
    c = M.calibrate("S7b", 0)
    assert c.numerical["restart_linesearch_outside_moment"] == 1 and c.numerical["grid_nonfinite"] == 1
    assert c.classification == M.NUMERICAL_FAILURE


def test_exp_overflow_is_skipped_not_raised(monkeypatch):
    c, calls = _restart_search(monkeypatch, [1.0, -1.0, 40000.0])    # 40000/32 = 1250 > 709
    assert c.classification == "GRID_INFEASIBLE" and len(c.skipped["restart"]) == 6
    assert all(math.isfinite(p.lam_s) for p in calls)                # never simulated


def test_lambda_underflow_improvement_is_not_accepted(monkeypatch):
    c, _ = _restart_search(monkeypatch, [1.0, -1.0, -40000.0], good=lambda p: p.lam_s == 0.0)
    assert c.classification == M.NUMERICAL_FAILURE                   # moment condition holds at 0
    assert c.params.lam_s > 0 and c.numerical["restart_linesearch_nonfinite"] == 1


def _outside_rec(monkeypatch, step=(15.0, -15.0, 192.0)):
    """Merge-ready S7b/g0 record made by the real calibrate + record code."""
    with monkeypatch.context() as m:
        _restart_search(m, list(step))
        s7b = next(i for i, sc in enumerate(sim.SCENARIOS) if sc.sid == "S7b")
        rec, _rt = g2b.run_calibration_task(s7b, 0)
    rec.update(env=dict(ENV), provenance=dict(PV0))
    return s7b, rec


def _with(rec, s):
    rs = cal_records()
    rs[s * g2b.N_G] = copy.deepcopy(rec)
    return rs


def test_outside_moment_record_merges_and_is_listed(monkeypatch):
    s, rec = _outside_rec(monkeypatch)
    m = _merge_cal(_with(rec, s))
    assert m["outside_moment_cells"] == [[s, 0]] and [s, 0] not in m["K"]
    assert {"s": s, "g": 0, "classification": "GRID_INFEASIBLE"} in m["excluded"]
    assert m["numerical_rules"] == M.NUMERICAL_RULES
    assert m["cells"][s * g2b.N_G]["skipped"] == rec["skipped"]


def test_numerical_failure_record_still_stops_the_merge(monkeypatch):
    s, rec = _outside_rec(monkeypatch, (15.0, -15.0, 60.0))
    _expect(_with(rec, s), "NUMERICAL_FAILURE")


@pytest.mark.parametrize("edit,code", [
    (lambda r: r["skipped"]["restart"][0].__setitem__(2, 0.5), "CLASS_INCONSISTENT"),     # inside
    (lambda r: r["skipped"]["restart"][0].__setitem__(3, "ok"), "CLASS_INCONSISTENT"),
    (lambda r: r["skipped"]["restart"][0].__setitem__(0, None), "CLASS_INCONSISTENT"),    # undefined
    (lambda r: r["skipped"].update(restart=[]), "CLASS_INCONSISTENT"),
    (lambda r: r["numerical"].update(restart_linesearch_outside_moment=0), "CLASS_INCONSISTENT"),
    (lambda r: r["numerical"].update(restart_linesearch_outside_moment=0,
                                     restart_linesearch_nonfinite=1), "CLASS_INCONSISTENT"),
    # a deciding event erased from the counters: the candidates still show it
    (lambda r: (r["skipped"]["restart"].__setitem__(0, [0.3, -0.3, 0.5, "ok"]),
                r["numerical"].update(restart_linesearch_outside_moment=0)), "CLASS_INCONSISTENT"),
    (lambda r: r["skipped"]["restart"].append([0.0, 0.0, 99.0, "violated"]), "MALFORMED"),
    (lambda r: r["skipped"]["restart"][0].pop(), "MALFORMED"),
    (lambda r: r["skipped"].pop("newton"), "MALFORMED"),
    (lambda r: r.pop("skipped"), "MALFORMED"),
    (lambda r: r.update(numerical_rules="v1"), "PROVENANCE"),
])
def test_merge_recomputes_the_outside_moment_claim(monkeypatch, edit, code):
    s, rec = _outside_rec(monkeypatch)
    rec = copy.deepcopy(rec)
    edit(rec)
    _expect(_with(rec, s), code)


def test_compare_skipped_candidates_values_vs_path(monkeypatch):
    s, rec = _outside_rec(monkeypatch)
    a = _merge_cal(_with(rec, s))
    x = copy.deepcopy(rec)
    x["skipped"]["restart"][0][2] += 2.0 ** -10                      # 192 -> exact difference
    x["skipped"]["newton"][1][0] += 0.5                                # 7.5 -> 8.0, other phase
    out = g2b.compare_calibrations(a, _merge_cal(_with(x, s)))
    assert out["verdict"] == "VALUES_DIFFER" and out["skipped_coordinates_differ"] == [
        {"cell": [s, 0], "max_abs": 0.5, "max_rel": 0.0625, "null_mismatch": False}]
    assert out["skipped_max_abs"] == 0.5 and out["skipped_max_rel"] == 0.0625
    assert out["max_abs"] == out["max_rel"] == 0.0 and out["values_differ"] == []   # kept apart
    same = g2b.compare_calibrations(a, a)
    assert same["skipped_structure_differs"] == out["skipped_structure_differs"] == []
    assert same["verdict"] == "IDENTICAL" and same["skipped_max_abs"] == same["skipped_max_rel"] == 0.0
    y = copy.deepcopy(rec)
    y["skipped"]["restart"].pop()
    y["skipped"]["restart"][0][2] += 1.0                # not reported as a coordinate difference
    out = g2b.compare_calibrations(a, _merge_cal(_with(y, s)))
    assert out["verdict"] == "PATH_DIFFERS" and out["path_differs"] == [[s, 0]]
    v = ["violated"]
    assert out["skipped_structure_differs"] == [
        {"cell": [s, 0], "statuses": {"newton": [v * 6, v * 6], "restart": [v * 6, v * 5]},
         "candidate_count_mismatch": True}]
    assert out["skipped_coordinates_differ"] == [] and out["skipped_max_abs"] == 0.0
    assert out["values_differ"] == [] and out["max_abs"] == 0.0
    # the other way round, and in the other phase
    z = copy.deepcopy(rec)
    z["skipped"]["newton"].pop()
    out = g2b.compare_calibrations(_merge_cal(_with(z, s)), a)
    assert out["verdict"] == "PATH_DIFFERS"
    assert out["skipped_structure_differs"][0]["statuses"]["newton"] == [v * 5, v * 6]
    assert out["skipped_structure_differs"][0]["candidate_count_mismatch"] is True


def test_compare_reports_measured_cpu_diversity():
    a = _merge_cal(cal_records())
    same = g2b.compare_calibrations(a, _merge_cal(cal_records()))
    assert same["cross_cpu_evidence"] is False and same["cells_with_a_different_float_probe"] == 0
    rs = cal_records()
    for i in range(5):
        rs[i]["env"] = dict(ENV2)
    out = g2b.compare_calibrations(a, _merge_cal(rs))
    assert out["cross_cpu_evidence"] is True and out["cells_on_a_different_cpu_type"] == 5
    assert out["cells_with_a_different_float_probe"] == 5
    assert [[t["cells"] for t in ty] for ty in out["cpu_types"]] == [[228], [223, 5]]


def test_compare_skipped_coordinate_null_on_one_side(monkeypatch):
    """Both undefined (another coordinate is null), but one more null on one side only."""
    s, rec = _outside_rec(monkeypatch)
    x = copy.deepcopy(rec)
    x["numerical"].update(newton_linesearch_outside_moment=0, newton_linesearch_nonfinite=1)
    x["skipped"]["newton"][0] = [None, 1.0, 2.0, "undefined"]
    y = copy.deepcopy(x)
    y["skipped"]["newton"][0] = [None, None, 2.0, "undefined"]
    out = g2b.compare_calibrations(_merge_cal(_with(x, s)), _merge_cal(_with(y, s)))
    assert out["verdict"] == "VALUES_DIFFER"
    assert out["skipped_coordinates_differ"] == [
        {"cell": [s, 0], "max_abs": 0.0, "max_rel": 0.0, "null_mismatch": True}]


def test_compare_skipped_status_change_with_equal_counts(monkeypatch):
    s, rec = _outside_rec(monkeypatch)
    x = copy.deepcopy(rec)
    x["skipped"]["newton"][0] = [0.0, 0.0, 0.5, "ok"]
    x["numerical"].update(newton_linesearch_outside_moment=0, newton_linesearch_nonfinite=1)
    out = g2b.compare_calibrations(_merge_cal(_with(rec, s)), _merge_cal(_with(x, s)))
    assert out["verdict"] == "PATH_DIFFERS"
    d, = out["skipped_structure_differs"]
    assert d["candidate_count_mismatch"] is False
    assert d["statuses"]["newton"][1] == ["ok"] + ["violated"] * 5


@pytest.mark.parametrize("bad", [NAN, math.inf, -math.inf])
def test_nonfinite_skipped_coordinate_is_null_or_rejected(monkeypatch, bad):
    """Each stage: the record stores null; the merge rejects a raw value; a merged file that
    holds one cannot be compared, whatever its checksum field says."""
    s, rec = _outside_rec(monkeypatch)
    monkeypatch.setattr(M, "calibrate", lambda sid, g, **k: M.Calib(
        sid, g, sim.EffectParams(0.3, -0.3, 1.0), 0.05, {}, M.NUMERICAL_FAILURE, 3, True, (1, 1),
        {}, {}, {"newton": [], "restart": [[bad, 1.0, bad, "undefined"]]}))
    out, _rt = g2b.run_calibration_task(s, 0)
    assert out["skipped"]["restart"] == [[None, 1.0, None, "undefined"]]
    raw = copy.deepcopy(rec)
    raw["skipped"]["restart"][0][0] = bad
    _expect(_with(raw, s), "MALFORMED")
    m = _merge_cal(_with(rec, s))
    forged = json.loads(json.dumps(m))
    forged["cells"][s * g2b.N_G]["skipped"]["restart"][0][0] = bad
    forged = json.loads(json.dumps(forged))                     # NaN / Infinity literals survive JSON
    with pytest.raises(ValueError):
        g2b.compare_calibrations(m, forged)


# ---------------------------------------------------------------------------
# Numerical rules v3 (N2): in the restart, a skipped candidate that satisfies the moment
# condition is compared with the current point on the same draws, from log returns

def _draws(g, k=1, c=0):
    rng, buy, sell, t_len, rho, n_lv = M._chunk(g, 0, c, k)
    return sim.draw_shocks(rng, k, sim.PRE + n_lv), buy, sell, t_len, rho


def _decimal_events(shocks, buy, sell, t_len, rho, params):
    """Independent reference: §2.3-§3.1 written out with 60-digit prices, sample by sample."""
    import decimal as D
    g, h = sim.log_steps(shocks, buy, sell, rho, params)
    mkt, sm = M.price_samples(shocks, buy, sell, t_len, rho, sim.NULL_PARAMS)   # sample list, SPY
    paths, rows = {}, []
    with D.localcontext(D.Context(prec=60, Emax=10 ** 8, Emin=-10 ** 8)):
        half, hold = D.Decimal("0.005"), C.HOLD_DAYS
        for d, i, s in zip(sm.dataset.tolist(), sm.stock.tolist(), sm.session.tolist()):
            if (d, i) not in paths:
                c, os, cs = D.Decimal(1), [], []
                for a, b in zip(g[d, i].tolist(), h[d, i].tolist()):
                    os.append(c * D.Decimal(a).exp())
                    c = os[-1] * D.Decimal(b).exp()
                    cs.append(c)
                paths[d, i] = (os, cs)
            os, cs = paths[d, i]
            e = s + 1 + sim.PRE
            top, mdd, win = os[e], D.Decimal(0), cs[e:e + hold]
            for v in win:
                top = max(top, v)
                mdd = max(mdd, 1 - v / top)
            x = win[-1] / os[e] - D.Decimal(float(mkt.spy_close[d, e + hold - 1])) \
                / D.Decimal(float(mkt.spy_open[d, e]))
            q = [cs[j] / cs[j - 1] - 1 for j in range(e - C.VOL_WINDOW, e)]    # 252 returns to S
            mean = sum(q) / len(q)
            sig = (sum((z - mean) ** 2 for z in q) / (len(q) - 1) * 252).sqrt()
            ok = D.Decimal("0.05") <= sig <= 3
            rows.append((x > half, x < -half, ok and mdd >= sig * (D.Decimal(hold) / 252).sqrt(), ok))
    return [np.array(c) for c in zip(*rows)]


RUN_A = {"S5a": (6.123147123153251, -0.010714720209363945, math.exp(1.1765517473304328)),
         "S5b": (4.853241485823218, -0.268629855963545, math.exp(-24.8475332291695)),
         "S7b": (-17.126345634417852, 17.0062724843031, math.exp(-334.77408457975025))}


@pytest.mark.parametrize("p", [
    (0.004, -0.003, 1.5), *RUN_A.values(),              # an ordinary point; skipped in run A
    (60.0, -60.0, 1.0), (-900.0, 900.0, 0.5)])          # both caps in use
def test_log_samples_equal_a_high_precision_reference(p):
    a = _draws(0)
    _m, sm = M.log_samples(*a, sim.EffectParams(*p))
    assert all(np.isfinite(x).all() for x in (sm.excess, sm.mdd, sm.sigma)) and len(sm.level) > 300
    for got, want in zip(sim.events(sm), _decimal_events(*a, sim.EffectParams(*p))):
        assert np.array_equal(got, want)


@pytest.mark.parametrize("g", [0, 7, 10])
def test_log_samples_equal_price_samples_where_prices_are_finite(g):
    a = _draws(g, 4)
    for p in ((0.0, 0.0, 1.0), (0.3, -0.3, 1.4), (-0.3, 0.3, 20.0), (3.6, -0.009, 3.3)):
        q = sim.EffectParams(*p)
        mk, x = M.price_samples(*a, q)
        _m, y = M.log_samples(*a, q)
        assert not any(M.integrity_counts(mk, x)[0].values())
        assert all(np.array_equal(u, v) for u, v in zip(sim.events(x), sim.events(y)))
        assert all(np.array_equal(getattr(x, f), getattr(y, f))
                   for f in ("dataset", "stock", "direction", "session", "entry", "level", "other_level"))
        assert M.pilot_d(g, 0, 2, q, size=4) == M.pilot_d_log(g, 0, 2, q, size=4)


@pytest.mark.filterwarnings("ignore::RuntimeWarning")
def test_run_a_candidate_overflows_as_price_but_not_as_log_return():
    q, found = sim.EffectParams(*RUN_A["S7b"]), {}
    assert all(math.isnan(v) for v in M.pilot_d(2, 0, 1, q, size=10, integrity=found).values())
    assert found["price_nonfinite"] + found["price_nonpositive"] > 0
    d = M.pilot_d_log(2, 0, 1, q, size=10)
    assert all(math.isfinite(v) for v in d.values()) and max(abs(d[k] - 0.3) for k in d) > 0.4


def test_log_space_sigma_cap_needs_a_window_reaching_before_the_effect():
    sh, buy, sell, _t, rho = _draws(0)
    with pytest.raises(ValueError):
        M.log_samples(sh, buy, sell, C.VOL_WINDOW + 2, rho, sim.NULL_PARAMS)


def test_empty_group_is_a_nonfinite_evaluation_not_a_crash(monkeypatch):
    real = sim.events
    monkeypatch.setattr(sim, "events", lambda sm: (*real(sm)[:3], np.zeros(len(sm.level), bool)))
    assert all(math.isnan(v) for v in M.pilot_d(7, 0, 1, sim.NULL_PARAMS, size=3).values())


def _logged(value, calls=None):
    """pilot_d_log with the same d_k = value for every question (target 0.3, current 0.25)."""
    def f(g, v, n, p, size=100, kappa=sim.KAPPA):
        if calls is not None:
            calls.append(p)
        return {q: value for q in C.QUESTIONS}
    return f


INSIDE = [15.0, -15.0, 60.0]       # the full step violates the moment condition, 60/32 = 1.9 does not


def test_candidates_shown_not_better_do_not_decide(monkeypatch):
    calls = []
    c, plain = _restart_search(monkeypatch, INSIDE, log_space=_logged(0.0, calls))
    assert c.classification == "GRID_INFEASIBLE" and c.restarted
    assert {k for k, v in c.numerical.items() if v} == {"newton_linesearch_nonfinite",
                                                       "restart_linesearch_not_better"}
    rows = c.skipped["restart"]
    assert len(rows) == 6 and {x[3] for x in rows} == {"violated", "not_better"}
    assert all(x[4:] == ([0.3] if x[3] == "not_better" else []) for x in rows)
    # evaluated: exactly the candidates inside the moment condition, in the restart only
    assert len(calls) == sum(x[3] == "not_better" for x in rows) >= 1
    assert all(sim.moment_ok(p, RHO0) and abs(p.mu_b - 0.3) > 0.01 for p in calls)
    assert {x[3] for x in c.skipped["newton"]} == {"violated", "ok"}
    # the path of the calibration does not depend on the comparison
    d, seen = _restart_search(monkeypatch, INSIDE, log_space=undefined)
    assert seen == plain and d.params == c.params and d.residual_max == c.residual_max
    assert d.classification == M.NUMERICAL_FAILURE


def test_better_candidate_is_never_taken_and_still_stops(monkeypatch):
    c, _ = _restart_search(monkeypatch, INSIDE, log_space=_logged(0.3))        # hits the target
    assert c.classification == M.NUMERICAL_FAILURE
    assert c.params == sim.EffectParams(0.3, -0.3, 1.0) and c.residual_max == pytest.approx(0.05)
    assert c.numerical["restart_linesearch_nonfinite"] == 1
    assert c.numerical["restart_linesearch_not_better"] == 0
    assert [x[4] for x in c.skipped["restart"] if x[3] == "better"] and all(
        x[4] == 0.0 for x in c.skipped["restart"] if x[3] == "better")


@pytest.mark.parametrize("value,label", [(0.25, "not_better"), (0.3 + (0.3 - 0.25), "not_better"),
                                         (0.2500001, "better")])
def test_comparison_is_the_registered_strict_improvement(monkeypatch, value, label):
    """Current residual is 0.3 - 0.25; the search accepts only a strictly smaller one."""
    c, _ = _restart_search(monkeypatch, INSIDE, log_space=_logged(value))
    assert {x[3] for x in c.skipped["restart"]} == {"violated", label}


@pytest.mark.parametrize("bad", [NAN, math.inf])
def test_no_value_from_log_returns_keeps_numerical_failure(monkeypatch, bad):
    c, _ = _restart_search(monkeypatch, INSIDE, log_space=_logged(bad))
    assert c.classification == M.NUMERICAL_FAILURE
    assert {x[3] for x in c.skipped["restart"]} == {"violated", "ok"}
    assert all(len(x) == 4 for x in c.skipped["restart"])


def test_violated_or_undefined_candidates_are_not_compared(monkeypatch):
    calls = []
    with monkeypatch.context() as m:
        c, _ = _restart_search(m, [15.0, -15.0, 192.0], log_space=_logged(0.0, calls))
        assert c.numerical["restart_linesearch_outside_moment"] == 1 and calls == []
    monkeypatch.setattr(sim, "moment_components", lambda *a, **k: NAN)
    c, _ = _restart_search(monkeypatch, [15.0, -15.0, 192.0], log_space=_logged(0.0, calls))
    assert c.classification == M.NUMERICAL_FAILURE and calls == []


def test_other_events_still_decide_next_to_not_better(monkeypatch):
    _restart_search(monkeypatch, INSIDE, log_space=_logged(0.0))
    inner = M.pilot_d
    monkeypatch.setattr(M, "grids", lambda t, rho: {"mu_b": (0.3,), "mu_s": (-0.3, -0.2),
                                                    "log_lam_s": (0.0,)})
    monkeypatch.setattr(M, "pilot_d", lambda g, v, n, p, *a, **k: {q: NAN for q in C.QUESTIONS}
                        if v == 1 and p.mu_s == -0.2 else inner(g, v, n, p, *a, **k))
    c = M.calibrate("S7b", 0)
    assert c.numerical["restart_linesearch_not_better"] == 1 and c.numerical["grid_nonfinite"] == 1
    assert c.classification == M.NUMERICAL_FAILURE


def test_linesearch_event_names():
    f = M.linesearch_event
    assert f(["violated"] * 2) == "linesearch_outside_moment"
    assert f(["violated", "not_better"]) == f(["not_better"]) == "linesearch_not_better"
    for s in ("ok", "undefined", "better"):
        assert f([s]) == f(["violated", s]) == f(["not_better", s]) == "linesearch_nonfinite"


def _not_better_rec(monkeypatch, value=0.0):
    with monkeypatch.context() as m:
        _restart_search(m, INSIDE, log_space=_logged(value))
        s7b = next(i for i, sc in enumerate(sim.SCENARIOS) if sc.sid == "S7b")
        rec, _rt = g2b.run_calibration_task(s7b, 0)
    rec.update(env=dict(ENV), provenance=dict(PV0))
    return s7b, rec


def test_not_better_record_merges_and_is_listed(monkeypatch, no_reverify):
    s, rec = _not_better_rec(monkeypatch)
    m = _merge_cal(_with(rec, s))
    assert m["not_better_cells"] == [[s, 0]] and m["outside_moment_cells"] == []
    assert [s, 0] not in m["K"] and m["cells"][s * g2b.N_G]["skipped"] == rec["skipped"]
    s, rec = _not_better_rec(monkeypatch, 0.3)                    # a better candidate
    _expect(_with(rec, s), "NUMERICAL_FAILURE")


@pytest.fixture
def no_reverify(monkeypatch):
    """The records below come from synthetic pilots, so there is nothing to simulate again."""
    monkeypatch.setattr(g2b, "reverify_not_better", lambda *a: None)


def _nb(r):
    return next(c for c in r["skipped"]["restart"] if c[3] == "not_better")


@pytest.mark.parametrize("edit,code", [
    (lambda r: _nb(r).__setitem__(4, 0.01), "CLASS_INCONSISTENT"),           # below the current one
    (lambda r: _nb(r).__setitem__(3, "better"), "CLASS_INCONSISTENT"),
    (lambda r: r.update(residual_max=0.31), "CLASS_INCONSISTENT"),
    (lambda r: r.update(residual_max=None), "CLASS_INCONSISTENT"),
    (lambda r: _nb(r).__setitem__(2, 192.0), "CLASS_INCONSISTENT"),          # violates the moment
    (lambda r: _nb(r).__setitem__(0, None), "CLASS_INCONSISTENT"),
    # a consistent claim, but in the first Newton, where no comparison is made
    (lambda r: (r["skipped"]["newton"].__setitem__(5, list(_nb(r))),
                r["numerical"].update(newton_linesearch_nonfinite=0, newton_linesearch_not_better=1)),
     "CLASS_INCONSISTENT"),
    (lambda r: r["numerical"].update(restart_linesearch_not_better=0), "CLASS_INCONSISTENT"),
    (lambda r: r["numerical"].update(restart_linesearch_not_better=0,
                                     restart_linesearch_outside_moment=1), "CLASS_INCONSISTENT"),
    (lambda r: _nb(r).pop(), "MALFORMED"),
    (lambda r: _nb(r).append(0.3), "MALFORMED"),
    (lambda r: _nb(r).__setitem__(4, None), "MALFORMED"),
    (lambda r: _nb(r).__setitem__(4, 1), "MALFORMED"),
    (lambda r: _nb(r).__setitem__(4, NAN), "MALFORMED"),
    (lambda r: r["skipped"]["restart"][0].append(0.3), "MALFORMED"),         # a violated row
    (lambda r: r.update(numerical_rules="gateb-numerical-rules-N1-N5-v2"), "PROVENANCE"),
])
def test_merge_recomputes_the_not_better_claim(monkeypatch, no_reverify, edit, code):
    s, rec = _not_better_rec(monkeypatch)
    rec = copy.deepcopy(rec)
    edit(rec)
    _expect(_with(rec, s), code)


def test_compare_not_better_residual_is_a_value_and_label_is_path(monkeypatch, no_reverify):
    s, rec = _not_better_rec(monkeypatch)
    a = _merge_cal(_with(rec, s))
    x = copy.deepcopy(rec)
    _nb(x)[4] += 0.25
    out = g2b.compare_calibrations(a, _merge_cal(_with(x, s)))
    assert out["verdict"] == "VALUES_DIFFER" and out["skipped_max_abs"] == pytest.approx(0.25)
    s, y = _outside_rec(monkeypatch)
    out = g2b.compare_calibrations(a, _merge_cal(_with(y, s)))
    assert out["verdict"] == "PATH_DIFFERS" and out["path_differs"] == [[s, 0]]


# --- R3.7r2: caps, bound before the effect, and re-simulation at the merge ----

Z_MAX = sim.LAPLACE_SCALE * 53 * math.log(2)          # smallest log argument is 2^-53, see below


def test_day_cap_proof_constants():
    z = Z_MAX
    day = 2 * max(sim.STOCK_VOLS) / math.sqrt(252) * z            # sqrt(a) + sqrt(1-a) <= sqrt(2), twice
    assert day < M.PRE_EFFECT_MAX
    need = math.expm1(M.PRE_EFFECT_MAX) + float(C.VOL_MAX) / math.sqrt(252 / 502)
    assert math.log1p(need) < 2.66 < M.LOG_DAY_CAP
    assert max(t for t, _r, _d in sim.COMBOS) - 2 < C.VOL_WINDOW <= sim.PRE
    spy = 20 * math.sqrt(2) * sim.SPY_VOL / math.sqrt(252) * z
    assert spy + 1 < M.LOG_HOLD_CAP < math.log(np.finfo(float).max)


def test_laplace_draw_is_the_formula_the_bound_uses():
    a, b = (np.random.Generator(M.BIT_GENERATOR(3)) for _ in range(2))
    u, k = b.random(200_000), sim.LAPLACE_SCALE
    f = np.where(u >= 0.5, -k * np.log(2.0 - u - u), k * np.log(u + u))
    assert u.min() > 0
    assert np.allclose(a.laplace(0.0, k, 200_000), f, rtol=0, atol=1e-14)
    assert np.array_equal(u * 2.0 ** 53, np.floor(u * 2.0 ** 53))


def _rng_from(first):
    """The registered bit generator, set so that its next 64-bit output is `first`
    (below 2^58, or 2^64 - 1): PCG64 steps its state, then returns high xor low, rotated."""
    b = M.BIT_GENERATOR(1)
    s, w = b.state, 1 << 128
    s["state"]["state"] = (first - s["state"]["inc"]) * pow(0x2360ED051FC65DA44385DF649FCCF645, -1, w) % w
    b.state = s
    return np.random.Generator(b)


@pytest.mark.parametrize("raw,u,z", [
    (1 << 11, 2.0 ** -53, -sim.LAPLACE_SCALE * 52 * math.log(2)),       # U + U = 2^-52
    (2 ** 64 - 1, 1 - 2.0 ** -53, Z_MAX)])                              # 2.0 - U - U = 2^-53
def test_extreme_uniforms_give_the_extreme_laplace_draws(raw, u, z):
    assert _rng_from(raw).random() == u
    assert _rng_from(raw).laplace(0.0, sim.LAPLACE_SCALE) == pytest.approx(z, rel=1e-15)


def test_zero_uniform_is_drawn_again():
    assert _rng_from(0).random() == 0.0
    skipped = _rng_from(0)
    skipped.random()
    want = skipped.laplace(0.0, sim.LAPLACE_SCALE, 1000)
    assert np.array_equal(_rng_from(0).laplace(0.0, sim.LAPLACE_SCALE, 1000), want)
    assert np.abs(want).max() <= Z_MAX


def test_largest_draws_together_stay_below_the_pre_effect_bound():
    """All four draws of every session at their extreme, through the real return formula."""
    sh, buy, sell, _t, _r = _draws(0)
    sh = sim.Shocks(*(np.full_like(x, Z_MAX) for x in (sh.fg, sh.fh, sh.eg, sh.eh)))
    def peak(rho, kappa):
        return np.max(np.add(*sim.log_steps(sh, buy, sell, rho, sim.NULL_PARAMS, kappa)))
    assert max(peak(r, sim.KAPPA) for r in {r for _t, r, _d in sim.COMBOS}) < 2.24
    assert 2.29 < peak(0.5, 0.5) < M.PRE_EFFECT_MAX                 # the worst rho and kappa


def _sigma_exact(q):
    from fractions import Fraction as F
    q = [F(float(x)) for x in q]
    m = sum(q) / len(q)
    return sum((x - m) ** 2 for x in q) / (len(q) - 1) * 252      # sigma^2


@pytest.mark.parametrize("effect_days", [1, 2, 126, 247, 248])
@pytest.mark.parametrize("day", [2.66, np.nextafter(50.0, 0), 50.0, np.nextafter(50.0, 99), 350.0])
def test_sigma_bound_worst_case_and_rounding(effect_days, day):
    """Worst window: the other returns sit at the bound. Float sigma vs exact rationals."""
    q = np.full(sim.PRE + 20, math.expm1(M.PRE_EFFECT_MAX))
    q[C.VOL_WINDOW - effect_days:C.VOL_WINDOW] = math.expm1(min(day, M.LOG_DAY_CAP))
    z = np.zeros(1, dtype=int)
    got = float(sim.sigma_of_returns(q[None, None], z + C.VOL_WINDOW - sim.PRE, z, z)[0])
    exact = _sigma_exact(q[:C.VOL_WINDOW])
    assert exact > 9 and got > 3
    assert abs(got * got / float(exact) - 1) < 1e-9


def test_events_do_not_depend_on_the_caps(monkeypatch):
    a = _draws(0, 2)
    for p in [*RUN_A.values(), (2.5, 2.5, 1.0), (2.62, -2.62, 20.0), (35.0, 35.0, 1.0), (50.0, -50.0, 1.0)]:
        out = []
        for day, hold in ((2.66, 8.0), (50.0, 700.0), (350.0, 709.0)):
            monkeypatch.setattr(M, "LOG_DAY_CAP", day)
            monkeypatch.setattr(M, "LOG_HOLD_CAP", hold)
            out.append(sim.events(M.log_samples(*a, sim.EffectParams(*p))[1]))
        assert all(np.array_equal(x, y) for o in out[1:] for x, y in zip(out[0], o))


@pytest.mark.parametrize("bad", [2.3001, NAN])
def test_pre_effect_bound_is_enforced(monkeypatch, bad):
    real = sim.log_steps
    def f(*a, **k):
        g, h = real(*a, **k)
        h[0, 0, sim.PRE], g[0, 0, sim.PRE] = bad, 0.0
        return g, h
    a = _draws(0)
    monkeypatch.setattr(sim, "log_steps", f)
    with pytest.raises(S.InvariantViolation):
        M.log_samples(*a, sim.NULL_PARAMS)


def _reverify_case(monkeypatch):
    """A consistent S7b/g0 record whose residuals the (small) pilots really return."""
    monkeypatch.setattr(M, "chunk_count", lambda *a, **k: 1)
    monkeypatch.setattr(M, "pilot_d", lambda g, v, n, p, *a, **k: {q: 0.25 for q in C.QUESTIONS})
    monkeypatch.setattr(M, "pilot_d_log", lambda g, v, n, p, *a, **k: {q: 0.01 * p.mu_b for q in C.QUESTIONS})
    s = 14
    r = cal_record(s, 0, "GRID_INFEASIBLE")
    r.update(params={"mu_b": 0.3, "mu_s": -0.3, "lam_s": 1.0}, residual_max=abs(0.25 - 0.3), chunks=[1, 1])
    r["skipped"]["restart"] = [[6.0, 1.0, 0.5, "not_better", abs(0.01 * 6.0 - 0.3)]]
    r["numerical"]["restart_linesearch_not_better"] = 1
    return s, r


def test_merge_simulates_not_better_again(monkeypatch):
    s, r = _reverify_case(monkeypatch)
    assert _merge_cal(_with(r, s))["not_better_cells"] == [[s, 0]]


@pytest.mark.parametrize("edit", [
    lambda r: r["skipped"]["restart"][0].__setitem__(4, 0.9),           # consistent label, false value
    lambda r: r["skipped"]["restart"][0].__setitem__(4, float(np.nextafter(r["skipped"]["restart"][0][4], 1))),
    lambda r: r["skipped"]["restart"][0].__setitem__(0, 29.0),          # really better: 0.29 vs 0.3
    lambda r: r.update(residual_max=0.02),                               # false current residual
    lambda r: r.update(chunks=[2, 1]),
])
def test_consistent_forgery_is_caught_by_the_simulation(monkeypatch, edit):
    s, r = _reverify_case(monkeypatch)
    edit(r)
    _expect(_with(r, s), "NOT_BETTER_REVERIFY")
