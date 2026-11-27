"""Compare optimized schedules with a fixed daily schedule over a price history."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from .config import Config
from .prices import PriceSeries
from .scheduler import DayPlan, plan_day, plan_fixed


@dataclass(frozen=True)
class DayResult:
    day: date
    fixed: DayPlan
    optimized: DayPlan

    @property
    def savings_eur(self) -> float:
        return self.fixed.cost_eur - self.optimized.cost_eur

    @property
    def savings_pct(self) -> float:
        return 100 * self.savings_eur / self.fixed.cost_eur if self.fixed.cost_eur > 0 else 0.0


@dataclass(frozen=True)
class BacktestResult:
    days: tuple[DayResult, ...]

    @property
    def fixed_cost(self) -> float:
        return sum(d.fixed.cost_eur for d in self.days)

    @property
    def optimized_cost(self) -> float:
        return sum(d.optimized.cost_eur for d in self.days)

    @property
    def savings_pct(self) -> float:
        return 100 * (self.fixed_cost - self.optimized_cost) / self.fixed_cost if self.fixed_cost > 0 else 0.0

    def table(self) -> str:
        lines = [
            f"{'date':<12}{'fixed EUR':>11}{'optimized EUR':>15}{'saved EUR':>11}{'saved %':>9}",
            "-" * 58,
        ]
        for d in self.days:
            lines.append(
                f"{d.day.isoformat():<12}{d.fixed.cost_eur:>11.2f}{d.optimized.cost_eur:>15.2f}"
                f"{d.savings_eur:>11.2f}{d.savings_pct:>8.1f}%"
            )
        lines.append("-" * 58)
        lines.append(
            f"{'total':<12}{self.fixed_cost:>11.2f}{self.optimized_cost:>15.2f}"
            f"{self.fixed_cost - self.optimized_cost:>11.2f}{self.savings_pct:>8.1f}%"
        )
        return "\n".join(lines)


def run_backtest(cfg: Config, prices: PriceSeries) -> BacktestResult:
    results = []
    for day in prices.local_days(cfg.timezone):
        p = prices.slice_local_day(day, cfg.timezone)
        results.append(DayResult(day, plan_fixed(cfg, p, day), plan_day(cfg, p, day)))
    return BacktestResult(tuple(results))
