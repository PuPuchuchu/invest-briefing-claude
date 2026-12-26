"""Gate B calibration simulation (pre-registration v6.8 §7). Uses numpy.

Synthetic data only: no API, no keys, no real prices. Only the calibration
workflow installs numpy; the measurement path (signals, outcomes_core, stats,
redact) never imports this module.

Layout of one synthetic data set (one outer replicate):
- Sessions t = −253 .. T+18. Index j = t + P with P = 253, so j = 0 is a base
  close of 1 at session −253 and sessions −252..−1 are the 252-session σ
  pre-history (null model, §7.1).
- Levels exist for sessions 0..T+18 (Gate A day 1 = session 0).
- Signals at S = 0..T−2 (START at 0, CHANGE afterwards); entry E = S+1 is the
  time-axis day (axis 0..T−1; axis day 0 is always empty); R = E+19.
- Effects (§7.2): the level at session t−1 sets the intraday drift/scale of
  session t, t ≥ 1. Overnight gaps are never affected.

Random numbers:
- Data set (s, g, r): numpy PCG64 seeded with
  20261216 + 10^6·s + 10^4·g + r (§7.1). The same integer is the splitmix64
  seed of that data set's inner bootstrap.
- Calibration pilots use SeedSequence(SIM_SEED, spawn_key=(CALIB_KEY, g, chunk)),
  fixed across parameter evaluations (common random numbers).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional, Sequence

import numpy as np

from . import constants as C
from . import stats as S

# ---------------------------------------------------------------------------
# Fixed model constants (§7.1)

N_STOCKS = 18
STOCK_VOLS = tuple(0.20 + i * (0.70 - 0.20) / (N_STOCKS - 1) for i in range(N_STOCKS))
SPY_VOL = 0.16
KAPPA = 0.3
KAPPA_SENSITIVITY = (0.15, 0.45)
PI = (0.40, 0.25, 0.20, 0.15)
T_VALUES = (100, 160, 250)
RHO_VALUES = (0.3, 0.6)
D_VALUES = (5, 20)
COMBOS = tuple((t, rho, d) for t in T_VALUES for rho in RHO_VALUES for d in D_VALUES)
REPRESENTATIVE_COMBO = COMBOS.index((160, 0.6, 20))
PRE = 253                      # index offset: session t ↔ array index t + PRE
LAPLACE_SCALE = 1.0 / math.sqrt(2.0)   # unit-variance Laplace
CALIB_TOLERANCE = 0.005        # |d_k − target_k| at the end of calibration (§7.2)
CALIB_MIN_WINDOWS = 1_000_000
CALIB_KEY = 99
OVERCALIBRATION = (1.0 / 3.0, 3.0)     # λ_S outside → warning only (§7.2a-3)
MOMENT_LIMIT = 1.0 / math.sqrt(2.0)     # every component a_j < 1/√2 (§7.2a)
REAL_EXCLUSION_SHARE = 0.15


# ---------------------------------------------------------------------------
# Scenarios (§7.3). s index = position; extras (real exclusions) follow.

@dataclass(frozen=True)
class Scenario:
    sid: str
    targets: tuple                  # (δ1, δ2, δ3); 0 = true null
    designated_untestable: Optional[str] = None
    real_exclusion: Optional[str] = None     # "R1", "R3", "R23"


def _scen(sid, d1=0.0, d2=0.0, d3=0.0, **kw):
    return Scenario(sid, (d1, d2, d3), **kw)


SCENARIOS = (
    _scen("S0"),
    _scen("S1a", d1=0.15), _scen("S1b", d1=0.30),
    _scen("S2a", d2=0.15), _scen("S2b", d2=0.30),
    _scen("S3a", d3=0.15), _scen("S3b", d3=0.30),
    _scen("S4a", d1=0.15, d2=0.15), _scen("S4b", d1=0.30, d2=0.30),
    _scen("S5a", d1=0.15, d3=0.15), _scen("S5b", d1=0.30, d3=0.30),
    _scen("S6a", d2=0.15, d3=0.15), _scen("S6b", d2=0.30, d3=0.30),
    _scen("S7a", d1=0.15, d2=0.15, d3=0.15), _scen("S7b", d1=0.30, d2=0.30, d3=0.30),
    _scen("S8", d1=-0.15),
    _scen("R1", designated_untestable="B1"),
    _scen("R2", designated_untestable="B2"),
    _scen("R3", designated_untestable="B3"),
)
assert len(SCENARIOS) == 19
EXTRA_SCENARIOS = (       # reported next to R1–R3, never part of the pass rule
    _scen("R1x", real_exclusion="R1"),
    _scen("R3x", real_exclusion="R3"),
    _scen("R23x", real_exclusion="R23"),
)
ALL_SCENARIOS = SCENARIOS + EXTRA_SCENARIOS


def scenario_index(sid: str) -> int:
    for i, sc in enumerate(ALL_SCENARIOS):
        if sc.sid == sid:
            return i
    raise KeyError(sid)


def dataset_seed(s: int, g: int, r: int) -> int:
    """20261216 + 10^6·s + 10^4·g + r (§7.1); r < 10^4, g < 100."""
    if not (0 <= r < 10_000 and 0 <= g < 100 and s >= 0):
        raise ValueError("seed components out of range")
    return C.SIM_SEED + 10**6 * s + 10**4 * g + r


@dataclass(frozen=True)
class EffectParams:
    mu_b: float = 0.0       # intraday log drift on sessions after buy ≥ 2
    mu_s: float = 0.0       # intraday log drift on sessions after sell ≥ 2
    lam_s: float = 1.0      # intraday shock scale on sessions after sell ≥ 2


NULL_PARAMS = EffectParams()


# ---------------------------------------------------------------------------
# Data generation (§7.1, §7.2)


def level_paths(rng: np.random.Generator, k: int, n_sess: int, d: int) -> np.ndarray:
    """Lazy 4-state chains, shape (k, N_STOCKS, n_sess): stay w.p. 1−1/D, else redraw from π."""
    pi = np.asarray(PI)
    fresh = rng.choice(4, size=(k, N_STOCKS, n_sess), p=pi)
    redraw = rng.random((k, N_STOCKS, n_sess)) < (1.0 / d)
    redraw[:, :, 0] = True
    # last redraw index at or before t
    idx = np.where(redraw, np.arange(n_sess), 0)
    np.maximum.accumulate(idx, axis=2, out=idx)
    return np.take_along_axis(fresh, idx, axis=2)


@dataclass
class Shocks:
    fg: np.ndarray     # (k, n)
    fh: np.ndarray     # (k, n)
    eg: np.ndarray     # (k, N_STOCKS, n)
    eh: np.ndarray     # (k, N_STOCKS, n)


def draw_shocks(rng: np.random.Generator, k: int, n: int) -> Shocks:
    lap = lambda shape: rng.laplace(0.0, LAPLACE_SCALE, size=shape)  # noqa: E731
    return Shocks(fg=lap((k, n)), fh=lap((k, n)),
                  eg=lap((k, N_STOCKS, n)), eh=lap((k, N_STOCKS, n)))


@dataclass
class Market:
    opens: np.ndarray       # (k, N_STOCKS, n) ; index 0 unused (base)
    closes: np.ndarray      # (k, N_STOCKS, n) ; index 0 = base close 1
    spy_open: np.ndarray    # (k, n)
    spy_close: np.ndarray   # (k, n)


def log_steps(shocks: Shocks, buy: np.ndarray, sell: np.ndarray, rho: float,
              params: EffectParams, kappa: float = KAPPA) -> tuple:
    """Daily log returns (g overnight, h intraday); effects only on h_t for t ≥ 1 (§7.2)."""
    u = (np.asarray(STOCK_VOLS) / math.sqrt(252.0))[None, :, None]
    sr, sq = math.sqrt(rho), math.sqrt(1.0 - rho)
    g = u * math.sqrt(kappa) * (sr * shocks.fg[:, None, :] + sq * shocks.eg)
    z = u * math.sqrt(1.0 - kappa) * (sr * shocks.fh[:, None, :] + sq * shocks.eh)
    m = np.zeros_like(z)
    lam = np.ones_like(z)
    n_lv = buy.shape[2]
    # session t (index t+PRE) uses the level of session t−1, t = 1..n_lv−1
    tgt = slice(PRE + 1, PRE + n_lv)
    b2 = buy[:, :, :-1] >= 2
    s2 = sell[:, :, :-1] >= 2
    m[:, :, tgt] = params.mu_b * b2 + params.mu_s * s2
    lam[:, :, tgt] = np.where(s2, params.lam_s, 1.0)
    h = m + lam * z
    g[:, :, 0] = 0.0
    h[:, :, 0] = 0.0
    return g, h


def prices(shocks: Shocks, buy: np.ndarray, sell: np.ndarray, rho: float,
           params: EffectParams, kappa: float = KAPPA) -> Market:
    """O_t = C_{t−1}·e^{g_t}, C_t = O_t·e^{h_t} (§7.1)."""
    g, h = log_steps(shocks, buy, sell, rho, params, kappa)
    logc = np.cumsum(g + h, axis=2)
    closes = np.exp(logc)
    opens = np.empty_like(closes)
    opens[:, :, 1:] = closes[:, :, :-1] * np.exp(g[:, :, 1:])
    opens[:, :, 0] = np.nan
    us = SPY_VOL / math.sqrt(252.0)
    gs = us * math.sqrt(kappa) * shocks.fg
    hs = us * math.sqrt(1.0 - kappa) * shocks.fh
    gs[:, 0] = 0.0
    hs[:, 0] = 0.0
    spy_c = np.exp(np.cumsum(gs + hs, axis=1))
    spy_o = np.empty_like(spy_c)
    spy_o[:, 1:] = spy_c[:, :-1] * np.exp(gs[:, 1:])
    spy_o[:, 0] = np.nan
    return Market(opens, closes, spy_o, spy_c)


# ---------------------------------------------------------------------------
# Samples (§1.2, §2–§3, measured exactly as in the real definition)


@dataclass
class Samples:
    dataset: np.ndarray     # (m,) which data set of the batch
    stock: np.ndarray
    direction: np.ndarray   # 0 = BUY, 1 = SELL
    session: np.ndarray     # S
    entry: np.ndarray       # E = S + 1 (time-axis index)
    level: np.ndarray
    excess: np.ndarray      # x (float, memory only)
    mdd: np.ndarray
    sigma: np.ndarray
    other_level: np.ndarray  # the other direction's level at S (reporting)


def signal_mask(levels: np.ndarray, t_len: int) -> np.ndarray:
    """(k, N_STOCKS, t_len−1) bool: signal at S = 0..T−2 (START at 0, then any change)."""
    lv = levels[:, :, : t_len - 1]
    sig = np.zeros(lv.shape, dtype=bool)
    sig[:, :, 0] = True
    sig[:, :, 1:] = lv[:, :, 1:] != lv[:, :, :-1]
    return sig


def rolling_sigma(closes: np.ndarray, sessions: np.ndarray, stock: np.ndarray,
                  dataset: np.ndarray) -> np.ndarray:
    """σ over the 252 close-to-close simple returns ending at S, ×√252 (§3.1)."""
    return sigma_of_returns(closes[..., 1:] / closes[..., :-1] - 1.0, sessions, stock, dataset)


def sigma_of_returns(q: np.ndarray, sessions: np.ndarray, stock: np.ndarray,
                     dataset: np.ndarray) -> np.ndarray:
    """rolling_sigma from the simple returns themselves; q at index j ↔ array index j+1."""
    c1 = np.concatenate([np.zeros(q.shape[:-1] + (1,)), np.cumsum(q, axis=-1)], axis=-1)
    c2 = np.concatenate([np.zeros(q.shape[:-1] + (1,)), np.cumsum(q * q, axis=-1)], axis=-1)
    w = C.VOL_WINDOW
    end = sessions + PRE                    # array index of S; its return is q[end−1]
    hi, lo = end, end - w                   # q indices lo..hi−1
    s1 = c1[dataset, stock, hi] - c1[dataset, stock, lo]
    s2 = c2[dataset, stock, hi] - c2[dataset, stock, lo]
    var = (s2 - s1 * s1 / w) / (w - 1)
    return np.sqrt(np.maximum(var, 0.0) * 252.0)


def window_outcomes(mkt: Market, dataset, stock, session):
    """x = r_stock − r_SPY and MDD over E..R from o_E (no dividends in the model)."""
    e = session + 1 + PRE
    cols = e[:, None] + np.arange(C.HOLD_DAYS)[None, :]
    path = mkt.closes[dataset[:, None], stock[:, None], cols]
    o = mkt.opens[dataset, stock, e]
    r = path[:, -1] / o - 1.0
    spy = mkt.spy_close[dataset[:, None], cols]
    r_spy = spy[:, -1] / mkt.spy_open[dataset, e] - 1.0
    peak = np.maximum.accumulate(np.concatenate([o[:, None], path], axis=1), axis=1)[:, 1:]
    mdd = np.max(1.0 - path / peak, axis=1)
    return r - r_spy, mdd


def build_samples(mkt: Market, buy: np.ndarray, sell: np.ndarray, t_len: int) -> Samples:
    parts = []
    for direction, lv, other in ((0, buy, sell), (1, sell, buy)):
        ds, st, ss = np.nonzero(signal_mask(lv, t_len))
        parts.append((ds, st, ss, np.full(ds.shape, direction), lv[ds, st, ss], other[ds, st, ss]))
    ds = np.concatenate([p[0] for p in parts])
    st = np.concatenate([p[1] for p in parts])
    ss = np.concatenate([p[2] for p in parts])
    dr = np.concatenate([p[3] for p in parts])
    lv = np.concatenate([p[4] for p in parts])
    ot = np.concatenate([p[5] for p in parts])
    x, mdd = window_outcomes(mkt, ds, st, ss)
    sig = rolling_sigma(mkt.closes, ss, st, ds)
    return Samples(ds, st, dr, ss, ss + 1, lv, x, mdd, sig, ot)


def events(sm: Samples):
    """Per-sample (B1 event, B2 event, B3 event, B3 vol-ok) as bool arrays."""
    out = sm.excess > float(C.OUT_THRESHOLD)
    under = sm.excess < float(C.UNDER_THRESHOLD)
    vol_ok = (sm.sigma >= float(C.VOL_MIN)) & (sm.sigma <= float(C.VOL_MAX))
    b3 = vol_ok & (sm.mdd >= sm.sigma * math.sqrt(C.HOLD_DAYS / 252.0))
    return out, under, b3, vol_ok


# ---------------------------------------------------------------------------
# Day vectors and exclusions


def day_vectors(sm: Samples, t_len: int, excl_b1=None, excl_sell=None, excl_b3=None):
    """Day vectors for one data set plus excluded counts per (question, group).

    excl_* are boolean masks over samples: excl_b1 removes BUY samples from B1,
    excl_sell removes SELL samples from B2 and B3 (§2.5 codes), excl_b3 removes
    SELL samples from B3 only (VOL codes). VOL_OUT_OF_RANGE / VOL_UNAVAILABLE
    from the model itself is added to excl_b3.
    """
    out, under, b3, vol_ok = events(sm)
    m = len(sm.level)
    none = np.zeros(m, dtype=bool)
    excl_b1 = none if excl_b1 is None else excl_b1
    excl_sell = none if excl_sell is None else excl_sell
    excl_b3 = (none if excl_b3 is None else excl_b3) | ~vol_ok
    arr = np.zeros((t_len, 2 * len(S.SLOTS)), dtype=np.int64)
    excluded = {}
    groups = ((C.GROUP_HIGH, sm.level >= 2), (C.GROUP_ZERO, sm.level == 0))
    spec = (("B1", sm.direction == 0, out, excl_b1),
            ("B2", sm.direction == 1, under, excl_sell),
            ("B3", sm.direction == 1, b3, excl_sell | excl_b3))
    for q, base, ev, ex in spec:
        for gname, gmask in groups:
            i = S.SLOTS.index((q, gname))
            sel = base & gmask
            obs = sel & ~ex
            np.add.at(arr[:, 2 * i], sm.entry[obs], 1)
            np.add.at(arr[:, 2 * i + 1], sm.entry[obs & ev], 1)
            n_ex = int((sel & ex).sum())
            if n_ex:
                excluded[(q, gname)] = n_ex
    days = [tuple(row) for row in arr.tolist()]
    return days, excluded


# ---------------------------------------------------------------------------
# numpy bootstrap draws, identical to stats.draw


_GAMMA = np.uint64(0x9E3779B97F4A7C15)
_M1 = np.uint64(0xBF58476D1CE4E5B9)
_M2 = np.uint64(0x94D049BB133111EB)


def splitmix64_np(x: np.ndarray) -> np.ndarray:
    """Vectorised rng.splitmix64 on uint64 (wrapping arithmetic)."""
    with np.errstate(over="ignore"):
        z = x.astype(np.uint64) + _GAMMA
        z = (z ^ (z >> np.uint64(30))) * _M1
        z = (z ^ (z >> np.uint64(27))) * _M2
        return z ^ (z >> np.uint64(31))


def block_starts_np(seed: int, replicates: int, n_blocks: int, t_len: int) -> np.ndarray:
    """(B, n_blocks) start indices = key(seed, b, j) mod T, as rng.block_starts."""
    if seed < 0:
        raise ValueError("seed must be non-negative")
    k1 = splitmix64_np(np.array([seed & ((1 << 64) - 1)], dtype=np.uint64))
    k2 = splitmix64_np(k1 ^ np.arange(replicates, dtype=np.uint64))
    k3 = splitmix64_np(k2[:, None] ^ np.arange(n_blocks, dtype=np.uint64)[None, :])
    return (k3 % np.uint64(t_len)).astype(np.int64)


def fast_draw(days: Sequence[S.Day], *, seed: int = C.BOOTSTRAP_SEED,
              replicates: int = C.REPLICATES, block_len: int = C.BLOCK_LENGTH) -> S.Draws:
    """Same Draws as stats.draw (equal totals and fingerprint), computed with numpy."""
    t_len = len(days)
    if t_len == 0:
        raise ValueError("empty time axis")
    if not (type(seed) is int and type(replicates) is int and type(block_len) is int):
        raise S.InvariantViolation("bootstrap draws must be tuples of ints")
    n_blocks = -(-t_len // block_len)
    starts = block_starts_np(seed, replicates, n_blocks, t_len)
    idx = ((starts[:, :, None] + np.arange(block_len)[None, None, :]) % t_len)
    idx = idx.reshape(replicates, n_blocks * block_len)[:, :t_len]
    flat = idx + (np.arange(replicates) * t_len)[:, None]
    counts = np.bincount(flat.ravel(), minlength=replicates * t_len).reshape(replicates, t_len)
    arr = np.asarray(days, dtype=np.int64)
    totals = tuple(tuple(row) for row in (counts @ arr).tolist())
    return S.Draws(seed, replicates, block_len, t_len, totals,
                   S._draws_fingerprint(seed, replicates, block_len, t_len, totals))


# ---------------------------------------------------------------------------
# One outer replicate


@dataclass
class Dataset:
    days: list
    excluded: dict
    testable_pre: dict
    reasons: dict
    group_sizes: dict          # (q, group) -> observed n
    ge2_share: tuple           # (buy, sell) share of level ≥ 2 among signals
    both_ge2_share: float      # share of stock-days with buy ≥ 2 and sell ≥ 2
    b3_base_rate: Optional[float]


def make_dataset(sc: Scenario, g: int, r: int, params: EffectParams,
                 kappa: float = KAPPA, s_index: Optional[int] = None) -> Dataset:
    t_len, rho, d = COMBOS[g]
    s = scenario_index(sc.sid) if s_index is None else s_index
    rng = np.random.Generator(np.random.PCG64(dataset_seed(s, g, r)))
    n_lv = t_len + C.HOLD_DAYS - 1
    buy = level_paths(rng, 1, n_lv, d)
    sell = level_paths(rng, 1, n_lv, d)
    shocks = draw_shocks(rng, 1, PRE + n_lv)
    mkt = prices(shocks, buy, sell, rho, params, kappa)
    sm = build_samples(mkt, buy, sell, t_len)
    excl_b1 = excl_sell = excl_b3 = None
    if sc.real_exclusion:
        # chosen at random, independent of outcomes: exactly round(15% · n) samples
        dirn = 0 if sc.real_exclusion == "R1" else 1
        cand = np.nonzero(sm.direction == dirn)[0]
        pick = rng.choice(cand, size=int(round(REAL_EXCLUSION_SHARE * len(cand))), replace=False)
        mask = np.zeros(len(sm.level), dtype=bool)
        mask[pick] = True
        if sc.real_exclusion == "R1":
            excl_b1 = mask
        elif sc.real_exclusion == "R23":
            excl_sell = mask
        else:
            excl_b3 = mask
    days, excluded = day_vectors(sm, t_len, excl_b1, excl_sell, excl_b3)
    pre = S.preconditions(days, excluded, t_len)
    testable = {q: pre[q][0] for q in C.QUESTIONS}
    reasons = {q: pre[q][1] for q in C.QUESTIONS}
    if sc.designated_untestable:
        testable[sc.designated_untestable] = False
        reasons[sc.designated_untestable] = "DESIGNATED"
    tot = S.sum_days(days)
    sizes = {slot: S._ne(tot, *slot)[0] for slot in S.SLOTS}
    buy_m, sell_m = sm.direction == 0, sm.direction == 1
    _, _, b3, vol_ok = events(sm)
    lv_b, lv_s = buy[0, :, :t_len], sell[0, :, :t_len]
    sel = sell_m & vol_ok
    return Dataset(
        days=days, excluded=excluded, testable_pre=testable, reasons=reasons,
        group_sizes=sizes,
        ge2_share=(float((sm.level[buy_m] >= 2).mean()), float((sm.level[sell_m] >= 2).mean())),
        both_ge2_share=float(((lv_b >= 2) & (lv_s >= 2)).mean()),
        b3_base_rate=float(b3[sel].mean()) if sel.any() else None)


def run_replicate(sc: Scenario, g: int, r: int, params: EffectParams, *,
                  procedures=("MAXT", "HOLM", "BONFERRONI"), b_inner: int = C.SIM_INNER_REPS,
                  block_len: int = C.BLOCK_LENGTH, kappa: float = KAPPA,
                  s_index: Optional[int] = None) -> dict:
    """Evaluate one synthetic data set with each procedure via stats.evaluate."""
    s = scenario_index(sc.sid) if s_index is None else s_index
    ds = make_dataset(sc, g, r, params, kappa, s)
    seed = dataset_seed(s, g, r)
    out = {"dataset": ds, "procedures": {}}
    for proc in procedures:
        res = S.evaluate(ds.days, ds.testable_pre, procedure=proc, seed=seed,
                         replicates=b_inner, block_len=block_len, draw_fn=fast_draw)
        out["procedures"][proc] = res
    return out


def errors(sc: Scenario, result: dict) -> dict:
    """mdFWER components for one evaluated data set (§7.5).

    A rejection is counted before the §4.2 downgrade (rejected flag), which can
    only turn rejections into INCONCLUSIVE and so never lowers the error count.
    """
    res = result["results"]
    false_rej = False
    dir_err = False
    rejected_effect = 0
    wrong_effect = 0
    power = {}
    for k, q in enumerate(C.QUESTIONS):
        r = res[q]
        delta = sc.targets[k]
        if not r.rejected:
            power[q] = False
            continue
        if delta == 0:
            false_rej = True
            power[q] = False
            continue
        rejected_effect += 1
        right = (r.d_hat > 0) == (delta > 0)
        power[q] = right
        if not right:
            dir_err = True
            wrong_effect += 1
    return {"md_error": false_rej or dir_err, "dir_error": dir_err, "power": power,
            "rejected_effect": rejected_effect, "wrong_effect": wrong_effect}


@dataclass
class CellSummary:
    sid: str
    combo: int
    reps: int
    md_errors: dict = field(default_factory=dict)       # proc -> count
    dir_errors: dict = field(default_factory=dict)      # proc -> DE_any count
    rejected_effect: dict = field(default_factory=dict)
    wrong_effect: dict = field(default_factory=dict)
    power: dict = field(default_factory=dict)           # proc -> {q: count}
    testable: dict = field(default_factory=dict)        # q -> count testable (pre and final, MAXT)
    reasons: dict = field(default_factory=dict)         # q -> {reason: count}
    group_sizes: dict = field(default_factory=dict)     # "q:g" -> (min, median, max)
    ge2_share: tuple = (0.0, 0.0)
    both_ge2_share: float = 0.0
    b3_base_rate: Optional[float] = None
    common_rate_min: Optional[float] = None
    corr_sim: dict = field(default_factory=dict)        # "q1-q2" -> corr of d̂ across reps
    corr_boot: dict = field(default_factory=dict)       # "q1-q2" -> mean bootstrap corr of d*

    def upper(self, proc: str) -> float:
        return S.clopper_pearson_upper(self.md_errors[proc], self.reps)

    def passes(self, proc: str) -> bool:
        return self.upper(proc) <= float(C.SIM_TOLERANCE)


def _corr(a, b):
    a, b = np.asarray(a, dtype=float), np.asarray(b, dtype=float)
    if len(a) < 3 or a.std() == 0 or b.std() == 0:
        return None
    return float(np.corrcoef(a, b)[0, 1])


def run_cell(sid: str, g: int, params: EffectParams, reps: Sequence[int], *,
             procedures=("MAXT", "HOLM", "BONFERRONI"), b_inner: int = C.SIM_INNER_REPS,
             block_len: int = C.BLOCK_LENGTH, kappa: float = KAPPA) -> CellSummary:
    """Run the outer replicates `reps` (e.g. range(10_000) or one shard of it)."""
    sc = ALL_SCENARIOS[scenario_index(sid)]
    reps = list(reps)
    cs = CellSummary(sid, g, len(reps))
    for p in procedures:
        cs.md_errors[p] = cs.dir_errors[p] = cs.rejected_effect[p] = cs.wrong_effect[p] = 0
        cs.power[p] = {q: 0 for q in C.QUESTIONS}
    cs.testable = {q: 0 for q in C.QUESTIONS}
    cs.reasons = {q: {} for q in C.QUESTIONS}
    sizes = {slot: [] for slot in S.SLOTS}
    ge2, both, base = [], [], []
    dhat = {q: [] for q in C.QUESTIONS}
    bcorr = {}
    rate_min = None
    pairs = [(a, b) for i, a in enumerate(C.QUESTIONS) for b in C.QUESTIONS[i + 1:]]
    for r in reps:
        out = run_replicate(sc, g, r, params, procedures=procedures, b_inner=b_inner,
                            block_len=block_len, kappa=kappa)
        ds = out["dataset"]
        for slot in S.SLOTS:
            sizes[slot].append(ds.group_sizes[slot])
        ge2.append(ds.ge2_share)
        both.append(ds.both_ge2_share)
        if ds.b3_base_rate is not None:
            base.append(ds.b3_base_rate)
        for p in procedures:
            res = out["procedures"][p]
            e = errors(sc, res)
            cs.md_errors[p] += e["md_error"]
            cs.dir_errors[p] += e["dir_error"]
            cs.rejected_effect[p] += e["rejected_effect"]
            cs.wrong_effect[p] += e["wrong_effect"]
            for q in C.QUESTIONS:
                cs.power[p][q] += e["power"][q]
        first = out["procedures"][procedures[0]]
        for q in C.QUESTIONS:
            rq = first["results"][q]
            if rq.testable:
                cs.testable[q] += 1
            else:
                cs.reasons[q][rq.reason] = cs.reasons[q].get(rq.reason, 0) + 1
            if rq.d_hat is not None:
                dhat[q].append(float(rq.d_hat))
        bs = first.get("bootstrap")
        if bs is not None:
            rate = float(bs.common_rate)
            rate_min = rate if rate_min is None else min(rate_min, rate)
            for a, b in pairs:
                if a in bs.dstar and b in bs.dstar:
                    c = _corr(bs.dstar[a], bs.dstar[b])
                    if c is not None:
                        bcorr.setdefault(f"{a}-{b}", []).append(c)
    cs.group_sizes = {f"{q}:{gname}": (int(min(v)), float(np.median(v)), int(max(v)))
                      for (q, gname), v in sizes.items() if v}
    if ge2:
        cs.ge2_share = tuple(float(x) for x in np.mean(np.asarray(ge2), axis=0))
        cs.both_ge2_share = float(np.mean(both))
    cs.b3_base_rate = float(np.mean(base)) if base else None
    cs.common_rate_min = rate_min
    for a, b in pairs:
        n = min(len(dhat[a]), len(dhat[b]))
        if n == len(reps):
            cs.corr_sim[f"{a}-{b}"] = _corr(dhat[a], dhat[b])
        if bcorr.get(f"{a}-{b}"):
            cs.corr_boot[f"{a}-{b}"] = float(np.mean(bcorr[f"{a}-{b}"]))
    return cs


# ---------------------------------------------------------------------------
# Selection rule (§7.6), fixed before any real data


def select_procedure(cells: Sequence[CellSummary], expected_cells: int = len(SCENARIOS) * len(COMBOS)) -> str:
    """maxT if every cell passes, else Holm, else Bonferroni, else DESCRIPTIVE.

    Only the 19 pre-registered scenarios × 12 combinations at L = 20 count; the
    caller passes exactly those cells. A missing cell is an error, not a pass.
    """
    keys = {(c.sid, c.combo) for c in cells}
    want = {(sc.sid, g) for sc in SCENARIOS for g in range(len(COMBOS))}
    if len(cells) != expected_cells or keys != want:
        raise S.InvariantViolation("calibration result does not cover exactly the 228 cells")
    for proc in ("MAXT", "HOLM", "BONFERRONI"):
        if all(c.passes(proc) for c in cells):
            return proc
    return "DESCRIPTIVE"


# ---------------------------------------------------------------------------
# Effect calibration (§7.2) and moment check (§7.2a)


def moment_components(params: EffectParams, rho: float, kappa: float = KAPPA) -> float:
    """a_max over every Laplace component of every stock and SPY (§7.2a).

    λ is the larger of 1 and λ_S (the values used in the cell)."""
    lam = max(1.0, params.lam_s)
    comps = []
    for s in STOCK_VOLS:
        u = s / math.sqrt(252.0)
        comps += [u * math.sqrt(kappa) * math.sqrt(rho),
                  u * math.sqrt(kappa) * math.sqrt(1.0 - rho),
                  lam * u * math.sqrt(1.0 - kappa) * math.sqrt(rho),
                  lam * u * math.sqrt(1.0 - kappa) * math.sqrt(1.0 - rho)]
    u = SPY_VOL / math.sqrt(252.0)
    comps += [u * math.sqrt(kappa), u * math.sqrt(1.0 - kappa)]
    return max(abs(a) for a in comps)


def moment_ok(params: EffectParams, rho: float, kappa: float = KAPPA) -> bool:
    return moment_components(params, rho, kappa) < MOMENT_LIMIT


def pilot_differences(g: int, params: EffectParams, *, n_chunks: int, chunk_size: int,
                      kappa: float = KAPPA) -> tuple:
    """Pooled (d1, d2, d3) and window counts over fixed pilot data (CRN)."""
    t_len, rho, d = COMBOS[g]
    n_lv = t_len + C.HOLD_DAYS - 1
    acc = {k: [0, 0, 0, 0] for k in ("B1", "B2", "B3")}   # e_hi, n_hi, e_zero, n_zero
    n_buy = n_sell = 0
    for chunk in range(n_chunks):
        ss = np.random.SeedSequence(C.SIM_SEED, spawn_key=(CALIB_KEY, g, chunk))
        rng = np.random.Generator(np.random.PCG64(ss))
        buy = level_paths(rng, chunk_size, n_lv, d)
        sell = level_paths(rng, chunk_size, n_lv, d)
        shocks = draw_shocks(rng, chunk_size, PRE + n_lv)
        sm = build_samples(prices(shocks, buy, sell, rho, params, kappa), buy, sell, t_len)
        out, under, b3, vol_ok = events(sm)
        b, s_ = sm.direction == 0, sm.direction == 1
        hi, zero = sm.level >= 2, sm.level == 0
        for key, base, ev in (("B1", b, out), ("B2", s_, under), ("B3", s_ & vol_ok, b3)):
            a = acc[key]
            a[0] += int(ev[base & hi].sum()); a[1] += int((base & hi).sum())
            a[2] += int(ev[base & zero].sum()); a[3] += int((base & zero).sum())
        n_buy += int(b.sum()); n_sell += int(s_.sum())
    d_hat = tuple(acc[k][0] / acc[k][1] - acc[k][2] / acc[k][3] for k in ("B1", "B2", "B3"))
    return d_hat, n_buy, n_sell


@dataclass
class Calibration:
    sid: str
    combo: int
    params: EffectParams
    achieved: tuple
    windows: tuple            # (buy windows, sell windows)
    iterations: int
    feasible: bool
    moment_a_max: float
    overcalibrated: bool
    note: str = ""


def _free_params(targets: tuple) -> list:
    """Parameters that are exactly null by independence stay fixed (§7.2).

    Buy and sell chains are independent, so μ_B = 0 gives d1 = 0 exactly and
    (μ_S, λ_S) = (0, 1) gives d2 = d3 = 0 exactly, whatever the other effects.
    """
    free = []
    if targets[0] != 0:
        free.append("mu_b")
    if targets[1] != 0 or targets[2] != 0:
        free += ["mu_s", "log_lam_s"]
    return free


def _with(params: EffectParams, name: str, v: float) -> EffectParams:
    if name == "mu_b":
        return EffectParams(v, params.mu_s, params.lam_s)
    if name == "mu_s":
        return EffectParams(params.mu_b, v, params.lam_s)
    return EffectParams(params.mu_b, params.mu_s, math.exp(v))


def _get(params: EffectParams, name: str) -> float:
    return {"mu_b": params.mu_b, "mu_s": params.mu_s, "log_lam_s": math.log(params.lam_s)}[name]


def calibrate(sid: str, g: int, *, n_chunks: int, chunk_size: int, max_iter: int = 12,
              kappa: float = KAPPA, step: float = 1e-3) -> Calibration:
    """Damped Newton on common random numbers to hit (δ1, δ2, δ3) within 0.005.

    Pilot size n_chunks × chunk_size data sets; the full calibration must reach
    at least CALIB_MIN_WINDOWS windows (checked by the calibration script).
    """
    sc = ALL_SCENARIOS[scenario_index(sid)]
    target = np.asarray(sc.targets, dtype=float)
    free = _free_params(sc.targets)
    params = NULL_PARAMS
    t_len, rho, _ = COMBOS[g]

    def f(p):
        dh, nb, ns = pilot_differences(g, p, n_chunks=n_chunks, chunk_size=chunk_size, kappa=kappa)
        return np.asarray(dh) - target, (nb, ns), dh

    res, win, dh = f(params)
    it = 0
    while free and np.max(np.abs(res)) > CALIB_TOLERANCE and it < max_iter:
        it += 1
        jac = np.zeros((3, len(free)))
        for j, name in enumerate(free):
            h = step if name != "log_lam_s" else 0.05
            r2, _, _ = f(_with(params, name, _get(params, name) + h))
            jac[:, j] = (r2 - res) / h
        delta, *_ = np.linalg.lstsq(jac, -res, rcond=None)
        damp = 1.0
        for _ in range(6):
            cand = params
            for j, name in enumerate(free):
                cand = _with(cand, name, _get(params, name) + damp * float(delta[j]))
            r_new, w_new, d_new = f(cand)
            if np.max(np.abs(r_new)) < np.max(np.abs(res)):
                params, res, win, dh = cand, r_new, w_new, d_new
                break
            damp /= 2
        else:
            break
    feasible = bool(np.max(np.abs(res)) <= CALIB_TOLERANCE)
    a_max = moment_components(params, rho, kappa)
    if a_max >= MOMENT_LIMIT:
        feasible = False
    over = not (OVERCALIBRATION[0] <= params.lam_s <= OVERCALIBRATION[1])
    return Calibration(sid, g, params, tuple(float(x) for x in dh), win, it, feasible,
                       a_max, over)
