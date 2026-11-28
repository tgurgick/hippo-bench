"""The ingredient track's measures, one per build or per cell (SPEC §3.10).

Each measure belongs to one dev-cycle family and is modelled on its own.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from hippo.analyze.swirl import (
    mean_pass_rate,
    normalized_divergence,
    outcome_divergence,
    pass_vectors,
)
from hippo.ingredients.taxonomy import INGREDIENT_IDS

MIN_SWIRL_SEEDS = 5  # SPEC §3.7
LOG_TOKENS = "log_spec_tokens"
CELL = ("task", "format", "builder", "model", "scenario", "writer")

Row = dict[str, Any]


def _dig(row: Row, *path: str) -> float | None:
    cur: Any = row
    for key in path:
        if not isinstance(cur, dict) or cur.get(key) is None:
            return None
        cur = cur[key]
    return float(cur) if isinstance(cur, int | float) else None


@dataclass(frozen=True)
class Measure:
    family: str
    label: str
    profile: str  # the budget profile whose builds carry this measure
    value: Callable[[Row], float | None] | None  # None: computed per cell, across seeds


def _at(*path: str) -> Callable[[Row], float | None]:
    return lambda row: _dig(row, *path)


MEASURES: tuple[Measure, ...] = (
    Measure("Quality", "must-fact pass rate", "standard", _at("facts", "must", "pass_rate")),
    Measure("Goal clarity", "goal-implied pass rate", "standard", _at("goal_implied", "pass_rate")),
    Measure(
        "Prioritization",
        "must-fact pass rate, tight budget",
        "tight",
        _at("facts", "must", "pass_rate"),
    ),
    Measure("Swirl", "normalized outcome divergence", "standard", None),
    Measure("Efficiency", "turns", "standard", _at("usage", "turns")),
    Measure("Efficiency", "output tokens", "standard", _at("usage", "output_tokens")),
    Measure("Efficiency", "cost (USD)", "standard", _at("usage", "cost_usd")),
    Measure(
        "Efficiency",
        "turns to first passing must-test",
        "standard",
        _at("trajectory", "turns_to_first_must_pass"),
    ),
    Measure("Efficiency", "churn ratio", "standard", _at("churn", "ratio")),
    Measure(
        "Changeability", "change-request pass rate", "standard", _at("change_request", "pass_rate")
    ),
    Measure(
        "Changeability",
        "change-request regression rate",
        "standard",
        _at("change_request", "regression_rate"),
    ),
    Measure("Changeability", "change-request turns", "standard", _at("change_request", "turns")),
    Measure(
        "Changeability", "change-request cost (USD)", "standard", _at("change_request", "cost_usd")
    ),
)
FAMILIES: tuple[str, ...] = tuple(dict.fromkeys(m.family for m in MEASURES))


MEASURES: tuple[Measure, ...] = (
    Measure("Quality", "must-fact pass rate", "standard", _at("facts", "must", "pass_rate")),
    Measure("Goal clarity", "goal-implied pass rate", "standard", _at("goal_implied", "pass_rate")),
    Measure(
        "Prioritization",
        "must-fact pass rate, tight budget",
        "tight",
        _at("facts", "must", "pass_rate"),
    ),
    Measure("Swirl", "normalized outcome divergence", "standard", None),
    Measure("Efficiency", "turns", "standard", _at("usage", "turns")),
    Measure("Efficiency", "output tokens", "standard", _at("usage", "output_tokens")),
    Measure("Efficiency", "cost (USD)", "standard", _at("usage", "cost_usd")),
    Measure(
        "Efficiency",
        "turns to first passing must-test",
        "standard",
        _at("trajectory", "turns_to_first_must_pass"),
    ),
    Measure("Efficiency", "churn ratio", "standard", _at("churn", "ratio")),
    Measure(
        "Changeability", "change-request pass rate", "standard", _at("change_request", "pass_rate")
    ),
    Measure(
        "Changeability",
        "change-request regression rate",
        "standard",
        _at("change_request", "regression_rate"),
    ),
    Measure("Changeability", "change-request turns", "standard", _at("change_request", "turns")),
    Measure(
        "Changeability", "change-request cost (USD)", "standard", _at("change_request", "cost_usd")
    ),
)
FAMILIES: tuple[str, ...] = tuple(dict.fromkeys(m.family for m in MEASURES))


def condition_label(row: Row) -> str:
    level = row.get("level")
    return (
        f"{row.get('condition', 'clean')}_{level}" if level else str(row.get("condition", "clean"))
    )


def seed_divergence(results: Sequence[Mapping[str, str]]) -> float | None:
    """Normalized outcome divergence across one cell's seeds, by the swirl module's rule.

    None when it is undefined (SPEC §3.7). The caller enforces the minimum seed count.
    """
    vectors = pass_vectors([{"test_results": r} for r in results])
    return normalized_divergence(outcome_divergence(vectors), mean_pass_rate(vectors))


def _base(row: Row) -> dict[str, Any]:
    tags = row["spec"]["ingredients"]
    obs: dict[str, Any] = {k: row.get(k) for k in CELL}
    obs.update({i: float(tags.get(i, 0) > 0) for i in INGREDIENT_IDS})
    obs[LOG_TOKENS] = math.log(max(int(row["spec"].get("tokens") or 0), 1))
    return obs


def observations(rows: list[Row], measure: Measure) -> list[dict[str, Any]]:
    """One record per build, or per cell for a cross-seed measure, with the model's columns."""
    usable = [
        r
        for r in rows
        if r.get("budget_profile", "standard") == measure.profile
        and (r.get("spec") or {}).get("ingredients") is not None
    ]
    out: list[dict[str, Any]] = []
    if measure.value is not None:
        for r in usable:
            y = measure.value(r)
            if y is not None:
                out.append({**_base(r), "y": y})
        return out
    cells: dict[tuple[Any, ...], list[Row]] = {}
    for r in usable:
        cells.setdefault(tuple(r.get(k) for k in CELL), []).append(r)
    for members in cells.values():
        if len({m["seed"] for m in members}) < MIN_SWIRL_SEEDS:
            continue
        y = seed_divergence([m.get("test_results") or {} for m in members])
        if y is None:
            continue
        bases = [_base(m) for m in members]
        obs = dict(bases[0])
        # In hippo each seed is its own written spec, so tags can differ within a cell.
        for col in (*INGREDIENT_IDS, LOG_TOKENS):
            obs[col] = sum(b[col] for b in bases) / len(bases)
        out.append({**obs, "y": y})
    return out
