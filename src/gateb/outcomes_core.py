"""Gate B per-sample outcome math (pre-registration §2.3, §2.4, §3.1), stdlib only.

Pure functions over in-memory numbers. Nothing here reads data, logs or writes
files. Callers keep every input and every return value in memory only (G4):
prices, dividends, returns, V_t, MDD and σ are raw or recoverable values and
must never reach a log, an exception message or an output file. Only the
categories returned by `classify` may be stored.

The simulation (sim.py) has a vectorised numpy version of the same formulas;
tests check that both agree on random paths.
"""
from __future__ import annotations

import math
from typing import Mapping, Optional, Sequence

from . import constants as C

# Outcome category codes (§3.1). These are the only values that may leave memory.
OUT, UNDER, NEUTRAL = "OUT", "UNDER", "NEUTRAL"
VOL_OK, VOL_UNAVAILABLE, VOL_OUT_OF_RANGE = "OK", "VOL_UNAVAILABLE", "VOL_OUT_OF_RANGE"


def total_return_path(open_e: float, closes: Sequence[float],
                      dividends: Mapping[int, float]) -> list[float]:
    """V_t = c_t × F_t for t = E..R (§2.3).

    closes[k] is the close of session E+k (k = 0..R−E). dividends maps an offset
    k (ex-date = session E+k) to the split-consistent cash amount per share.
    Ex-date E (k = 0) is excluded: an E-open buyer does not receive it.
    Reinvestment at the ex-date close: F_t = Π_{0 < k ≤ t} (1 + D_k / c_k).
    """
    if not open_e > 0 or not closes or any(not c > 0 for c in closes):
        raise ValueError("prices must be positive")
    for k, d in dividends.items():
        if not (type(k) is int and 0 <= k < len(closes)) or d < 0:
            raise ValueError("dividend offsets must be in range and amounts non-negative")
    f = 1.0
    out = []
    for k, c in enumerate(closes):
        if k > 0 and k in dividends:
            f *= 1.0 + dividends[k] / c
        out.append(c * f)
    return out


def total_return(open_e: float, path: Sequence[float]) -> float:
    """r = V_R / o_E − 1."""
    return path[-1] / open_e - 1.0


def max_drawdown(open_e: float, path: Sequence[float]) -> float:
    """MDD = max_t (1 − V_t / max(o_E, max_{s ≤ t} V_s)) over t = E..R (§2.4). ≥ 0."""
    peak = open_e
    mdd = 0.0
    for v in path:
        if v > peak:
            peak = v
        dd = 1.0 - v / peak
        if dd > mdd:
            mdd = dd
    return mdd


def close_based_mae(open_e: float, path: Sequence[float]) -> float:
    """CLOSE_BASED_MAE = max(0, 1 − min_t V_t / o_E) (auxiliary)."""
    return max(0.0, 1.0 - min(path) / open_e)


def daily_total_returns(closes: Sequence[Optional[float]],
                        dividends: Mapping[int, float]) -> list[Optional[float]]:
    """q_t = V'_t / V'_{t−1} − 1 = (c_t + D_t) / c_{t−1} − 1 (§3.1).

    closes[j] is the close of consecutive NYSE session j (None if missing).
    Returns a list of the same length; entry 0 and any entry whose own or
    previous close is missing are None (no return across a missing session).
    """
    out: list[Optional[float]] = [None]
    for j in range(1, len(closes)):
        c0, c1 = closes[j - 1], closes[j]
        if c0 is None or c1 is None:
            out.append(None)
            continue
        if not (c0 > 0 and c1 > 0):
            raise ValueError("prices must be positive")
        out.append((c1 + dividends.get(j, 0.0)) / c0 - 1.0)
    return out


def annual_volatility(window_returns: Sequence[Optional[float]]) -> tuple[str, Optional[float]]:
    """σ over the 252-session window ending at S (§3.1).

    window_returns are the returns of exactly the VOL_WINDOW sessions whose last
    one is S (None where the return is not valid). σ = sample sd (n − 1) of the
    valid returns × √252. Status VOL_UNAVAILABLE if fewer than 200 valid returns,
    VOL_OUT_OF_RANGE if σ < 0.05 or σ > 3.00.
    """
    if len(window_returns) != C.VOL_WINDOW:
        raise ValueError("window must have exactly VOL_WINDOW sessions")
    xs = [q for q in window_returns if q is not None]
    if len(xs) < C.VOL_MIN_RETURNS:
        return VOL_UNAVAILABLE, None
    m = math.fsum(xs) / len(xs)
    sd = math.sqrt(math.fsum((x - m) ** 2 for x in xs) / (len(xs) - 1))
    sigma = sd * math.sqrt(252.0)
    if sigma < float(C.VOL_MIN) or sigma > float(C.VOL_MAX):
        return VOL_OUT_OF_RANGE, sigma
    return VOL_OK, sigma


def b3_threshold(sigma: float) -> float:
    """h = σ × √(20/252)."""
    return sigma * math.sqrt(C.HOLD_DAYS / 252.0)


def excess_category(x: float) -> str:
    """OUT if x > +0.5%p, UNDER if x < −0.5%p, else NEUTRAL (§3.1)."""
    if x > float(C.OUT_THRESHOLD):
        return OUT
    if x < float(C.UNDER_THRESHOLD):
        return UNDER
    return NEUTRAL


def classify(stock_open: float, stock_closes: Sequence[float], stock_divs: Mapping[int, float],
             spy_open: float, spy_closes: Sequence[float], spy_divs: Mapping[int, float],
             vol: tuple[str, Optional[float]]) -> dict:
    """Categories for one sample: excess category, B3 event (or exclusion code).

    Returns only categories: {"excess": OUT|UNDER|NEUTRAL,
    "b3": True|False|VOL_UNAVAILABLE|VOL_OUT_OF_RANGE}.
    """
    if len(stock_closes) != C.HOLD_DAYS or len(spy_closes) != C.HOLD_DAYS:
        raise ValueError("holding window must be HOLD_DAYS sessions")
    v = total_return_path(stock_open, stock_closes, stock_divs)
    w = total_return_path(spy_open, spy_closes, spy_divs)
    x = total_return(stock_open, v) - total_return(spy_open, w)
    status, sigma = vol
    if status != VOL_OK:
        b3 = status
    else:
        b3 = max_drawdown(stock_open, v) >= b3_threshold(sigma)
    return {"excess": excess_category(x), "b3": b3}
