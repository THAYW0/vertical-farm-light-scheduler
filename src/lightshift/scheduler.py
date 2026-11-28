"""Two-stage deterministic lighting scheduler.

Stage 1, synchronized blackout
    Find the most expensive continuous block that keeps clear of working hours
    and switch every zone off together. All racks share one dark period, so no
    rack is lit while its neighbour is supposed to be dark (light bleed on open
    racks) and every crop gets one protected, continuous night.

Stage 2, selective peak shedding
    Place the remaining light hours of each zone in the cheapest slots that
    satisfy its block constraints. Priority zones are never split: they get one
    continuous block. Non-priority zones may be split into several blocks of at
    least ``min_light_block_minutes`` and are shed during the remaining price
    spikes. Finally, staff illumination is enforced: during shifts at least
    ``min_lit_groups`` zones stay on, added where it costs the least.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .config import Config, LightingGroup
from .optimizer import GroupSolution, solve_group
from .prices import PriceSeries


class InfeasibleScheduleError(RuntimeError):
    """No schedule satisfies all hard constraints."""


@dataclass(frozen=True)
class GroupPlan:
    group: LightingGroup
    on: tuple[bool, ...]
    delivered_minutes: int
    energy_kwh: float
    cost_eur: float
    ppfd: tuple[float, ...] | None = None  # per-slot PPFD in dimming mode

    def blocks(self) -> list[tuple[int, int]]:
        """Light blocks as half-open slot ranges ``[start, end)``."""
        out, start = [], None
        for i, v in enumerate(self.on):
            if v and start is None:
                start = i
            elif not v and start is not None:
                out.append((start, i))
                start = None
        if start is not None:
            out.append((start, len(self.on)))
        return out


@dataclass(frozen=True)
class DayPlan:
    day: date
    method: str  # "optimized" or "fixed"
    timezone: str
    slot_minutes: int
    slot_starts: tuple[datetime, ...]  # UTC
    prices: tuple[float, ...]  # EUR/MWh per slot
    groups: tuple[GroupPlan, ...]
    buffer_minutes: int = 0
    blackout: tuple[int, int] | None = None  # half-open slot range; end > n means it wraps midnight
    shift_mask: tuple[bool, ...] = field(default_factory=tuple)

    @property
    def cost_eur(self) -> float:
        return sum(g.cost_eur for g in self.groups)

    @property
    def energy_kwh(self) -> float:
        return sum(g.energy_kwh for g in self.groups)

    def slot_end(self, i: int) -> datetime:
        return self.slot_starts[i] + timedelta(minutes=self.slot_minutes)

    def blackout_slots(self) -> list[int]:
        if not self.blackout:
            return []
        n = len(self.prices)
        return sorted(i % n for i in range(*self.blackout))

    def lit_count(self) -> list[int]:
        return [sum(g.on[i] for g in self.groups) for i in range(len(self.prices))]


# ----------------------------------------------------------------- helpers


def _day_context(cfg: Config, prices_day: PriceSeries):
    series = prices_day.resample(cfg.schedule.resolution_minutes)
    tz = ZoneInfo(cfg.timezone)
    starts = tuple(series.timestamps())
    res = cfg.schedule.resolution_minutes

    def in_shift(t: datetime) -> bool:
        lt = t.astimezone(tz).time()
        return any(s.covers(lt) for s in cfg.staff.shifts)

    shift = tuple(in_shift(t) or in_shift(t + timedelta(minutes=res - 1)) for t in starts)
    return series, starts, shift


def _plan_from_solution(group: LightingGroup, sol: GroupSolution, slot_minutes: int, prices) -> GroupPlan:
    slot_h = slot_minutes / 60
    lit_h = sum(sol.on) * slot_h
    return GroupPlan(
        group=group,
        on=sol.on,
        delivered_minutes=sol.delivered_minutes,
        energy_kwh=lit_h * group.power_kw,
        cost_eur=sum(p for p, v in zip(prices, sol.on) if v) * group.power_kw * slot_h / 1000,
    )


def dim_by_price(
    group: LightingGroup, on, prices, slot_minutes: int, ramp_per_hour: float | None = None
) -> tuple[float, ...]:
    """Per-slot PPFD inside the lit slots that keeps the daily light integral.

    Solves the linear program
        min sum(price_t * ppfd_t)
        s.t. sum(ppfd_t) * dt = PPFD x photoperiod,  min <= ppfd_t <= max,
             |ppfd_t - ppfd_t-1| <= ramp * dt for neighbouring lit slots (optional).
    Power is linear in PPFD, so this is the cheapest light profile for a given
    on/off pattern. Without a ramp limit the optimum is a greedy fill: every lit
    slot starts at ``ppfd_min`` and the rest goes to the cheapest slots first.
    With a ramp limit, the greedy profile is used when it already respects the
    limit, otherwise a small exact simplex solves the program.
    """
    h = slot_minutes / 60
    n = len(on)
    lit = [i for i, v in enumerate(on) if v]
    need = group.ppfd * group.photoperiod_hours  # umol m-2 s-1 x h
    lo, hi = group.ppfd_min, group.ppfd_max
    if lo * h * len(lit) > need + 1e-9:
        raise InfeasibleScheduleError(f"group {group.id}: ppfd_min {lo:g} already exceeds the daily light target")
    if hi * h * len(lit) < need - 1e-9:
        raise InfeasibleScheduleError(f"group {group.id}: ppfd_max {hi:g} cannot reach the daily light target")
    out = [0.0] * n
    for i in lit:
        out[i] = lo
    remaining = need - lo * h * len(lit)
    for i in sorted(lit, key=lambda i: (prices[i], i)):
        if remaining <= 0:
            break
        add = min((hi - lo) * h, remaining)
        out[i] = lo + add / h
        remaining -= add
    if ramp_per_hour is None or not lit:
        return tuple(out)
    r = ramp_per_hour * h
    pairs = [(i, (i + 1) % n) for i in lit if on[(i + 1) % n] and (i + 1) % n != i]
    if all(abs(out[a] - out[b]) <= r + 1e-9 for a, b in pairs):
        return tuple(out)
    pos = {i: k for k, i in enumerate(lit)}
    x = _ramp_lp([prices[i] for i in lit], hi - lo, [(pos[a], pos[b]) for a, b in pairs], r, need / h - lo * len(lit))
    for k, i in enumerate(lit):
        out[i] = lo + x[k]
    return tuple(out)


def _ramp_lp(c, upper, pairs, r, total):
    """min c.x  s.t.  0 <= x <= upper, |x_a - x_b| <= r for (a, b) in pairs, sum(x) = total.

    Dense two-phase simplex with Bland's rule (deterministic, no cycling). Small
    by construction (one variable per lit slot). docs/lightshift.js runs the same
    steps in the same order, so both give the same profile.
    """
    m = len(c)
    rows = []
    for k in range(m):
        rows.append(([1.0 if j == k else 0.0 for j in range(m)], upper))
    for a, b in pairs:
        for s1, s2 in ((a, b), (b, a)):
            coef = [0.0] * m
            coef[s1] += 1.0
            coef[s2] -= 1.0
            rows.append((coef, r))
    ns = len(rows)
    ncol = m + ns + 1  # x, slacks, artificial
    tab = []
    for k, (coef, rhs) in enumerate(rows):
        row = coef + [0.0] * ns + [0.0, rhs]
        row[m + k] = 1.0
        tab.append(row)
    tab.append([1.0] * m + [0.0] * ns + [1.0, total])
    basis = list(range(m, m + ns)) + [m + ns]
    eps = 1e-9

    def solve(cost, allowed):
        while True:
            enter = -1
            for j in range(ncol):
                if not allowed[j]:
                    continue
                d = cost[j]
                for i in range(len(tab)):
                    d -= cost[basis[i]] * tab[i][j]
                if d < -eps:
                    enter = j
                    break
            if enter < 0:
                return
            leave, best = -1, 0.0
            for i in range(len(tab)):
                a = tab[i][enter]
                if a > eps:
                    ratio = tab[i][-1] / a
                    if leave < 0 or ratio < best - eps or (abs(ratio - best) <= eps and basis[i] < basis[leave]):
                        leave, best = i, ratio
            if leave < 0:
                raise InfeasibleScheduleError("dimming program is unbounded")
            pivot(leave, enter)

    def pivot(i0, j0):
        p = tab[i0][j0]
        tab[i0] = [v / p for v in tab[i0]]
        for i in range(len(tab)):
            if i != i0:
                f = tab[i][j0]
                if f != 0.0:
                    tab[i] = [v - f * w for v, w in zip(tab[i], tab[i0])]
        basis[i0] = j0

    phase1 = [0.0] * ncol
    phase1[ncol - 1] = 1.0
    solve(phase1, [True] * ncol)
    for i in range(len(tab)):  # drive a degenerate artificial out of the basis
        if basis[i] == ncol - 1:
            for j in range(ncol - 1):
                if abs(tab[i][j]) > eps:
                    pivot(i, j)
                    break
    phase2 = list(c) + [0.0] * (ns + 1)
    solve(phase2, [True] * (ncol - 1) + [False])
    x = [0.0] * m
    for i, j in enumerate(basis):
        if j < m:
            x[j] = tab[i][-1]
    return [min(max(v, 0.0), upper) for v in x]


def _dimmed_plan(plan: GroupPlan, prices, slot_minutes: int, ramp_per_hour: float | None = None) -> GroupPlan:
    g = plan.group
    h = slot_minutes / 60
    ppfd = dim_by_price(g, plan.on, prices, slot_minutes, ramp_per_hour)
    kw_per = g.power_kw / g.ppfd
    energy = [kw_per * q * h for q in ppfd]
    return replace(
        plan,
        ppfd=ppfd,
        energy_kwh=sum(energy),
        cost_eur=sum(p * e / 1000 for p, e in zip(prices, energy)),
    )


def _slots(minutes: float, res: int) -> int:
    return int(round(minutes / res))


# ----------------------------------------------------------------- stage 1


def blackout_candidates(cfg: Config, n_slots: int, shift_mask: tuple[bool, ...]) -> list[tuple[int, int]]:
    """All ``[start, end)`` windows of room-dark length that avoid shifts (plus margin).

    The day is treated as periodic, so a window may wrap past midnight
    (``end > n_slots``), e.g. 22:00 to 04:00.
    """
    res = cfg.schedule.resolution_minutes
    d = _slots(cfg.schedule.room_dark_hours * 60, res)
    margin = math.ceil(cfg.schedule.blackout_shift_margin_minutes / res)
    blocked = [False] * n_slots
    for i, s in enumerate(shift_mask):
        if s:
            for j in range(max(0, i - margin), min(n_slots, i + margin + 1)):
                blocked[j] = True
    return [(i, i + d) for i in range(n_slots) if not any(blocked[(i + k) % n_slots] for k in range(d))]


def select_blackout_max_price(prices, candidates):
    """Stage 1 as described: the most expensive continuous window (earliest on ties)."""
    n = len(prices)
    return max(candidates, key=lambda w: (round(sum(prices[i % n] for i in range(*w)), 9), -w[0]))


# ----------------------------------------------------------------- stage 2


def shed_peaks(cfg: Config, prices, shift_mask, blackout: tuple[int, int]) -> list[GroupPlan]:
    s = cfg.schedule
    res = s.resolution_minutes
    n = len(prices)
    # Rotate the periodic day so it starts with the blackout. Every group is dark
    # there, so no light block crosses the seam and the linear DP is exact.
    r = blackout[0]
    rp = tuple(prices[r:]) + tuple(prices[:r])
    rshift = tuple(shift_mask[r:]) + tuple(shift_mask[:r])
    forced_off = frozenset(range(blackout[1] - blackout[0]))
    forced_on: dict[str, frozenset[int]] = {g.id: frozenset() for g in cfg.groups}

    def solve(g: LightingGroup, fon: frozenset[int]) -> GroupSolution | None:
        return solve_group(
            rp,
            g.power_kw,
            res,
            g.photoperiod_minutes - s.photoperiod_tolerance_minutes,
            min_on=_slots(s.min_light_block_minutes, res),
            min_off=_slots(s.min_dark_gap_minutes, res),
            max_blocks=1 if g.priority else s.max_light_blocks,
            buffer_minutes=s.switch_buffer_minutes,
            forced_off=forced_off,
            forced_on=fon,
            cyclic=True,
        )

    sols: dict[str, GroupSolution] = {}
    for g in cfg.groups:
        sol = solve(g, forced_on[g.id])
        if sol is None:
            raise InfeasibleScheduleError(
                f"group {g.id}: {g.photoperiod_hours} h photoperiod does not fit next to the blackout once "
                f"block, gap and switching-buffer constraints are applied (try photoperiod_tolerance_minutes)"
            )
        sols[g.id] = sol

    # Staff illumination: cheapest-first repair, one deficient slot at a time.
    need = cfg.staff.min_lit_groups if cfg.staff.shifts else 0
    for _ in range(n * len(cfg.groups) + 1):
        lit = [sum(sols[g.id].on[i] for g in cfg.groups) for i in range(n)]
        deficient = [i for i in range(n) if rshift[i] and lit[i] < need]
        if not deficient:
            break
        slot = deficient[0]
        best = None
        for order, g in enumerate(cfg.groups):
            if sols[g.id].on[slot]:
                continue
            cand = solve(g, forced_on[g.id] | {slot})
            if cand is None:
                continue
            rank = (round(cand.cost_eur - sols[g.id].cost_eur, 9), g.priority, order)
            if best is None or rank < best[0]:
                best = (rank, g, cand)
        if best is None:
            raise InfeasibleScheduleError(
                f"cannot keep {need} zone(s) lit at slot {(slot + r) % n} for staff without breaking other constraints"
            )
        _, g, cand = best
        forced_on[g.id] = forced_on[g.id] | {slot}
        sols[g.id] = cand
    else:  # pragma: no cover - loop bound is generous
        raise InfeasibleScheduleError("staff illumination repair did not converge")

    plans = []
    for g in cfg.groups:
        sol = sols[g.id]
        on = tuple(sol.on[(i - r) % n] for i in range(n))  # undo the rotation
        plans.append(
            _plan_from_solution(
                g, GroupSolution(on, sol.cost_eur, sol.delivered_minutes, sol.blocks, sol.switches), res, prices
            )
        )
    if s.intensity_mode == "dimming":
        plans = [_dimmed_plan(p, prices, res, s.ppfd_ramp_per_hour) for p in plans]
    return plans


# ----------------------------------------------------------------- public API


def plan_day(cfg: Config, prices_day: PriceSeries, day: date | None = None) -> DayPlan:
    """Optimized 24 h schedule (23/25 h on DST days) for every lighting group."""
    series, starts, shift = _day_context(cfg, prices_day)
    prices = series.values
    day = day or starts[0].astimezone(ZoneInfo(cfg.timezone)).date()
    cands = blackout_candidates(cfg, len(prices), shift)
    if not cands:
        raise InfeasibleScheduleError("no room-wide dark window fits outside working hours")

    if cfg.schedule.blackout_selection == "max_price":
        blackout = select_blackout_max_price(prices, cands)
        groups = shed_peaks(cfg, prices, shift, blackout)
    else:  # exact: evaluate stage 2 for every feasible blackout window
        best = None
        for w in cands:
            try:
                gp = shed_peaks(cfg, prices, shift, w)
            except InfeasibleScheduleError:
                continue
            cost = round(sum(g.cost_eur for g in gp), 9)
            if best is None or cost < best[0]:
                best = (cost, w, gp)
        if best is None:
            raise InfeasibleScheduleError("no blackout window admits a feasible schedule")
        _, blackout, groups = best

    return DayPlan(
        day=day,
        method="optimized",
        timezone=cfg.timezone,
        slot_minutes=series.resolution_minutes,
        slot_starts=starts,
        prices=prices,
        groups=tuple(groups),
        buffer_minutes=cfg.schedule.switch_buffer_minutes,
        blackout=blackout,
        shift_mask=shift,
    )


def plan_fixed(cfg: Config, prices_day: PriceSeries, day: date | None = None) -> DayPlan:
    """Baseline: each group on for its photoperiod from ``baseline_lights_on`` every day."""
    series, starts, shift = _day_context(cfg, prices_day)
    prices = series.values
    res = series.resolution_minutes
    tz = ZoneInfo(cfg.timezone)
    day = day or starts[0].astimezone(tz).date()
    n = len(prices)
    on_at = datetime.combine(day, cfg.schedule.baseline_lights_on, tz).astimezone(timezone.utc)
    i0 = max(0, min(n - 1, int((on_at - starts[0]) / timedelta(minutes=res))))
    plans = []
    for g in cfg.groups:
        k = math.ceil(g.photoperiod_minutes / res)
        on = [False] * n
        for j in range(k):
            on[(i0 + j) % n] = True
        sol = GroupSolution(tuple(on), 0.0, k * res, 0, 0)
        plans.append(_plan_from_solution(g, sol, res, prices))
    return DayPlan(
        day=day,
        method="fixed",
        timezone=cfg.timezone,
        slot_minutes=res,
        slot_starts=starts,
        prices=prices,
        groups=tuple(plans),
        shift_mask=shift,
    )
