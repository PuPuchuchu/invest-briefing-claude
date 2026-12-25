"""Gate B v6.9 simulation layer (pre-registration v6.9 final, §5.0, §5.2, §6.7, §7.2, §7.5).

Builds on the v6.8 data generator in sim.py (unchanged model) and adds:
- random-number tuples (area, v, s, g, r, u) and their domains (§5.2)
- paired evaluation of C_MAXT, A_HOLM, A_BONF with v69.evaluate_v69 (§6.7 stage 1)
- numpy C-statistics equal to v69.c_boot_python (equivalence-tested)
- calibration with E / N_x / N_c sets, chunk rule, Newton, grid and restart (§7.2)
- K list, true-null subsets, per-cell and simultaneous Clopper-Pearson bounds,
  outcome-dependent-branch tallies, stage-1 selection and stage-2 preflight checks.

Synthetic data only. The legacy v6.8 entry points in sim.py (integer seed formula,
CALIB_KEY 99) are retired for official runs (areas 0 and 99).

Error counting rule (agreed in the G1 r2 review): simulation mdFWER, power and
DE count the `rejected` flag of evaluate_v69, i.e. the rejection before any
downgrade (IMPRECISE, BRANCH_UNVERIFIED). Downgrades only remove rejections, so
this never undercounts errors.

Code identity (agreed): the stage-1 selection record and the stage-2 preflight
hash constants, rng, stats, v69, sim and sim69 (v69.STAT_MODULES) so that a
change of the data generator between the stages also stops stage 2.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Sequence

import numpy as np

from . import constants as C
from . import stats as S
from . import v69 as V
from . import sim

# ---------------------------------------------------------------------------
# §5.2 areas and tuples

AREA_STAGE1, AREA_STAGE2, AREA_SENS, AREA_CALIB = 2, 3, 4, 5
RETIRED_AREAS = (0, 1, 99)
STAGE1_R = (1000, 3000)
STAGE1_REPS = 2000
STAGE2_R = (0, 10_000)
U_DATA, U_BOOT = 0, 1
TUPLE_RULE = ("SeedSequence(entropy=20261216, spawn_key=(area, v, s, g, r, u)); "
              "u=0 -> PCG64 data; u=1 -> generate_state(1, uint64)[0] splitmix64 seed")
PROCEDURE_ORDER = V.PROCEDURES_V69          # C_MAXT -> A_HOLM -> A_BONF


def seed_sequence(area: int, v: int, s: int, g: int, r: int, u: int) -> np.random.SeedSequence:
    if area in RETIRED_AREAS:
        raise ValueError("retired random-number area")
    for x in (area, v, s, g, r, u):
        if not (type(x) is int and x >= 0):
            raise ValueError("tuple elements must be non-negative ints")
    if u not in (U_DATA, U_BOOT):
        raise ValueError("u must be 0 (data) or 1 (bootstrap)")
    return np.random.SeedSequence(C.SIM_SEED, spawn_key=(area, v, s, g, r, u))


BIT_GENERATOR = np.random.PCG64      # the only numpy bit generator on the v6.9 path (data);
                                     # bootstrap indices use splitmix64 (sim.block_starts_np)


def data_rng(area, v, s, g, r) -> np.random.Generator:
    return np.random.Generator(BIT_GENERATOR(seed_sequence(area, v, s, g, r, U_DATA)))


def boot_seed(area, v, s, g, r) -> int:
    return int(seed_sequence(area, v, s, g, r, U_BOOT).generate_state(1, np.uint64)[0])


# ---------------------------------------------------------------------------
# Sample-level numerical integrity (implementation spec gateb-numeric-integrity-v1, not
# part of the v6.9 pre-registration). Simulated prices must be finite and positive on
# every index that is defined (opens at index 0 are NaN by construction and are not
# checked); sample outcomes (excess, mdd, sigma) must be finite. Comparisons with NaN
# are false in numpy, so without this check an invalid sample would count silently as
# a non-event or a volatility exclusion. Values are never repaired.

INTEGRITY_TYPES = ("price_nonfinite", "price_nonpositive", "excess_nonfinite",
                   "mdd_nonfinite", "sigma_nonfinite")


class SampleIntegrityError(S.InvariantViolation):
    """A simulated data set contains invalid prices or sample outcomes."""

    def __init__(self, counts: dict, first: dict, where: dict):
        super().__init__("simulated sample integrity violated")
        self.counts, self.first, self.where = counts, first, where


def _first(mask: np.ndarray):
    idx = np.argwhere(mask)
    return [int(x) for x in idx[0]] if len(idx) else None


def integrity_counts(mkt: "sim.Market", sm: "sim.Samples") -> tuple:
    """(counts by INTEGRITY_TYPES, first offending location or None). Read-only."""
    arrays = (("closes", mkt.closes), ("opens", mkt.opens[..., 1:]),
              ("spy_close", mkt.spy_close), ("spy_open", mkt.spy_open[..., 1:]))
    counts = {t: 0 for t in INTEGRITY_TYPES}
    first = None
    for name, a in arrays:
        bad_nf = ~np.isfinite(a)
        bad_np = np.isfinite(a) & (a <= 0)
        counts["price_nonfinite"] += int(bad_nf.sum())
        counts["price_nonpositive"] += int(bad_np.sum())
        for t, m in (("price_nonfinite", bad_nf), ("price_nonpositive", bad_np)):
            if first is None and m.any():
                loc = _first(m)
                if name in ("opens", "spy_open"):
                    loc[-1] += 1                      # report the original time index
                first = {"type": t, "array": name, "index": loc}
    for t, a in (("excess_nonfinite", sm.excess), ("mdd_nonfinite", sm.mdd),
                 ("sigma_nonfinite", sm.sigma)):
        bad = ~np.isfinite(a)
        counts[t] += int(bad.sum())
        if first is None and bad.any():
            i = int(np.argmax(bad))
            first = {"type": t, "sample": i, "dataset": int(sm.dataset[i]),
                     "stock": int(sm.stock[i]), "session": int(sm.session[i]),
                     "direction": int(sm.direction[i])}
    return counts, first


def check_r_range(area: int, r: int) -> None:
    if area == AREA_STAGE1 and not (STAGE1_R[0] <= r < STAGE1_R[1]):
        raise ValueError("area 2 (stage 1) uses r in [1000, 3000)")
    if area == AREA_STAGE2 and not (STAGE2_R[0] <= r < STAGE2_R[1]):
        raise ValueError("area 3 (stage 2) uses r in [0, 10000)")


# ---------------------------------------------------------------------------
# §5.0 index, subsets, K

def true_null_subset(sc: sim.Scenario) -> frozenset:
    return frozenset(q for q, d in zip(C.QUESTIONS, sc.targets) if d == 0)


NONEMPTY_SUBSETS = tuple(frozenset(x) for x in (
    ("B1", "B2", "B3"), ("B2", "B3"), ("B1", "B3"), ("B1", "B2"), ("B3",), ("B2",), ("B1",)))


def k_cells(excluded: Sequence[tuple]) -> list:
    """K = the 228 candidate cells (s 0-18, g 0-11) minus excluded (s, g)."""
    ex = set(map(tuple, excluded))
    allc = [(s, g) for s in range(len(sim.SCENARIOS)) for g in range(len(sim.COMBOS))]
    if not ex <= set(allc):
        raise ValueError("excluded cells must be candidate cells")
    return [c for c in allc if c not in ex]


def k_sha256(cells: Sequence[tuple]) -> str:
    return hashlib.sha256(json.dumps(sorted(map(list, cells))).encode("ascii")).hexdigest()


def subsets_covered(cells: Sequence[tuple]) -> dict:
    """Number of K cells per non-empty true-null subset (all must be >= 1, §5.0)."""
    cnt = {sub: 0 for sub in NONEMPTY_SUBSETS}
    for s, _g in cells:
        sub = true_null_subset(sim.SCENARIOS[s])
        if sub in cnt:
            cnt[sub] += 1
    return cnt


# ---------------------------------------------------------------------------
# Data set with v6.9 tuples (model identical to sim.make_dataset)

def make_dataset(sc: sim.Scenario, g: int, r: int, params: sim.EffectParams, *, area: int,
                 v: int = 0, kappa: float = sim.KAPPA) -> sim.Dataset:
    check_r_range(area, r)
    s = sim.scenario_index(sc.sid)
    rng = data_rng(area, v, s, g, r)
    t_len, rho, d = sim.COMBOS[g]
    n_lv = t_len + C.HOLD_DAYS - 1
    buy = sim.level_paths(rng, 1, n_lv, d)
    sell = sim.level_paths(rng, 1, n_lv, d)
    shocks = sim.draw_shocks(rng, 1, sim.PRE + n_lv)
    mkt = sim.prices(shocks, buy, sell, rho, params, kappa)
    sm = sim.build_samples(mkt, buy, sell, t_len)
    counts, first = integrity_counts(mkt, sm)
    if any(counts.values()):              # never aggregate invalid samples (stage 1, G2a, repro)
        raise SampleIntegrityError(counts, first, {"area": area, "v": v, "s": s, "g": g, "r": r})
    excl_b1 = excl_sell = excl_b3 = None
    if sc.real_exclusion:
        dirn = 0 if sc.real_exclusion == "R1" else 1
        cand = np.nonzero(sm.direction == dirn)[0]
        pick = rng.choice(cand, size=int(round(sim.REAL_EXCLUSION_SHARE * len(cand))), replace=False)
        mask = np.zeros(len(sm.level), dtype=bool)
        mask[pick] = True
        if sc.real_exclusion == "R1":
            excl_b1 = mask
        elif sc.real_exclusion == "R23":
            excl_sell = mask
        else:
            excl_b3 = mask
    days, excluded = sim.day_vectors(sm, t_len, excl_b1, excl_sell, excl_b3)
    pre = S.preconditions(days, excluded, t_len)
    testable = {q: pre[q][0] for q in C.QUESTIONS}
    reasons = {q: pre[q][1] for q in C.QUESTIONS}
    if sc.designated_untestable:
        testable[sc.designated_untestable] = False
        reasons[sc.designated_untestable] = "DESIGNATED"
    tot = S.sum_days(days)
    return sim.Dataset(days=days, excluded=excluded, testable_pre=testable, reasons=reasons,
                       group_sizes={slot: S._ne(tot, *slot)[0] for slot in S.SLOTS},
                       ge2_share=(0.0, 0.0), both_ge2_share=0.0, b3_base_rate=None)


# ---------------------------------------------------------------------------
# numpy C statistics (same definition as v69.c_stat / c_boot_python)

def c_boot_np(days, qs, seed, block_len, reps):
    """Per question (d*, se*, zero*) lists over replicates `reps`.

    W_t in int64 (exact; |W| < 2^63 for these sizes, checked); zero test on W
    exactly; S_W and se in float64 from the exact W (agrees with the pure-Python
    integer path to rounding, equivalence-tested).
    """
    t_len = len(days)
    reps = list(reps)
    arr = np.asarray(days, dtype=np.int64)
    n_blocks = -(-t_len // block_len)
    starts = sim.block_starts_np(seed, max(reps) + 1, n_blocks, t_len)[reps]
    idx = ((starts[:, :, None] + np.arange(block_len)[None, None, :]) % t_len)
    idx = idx.reshape(len(reps), n_blocks * block_len)[:, :t_len]
    return c_stats_np(arr[idx], qs, block_len)


def c_stats_np(x, qs, block_len=C.BLOCK_LENGTH):
    """C statistics for already resampled day arrays x of shape (R, T, 12)."""
    t_len = x.shape[1]
    out = {}
    for q in qs:
        a, b, c, d = V._slot_cols(q)
        n1, e1, n0, e0 = x[..., a], x[..., b], x[..., c], x[..., d]
        N1, E1, N0, E0 = n1.sum(1), e1.sum(1), n0.sum(1), e0.sum(1)
        if (N1 == 0).any() or (N0 == 0).any():
            raise S.InvariantViolation("C statistic needs both groups non-empty")
        nmax = float(max(N0.max(), N1.max()))
        if 2.0 * nmax ** 4 >= 2.0 ** 62:                  # |W_t| <= 2 * N_max^4
            raise S.InvariantViolation("W may overflow int64")
        W = ((e1 * N1[:, None] - E1[:, None] * n1) * (N0 * N0)[:, None]
             - (e0 * N0[:, None] - E0[:, None] * n0) * (N1 * N1)[:, None])
        zero = ~(W != 0).any(1)
        Wf = W.astype(np.float64)
        sw = block_len * (Wf * Wf).sum(1)
        for h in range(1, min(block_len, t_len)):
            sw = sw + 2.0 * (block_len - h) * (Wf[:, h:] * Wf[:, :-h]).sum(1)
        if (sw < 0).any():
            raise S.InvariantViolation("S_W is negative")
        se = np.where(zero, 0.0, np.sqrt(np.maximum(sw, 0.0) / block_len)
                      / ((N1.astype(np.float64) ** 2) * (N0.astype(np.float64) ** 2)))
        dstar = E1 / N1 - E0 / N0
        out[q] = (dstar.tolist(), se.tolist(), zero.tolist())
    return out


# ---------------------------------------------------------------------------
# One outer replicate, paired procedures

def run_replicate(sc, g, r, params, *, area, v=0, procedures=PROCEDURE_ORDER,
                  b_inner=C.SIM_INNER_REPS, block_len=C.BLOCK_LENGTH, kappa=sim.KAPPA) -> dict:
    ds = make_dataset(sc, g, r, params, area=area, v=v, kappa=kappa)
    seed = boot_seed(area, v, sim.scenario_index(sc.sid), g, r)
    res = {}
    for p in procedures:
        res[p] = V.evaluate_v69(ds.days, ds.testable_pre, procedure=p, seed=seed,
                                replicates=b_inner, block_len=block_len,
                                draw_fn=sim.fast_draw, c_boot_fn=c_boot_np)
    return {"dataset": ds, "seed": seed, "procedures": res}


def errors(sc: sim.Scenario, out: dict) -> dict:
    """mdFWER components on `rejected` (before downgrades; conservative)."""
    res = out["results"]
    false_rej = dir_err = False
    power = {}
    for k, q in enumerate(C.QUESTIONS):
        r, delta = res[q], sc.targets[k]
        if not r["rejected"]:
            power[q] = False
            continue
        if delta == 0:
            false_rej = True
            power[q] = False
            continue
        right = (r["d_hat"] > 0) == (delta > 0)
        power[q] = right
        dir_err = dir_err or not right
    rej_eff = sum(1 for k, q in enumerate(C.QUESTIONS) if sc.targets[k] != 0 and res[q]["rejected"])
    wrong = sum(1 for k, q in enumerate(C.QUESTIONS)
                if sc.targets[k] != 0 and res[q]["rejected"] and not power[q])
    return {"md_error": false_rej or dir_err, "false_rej": false_rej, "dir_error": dir_err,
            "power": power, "rejected_effect": rej_eff, "wrong_effect": wrong}


@dataclass
class Cell:
    s: int
    g: int
    procedure: str
    reps: int = 0
    md: int = 0
    dir_err: int = 0
    power: dict = field(default_factory=lambda: {q: 0 for q in C.QUESTIONS})
    rejected_effect: int = 0      # DE_cond denominator
    wrong_effect: int = 0         # DE_cond numerator
    branch_n: int = 0
    branch_md: int = 0
    status: dict = field(default_factory=dict)

    def upper(self, conf: Fraction = C.SIM_CONFIDENCE) -> float:
        return S.clopper_pearson_upper(self.md, self.reps, conf)

    def passes(self) -> bool:
        return self.upper() <= float(C.SIM_TOLERANCE)


def run_cell(s: int, g: int, params, rs: Sequence[int], *, area: int, v: int = 0,
             procedures=PROCEDURE_ORDER, b_inner=C.SIM_INNER_REPS,
             block_len=C.BLOCK_LENGTH, kappa=sim.KAPPA, trace: list | None = None):
    """Returns ({procedure: Cell}, used tuples, bootstrap seeds).

    trace: if a list is given, one entry per replicate is appended:
    (r, {procedure: (md_error, branch, status, decisions B1..B3)}) for
    reproducibility checks (§5.2-4).
    """
    sc = sim.ALL_SCENARIOS[s]
    cells = {p: Cell(s, g, p) for p in procedures}
    used, seeds = [], []
    for r in rs:
        out = run_replicate(sc, g, r, params, area=area, v=v, procedures=procedures,
                            b_inner=b_inner, block_len=block_len, kappa=kappa)
        used.append((area, v, s, g, r))
        seeds.append(out["seed"])
        row = {}
        for p in procedures:
            o, c = out["procedures"][p], cells[p]
            e = errors(sc, o)
            c.reps += 1
            c.md += e["md_error"]
            c.dir_err += e["dir_error"]
            c.rejected_effect += e["rejected_effect"]
            c.wrong_effect += e["wrong_effect"]
            for q in C.QUESTIONS:
                c.power[q] += e["power"][q]
            c.status[o["status"]] = c.status.get(o["status"], 0) + 1
            if o["branch"]:
                c.branch_n += 1
                c.branch_md += e["md_error"]
            row[p] = (bool(e["md_error"]), bool(o["branch"]), o["status"],
                      tuple(o["results"][q]["decision"] for q in C.QUESTIONS))
        if trace is not None:
            trace.append((r, row))
    return cells, used, seeds


def duplicate_count(values: Sequence) -> int:
    return len(values) - len(set(values))


# ---------------------------------------------------------------------------
# §6.7 selection, stage-2 preflight, §7.5 report

def select_stage1(cells: dict, k: Sequence[tuple]) -> str:
    """cells[proc][(s, g)] -> Cell over all K cells; first passing in fixed order."""
    want = set(map(tuple, k))
    for p in PROCEDURE_ORDER:
        got = cells.get(p, {})
        if set(got) != want:
            raise S.InvariantViolation("stage-1 cells do not cover exactly K")
        if any(c.reps != STAGE1_REPS for c in got.values()):
            raise S.InvariantViolation("stage-1 cells need 2000 replicates each")
    for p in PROCEDURE_ORDER:
        if all(c.passes() for c in cells[p].values()):
            return p
    return "DESCRIPTIVE"


def selection_record(procedure: str, pkg_dir: str, k: Sequence[tuple], calib_sha: str,
                     stage1_sha: str, orchestrator_sha: str | None = None,
                     stage1_cells_sha: str | None = None) -> dict:
    rec = {"procedure": procedure, "stat_modules": list(V.STAT_MODULES),
           "stat_modules_sha256": V.stat_modules_sha256(pkg_dir),
           "k_sha256": k_sha256(k), "calibration_sha256": calib_sha,
           "stage1_results_sha256": stage1_sha, "tuple_rule": TUPLE_RULE,
           "prereg": C.PREREG_VERSION}
    if orchestrator_sha is not None:
        rec["orchestrator_sha256"] = orchestrator_sha
    if stage1_cells_sha is not None:
        rec["stage1_cells_sha256"] = stage1_cells_sha
    rec["record_sha256"] = hashlib.sha256(
        json.dumps({x: rec[x] for x in sorted(rec)}, sort_keys=True).encode()).hexdigest()
    return rec


def stage2_preflight(rec: dict, pkg_dir: str, k: Sequence[tuple],
                     previously_used: Sequence[tuple], orchestrator_sha: str | None = None) -> None:
    body = {x: rec[x] for x in rec if x != "record_sha256"}
    if hashlib.sha256(json.dumps({x: body[x] for x in sorted(body)}, sort_keys=True)
                      .encode()).hexdigest() != rec.get("record_sha256"):
        raise S.InvariantViolation("selection record checksum mismatch")
    if rec["procedure"] not in PROCEDURE_ORDER:
        raise S.InvariantViolation("no procedure was selected; stage 2 must not run")
    if rec["stat_modules_sha256"] != V.stat_modules_sha256(pkg_dir):
        raise S.InvariantViolation("statistical modules changed since stage 1")
    if rec["k_sha256"] != k_sha256(k):
        raise S.InvariantViolation("K changed since stage 1")
    if "orchestrator_sha256" in rec and rec["orchestrator_sha256"] != orchestrator_sha:
        raise S.InvariantViolation("orchestrator changed since stage 1")
    if any(t[0] == AREA_STAGE2 for t in previously_used):
        raise S.InvariantViolation("area 3 tuples were used before stage 2")


def report_bounds(cells: Sequence[Cell]) -> dict:
    """Per-cell 95% and simultaneous (1 - 0.05/K) upper bounds, subset maxima."""
    k = len(cells)
    conf_sim = 1 - Fraction(5, 100) / k
    rows = []
    sub_max = {}
    for c in cells:
        ub, ubs = c.upper(), c.upper(conf_sim)
        rows.append({"s": c.s, "g": c.g, "errors": c.md, "reps": c.reps,
                     "estimate": c.md / c.reps, "ub95": ub, "ub_simultaneous": ubs,
                     "branch_n": c.branch_n, "branch_errors": c.branch_md,
                     "branch_ub95": (S.clopper_pearson_upper(c.branch_md, c.branch_n)
                                     if c.branch_n else None)})
        sub = true_null_subset(sim.SCENARIOS[c.s])
        if sub:
            key = ",".join(sorted(sub))
            sub_max[key] = max(sub_max.get(key, 0.0), ub)
    return {"K": k, "cells": rows, "subset_max_ub95": sub_max,
            "branch_total": sum(c.branch_n for c in cells)}


# ---------------------------------------------------------------------------
# §7.2 calibration

def question_sets(targets: tuple):
    d1, d2, d3 = targets
    e = [q for q, d in zip(C.QUESTIONS, targets) if d != 0]
    nx = []
    if d1 == 0:
        nx.append("B1")
    if d2 == 0 and d3 == 0:
        nx += ["B2", "B3"]
    nc = []
    if d2 == 0 and d3 != 0:
        nc.append("B2")
    if d3 == 0 and d2 != 0:
        nc.append("B3")
    free = (["mu_b"] if d1 != 0 else []) + (["mu_s", "log_lam_s"] if (d2 or d3) else [])
    return e, nx, nc, free


def lam_max(rho: float, kappa: float = sim.KAPPA) -> float:
    u = max(sim.STOCK_VOLS) / math.sqrt(252.0)
    comp = max(u * math.sqrt(1 - kappa) * math.sqrt(rho), u * math.sqrt(1 - kappa) * math.sqrt(1 - rho))
    return 0.999 * (1 / math.sqrt(2.0)) / comp


A_GRID = tuple(10 ** (-4 + k * (math.log10(0.3) + 4) / 11) for k in range(12))


def grids(targets: tuple, rho: float) -> dict:
    lo, hi = math.log(1 / 3), math.log(lam_max(rho))
    sign = 1.0 if targets[0] >= 0 else -1.0
    return {"mu_b": (0.0,) + tuple(sign * a for a in A_GRID),
            "mu_s": (0.0,) + A_GRID + tuple(-a for a in A_GRID),
            "log_lam_s": tuple(lo + k * (hi - lo) / 12 for k in range(13))}


def _chunk(g, v, c, size):
    rng = data_rng(AREA_CALIB, v, 0, g, c)
    t_len, rho, d = sim.COMBOS[g]
    n_lv = t_len + C.HOLD_DAYS - 1
    buy = sim.level_paths(rng, size, n_lv, d)
    sell = sim.level_paths(rng, size, n_lv, d)
    return rng, buy, sell, t_len, rho, n_lv


def chunk_count(g: int, v: int, target: int, size: int = 100, max_chunks: int = 10_000) -> int:
    """Smallest number of chunks whose min(buy, sell) signal windows >= target."""
    nb = ns = 0
    for c in range(max_chunks):
        _rng, buy, sell, t_len, _rho, _n = _chunk(g, v, c, size)
        nb += int(sim.signal_mask(buy, t_len).sum())
        ns += int(sim.signal_mask(sell, t_len).sum())
        if min(nb, ns) >= target:
            return c + 1
    raise RuntimeError("target windows not reached")


LOG_DAY_CAP = 50.0       # one-day log return, for sigma only
LOG_HOLD_CAP = 700.0     # log return of the 20-session holding window
PRE_EFFECT_MAX = 2.30    # bound of a one-day log return before the effect starts


def price_samples(shocks, buy, sell, t_len, rho, params, kappa=sim.KAPPA) -> tuple:
    """(market, samples) from price levels: the only path used for stage 1, stage 2 and every
    point the calibration can move to."""
    mkt = sim.prices(shocks, buy, sell, rho, params, kappa)
    return mkt, sim.build_samples(mkt, buy, sell, t_len)


def log_samples(shocks, buy, sell, t_len, rho, params, kappa=sim.KAPPA) -> tuple:
    """The same samples and definitions (§2.3-§2.4, §3.1) without any price level.

    A price level is exp of a sum over the whole path and overflows for a large daily drift,
    although every outcome depends only on ratios inside one window. Here the holding path
    is log(V_t / o_E), summed over the sessions E..R alone.

    The caps never change an event:
    * a holding log return above LOG_HOLD_CAP is OUT with or without the cap;
    * a session with a log return above LOG_DAY_CAP makes sigma exceed VOL_MAX with or without
      the cap. Every sigma window also holds a session before the effect starts
      (T - 2 < VOL_WINDOW) whose log return is at most PRE_EFFECT_MAX (both checked here).
      For n = 252 returns that include Q and q: sum (x - mean)^2 >= (Q - q)^2 / 2, so
      sigma >= (Q - q) * sqrt(252 / 502). With q <= e^2.30 - 1 = 8.98 every cap above
      log(1 + 8.98 + 3 / 0.7085) = 2.66 is valid; 50 leaves a wide margin.
      PRE_EFFECT_MAX follows from the 53-bit uniform U behind each Laplace draw. numpy
      draws again if U = 0; the smallest log argument is 2^-52 for U < 0.5 (U + U) and
      2^-53 for U = 1 - 2^-53 (2.0 - U - U, where 2.0 - U rounds to 1). So
      |Z| <= 53 log(2) / sqrt(2) = 25.98, hence at most 2.291 for the largest stock vol.
    The sample list and SPY do not depend on the effect, so they come from the null market.
    """
    if t_len - 2 >= C.VOL_WINDOW:
        raise ValueError("log-space sigma cap needs T - 2 < VOL_WINDOW")
    mkt, sm = price_samples(shocks, buy, sell, t_len, rho, sim.NULL_PARAMS, kappa)
    g, h = sim.log_steps(shocks, buy, sell, rho, params, kappa)
    day = g + h
    if not np.max(day[..., 1:sim.PRE + 1]) <= PRE_EFFECT_MAX:         # sessions -252..0
        raise S.InvariantViolation("pre-effect log return above its bound")
    e = sm.entry + sim.PRE
    cols = e[:, None] + np.arange(C.HOLD_DAYS)[None, :]
    steps = day[sm.dataset[:, None], sm.stock[:, None], cols]
    steps[:, 0] = h[sm.dataset, sm.stock, e]                 # held from the open of E
    path = np.cumsum(steps, axis=1)                          # log(V_t / o_E), t = E..R
    peak = np.maximum.accumulate(np.maximum(path, 0.0), axis=1)     # o_E is the first peak
    r_spy = mkt.spy_close[sm.dataset, cols[:, -1]] / mkt.spy_open[sm.dataset, e] - 1.0
    sm.excess = np.expm1(np.minimum(path[:, -1], LOG_HOLD_CAP)) - r_spy
    sm.mdd = np.max(-np.expm1(path - peak), axis=1)
    sm.sigma = sim.sigma_of_returns(np.expm1(np.minimum(day[..., 1:], LOG_DAY_CAP)),
                                    sm.session, sm.stock, sm.dataset)
    return mkt, sm


def pilot_d(g, v, n_chunks, params, size=100, kappa=sim.KAPPA, integrity: dict | None = None):
    """Pilot differences d_k. If any chunk contains an invalid price or sample outcome
    (integrity_counts), every d_k is returned as NaN (an explicit non-finite evaluation,
    handled by N1-N5) and the counts and first location are added to `integrity`."""
    return _pilot(price_samples, g, v, n_chunks, params, size, kappa, integrity)


def pilot_d_log(g, v, n_chunks, params, size=100, kappa=sim.KAPPA):
    """pilot_d of the same draws through log_samples; used only by N2 (v3)."""
    return _pilot(log_samples, g, v, n_chunks, params, size, kappa, None)


def _pilot(outcomes, g, v, n_chunks, params, size, kappa, integrity):
    acc = {k: [0, 0, 0, 0] for k in C.QUESTIONS}
    invalid = False
    for c in range(n_chunks):
        rng, buy, sell, t_len, rho, n_lv = _chunk(g, v, c, size)
        shocks = sim.draw_shocks(rng, size, sim.PRE + n_lv)
        mkt, sm = outcomes(shocks, buy, sell, t_len, rho, params, kappa)
        counts, first = integrity_counts(mkt, sm)
        if any(counts.values()):
            invalid = True
            if integrity is not None:
                for t in INTEGRITY_TYPES:
                    integrity[t] = integrity.get(t, 0) + counts[t]
                if integrity.get("first") is None:
                    integrity["first"] = dict(first, chunk=c, v=v)
            continue
        out, under, b3, vol_ok = sim.events(sm)
        b, s_ = sm.direction == 0, sm.direction == 1
        hi, zero = sm.level >= 2, sm.level == 0
        for key, base, ev in (("B1", b, out), ("B2", s_, under), ("B3", s_ & vol_ok, b3)):
            a = acc[key]
            a[0] += int(ev[base & hi].sum()); a[1] += int((base & hi).sum())
            a[2] += int(ev[base & zero].sum()); a[3] += int((base & zero).sum())
    if invalid or any(a[1] == 0 or a[3] == 0 for a in acc.values()):
        return {k: float("nan") for k in C.QUESTIONS}
    return {k: acc[k][0] / acc[k][1] - acc[k][2] / acc[k][3] for k in C.QUESTIONS}


def _set(p: sim.EffectParams, name: str, x: float) -> sim.EffectParams:
    if name == "mu_b":
        return sim.EffectParams(x, p.mu_s, p.lam_s)
    if name == "mu_s":
        return sim.EffectParams(p.mu_b, x, p.lam_s)
    return sim.EffectParams(p.mu_b, p.mu_s, math.exp(x))


def _getp(p, name):
    return {"mu_b": p.mu_b, "mu_s": p.mu_s, "log_lam_s": math.log(p.lam_s)}[name]


NUMERICAL_FAILURE = "NUMERICAL_FAILURE"
"""Not an exclusion category. A calibration result that the registered procedure could
not settle because of non-finite numbers (v6.9 implementation note N1-N5). Any such
cell stops the calibration merge (fail closed); it never enters or leaves K by itself.

N1 Newton: each of the following terminates Newton at the current point and is counted
   under its own name <phase>_<event> (phase = newton | restart):
   residual_nonfinite (current residual), jacobian_nonfinite (a finite-difference column),
   lstsq_error (LinAlgError in least squares), step_nonfinite (non-finite step).
N2 Newton line search: candidates with non-finite residuals are skipped; if the search
   ends without improvement after skipping one, it is counted as
   linesearch_outside_moment (v2, 2026-12-24) if every skipped candidate validly violates
   the registered moment condition (moment_status VIOLATED);
   linesearch_not_better (v3, 2026-12-25) if every other skipped candidate is NOT_BETTER;
   linesearch_nonfinite otherwise.
   NOT_BETTER exists only in the restart, where the event decides. A skipped candidate that
   satisfies the moment condition is evaluated once more on the same draws from log returns
   (log_samples). Its residual is recorded and only compared: not below the current one ->
   NOT_BETTER, so the registered search would have rejected it as well; below -> BETTER and
   no finite value -> OK, and both keep NUMERICAL_FAILURE. Newton never moves to such a
   point: every accepted point, and so every solution, has valid price levels.
   The skipped candidates of that search are recorded with their status.
N3 Grid: a point with a non-finite objective is never selected and is counted.
N4 Grid with no finite point -> NUMERICAL_FAILURE.
N5 Final classification: a non-finite final residual or exact-null value ->
   NUMERICAL_FAILURE; a solution within tolerance -> FEASIBLE / MOMENT_VIOLATION as
   registered (numerical events recorded only); no solution and any deciding event in
   the grid or restart phase -> NUMERICAL_FAILURE; otherwise GRID_INFEASIBLE.
   Two events do not decide: linesearch_outside_moment (v2, its candidates could never have
   been a feasible solution) and linesearch_not_better (v3, the others are shown to be no
   improvement).
   Events in the first Newton are recorded but do not decide the class: the registered
   grid fallback is the procedure that resolves a failed first Newton.
"""
NEWTON_MAX_ITER = 12                 # §7.2-2 "최대 12회"
NEWTON_EVENTS = ("residual_nonfinite", "jacobian_nonfinite", "lstsq_error", "step_nonfinite",
                 "linesearch_nonfinite", "linesearch_outside_moment", "linesearch_not_better")
LINESEARCH_EVENTS = NEWTON_EVENTS[-3:]
NOT_DECIDING = ("linesearch_outside_moment", "linesearch_not_better")
NEWTON_DECIDING = tuple(e for e in NEWTON_EVENTS if e not in NOT_DECIDING)
NUMERICAL_RULES = "gateb-numerical-rules-N1-N5-v3"
MOMENT_OK, MOMENT_VIOLATED, MOMENT_UNDEFINED = "ok", "violated", "undefined"
NOT_BETTER, BETTER = "not_better", "better"      # moment ok and compared through log returns
LOG_LAM_CAP = 700.0                  # exp() stays finite; far above every lam_max


def moment_status(mu_b, mu_s, log_lam, rho: float, kappa: float = sim.KAPPA) -> str:
    """Moment condition of a line-search candidate, with "could not be evaluated" kept
    apart from an answer (sim.moment_ok alone returns True for a NaN lambda). log_lam above the
    cap is evaluated at the cap: a_max never decreases with lambda, so a violation there
    is a violation at the candidate."""
    try:
        if not all(math.isfinite(x) for x in (mu_b, mu_s, log_lam)):
            return MOMENT_UNDEFINED
        q = sim.EffectParams(mu_b, mu_s, math.exp(min(log_lam, LOG_LAM_CAP)))
        if not math.isfinite(sim.moment_components(q, rho, kappa)):
            return MOMENT_UNDEFINED
        return MOMENT_OK if sim.moment_ok(q, rho, kappa) else MOMENT_VIOLATED
    except (TypeError, ValueError, ArithmeticError):
        return MOMENT_UNDEFINED


def linesearch_event(statuses: Sequence[str]) -> str:
    """Name of the event of a line search that ended without improvement (N2)."""
    if all(s == MOMENT_VIOLATED for s in statuses):
        return "linesearch_outside_moment"
    if all(s in (MOMENT_VIOLATED, NOT_BETTER) for s in statuses):
        return "linesearch_not_better"
    return "linesearch_nonfinite"


@dataclass
class Calib:
    sid: str
    g: int
    params: sim.EffectParams
    residual_max: float
    exact_null_d: dict
    classification: str           # FEASIBLE | GRID_INFEASIBLE | MOMENT_VIOLATION | NUMERICAL_FAILURE
    newton_iters: int
    restarted: bool
    chunks: tuple
    numerical: dict = field(default_factory=dict)   # counts of numerical events by phase
    integrity: dict = field(default_factory=dict)   # invalid pilot evaluations / samples
    # phase -> [mu_b, mu_s, log_lam, status], plus the residual if NOT_BETTER or BETTER
    skipped: dict = field(default_factory=dict)


def calibrate(sid: str, g: int, *, newton_windows: int = sim.CALIB_MIN_WINDOWS,
              grid_windows: int = 200_000, size: int = 100, kappa: float = sim.KAPPA,
              max_iter: int | None = None, timing: dict | None = None) -> Calib:
    """timing: if a dict is given, wall seconds per phase are written into it
    (newton_s, grid_s, restart_s, grid_points, grid_nonfinite, pilot_calls). Results do not
    depend on it. Numerical events are part of the result (Calib.numerical)."""
    import time
    max_iter = NEWTON_MAX_ITER if max_iter is None else max_iter
    tm = timing if timing is not None else {}
    tm.update({"newton_s": 0.0, "grid_s": 0.0, "restart_s": 0.0, "grid_points": 0,
               "grid_nonfinite": 0, "pilot_calls": 0})
    sc = sim.ALL_SCENARIOS[sim.scenario_index(sid)]
    e, nx, nc, free = question_sets(sc.targets)
    tgt = dict(zip(C.QUESTIONS, sc.targets))
    rows = e + nc
    rho = sim.COMBOS[g][1]
    nn = chunk_count(g, 0, newton_windows, size)

    integ = {"invalid_evaluations": {"null": 0, "newton": 0, "grid": 0, "restart": 0},
             "invalid_samples": {t: 0 for t in INTEGRITY_TYPES}, "first": None}

    def pilot(p, v, n, phase):
        tm["pilot_calls"] += 1
        found: dict = {}
        dd = pilot_d(g, v, n, p, size, kappa, integrity=found)
        if any(found.get(t, 0) for t in INTEGRITY_TYPES):
            integ["invalid_evaluations"][phase] += 1
            for t in INTEGRITY_TYPES:
                integ["invalid_samples"][t] += found.get(t, 0)
            if integ["first"] is None:
                integ["first"] = dict(found["first"], phase=phase)
        return dd

    def resid(p, v, n, phase):
        dd = pilot(p, v, n, phase)
        return np.array([dd[q] - tgt[q] for q in rows]), dd

    num = {f"{ph}_{ev}": 0 for ph in ("newton", "restart") for ev in NEWTON_EVENTS}
    num["grid_nonfinite"] = 0
    skipped: dict = {"newton": [], "restart": []}      # of the line search that ended Newton

    def compare_from_log_returns(skip, cands, current):
        """N2 (v3): label the skipped candidates that satisfy the moment condition by their
        residual on the same draws. A label only; Newton stays where it is."""
        for i, c in enumerate(skip):
            if c[3] == MOMENT_OK and i in cands:
                dl = pilot_d_log(g, 0, nn, cands[i], size, kappa)
                if all(math.isfinite(dl[q]) for q in C.QUESTIONS):
                    m = max(abs(dl[q] - tgt[q]) for q in rows)
                    c[3:] = [NOT_BETTER if m >= current else BETTER, m]

    def newton(p0, phase):
        """Registered Newton (§7.2-2). Numerical rule (v6.9 implementation note N1/N2):
        a non-finite finite-difference column, a failed or non-finite least-squares
        step, or a line search that ends without improvement after at least one
        non-finite candidate terminates Newton deterministically at the current
        point and is counted in `num` under the phase. A candidate whose exp(log lambda)
        overflows cannot be simulated and is skipped the same way."""
        p = p0
        r, dd = resid(p, 0, nn, phase)
        it = 0
        while free and not (np.max(np.abs(r)) <= sim.CALIB_TOLERANCE) and it < max_iter:
            if not np.all(np.isfinite(r)):
                num[f"{phase}_residual_nonfinite"] += 1          # cannot linearise here
                break
            it += 1
            jac = np.zeros((len(rows), len(free)))
            for j, name in enumerate(free):
                h = 0.05 if name == "log_lam_s" else 1e-3
                r2, _ = resid(_set(p, name, _getp(p, name) + h), 0, nn, phase)
                jac[:, j] = (r2 - r) / h
            if not np.all(np.isfinite(jac)):
                num[f"{phase}_jacobian_nonfinite"] += 1
                break
            try:
                step, *_ = np.linalg.lstsq(jac, -r, rcond=None)
            except np.linalg.LinAlgError:
                num[f"{phase}_lstsq_error"] += 1
                break
            if not np.all(np.isfinite(step)):
                num[f"{phase}_step_nonfinite"] += 1
                break
            skip: list = []
            cands: dict = {}                       # index in skip -> simulated candidate
            for k in range(6):
                damp = 0.5 ** k
                x = {n: _getp(p, n) for n in ("mu_b", "mu_s", "log_lam_s")}
                for j, name in enumerate(free):
                    x[name] = _getp(p, name) + damp * float(step[j])
                loc = [x["mu_b"], x["mu_s"], x["log_lam_s"]]
                try:
                    cand = p
                    for name in free:
                        cand = _set(cand, name, x[name])
                except OverflowError:
                    skip.append(loc + [moment_status(*loc, rho, kappa)])
                    continue
                rn, dn = resid(cand, 0, nn, phase)
                better = np.max(np.abs(rn)) < np.max(np.abs(r))
                # lambda underflowed to 0: no log lambda to continue from, so an
                # improving point cannot be accepted and is not silently dropped either
                if not np.all(np.isfinite(rn)) or (better and cand.lam_s == 0.0):
                    skip.append(loc + [moment_status(*loc, rho, kappa)])
                    cands[len(skip) - 1] = cand
                    continue
                if better:
                    p, r, dd = cand, rn, dn
                    break
            else:
                if skip:
                    if phase == "restart":                     # v3: only where it decides
                        compare_from_log_returns(skip, cands, float(np.max(np.abs(r))))
                    num[f"{phase}_{linesearch_event([c[3] for c in skip])}"] += 1
                    skipped[phase] = skip
                break
        return p, r, dd, it

    def finite_map(d):
        return all(math.isfinite(float(d[q])) for q in nx)

    if not rows:                                   # S0 / R: nothing to calibrate
        dd = pilot(sim.NULL_PARAMS, 0, nn, "null")
        cls = "FEASIBLE" if finite_map(dd) else NUMERICAL_FAILURE
        return Calib(sid, g, sim.NULL_PARAMS, 0.0, {q: dd[q] for q in nx}, cls, 0, False,
                     (nn, 0), dict(num), integ, skipped)
    t0 = time.perf_counter()
    p, r, dd, it = newton(sim.NULL_PARAMS, "newton")
    tm["newton_s"] = time.perf_counter() - t0
    restarted, ng = False, 0
    if not (np.max(np.abs(r)) <= sim.CALIB_TOLERANCE):         # NaN also falls back
        t0 = time.perf_counter()
        ng = chunk_count(g, 1, grid_windows, size)
        gr = grids(sc.targets, rho)
        best, best_v = None, math.inf
        import itertools
        for combo in itertools.product(*(gr[n] for n in free)):
            cand = sim.NULL_PARAMS
            for name, x in zip(free, combo):
                cand = _set(cand, name, x)
            rv, _ = resid(cand, 1, ng, "grid")
            tm["grid_points"] += 1
            m = float(np.max(np.abs(rv)))
            if not math.isfinite(m):          # N3: never selectable, always counted
                num["grid_nonfinite"] += 1
                continue
            if m < best_v:
                best, best_v = cand, m
        tm["grid_nonfinite"] = num["grid_nonfinite"]
        tm["grid_s"] = time.perf_counter() - t0
        if best is None:                      # N4: no finite grid point -> numerical failure
            return Calib(sid, g, p, float(np.max(np.abs(r))), {q: dd[q] for q in nx},
                         NUMERICAL_FAILURE, it, False, (nn, ng), dict(num), integ, skipped)
        t0 = time.perf_counter()
        p, r, dd, it2 = newton(best, "restart")
        tm["restart_s"] = time.perf_counter() - t0
        it += it2
        restarted = True
    res_max = float(np.max(np.abs(r)))
    fallback_numerical = (num["grid_nonfinite"]
                          + sum(num[f"restart_{ev}"] for ev in NEWTON_DECIDING)) > 0
    if not math.isfinite(res_max) or not finite_map(dd):
        cls = NUMERICAL_FAILURE
    elif res_max <= sim.CALIB_TOLERANCE:
        cls = "FEASIBLE" if sim.moment_ok(p, rho, kappa) else "MOMENT_VIOLATION"
    elif fallback_numerical:                  # N5: infeasibility may be numerical
        cls = NUMERICAL_FAILURE
    else:
        cls = "GRID_INFEASIBLE"
    return Calib(sid, g, p, res_max, {q: dd[q] for q in nx}, cls, it, restarted, (nn, ng),
                 dict(num), integ, skipped)
