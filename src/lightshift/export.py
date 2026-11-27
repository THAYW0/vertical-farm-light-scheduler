"""Serialize a day plan to a controller-friendly JSON document."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from . import __version__
from .config import Config
from .scheduler import DayPlan, GroupPlan


def _iso(t: datetime, tz: ZoneInfo) -> str:
    return t.astimezone(tz).isoformat(timespec="minutes")


def _intervals(plan: DayPlan, gp: GroupPlan) -> list[tuple[datetime, datetime]]:
    """Lit intervals within the local day, with switching buffers applied.

    The plan is periodic: a block that runs through midnight (lit in the last
    and first slot) has no switch at 00:00, so no buffer is applied there.
    """
    b = timedelta(minutes=plan.buffer_minutes)
    n = len(plan.prices)
    day_end = plan.slot_end(n - 1)
    out = []
    for start, end in gp.blocks():
        wraps_in = start == 0 and gp.on[n - 1]
        wraps_out = end == n and gp.on[0]
        on = plan.slot_starts[start] + (timedelta() if wraps_in else b)
        off = (day_end if end == n else plan.slot_starts[end]) - (timedelta() if wraps_out else b)
        out.append((on, off))
    return out


def relay_events(plan: DayPlan) -> list[dict[str, Any]]:
    """Switch events with buffers applied.

    ON events fire ``buffer`` minutes after the slot boundary and OFF events
    ``buffer`` minutes before it, so a drifting controller clock never draws
    power inside the neighbouring, more expensive slot. The first entry per
    group is its state at 00:00.
    """
    tz = ZoneInfo(plan.timezone)
    day_start = plan.slot_starts[0]
    events = []
    for gp in plan.groups:
        relay = gp.group.relay or gp.group.id
        base = {"group": gp.group.id, "relay": relay}
        ivs = _intervals(plan, gp)
        lit_at_start = bool(ivs) and ivs[0][0] == day_start
        events.append({"at": _iso(day_start, tz), **base, "state": "on" if lit_at_start else "off", "initial": True})
        for on, off in ivs:
            if on != day_start:
                events.append({"at": _iso(on, tz), **base, "state": "on"})
            if off != plan.slot_end(len(plan.prices) - 1):
                events.append({"at": _iso(off, tz), **base, "state": "off"})
    events.sort(key=lambda e: (e["at"], not e.get("initial", False), e["group"]))
    return events


def _group_dict(plan: DayPlan, gp: GroupPlan) -> dict[str, Any]:
    tz = ZoneInfo(plan.timezone)
    return {
        "id": gp.group.id,
        "name": gp.group.name,
        "relay": gp.group.relay or gp.group.id,
        "priority": gp.group.priority,
        "ppfd_umol_m2_s": gp.group.ppfd,
        "area_m2": gp.group.area_m2,
        "power_kw": round(gp.group.power_kw, 3),
        "dli_target_mol_m2_d": round(gp.group.dli, 2) if gp.group.dli is not None else None,
        "photoperiod_target_min": gp.group.photoperiod_minutes,
        "photoperiod_delivered_min": gp.delivered_minutes,
        "energy_kwh": round(gp.energy_kwh, 3),
        "cost_eur": round(gp.cost_eur, 4),
        "slots": "".join("1" if v else "0" for v in gp.on),
        "ppfd_profile": [round(q, 1) for q in gp.ppfd] if gp.ppfd is not None else None,
        "intervals": [{"on": _iso(a, tz), "off": _iso(b, tz)} for a, b in _intervals(plan, gp)],
    }


def plan_to_dict(cfg: Config, plan: DayPlan, baseline: DayPlan | None = None) -> dict[str, Any]:
    tz = ZoneInfo(plan.timezone)
    doc: dict[str, Any] = {
        "schema": "lightshift.schedule/v1",
        "generator": f"lightshift {__version__}",
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "site": cfg.site_name,
        "bidding_zone": cfg.bidding_zone,
        "date": plan.day.isoformat(),
        "timezone": plan.timezone,
        "method": plan.method,
        "resolution_minutes": plan.slot_minutes,
        "switch_buffer_minutes": plan.buffer_minutes,
        "slot_starts": [_iso(t, tz) for t in plan.slot_starts],
        "prices_eur_mwh": [round(p, 2) for p in plan.prices],
        "blackout": None,
        "groups": [_group_dict(plan, gp) for gp in plan.groups],
        "events": relay_events(plan),
        "totals": {"energy_kwh": round(plan.energy_kwh, 3), "cost_eur": round(plan.cost_eur, 4)},
    }
    if plan.blackout:
        s, e = plan.blackout
        n = len(plan.prices)
        doc["blackout"] = {
            "start": _iso(plan.slot_starts[s % n], tz),
            "end": _iso(plan.slot_end((e - 1) % n), tz),
            "wraps_midnight": e > n,
        }
    if baseline is not None:
        base = baseline.cost_eur
        doc["totals"]["baseline_cost_eur"] = round(base, 4)
        doc["totals"]["savings_eur"] = round(base - plan.cost_eur, 4)
        doc["totals"]["savings_pct"] = round(100 * (base - plan.cost_eur) / base, 2) if base > 0 else None
    return doc


def write_json(doc: dict[str, Any], path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2) + "\n")
    return path
