"""Gate B v6.9 procedures (pre-registration v6.9 final §6.0-§6.6). Stdlib path; numpy parts skip."""
import math
import random
from fractions import Fraction as F

import pytest

from src.gateb import constants as C
from src.gateb import stats as S
from src.gateb import v69 as V


def _rand_days(T, m1, m0, seed, slots=("B1", "B2", "B3")):
    rnd = random.Random(seed)
    days = []
    for _ in range(T):
        c = {}
        for q in slots:
            for g, m in ((C.GROUP_HIGH, m1), (C.GROUP_ZERO, m0)):
                n = rnd.randint(0, m)
                c[(q, g)] = (n, rnd.randint(0, n))
        days.append(S.make_day(c))
    return days


def _exact_se(seq, q, L=20):
    a, b, c, d = V._slot_cols(q)
    n1 = [x[a] for x in seq]; e1 = [x[b] for x in seq]; n0 = [x[c] for x in seq]; e0 = [x[d] for x in seq]
    N1, E1, N0, E0 = sum(n1), sum(e1), sum(n0), sum(e0)
    p1, p0 = F(E1, N1), F(E0, N0)
    u = [(e1[t] - p1 * n1[t]) / N1 - (e0[t] - p0 * n0[t]) / N0 for t in range(len(seq))]
    s = sum(x * x for x in u)
    for h in range(1, min(L, len(u))):
        s += 2 * F(L - h, L) * sum(u[t] * u[t + h] for t in range(len(u) - h))
    return s


# ---------------------------------------------------------------- §6.0-3 integer HAC

@pytest.mark.parametrize("T,m1,m0,seed", [(7, 3, 4, 1), (40, 3, 6, 2), (100, 8, 2, 3), (160, 5, 5, 4)])
def test_c_stat_matches_exact_definition(T, m1, m0, seed):
    days = _rand_days(T, m1, m0, seed)
    for q in C.QUESTIONS:
        tot = S.sum_days(days)
        if S._ne(tot, q, "GE2")[0] == 0 or S._ne(tot, q, "L0")[0] == 0:
            continue
        d, sw, n1, n0, zero = V.c_stat(days, q)
        se2 = _exact_se(days, q)
        assert F(sw, 20 * n1 ** 4 * n0 ** 4) == se2           # exact
        assert V.se_from(sw, n1, n0) == pytest.approx(math.sqrt(se2), rel=1e-12)
        assert d == pytest.approx(float(S.diff_fraction(tot, q)))
        assert zero == (sw == 0)


def test_s_w_is_window_sum_of_squares_and_zero_iff_all_w_zero():
    rnd = random.Random(5)
    for _ in range(300):
        T = rnd.randint(1, 50)
        W = [rnd.randint(-10**6, 10**6) for _ in range(T)]
        L = 20
        s = L * sum(w * w for w in W) + sum(2 * (L - h) * sum(W[t] * W[t + h] for t in range(T - h))
                                            for h in range(1, min(L, T)))
        pad = [0] * (L - 1) + W + [0] * (L - 1)
        assert s == sum(sum(pad[i:i + L]) ** 2 for i in range(len(pad) - L + 1))


def test_zero_spread_day_pattern():
    # GE2 always all events, L0 never -> every u_t = 0 -> S_W = 0
    days = [S.make_day({("B1", "GE2"): (n, n), ("B1", "L0"): (m, 0)}) for n, m in ((2, 3), (1, 2), (3, 1), (2, 2))]
    d, sw, n1, n0, zero = V.c_stat(days, "B1")
    assert sw == 0 and zero and d == 1.0


def test_c_boot_python_uses_same_definition_on_resamples():
    days = _rand_days(60, 4, 4, 9)
    out = V.c_boot_python(days, ["B2"], 11, 20, [0, 3, 7])
    from src.gateb.rng import circular_block_indices
    for i, b in enumerate([0, 3, 7]):
        seq = [days[j] for j in circular_block_indices(11, b, 60, 20)]
        assert out["B2"][1][i] == pytest.approx(math.sqrt(_exact_se(seq, "B2")), rel=1e-12)


# ---------------------------------------------------------------- t distribution

def test_t_tail_and_quantile():
    assert V.t_two_sided_p(1.0, 1) == pytest.approx(0.5, abs=1e-12)      # Cauchy
    assert V.t_two_sided_p(0.0, 5) == pytest.approx(1.0)
    assert V.t_two_sided_p(1.959963984540054, 100000) == pytest.approx(0.05, abs=1e-5)
    for nu in (3, 7, 11):
        for a in (F(5, 100), F(1, 60)):
            c = V.t_quantile_two_sided(a, nu)
            assert V.t_two_sided_p(c, nu) == pytest.approx(float(a), rel=1e-9)
    assert V.nu_for(100) == 4 and V.nu_for(160) == 7 and V.nu_for(250) == 11
    with pytest.raises(ValueError):
        V.nu_for(39)


def test_t_matches_scipy_if_available():
    sps = pytest.importorskip("scipy.stats")
    for nu in (2, 4, 7, 11):
        for x in (0.3, 1.5, 2.7, 4.0):
            assert V.t_two_sided_p(x, nu) == pytest.approx(2 * sps.t.sf(x, nu), rel=1e-9)


# ---------------------------------------------------------------- Holm on fixed 3-vector

def _holm_ref(p, a=F(1, 20)):
    order = sorted(range(3), key=lambda i: (p[i], i))
    rej = [False] * 3
    for j, i in enumerate(order):
        if p[i] <= a / (3 - j):
            rej[i] = True
        else:
            break
    return rej


def test_holm_fixed3_matches_definition_and_contains_bonferroni():
    rnd = random.Random(2)
    for _ in range(20000):
        p = [rnd.choice([F(1), F(rnd.randint(0, 400), 4000)]) for _ in range(3)]
        got = V.holm_fixed3(dict(zip(C.QUESTIONS, map(float, p))))
        assert [got[q] for q in C.QUESTIONS] == _holm_ref(p)
        bonf = [x <= F(1, 60) for x in p]
        assert all(g or not b for g, b in zip(_holm_ref(p), bonf))   # Bonferroni ⊆ Holm


# ---------------------------------------------------------------- evaluation paths

class _Counter:
    def __init__(self, fn):
        self.fn, self.n = fn, 0

    def __call__(self, *a, **k):
        self.n += 1
        return self.fn(*a, **k)


def test_no_testable_question_stops_before_drawing():
    days = _rand_days(30, 3, 3, 1)
    dc, cc = _Counter(S.draw), _Counter(V.c_boot_python)
    for p in V.PROCEDURES_V69:
        out = V.evaluate_v69(days, {q: False for q in C.QUESTIONS}, procedure=p, replicates=50,
                             draw_fn=dc, c_boot_fn=cc)
        assert out["status"] == "NO_TESTABLE_QUESTION"
        assert all(r["decision"] == "INCONCLUSIVE" for r in out["results"].values())
    assert dc.n == 0 and cc.n == 0


def test_common_rate_below_095_stops_without_statistics():
    # B1 L0 present on a single day only -> most resamples miss it
    days = []
    for t in range(100):
        c = {("B1", "GE2"): (2, 1)}
        if t == 50:
            c[("B1", "L0")] = (3, 1)
        days.append(S.make_day(c))
    cc = _Counter(V.c_boot_python)
    for p in V.PROCEDURES_V69:
        out = V.evaluate_v69(days, {"B1": True}, procedure=p, replicates=200, c_boot_fn=cc)
        assert out["status"] == "COMMON_VALID_REPLICATES"
        assert out["results"]["B1"]["reason"] == "COMMON_VALID_REPLICATES"
        assert out["results"]["B1"]["stat"] is None and not out["results"]["B1"]["rejected"]
    assert cc.n == 0


def _branch_days(T=100, seed=3):
    """B1 strong effect, B2 noise, B3 degenerate (GE2 all events, L0 none) -> ZERO_SPREAD."""
    rnd = random.Random(seed)
    days = []
    for _ in range(T):
        n1, n0 = rnd.randint(1, 4), rnd.randint(1, 4)
        c = {("B1", "GE2"): (n1, n1), ("B1", "L0"): (n0, 0) if rnd.random() < 0.9 else (n0, 1)}
        n1, n0 = rnd.randint(1, 4), rnd.randint(1, 4)
        c[("B2", "GE2")] = (n1, rnd.randint(0, n1)); c[("B2", "L0")] = (n0, rnd.randint(0, n0))
        n1, n0 = rnd.randint(1, 4), rnd.randint(1, 4)
        c[("B3", "GE2")] = (n1, n1); c[("B3", "L0")] = (n0, 0)
        days.append(S.make_day(c))
    return days


def test_outcome_dependent_branch_A_and_C():
    days = _branch_days()
    pre = {q: True for q in C.QUESTIONS}
    a = V.evaluate_v69(days, pre, procedure="A_HOLM", replicates=199, seed=7)
    assert a["branch"] and a["zero_spread"] == ["B3"]
    assert a["results"]["B3"]["reason"] == "ZERO_SPREAD" and a["results"]["B3"]["p"] is None
    r1 = a["results"]["B1"]
    assert r1["rejected"] and r1["p"] <= 1 / 60 and r1["decision"] == "SUPPORTED"   # alpha/3, kept
    c = V.evaluate_v69(days, pre, procedure="C_MAXT", replicates=199, seed=7)
    assert c["branch"] and "B3" in c["zero_spread"]
    rc = c["results"]["B1"]
    assert rc["rejected"] and rc["decision"] == "INCONCLUSIVE" and rc["downgrade"] == V.BRANCH_UNVERIFIED


def test_branch_keeps_fixed_common_set():
    days = _branch_days()
    pre = {q: True for q in C.QUESTIONS}
    a = V.evaluate_v69(days, pre, procedure="A_BONF", replicates=199, seed=7)
    dr = S.draw(days, seed=7, replicates=199)
    bs0 = S.common_set(dr, C.QUESTIONS)
    assert a["common"] == len(bs0.common)
    assert a["results"]["B1"]["scale"] == S.sample_sd(bs0.dstar["B1"])   # sigma on B(Q0)


def test_a_bonferroni_interval_matches_decision():
    for seed in range(6):
        days = _rand_days(120, 4, 4, seed)
        out = V.evaluate_v69(days, {q: True for q in C.QUESTIONS}, procedure="A_BONF", replicates=199,
                             seed=seed)
        for r in out["results"].values():
            if r["testable"]:
                lo, hi = r["intervals"]["family"]
                assert r["rejected"] == (lo > 0 or hi < 0)


def test_c_maxt_normal_matches_production_stepdown():
    days = _rand_days(100, 4, 4, 21)
    pre = {q: True for q in C.QUESTIONS}
    out = V.evaluate_v69(days, pre, procedure="C_MAXT", replicates=149, seed=5)
    assert not out["branch"]
    dr = S.draw(days, seed=5, replicates=149)
    bs = S.common_set(dr, C.QUESTIONS)
    cb = V.c_boot_python(days, C.QUESTIONS, 5, 20, bs.common)
    t, ts = {}, {}
    for q in C.QUESTIONS:
        d, sw, n1, n0, _ = V.c_stat(days, q)
        se = V.se_from(sw, n1, n0)
        t[q] = float(out["results"][q]["d_hat"]) / se
        ts[q] = [(x - float(out["results"][q]["d_hat"])) / s for x, s in zip(cb[q][0], cb[q][1])]
    dec, adj, _ = S.stepdown_maxt(list(C.QUESTIONS), t, ts, C.ALPHA)
    for q in C.QUESTIONS:
        assert out["results"][q]["rejected"] == dec[q][0]
        assert out["results"][q]["p"] == adj[q]
        assert dec[q][0] == (adj[q] <= C.ALPHA)


def test_stat_modules_sha_is_deterministic():
    import os
    pkg = os.path.dirname(V.__file__)
    assert V.stat_modules_sha256(pkg) == V.stat_modules_sha256(pkg)
    assert len(V.stat_modules_sha256(pkg)) == 64


def test_a_holm_branch_uses_bonferroni_not_holm(monkeypatch):
    days = _branch_days()
    pre = {q: True for q in C.QUESTIONS}
    real = V.t_two_sided_p
    vals = [0.01, 0.02]                          # B1, B2 p-values (B3 is ZERO_SPREAD, no p)

    def fake(t, nu):                             # later calls (interval quantiles) are real
        return vals.pop(0) if vals else real(t, nu)
    monkeypatch.setattr(V, "t_two_sided_p", fake)
    out = V.evaluate_v69(days, pre, procedure="A_HOLM", replicates=199, seed=7)
    assert out["branch"]
    assert out["results"]["B1"]["rejected"] and not out["results"]["B2"]["rejected"]
    # the same p-vector without the branch: Holm rejects both (0.01 <= 1/60, 0.02 <= 1/40)
    assert V.holm_fixed3({"B1": 0.01, "B2": 0.02, "B3": 1.0}) == {"B1": True, "B2": True, "B3": False}


def test_c_bootstrap_zero_marks_zero_spread():
    days = _rand_days(100, 4, 4, 21)

    def fake(days_, qs, seed, block_len, reps):
        out = V.c_boot_python(days_, qs, seed, block_len, reps)
        d, s, z = out["B2"]
        z = list(z); s = list(s)
        z[0], s[0] = True, 0.0
        out["B2"] = (d, s, z)
        return out

    out = V.evaluate_v69(days, {q: True for q in C.QUESTIONS}, procedure="C_MAXT", replicates=99,
                         seed=5, c_boot_fn=fake)
    assert out["zero_spread"] == ["B2"] and out["branch"]


def test_imprecise_downgrade_uses_marginal_interval(monkeypatch):
    rnd = random.Random(8)
    days = []
    for _ in range(100):
        c = {}
        for q in C.QUESTIONS:
            n1, n0 = rnd.randint(1, 4), rnd.randint(1, 4)
            c[(q, "GE2")] = (n1, sum(rnd.random() < 0.9 for _ in range(n1)))
            c[(q, "L0")] = (n0, sum(rnd.random() < 0.1 for _ in range(n0)))
        days.append(S.make_day(c))
    pre = {q: True for q in C.QUESTIONS}
    base = V.evaluate_v69(days, pre, procedure="A_BONF", replicates=199, seed=3)
    assert all(r["decision"] == "SUPPORTED" for r in base["results"].values())
    real = V.t_quantile_two_sided
    monkeypatch.setattr(V, "t_quantile_two_sided",
                        lambda a, nu: 1e6 if a == F(5, 100) else real(a, nu))   # marginal width huge
    out = V.evaluate_v69(days, pre, procedure="A_BONF", replicates=199, seed=3)
    for r in out["results"].values():
        assert r["rejected"] and r["decision"] == "INCONCLUSIVE" and r["downgrade"] == "IMPRECISE"
