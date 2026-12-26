from fractions import Fraction

import pytest

from src.gateb import constants as C
from src.gateb.rng import circular_block_indices, key, splitmix64


def test_splitmix64_reference_values():
    # Reference outputs of splitmix64 seeded with 0 (first three draws).
    state = 0
    outs = []
    for _ in range(3):
        outs.append(splitmix64(state))
        state = (state + 0x9E3779B97F4A7C15) & ((1 << 64) - 1)
    assert outs == [0xE220A8397B1DCDAF, 0x6E789E6AA1B965F4, 0x06C45D188009454F]


def test_key_is_order_sensitive_and_rejects_negative():
    assert key(1, 2) != key(2, 1)
    with pytest.raises(ValueError):
        key(-1)


def test_circular_blocks_shape_and_wrap():
    idx = circular_block_indices(7, 3, t_len=45, block_len=20)
    assert len(idx) == 45
    assert all(0 <= i < 45 for i in idx)
    # each block is consecutive modulo T
    for b in range(0, 45, 20):
        blk = idx[b:b + 20]
        assert all((blk[j + 1] - blk[j]) % 45 == 1 for j in range(len(blk) - 1))
    assert idx == circular_block_indices(7, 3, t_len=45, block_len=20)
    assert idx != circular_block_indices(7, 4, t_len=45, block_len=20)


def test_preregistered_constants_pinned():
    assert C.PREREG_VERSION == "v6.9"
    assert C.QUESTIONS == ("B1", "B2", "B3") and C.FAMILY_SIZE == 3
    assert C.ALPHA == Fraction(1, 20)
    assert C.SIGNAL_KINDS == ("START", "RECOVERY", "POST_GAP", "CHANGE")
    assert (C.OUT_THRESHOLD, C.UNDER_THRESHOLD) == (Fraction(1, 200), Fraction(-1, 200))
    assert (C.HOLD_DAYS, C.VOL_WINDOW, C.VOL_MIN_RETURNS) == (20, 252, 200)
    assert (C.VOL_MIN, C.VOL_MAX) == (Fraction(1, 20), Fraction(3))
    assert (C.MIN_OBSERVED_PER_GROUP, C.MIN_DISTINCT_ENTRY_DAYS, C.MIN_T) == (30, 10, 100)
    assert C.MAX_EXCLUSION_RATE == Fraction(1, 10)
    assert C.MIN_VALID_REPLICATE_RATE == Fraction(19, 20)
    assert C.MAX_CI_WIDTH == Fraction(1, 2)
    assert (C.BLOCK_LENGTH, C.SENSITIVITY_BLOCK_LENGTHS) == (20, (40, 60))
    assert (C.REPLICATES, C.BOOTSTRAP_SEED) == (10_000, 20261215)
    assert C.SIM_TOLERANCE == Fraction(3, 50)
    assert (C.SIM_OUTER_REPS, C.SIM_INNER_REPS, C.SIM_SEED) == (10_000, 999, 20261216)
