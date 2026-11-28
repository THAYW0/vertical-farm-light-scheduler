from datetime import date, datetime, timedelta, timezone

import pytest

from lightshift.prices import PriceSeries, load_csv
from lightshift.scheduler import InfeasibleScheduleError, plan_day, plan_fixed

from .conftest import EVENING_PEAK, day_series, make_cfg


def cyclic_runs(on):
    n = len(on)
    if all(on) or not any(on):
        return [(on[0], n)]
    k = next(i for i in range(n) if on[i] != on[i - 1])  # start at a boundary
    rot = on[k:] + on[:k]
    out, cur, length = [], rot[0], 0
    for v in rot:
        if v == cur:
            length += 1
        else:
            out.append((cur, length))
            cur, length = v, 1
    out.append((cur, length))
    return out


def check_invariants(cfg, plan):
    s = cfg.schedule
    n = len(plan.prices)
    dark = plan.blackout_slots()
    assert len(dark) == s.room_dark_hours * 60 // plan.slot_minutes
    for i in dark:
        assert not plan.shift_mask[i]
        assert all(not gp.on[i] for gp in plan.groups)
    for gp in plan.groups:
        assert gp.delivered_minutes >= gp.group.photoperiod_minutes - s.photoperiod_tolerance_minutes
        lit = [length for v, length in cyclic_runs(list(gp.on)) if v]
        assert all(length * plan.slot_minutes >= s.min_light_block_minutes for length in lit)
        assert len(lit) <= (1 if gp.group.priority else s.max_light_blocks)
        gaps = [length for v, length in cyclic_runs(list(gp.on)) if not v]
        assert all(length * plan.slot_minutes >= s.min_dark_gap_minutes for length in gaps)
    lit_count = plan.lit_count()
    for i in range(n):
        if plan.shift_mask[i]:
            assert lit_count[i] >= cfg.staff.min_lit_groups


def test_blackout_lands_on_evening_peak():
    cfg = make_cfg()
    plan = plan_day(cfg, day_series(EVENING_PEAK))
    assert plan.blackout == (15, 21)  # shift ends 15:00, no margin
    check_invariants(cfg, plan)


def test_optimized_never_costs_more_than_fixed_on_sample(example_cfg, sample_csv):
    prices = load_csv(sample_csv)
    for day in prices.local_days(example_cfg.timezone):
        p = prices.slice_local_day(day, example_cfg.timezone)
        plan = plan_day(example_cfg, p, day)
        check_invariants(example_cfg, plan)
        assert plan.cost_eur <= plan_fixed(example_cfg, p, day).cost_eur + 1e-9


def test_exact_mode_is_never_worse_than_max_price(sample_csv):
    prices = load_csv(sample_csv)
    a, b = make_cfg(), make_cfg(schedule={"blackout_selection": "exact"})
    for day in prices.local_days("Europe/Oslo")[:5]:
        p = prices.slice_local_day(day, "Europe/Oslo")
        assert plan_day(b, p).cost_eur <= plan_day(a, p).cost_eur + 1e-9


def test_blackout_may_wrap_midnight():
    prices = [200, 200, 150] + [30] * 18 + [180, 220, 210]
    cfg = make_cfg()
    plan = plan_day(cfg, day_series(prices))
    assert plan.blackout == (21, 27)
    check_invariants(cfg, plan)


def test_blackout_respects_shift_margin():
    prices = [30] * 15 + [300] * 2 + [30] * 7  # peak right after the 15:00 shift end
    cfg = make_cfg(schedule={"blackout_shift_margin_minutes": 120})
    plan = plan_day(cfg, day_series(prices))
    assert all(i >= 17 or i < 5 for i in plan.blackout_slots())


def test_staff_illumination_forces_lights_during_peak():
    prices = [30] * 7 + [400] * 8 + [30] * 9  # whole shift is the peak
    cfg = make_cfg(staff={"min_lit_groups": 2})
    plan = plan_day(cfg, day_series(prices))
    check_invariants(cfg, plan)
    assert all(plan.lit_count()[i] >= 2 for i in range(7, 15))


def test_priority_group_is_one_block():
    cfg = make_cfg()
    plan = plan_day(cfg, day_series(EVENING_PEAK))
    p = next(g for g in plan.groups if g.group.priority)
    assert len([r for r in cyclic_runs(list(p.on)) if r[0]]) == 1


def test_quarter_hour_resolution():
    cfg = make_cfg(schedule={"resolution_minutes": 15, "min_light_block_minutes": 60, "min_dark_gap_minutes": 60})
    q = [v for v in EVENING_PEAK for _ in range(4)]
    plan = plan_day(cfg, day_series(q, res=15))
    assert len(plan.prices) == 96
    check_invariants(cfg, plan)


def test_dst_spring_forward_day_has_23_slots():
    # 2026-03-29: Europe/Oslo switches from UTC+1 to UTC+2
    start = datetime(2026, 3, 28, 23, 0, tzinfo=timezone.utc)
    series = PriceSeries(start, 60, tuple(EVENING_PEAK[:23]))
    cfg = make_cfg()
    plan = plan_day(cfg, series.slice_local_day(date(2026, 3, 29), "Europe/Oslo"))
    assert len(plan.prices) == 23
    check_invariants(cfg, plan)


def test_infeasible_staff_requirement():
    cfg = make_cfg(staff={"shifts": [{"start": "00:00", "end": "23:00"}], "min_lit_groups": 1})
    with pytest.raises(InfeasibleScheduleError):
        plan_day(cfg, day_series(EVENING_PEAK))


def test_fixed_baseline_wraps_midnight():
    cfg = make_cfg(schedule={"baseline_lights_on": "20:00"})
    plan = plan_fixed(cfg, day_series(EVENING_PEAK))
    a = next(g for g in plan.groups if g.group.id == "a")
    assert a.on[20] and a.on[23] and a.on[0] and a.on[11] and not a.on[12]
    assert sum(a.on) == 16
    assert plan.slot_starts[0] == datetime(2026, 1, 16, 23, tzinfo=timezone.utc)
    assert plan.slot_end(23) - plan.slot_starts[0] == timedelta(hours=24)


def _dimming_cfg(**sched):
    return make_cfg(
        schedule={"intensity_mode": "dimming", **sched},
        groups=[
            {
                "id": "p",
                "photoperiod_hours": 16,
                "ppfd": 200,
                "ppfd_min": 120,
                "ppfd_max": 280,
                "area_m2": 30,
                "priority": True,
            },
            {"id": "a", "photoperiod_hours": 16, "ppfd": 250, "ppfd_min": 150, "ppfd_max": 350, "area_m2": 60},
        ],
    )


def test_dimming_keeps_dli_and_bounds_and_saves():
    cfg = _dimming_cfg()
    plan = plan_day(cfg, day_series(EVENING_PEAK))
    fixed_intensity = plan_day(
        make_cfg(
            groups=[
                {**g, "ppfd_min": None, "ppfd_max": None}
                for g in [
                    {"id": "p", "photoperiod_hours": 16, "ppfd": 200, "area_m2": 30, "priority": True},
                    {"id": "a", "photoperiod_hours": 16, "ppfd": 250, "area_m2": 60},
                ]
            ]
        ),
        day_series(EVENING_PEAK),
    )
    for gp in plan.groups:
        g = gp.group
        lit = [q for q, v in zip(gp.ppfd, gp.on) if v]
        assert all(g.ppfd_min - 1e-9 <= q <= g.ppfd_max + 1e-9 for q in lit)
        assert all(q == 0 for q, v in zip(gp.ppfd, gp.on) if not v)
        assert sum(lit) * 1.0 == pytest.approx(g.ppfd * g.photoperiod_hours)  # same DLI
        # brighter in cheaper hours
        lit_idx = [i for i, v in enumerate(gp.on) if v]
        cheap = min(lit_idx, key=lambda i: plan.prices[i])
        dear = max(lit_idx, key=lambda i: plan.prices[i])
        assert gp.ppfd[cheap] >= gp.ppfd[dear]
    assert plan.cost_eur < fixed_intensity.cost_eur


def test_dimming_with_a_degenerate_range_is_constant():
    cfg = make_cfg(
        schedule={"intensity_mode": "dimming"},
        groups=[{"id": "a", "photoperiod_hours": 16, "ppfd": 250, "ppfd_min": 250, "ppfd_max": 250, "area_m2": 10}],
        staff={"min_lit_groups": 1},
    )
    plan = plan_day(cfg, day_series(EVENING_PEAK))  # degenerate range is fine: constant PPFD
    assert set(q for q in plan.groups[0].ppfd if q) == {250}


def test_dli_in_config_becomes_average_ppfd():
    from lightshift.config import ConfigError, config_from_dict

    g = {"id": "a", "photoperiod_hours": 16, "dli": 14.4, "area_m2": 100}
    cfg = config_from_dict({"groups": [g]})
    assert cfg.groups[0].ppfd == pytest.approx(250)
    assert cfg.groups[0].dli == pytest.approx(14.4)
    with pytest.raises(ConfigError):
        config_from_dict({"groups": [g | {"ppfd": 250}]})


def test_ramp_lp_is_feasible_and_beats_integer_brute_force():
    import itertools
    import random

    from lightshift.scheduler import _ramp_lp

    rng = random.Random(3)
    for _ in range(30):
        m, upper, r = 6, 4.0, float(rng.choice([1, 2]))
        pairs = [(k, k + 1) for k in range(m - 1)]
        total = float(rng.randint(4, 20))
        c = [rng.uniform(-20, 120) for _ in range(m)]
        x = _ramp_lp(c, upper, pairs, r, total)
        assert sum(x) == pytest.approx(total, abs=1e-7)
        assert all(-1e-9 <= v <= upper + 1e-9 for v in x)
        assert all(abs(x[a] - x[b]) <= r + 1e-7 for a, b in pairs)
        best = min(
            sum(ci * vi for ci, vi in zip(c, v))
            for v in itertools.product(range(5), repeat=m)
            if sum(v) == total and all(abs(v[a] - v[b]) <= r for a, b in pairs)
        )
        assert sum(ci * vi for ci, vi in zip(c, x)) <= best + 1e-7


def test_dimming_ramp_limits_hourly_change_and_keeps_dli(example_cfg, sample_csv):
    from dataclasses import replace

    cfg = replace(example_cfg, schedule=replace(example_cfg.schedule, intensity_mode="dimming", ppfd_ramp_per_hour=50))
    prices = load_csv(sample_csv)
    day = prices.local_days(cfg.timezone)[3]
    plan = plan_day(cfg, prices.slice_local_day(day, cfg.timezone), day)
    for gp in plan.groups:
        q, n = gp.ppfd, len(gp.ppfd)
        for i in range(n):
            if q[i] > 0 and q[(i + 1) % n] > 0:
                assert abs(q[i] - q[(i + 1) % n]) <= 50 + 1e-6
        assert sum(q) == pytest.approx(gp.group.ppfd * gp.group.photoperiod_hours, rel=1e-9)
