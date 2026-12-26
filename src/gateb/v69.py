"""Gate B v6.9 test procedures (pre-registration v6.9 final, §6.0–§6.7). Stdlib only.

Procedures (one is chosen before any real data, §6.7):
  C_MAXT  studentised step-down maxT: se from the Bartlett(L) HAC of the
          linearised influence values, recomputed on every resampled day path
  A_HOLM  marginal t_nu p-values (nu = floor(T/L) - 1), Holm on a fixed
          3-vector p' (B1, B2, B3)
  A_BONF  same p-values, Bonferroni alpha/3

Testability (§6.2): Q0 = questions passing conditions 1-4; the common valid
replicate set B(Q0) is built once and fixed for every later computation; if
N/B < 0.95 the evaluation stops (COMMON_VALID_REPLICATES). ZERO_SPREAD is
decided once on B(Q0); Q = Q0 \\ Z. Z non-empty = outcome-dependent branch.

No price, return or dividend value enters this module (day-aggregated counts only).
"""
from __future__ import annotations

import hashlib
import math
from fractions import Fraction
from typing import Callable, Mapping, Optional, Sequence

from . import constants as C
from . import stats as S
from .rng import circular_block_indices

PROCEDURES_V69 = ("C_MAXT", "A_HOLM", "A_BONF")
BRANCH_UNVERIFIED = "BRANCH_UNVERIFIED"


# --------------------------------------------------------------------------
# Student t (stdlib)


def nu_for(t_len: int, block_len: int = C.BLOCK_LENGTH) -> int:
    """nu = floor(T/L) - 1 (§6.1(ii)); empirical conservative rule."""
    nu = t_len // block_len - 1
    if nu < 1:
        raise ValueError("nu must be >= 1")
    return nu


def t_two_sided_p(t_abs: float, nu: int) -> float:
    """2(1 - F_nu(|t|)) = I_{nu/(nu+t^2)}(nu/2, 1/2)."""
    if t_abs == math.inf:
        return 0.0
    x = nu / (nu + t_abs * t_abs)
    return S.betainc_reg(nu / 2.0, 0.5, x)


def t_quantile_two_sided(a: Fraction, nu: int) -> float:
    """c with 2(1 - F_nu(c)) = a (bisection; monotone)."""
    a = float(a)
    lo, hi = 0.0, 1.0
    while t_two_sided_p(hi, nu) > a:
        hi *= 2.0
    for _ in range(200):
        mid = (lo + hi) / 2
        if t_two_sided_p(mid, nu) > a:
            lo = mid
        else:
            hi = mid
    return hi


# --------------------------------------------------------------------------
# C: influence values, integer HAC (§6.0-3)


def _slot_cols(q: str):
    i1 = S._SLOT_INDEX[(q, C.GROUP_HIGH)]
    i0 = S._SLOT_INDEX[(q, C.GROUP_ZERO)]
    return 2 * i1, 2 * i1 + 1, 2 * i0, 2 * i0 + 1


def c_stat(seq: Sequence[S.Day], q: str, block_len: int = C.BLOCK_LENGTH):
    """(d, S_W, N1, N0, zero) for one day sequence (original or resampled).

    W_t = (e1_t N1 - E1 n1_t) N0^2 - (e0_t N0 - E0 n0_t) N1^2 (exact ints);
    S_W = L sum W^2 + 2 sum_h (L-h) sum W_t W_{t+h} >= 0; zero <=> all W_t = 0.
    """
    a, b, c, d = _slot_cols(q)
    n1 = [x[a] for x in seq]
    e1 = [x[b] for x in seq]
    n0 = [x[c] for x in seq]
    e0 = [x[d] for x in seq]
    N1, E1, N0, E0 = sum(n1), sum(e1), sum(n0), sum(e0)
    if N1 == 0 or N0 == 0:
        raise S.InvariantViolation("C statistic needs both groups non-empty")
    A0, A1 = N0 * N0, N1 * N1
    W = [(e1[t] * N1 - E1 * n1[t]) * A0 - (e0[t] * N0 - E0 * n0[t]) * A1
         for t in range(len(seq))]
    zero = not any(W)
    T = len(W)
    L = block_len
    sw = L * sum(w * w for w in W)
    for h in range(1, min(L, T)):
        sw += 2 * (L - h) * sum(W[t] * W[t + h] for t in range(T - h))
    if sw < 0:
        raise S.InvariantViolation("S_W is negative")
    if (sw == 0) != zero:
        raise S.InvariantViolation("S_W zero test disagrees with W")
    return E1 / N1 - E0 / N0, sw, N1, N0, zero


def se_from(sw: int, n1: int, n0: int, block_len: int = C.BLOCK_LENGTH) -> float:
    """se = sqrt(S_W / L) / (N1^2 N0^2)."""
    return math.sqrt(sw / block_len) / (n1 * n1 * n0 * n0)


def c_boot_python(days: Sequence[S.Day], qs: Sequence[str], seed: int, block_len: int,
                  reps: Sequence[int]) -> dict:
    """Per question: lists (d*, se*, zero*) over replicates `reps` (pure Python)."""
    t_len = len(days)
    out = {q: ([], [], []) for q in qs}
    for b in reps:
        seq = [days[i] for i in circular_block_indices(seed, b, t_len, block_len)]
        for q in qs:
            dd, sw, n1, n0, z = c_stat(seq, q, block_len)
            out[q][0].append(dd)
            out[q][1].append(0.0 if z else se_from(sw, n1, n0, block_len))
            out[q][2].append(z)
    return out


# --------------------------------------------------------------------------
# A: Holm on the fixed 3-vector (§6.3)


def holm_fixed3(pvec: Mapping[str, float], alpha: Fraction = C.ALPHA) -> dict:
    """Holm on p' = (B1, B2, B3); ties broken B1 < B2 < B3; thresholds a/3, a/2, a."""
    rank = {q: i for i, q in enumerate(C.QUESTIONS)}
    order = sorted(C.QUESTIONS, key=lambda q: (pvec[q], rank[q]))
    rej = {q: False for q in C.QUESTIONS}
    for i, q in enumerate(order):
        if pvec[q] <= float(alpha) / (C.FAMILY_SIZE - i):
            rej[q] = True
        else:
            break
    return rej


# --------------------------------------------------------------------------
# Evaluation (§6.2–§6.6)


def _result(q):
    return {"question": q, "testable": False, "reason": None, "d_hat": None,
            "stat": None, "scale": None, "p": None, "rejected": False,
            "decision": "INCONCLUSIVE", "downgrade": None, "intervals": {}, "step": None}


def evaluate_v69(days: Sequence[S.Day], testable_pre: Mapping[str, bool], *, procedure: str,
                 seed: int = C.BOOTSTRAP_SEED, replicates: int = C.REPLICATES,
                 block_len: int = C.BLOCK_LENGTH, alpha: Fraction = C.ALPHA,
                 draw_fn: Optional[Callable] = None,
                 c_boot_fn: Optional[Callable] = None) -> dict:
    """One evaluation with the selected v6.9 procedure.

    `rejected` is the rejection before any downgrade (IMPRECISE,
    BRANCH_UNVERIFIED); `decision` is the final decision. Simulation error
    counts use `rejected` (conservative: downgrades only remove rejections).
    """
    if procedure not in PROCEDURES_V69:
        raise ValueError(f"unknown procedure {procedure}")
    draw_fn = draw_fn or S.draw
    c_boot_fn = c_boot_fn or c_boot_python
    res = {q: _result(q) for q in C.QUESTIONS}
    tot = S.sum_days(days)
    for q in C.QUESTIONS:
        res[q]["d_hat"] = S.diff_fraction(tot, q)
    q0 = [q for q in C.QUESTIONS if testable_pre.get(q, False)]
    out = {"results": res, "procedure": procedure, "status": None, "branch": False,
           "zero_spread": [], "q0": tuple(q0), "common": None, "replicates": replicates}
    for q in C.QUESTIONS:
        if q not in q0:
            res[q]["reason"] = "PRECONDITION"
    if not q0:                                            # §6.2-1
        out["status"] = "NO_TESTABLE_QUESTION"
        return out
    draws = draw_fn(days, seed=seed, replicates=replicates, block_len=block_len)
    if (not isinstance(draws, S.Draws) or draws.seed != seed or draws.replicates != replicates
            or draws.block_len != block_len or draws.t_len != len(days)):
        raise S.InvariantViolation("bootstrap draws do not match the requested parameters")
    bs = S.common_set(draws, q0)                          # B(Q0), fixed from here on
    out["common"] = len(bs.common)
    if bs.common_rate < C.MIN_VALID_REPLICATE_RATE:      # §6.2-2: stop at once
        for q in q0:
            res[q]["reason"] = "COMMON_VALID_REPLICATES"
        out["status"] = "COMMON_VALID_REPLICATES"
        return out
    t_len = len(days)
    a = Fraction(alpha)
    zero = []
    if procedure == "C_MAXT":
        cb = c_boot_fn(days, q0, seed, block_len, bs.common)
        obs = {q: c_stat(days, q, block_len) for q in q0}
        stat, scale, tstar = {}, {}, {}
        for q in q0:
            dd, sw, n1, n0, z = obs[q]
            if z or any(cb[q][2]):
                zero.append(q)
                continue
            se = se_from(sw, n1, n0, block_len)
            dh = float(res[q]["d_hat"])
            if len(cb[q][0]) != len(bs.common):
                raise S.InvariantViolation("bootstrap statistics do not cover B(Q0)")
            stat[q], scale[q] = dh / se, se
            tstar[q] = [(x - dh) / s for x, s in zip(cb[q][0], cb[q][1])]
    else:
        nu = nu_for(t_len, block_len)
        stat, scale, pv = {}, {}, {}
        for q in q0:
            i1 = S._SLOT_INDEX[(q, C.GROUP_HIGH)]
            i0 = S._SLOT_INDEX[(q, C.GROUP_ZERO)]
            exact = {Fraction(draws.totals[b][2 * i1 + 1], draws.totals[b][2 * i1])
                     - Fraction(draws.totals[b][2 * i0 + 1], draws.totals[b][2 * i0])
                     for b in bs.common}
            if len(exact) == 1:
                zero.append(q)
                continue
            sig = S.sample_sd(bs.dstar[q])
            if not sig > 0:
                raise S.InvariantViolation("sigma is zero although d* differ")
            dh = float(res[q]["d_hat"])
            stat[q], scale[q] = dh / sig, sig
            pv[q] = t_two_sided_p(abs(stat[q]), nu)
    for q in zero:
        res[q]["reason"] = "ZERO_SPREAD"
    qs = [q for q in q0 if q not in zero]
    out["zero_spread"] = list(zero)
    out["branch"] = bool(zero)
    if not qs:                                            # §6.2-5
        out["status"] = "NO_TESTABLE_QUESTION"
        return out
    for q in qs:
        r = res[q]
        r["testable"], r["stat"], r["scale"] = True, stat[q], scale[q]

    # decisions (§6.3, §6.4) and intervals (§6.6)
    if procedure == "C_MAXT":
        absq = {q: [abs(x) for x in tstar[q]] for q in qs}
        q95 = {q: S.critical_value(absq[q], Fraction(5, 100)) for q in qs}
        if not zero:
            dec, adj, crits = S.stepdown_maxt(qs, stat, tstar, a)
            c1 = crits[0]
            for q in qs:
                r = res[q]
                r["rejected"], r["step"], _ = dec[q]
                r["p"] = adj[q]
                r["intervals"]["family"] = (float(r["d_hat"]) - c1 * scale[q],
                                            float(r["d_hat"]) + c1 * scale[q])
        else:
            for q in qs:
                r = res[q]
                ck = S.critical_value(absq[q], a / 3)
                r["rejected"] = abs(stat[q]) > ck
                r["step"] = 1
                r["p"] = min(Fraction(1), 3 * S.p_value(absq[q], abs(stat[q])))
                r["intervals"]["family"] = (float(r["d_hat"]) - ck * scale[q],
                                            float(r["d_hat"]) + ck * scale[q])
        marg = {q: q95[q] for q in qs}
    else:
        pprime = {q: (pv[q] if q in qs else 1.0) for q in C.QUESTIONS}
        if procedure == "A_HOLM" and not zero:
            rej = holm_fixed3(pprime, a)
        else:                                             # A_BONF, or A branch: alpha/3
            rej = {q: pprime[q] <= float(a / 3) for q in C.QUESTIONS}
        cfam = t_quantile_two_sided(a / 3, nu)
        cm = t_quantile_two_sided(Fraction(5, 100), nu)
        for q in qs:
            r = res[q]
            r["rejected"], r["p"], r["step"] = rej[q], pprime[q], 1
            r["intervals"]["family"] = (float(r["d_hat"]) - cfam * scale[q],
                                        float(r["d_hat"]) + cfam * scale[q])
        marg = {q: cm for q in qs}
    for q in qs:
        r = res[q]
        d = float(r["d_hat"])
        lo, hi = d - marg[q] * scale[q], d + marg[q] * scale[q]
        r["intervals"]["marginal_95"] = (lo, hi)
        if r["rejected"]:
            r["decision"] = "SUPPORTED" if d > 0 else "NOT_SUPPORTED"
            if procedure == "C_MAXT" and zero:
                r["decision"], r["downgrade"] = "INCONCLUSIVE", BRANCH_UNVERIFIED
            elif (hi - lo) > float(C.MAX_CI_WIDTH):
                r["decision"], r["downgrade"] = "INCONCLUSIVE", "IMPRECISE"
    draws.verify()
    out["status"] = "EVALUATED"
    return out


# --------------------------------------------------------------------------
# Code identity of the statistical modules (§6.7 stage-2 check)

STAT_MODULES = ("constants.py", "rng.py", "stats.py", "v69.py", "sim.py", "sim69.py")


def stat_modules_sha256(pkg_dir: str) -> str:
    """sha256 over the statistical module sources (name + bytes, fixed order)."""
    import os
    h = hashlib.sha256()
    for name in STAT_MODULES:
        with open(os.path.join(pkg_dir, name), "rb") as f:
            data = f.read()
        h.update(name.encode("ascii") + b"\0" + str(len(data)).encode("ascii") + b"\0" + data)
    return h.hexdigest()
