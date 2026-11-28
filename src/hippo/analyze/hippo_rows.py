"""What the HiPPO measures share: which rows are builds, and their must-fact rate."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

Row = dict[str, Any]
NO_SPEC = "no_spec"
LEVELS: tuple[str, ...] = ("L0", "L1", "L2", "L3")


def mean(values: Iterable[float | None]) -> float | None:
    kept = [v for v in values if v is not None]
    return round(sum(kept) / len(kept), 4) if kept else None


def is_build(row: Row) -> bool:
    return "tests" in row


def row_must_rate(row: Row) -> float | None:
    if "hippo" in row:
        return row["hippo"].get("must_pass_rate")
    return row["facts"]["must"].get("pass_rate")


def builds(rows: list[Row], condition: str) -> list[Row]:
    return [r for r in rows if is_build(r) and r.get("condition", "clean") == condition]
