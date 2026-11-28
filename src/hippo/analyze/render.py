"""Small markdown helpers for the report."""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import pandas as pd


def is_missing(value: Any) -> bool:
    return value is None or (isinstance(value, float) and math.isnan(value))


def fmt(value: Any, digits: int = 3) -> str:
    if is_missing(value):
        return "n/a"
    if isinstance(value, bool) or type(value).__name__ == "bool_":
        return "yes" if value else "no"
    if isinstance(value, float):
        return number(value, digits)
    # Keep table cells intact: a pipe would start a new column.
    return str(value).replace("|", "/")


def number(value: float, digits: int = 3) -> str:
    """Three decimals for rates; fewer for counts and token totals, which run large."""
    size = abs(value)
    return f"{value:,.0f}" if size >= 1000 else f"{value:.{1 if size >= 100 else digits}f}"


def interval(mean: Any, low: Any, high: Any, digits: int = 3) -> str:
    """``mean [low, high]``; the interval is left out when there is none."""
    if is_missing(mean):
        return "n/a"
    if is_missing(low) or is_missing(high):
        return f"{number(float(mean), digits)} [no CI]"
    low_high = f"{number(float(low), digits)}, {number(float(high), digits)}"
    return f"{number(float(mean), digits)} [{low_high}]"


def md_table(frame: pd.DataFrame, columns: Mapping[str, str] | None = None) -> str:
    """A pipe table of ``frame``. ``columns`` maps column -> header and picks the order."""
    columns = columns or {c: c for c in frame.columns}
    lines = ["| " + " | ".join(columns.values()) + " |", "|" + "---|" * len(columns)]
    for record in frame.to_dict("records"):
        lines.append("| " + " | ".join(fmt(record.get(c)) for c in columns) + " |")
    return "\n".join(lines)


def image(chart_file: str, alt: str) -> str:
    return f"![{alt}]({chart_file})"
