"""Command line interface: ``lightshift plan`` and ``lightshift backtest``."""

from __future__ import annotations

import argparse
import os
import sys
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from . import __version__
from .backtest import run_backtest
from .config import Config, ConfigError, load_config
from .export import plan_to_dict, write_json
from .prices import PriceSeries, PriceSourceError, fetch_entsoe, fetch_hvakosterstrommen, load_csv
from .scheduler import DayPlan, InfeasibleScheduleError, plan_day, plan_fixed
from .sync import FirebaseSink, InMemorySink


def _prices_for_day(cfg: Config, source: str, day: date, csv_path: str | None) -> PriceSeries:
    if source == "csv":
        return load_csv(csv_path or cfg.prices.csv_path).slice_local_day(day, cfg.timezone)
    if source == "entsoe":
        return fetch_entsoe(cfg.bidding_zone, day, cfg.timezone, token=os.environ.get(cfg.prices.entsoe_token_env))
    if source == "hvakosterstrommen":
        return fetch_hvakosterstrommen(cfg.bidding_zone, day).slice_local_day(day, cfg.timezone)
    raise PriceSourceError(f"unknown price source {source!r}")


def _summary(plan: DayPlan, baseline: DayPlan) -> str:
    tz = ZoneInfo(plan.timezone)
    lines = [f"Schedule for {plan.day.isoformat()} ({plan.timezone}, {plan.slot_minutes} min slots)"]
    if plan.blackout:
        s, e = plan.blackout
        n = len(plan.prices)
        lines.append(
            f"  Room blackout: {plan.slot_starts[s % n].astimezone(tz):%H:%M} to "
            f"{plan.slot_end((e - 1) % n).astimezone(tz):%H:%M}"
        )
    width = max(len(g.group.name) for g in plan.groups)
    for gp in plan.groups:
        bar = "".join("#" if v else "." for v in gp.on)
        tag = "P" if gp.group.priority else " "
        lines.append(
            f"  {gp.group.name:<{width}} {tag} {bar}  {gp.delivered_minutes / 60:5.2f} h  EUR {gp.cost_eur:6.2f}"
        )
    saved = baseline.cost_eur - plan.cost_eur
    pct = 100 * saved / baseline.cost_eur if baseline.cost_eur > 0 else 0.0
    lines.append(f"  Cost: EUR {plan.cost_eur:.2f} (fixed schedule EUR {baseline.cost_eur:.2f}, {pct:.1f}% lower)")
    return "\n".join(lines)


def cmd_plan(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    tz = ZoneInfo(cfg.timezone)
    day = date.fromisoformat(args.date) if args.date else (datetime.now(tz) + timedelta(days=1)).date()
    source = args.source or cfg.prices.source
    prices = _prices_for_day(cfg, source, day, args.prices)
    plan = plan_day(cfg, prices, day)
    baseline = plan_fixed(cfg, prices, day)
    doc = plan_to_dict(cfg, plan, baseline)
    out = write_json(doc, args.out or f"out/schedule_{day.isoformat()}.json")
    print(_summary(plan, baseline))
    print(f"  JSON: {out}")
    if args.chart:
        from .plot import plot_schedule

        print(f"  Chart: {plot_schedule(plan, args.chart, baseline)}")
    if args.sync == "firebase":
        print(f"  Firebase: {FirebaseSink(cfg.firebase).publish(doc)}")
    elif args.sync == "mock":
        print(f"  Mock sync: {InMemorySink(cfg.firebase.path).publish(doc)}")
    return 0


def cmd_backtest(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    prices = load_csv(args.prices or cfg.prices.csv_path)
    result = run_backtest(cfg, prices)
    print(result.table())
    if args.chart:
        from .plot import plot_backtest

        print(f"Chart: {plot_backtest(result, args.chart, label=args.label)}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="lightshift", description="Price-aware grow light scheduling.")
    p.add_argument("--version", action="version", version=f"lightshift {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    pl = sub.add_parser("plan", help="compute the schedule for one day")
    pl.add_argument("-c", "--config", default="config/example.yaml")
    pl.add_argument("-d", "--date", help="local date YYYY-MM-DD (default: tomorrow)")
    pl.add_argument("-s", "--source", choices=["csv", "entsoe", "hvakosterstrommen"])
    pl.add_argument("--prices", help="CSV path when --source csv")
    pl.add_argument("-o", "--out", help="JSON output path")
    pl.add_argument("--chart", help="write a PNG chart to this path")
    pl.add_argument("--sync", choices=["none", "mock", "firebase"], default="none")
    pl.set_defaults(func=cmd_plan)

    bt = sub.add_parser("backtest", help="compare against a fixed schedule over a CSV price history")
    bt.add_argument("-c", "--config", default="config/example.yaml")
    bt.add_argument("--prices", help="CSV with timestamp_utc,price_eur_mwh")
    bt.add_argument("--chart", help="write a PNG chart to this path")
    bt.add_argument("--label", default="synthetic prices", help="describes the price data in the chart title")
    bt.set_defaults(func=cmd_backtest)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (ConfigError, PriceSourceError, InfeasibleScheduleError, FileNotFoundError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
