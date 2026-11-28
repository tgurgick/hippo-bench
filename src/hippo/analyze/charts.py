"""Report charts: PNG files drawn with matplotlib's Agg backend.

Every axis shows one named metric. The dev-cycle profile is small multiples, one panel
per family with its own scale, so no area or sum across families can be read off it.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import pandas as pd
    from matplotlib.axes import Axes

SURFACE = "#fcfcfb"
INK = "#0b0b0b"
INK_2 = "#52514e"
MUTED = "#898781"
GRID = "#e1e0d9"
AXIS = "#c3c2b7"
BLUE = "#2a78d6"
# Fixed categorical order; a format keeps its slot whatever else is on the chart.
SERIES = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#6250d6", "#e34948"]


@dataclass(frozen=True)
class Chart:
    """What a chart file shows: the metric on each axis of each panel."""

    file: str
    title: str
    panels: tuple[tuple[str, ...], ...]


def _pyplot() -> Any:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    return plt


def _style(ax: Axes, grid_axis: str = "x") -> None:
    ax.set_facecolor(SURFACE)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(AXIS)
    ax.tick_params(colors=MUTED, labelsize=8, length=0)
    ax.grid(axis=grid_axis, color=GRID, linewidth=0.6)
    ax.set_axisbelow(True)


def _legend(ax: Axes) -> None:
    """Above the plot, right-aligned, so it never sits on a mark."""
    ax.legend(
        fontsize=7,
        frameon=False,
        labelcolor=INK_2,
        loc="lower right",
        bbox_to_anchor=(1.0, 1.0),
        ncol=4,
    )


def _save(fig: Any, path: Path) -> None:
    fig.patch.set_facecolor(SURFACE)
    fig.savefig(path, dpi=150, bbox_inches="tight")
    _pyplot().close(fig)


def _interval_bars(ax: Axes, summary: pd.DataFrame, formats: Sequence[str]) -> None:
    """Horizontal bars of ``mean`` with the CI as a whisker, formats in the given order."""
    import pandas as pd

    by_format = summary.set_index("format")
    present = [f for f in formats if f in by_format.index]
    ys = [len(formats) - 1 - formats.index(f) for f in present]
    means = [float(by_format.loc[f, "mean"]) for f in present]
    ax.barh(ys, means, height=0.55, color=BLUE)
    for y, f, mean in zip(ys, present, means, strict=True):
        low, high = by_format.loc[f, "ci_low"], by_format.loc[f, "ci_high"]
        if pd.notna(low) and pd.notna(high):
            ax.plot([low, high], [y, y], color=INK, linewidth=1.2, solid_capstyle="butt")
        ax.annotate(
            f"{mean:.2f}",
            (max(mean, high if pd.notna(high) else mean), y),
            xytext=(4, 0),
            textcoords="offset points",
            va="center",
            fontsize=8,
            color=INK_2,
        )
    ax.set_yticks(range(len(formats)))
    ax.set_yticklabels(list(reversed(formats)), color=INK, fontsize=8)
    ax.set_ylim(-0.6, len(formats) - 0.4)
    ax.margins(x=0.15)
    ax.set_xlim(left=0)


def leaderboard_chart(summary: pd.DataFrame, metric: str, label: str, path: Path) -> Chart | None:
    """Formats by one metric's mean, best at the top, with 95% CIs."""
    if summary.empty:
        return None
    plt = _pyplot()
    ordered = summary.sort_values("mean", ascending=False, kind="stable")["format"].tolist()
    fig, ax = plt.subplots(figsize=(6.4, 0.45 * len(ordered) + 1.2))
    _style(ax)
    _interval_bars(ax, summary, ordered)
    ax.set_xlabel(f"{label} (mean of task means, 95% CI over tasks)", color=INK_2, fontsize=8)
    ax.set_title(f"Leaderboard: {label}", color=INK, fontsize=10, loc="left")
    _save(fig, path)
    return Chart(path.name, f"Leaderboard: {label}", ((metric,),))


def heatmap_chart(matrix: pd.DataFrame, path: Path) -> Chart | None:
    """Format × fact category pass rates, one sequential hue."""
    if matrix.empty:
        return None
    from matplotlib.colors import LinearSegmentedColormap

    plt = _pyplot()
    cmap = LinearSegmentedColormap.from_list("blue", ["#eef4fd", "#86b6ef", "#256abf", "#0d366b"])
    cmap = cmap.with_extremes(bad=SURFACE)
    fig, ax = plt.subplots(
        figsize=(1.1 * len(matrix.columns) + 2.2, 0.45 * len(matrix.index) + 1.4)
    )
    image = ax.imshow(matrix.to_numpy(dtype=float), cmap=cmap, vmin=0, vmax=1, aspect="auto")
    ax.set_xticks(range(len(matrix.columns)))
    ax.set_xticklabels(matrix.columns, rotation=30, ha="right", fontsize=8, color=INK)
    ax.set_yticks(range(len(matrix.index)))
    ax.set_yticklabels(matrix.index, fontsize=8, color=INK)
    ax.tick_params(length=0)
    for spine in ax.spines.values():
        spine.set_visible(False)
    # White gaps between cells.
    ax.set_xticks([x - 0.5 for x in range(1, len(matrix.columns))], minor=True)
    ax.set_yticks([y - 0.5 for y in range(1, len(matrix.index))], minor=True)
    ax.grid(which="minor", color=SURFACE, linewidth=2)
    ax.tick_params(which="minor", length=0)
    for i, row in enumerate(matrix.to_numpy(dtype=float)):
        for j, value in enumerate(row):
            if value == value:  # not NaN
                ax.text(
                    j,
                    i,
                    f"{value:.2f}",
                    ha="center",
                    va="center",
                    fontsize=8,
                    color="#ffffff" if value > 0.55 else INK,
                )
    bar = fig.colorbar(image, ax=ax, fraction=0.04, pad=0.02)
    bar.outline.set_visible(False)
    bar.ax.tick_params(labelsize=7, colors=MUTED, length=0)
    title = "Fact pass rate by format and fact category"
    ax.set_title(title, color=INK, fontsize=10, loc="left")
    _save(fig, path)
    return Chart(path.name, title, (tuple(f"cat_{c}_pass_rate" for c in matrix.columns),))


def pareto_chart(efficiency: pd.DataFrame, path: Path) -> Chart | None:
    """Cost per build against must-fact pass rate, with the Pareto frontier drawn."""
    points = efficiency.dropna(subset=["must_pass_rate", "cost_usd_per_build"])
    if points.empty:
        return None
    plt = _pyplot()
    fig, ax = plt.subplots(figsize=(6.4, 4.2))
    _style(ax, grid_axis="both")
    frontier = points[points["on_pareto_frontier"]].sort_values("cost_usd_per_build")
    ax.plot(
        frontier["cost_usd_per_build"],
        frontier["must_pass_rate"],
        color=INK_2,
        linewidth=1,
        linestyle="--",
        label="Pareto frontier",
        zorder=1,
    )
    for on, face, name in ((True, BLUE, "on the frontier"), (False, SURFACE, "dominated")):
        subset = points[points["on_pareto_frontier"] == on]
        ax.scatter(
            subset["cost_usd_per_build"],
            subset["must_pass_rate"],
            s=48,
            facecolor=face,
            edgecolor=BLUE,
            linewidth=1.5,
            label=name,
            zorder=2,
        )
    for p in points.itertuples(index=False):
        ax.annotate(
            p.format,
            (p.cost_usd_per_build, p.must_pass_rate),
            xytext=(6, 5),
            textcoords="offset points",
            fontsize=8,
            color=INK,
        )
    ax.set_xlabel("cost per build (USD)", color=INK_2, fontsize=8)
    ax.set_ylabel("must-fact pass rate", color=INK_2, fontsize=8)
    ax.margins(0.15)
    _legend(ax)
    title = "Cost against quality"
    ax.set_title(title, color=INK, fontsize=10, loc="left")
    _save(fig, path)
    return Chart(path.name, title, (("cost_usd", "must_pass_rate"),))


def trajectory_chart(curves: dict[str, list[tuple[int, float]]], path: Path) -> Chart | None:
    """Median must-pass rate over turns, one line per format."""
    if not curves:
        return None
    plt = _pyplot()
    fig, ax = plt.subplots(figsize=(6.4, 4.0))
    _style(ax, grid_axis="y")
    for i, (fmt, curve) in enumerate(sorted(curves.items())):
        ax.plot(
            [t for t, _ in curve],
            [v for _, v in curve],
            color=SERIES[i] if i < len(SERIES) else MUTED,
            linewidth=2,
            drawstyle="steps-post",
            label=fmt,
        )
    ax.set_ylim(-0.02, 1.02)
    ax.set_xlabel("turn", color=INK_2, fontsize=8)
    ax.set_ylabel("median must-fact pass rate", color=INK_2, fontsize=8)
    _legend(ax)
    title = "Trajectory: median must-fact pass rate over turns"
    ax.set_title(title, color=INK, fontsize=10, loc="left")
    _save(fig, path)
    return Chart(path.name, title, (("must_pass_rate",),))


def profile_chart(
    panels: Sequence[tuple[str, str, str, pd.DataFrame]], formats: Sequence[str], path: Path
) -> Chart | None:
    """The dev-cycle profile: one panel per family, formats on the axis.

    ``panels`` holds (family title, metric name, metric label, format summary). Each
    panel has its own scale; the panels are not comparable with each other by design.
    """
    if not formats or all(summary.empty for *_, summary in panels):
        return None
    plt = _pyplot()
    cols = 3
    rows = -(-len(panels) // cols)
    fig, axes = plt.subplots(
        rows, cols, figsize=(11, (0.36 * len(formats) + 1.3) * rows), squeeze=False
    )
    flat = list(axes.flat)
    for ax, (family, _, label, summary) in zip(flat, panels, strict=False):
        _style(ax)
        ax.set_title(f"{family}\n{label}", color=INK, fontsize=9, loc="left")
        if summary.empty:
            ax.text(
                0.5, 0.5, "no data", transform=ax.transAxes, ha="center", va="center", color=MUTED
            )
            ax.set_xticks([])
            ax.set_yticks(range(len(formats)))
            ax.set_yticklabels(list(reversed(formats)), color=INK, fontsize=8)
            ax.set_ylim(-0.6, len(formats) - 0.4)
            ax.grid(False)
        else:
            _interval_bars(ax, summary, list(formats))
    for ax in flat[len(panels) :]:
        ax.set_visible(False)
    fig.suptitle(
        "Dev-cycle profile (one panel per family; scales differ and are not combined)",
        color=INK,
        fontsize=10,
        x=0.01,
        ha="left",
    )
    fig.tight_layout()
    _save(fig, path)
    return Chart(path.name, "Dev-cycle profile", tuple((name,) for _, name, _, _ in panels))
