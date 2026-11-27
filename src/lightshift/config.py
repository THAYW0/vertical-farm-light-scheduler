"""Typed configuration loaded from YAML."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import time
from pathlib import Path
from typing import Any

import yaml


class ConfigError(ValueError):
    """Raised when the configuration is invalid."""


def _parse_time(value: Any, key: str) -> time:
    if isinstance(value, int):  # YAML may parse 07:00 as sexagesimal int
        return time(value // 60, value % 60)
    try:
        hh, mm = str(value).split(":")
        return time(int(hh), int(mm))
    except (ValueError, TypeError) as exc:
        raise ConfigError(f"{key}: expected HH:MM, got {value!r}") from exc


@dataclass(frozen=True)
class Shift:
    start: time
    end: time

    def covers(self, t: time) -> bool:
        """True if local wall-clock time ``t`` falls inside the shift."""
        if self.start <= self.end:
            return self.start <= t < self.end
        return t >= self.start or t < self.end  # overnight shift


@dataclass(frozen=True)
class LightingGroup:
    id: str
    name: str
    photoperiod_hours: float
    power_kw: float
    priority: bool = False
    relay: str | None = None

    @property
    def photoperiod_minutes(self) -> int:
        return round(self.photoperiod_hours * 60)


@dataclass(frozen=True)
class ScheduleSettings:
    resolution_minutes: int = 60
    room_dark_hours: float = 6.0
    min_light_block_minutes: int = 60
    min_dark_gap_minutes: int = 60
    max_light_blocks: int = 3
    switch_buffer_minutes: int = 0
    photoperiod_tolerance_minutes: int = 0
    blackout_selection: str = "max_price"  # "max_price" (as described) or "exact"
    blackout_shift_margin_minutes: int = 0
    baseline_lights_on: time = time(6, 0)


@dataclass(frozen=True)
class StaffSettings:
    shifts: tuple[Shift, ...] = ()
    min_lit_groups: int = 1


@dataclass(frozen=True)
class PriceSettings:
    source: str = "csv"  # csv | entsoe | hvakosterstrommen
    csv_path: str = "data/sample_prices_no4.csv"
    entsoe_token_env: str = "ENTSOE_API_TOKEN"


@dataclass(frozen=True)
class FirebaseSettings:
    enabled: bool = False
    database_url: str = ""
    credentials_env: str = "GOOGLE_APPLICATION_CREDENTIALS"
    path: str = "lighting/schedules"


@dataclass(frozen=True)
class Config:
    site_name: str
    bidding_zone: str
    timezone: str
    groups: tuple[LightingGroup, ...]
    schedule: ScheduleSettings = field(default_factory=ScheduleSettings)
    staff: StaffSettings = field(default_factory=StaffSettings)
    prices: PriceSettings = field(default_factory=PriceSettings)
    firebase: FirebaseSettings = field(default_factory=FirebaseSettings)

    def validate(self) -> None:
        s = self.schedule
        if s.resolution_minutes not in (15, 30, 60):
            raise ConfigError("schedule.resolution_minutes must be 15, 30 or 60")
        for name in ("min_light_block_minutes", "min_dark_gap_minutes"):
            if getattr(s, name) % s.resolution_minutes:
                raise ConfigError(f"schedule.{name} must be a multiple of resolution_minutes")
        if (s.room_dark_hours * 60) % s.resolution_minutes:
            raise ConfigError("schedule.room_dark_hours must align with resolution_minutes")
        if s.max_light_blocks < 1:
            raise ConfigError("schedule.max_light_blocks must be >= 1")
        if not 0 <= s.switch_buffer_minutes * 2 < s.min_light_block_minutes:
            raise ConfigError("schedule.switch_buffer_minutes must be < min_light_block_minutes / 2")
        if s.photoperiod_tolerance_minutes < 0:
            raise ConfigError("schedule.photoperiod_tolerance_minutes must be >= 0")
        if s.blackout_selection not in ("max_price", "exact"):
            raise ConfigError("schedule.blackout_selection must be 'max_price' or 'exact'")
        if not self.groups:
            raise ConfigError("at least one lighting group is required")
        ids = [g.id for g in self.groups]
        if len(set(ids)) != len(ids):
            raise ConfigError("lighting group ids must be unique")
        for g in self.groups:
            if g.photoperiod_hours <= 0 or g.photoperiod_hours + s.room_dark_hours > 24:
                raise ConfigError(
                    f"group {g.id}: photoperiod {g.photoperiod_hours} h does not fit next to "
                    f"a {s.room_dark_hours} h room-wide dark period"
                )
            if g.power_kw < 0:
                raise ConfigError(f"group {g.id}: power_kw must be >= 0")
        if self.staff.min_lit_groups > len(self.groups):
            raise ConfigError("staff.min_lit_groups exceeds the number of groups")


def load_config(path: str | Path) -> Config:
    path = Path(path)
    raw = yaml.safe_load(path.read_text()) or {}
    return config_from_dict(raw)


def config_from_dict(raw: dict[str, Any]) -> Config:
    site = raw.get("site", {})
    sched = dict(raw.get("schedule", {}))
    if "baseline_lights_on" in sched:
        sched["baseline_lights_on"] = _parse_time(sched["baseline_lights_on"], "schedule.baseline_lights_on")
    staff_raw = raw.get("staff", {})
    shifts = tuple(
        Shift(_parse_time(s["start"], "staff.shifts.start"), _parse_time(s["end"], "staff.shifts.end"))
        for s in staff_raw.get("shifts", [])
    )
    try:
        groups = tuple(
            LightingGroup(
                id=str(g["id"]),
                name=str(g.get("name", g["id"])),
                photoperiod_hours=float(g["photoperiod_hours"]),
                power_kw=float(g["power_kw"]),
                priority=bool(g.get("priority", False)),
                relay=g.get("relay"),
            )
            for g in raw.get("groups", [])
        )
        cfg = Config(
            site_name=site.get("name", "Vertical farm"),
            bidding_zone=site.get("bidding_zone", "NO4"),
            timezone=site.get("timezone", "Europe/Oslo"),
            groups=groups,
            schedule=ScheduleSettings(**sched),
            staff=StaffSettings(shifts=shifts, min_lit_groups=int(staff_raw.get("min_lit_groups", 1))),
            prices=PriceSettings(**raw.get("prices", {})),
            firebase=FirebaseSettings(**raw.get("firebase", {})),
        )
    except (KeyError, TypeError) as exc:
        raise ConfigError(f"invalid configuration: {exc}") from exc
    cfg.validate()
    return cfg
