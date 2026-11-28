"""Static charts (requires the ``plot`` extra: matplotlib)."""

from __future__ import annotations

from pathlib import Path
from zoneinfo import ZoneInfo

from .backtest import BacktestResult
from .scheduler import DayPlan

INK = "#191919"
INK_2 = "#666666"
GRID = "#e6e6e6"
LIT = "#6cc995"
LIT_PRIORITY = "#12824a"
BASELINE = "#a6a6a6"
BLACKOUT = "#3a3a3a"
SHIFT = "#12824a"
ACCENT = "#12824a"


def _style(ax) -> None:
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(GRID)
    ax.tick_params(colors=INK_2, labelsize=9)
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)


def plot_schedule(plan: DayPlan, path: str | Path, baseline: DayPlan | None = None, title: str | None = None) -> Path:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Patch

    n = len(plan.prices)
    hours = plan.slot_minutes / 60
    x = [i * hours for i in range(n + 1)]
    groups = plan.groups
    fig, (ax_p, ax_g) = plt.subplots(
        2,
        1,
        figsize=(10, 2.2 + 0.42 * len(groups)),
        sharex=True,
        gridspec_kw={"height_ratios": [1.3, max(1.0, 0.32 * len(groups))], "hspace": 0.12},
    )
    fig.patch.set_facecolor("white")

    # price panel
    ax_p.stairs(plan.prices, x, color=INK, linewidth=1.8)
    ax_p.set_ylabel("EUR/MWh", color=INK_2, fontsize=9)
    _style(ax_p)

    # shift and blackout shading, both panels
    for ax in (ax_p, ax_g):
        for i, s in enumerate(plan.shift_mask):
            if s:
                ax.axvspan(x[i], x[i + 1], color=SHIFT, alpha=0.10, linewidth=0)
        for i in plan.blackout_slots():
            ax.axvspan(x[i], x[i + 1], color=BLACKOUT, alpha=0.12, linewidth=0)

    # gantt
    for row, gp in enumerate(groups):
        y = len(groups) - 1 - row
        color = LIT_PRIORITY if gp.group.priority else LIT
        if gp.ppfd is not None:  # dimming: opacity follows PPFD
            top = max(gp.ppfd) or 1.0
            for i, q in enumerate(gp.ppfd):
                if q > 0:
                    alpha = 0.25 + 0.75 * q / top
                    ax_g.barh(y, hours, left=i * hours, height=0.62, color=color, alpha=alpha, linewidth=0)
            continue
        for start, end in gp.blocks():
            ax_g.barh(
                y, (end - start) * hours, left=start * hours, height=0.62, color=color, edgecolor="white", linewidth=2
            )
    ax_g.set_yticks(range(len(groups)))
    ax_g.set_yticklabels(
        [g.group.name + (" *" if g.group.priority else "") for g in reversed(groups)], fontsize=9, color=INK
    )
    _style(ax_g)
    ax_g.grid(axis="y", visible=False)
    ax_g.grid(axis="x", color=GRID, linewidth=0.8)

    tz = ZoneInfo(plan.timezone)
    step = max(1, int(round(2 / hours)))
    ticks = list(range(0, n + 1, step))
    ax_g.set_xticks([x[i] for i in ticks])
    labels = [plan.slot_starts[i].astimezone(tz).strftime("%H:%M") if i < n else "24:00" for i in ticks]
    ax_g.set_xticklabels(labels)
    ax_g.set_xlim(0, x[-1])

    handles = [
        Patch(color=LIT, label="Light on"),
        Patch(color=LIT_PRIORITY, label="Light on (priority *)"),
        Patch(color=BLACKOUT, alpha=0.25, label="Room-wide blackout"),
        Patch(color=SHIFT, alpha=0.3, label="Staff shift"),
    ]
    ax_g.legend(
        handles=handles,
        loc="upper center",
        bbox_to_anchor=(0.5, -0.28),
        ncol=4,
        frameon=False,
        fontsize=9,
        labelcolor=INK_2,
    )

    head = title or f"{plan.day.isoformat()}  ·  optimized cost EUR {plan.cost_eur:.2f}"
    if baseline is not None and baseline.cost_eur > 0:
        pct = 100 * (baseline.cost_eur - plan.cost_eur) / baseline.cost_eur
        head += f"  vs fixed EUR {baseline.cost_eur:.2f}  ({pct:.1f}% lower)"
    ax_p.set_title(head, loc="left", fontsize=11, color=INK, pad=10)

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=160, bbox_inches="tight")
    plt.close(fig)
    return path


def plot_backtest(result: BacktestResult, path: str | Path, label: str = "synthetic prices") -> Path:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    days = result.days
    xs = list(range(len(days)))
    w = 0.38
    fig, ax = plt.subplots(figsize=(10, 3.6))
    fig.patch.set_facecolor("white")
    ax.bar([i - w / 2 - 0.01 for i in xs], [d.fixed.cost_eur for d in days], w, color=BASELINE, label="Fixed schedule")
    ax.bar(
        [i + w / 2 + 0.01 for i in xs],
        [d.optimized.cost_eur for d in days],
        w,
        color=ACCENT,
        label="Price-aware schedule",
    )
    step = 1 if len(days) <= 21 else 7
    ax.set_xticks(xs[::step])
    ax.set_xticklabels([d.day.strftime("%d %b") for d in days][::step], fontsize=8, rotation=0)
    ax.set_ylabel("Lighting cost per day (EUR)", color=INK_2, fontsize=9)
    _style(ax)
    ax.legend(frameon=False, fontsize=9, labelcolor=INK_2, loc="upper left")
    ax.set_title(
        f"{len(days)} days, {label}: EUR {result.fixed_cost:.0f} fixed vs "
        f"EUR {result.optimized_cost:.0f} price-aware ({result.savings_pct:.1f}% lower)",
        loc="left",
        fontsize=11,
        color=INK,
        pad=10,
    )
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=160, bbox_inches="tight")
    plt.close(fig)
    return path
