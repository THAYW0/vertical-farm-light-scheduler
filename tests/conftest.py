from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from lightshift.config import config_from_dict, load_config
from lightshift.prices import PriceSeries

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def example_cfg():
    return load_config(ROOT / "config" / "example.yaml")


@pytest.fixture
def sample_csv():
    return ROOT / "data" / "sample_prices_no4.csv"


def make_cfg(**overrides):
    raw = {
        "site": {"timezone": "Europe/Oslo", "bidding_zone": "NO4"},
        "schedule": {"room_dark_hours": 6, "max_light_blocks": 3},
        "staff": {"shifts": [{"start": "07:00", "end": "15:00"}], "min_lit_groups": 1},
        "groups": [
            {"id": "p", "photoperiod_hours": 16, "power_kw": 2, "priority": True},
            {"id": "a", "photoperiod_hours": 16, "power_kw": 4},
            {"id": "b", "photoperiod_hours": 14, "power_kw": 3},
        ],
    }
    for k, v in overrides.items():
        raw[k] = {**raw.get(k, {}), **v} if isinstance(v, dict) else v
    return config_from_dict(raw)


def day_series(values, day="2026-01-17", tz_offset_h=1, res=60):
    """Prices for a local day starting at 00:00 local (UTC+tz_offset_h)."""
    start = datetime.fromisoformat(day).replace(tzinfo=timezone.utc) - timedelta(hours=tz_offset_h)
    return PriceSeries(start, res, tuple(values))


EVENING_PEAK = [30, 30, 30, 30, 30, 32, 40, 70, 90, 80, 60, 50, 45, 45, 50, 60, 90, 150, 160, 120, 70, 50, 40, 35]
