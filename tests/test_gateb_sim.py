"""Gate B calibration simulation (pre-registration v6.8 §7). Needs numpy; skipped without it."""
import math
import random

import pytest

np = pytest.importorskip("numpy")

from src.gateb import constants as C          # noqa: E402
from src.gateb import outcomes_core as O      # noqa: E402
from src.gateb import rng as R                # noqa: E402
from src.gateb import sim                     # noqa: E402
from src.gateb import stats as S              # noqa: E402


# ---------------------------------------------------------------- fixed design

def test_design_constants():
    assert len(sim.SCENARIOS) == 19 and len(sim.COMBOS) == 12
    assert len(sim.SCENARIOS) * len(sim.COMBOS) == 228
    assert sim.COMBOS[sim.REPRESENTATIVE_COMBO] == (160, 0.6, 20)
    assert sim.STOCK_VOLS[0] == pytest.approx(0.20) and sim.STOCK_VOLS[-1] == pytest.approx(0.70)
    assert sim.KAPPA == 0.3 and sim.PI == (0.40, 0.25, 0.20, 0.15)
    assert sim.dataset_seed(2, 3, 4) == 20261216 + 2_000_000 + 30_000 + 4
    with pytest.raises(ValueError):
        sim.dataset_seed(0, 0, 10_000)


# ---------------------------------------------------------------- bootstrap equality

def test_splitmix64_np_matches_python():
    xs = [0, 1, 2**63, 2**64 - 1, 12345678901234567]
    got = sim.splitmix64_np(np.array(xs, dtype=np.uint64)).tolist()
    assert got == [R.splitmix64(x) for x in xs]


def test_block_starts_np_matches_python():
    got = sim.block_starts_np(20261215, 7, 9, 163)
    for b in range(7):
        assert got[b].tolist() == R.block_starts(20261215, b, 9, 163)


@pytest.mark.parametrize("t_len,block_len,seed", [(37, 20, 5), (160, 20, 20261215),
                                                  (101, 40, 3), (20, 20, 0), (7, 20, 9)])
def test_fast_draw_is_identical_to_draw(t_len, block_len, seed):
    rnd = random.Random(t_len)
    days = []
    for _ in range(t_len):
        counts = {}
        for slot in S.SLOTS:
            n = rnd.randint(0, 4)
            counts[slot] = (n, rnd.randint(0, n))
        days.append(S.make_day(counts))
    a = S.draw(days, seed=seed, replicates=60, block_len=block_len)
    b = sim.fast_draw(days, seed=seed, replicates=60, block_len=block_len)
    assert a == b and a.fingerprint == b.fingerprint
    b.verify()


def test_evaluate_with_fast_draw_equals_pure_python():
    sc = sim.SCENARIOS[0]
    ds = sim.make_dataset(sc, sim.REPRESENTATIVE_COMBO, 0, sim.NULL_PARAMS)
    for proc in ("MAXT", "HOLM", "BONFERRONI"):
        a = S.evaluate(ds.days, ds.testable_pre, procedure=proc, seed=11, replicates=120)
        b = S.evaluate(ds.days, ds.testable_pre, procedure=proc, seed=11, replicates=120,
                       draw_fn=sim.fast_draw)
        assert a["bootstrap"].draws == b["bootstrap"].draws
        for q in C.QUESTIONS:
            ra, rb = a["results"][q], b["results"][q]
            assert (ra.decision, ra.rejected, ra.t, ra.adjusted_p, ra.sigma) == \
                   (rb.decision, rb.rejected, rb.t, rb.adjusted_p, rb.sigma)


def test_evaluate_rejects_mismatched_draws():
    ds = sim.make_dataset(sim.SCENARIOS[0], sim.REPRESENTATIVE_COMBO, 1, sim.NULL_PARAMS)

    def wrong_seed(days, *, seed, replicates, block_len):
        return sim.fast_draw(days, seed=seed + 1, replicates=replicates, block_len=block_len)

    def not_draws(days, *, seed, replicates, block_len):
        return "draws"

    def wrong_axis(days, *, seed, replicates, block_len):
        return sim.fast_draw(days[:-1], seed=seed, replicates=replicates, block_len=block_len)

    def wrong_b(days, *, seed, replicates, block_len):
        return sim.fast_draw(days, seed=seed, replicates=replicates + 1, block_len=block_len)

    for fn in (wrong_seed, not_draws, wrong_axis, wrong_b):
        with pytest.raises(S.InvariantViolation):
            S.evaluate(ds.days, ds.testable_pre, seed=3, replicates=50, draw_fn=fn)


# ---------------------------------------------------------------- data generation

def test_level_paths_are_lazy_chains():
    rng = np.random.Generator(np.random.PCG64(1))
    lv = sim.level_paths(rng, 40, 400, 5)
    assert lv.shape == (40, sim.N_STOCKS, 400) and set(np.unique(lv)) <= {0, 1, 2, 3}
    occ = np.bincount(lv.ravel(), minlength=4) / lv.size
    assert np.allclose(occ, sim.PI, atol=0.02)
    change = (lv[:, :, 1:] != lv[:, :, :-1]).mean()
    assert change == pytest.approx((1 / 5) * (1 - sum(p * p for p in sim.PI)), abs=0.01)


def test_null_prices_have_target_log_volatility_and_spy_factor():
    rng = np.random.Generator(np.random.PCG64(2))
    k, n_lv = 30, 300
    buy = sim.level_paths(rng, k, n_lv, 20)
    sell = sim.level_paths(rng, k, n_lv, 20)
    sh = sim.draw_shocks(rng, k, sim.PRE + n_lv)
    mkt = sim.prices(sh, buy, sell, 0.6, sim.NULL_PARAMS)
    logc = np.log(mkt.closes)
    ell = logc[:, :, 2:] - logc[:, :, 1:-1]
    sd = ell.std(axis=(0, 2)) * math.sqrt(252)
    assert np.allclose(sd, sim.STOCK_VOLS, rtol=0.05)
    # open/close split: overnight share of daily log variance ≈ κ
    gap = np.log(mkt.opens[:, :, 2:]) - logc[:, :, 1:-1]
    assert (gap.var() / ell.var()) == pytest.approx(sim.KAPPA, abs=0.02)
    spy = np.log(mkt.spy_close[:, 2:] / mkt.spy_close[:, 1:-1])
    assert spy.std() * math.sqrt(252) == pytest.approx(sim.SPY_VOL, rel=0.05)


def test_effects_apply_only_to_intraday_after_level():
    rng = np.random.Generator(np.random.PCG64(3))
    k, n_lv = 2, 60
    buy = np.zeros((k, sim.N_STOCKS, n_lv), dtype=int)
    sell = np.zeros_like(buy)
    buy[:, :, 10] = 3                 # level on session 10 → affects session 11 intraday
    sh = sim.draw_shocks(rng, k, sim.PRE + n_lv)
    base = sim.prices(sh, buy * 0, sell, 0.3, sim.EffectParams(mu_b=0.01))
    eff = sim.prices(sh, buy, sell, 0.3, sim.EffectParams(mu_b=0.01))
    j = sim.PRE + 11
    # everything before session 11's open identical
    assert np.array_equal(base.closes[:, :, :j], eff.closes[:, :, :j])
    assert np.allclose(eff.opens[:, :, j], base.opens[:, :, j])          # gap unaffected
    ratio = np.log(eff.closes[:, :, j] / base.closes[:, :, j])
    assert np.allclose(ratio, 0.01)
    assert np.allclose(np.log(eff.closes[:, :, j + 5] / base.closes[:, :, j + 5]), 0.01)


def test_window_outcomes_and_sigma_match_outcomes_core():
    rng = np.random.Generator(np.random.PCG64(4))
    k, t_len = 3, 100
    n_lv = t_len + C.HOLD_DAYS - 1
    buy = sim.level_paths(rng, k, n_lv, 5)
    sell = sim.level_paths(rng, k, n_lv, 5)
    mkt = sim.prices(sim.draw_shocks(rng, k, sim.PRE + n_lv), buy, sell, 0.3,
                     sim.EffectParams(0.001, -0.002, 1.5))
    sm = sim.build_samples(mkt, buy, sell, t_len)
    pick = np.random.Generator(np.random.PCG64(5)).choice(len(sm.level), 60, replace=False)
    for i in pick:
        d, s, ss = int(sm.dataset[i]), int(sm.stock[i]), int(sm.session[i])
        e = ss + 1 + sim.PRE
        closes = mkt.closes[d, s, e:e + C.HOLD_DAYS].tolist()
        spy = mkt.spy_close[d, e:e + C.HOLD_DAYS].tolist()
        v = O.total_return_path(float(mkt.opens[d, s, e]), closes, {})
        w = O.total_return_path(float(mkt.spy_open[d, e]), spy, {})
        x = O.total_return(float(mkt.opens[d, s, e]), v) - O.total_return(float(mkt.spy_open[d, e]), w)
        assert sm.excess[i] == pytest.approx(x, abs=1e-12)
        assert sm.mdd[i] == pytest.approx(O.max_drawdown(float(mkt.opens[d, s, e]), v), abs=1e-12)
        end = ss + sim.PRE
        allq = O.daily_total_returns(mkt.closes[d, s, :end + 1].tolist(), {})
        status, sigma = O.annual_volatility(allq[end - C.VOL_WINDOW + 1:end + 1])
        assert status == O.VOL_OK
        assert sm.sigma[i] == pytest.approx(sigma, rel=1e-8)


def test_signals_start_then_changes_and_entry_axis():
    lv = np.array([[[1, 1, 2, 2, 0, 0, 3]] + [[0] * 7] * (sim.N_STOCKS - 1)])
    m = sim.signal_mask(lv, 6)              # S = 0..4
    assert m[0, 0].tolist() == [True, False, True, False, True]
    assert m[0, 1].tolist() == [True, False, False, False, False]


def test_day_vectors_and_exclusions():
    ds = sim.make_dataset(sim.ALL_SCENARIOS[sim.scenario_index("R23x")],
                          sim.REPRESENTATIVE_COMBO, 0, sim.NULL_PARAMS)
    assert len(ds.days) == 160 and all(d[i] == 0 for d in ds.days[:1] for i in range(12))
    assert not ds.testable_pre["B2"] and not ds.testable_pre["B3"]
    assert ds.reasons["B2"] == "EXCLUSION_RATE"
    r1 = sim.make_dataset(sim.ALL_SCENARIOS[sim.scenario_index("R1")],
                          sim.REPRESENTATIVE_COMBO, 0, sim.NULL_PARAMS)
    assert r1.reasons["B1"] == "DESIGNATED"


# ---------------------------------------------------------------- replicate, errors, rule

def test_run_replicate_is_deterministic():
    a = sim.run_replicate(sim.SCENARIOS[0], 0, 5, sim.NULL_PARAMS, b_inner=99)
    b = sim.run_replicate(sim.SCENARIOS[0], 0, 5, sim.NULL_PARAMS, b_inner=99)
    assert a["dataset"].days == b["dataset"].days
    for p in a["procedures"]:
        for q in C.QUESTIONS:
            assert a["procedures"][p]["results"][q].t == b["procedures"][p]["results"][q].t


def test_shards_add_up_to_whole_cell():
    whole = sim.run_cell("S0", 0, sim.NULL_PARAMS, range(8), b_inner=99)
    parts = [sim.run_cell("S0", 0, sim.NULL_PARAMS, rr, b_inner=99)
             for rr in (range(0, 3), range(3, 5), range(5, 8))]
    for p in whole.md_errors:
        assert whole.md_errors[p] == sum(c.md_errors[p] for c in parts)
        assert whole.power[p] == {q: sum(c.power[p][q] for c in parts) for q in C.QUESTIONS}


class _R:
    def __init__(self, rejected, d):
        self.rejected, self.d_hat = rejected, d


def test_errors_counts_false_and_directional_rejections():
    sc = sim.ALL_SCENARIOS[sim.scenario_index("S1a")]        # B1 effect +, B2/B3 null
    mk = lambda a, b, c: {"results": {"B1": a, "B2": b, "B3": c}}  # noqa: E731
    e = sim.errors(sc, mk(_R(True, 0.2), _R(False, 0), _R(False, 0)))
    assert not e["md_error"] and e["power"]["B1"]
    e = sim.errors(sc, mk(_R(True, -0.2), _R(False, 0), _R(False, 0)))
    assert e["md_error"] and e["dir_error"]
    e = sim.errors(sc, mk(_R(False, 0.2), _R(True, 0.1), _R(False, 0)))
    assert e["md_error"] and not e["dir_error"]
    s8 = sim.ALL_SCENARIOS[sim.scenario_index("S8")]
    assert not sim.errors(s8, mk(_R(True, -0.2), _R(False, 0), _R(False, 0)))["md_error"]


def _cell(sid, g, errs):
    cs = sim.CellSummary(sid, g, 10_000)
    cs.md_errors = dict(zip(("MAXT", "HOLM", "BONFERRONI"), errs))
    return cs


def test_select_procedure_rule():
    allc = lambda e: [_cell(sc.sid, g, e) for sc in sim.SCENARIOS for g in range(12)]  # noqa: E731
    assert sim.select_procedure(allc((500, 500, 500))) == "MAXT"
    cells = allc((500, 500, 500))
    cells[7] = _cell(cells[7].sid, cells[7].combo, (700, 500, 500))
    assert sim.select_procedure(cells) == "HOLM"
    assert sim.select_procedure(allc((700, 700, 500))) == "BONFERRONI"
    assert sim.select_procedure(allc((700, 700, 700))) == "DESCRIPTIVE"
    with pytest.raises(S.InvariantViolation):
        sim.select_procedure(allc((500, 500, 500))[:-1])


def test_moment_check():
    assert sim.moment_ok(sim.NULL_PARAMS, 0.3)
    a = sim.moment_components(sim.NULL_PARAMS, 0.3)
    assert a == pytest.approx(0.70 / math.sqrt(252) * math.sqrt(0.7) * math.sqrt(0.7))
    assert not sim.moment_ok(sim.EffectParams(lam_s=40.0), 0.3)


def test_free_parameters_follow_independence():
    assert sim._free_params((0.15, 0, 0)) == ["mu_b"]
    assert sim._free_params((0, 0, 0.3)) == ["mu_s", "log_lam_s"]
    assert sim._free_params((0, 0, 0)) == []


def test_calibrate_small_pilot_hits_b1_target():
    cal = sim.calibrate("S1b", 1, n_chunks=2, chunk_size=40)
    assert cal.params.mu_s == 0.0 and cal.params.lam_s == 1.0
    assert cal.params.mu_b > 0
    assert abs(cal.achieved[0] - 0.30) <= sim.CALIB_TOLERANCE
    # B2/B3 are exactly null here by independence; a pilot this small only
    # estimates them, so feasibility (which also checks |d2|, |d3| ≤ 0.005 on the
    # pilot, §7.2) is not asserted. The full run uses ≥ 10^6 windows.
