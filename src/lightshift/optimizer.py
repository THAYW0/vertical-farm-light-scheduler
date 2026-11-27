"""Exact single-group light placement by dynamic programming.

Given slot prices and a set of hard constraints, choose the on/off pattern for
one lighting group that delivers its target photoperiod at minimum cost.
Switching away from the most expensive slots is exactly what "peak shedding"
means here; the DP just does it optimally under the block constraints instead
of greedily.

Constraints handled:

* delivered light >= target photoperiod, using the fewest slots that achieve it
  (no surplus light, even when prices are negative)
* every light block >= ``min_on`` slots
* every dark gap between two light blocks >= ``min_off`` slots
* at most ``max_blocks`` light blocks per day
* forced-off slots (room blackout) and forced-on slots (staff illumination)
* switching buffers: every on/off switch inside the horizon costs
  ``buffer_minutes`` of light, because relays switch ``buffer_minutes`` after an
  hour boundary when turning on and before it when turning off. The DP counts
  these losses, so the delivered photoperiod is still met after buffering.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class GroupSolution:
    on: tuple[bool, ...]
    cost_eur: float
    delivered_minutes: int
    blocks: int
    switches: int


def solve_group(
    prices_eur_mwh: Sequence[float],
    power_kw: float,
    slot_minutes: int,
    target_minutes: int,
    *,
    min_on: int = 1,
    min_off: int = 1,
    max_blocks: int = 3,
    buffer_minutes: int = 0,
    forced_off: frozenset[int] = frozenset(),
    forced_on: frozenset[int] = frozenset(),
    cyclic: bool = False,
) -> GroupSolution | None:
    """Return the cheapest feasible schedule, or ``None`` if none exists.

    With ``cyclic=True`` the last slot is followed by the first one, so a state
    change across that seam also counts as a switch. Callers rotate the day so
    that slot 0 is inside the room blackout; then no block wraps the seam and
    the linear DP is exact for the periodic day.
    """
    n = len(prices_eur_mwh)
    if forced_on & forced_off:
        return None
    slot_h = slot_minutes / 60.0
    slot_cost = [p * power_kw * slot_h / 1000.0 for p in prices_eur_mwh]  # EUR per slot
    max_on = min(n, math.ceil((target_minutes + 2 * max_blocks * buffer_minutes) / slot_minutes) + 1)
    run_cap = max(min_on, min_off, 1)

    # state: (on_count, blocks, first_on, cur, run) -> (cost, parent_state)
    layers: list[dict[tuple, tuple[float, tuple | None]]] = []
    first: dict[tuple, tuple[float, tuple | None]] = {}
    for a in (0, 1):
        if (a and 0 in forced_off) or (not a and 0 in forced_on):
            continue
        key = (a, a, bool(a), a, 1)
        first[key] = (slot_cost[0] if a else 0.0, None)
    layers.append(first)

    for i in range(1, n):
        nxt: dict[tuple, tuple[float, tuple | None]] = {}
        allowed = (0,) if i in forced_off else (1,) if i in forced_on else (0, 1)
        for state, (cost, _) in layers[-1].items():
            on_count, blocks, first_on, cur, run = state
            for a in allowed:
                if a == cur:
                    nb, nrun = blocks, min(run + 1, run_cap)
                elif a == 1:  # off -> on
                    if blocks > 0 and run < min_off:
                        continue
                    if blocks + 1 > max_blocks:
                        continue
                    nb, nrun = blocks + 1, 1
                else:  # on -> off
                    if run < min_on:
                        continue
                    nb, nrun = blocks, 1
                non = on_count + a
                if non > max_on:
                    continue
                key = (non, nb, first_on, a, nrun)
                c = cost + (slot_cost[i] if a else 0.0)
                prev = nxt.get(key)
                if prev is None or c < prev[0] - 1e-12:
                    nxt[key] = (c, state)
        layers.append(nxt)

    best_key, best_rank = None, None
    for state, (cost, _) in layers[-1].items():
        on_count, blocks, first_on, cur, run = state
        if cur == 1 and run < min_on:
            continue
        switches = 2 * blocks - int(first_on) - int(cur == 1) + int(cyclic and first_on != (cur == 1))
        delivered = on_count * slot_minutes - buffer_minutes * switches
        if delivered < target_minutes or delivered - slot_minutes >= target_minutes:
            continue
        rank = (round(cost, 9), blocks, on_count)
        if best_rank is None or rank < best_rank:
            best_key, best_rank = state, rank
    if best_key is None:
        return None

    on = [False] * n
    key = best_key
    for i in range(n - 1, -1, -1):
        on[i] = bool(key[3])
        key = layers[i][key][1]
    on_count, blocks, first_on, cur, _ = best_key
    switches = 2 * blocks - int(first_on) - int(cur == 1) + int(cyclic and first_on != (cur == 1))
    return GroupSolution(
        on=tuple(on),
        cost_eur=layers[-1][best_key][0],
        delivered_minutes=on_count * slot_minutes - buffer_minutes * switches,
        blocks=blocks,
        switches=switches,
    )
