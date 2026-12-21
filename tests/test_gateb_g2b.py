"""Gate B G2b orchestration (pre-registration v6.9 final §5.0, §5.2, §6.4, §6.7, §7.2, §7.5).

Merge, selection and report logic is tested on fabricated records (no simulation and
no area-2 random numbers). One end-to-end test runs a real shard on the G2a tuples
(area 4, v 0, s 0, g 7) with a small inner bootstrap.
"""
import copy
import math
import json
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
       "runner_image_os": "ubuntu24", "runner_image_version": "20261214.1"}
NUM0 = {k: 0 for k in g2b.NUMERICAL_KEYS}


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


def merge(shards, cal, **kw):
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
    rs = cal_records()
    for r in rs:
        r["env"] = dict(env)
    return _merge_cal(rs)


def test_real_shard_validates_and_reproduces(monkeypatch):
    cal = _cal_with_env(g2b._env())                    # calibration recorded in this environment
    real = g2b.run_shard(cal, 0, 7, 0, 100, area=4, v=0, b_inner=99)
    others = [fake_shard(cal, s, g, 0, 100, area=4) for s, g in map(tuple, cal["K"])
              if (s, g) != (0, 7)]
    for o in others:
        o["env"] = dict(real["env"])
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
    def pilot(g, v, n, p, size=100, kappa=sim.KAPPA):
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
    rs[100]["env"]["runner_image_version"] = "20261221.2"
    _expect(rs, "ENV_MISMATCH")
    rs = cal_records()
    rs[100]["env"]["numpy"] = "2.5.3"
    _expect(rs, "ENV_MISMATCH")
    rs = cal_records()
    del rs[100]["env"]["runner_image_os"]
    _expect(rs, "PROVENANCE")
    rs = cal_records()
    rs[100]["kappa"] = 0.15
    _expect(rs, "PROVENANCE")


def test_calibration_env_is_kept_in_merged_file(cal):
    assert cal["env"] == ENV and cal["kappa"] == sim.KAPPA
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
    sh[3]["env"]["runner_image_version"] = "other"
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
    monkeypatch.setattr(M, "pilot_d", lambda g, v, n, p, size=100, kappa=sim.KAPPA: fn(v, p))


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
    assert len(g2b.NUMERICAL_KEYS) == 11
    assert set(g2b.FALLBACK_NUMERICAL) == {"grid_nonfinite"} | {
        f"restart_{ev}" for ev in M.NEWTON_EVENTS}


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
    assert m["env"]["runner_image_version"] != m["env_calibration"]["runner_image_version"]
    rep = g2b.report(m, cal)
    assert rep["runner_image_same_as_calibration"] is False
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
    return cal, g2b.merge_stage1(sh, cal, expected_stat_sha=stat, expected_orch_sha=orch)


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
