"""The browser port (docs/lightshift.js) must return the same plans as Python."""

import json
import random
import shutil
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from lightshift.config import config_from_dict
from lightshift.prices import load_csv
from lightshift.scheduler import InfeasibleScheduleError, plan_day, plan_fixed

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from build_site_data import config_to_js  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")

RUNNER = """
const L = require(process.argv[1]);
const cases = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const out = cases.map(c => {
  try {
    const o = L.planDay(c.cfg, c.day), f = L.planFixed(c.cfg, c.day);
    return {ok: true, cost: o.cost, fixed: f.cost, blackout: o.blackout, on: o.groups.map(g => g.on),
            ppfd: o.groups.map(g => g.ppfd || null),
            fon: f.groups.map(g => g.on)};
  } catch (e) { return {ok: false, err: e.message}; }
});
process.stdout.write(JSON.stringify(out));
"""


def _cases():
    prices = load_csv(ROOT / "data" / "sample_prices_no4.csv")
    rng = random.Random(7)
    days = prices.local_days("Europe/Oslo")
    cases = []
    for k in range(40):
        start = rng.choice(["06:00", "07:00", "08:00", "09:00"])
        end = rng.choice(["14:00", "15:00", "16:00", "17:00"])
        raw = {
            "site": {"timezone": "Europe/Oslo"},
            "schedule": {
                "room_dark_hours": rng.choice([4, 5, 6, 8]),
                "switch_buffer_minutes": rng.choice([0, 2]),
                "photoperiod_tolerance_minutes": 10,
                "blackout_shift_margin_minutes": rng.choice([0, 60]),
                "max_light_blocks": rng.choice([2, 3]),
                "blackout_selection": "exact" if k % 5 == 0 else "max_price",
                "intensity_mode": "dimming" if k % 4 == 0 else "fixed",
                "ppfd_ramp_per_hour": rng.choice([None, 20, 50, 100]),
            },
            "staff": {"shifts": [{"start": start, "end": end}], "min_lit_groups": rng.choice([1, 2])},
            "groups": [
                {
                    "id": f"g{i}",
                    "photoperiod_hours": rng.choice([12, 14, 16]),
                    "priority": i == 0 and rng.random() < 0.5,
                    **(
                        {"power_kw": rng.choice([2, 3.6, 4.8])}
                        if k % 2
                        else {
                            "ppfd": (q := rng.choice([150, 220, 300])),
                            "area_m2": rng.choice([20, 35, 50]),
                            "ppfd_min": round(q * rng.choice([0.5, 0.7])),
                            "ppfd_max": round(q * rng.choice([1.3, 1.6])),
                        }
                    ),
                }
                for i in range(rng.choice([2, 3, 4]))
            ],
            "lighting": {"led_efficacy_umol_per_j": rng.choice([2.5, 2.8, 3.1]), "canopy_utilization": 0.85},
        }
        cfg = config_from_dict(raw)
        day = rng.choice(days)
        p = prices.slice_local_day(day, "Europe/Oslo")
        try:
            opt = plan_day(cfg, p, day)
            expected = {
                "ok": True,
                "cost": opt.cost_eur,
                "fixed": plan_fixed(cfg, p, day).cost_eur,
                "blackout": opt.blackout_slots(),
                "on": [[int(v) for v in g.on] for g in opt.groups],
                "fon": [[int(v) for v in g.on] for g in plan_fixed(cfg, p, day).groups],
                "ppfd": [list(g.ppfd) if g.ppfd else None for g in opt.groups],
            }
        except InfeasibleScheduleError:
            expected = {"ok": False}
        labels = [f"{h:02d}:00" for h in range(len(p.values))]
        js_cfg = config_to_js(replace(cfg))
        cases.append(({"cfg": js_cfg, "day": {"prices": list(p.values), "labels": labels}}, expected))
    return cases


def test_js_port_matches_python():
    cases = _cases()
    proc = subprocess.run(
        ["node", "-e", RUNNER, str(ROOT / "docs" / "lightshift.js")],
        input=json.dumps([c for c, _ in cases]),
        capture_output=True,
        text=True,
        check=True,
    )
    got = json.loads(proc.stdout)
    assert sum(e["ok"] for _, e in cases) >= 30  # most random cases are feasible
    assert sum(1 for _, e in cases if e["ok"] and any(e["ppfd"])) >= 4  # dimming cases are exercised
    for (_, exp), js in zip(cases, got):
        assert js["ok"] == exp["ok"], js
        if exp["ok"]:
            assert js["blackout"] == exp["blackout"]
            assert js["on"] == exp["on"]
            assert js["fon"] == exp["fon"]
            assert js["cost"] == pytest.approx(exp["cost"], abs=1e-9)
            for a, b in zip(js["ppfd"], exp["ppfd"]):
                assert (a is None) == (b is None)
                if a is not None:
                    assert a == pytest.approx(b, abs=1e-9)
            assert js["fixed"] == pytest.approx(exp["fixed"], abs=1e-9)
