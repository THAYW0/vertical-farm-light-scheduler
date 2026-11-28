from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from lightshift.prices import (
    PriceSeries,
    PriceSourceError,
    fetch_entsoe,
    fetch_hvakosterstrommen,
    load_csv,
    parse_entsoe_xml,
    save_csv,
)

FIX = Path(__file__).parent / "fixtures"


def test_resample_down_and_up():
    s = PriceSeries(datetime(2026, 1, 1, tzinfo=timezone.utc), 15, (10, 20, 30, 40, 0, 0, 0, 4))
    h = s.resample(60)
    assert h.values == (25, 1)
    assert h.resample(15).values == (25, 25, 25, 25, 1, 1, 1, 1)


def test_entsoe_parse_quarter_hour_with_a03_gaps():
    s = parse_entsoe_xml((FIX / "entsoe_a44_pt15m.xml").read_text())
    assert s.resolution_minutes == 15
    assert len(s.values) == 8
    # positions 3 and 4 are omitted (A03): they repeat position 2
    assert s.values[:5] == (50.0, 60.5, 60.5, 60.5, 80.0)
    assert s.start == datetime(2026, 1, 16, 23, 0, tzinfo=timezone.utc)


def test_entsoe_acknowledgement_raises():
    xml = (FIX / "entsoe_ack.xml").read_text()
    with pytest.raises(PriceSourceError, match="No matching data"):
        parse_entsoe_xml(xml)


class FakeResp:
    def __init__(self, status=200, text="", payload=None):
        self.status_code, self.text, self._payload = status, text, payload

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, resp):
        self.resp, self.calls = resp, []

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, params))
        return self.resp


def _day_xml():
    points = "".join(
        f"<Point><position>{i}</position><price.amount>{10 + i}</price.amount></Point>" for i in range(1, 25)
    )
    return (
        '<Publication_MarketDocument xmlns="urn:iec62325.351:tc57wg16:451-3:publicationdocument:7:3">'
        "<TimeSeries><Period><timeInterval><start>2026-01-16T23:00Z</start><end>2026-01-17T23:00Z</end>"
        f"</timeInterval><resolution>PT60M</resolution>{points}</Period></TimeSeries>"
        "</Publication_MarketDocument>"
    )


def test_fetch_entsoe_builds_request():
    sess = FakeSession(FakeResp(text=_day_xml()))
    s = fetch_entsoe("NO4", date(2026, 1, 17), "Europe/Oslo", token="t", session=sess)
    _, params = sess.calls[0]
    assert params["in_Domain"] == "10YNO-4--------1"
    assert params["periodStart"] == "202601162300"
    assert len(s.values) == 24 and s.values[0] == 11


def test_fetch_entsoe_requires_token(monkeypatch):
    monkeypatch.delenv("ENTSOE_API_TOKEN", raising=False)
    with pytest.raises(PriceSourceError, match="token"):
        fetch_entsoe("NO4", date(2026, 1, 17), "Europe/Oslo")


def test_hvakosterstrommen():
    payload = [{"EUR_per_kWh": 0.05 + h / 1000, "time_start": f"2026-01-17T{h:02d}:00:00+01:00"} for h in range(24)]
    s = fetch_hvakosterstrommen("NO4", date(2026, 1, 17), session=FakeSession(FakeResp(payload=payload)))
    assert s.values[0] == pytest.approx(50.0)
    assert s.slice_local_day(date(2026, 1, 17), "Europe/Oslo").values == s.values


def test_csv_roundtrip(tmp_path):
    s = PriceSeries(datetime(2026, 1, 1, tzinfo=timezone.utc), 60, (1.5, 2.25, -3.0))
    save_csv(s, tmp_path / "p.csv")
    assert load_csv(tmp_path / "p.csv") == s


def test_slice_missing_day_raises(sample_csv):
    with pytest.raises(PriceSourceError):
        load_csv(sample_csv).slice_local_day(date(2030, 1, 1), "Europe/Oslo")


def test_energy_charts_parse_and_slice():
    from lightshift.prices import parse_energy_charts

    start = int(datetime(2026, 1, 16, 23, tzinfo=timezone.utc).timestamp())
    payload = {"unix_seconds": [start + 900 * i for i in range(96 * 2)], "price": [float(i % 96) for i in range(192)]}
    s = parse_energy_charts(payload)
    assert s.resolution_minutes == 15
    day = s.slice_local_day(date(2026, 1, 17), "Europe/Amsterdam").resample(60)
    assert len(day.values) == 24 and day.values[0] == pytest.approx(1.5)


def test_energy_charts_missing_values_raise():
    from lightshift.prices import parse_energy_charts

    filled = parse_energy_charts({"unix_seconds": [0, 900, 1800], "price": [1.0, None, 2.0]})
    assert filled.values == (1.0, 1.5, 2.0) and filled.filled_slots == 1
    with pytest.raises(PriceSourceError):
        parse_energy_charts({"unix_seconds": [0, 900, 1800, 2700], "price": [1.0, None, None, 2.0]}, max_gap_slots=1)
    trailing = parse_energy_charts({"unix_seconds": [0, 900, 1800, 2700], "price": [1.0, 2.0, None, None]})
    assert trailing.values == (1.0, 2.0)


def test_energy_charts_long_gap_kept_as_nan_when_asked():
    import math

    from lightshift.prices import parse_energy_charts

    payload = {"unix_seconds": [0, 900, 1800, 2700], "price": [1.0, None, None, 2.0]}
    s = parse_energy_charts(payload, max_gap_slots=1, keep_long_gaps=True)
    assert s.values[0] == 1.0 and math.isnan(s.values[1]) and math.isnan(s.values[2]) and s.values[3] == 2.0


def test_parse_epias_mcp_uses_eur_and_utc():
    from lightshift.prices import parse_epias_mcp

    payload = {
        "items": [
            {"date": "2026-11-27T01:00:00+03:00", "hour": "01:00", "price": 2600.0, "priceEur": 52.5},
            {"date": "2026-11-27T00:00:00+03:00", "hour": "00:00", "price": 2500.0, "priceEur": 50.0},
        ]
    }
    s = parse_epias_mcp(payload)
    assert s.start.isoformat() == "2026-11-26T21:00:00+00:00"
    assert s.resolution_minutes == 60 and s.values == (50.0, 52.5)


def test_fetch_epias_range_logs_in_and_posts_dates():
    from datetime import date

    from lightshift.prices import fetch_epias_range

    class Resp:
        def __init__(self, status, text="", payload=None):
            self.status_code, self.text, self._p = status, text, payload

        def json(self):
            return self._p

    class Session:
        def __init__(self):
            self.calls = []

        def post(self, url, **kw):
            self.calls.append((url, kw))
            if "tickets" in url:
                return Resp(201, "TGT-123")
            items = [{"date": f"2026-11-27T{h:02d}:00:00+03:00", "priceEur": float(h)} for h in range(24)]
            return Resp(200, payload={"items": items})

    sess = Session()
    s = fetch_epias_range(date(2026, 11, 27), date(2026, 11, 27), "u", "p", session=sess)
    assert len(s.values) == 24
    assert sess.calls[1][1]["headers"]["TGT"] == "TGT-123"
    assert sess.calls[1][1]["json"]["startDate"] == "2026-11-27T00:00:00+03:00"
