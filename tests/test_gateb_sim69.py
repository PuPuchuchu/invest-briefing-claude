"""Gate B v6.9 simulation layer (pre-registration v6.9 final). Needs numpy; skipped without it."""
import os

import pytest

np = pytest.importorskip("numpy")

from src.gateb import constants as C      # noqa: E402
from src.gateb import sim                 # noqa: E402
from src.gateb import sim69 as M          # noqa: E402
from src.gateb import stats as S          # noqa: E402
from src.gateb import v69 as V            # noqa: E402

PKG = os.path.dirname(V.__file__)


# ---------------------------------------------------------------- §5.0 index

def test_index_tables():
    ids = [sc.sid for sc in sim.ALL_SCENARIOS]
    assert ids == ["S0", "S1a", "S1b", "S2a", "S2b", "S3a", "S3b", "S4a", "S4b", "S5a", "S5b",
                   "S6a", "S6b", "S7a", "S7b", "S8", "R1", "R2", "R3", "R1x", "R3x", "R23x"]
    assert sim.COMBOS[7] == (160, 0.6, 20) and sim.REPRESENTATIVE_COMBO == 7
    assert [sim.COMBOS[g] for g in (0, 4, 11)] == [(100, 0.3, 5), (160, 0.3, 5), (250, 0.6, 20)]


def test_k_and_subsets():
    k = M.k_cells([])
    assert len(k) == 228
    cov = M.subsets_covered(k)
    assert len(cov) == 7 and all(v >= 12 for v in cov.values())
    k2 = M.k_cells([(s, g) for s in (3, 4) for g in range(12)])           # drop all S2 cells
    assert M.subsets_covered(k2)[frozenset({"B1", "B3"})] == 0
    with pytest.raises(ValueError):
        M.k_cells([(19, 0)])


# ---------------------------------------------------------------- §5.2 tuples

def test_tuples_streams_and_ranges():
    a = M.data_rng(2, 0, 0, 7, 1000).random(4)
    b = M.data_rng(2, 0, 0, 7, 1000).random(4)
    assert np.array_equal(a, b)
    assert not np.array_equal(a, M.data_rng(3, 0, 0, 7, 1000).random(4))
    s_boot = M.boot_seed(2, 0, 0, 7, 1000)
    s_data_word = int(M.seed_sequence(2, 0, 0, 7, 1000, 0).generate_state(1, np.uint64)[0])
    assert s_boot != s_data_word                                         # separate spawn_keys
    for area in M.RETIRED_AREAS:
        with pytest.raises(ValueError):
            M.seed_sequence(area, 0, 0, 0, 0, 0)
    with pytest.raises(ValueError):
        M.check_r_range(2, 999)
    with pytest.raises(ValueError):
        M.check_r_range(3, 10_000)
    seeds = [M.boot_seed(2, 0, s, g, r) for s in range(3) for g in range(3) for r in range(1000, 1010)]
    assert M.duplicate_count(seeds) == 0


# ---------------------------------------------------------------- C statistics numpy == pure Python

def test_c_boot_numpy_equals_python():
    ds = M.make_dataset(sim.SCENARIOS[0], 7, 1000, sim.NULL_PARAMS, area=2)
    reps = list(range(0, 60, 3))
    a = V.c_boot_python(ds.days, C.QUESTIONS, 99, 20, reps)
    b = M.c_boot_np(ds.days, C.QUESTIONS, 99, 20, reps)
    for q in C.QUESTIONS:
        assert a[q][2] == b[q][2]
        assert np.allclose(a[q][0], b[q][0], rtol=0, atol=1e-15)
        assert np.allclose(a[q][1], b[q][1], rtol=1e-12)


@pytest.mark.parametrize("proc", V.PROCEDURES_V69)
def test_evaluate_numpy_path_equals_python_path(proc):
    ds = M.make_dataset(sim.ALL_SCENARIOS[sim.scenario_index("S1a")], 7, 1001,
                        sim.EffectParams(0.003, 0, 1), area=2)
    kw = dict(procedure=proc, seed=123, replicates=99)
    a = V.evaluate_v69(ds.days, ds.testable_pre, **kw)
    b = V.evaluate_v69(ds.days, ds.testable_pre, draw_fn=sim.fast_draw, c_boot_fn=M.c_boot_np, **kw)
    assert a["status"] == b["status"] and a["zero_spread"] == b["zero_spread"]
    for q in C.QUESTIONS:
        ra, rb = a["results"][q], b["results"][q]
        assert (ra["rejected"], ra["decision"]) == (rb["rejected"], rb["decision"])
        if ra["stat"] is not None:
            assert ra["stat"] == pytest.approx(rb["stat"], rel=1e-12)


# ---------------------------------------------------------------- cells, selection, preflight

def test_run_cell_shards_and_branch_tally():
    whole, used, seeds = M.run_cell(0, 0, sim.NULL_PARAMS, range(1000, 1006), area=2, b_inner=49)
    parts = [M.run_cell(0, 0, sim.NULL_PARAMS, rr, area=2, b_inner=49)[0]
             for rr in (range(1000, 1003), range(1003, 1006))]
    for p in M.PROCEDURE_ORDER:
        assert whole[p].md == sum(c[p].md for c in parts)
        assert whole[p].reps == 6
    assert len(set(used)) == 6 and M.duplicate_count(seeds) == 0


def _cells(errs):
    k = M.k_cells([])
    out = {}
    for p, e in zip(M.PROCEDURE_ORDER, errs):
        out[p] = {}
        for s, g in k:
            c = M.Cell(s, g, p)
            c.reps, c.md = M.STAGE1_REPS, e
            out[p][(s, g)] = c
    return out, k


def test_stage1_selection_rule():
    cells, k = _cells((102, 50, 50))
    assert M.select_stage1(cells, k) == "C_MAXT"            # 102 / 2000 passes
    cells, k = _cells((103, 50, 50))
    assert M.select_stage1(cells, k) == "A_HOLM"
    cells, k = _cells((200, 200, 200))
    assert M.select_stage1(cells, k) == "DESCRIPTIVE"
    cells, k = _cells((50, 50, 50))
    first = next(iter(cells["C_MAXT"]))
    cells["C_MAXT"][first].md = 103                       # one failing cell is enough
    assert M.select_stage1(cells, k) == "A_HOLM"
    cells, k = _cells((10, 10, 10))
    cells["A_BONF"].pop(next(iter(cells["A_BONF"])))
    with pytest.raises(S.InvariantViolation):
        M.select_stage1(cells, k)


def test_stage2_preflight():
    k = M.k_cells([])
    rec = M.selection_record("A_HOLM", PKG, k, "c" * 64, "d" * 64)
    M.stage2_preflight(rec, PKG, k, [(2, 0, 0, 0, 1000)])
    bad = dict(rec, procedure="C_MAXT")
    with pytest.raises(S.InvariantViolation):
        M.stage2_preflight(bad, PKG, k, [])
    with pytest.raises(S.InvariantViolation):
        M.stage2_preflight(rec, PKG, k, [(3, 0, 0, 0, 5)])
    with pytest.raises(S.InvariantViolation):
        M.stage2_preflight(rec, PKG, k[:-1], [])
    desc = M.selection_record("DESCRIPTIVE", PKG, k, "c" * 64, "d" * 64)
    with pytest.raises(S.InvariantViolation):
        M.stage2_preflight(desc, PKG, k, [])


def test_report_bounds():
    cells = []
    for i, (s, g) in enumerate(M.k_cells([])[:5]):
        c = M.Cell(s, g, "A_HOLM")
        c.reps, c.md, c.branch_n, c.branch_md = 10_000, 500 + i, 3 if i == 0 else 0, 1 if i == 0 else 0
        cells.append(c)
    rep = M.report_bounds(cells)
    assert rep["K"] == 5
    for row in rep["cells"]:
        assert row["ub_simultaneous"] >= row["ub95"]
    assert rep["cells"][0]["branch_ub95"] is not None and rep["cells"][1]["branch_ub95"] is None
    assert S.clopper_pearson_upper(560, 10_000) <= 0.06 < S.clopper_pearson_upper(561, 10_000)
    assert S.clopper_pearson_upper(102, 2000) <= 0.06 < S.clopper_pearson_upper(103, 2000)


# ---------------------------------------------------------------- §7.2 calibration

def test_question_sets_square_for_all_scenarios():
    for sc in sim.SCENARIOS:
        e, nx, nc, free = M.question_sets(sc.targets)
        assert len(e) + len(nc) == len(free)
        assert set(e) | set(nx) | set(nc) == set(C.QUESTIONS)
        assert not (set(e) & set(nx)) and not (set(nc) & set(nx))
    assert M.question_sets((0, 0, 0.15))[1:] == (["B1"], ["B2"], ["mu_s", "log_lam_s"])


def test_grids():
    gr = M.grids((0.15, 0.15, 0), 0.3)
    assert len(gr["mu_b"]) == 13 and gr["mu_b"][0] == 0.0 and min(gr["mu_b"][1:]) > 0
    assert len(gr["mu_s"]) == 25 and 0.0 in gr["mu_s"]
    lam = [np.exp(x) for x in gr["log_lam_s"]]
    assert len(lam) == 13 and lam[0] == pytest.approx(1 / 3) and lam[-1] == pytest.approx(M.lam_max(0.3))
    assert M.lam_max(0.3) == pytest.approx(22.9, abs=0.05) and M.lam_max(0.6) == pytest.approx(24.7, abs=0.05)
    assert M.grids((-0.15, 0, 0), 0.3)["mu_b"][1] < 0
    assert sim.moment_ok(sim.EffectParams(lam_s=M.lam_max(0.3)), 0.3)


def test_chunk_count_deterministic_and_calibrate_small():
    assert M.chunk_count(0, 0, 3000, size=10) == M.chunk_count(0, 0, 3000, size=10)
    cal = M.calibrate("S1a", 0, newton_windows=20_000, grid_windows=5_000, size=50)
    assert cal.params.mu_s == 0.0 and cal.params.lam_s == 1.0 and cal.params.mu_b > 0
    assert set(cal.exact_null_d) == {"B2", "B3"}            # reported, never in the residual
    assert cal.classification in ("FEASIBLE", "GRID_INFEASIBLE")
    s0 = M.calibrate("S0", 0, newton_windows=5_000, size=50)
    assert s0.classification == "FEASIBLE" and s0.params == sim.NULL_PARAMS


# ---------------------------------------------------------------- C numpy path: boundary cases

def _seq(rows):
    """rows of (n1, e1, n0, e0) for slot B1 -> 12-int day vectors."""
    return [S.make_day({("B1", "GE2"): (a, b), ("B1", "L0"): (c, d)}) for a, b, c, d in rows]


def _both(rows):
    seq = _seq(rows)
    py = V.c_stat(seq, "B1")
    npv = M.c_stats_np(np.asarray(seq, dtype=np.int64)[None, :, :], ["B1"])["B1"]
    return py, npv


def test_c_numpy_boundary_zero_and_tiny():
    # all W_t = 0 (GE2 all events, L0 none): both paths zero
    (d, sw, n1, n0, z), (dn, sen, zn) = _both([(2, 2, 3, 0), (1, 1, 1, 0), (3, 3, 2, 0)])
    assert z and zn[0] and sw == 0 and sen[0] == 0.0 and d == dn[0] == 1.0
    # smallest non-zero spread: the two paths agree to rounding and both are non-zero
    rows = [(1, 1, 1, 0), (1, 0, 1, 0), (1, 1, 1, 0), (1, 1, 1, 0)]
    (d, sw, n1, n0, z), (dn, sen, zn) = _both(rows)
    assert not z and not zn[0] and sw > 0
    assert sen[0] == pytest.approx(V.se_from(sw, n1, n0), rel=1e-12)


def test_c_numpy_boundary_large_counts_and_guard():
    rows = [(15000, 7000, 15000, 7600), (15000, 7600, 15000, 7000)]          # N = 30,000 per group
    (d, sw, n1, n0, z), (dn, sen, zn) = _both(rows)
    assert not z and sen[0] == pytest.approx(V.se_from(sw, n1, n0), rel=1e-12)
    big = [(20000, 10000, 20000, 9000), (20000, 9000, 20000, 10000)]         # N = 40,000 -> guard
    with pytest.raises(S.InvariantViolation):
        M.c_stats_np(np.asarray(_seq(big), dtype=np.int64)[None, :, :], ["B1"])


def test_c_numpy_python_decisions_agree_over_many_datasets():
    worst = 0.0
    for r in range(1000, 1030):
        ds = M.make_dataset(sim.SCENARIOS[sim.scenario_index("S7a")], 0, r,
                            sim.EffectParams(0.01, -0.01, 1.5), area=2)
        a = V.evaluate_v69(ds.days, ds.testable_pre, procedure="C_MAXT", seed=r, replicates=49)
        b = V.evaluate_v69(ds.days, ds.testable_pre, procedure="C_MAXT", seed=r, replicates=49,
                           draw_fn=sim.fast_draw, c_boot_fn=M.c_boot_np)
        for q in C.QUESTIONS:
            ra, rb = a["results"][q], b["results"][q]
            assert (ra["rejected"], ra["decision"], ra["p"]) == (rb["rejected"], rb["decision"], rb["p"])
            if ra["stat"] is not None:
                worst = max(worst, abs(ra["stat"] / rb["stat"] - 1))
    assert worst < 1e-12


def test_selection_record_hash_scope():
    rec = M.selection_record("A_HOLM", PKG, M.k_cells([]), "c" * 64, "d" * 64)
    assert rec["stat_modules"] == ["constants.py", "rng.py", "stats.py", "v69.py", "sim.py", "sim69.py"]
