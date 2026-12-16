"""Gate B outcome math (pre-registration §2.3, §2.4, §3.1). Synthetic numbers only."""
import math
import random

import pytest

from src.gateb import constants as C
from src.gateb import outcomes_core as O


def test_total_return_path_reinvests_after_entry_only():
    closes = [10.0, 11.0, 12.0]
    # ex-date at E (k=0) is not received; ex-date at k=1 reinvested at that close
    v = O.total_return_path(10.0, closes, {0: 5.0, 1: 1.1})
    assert v[0] == 10.0
    assert v[1] == pytest.approx(11.0 * 1.1)
    assert v[2] == pytest.approx(12.0 * 1.1)
    assert O.total_return(10.0, v) == pytest.approx(12.0 * 1.1 / 10.0 - 1.0)


def test_no_dividends_is_price_path():
    closes = [9.0, 8.0, 10.0]
    assert O.total_return_path(9.5, closes, {}) == closes


@pytest.mark.parametrize("bad", [
    dict(open_e=0.0, closes=[1.0], divs={}),
    dict(open_e=1.0, closes=[], divs={}),
    dict(open_e=1.0, closes=[1.0, -1.0], divs={}),
    dict(open_e=1.0, closes=[1.0, 2.0], divs={2: 0.1}),
    dict(open_e=1.0, closes=[1.0, 2.0], divs={1: -0.1}),
])
def test_total_return_path_rejects_bad_input(bad):
    with pytest.raises(ValueError):
        O.total_return_path(bad["open_e"], bad["closes"], bad["divs"])


def test_max_drawdown_uses_entry_open_as_first_peak():
    # open 10, closes never exceed it: MDD = 1 - min/10
    assert O.max_drawdown(10.0, [9.0, 8.0, 9.5]) == pytest.approx(0.2)
    # later peak 12 then 9: 0.25
    assert O.max_drawdown(10.0, [12.0, 9.0, 11.0]) == pytest.approx(0.25)
    # monotone up: 0
    assert O.max_drawdown(10.0, [10.5, 11.0]) == 0.0


def test_max_drawdown_matches_brute_force():
    rng = random.Random(7)
    for _ in range(200):
        o = rng.uniform(5, 15)
        path = [rng.uniform(5, 15) for _ in range(20)]
        brute = max(1 - path[t] / max([o] + path[: t + 1]) for t in range(20))
        assert O.max_drawdown(o, path) == pytest.approx(max(0.0, brute))


def test_close_based_mae():
    assert O.close_based_mae(10.0, [9.0, 11.0]) == pytest.approx(0.1)
    assert O.close_based_mae(10.0, [10.5, 11.0]) == 0.0


def test_daily_total_returns_skip_missing_and_add_dividend():
    q = O.daily_total_returns([10.0, 11.0, None, 12.0, 12.0], {4: 0.6})
    assert q[0] is None and q[2] is None and q[3] is None
    assert q[1] == pytest.approx(0.1)
    assert q[4] == pytest.approx(0.05)


def test_daily_total_returns_equal_ratio_of_reinvested_path():
    rng = random.Random(3)
    closes = [rng.uniform(50, 60) for _ in range(30)]
    divs = {5: 0.4, 17: 0.7}
    v = O.total_return_path(closes[0], closes, divs)
    q = O.daily_total_returns(closes, divs)
    for j in range(1, 30):
        assert q[j] == pytest.approx(v[j] / v[j - 1] - 1, rel=1e-12)


def test_annual_volatility_status_codes():
    assert O.annual_volatility([None] * C.VOL_WINDOW) == (O.VOL_UNAVAILABLE, None)
    few = [0.01] * 199 + [None] * (C.VOL_WINDOW - 199)
    assert O.annual_volatility(few)[0] == O.VOL_UNAVAILABLE
    flat = [0.0001 * ((-1) ** i) for i in range(C.VOL_WINDOW)]
    assert O.annual_volatility(flat)[0] == O.VOL_OUT_OF_RANGE
    rng = random.Random(1)
    xs = [rng.gauss(0, 0.02) for _ in range(C.VOL_WINDOW)]
    status, sigma = O.annual_volatility(xs)
    m = sum(xs) / len(xs)
    sd = math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1))
    assert status == O.VOL_OK and sigma == pytest.approx(sd * math.sqrt(252))
    with pytest.raises(ValueError):
        O.annual_volatility(xs[:-1])


def test_excess_category_thresholds_are_strict():
    assert O.excess_category(0.0051) == O.OUT
    assert O.excess_category(0.005) == O.NEUTRAL
    assert O.excess_category(-0.005) == O.NEUTRAL
    assert O.excess_category(-0.0051) == O.UNDER


def test_classify_returns_categories_only():
    closes = [10.0 - 0.1 * k for k in range(C.HOLD_DAYS)]
    spy = [100.0] * C.HOLD_DAYS
    out = O.classify(10.0, closes, {}, 100.0, spy, {}, (O.VOL_OK, 0.2))
    assert out == {"excess": O.UNDER, "b3": True}       # MDD 0.19 ≥ 0.2·√(20/252)
    out = O.classify(10.0, closes, {}, 100.0, spy, {}, (O.VOL_UNAVAILABLE, None))
    assert out["b3"] == O.VOL_UNAVAILABLE
    assert set(out) == {"excess", "b3"}
    with pytest.raises(ValueError):
        O.classify(10.0, closes[:-1], {}, 100.0, spy, {}, (O.VOL_OK, 0.2))
