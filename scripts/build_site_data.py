"""Build docs/site-data.js for the project page (docs/index.html).

Writes the live price windows (data/live/*.csv, refreshed daily by the
update-live-prices workflow), the example configuration and the backtest on
real NO4 winter prices as a JS global, so the page works both on GitHub Pages
and when opened straight from disk. The schedules themselves are computed in
the browser by docs/lightshift.js.
"""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from datetime import datetime, time, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from lightshift import load_config, plan_fixed  # noqa: E402
from lightshift.backtest import run_backtest  # noqa: E402
from lightshift.prices import load_csv  # noqa: E402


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
            "ppfd_ramp_per_hour": s.ppfd_ramp_per_hour,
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


ZONES = [
    {
        "id": "NO4",
        "name": "Norway, NO4 (Northern Norway)",
        "tz": "Europe/Oslo",
        "csv": "data/live/no4.csv",
        "source": "ENTSO-E day-ahead prices via hvakosterstrommen.no",
    },
    {
        "id": "NL",
        "name": "Netherlands, NL",
        "tz": "Europe/Amsterdam",
        "csv": "data/live/nl.csv",
        "source": "Day-ahead prices from energy-charts.info (Fraunhofer ISE), CC BY 4.0",
    },
    {
        "id": "TR",
        "name": "Türkiye, TR",
        "tz": "Europe/Istanbul",
        "csv": "data/live/tr.csv",
        "source": "Day-ahead clearing price (PTF) from the EPİAŞ Transparency Platform, in EUR as published",
    },
]
BACKTEST_CSV = "data/prices_no4_2025-12-01_2026-02-28.csv"
BACKTEST_LABEL = "NO4, 1 Dec 2025 to 28 Feb 2026, real day-ahead prices"


def _zone_days(zone: dict) -> list[dict]:
    path = ROOT / zone["csv"]
    if not path.exists():
        print(f"skip {zone['id']}: {path} not found (run the update-live-prices workflow)")
        return []
    prices = load_csv(path).resample(60)
    tz = ZoneInfo(zone["tz"])
    days = []
    for day in prices.local_days(zone["tz"]):
        p = prices.slice_local_day(day, zone["tz"])
        days.append(
            {
                "date": day.isoformat(),
                "prices": [round(v, 2) for v in p.values],
                "labels": [t.astimezone(tz).strftime("%H:%M") for t in p.timestamps()],
            }
        )
    return days


def _backtest(cfg) -> dict:
    prices = load_csv(ROOT / BACKTEST_CSV)
    days = prices.local_days(cfg.timezone)

    def fixed_total(c):
        return sum(plan_fixed(c, prices.slice_local_day(d, c.timezone), d).cost_eur for d in days)

    def with_start(c, hour):
        return replace(c, schedule=replace(c.schedule, baseline_lights_on=time(hour, 0)))

    best_hour = min(range(24), key=lambda h: fixed_total(with_start(cfg, h)))
    dim = replace(cfg, schedule=replace(cfg.schedule, intensity_mode="dimming"))
    rows = []
    for label, hour in (
        ("06:00", 6),
        ("00:00", 0),
        ("22:00", 22),
        (f"{best_hour:02d}:00, best in hindsight", best_hour),
    ):
        r = run_backtest(with_start(cfg, hour), prices)
        rd = run_backtest(with_start(dim, hour), prices)
        rows.append(
            {
                "lights_on": label,
                "fixed": round(r.fixed_cost, 2),
                "optimized": round(r.optimized_cost, 2),
                "pct": round(r.savings_pct, 1),
                "dimming": round(rd.optimized_cost, 2),
                "dimming_pct": round(rd.savings_pct, 1),
            }
        )
    return {"label": BACKTEST_LABEL, "days": len(days), "rows": rows}


def main(out: Path = ROOT / "docs" / "site-data.js") -> None:
    cfg = load_config(ROOT / "config" / "example.yaml")
    zones = []
    for z in ZONES:
        days = _zone_days(z)
        if days:
            zones.append({k: z[k] for k in ("id", "name", "tz", "source")} | {"days": days})
    if not zones:
        raise SystemExit("no live price files found")
    data = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="minutes"),
        "config": config_to_js(cfg),
        "zones": zones,
        "backtest": _backtest(cfg),
    }
    out.write_text(
        "// Generated by scripts/build_site_data.py from real day-ahead prices.\n"
        "window.SITE_DATA = " + json.dumps(data, separators=(",", ":")) + ";\n"
    )
    print(
        f"wrote {out} ({out.stat().st_size // 1024} KB): "
        + ", ".join(f"{z['id']} {len(z['days'])} days" for z in zones)
    )


if __name__ == "__main__":
    main()
