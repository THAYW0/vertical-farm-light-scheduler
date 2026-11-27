import json

import pytest

from lightshift.cli import main
from lightshift.config import ConfigError
from lightshift.export import plan_to_dict, relay_events
from lightshift.scheduler import plan_day, plan_fixed
from lightshift.sync import InMemorySink

from .conftest import EVENING_PEAK, day_series, make_cfg


def test_events_apply_buffers_and_initial_state():
    cfg = make_cfg(schedule={"switch_buffer_minutes": 2, "photoperiod_tolerance_minutes": 10})
    plan = plan_day(cfg, day_series(EVENING_PEAK))
    ev = relay_events(plan)
    initial = [e for e in ev if e.get("initial")]
    assert len(initial) == len(cfg.groups)
    switches = [e for e in ev if not e.get("initial")]
    assert switches
    for e in switches:
        minute = int(e["at"][14:16])
        assert minute == (2 if e["state"] == "on" else 58)


def test_document_totals_and_sink():
    cfg = make_cfg()
    p = day_series(EVENING_PEAK)
    plan, base = plan_day(cfg, p), plan_fixed(cfg, p)
    doc = plan_to_dict(cfg, plan, base)
    assert doc["blackout"]["start"].endswith("15:00+01:00")
    assert doc["totals"]["savings_eur"] == pytest.approx(base.cost_eur - plan.cost_eur, abs=1e-3)
    assert all(len(g["slots"]) == 24 for g in doc["groups"])
    json.dumps(doc)
    sink = InMemorySink("farm/lights")
    assert sink.publish(doc) == "farm/lights/2026-01-17"


def test_cli_plan_and_backtest(tmp_path, capsys, monkeypatch, example_cfg):
    from pathlib import Path

    monkeypatch.chdir(Path(__file__).resolve().parents[1])
    out = tmp_path / "s.json"
    assert main(["plan", "-d", "2026-01-15", "-o", str(out), "--sync", "mock"]) == 0
    doc = json.loads(out.read_text())
    assert doc["date"] == "2026-01-15" and len(doc["groups"]) == len(example_cfg.groups)
    assert main(["backtest"]) == 0
    assert "total" in capsys.readouterr().out


def test_cli_reports_errors(capsys, monkeypatch):
    from pathlib import Path

    monkeypatch.chdir(Path(__file__).resolve().parents[1])
    assert main(["plan", "-d", "2031-01-01"]) == 2
    assert "error" in capsys.readouterr().err


def test_config_validation():
    with pytest.raises(ConfigError):
        make_cfg(groups=[{"id": "x", "photoperiod_hours": 20, "power_kw": 1}])
    with pytest.raises(ConfigError):
        make_cfg(schedule={"resolution_minutes": 20})
