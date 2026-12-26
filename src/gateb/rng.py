"""Deterministic bootstrap index generator (splitmix64).

The same integers are produced by the pure-Python measurement path and by
the numpy-accelerated simulation path, so both use identical resamples.
Keyed by (seed, replicate, block); no global state.
"""
from __future__ import annotations

_MASK = (1 << 64) - 1
_GAMMA = 0x9E3779B97F4A7C15


def splitmix64(x: int) -> int:
    """One splitmix64 output for state x (finaliser of x + gamma)."""
    z = (x + _GAMMA) & _MASK
    z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & _MASK
    z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & _MASK
    return z ^ (z >> 31)


def key(*parts: int) -> int:
    """Fold integer parts into one 64-bit key: k = sm(k ^ part) per part."""
    k = 0
    for p in parts:
        if p < 0:
            raise ValueError("key parts must be non-negative")
        k = splitmix64(k ^ (p & _MASK))
    return k


def block_starts(seed: int, replicate: int, n_blocks: int, t_len: int) -> list[int]:
    """Start indices in [0, t_len) for the blocks of one replicate.

    u = key(seed, replicate, block) mod t_len. The modulo bias is below
    t_len / 2**64 and is part of the definition (both paths share it).
    """
    if t_len <= 0:
        raise ValueError("t_len must be positive")
    return [key(seed, replicate, j) % t_len for j in range(n_blocks)]


def circular_block_indices(seed: int, replicate: int, t_len: int, block_len: int) -> list[int]:
    """Day indices of one circular moving-block resample (length t_len)."""
    if block_len <= 0:
        raise ValueError("block_len must be positive")
    n_blocks = -(-t_len // block_len)
    out: list[int] = []
    for s in block_starts(seed, replicate, n_blocks, t_len):
        out.extend((s + i) % t_len for i in range(block_len))
    return out[:t_len]
