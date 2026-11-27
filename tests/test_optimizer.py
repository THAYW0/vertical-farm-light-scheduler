import itertools
import random

import pytest

from lightshift.optimizer import solve_group


def runs(on):
    out, cur, length = [], on[0], 0
    for v in on:
        if v == cur:
            length += 1
        else:
            out.append((cur, length))
            cur, length = v, 1
    out.append((cur, length))
    return out


def brute_force(prices, power, slot, target, min_on, min_off, max_blocks, buf, forced_off, forced_on):
    best = None
    n = len(prices)
    for bits in itertools.product((0, 1), repeat=n):
        if any(bits[i] for i in forced_off) or not all(bits[i] for i in forced_on):
            continue
        r = runs(bits)
        lit = [length for v, length in r if v]
        if len(lit) > max_blocks or any(length < min_on for length in lit):
            continue
        inner_off = [length for k, (v, length) in enumerate(r) if not v and 0 < k < len(r) - 1]
        if any(length < min_off for length in inner_off):
            continue
        switches = sum(1 for a, b in zip(bits, bits[1:]) if a != b)
        delivered = sum(bits) * slot - buf * switches
        if delivered < target or delivered - slot >= target:
            continue
        cost = sum(p for p, b in zip(prices, bits) if b) * power * slot / 60 / 1000
        if best is None or cost < best - 1e-12:
            best = cost
    return best


@pytest.mark.parametrize("seed", range(40))
def test_dp_matches_brute_force(seed):
    rng = random.Random(seed)
    n = 12
    prices = [round(rng.uniform(-10, 200), 1) for _ in range(n)]
    kw = dict(
        min_on=rng.choice([1, 2, 3]),
        min_off=rng.choice([1, 2]),
        max_blocks=rng.choice([1, 2, 3]),
        buffer_minutes=rng.choice([0, 2]),
        forced_off=frozenset(rng.sample(range(n), rng.choice([0, 2, 3]))),
    )
    target = rng.choice([3, 5, 7]) * 60 - rng.choice([0, 10])
    sol = solve_group(prices, 3.0, 60, target, **kw)
    ref = brute_force(
        prices,
        3.0,
        60,
        target,
        kw["min_on"],
        kw["min_off"],
        kw["max_blocks"],
        kw["buffer_minutes"],
        kw["forced_off"],
        frozenset(),
    )
    if ref is None:
        assert sol is None
    else:
        assert sol is not None
        assert sol.cost_eur == pytest.approx(ref, abs=1e-9)


def test_avoids_peak_and_meets_target():
    prices = [10] * 6 + [500] * 4 + [10] * 14
    sol = solve_group(prices, 1.0, 60, 16 * 60, min_on=1, max_blocks=3)
    assert sum(sol.on) == 16
    assert not any(sol.on[6:10])


def test_negative_prices_do_not_cause_extra_light():
    prices = [-50] * 24
    sol = solve_group(prices, 1.0, 60, 10 * 60)
    assert sum(sol.on) == 10


def test_buffer_needs_extra_slot_without_tolerance():
    prices = list(range(24))
    sol = solve_group(prices, 1.0, 60, 8 * 60, max_blocks=1, buffer_minutes=2)
    # the cheapest block starts at the horizon edge and switches once (-2 min),
    # so 8 slots fall short and 9 are needed
    assert sum(sol.on) == 9 and sol.delivered_minutes == 9 * 60 - 2
    cyc = solve_group(prices, 1.0, 60, 8 * 60, max_blocks=1, buffer_minutes=2, cyclic=True, forced_off=frozenset({0}))
    assert cyc.switches == 2 and cyc.delivered_minutes == 9 * 60 - 4


def test_forced_on_is_respected():
    prices = [10] * 12 + [999] + [10] * 11
    sol = solve_group(prices, 1.0, 60, 6 * 60, forced_on=frozenset({12}))
    assert sol.on[12]


def test_infeasible_returns_none():
    assert solve_group([1] * 24, 1.0, 60, 20 * 60, forced_off=frozenset(range(6))) is None
