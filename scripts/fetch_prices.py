"""Download real day-ahead prices into a CSV for backtests and the project page.

Source: hvakosterstrommen.no (keyless; republishes ENTSO-E day-ahead prices for
NO1 to NO5), or ENTSO-E directly with ``--source entsoe`` and ENTSOE_API_TOKEN.

    python scripts/fetch_prices.py --zone NO4 --start 2025-12-01 --end 2026-02-28 \
        --out data/prices_no4_2025-12-01_2026-02-28.csv
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from lightshift.prices import (  # noqa: E402
    PriceSeries,
    PriceSourceError,
    fetch_entsoe,
    fetch_hvakosterstrommen,
    save_csv,
)


def fetch_day(source: str, zone: str, day: date, tz: str) -> PriceSeries:
    for attempt in range(4):
        try:
            if source == "entsoe":
                return fetch_entsoe(zone, day, tz)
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
    ap.add_argument("--start", required=True, type=date.fromisoformat)
    ap.add_argument("--end", required=True, type=date.fromisoformat, help="inclusive")
    ap.add_argument("--tz", default="Europe/Oslo")
    ap.add_argument("--source", choices=["hvakosterstrommen", "entsoe"], default="hvakosterstrommen")
    ap.add_argument("--resolution", type=int, default=60, help="resample to this many minutes")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    values: list[float] = []
    start = None
    day = args.start
    while day <= args.end:
        s = fetch_day(args.source, args.zone, day, args.tz).resample(args.resolution)
        if start is None:
            start = s.start
        elif s.start != start + timedelta(minutes=args.resolution * len(values)):
            raise SystemExit(f"gap before {day}")
        values.extend(s.values)
        print(f"{day}: {len(s.values)} slots, mean {sum(s.values) / len(s.values):.2f} EUR/MWh")
        day += timedelta(days=1)
        time.sleep(0.2)
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    save_csv(PriceSeries(start, args.resolution, tuple(values)), args.out)
    print(f"wrote {args.out}: {len(values)} prices")


if __name__ == "__main__":
    main()
