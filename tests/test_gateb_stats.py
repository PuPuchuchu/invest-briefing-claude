import math
import random
from fractions import Fraction

import pytest

from src.gateb import constants as C
from src.gateb import stats as S
from src.gateb.rng import circular_block_indices


def _random_samples(rng, t_len, n_samples, effect=0.0):
    """(entry_day, question, group, event) tuples."""
    out = []
    for _ in range(n_samples):
        day = rng.randrange(t_len)
        q = rng.choice(C.QUESTIONS)
        g = rng.choice((C.GROUP_HIGH, C.GROUP_ZERO))
        p = 0.4 + (effect if (q == "B1" and g == C.GROUP_HIGH) else 0.0)
        out.append((day, q, g, int(rng.random() < p)))
    return out


def _days_from_samples(samples, t_len):
    acc = [dict() for _ in range(t_len)]
    for day, q, g, ev in samples:
        n, e = acc[day].get((q, g), (0, 0))
        acc[day][(q, g)] = (n + 1, e + ev)
    return [S.make_day(a) for a in acc]


def test_make_day_validates():
    with pytest.raises(ValueError):
        S.make_day({("B1", C.GROUP_HIGH): (1, 2)})
    with pytest.raises(ValueError):
        S.make_day({("B9", C.GROUP_HIGH): (1, 0)})


def test_day_aggregation_equals_sample_level_bootstrap():
    rng = random.Random(1)
    for case in range(200):
        t_len = rng.randrange(5, 60)
        samples = _random_samples(rng, t_len, rng.randrange(1, 150))
        days = _days_from_samples(samples, t_len)
        idx = circular_block_indices(99, case, t_len, rng.choice((3, 7, 20)))
        tot = S.sum_days(days, idx)
        # sample-level reference: count every sample once per time its day is drawn
        draws = {}
        for i in idx:
            draws[i] = draws.get(i, 0) + 1
        for q in C.QUESTIONS:
            ref = {}
            for day, qq, g, ev in samples:
                if qq != q or day not in draws:
                    continue
                n, e = ref.get(g, (0, 0))
                ref[g] = (n + draws[day], e + ev * draws[day])
            n1, e1 = ref.get(C.GROUP_HIGH, (0, 0))
            n0, e0 = ref.get(C.GROUP_ZERO, (0, 0))
            expected = None if n1 == 0 or n0 == 0 else Fraction(e1, n1) - Fraction(e0, n0)
            assert S.diff_fraction(tot, q) == expected


def test_critical_value_and_p_value_agree_including_ties():
    rng = random.Random(2)
    for _ in range(2000):
        n = rng.randrange(1, 60)
        vals = [rng.choice((0.5, 1.0, 1.5, 2.0, rng.random() * 3)) for _ in range(n)]
        a = rng.choice((Fraction(1, 20), Fraction(1, 60), Fraction(1, 40), Fraction(1, 3)))
        t = rng.choice(vals + [rng.random() * 3, 10.0, 0.0])
        c = S.critical_value(vals, a)
        assert (t > c) == (S.p_value(vals, t) <= a)


def test_critical_value_infinite_when_too_few_replicates():
    assert S.critical_value([1.0] * 10, Fraction(1, 20)) == math.inf


def test_stepdown_adjusted_p_matches_decisions_and_crit_monotone():
    rng = random.Random(3)
    for _ in range(300):
        n_rep = rng.randrange(40, 200)
        tstar = {q: [rng.gauss(0, 1) for _ in range(n_rep)] for q in C.QUESTIONS}
        t = {q: rng.gauss(0, 2.5) for q in C.QUESTIONS}
        dec, adj, crits = S.stepdown_maxt(C.QUESTIONS, t, tstar)
        assert all(crits[i + 1] <= crits[i] for i in range(len(crits) - 1))
        for q in C.QUESTIONS:
            assert dec[q][0] == (adj[q] <= C.ALPHA)


def test_holm_and_bonferroni_basic():
    tstar = {q: [x / 100 for x in range(-300, 301)] for q in C.QUESTIONS}
    t = {"B1": 5.0, "B2": 0.1, "B3": 2.9}
    dec, _ = S.bonferroni(C.QUESTIONS, t, tstar)
    assert dec["B1"][0] and not dec["B2"][0]
    hdec, hadj = S.holm(C.QUESTIONS, t, tstar)
    assert hdec["B1"][0] and not hdec["B2"][0]
    assert hadj["B1"] <= hadj["B3"] <= hadj["B2"]


def _scenario_days(effect, t_len=120, seed=5, n=3000):
    rng = random.Random(seed)
    return _days_from_samples(_random_samples(rng, t_len, n, effect), t_len)


def test_evaluate_detects_strong_effect_and_reduces_family():
    days = _scenario_days(effect=0.3)
    res = S.evaluate(days, {q: True for q in C.QUESTIONS}, replicates=400)
    assert res["procedure_used"] == "MAXT"
    assert res["results"]["B1"].decision == "SUPPORTED"
    assert res["results"]["B1"].intervals["step_reference"][0] > 0
    red = S.evaluate(days, {"B1": True, "B2": True, "B3": False}, replicates=400)
    assert red["procedure_used"] == "BONFERRONI"
    assert red["results"]["B3"].decision == "INCONCLUSIVE"
    assert red["results"]["B3"].reason == "PRECONDITION"


def test_evaluate_null_is_mostly_inconclusive_and_descriptive_mode():
    days = _scenario_days(effect=0.0, seed=8)
    res = S.evaluate(days, {q: True for q in C.QUESTIONS}, replicates=400)
    assert sum(r.rejected for r in res["results"].values()) <= 1
    desc = S.evaluate(days, {q: True for q in C.QUESTIONS}, procedure="DESCRIPTIVE",
                      replicates=200)
    assert desc["procedure_used"] == "DESCRIPTIVE"
    assert all(r.decision == "INCONCLUSIVE" for r in desc["results"].values())


def test_bound_differences():
    worst, best = S.bound_differences({C.GROUP_HIGH: (8, 4), C.GROUP_ZERO: (10, 5)},
                                      {C.GROUP_HIGH: 2, C.GROUP_ZERO: 0})
    assert best == Fraction(6, 10) - Fraction(5, 10)
    assert worst == Fraction(4, 10) - Fraction(5, 10)


def test_clopper_pearson_upper():
    assert S.clopper_pearson_upper(0, 10) == pytest.approx(1 - 0.05 ** 0.1, abs=1e-9)
    assert S.clopper_pearson_upper(10, 10) == 1.0
    x, n = 520, 10_000
    u = S.clopper_pearson_upper(x, n)
    def logpmf(k):
        return (math.lgamma(n + 1) - math.lgamma(k + 1) - math.lgamma(n - k + 1)
                + k * math.log(u) + (n - k) * math.log1p(-u))
    tail = math.fsum(math.exp(logpmf(k)) for k in range(x + 1))
    assert tail == pytest.approx(0.05, abs=1e-6)


def test_stepdown_ties_at_critical_value_do_not_reject():
    # 39 replicates: n_a = floor(0.05*40) = 2, so c = second largest max = 3.0
    base = [float(v % 4) for v in range(37)] + [3.0, 5.0]
    tstar = {q: list(base) for q in C.QUESTIONS}
    t = {"B1": 3.0, "B2": 0.5, "B3": -0.5}
    dec, adj, crits = S.stepdown_maxt(C.QUESTIONS, t, tstar)
    assert crits[0] == 3.0
    assert dec["B1"][0] is False
    assert all(dec[q][0] == (adj[q] <= C.ALPHA) for q in C.QUESTIONS)
    t["B1"] = 3.0000001
    dec, adj, _ = S.stepdown_maxt(C.QUESTIONS, t, tstar)
    assert dec["B1"][0] is True and adj["B1"] <= C.ALPHA


def _sparse_days(t_len=100, k=4):
    """Each (question, group) slot lives on its own k days; everything else empty.

    With block length 1 a slot is absent from a replicate with probability
    about (1 - k/T)^T, so each question is individually valid in ~97% of
    replicates but all three together only in ~90%.
    """
    acc = [dict() for _ in range(t_len)]
    day = 0
    for q in C.QUESTIONS:
        for g in (C.GROUP_HIGH, C.GROUP_ZERO):
            for _ in range(k):
                acc[day][(q, g)] = (10, 3 + (day % 4))
                day += 1
    return [S.make_day(a) for a in acc]


def test_common_rate_checked_on_whole_provisional_family_not_per_question():
    days = _sparse_days()
    res = S.evaluate(days, {q: True for q in C.QUESTIONS}, replicates=2000, block_len=1)
    bs = res["bootstrap"]
    assert all(bs.valid_rate[q] >= C.MIN_VALID_REPLICATE_RATE for q in C.QUESTIONS)
    assert bs.common_rate < C.MIN_VALID_REPLICATE_RATE
    assert res["procedure_used"] == "NONE"
    assert all(r.reason == "COMMON_VALID_REPLICATES" and r.decision == "INCONCLUSIVE"
               for r in res["results"].values())


def test_common_set_built_only_from_provisional_family():
    days = _sparse_days()
    res = S.evaluate(days, {"B1": True, "B2": False, "B3": False}, replicates=2000,
                     block_len=1)
    assert res["bootstrap"].questions == ("B1",)
    assert res["bootstrap"].common_rate >= C.MIN_VALID_REPLICATE_RATE
    assert res["procedure_used"] == "BONFERRONI"
    assert res["results"]["B1"].reason is None
    assert res["results"]["B2"].reason == "PRECONDITION"


def test_common_rate_decision_does_not_depend_on_outcomes():
    days = _sparse_days()
    flipped = [tuple(v if j % 2 == 0 else 0 for j, v in enumerate(d)) for d in days]
    a = S.evaluate(days, {q: True for q in C.QUESTIONS}, replicates=2000, block_len=1)
    b = S.evaluate(flipped, {q: True for q in C.QUESTIONS}, replicates=2000, block_len=1)
    assert a["bootstrap"].common == b["bootstrap"].common
    assert [r.reason for r in a["results"].values()] == [r.reason for r in b["results"].values()]


def test_zero_spread_question_dropped_then_common_set_rebuilt():
    rng = random.Random(11)
    samples = [s for s in _random_samples(rng, 120, 3000, effect=0.3)]
    samples = [(d, q, g, 0 if q == "B3" else e) for d, q, g, e in samples]
    days = _days_from_samples(samples, 120)
    res = S.evaluate(days, {q: True for q in C.QUESTIONS}, replicates=400)
    assert res["results"]["B3"].reason == "ZERO_SPREAD"
    assert res["bootstrap"].questions == ("B1", "B2")
    assert res["procedure_used"] == "BONFERRONI"
    assert res["results"]["B1"].decision == "SUPPORTED"


def test_one_question_low_validity_makes_whole_family_inconclusive():
    # B3 lives on 2 days per group (individually invalid often); B1, B2 are dense.
    acc = [dict() for _ in range(100)]
    for d in range(100):
        for q in ("B1", "B2"):
            for g in (C.GROUP_HIGH, C.GROUP_ZERO):
                acc[d][(q, g)] = (5, 2)
    for d, g in ((0, C.GROUP_HIGH), (1, C.GROUP_HIGH), (2, C.GROUP_ZERO), (3, C.GROUP_ZERO)):
        acc[d][("B3", g)] = (10, 4)
    days = [S.make_day(a) for a in acc]
    res = S.evaluate(days, {q: True for q in C.QUESTIONS}, replicates=1000, block_len=1)
    assert res["bootstrap"].valid_rate["B1"] == 1
    assert res["bootstrap"].valid_rate["B3"] < C.MIN_VALID_REPLICATE_RATE
    # not "drop B3 and test the rest": the provisional family as a whole fails
    assert all(r.reason == "COMMON_VALID_REPLICATES" for r in res["results"].values())


# --- r3: fixed bootstrap draws across family reductions -----------------------

def _zero_spread_days(zero_questions):
    rng = random.Random(11)
    samples = _random_samples(rng, 120, 3000, effect=0.3)
    samples = [(d, q, g, 0 if q in zero_questions else e) for d, q, g, e in samples]
    return _days_from_samples(samples, 120)


def test_draws_created_once_and_reused_when_questions_are_dropped(monkeypatch):
    calls = []
    real = S.draw

    def counting(*a, **k):
        d = real(*a, **k)
        calls.append(d)
        return d

    monkeypatch.setattr(S, "draw", counting)
    days = _zero_spread_days({"B2", "B3"})
    res = S.evaluate(days, {q: True for q in C.QUESTIONS}, replicates=300)
    assert len(calls) == 1
    bs = res["bootstrap"]
    assert bs.draws is calls[0]
    assert bs.replicates == 300 and len(bs.draws.totals) == 300
    assert bs.questions == ("B1",)
    assert res["results"]["B2"].reason == res["results"]["B3"].reason == "ZERO_SPREAD"
    assert res["procedure_used"] == "BONFERRONI"


def test_common_set_of_subfamily_contains_parent_common_set():
    rng = random.Random(21)
    for case in range(40):
        t_len = rng.randrange(10, 60)
        days = _days_from_samples(_random_samples(rng, t_len, rng.randrange(20, 200)), t_len)
        dr = S.draw(days, seed=case, replicates=200, block_len=rng.choice((1, 5, 20)))
        full = S.common_set(dr, C.QUESTIONS)
        for sub in (("B1", "B2"), ("B1", "B3"), ("B2", "B3"), ("B1",), ("B2",), ("B3",)):
            part = S.common_set(dr, sub)
            assert set(full.common) <= set(part.common)
            assert part.common_rate >= full.common_rate
            assert part.replicates == full.replicates == 200


def test_reduction_that_shrinks_common_set_is_an_invariant_violation(monkeypatch):
    real = S.common_set
    seen = []

    def shrinking(draws, qs):
        bs = real(draws, qs)
        seen.append(bs)
        if len(seen) > 1:      # simulate a bug: drop a replicate after the reduction
            bs.common = bs.common[1:]
        return bs

    monkeypatch.setattr(S, "common_set", shrinking)
    with pytest.raises(S.InvariantViolation):
        S.evaluate(_zero_spread_days({"B3"}), {q: True for q in C.QUESTIONS}, replicates=300)


def test_reduction_check_rejects_new_draws_or_changed_B():
    days = _zero_spread_days(set())
    d1 = S.draw(days, replicates=100)
    d2 = S.draw(days, replicates=100)          # equal content, different draw object
    with pytest.raises(S.InvariantViolation):
        S._check_reduction(S.common_set(d1, C.QUESTIONS), S.common_set(d2, ("B1", "B2")))
    d3 = S.draw(days, replicates=99)
    with pytest.raises(S.InvariantViolation):
        S._check_reduction(S.common_set(d1, C.QUESTIONS), S.common_set(d3, ("B1", "B2")))
    S._check_reduction(S.common_set(d1, C.QUESTIONS), S.common_set(d1, ("B1", "B2")))


# --- r4: integrity of fixed draws ------------------------------------------------
import dataclasses
import re as _re

_ALLOWED_INVARIANT_MESSAGES = {
    "bootstrap draws changed after creation",
    "bootstrap draws must be tuples of ints",
    "reduced family must reuse the same bootstrap draws",
    "reduced family must be a subset of the previous family",
    "common set of a reduced family must contain the previous one",
    "common valid rate fell below 0.95 after a reduction",
    "d* of a shared replicate changed after a reduction",
    "a question with positive spread lost it after a reduction",
    "bootstrap draws do not match the requested parameters",
}


def test_draws_are_immutable_and_changes_are_detected():
    dr = S.draw(_zero_spread_days(set()), replicates=50)
    assert isinstance(dr.totals, tuple)
    assert all(isinstance(t, tuple) and all(type(v) is int for v in t) for t in dr.totals)
    assert len(dr.totals) == 50 and all(len(t) == 2 * len(S.SLOTS) for t in dr.totals)
    with pytest.raises(dataclasses.FrozenInstanceError):
        dr.totals = ()
    with pytest.raises(TypeError):
        dr.totals[0][0] = 99          # tuples cannot be assigned
    fp = dr.fingerprint
    S.common_set(dr, C.QUESTIONS)
    S.common_set(dr, ("B1",))
    assert dr.fingerprint == fp
    dr.verify()
    tampered = list(dr.totals)
    tampered[0] = tuple(v + 1 for v in tampered[0])
    object.__setattr__(dr, "totals", tuple(tampered))   # deliberate bypass of frozen
    with pytest.raises(S.InvariantViolation):
        S.common_set(dr, C.QUESTIONS)


def test_evaluate_leaves_draws_unchanged(monkeypatch):
    made = []
    real = S.draw
    monkeypatch.setattr(S, "draw", lambda *a, **k: made.append(real(*a, **k)) or made[-1])
    S.evaluate(_zero_spread_days({"B3"}), {q: True for q in C.QUESTIONS}, replicates=200)
    (dr,) = made
    dr.verify()


def test_positive_spread_and_shared_dstar_preserved_under_reduction():
    rng = random.Random(31)
    checked = 0
    for case in range(40):
        t_len = rng.randrange(10, 60)
        days = _days_from_samples(_random_samples(rng, t_len, rng.randrange(20, 200)), t_len)
        dr = S.draw(days, seed=case, replicates=200, block_len=rng.choice((1, 5, 20)))
        full = S.common_set(dr, C.QUESTIONS)
        for sub in (("B1", "B2"), ("B1",), ("B3",)):
            part = S.common_set(dr, sub)
            pos = {b: i for i, b in enumerate(part.common)}
            for q in sub:
                assert [part.dstar[q][pos[b]] for b in full.common] == full.dstar[q]
                if S.sample_sd(full.dstar[q]) > 0:
                    assert S.sample_sd(part.dstar[q]) > 0
                    checked += 1
    assert checked > 50


def test_invariant_violation_stops_evaluation_without_results_or_data(monkeypatch):
    real = S.common_set
    calls = []

    def bad(draws, qs):
        bs = real(draws, qs)
        calls.append(1)
        if len(calls) > 1:
            q = bs.questions[0]
            bs.dstar[q] = [x + 0.25 for x in bs.dstar[q]]   # simulate a corrupted d*
        return bs

    monkeypatch.setattr(S, "common_set", bad)
    out = None
    with pytest.raises(S.InvariantViolation) as exc:
        out = S.evaluate(_zero_spread_days({"B3"}), {q: True for q in C.QUESTIONS},
                         replicates=200)
    assert out is None                         # nothing returned, nothing to print
    assert str(exc.value) in _ALLOWED_INVARIANT_MESSAGES
    assert not _re.search(r"\d\.\d", str(exc.value))


def test_all_invariant_messages_are_fixed_text():
    import inspect
    src = inspect.getsource(S)
    found = set(_re.findall(r'InvariantViolation\("([^"]+)"\)', src))
    assert found == _ALLOWED_INVARIANT_MESSAGES


# --- r4 code verification: fingerprint input validation --------------------------

def _good_draw_args():
    dr = S.draw(_zero_spread_days(set()), replicates=5)
    return dr.seed, dr.replicates, dr.block_len, dr.t_len, dr.totals


@pytest.mark.parametrize("mutate", [
    lambda a: (str(a[0]),) + a[1:],                       # seed as text
    lambda a: (True,) + a[1:],                            # bool, not int
    lambda a: a[:1] + (a[1] + 1,) + a[2:],               # B != number of totals
    lambda a: a[:4] + (list(a[4]),),                      # totals not a tuple
    lambda a: a[:4] + (a[4][:-1],),                       # too few replicates
    lambda a: a[:4] + ((a[4][0][:-1],) + a[4][1:],),      # 11 ints, not 12
    lambda a: a[:4] + ((a[4][0] + (0,),) + a[4][1:],),    # 13 ints
    lambda a: a[:4] + ((list(a[4][0]),) + a[4][1:],),     # inner list
    lambda a: a[:4] + (((True,) + a[4][0][1:],) + a[4][1:],),   # bool element
    lambda a: a[:4] + (((-1,) + a[4][0][1:],) + a[4][1:],),     # negative count
    lambda a: a[:4] + (((0, 1) + a[4][0][2:],) + a[4][1:],),    # e > n
    lambda a: a[:4] + (((float(a[4][0][0]),) + a[4][0][1:],) + a[4][1:],),  # float
])
def test_fingerprint_rejects_bad_shapes_and_types(mutate):
    with pytest.raises(S.InvariantViolation):
        S._draws_fingerprint(*mutate(_good_draw_args()))


def test_fingerprint_is_deterministic_and_covers_every_field_and_integer():
    args = _good_draw_args()
    fp = S._draws_fingerprint(*args)
    assert fp == S._draws_fingerprint(*args)
    assert S._draws_fingerprint(args[0] + 1, *args[1:]) != fp
    assert S._draws_fingerprint(args[0], args[1], args[2] + 1, *args[3:]) != fp
    assert S._draws_fingerprint(*args[:3], args[3] + 1, args[4]) != fp
    totals = args[4]
    for k in range(2 * len(S.SLOTS)):
        row = list(totals[0])
        row[k] += 1
        if k % 2 == 1 and row[k] > row[k - 1]:
            row[k - 1] += 1          # keep e <= n so only the hash can catch it
        changed = (tuple(row),) + totals[1:]
        assert S._draws_fingerprint(*args[:4], changed) != fp
    # B is covered through len(totals); a different B with matching totals differs too
    fewer = totals[:-1]
    assert S._draws_fingerprint(args[0], args[1] - 1, args[2], args[3], fewer) != fp


# ---------------------------------------------------------------- G1 remainder: §4.1 conditions 1–4

def _pre_days(n_days, per_day, t_len=None):
    t_len = t_len or n_days
    day = S.make_day({slot: (per_day, 0) for slot in S.SLOTS})
    empty = S.make_day({})
    return [day] * n_days + [empty] * (t_len - n_days)


def test_preconditions_pass_and_reasons_in_order():
    from src.gateb.stats import preconditions
    ok = preconditions(_pre_days(10, 3, 100), {})
    assert all(ok[q] == (True, None) for q in ("B1", "B2", "B3"))
    assert preconditions(_pre_days(10, 2, 100), {})["B1"] == (False, "MIN_OBSERVED")
    assert preconditions(_pre_days(5, 6, 100), {})["B1"] == (False, "MIN_ENTRY_DAYS")
    assert preconditions(_pre_days(10, 3, 99), {})["B1"] == (False, "MIN_T")
    # 30 observed + 4 excluded: 4/34 > 0.10 ; 3/33 ≤ 0.10
    res = preconditions(_pre_days(10, 3, 100), {("B3", "L0"): 4, ("B2", "GE2"): 3})
    assert res["B3"] == (False, "EXCLUSION_RATE") and res["B2"] == (True, None)
    assert res["B1"] == (True, None)


def test_preconditions_reject_bad_exclusion_input():
    from src.gateb.stats import preconditions
    with pytest.raises(ValueError):
        preconditions(_pre_days(10, 3, 100), {("B1", "L1"): 1})
    with pytest.raises(ValueError):
        preconditions(_pre_days(10, 3, 100), {("B1", "L0"): -1})
