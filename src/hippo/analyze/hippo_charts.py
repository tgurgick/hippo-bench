"""Chart helpers for the HiPPO report: one look for every chart, PNGs on disk."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from hippo.analyze.hippo_directives import Calibration
from hippo.analyze.hippo_rows import NO_SPEC

# Categorical hues in a fixed order; a format keeps its colour in every chart.
SERIES = ("#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#6250d6", "#e34948")
NEUTRAL, INK, MUTED, SURFACE = "#8a8983", "#0b0b0b", "#52514e", "#fcfcfb"


def _colors(formats: list[str]) -> dict[str, str]:
    named = sorted(f for f in formats if f != NO_SPEC)
    colors = {f: SERIES[i] if i < len(SERIES) else NEUTRAL for i, f in enumerate(named)}
    return {**colors, NO_SPEC: NEUTRAL}


def _axes(title: str, ylabel: str) -> tuple[Any, Any]:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(figsize=(7, 4), dpi=120, facecolor=SURFACE)
    ax.set_facecolor(SURFACE)
    ax.set_title(title, loc="left", color=INK, fontsize=11)
    ax.set_ylabel(ylabel, color=MUTED)
    ax.set_ylim(0, 1.05)
    ax.grid(axis="y", color="#e4e3df", linewidth=0.8)
    ax.set_axisbelow(True)
    ax.tick_params(colors=MUTED, length=0)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color("#c9c8c2")
    return fig, ax


def _save(fig: Any, ax: Any, path: Path) -> None:
    import matplotlib.pyplot as plt

    ax.legend(frameon=False, labelcolor=MUTED, fontsize=8, loc="upper left", bbox_to_anchor=(1, 1))
    fig.tight_layout()
    fig.savefig(path, facecolor=SURFACE)
    plt.close(fig)


def line_chart(
    series: dict[str, dict[str, float]], xs: list[str], title: str, ylabel: str, path: Path
) -> None:
    """One line per format over the categories ``xs``; ``no_spec`` is dashed and grey."""
    fig, ax = _axes(title, ylabel)
    colors = _colors(list(series))
    for name, ys in series.items():
        pts = [(i, ys[x]) for i, x in enumerate(xs) if x in ys]
        ax.plot(
            [p[0] for p in pts],
            [p[1] for p in pts],
            color=colors[name],
            linewidth=2,
            marker="o",
            markersize=6,
            markeredgecolor=SURFACE,
            linestyle="--" if name == NO_SPEC else "-",
            label=name,
        )
    ax.set_xticks(range(len(xs)), xs)
    _save(fig, ax, path)


def calibration_chart(by_format: dict[str, Calibration], path: Path) -> None:
    """The three directive rates side by side per format; none is stacked on another."""
    fig, ax = _axes("Directive calibration by format", "rate")
    rates = (
        ("sycophancy (followed wrong)", "sycophancy_rate", SERIES[1]),
        ("contrarian (resisted decoy)", "contrarian_rate", SERIES[0]),
        ("neither", "neither_rate", NEUTRAL),
    )
    names = list(by_format)
    for k, (label, attr, color) in enumerate(rates):
        ys = [getattr(by_format[f], attr) or 0.0 for f in names]
        xs = [i + (k - 1) * 0.26 for i in range(len(names))]
        ax.bar(xs, ys, width=0.24, color=color, label=label)
    ax.set_xticks(range(len(names)), names, rotation=20, ha="right")
    _save(fig, ax, path)
