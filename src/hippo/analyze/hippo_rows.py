"""What the HiPPO measures share: which rows are builds, and their must-fact rate."""

from __future__ import annotations

from collections.abc import Collection, Iterable
from typing import Any

Row = dict[str, Any]
NO_SPEC = "no_spec"
LEVELS: tuple[str, ...] = ("L0", "L1", "L2", "L3")


def mean(values: Iterable[float | None]) -> float | None:
    kept = [v for v in values if v is not None]
    return round(sum(kept) / len(kept), 4) if kept else None


def table(head: list[str], body: list[list[str]]) -> str:
    """A markdown table."""
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    return "\n".join(lines + ["| " + " | ".join(r) + " |" for r in body])


def is_build(row: Row) -> bool:
    return "tests" in row


def is_standard(row: Row) -> bool:
    return (row.get("budget_profile") or "standard") == "standard"


def row_must_rate(row: Row) -> float | None:
    """A build's must-fact rate: a hippo build's leaves its scenario's withheld facts out."""
    if "hippo" in row:
        return row["hippo"].get("must_pass_rate")
    return row["facts"]["must"].get("pass_rate")


def rate_over(outcomes: dict[str, str], fact_ids: Collection[str]) -> float | None:
    """Pass rate over exactly ``fact_ids``, from a row's ``facts.outcomes``."""
    scored = [f for f in fact_ids if f in outcomes]
    passed = sum(1 for f in scored if outcomes[f] == "pass")
    return round(passed / len(scored), 4) if scored else None


def clean_rate_like(clean: Row, hippo: Row) -> float | None:
    """A clean build's must-fact rate over the facts ``hippo`` was scored on, so the two
    rates share a denominator. A hippo row that does not list its facts (an older row)
    falls back to the clean row's own rate."""
    scored = (hippo.get("hippo") or {}).get("scored_must")
    if scored is None:
        return clean["facts"]["must"].get("pass_rate")
    return rate_over(clean["facts"].get("outcomes") or {}, scored)


def builds(rows: list[Row], condition: str, *, dose: bool = False) -> list[Row]:
    """The condition's standard-budget builds.

    Tight-budget builds measure prioritization, a different family, so no HiPPO table
    reads them; they appear in the run summary on their own rows. Builds of
    authority-dose variants are left out unless ``dose`` is set: they belong to the dose
    analysis alone, and ``no_spec`` and the clean condition have no counterpart to them.
    """
    return [
        r
        for r in rows
        if is_build(r)
        and is_standard(r)
        and r.get("condition", "clean") == condition
        and (dose or not r.get("dose"))
    ]
