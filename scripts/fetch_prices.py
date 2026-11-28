"""Download real day-ahead prices into a CSV for backtests and the project page.

Source: hvakosterstrommen.no (keyless; republishes ENTSO-E day-ahead prices for
NO1 to NO5), or ENTSO-E directly with ``--source entsoe`` and ENTSOE_API_TOKEN.

    python scripts/fetch_prices.py --zone NO4 --start 2025-12-01 --end 2026-02-28 \
        --out data/prices_no4_2025-12-01_2026-02-28.csv
"""

from __future__ import annotations

import argparse
import math
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from lightshift.prices import (  # noqa: E402
    PriceSeries,
    PriceSourceError,
    fetch_energy_charts,
    fetch_energy_charts_range,
    fetch_entsoe,
    fetch_epias_range,
    fetch_hvakosterstrommen,
    save_csv,
)


def fetch_day(source: str, zone: str, day: date, tz: str) -> PriceSeries:
    for attempt in range(4):
        try:
            if source == "entsoe":
                return fetch_entsoe(zone, day, tz)
            if source == "energy-charts":
                return fetch_energy_charts(zone, day, tz)
            return fetch_hvakosterstrommen(zone, day).slice_local_day(day, tz)
        except (PriceSourceError, OSError) as exc:
            if attempt == 3:
                raise
            print(f"  {day}: {exc}, retrying", file=sys.stderr)
            time.sleep(2 * (attempt + 1))
    raise AssertionError("unreachable")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--zone", default="NO4")
    ap.add_argument("--start", type=date.fromisoformat)
    ap.add_argument("--end", type=date.fromisoformat, help="inclusive")
    ap.add_argument("--tz", default="Europe/Oslo")
    ap.add_argument(
        "--source", choices=["hvakosterstrommen", "energy-charts", "entsoe", "epias"], default="hvakosterstrommen"
    )
    ap.add_argument("--days-back", type=int, help="instead of --start/--end: today minus N days ...")
    ap.add_argument("--days-ahead", type=int, default=1, help="... to today plus N days (skipped if not published yet)")
    ap.add_argument("--resolution", type=int, default=60, help="resample to this many minutes")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    optional_from = None
    if args.days_back is not None:
        today = datetime.now(ZoneInfo(args.tz)).date()
        args.start = today - timedelta(days=args.days_back)
        args.end = today + timedelta(days=args.days_ahead)
        optional_from = today + timedelta(days=1)  # day-ahead prices appear around 13:00 CET
    if args.start is None or args.end is None:
        ap.error("give --start and --end, or --days-back")

    bulk = None
    if args.source == "epias":  # Türkiye, one request for the whole range
        bulk = fetch_epias_range(args.start, args.end)
    if args.source == "energy-charts":
        for attempt in range(4):
            try:
                bulk = fetch_energy_charts_range(args.zone, args.start, args.end)
                if getattr(bulk, "filled_slots", 0):
                    print(f"note: {bulk.filled_slots} missing slots filled by linear interpolation")
                break
            except (PriceSourceError, OSError) as exc:
                if attempt == 3:
                    raise
                print(f"  range request failed: {exc}, retrying", file=sys.stderr)
                time.sleep(15 * (attempt + 1))

    values: list[float] = []
    start = None
    day = args.start
    while day <= args.end:
        try:
            if bulk is not None:
                s = bulk.slice_local_day(day, args.tz)
                if any(math.isnan(v) for v in s.values):  # missing in the bulk answer: ask for the day alone
                    print(f"{day}: missing in the range response, requesting the day on its own")
                    time.sleep(5)
                    s = fetch_day(args.source, args.zone, day, args.tz)
                s = s.resample(args.resolution)
            else:
                s = fetch_day(args.source, args.zone, day, args.tz).resample(args.resolution)
        except (PriceSourceError, OSError) as exc:
            if optional_from is not None and day >= optional_from:
                print(f"{day}: not published yet ({exc}), stopping")
                break
            if args.days_back is not None:  # rolling window: keep the complete days after the gap
                print(f"{day}: no prices from the source ({exc}); skipping it and the days before it")
                values, start = [], None
                day += timedelta(days=1)
                continue
            raise
        if start is None:
            start = s.start
        elif s.start != start + timedelta(minutes=args.resolution * len(values)):
            raise SystemExit(f"gap before {day}")
        values.extend(s.values)
        print(f"{day}: {len(s.values)} slots, mean {sum(s.values) / len(s.values):.2f} EUR/MWh")
        day += timedelta(days=1)
        if bulk is None:
            time.sleep(0.2)
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    save_csv(PriceSeries(start, args.resolution, tuple(values)), args.out)
    print(f"wrote {args.out}: {len(values)} prices")


if __name__ == "__main__":
    main()
