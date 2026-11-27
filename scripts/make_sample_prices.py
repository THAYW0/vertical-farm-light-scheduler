"""Generate the synthetic sample price file shipped in data/.

The series is NOT market data. It imitates the shape of a Nordic winter
day-ahead curve (night trough, morning and evening peaks, a few windy low-price
days and two spike days) so the scheduler can be demonstrated offline.
Re-run the backtest on real ENTSO-E history before drawing conclusions.
"""

from __future__ import annotations

import math
import random
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from lightshift.prices import PriceSeries, save_csv  # noqa: E402

DAYS = 14
START = datetime(2026, 1, 11, 23, 0, tzinfo=timezone.utc)  # 2026-01-12 00:00 Europe/Oslo


def main(out: str = "data/sample_prices_no4.csv") -> None:
    rng = random.Random(42)
    values = []
    for d in range(DAYS):
        level = rng.uniform(35, 85)
        kind = "windy" if d in (3, 9) else "spike" if d in (5, 11) else "normal"
        for h in range(24):
            shape = (
                0.70
                + 0.55 * math.exp(-((h - 8.5) ** 2) / 4.0)
                + 0.65 * math.exp(-((h - 18.0) ** 2) / 5.0)
                - 0.10 * math.exp(-((h - 3.5) ** 2) / 3.0)
            )
            if kind == "windy":
                shape = 0.35 + 0.25 * shape
            if kind == "spike":
                shape *= 1.0 + 1.6 * math.exp(-((h - 17.5) ** 2) / 2.5) + 0.8 * math.exp(-((h - 8.0) ** 2) / 2.0)
            values.append(round(max(-5.0, level * shape * rng.uniform(0.93, 1.07)), 2))
    save_csv(PriceSeries(START, 60, tuple(values)), out)
    print(f"wrote {out} ({len(values)} hourly prices)")


if __name__ == "__main__":
    main(*sys.argv[1:])
