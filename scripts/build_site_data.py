"""Build docs/site-data.js for the project page (docs/index.html).

Runs the scheduler on every day of the sample price file and writes the plans,
the fixed-schedule baselines and the backtest summary as a JS global, so the page
works both on GitHub Pages and when opened straight from disk.
"""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from datetime import time
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from lightshift import load_config, plan_day, plan_fixed  # noqa: E402
from lightshift.backtest import run_backtest  # noqa: E402
from lightshift.config import ScheduleSettings  # noqa: E402
from lightshift.export import relay_events  # noqa: E402
from lightshift.prices import load_csv  # noqa: E402


def _plan(plan):
    tz = ZoneInfo(plan.timezone)
    return {
        "cost": round(plan.cost_eur, 4),
        "energy": round(plan.energy_kwh, 2),
        "blackout": plan.blackout_slots(),
        "groups": [
            {
                "id": g.group.id,
                "on": [int(v) for v in g.on],
                "cost": round(g.cost_eur, 4),
                "delivered": g.delivered_minutes,
            }
            for g in plan.groups
        ],
        "switches": sum(1 for e in relay_events(plan) if not e.get("initial")),
        "labels": [t.astimezone(tz).strftime("%H:%M") for t in plan.slot_starts],
    }


def config_to_js(cfg) -> dict:
    """Config in the shape docs/lightshift.js expects."""
    s = cfg.schedule
    return {
        "schedule": {
            "resolution_minutes": s.resolution_minutes,
            "room_dark_hours": s.room_dark_hours,
            "min_light_block_minutes": s.min_light_block_minutes,
            "min_dark_gap_minutes": s.min_dark_gap_minutes,
            "max_light_blocks": s.max_light_blocks,
            "switch_buffer_minutes": s.switch_buffer_minutes,
            "photoperiod_tolerance_minutes": s.photoperiod_tolerance_minutes,
            "blackout_selection": s.blackout_selection,
            "intensity_mode": s.intensity_mode,
            "blackout_shift_margin_minutes": s.blackout_shift_margin_minutes,
            "baseline_lights_on": f"{s.baseline_lights_on:%H:%M}",
        },
        "staff": {
            "shifts": [{"start": f"{x.start:%H:%M}", "end": f"{x.end:%H:%M}"} for x in cfg.staff.shifts],
            "min_lit_groups": cfg.staff.min_lit_groups,
        },
        "lighting": {
            "led_efficacy_umol_per_j": cfg.lighting.led_efficacy_umol_per_j,
            "canopy_utilization": cfg.lighting.canopy_utilization,
        },
        "groups": [
            {
                "id": g.id,
                "name": g.name,
                "photoperiod_hours": g.photoperiod_hours,
                "power_kw": g.power_kw,
                "ppfd": g.ppfd,
                "area_m2": g.area_m2,
                "ppfd_min": g.ppfd_min,
                "ppfd_max": g.ppfd_max,
                "priority": g.priority,
            }
            for g in cfg.groups
        ],
    }


def main(out: Path = ROOT / "docs" / "site-data.js") -> None:
    cfg = load_config(ROOT / "config" / "example.yaml")
    prices = load_csv(ROOT / "data" / "sample_prices_no4.csv")
    days = []
    for day in prices.local_days(cfg.timezone):
        p = prices.slice_local_day(day, cfg.timezone)
        opt, fix = plan_day(cfg, p, day), plan_fixed(cfg, p, day)
        days.append(
            {
                "date": day.isoformat(),
                "prices": [round(v, 2) for v in opt.prices],
                "shift": [int(v) for v in opt.shift_mask],
                "optimized": _plan(opt),
                "fixed": _plan(fix),
            }
        )

    baselines = []
    for label, hhmm in (("06:00", "06:00"), ("00:00", "00:00"), ("22:00", "22:00")):
        h, m = map(int, hhmm.split(":"))
        c = replace(cfg, schedule=replace(cfg.schedule, baseline_lights_on=time(h, m)))
        r = run_backtest(c, prices)
        baselines.append(
            {
                "lights_on": label,
                "fixed": round(r.fixed_cost, 2),
                "optimized": round(r.optimized_cost, 2),
                "pct": round(r.savings_pct, 1),
            }
        )

    s: ScheduleSettings = cfg.schedule
    data = {
        "config": config_to_js(cfg),
        "site": cfg.site_name,
        "zone": cfg.bidding_zone,
        "timezone": cfg.timezone,
        "settings": {
            "room_dark_hours": s.room_dark_hours,
            "min_light_block_minutes": s.min_light_block_minutes,
            "min_dark_gap_minutes": s.min_dark_gap_minutes,
            "max_light_blocks": s.max_light_blocks,
            "switch_buffer_minutes": s.switch_buffer_minutes,
            "min_lit_groups": cfg.staff.min_lit_groups,
            "shifts": [f"{x.start:%H:%M}-{x.end:%H:%M}" for x in cfg.staff.shifts],
        },
        "groups": [
            {
                "id": g.id,
                "name": g.name,
                "photoperiod_h": g.photoperiod_hours,
                "power_kw": g.power_kw,
                "priority": g.priority,
            }
            for g in cfg.groups
        ],
        "days": days,
        "baselines": baselines,
    }
    out.write_text(
        "// Generated by scripts/build_site_data.py. Synthetic sample prices, see data/README.md.\n"
        "window.SITE_DATA = " + json.dumps(data, separators=(",", ":")) + ";\n"
    )
    print(f"wrote {out} ({out.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
