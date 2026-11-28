"""Day-ahead price sources.

All sources return a :class:`PriceSeries` in EUR/MWh with timezone-aware UTC
timestamps. Since 1 October 2025 the Nordic day-ahead market clears in 15-minute
MTUs; both 15-minute and hourly inputs are supported and resampled to the
scheduler resolution.
"""

from __future__ import annotations

import csv
import os
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

ENTSOE_URL = "https://web-api.tp.entsoe.eu/api"
ENERGY_CHARTS_URL = "https://api.energy-charts.info/price"
EPIAS_TGT_URL = "https://giris.epias.com.tr/cas/v1/tickets"
EPIAS_MCP_URL = "https://seffaflik.epias.com.tr/electricity-service/v1/markets/dam/data/mcp"
HVAKOSTER_URL = "https://www.hvakosterstrommen.no/api/v1/prices/{y}/{m:02d}-{d:02d}_{zone}.json"

# ENTSO-E EIC codes for the Nordic bidding zones most relevant here.
EIC = {
    "NO1": "10YNO-1--------2",
    "NO2": "10YNO-2--------T",
    "NO3": "10YNO-3--------J",
    "NO4": "10YNO-4--------1",
    "NO5": "10Y1001A1001A48H",
    "SE1": "10Y1001A1001A44P",
    "SE2": "10Y1001A1001A45N",
    "SE3": "10Y1001A1001A46L",
    "SE4": "10Y1001A1001A47J",
    "FI": "10YFI-1--------U",
    "DK1": "10YDK-1--------W",
    "DK2": "10YDK-2--------M",
    "NL": "10YNL----------L",
    "DE-LU": "10Y1001A1001A82H",
    "BE": "10YBE----------2",
}


class PriceSourceError(RuntimeError):
    """Raised when prices cannot be retrieved or parsed."""


@dataclass(frozen=True)
class PriceSeries:
    """Contiguous price series. ``values[i]`` applies from ``start + i * resolution``."""

    start: datetime  # tz-aware
    resolution_minutes: int
    values: tuple[float, ...]  # EUR/MWh

    def __post_init__(self) -> None:
        if self.start.tzinfo is None:
            raise ValueError("PriceSeries.start must be timezone-aware")

    @property
    def end(self) -> datetime:
        return self.start + timedelta(minutes=self.resolution_minutes * len(self.values))

    def timestamps(self) -> list[datetime]:
        step = timedelta(minutes=self.resolution_minutes)
        return [self.start + i * step for i in range(len(self.values))]

    def resample(self, resolution_minutes: int) -> PriceSeries:
        """Average down (e.g. 15 -> 60 min) or repeat up (60 -> 15 min)."""
        src = self.resolution_minutes
        if resolution_minutes == src:
            return self
        if resolution_minutes > src:
            if resolution_minutes % src:
                raise ValueError("target resolution must be a multiple of the source")
            k = resolution_minutes // src
            if len(self.values) % k:
                raise ValueError("series length is not a whole number of target slots")
            vals = tuple(sum(self.values[i : i + k]) / k for i in range(0, len(self.values), k))
        else:
            if src % resolution_minutes:
                raise ValueError("source resolution must be a multiple of the target")
            k = src // resolution_minutes
            vals = tuple(v for v in self.values for _ in range(k))
        return PriceSeries(self.start, resolution_minutes, vals)

    def slice_local_day(self, day: date, tz: str) -> PriceSeries:
        """Return the slots covering local calendar ``day`` (23/24/25 h around DST)."""
        zone = ZoneInfo(tz)
        lo = datetime.combine(day, datetime.min.time(), zone).astimezone(timezone.utc)
        hi = datetime.combine(day + timedelta(days=1), datetime.min.time(), zone).astimezone(timezone.utc)
        if lo < self.start or hi > self.end:
            raise PriceSourceError(f"prices do not cover {day.isoformat()} ({tz})")
        step = timedelta(minutes=self.resolution_minutes)
        i0 = int((lo - self.start) / step)
        i1 = int((hi - self.start) / step)
        return PriceSeries(lo, self.resolution_minutes, self.values[i0:i1])

    def local_days(self, tz: str) -> list[date]:
        """Local calendar days fully covered by the series."""
        zone = ZoneInfo(tz)
        first = self.start.astimezone(zone).date()
        last = self.end.astimezone(zone).date()
        out = []
        d = first
        while d <= last:
            try:
                self.slice_local_day(d, tz)
                out.append(d)
            except PriceSourceError:
                pass
            d += timedelta(days=1)
        return out


# --------------------------------------------------------------------------- CSV


def load_csv(path: str | Path) -> PriceSeries:
    """Load ``timestamp_utc,price_eur_mwh`` rows (ISO 8601 timestamps, equally spaced)."""
    rows: list[tuple[datetime, float]] = []
    with open(path, newline="") as fh:
        for row in csv.DictReader(fh):
            ts = datetime.fromisoformat(row["timestamp_utc"].replace("Z", "+00:00"))
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            rows.append((ts.astimezone(timezone.utc), float(row["price_eur_mwh"])))
    if len(rows) < 2:
        raise PriceSourceError(f"{path}: need at least two price rows")
    rows.sort()
    step = rows[1][0] - rows[0][0]
    for (a, _), (b, _) in zip(rows, rows[1:]):
        if b - a != step:
            raise PriceSourceError(f"{path}: timestamps are not equally spaced near {a.isoformat()}")
    return PriceSeries(rows[0][0], int(step.total_seconds() // 60), tuple(v for _, v in rows))


def save_csv(series: PriceSeries, path: str | Path) -> None:
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["timestamp_utc", "price_eur_mwh"])
        for ts, v in zip(series.timestamps(), series.values):
            w.writerow([ts.strftime("%Y-%m-%dT%H:%M:%SZ"), f"{v:.2f}"])


# ---------------------------------------------------------------------- ENTSO-E

_RES = {"PT15M": 15, "PT30M": 30, "PT60M": 60}


def parse_entsoe_xml(xml_text: str) -> PriceSeries:
    """Parse an ENTSO-E A44 (day-ahead prices) Publication_MarketDocument.

    Handles curve type A03 (positions omitted when the price repeats) by
    forward-filling, and joins multiple TimeSeries/Periods into one series.
    """
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise PriceSourceError(f"ENTSO-E response is not valid XML: {exc}") from exc
    for el in root.iter():  # drop namespaces; the schema version changes over time
        el.tag = el.tag.rsplit("}", 1)[-1]
    if root.tag == "Acknowledgement_MarketDocument":
        reason = root.findtext(".//text", default="unknown reason")
        raise PriceSourceError(f"ENTSO-E returned no data: {reason}")

    def _ts(text: str | None) -> datetime:
        if not text:
            raise PriceSourceError("ENTSO-E period without timeInterval")
        return datetime.fromisoformat(text.replace("Z", "+00:00"))

    points: dict[datetime, float] = {}
    resolution = None
    for period in root.iter("Period"):
        start = _ts(period.findtext("timeInterval/start"))
        end = _ts(period.findtext("timeInterval/end"))
        res = _RES.get(period.findtext("resolution") or "")
        if res is None:
            raise PriceSourceError("unsupported ENTSO-E resolution")
        if resolution not in (None, res):
            raise PriceSourceError("mixed resolutions in ENTSO-E response")
        resolution = res
        step = timedelta(minutes=res)
        n = int((end - start) / step)
        raw = {int(p.findtext("position")): float(p.findtext("price.amount")) for p in period.findall("Point")}
        if 1 not in raw:
            raise PriceSourceError("ENTSO-E period is missing position 1")
        last = raw[1]
        for pos in range(1, n + 1):
            last = raw.get(pos, last)
            points[start + (pos - 1) * step] = last
    if not points or resolution is None:
        raise PriceSourceError("ENTSO-E response contained no prices")
    ordered = sorted(points)
    step = timedelta(minutes=resolution)
    for a, b in zip(ordered, ordered[1:]):
        if b - a != step:
            raise PriceSourceError(f"gap in ENTSO-E prices at {a.isoformat()}")
    return PriceSeries(ordered[0], resolution, tuple(points[t] for t in ordered))


def fetch_entsoe(zone: str, day: date, tz: str, token: str | None = None, session=None) -> PriceSeries:
    """Fetch day-ahead prices for local ``day`` from the ENTSO-E Transparency Platform."""
    token = token or os.environ.get("ENTSOE_API_TOKEN")
    if not token:
        raise PriceSourceError("ENTSO-E needs an API token (set ENTSOE_API_TOKEN)")
    if zone not in EIC:
        raise PriceSourceError(f"unknown bidding zone {zone!r}")
    zinfo = ZoneInfo(tz)
    lo = datetime.combine(day, datetime.min.time(), zinfo).astimezone(timezone.utc)
    hi = datetime.combine(day + timedelta(days=1), datetime.min.time(), zinfo).astimezone(timezone.utc)
    params = {
        "securityToken": token,
        "documentType": "A44",
        "in_Domain": EIC[zone],
        "out_Domain": EIC[zone],
        "periodStart": lo.strftime("%Y%m%d%H%M"),
        "periodEnd": hi.strftime("%Y%m%d%H%M"),
    }
    http = session or requests
    resp = http.get(ENTSOE_URL, params=params, timeout=30)
    if resp.status_code != 200 and "Acknowledgement" not in resp.text:
        raise PriceSourceError(f"ENTSO-E HTTP {resp.status_code}")
    return parse_entsoe_xml(resp.text).slice_local_day(day, tz)


# ------------------------------------------------------------- hvakosterstrommen


def parse_hvakosterstrommen(payload: list[dict]) -> PriceSeries:
    """Parse the hvakosterstrommen.no JSON (EUR_per_kWh, excl. VAT)."""
    if not payload:
        raise PriceSourceError("empty price payload")
    rows = sorted(
        (datetime.fromisoformat(r["time_start"]).astimezone(timezone.utc), float(r["EUR_per_kWh"]) * 1000.0)
        for r in payload
    )
    step = rows[1][0] - rows[0][0] if len(rows) > 1 else timedelta(hours=1)
    return PriceSeries(rows[0][0], int(step.total_seconds() // 60), tuple(v for _, v in rows))


def fetch_hvakosterstrommen(zone: str, day: date, session=None) -> PriceSeries:
    """Keyless public API for Norwegian zones NO1 to NO5 (data from ENTSO-E)."""
    if not zone.startswith("NO"):
        raise PriceSourceError("hvakosterstrommen.no only covers NO1 to NO5")
    http = session or requests
    url = HVAKOSTER_URL.format(y=day.year, m=day.month, d=day.day, zone=zone)
    resp = http.get(url, timeout=30)
    if resp.status_code != 200:
        raise PriceSourceError(f"hvakosterstrommen.no HTTP {resp.status_code}")
    return parse_hvakosterstrommen(resp.json())


# --------------------------------------------------------------- energy-charts


def parse_energy_charts(payload: dict, max_gap_slots: int = 16, keep_long_gaps: bool = False) -> PriceSeries:
    """Parse the energy-charts.info ``/price`` response (EUR/MWh, unix seconds).

    Slots that are not published yet come as null at the end and are dropped.
    Short gaps inside the series (up to ``max_gap_slots``, 4 h at 15 min) are
    filled by linear interpolation and reported on ``filled_slots``; longer
    gaps raise, or with ``keep_long_gaps`` stay as NaN for the caller to handle.
    """
    ts = list(payload.get("unix_seconds") or [])
    vals = list(payload.get("price") or [])
    n = min(len(ts), len(vals))
    while n and vals[n - 1] is None:
        n -= 1
    ts, vals = ts[:n], vals[:n]
    if n < 2 or vals[0] is None:
        raise PriceSourceError("energy-charts.info returned no usable prices")
    step = ts[1] - ts[0]
    for a, b in zip(ts, ts[1:]):
        if b - a != step:
            raise PriceSourceError("energy-charts.info prices are not equally spaced")
    filled = 0
    i = 0
    while i < n:
        if vals[i] is not None:
            i += 1
            continue
        j = i
        while vals[j] is None:
            j += 1
        if j - i > max_gap_slots:
            if keep_long_gaps:
                for k in range(i, j):
                    vals[k] = float("nan")
                i = j
                continue
            raise PriceSourceError(f"energy-charts.info gap of {j - i} slots at {ts[i]}")
        lo, hi = vals[i - 1], vals[j]
        for k in range(i, j):
            vals[k] = lo + (hi - lo) * (k - i + 1) / (j - i + 1)
        filled += j - i
        i = j
    series = PriceSeries(datetime.fromtimestamp(ts[0], tz=timezone.utc), int(step // 60), tuple(float(v) for v in vals))
    object.__setattr__(series, "filled_slots", filled)
    return series


def fetch_energy_charts_range(zone: str, first: date, last: date, session=None) -> PriceSeries:
    """One request for a range of days (the API rate-limits per-day loops).

    Long gaps are kept as NaN, so the caller can refetch or skip those days.
    """
    http = session or requests
    params = {"bzn": zone, "start": first.isoformat(), "end": (last + timedelta(days=1)).isoformat()}
    resp = http.get(ENERGY_CHARTS_URL, params=params, timeout=60)
    if resp.status_code != 200:
        raise PriceSourceError(f"energy-charts.info HTTP {resp.status_code}")
    return parse_energy_charts(resp.json(), keep_long_gaps=True)


def fetch_energy_charts(zone: str, day: date, tz: str, session=None) -> PriceSeries:
    """Keyless day-ahead prices from Fraunhofer ISE energy-charts.info (CC BY 4.0).

    Covers most European bidding zones, e.g. ``NL``, ``DE-LU``, ``BE``, ``NO2``.
    """
    http = session or requests
    params = {"bzn": zone, "start": day.isoformat(), "end": (day + timedelta(days=1)).isoformat()}
    resp = http.get(ENERGY_CHARTS_URL, params=params, timeout=30)
    if resp.status_code != 200:
        raise PriceSourceError(f"energy-charts.info HTTP {resp.status_code}")
    return parse_energy_charts(resp.json()).slice_local_day(day, tz)


# ---------------------------------------------------------------------- EPİAŞ


def parse_epias_mcp(payload: dict) -> PriceSeries:
    """Parse the EPİAŞ Transparency Platform day-ahead clearing price (PTF) response.

    Uses ``priceEur`` (EUR/MWh as published by EPİAŞ, converted at their daily
    rate) so the series is comparable with the other markets.
    """
    items = payload.get("items") or []
    rows = []
    for it in items:
        if it.get("priceEur") is None or not it.get("date"):
            continue
        rows.append((datetime.fromisoformat(it["date"]).astimezone(timezone.utc), float(it["priceEur"])))
    rows.sort()
    if len(rows) < 2:
        raise PriceSourceError("EPİAŞ returned no usable prices")
    step = rows[1][0] - rows[0][0]
    for (a, _), (b, _) in zip(rows, rows[1:]):
        if b - a != step:
            raise PriceSourceError(f"EPİAŞ prices are not equally spaced near {a.isoformat()}")
    return PriceSeries(rows[0][0], int(step.total_seconds() // 60), tuple(v for _, v in rows))


def epias_ticket(username: str, password: str, session=None) -> str:
    """Ticket-granting ticket for the EPİAŞ APIs (free account at giris.epias.com.tr)."""
    http = session or requests
    resp = http.post(
        EPIAS_TGT_URL,
        data={"username": username, "password": password},
        headers={"Accept": "text/plain"},
        timeout=30,
    )
    if resp.status_code not in (200, 201) or not resp.text.strip():
        raise PriceSourceError(f"EPİAŞ login failed: HTTP {resp.status_code}")
    return resp.text.strip()


def fetch_epias_range(
    first: date, last: date, username: str | None = None, password: str | None = None, session=None
) -> PriceSeries:
    """Türkiye day-ahead prices (PTF) for ``first``..``last`` (Europe/Istanbul days).

    Credentials come from the arguments or ``EPIAS_USERNAME`` / ``EPIAS_PASSWORD``.
    """
    username = username or os.environ.get("EPIAS_USERNAME")
    password = password or os.environ.get("EPIAS_PASSWORD")
    if not username or not password:
        raise PriceSourceError("set EPIAS_USERNAME and EPIAS_PASSWORD (free account at giris.epias.com.tr)")
    http = session or requests
    tgt = epias_ticket(username, password, http)
    tz = ZoneInfo("Europe/Istanbul")
    body = {
        "startDate": datetime.combine(first, datetime.min.time(), tz).isoformat(),
        "endDate": datetime.combine(last, datetime.min.time(), tz).isoformat(),
    }
    resp = http.post(EPIAS_MCP_URL, json=body, headers={"TGT": tgt, "Accept": "application/json"}, timeout=60)
    if resp.status_code == 400 and last > first:
        # tomorrow's prices are not published yet: EPİAŞ rejects the range, ask up to the day before
        body["endDate"] = datetime.combine(last - timedelta(days=1), datetime.min.time(), tz).isoformat()
        resp = http.post(EPIAS_MCP_URL, json=body, headers={"TGT": tgt, "Accept": "application/json"}, timeout=60)
    if resp.status_code != 200:
        raise PriceSourceError(f"EPİAŞ HTTP {resp.status_code}: {_epias_error(resp)}")
    return parse_epias_mcp(resp.json())


def _epias_error(resp) -> str:
    try:
        data = resp.json()
    except ValueError:
        return resp.text[:300]
    return str(data.get("errors") or data.get("message") or data.get("error") or "")[:300]
