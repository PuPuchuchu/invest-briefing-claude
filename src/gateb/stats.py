"""Gate B statistics (pre-registration §4–§6), standard library only.

Input is day-aggregated integer counts: for every trading day of the time
axis and every (question, group) pair, the number of eligible observed
samples whose entry day is that day (n) and how many of them had the event
(e). A bootstrap replicate is the sum of the counts of the resampled days,
which equals resampling the per-day sample bundles (§5.1).

No price, return or dividend value ever enters this module.
"""
from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Mapping, Optional, Sequence

from . import constants as C
from .rng import circular_block_indices

GROUPS = (C.GROUP_HIGH, C.GROUP_ZERO)
SLOTS = tuple((q, g) for q in C.QUESTIONS for g in GROUPS)
_SLOT_INDEX = {s: i for i, s in enumerate(SLOTS)}

# A day is a tuple of 2*len(SLOTS) ints: (n, e) per slot, in SLOTS order.
Day = tuple


def make_day(counts: Mapping[tuple, tuple]) -> Day:
    """Build a day vector from {(question, group): (n, e)}; missing = (0, 0)."""
    out = [0] * (2 * len(SLOTS))
    for (q, g), (n, e) in counts.items():
        if (q, g) not in _SLOT_INDEX:
            raise ValueError(f"unknown slot {(q, g)}")
        if not (isinstance(n, int) and isinstance(e, int)) or n < 0 or e < 0 or e > n:
            raise ValueError("counts must be ints with 0 <= e <= n")
        i = _SLOT_INDEX[(q, g)]
        out[2 * i] = n
        out[2 * i + 1] = e
    return tuple(out)


def sum_days(days: Sequence[Day], idx: Optional[Sequence[int]] = None) -> list[int]:
    width = 2 * len(SLOTS)
    tot = [0] * width
    it = (days[i] for i in idx) if idx is not None else iter(days)
    for d in it:
        for j in range(width):
            tot[j] += d[j]
    return tot


def _ne(tot: Sequence[int], q: str, g: str) -> tuple[int, int]:
    i = _SLOT_INDEX[(q, g)]
    return tot[2 * i], tot[2 * i + 1]


def diff_fraction(tot: Sequence[int], q: str) -> Optional[Fraction]:
    """d_q = e_GE2/n_GE2 - e_L0/n_L0 exactly; None if a group is empty."""
    n1, e1 = _ne(tot, q, C.GROUP_HIGH)
    n0, e0 = _ne(tot, q, C.GROUP_ZERO)
    if n1 == 0 or n0 == 0:
        return None
    return Fraction(e1, n1) - Fraction(e0, n0)


def diff_float(tot: Sequence[int], q: str) -> Optional[float]:
    n1, e1 = _ne(tot, q, C.GROUP_HIGH)
    n0, e0 = _ne(tot, q, C.GROUP_ZERO)
    if n1 == 0 or n0 == 0:
        return None
    return e1 / n1 - e0 / n0


def group_valid(tot: Sequence[int], q: str) -> bool:
    return _ne(tot, q, C.GROUP_HIGH)[0] > 0 and _ne(tot, q, C.GROUP_ZERO)[0] > 0


# --------------------------------------------------------------------------
# Bootstrap


class InvariantViolation(RuntimeError):
    """Internal invariant broken (an implementation error, not a statistical result)."""


@dataclass(frozen=True)
class Draws:
    """The B resampled day paths, drawn once and reused for every family (§5.2).

    totals[b] is replicate b's resampled day path reduced to what every later
    step needs: for each (question, group) slot in SLOTS order, the pair
    (n, e) = (number of eligible samples, number with the event) summed over the
    days drawn in that replicate, counting a day once per time it was drawn.
    Validity (n > 0 in both groups) and d* (difference of e/n) depend only on
    these sums, so the common set of any family can be recomputed from them.

    Immutability: totals is a tuple of tuples of Python ints (no mutable
    containers, no numpy arrays) and the dataclass is frozen. `fingerprint` is a
    sha256 over every field, re-verified before every reuse. It detects
    accidental change; it is not a protection against deliberate forgery.
    """
    seed: int
    replicates: int
    block_len: int
    t_len: int
    totals: tuple
    fingerprint: str

    def verify(self) -> None:
        if _draws_fingerprint(self.seed, self.replicates, self.block_len, self.t_len,
                              self.totals) != self.fingerprint:
            raise InvariantViolation("bootstrap draws changed after creation")


_FP_VERSION = "gateb-draws-v1"
_WIDTH = 2 * len(SLOTS)


def _is_int(v) -> bool:
    return type(v) is int          # excludes bool and int subclasses


def _draws_fingerprint(seed, replicates, block_len, t_len, totals) -> str:
    """sha256 over a fixed, unambiguous serialisation of all Draws fields.

    Also validates shape and types: four int parameters (B, L, T > 0, seed >= 0),
    totals a tuple of exactly B tuples, each exactly 12 non-negative ints with
    e <= n per (n, e) pair. Anything else raises InvariantViolation.
    """
    if not all(_is_int(v) for v in (seed, replicates, block_len, t_len)):
        raise InvariantViolation("bootstrap draws must be tuples of ints")
    if seed < 0 or replicates <= 0 or block_len <= 0 or t_len <= 0:
        raise InvariantViolation("bootstrap draws must be tuples of ints")
    if not isinstance(totals, tuple) or len(totals) != replicates:
        raise InvariantViolation("bootstrap draws must be tuples of ints")
    h = hashlib.sha256()
    h.update(f"{_FP_VERSION}|seed={seed}|B={replicates}|L={block_len}|T={t_len}"
             f"|W={_WIDTH}|".encode("ascii"))
    for tot in totals:
        if (not isinstance(tot, tuple) or len(tot) != _WIDTH
                or not all(_is_int(v) and v >= 0 for v in tot)
                or any(tot[k + 1] > tot[k] for k in range(0, _WIDTH, 2))):
            raise InvariantViolation("bootstrap draws must be tuples of ints")
        h.update((",".join(map(str, tot)) + ";").encode("ascii"))
    return h.hexdigest()


def draw(days: Sequence[Day], *, seed: int = C.BOOTSTRAP_SEED,
         replicates: int = C.REPLICATES, block_len: int = C.BLOCK_LENGTH) -> Draws:
    """Circular moving-block resampling of the day axis, B replicates."""
    t_len = len(days)
    if t_len == 0:
        raise ValueError("empty time axis")
    totals = tuple(tuple(sum_days(days, circular_block_indices(seed, b, t_len, block_len)))
                   for b in range(replicates))
    return Draws(seed, replicates, block_len, t_len, totals,
                 _draws_fingerprint(seed, replicates, block_len, t_len, totals))


@dataclass
class Bootstrap:
    draws: Draws                # the fixed replicate paths this set was taken from
    questions: tuple            # family the common set was built for
    replicates: int             # B (always draws.replicates)
    common: list                # replicate numbers valid for every question in the family
    dstar: dict                 # q -> list of d* over the common set
    valid_rate: dict            # q -> individual valid rate (report only)
    common_rate: Fraction       # N / B


def common_set(draws: Draws, questions: Sequence[str]) -> Bootstrap:
    """Validity mask and d* for a family over fixed draws (v6.1 common set).

    Read-only on `draws` (verified before use)."""
    draws.verify()
    qs = tuple(questions)
    common: list[int] = []
    dstar: dict = {q: [] for q in qs}
    valid_count = {q: 0 for q in qs}
    for b, tot in enumerate(draws.totals):
        ok_all = True
        for q in qs:
            if group_valid(tot, q):
                valid_count[q] += 1
            else:
                ok_all = False
        if ok_all:
            common.append(b)
            for q in qs:
                dstar[q].append(diff_float(tot, q))
    return Bootstrap(
        draws=draws, questions=qs, replicates=draws.replicates, common=common, dstar=dstar,
        valid_rate={q: Fraction(valid_count[q], draws.replicates) for q in qs},
        common_rate=Fraction(len(common), draws.replicates))


def bootstrap(days: Sequence[Day], questions: Sequence[str], *,
              seed: int = C.BOOTSTRAP_SEED, replicates: int = C.REPLICATES,
              block_len: int = C.BLOCK_LENGTH) -> Bootstrap:
    """Convenience: draw once and take the common set for one family."""
    return common_set(draw(days, seed=seed, replicates=replicates, block_len=block_len),
                      questions)


def sample_sd(xs: Sequence[float]) -> float:
    n = len(xs)
    if n < 2:
        return 0.0
    m = math.fsum(xs) / n
    return math.sqrt(math.fsum((x - m) ** 2 for x in xs) / (n - 1))


# --------------------------------------------------------------------------
# Critical values and p-values (§6.1)


def critical_value(values: Sequence[float], a: Fraction) -> float:
    """c(a): the n_a-th largest value, n_a = floor(a*(N+1)); +inf if n_a = 0."""
    a = Fraction(a)
    n = len(values)
    n_a = math.floor(a * (n + 1))
    if n_a < 1:
        return math.inf
    if n_a > n:
        n_a = n
    return sorted(values, reverse=True)[n_a - 1]


def p_value(values: Sequence[float], t_abs: float) -> Fraction:
    """p = (1 + #{M >= |t|}) / (N + 1)."""
    return Fraction(1 + sum(1 for v in values if v >= t_abs), len(values) + 1)


# --------------------------------------------------------------------------
# Test procedures (§6.2–6.5)


@dataclass
class QuestionResult:
    question: str
    testable: bool
    reason: Optional[str] = None
    d_hat: Optional[Fraction] = None
    sigma: Optional[float] = None
    t: Optional[float] = None
    rejected: bool = False
    step: Optional[int] = None
    crit: Optional[float] = None          # critical value of the rejection (or last) step
    adjusted_p: Optional[Fraction] = None
    decision: str = "INCONCLUSIVE"
    intervals: dict = field(default_factory=dict)
    downgrade: Optional[str] = None


def _t_stats(d_hat: Mapping[str, Fraction], bs: Bootstrap):
    sig = {q: sample_sd(bs.dstar[q]) for q in bs.questions}
    t = {q: float(d_hat[q]) / sig[q] if sig[q] > 0 else None for q in bs.questions}
    tstar = {q: ([(x - float(d_hat[q])) / sig[q] for x in bs.dstar[q]] if sig[q] > 0 else None)
             for q in bs.questions}
    return sig, t, tstar


def _order(qs: Sequence[str], key) -> list[str]:
    rank = {q: i for i, q in enumerate(C.QUESTIONS)}
    return sorted(qs, key=lambda q: (key(q), rank[q]))


def stepdown_maxt(qs: Sequence[str], t: Mapping[str, float],
                  tstar: Mapping[str, Sequence[float]], alpha: Fraction = C.ALPHA):
    """Romano–Wolf step-down on a common replicate set (§6.2).

    Returns {q: (rejected, step, crit)} and adjusted p-values {q: Fraction}.
    """
    order = _order(qs, lambda q: -abs(t[q]))
    n_rep = len(tstar[order[0]])
    remaining = list(order)
    out = {}
    crits = []
    step = 0
    while remaining:
        step += 1
        m = [max(abs(tstar[q][b]) for q in remaining) for b in range(n_rep)]
        c = critical_value(m, alpha)
        crits.append(c)
        rej = [q for q in remaining if abs(t[q]) > c]
        if not rej:
            for q in remaining:
                out[q] = (False, step, c)
            break
        for q in rej:
            out[q] = (True, step, c)
        remaining = [q for q in remaining if q not in rej]
    # adjusted p-values on the same common set
    adj = {}
    running = Fraction(0)
    for i, q in enumerate(order):
        tail = order[i:]
        m = [max(abs(tstar[r][b]) for r in tail) for b in range(n_rep)]
        p = p_value(m, abs(t[q]))
        running = max(running, p)
        adj[q] = running
    return out, adj, crits


def holm(qs: Sequence[str], t: Mapping[str, float], tstar: Mapping[str, Sequence[float]],
         alpha: Fraction = C.ALPHA, family: int = C.FAMILY_SIZE):
    """Holm on marginal null-centred p-values (§6.5); family size fixed at 3."""
    absvals = {q: [abs(x) for x in tstar[q]] for q in qs}
    p = {q: p_value(absvals[q], abs(t[q])) for q in qs}
    order = _order(qs, lambda q: p[q])
    out = {}
    stopped = False
    for j, q in enumerate(order, start=1):
        a = alpha / (family - j + 1)
        c = critical_value(absvals[q], a)
        if not stopped and abs(t[q]) > c:
            out[q] = (True, j, c)
        else:
            stopped = True
            out[q] = (False, j, c)
    adj = {}
    running = Fraction(0)
    for j, q in enumerate(order, start=1):
        running = max(running, min(Fraction(1), (family - j + 1) * p[q]))
        adj[q] = running
    return out, adj


def bonferroni(qs: Sequence[str], t: Mapping[str, float], tstar: Mapping[str, Sequence[float]],
               alpha: Fraction = C.ALPHA, family: int = C.FAMILY_SIZE):
    a = alpha / family
    out, adj = {}, {}
    for q in qs:
        absvals = [abs(x) for x in tstar[q]]
        c = critical_value(absvals, a)
        out[q] = (abs(t[q]) > c, 1, c)
        adj[q] = min(Fraction(1), family * p_value(absvals, abs(t[q])))
    return out, adj


def _check_reduction(prev: Bootstrap, cur: Bootstrap) -> None:
    """Removing questions over the same draws can only enlarge the common set.

    A violation means an implementation error, never a statistical outcome, so
    it raises instead of returning an INCONCLUSIVE result.
    """
    if cur.draws is not prev.draws or cur.replicates != prev.replicates:
        raise InvariantViolation("reduced family must reuse the same bootstrap draws")
    if not set(cur.questions) <= set(prev.questions):
        raise InvariantViolation("reduced family must be a subset of the previous family")
    if not set(prev.common) <= set(cur.common):
        raise InvariantViolation("common set of a reduced family must contain the previous one")
    if cur.common_rate < C.MIN_VALID_REPLICATE_RATE:
        raise InvariantViolation("common valid rate fell below 0.95 after a reduction")
    pos = {b: i for i, b in enumerate(cur.common)}
    for q in cur.questions:
        if any(cur.dstar[q][pos[b]] != prev.dstar[q][i] for i, b in enumerate(prev.common)):
            raise InvariantViolation("d* of a shared replicate changed after a reduction")
        if sample_sd(prev.dstar[q]) > 0 and not sample_sd(cur.dstar[q]) > 0:
            raise InvariantViolation("a question with positive spread lost it after a reduction")


def preconditions(days: Sequence[Day], excluded: Mapping[tuple, int],
                  t_len: Optional[int] = None) -> dict:
    """§4.1 conditions 1–4 per question, from counts only (no outcomes).

    days: the observed (non-excluded) samples per entry day, as day vectors.
    excluded: {(question, group): number of excluded samples} (§4.1-4 numerator;
    the denominator is observed + excluded in that question and group).
    Returns {q: (testable, reason or None)}; the first failing condition is the
    reason: MIN_OBSERVED, MIN_ENTRY_DAYS, MIN_T, EXCLUSION_RATE.
    """
    t_len = len(days) if t_len is None else t_len
    for k, x in excluded.items():
        if k not in _SLOT_INDEX or not (type(x) is int and x >= 0):
            raise ValueError("excluded counts must be non-negative ints per known slot")
    tot = sum_days(days) if days else [0] * _WIDTH
    out = {}
    for q in C.QUESTIONS:
        n_obs = {g: _ne(tot, q, g)[0] for g in GROUPS}
        n_days = {g: sum(1 for d in days if d[2 * _SLOT_INDEX[(q, g)]] > 0) for g in GROUPS}
        x = {g: excluded.get((q, g), 0) for g in GROUPS}
        if any(n_obs[g] < C.MIN_OBSERVED_PER_GROUP for g in GROUPS):
            reason = "MIN_OBSERVED"
        elif any(n_days[g] < C.MIN_DISTINCT_ENTRY_DAYS for g in GROUPS):
            reason = "MIN_ENTRY_DAYS"
        elif t_len < C.MIN_T:
            reason = "MIN_T"
        elif any(x[g] and Fraction(x[g], n_obs[g] + x[g]) > C.MAX_EXCLUSION_RATE
                 for g in GROUPS):
            reason = "EXCLUSION_RATE"
        else:
            reason = None
        out[q] = (reason is None, reason)
    return out


PROCEDURES = ("MAXT", "HOLM", "BONFERRONI", "DESCRIPTIVE")


def evaluate(days: Sequence[Day], testable_pre: Mapping[str, bool], *,
             procedure: str = "MAXT", seed: int = C.BOOTSTRAP_SEED,
             replicates: int = C.REPLICATES, block_len: int = C.BLOCK_LENGTH,
             alpha: Fraction = C.ALPHA, draw_fn=None) -> dict:
    """Run §4.1 conditions 5–6, the chosen procedure and §4.2 width downgrade.

    `testable_pre` carries conditions 1–4 (computed by the caller from counts,
    without outcomes, e.g. with `preconditions`). `procedure` comes from the
    validated calibration result.

    `draw_fn` (default: `draw`) builds the bootstrap draws. The simulation passes
    the numpy implementation `sim.fast_draw`, which must return the identical
    `Draws` (tested for equality, fingerprint included). Whatever it returns is
    checked here: it must be a `Draws` with this call's seed, B, L and T and a
    valid fingerprint, otherwise InvariantViolation.
    """
    if procedure not in PROCEDURES:
        raise ValueError(f"unknown procedure {procedure}")
    if draw_fn is None:
        draw_fn = draw
    tot = sum_days(days)
    res = {q: QuestionResult(q, bool(testable_pre.get(q, False))) for q in C.QUESTIONS}
    for q in C.QUESTIONS:
        if not res[q].testable:
            res[q].reason = "PRECONDITION"
        res[q].d_hat = diff_fraction(tot, q)

    def live():
        return [q for q in C.QUESTIONS if res[q].testable]

    # Condition 5 (§4.1-5, §5.2): one common valid-replicate set over the whole
    # provisional family (conditions 1–4). Individual valid rates are reported
    # only; they never replace the common-rate check.
    bs = None
    if live():
        draws = draw_fn(days, seed=seed, replicates=replicates, block_len=block_len)
        if (not isinstance(draws, Draws) or draws.seed != seed
                or draws.replicates != replicates or draws.block_len != block_len
                or draws.t_len != len(days)):
            raise InvariantViolation("bootstrap draws do not match the requested parameters")
        bs = common_set(draws, live())
        if bs.common_rate < C.MIN_VALID_REPLICATE_RATE:
            for q in live():
                res[q].testable, res[q].reason = False, "COMMON_VALID_REPLICATES"
    qs = live()
    if not qs:
        return {"results": res, "procedure_used": "NONE", "bootstrap": bs}
    if procedure == "DESCRIPTIVE":
        return {"results": res, "procedure_used": "DESCRIPTIVE", "bootstrap": bs}

    # Condition 6 on the common set; if a question drops, rebuild the common set
    # over the remaining questions and re-check (removal only relaxes validity).
    # One pass suffices: the reduced common set contains the previous one, and the
    # d* of shared replicates are unchanged, so a question with σ̂ > 0 keeps σ̂ > 0.
    # That property is checked, not assumed (_check_reduction).
    sig, t, tstar = _t_stats({q: res[q].d_hat for q in qs}, bs)
    zero = [q for q in qs if not sig[q] > 0]
    if zero:
        for q in zero:
            res[q].testable, res[q].reason = False, "ZERO_SPREAD"
        qs = live()
        if not qs:
            return {"results": res, "procedure_used": "NONE", "bootstrap": bs}
        prev = bs
        bs = common_set(draws, qs)       # same draws, validity mask recomputed
        _check_reduction(prev, bs)
        sig, t, tstar = _t_stats({q: res[q].d_hat for q in qs}, bs)
    proc = "BONFERRONI" if len(qs) < C.FAMILY_SIZE else procedure

    if proc == "MAXT":
        dec, adj, crits = stepdown_maxt(qs, t, tstar, alpha)
        c_first, c_last = crits[0], crits[-1]
    elif proc == "HOLM":
        dec, adj = holm(qs, t, tstar, alpha)
        c_first = c_last = None
    else:
        dec, adj = bonferroni(qs, t, tstar, alpha)
        c_first = c_last = None

    for q in qs:
        r = res[q]
        r.sigma, r.t = sig[q], t[q]
        r.rejected, r.step, r.crit = dec[q]
        r.adjusted_p = adj[q]
        d = float(r.d_hat)
        if r.rejected:
            r.decision = "SUPPORTED" if d > 0 else "NOT_SUPPORTED"
            r.intervals["step_reference"] = (d - r.crit * sig[q], d + r.crit * sig[q])
        else:
            ref = c_last if c_last is not None else r.crit
            r.intervals["last_step_reference"] = (d - ref * sig[q], d + ref * sig[q])
        if c_first is not None:
            r.intervals["single_step_simultaneous"] = (d - c_first * sig[q], d + c_first * sig[q])
        cm = critical_value([abs(x) for x in tstar[q]], Fraction(5, 100))
        lo, hi = d - cm * sig[q], d + cm * sig[q]
        r.intervals["unadjusted_95"] = (lo, hi)
        if r.rejected and (hi - lo) > float(C.MAX_CI_WIDTH):
            r.decision, r.downgrade = "INCONCLUSIVE", "IMPRECISE"
    draws.verify()
    return {"results": res, "procedure_used": proc, "common_replicates": len(bs.common),
            "replicates": bs.replicates, "bootstrap": bs}


# --------------------------------------------------------------------------
# Selection-bias bounds (§4.2)


def bound_differences(obs: Mapping[str, tuple], excluded: Mapping[str, int]) -> tuple:
    """Best/worst d with excluded samples kept in their original group.

    obs: {group: (n_observed, events)}; excluded: {group: n_excluded}.
    Best = excluded GE2 all events, excluded L0 none; worst = the reverse.
    """
    n1, e1 = obs[C.GROUP_HIGH]
    n0, e0 = obs[C.GROUP_ZERO]
    x1, x0 = excluded.get(C.GROUP_HIGH, 0), excluded.get(C.GROUP_ZERO, 0)
    if n1 + x1 == 0 or n0 + x0 == 0:
        return None, None
    best = Fraction(e1 + x1, n1 + x1) - Fraction(e0, n0 + x0)
    worst = Fraction(e1, n1 + x1) - Fraction(e0 + x0, n0 + x0)
    return worst, best


# --------------------------------------------------------------------------
# Clopper–Pearson (§7.5)


def _betacf(a: float, b: float, x: float) -> float:
    tiny, eps = 1e-300, 1e-15
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    d = 1.0 / (d if abs(d) > tiny else tiny)
    h = d
    for m in range(1, 10_000):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c
        c = c if abs(c) > tiny else tiny
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c
        c = c if abs(c) > tiny else tiny
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < eps:
            break
    return h


def betainc_reg(a: float, b: float, x: float) -> float:
    """Regularised incomplete beta I_x(a, b)."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    lbt = (math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
           + a * math.log(x) + b * math.log1p(-x))
    if x < (a + 1.0) / (a + b + 2.0):
        return math.exp(lbt) * _betacf(a, b, x) / a
    return 1.0 - math.exp(lbt) * _betacf(b, a, 1.0 - x) / b


def clopper_pearson_upper(x: int, n: int, conf: Fraction = C.SIM_CONFIDENCE) -> float:
    """One-sided upper bound: the conf-quantile of Beta(x+1, n-x); 1 if x == n."""
    if not (0 <= x <= n) or n <= 0:
        raise ValueError("need 0 <= x <= n, n > 0")
    if x == n:
        return 1.0
    target = float(conf)
    lo, hi = 0.0, 1.0
    for _ in range(200):
        mid = (lo + hi) / 2
        if betainc_reg(x + 1, n - x, mid) < target:
            lo = mid
        else:
            hi = mid
    return hi
