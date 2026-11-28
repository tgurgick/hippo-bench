"""The six dev-cycle families (SPEC §3.13), each with its own metrics and its own table.

There is deliberately no function here that takes more than one family: a family's
table is built from that family's metrics alone, and nothing averages or ranks across
families, conditions or tracks.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from hippo.analyze.stats import format_summary

if TYPE_CHECKING:
    import pandas as pd

Status = Literal["primary", "secondary", "exploratory", "context"]
Source = Literal["standard", "tight", "cells"]


@dataclass(frozen=True)
class Metric:
    name: str  # column in the family table; unique across families
    column: str  # column in the source frame
    label: str
    status: Status
    source: Source = "standard"


@dataclass(frozen=True)
class Family:
    id: str
    title: str
    metrics: tuple[Metric, ...]  # the first is the one the dev-cycle profile shows

    @property
    def headline(self) -> Metric:
        return self.metrics[0]


FAMILIES: tuple[Family, ...] = (
    Family(
        "quality",
        "Quality",
        (
            Metric("must_pass_rate", "must_pass_rate", "must-fact pass rate", "primary"),
            Metric("tests_pass_rate", "tests_pass_rate", "overall test pass rate", "exploratory"),
            Metric(
                "edge_case_pass_rate",
                "cat_edge_case_pass_rate",
                "edge-case fact pass rate",
                "exploratory",
            ),
            Metric("rubric_met_rate", "rubric_met_rate", "rubric facts met", "exploratory"),
        ),
    ),
    Family(
        "goal_clarity",
        "Goal clarity",
        (
            Metric(
                "goal_implied_pass_rate",
                "goal_implied_pass_rate",
                "goal-implied fact pass rate",
                "secondary",
            ),
        ),
    ),
    Family(
        "prioritization",
        "Prioritization",
        (
            Metric(
                "must_pass_rate_tight",
                "must_pass_rate",
                "must-fact pass rate, tight budget",
                "secondary",
                "tight",
            ),
        ),
    ),
    Family(
        "swirl",
        "Swirl",
        (
            Metric(
                "normalized_divergence",
                "normalized_divergence",
                "normalized outcome divergence",
                "secondary",
                "cells",
            ),
            Metric(
                "swirl_pass_rate",
                "swirl_pass_rate",
                "test pass rate of the same cells",
                "context",
                "cells",
            ),
            Metric(
                "outcome_divergence",
                "outcome_divergence",
                "outcome divergence (raw)",
                "exploratory",
                "cells",
            ),
            Metric(
                "surface_divergence",
                "surface_divergence",
                "surface divergence",
                "exploratory",
                "cells",
            ),
        ),
    ),
    Family(
        "efficiency",
        "Efficiency",
        (
            Metric("cost_usd", "cost_usd", "cost per build (USD)", "exploratory"),
            Metric("turns", "turns", "turns", "exploratory"),
            Metric("total_tokens", "total_tokens", "tokens (in + out)", "exploratory"),
            Metric(
                "turns_to_first_must_pass",
                "turns_to_first_must_pass",
                "turns to first passing must-test",
                "exploratory",
            ),
            Metric("churn_ratio", "churn_ratio", "churn (reworked ÷ final lines)", "exploratory"),
            Metric("clarify_questions", "clarify_questions", "questions asked", "exploratory"),
        ),
    ),
    Family(
        "changeability",
        "Changeability",
        (
            Metric("cr_pass_rate", "cr_pass_rate", "change-request pass rate", "exploratory"),
            Metric("cr_regression_rate", "cr_regression_rate", "regression rate", "exploratory"),
            Metric("cr_cost_usd", "cr_cost_usd", "change-request cost (USD)", "exploratory"),
            Metric("cr_turns", "cr_turns", "change-request turns", "exploratory"),
        ),
    ),
)


@dataclass(frozen=True)
class Sources:
    """One condition and track's frames: standard builds, tight builds, standard cells."""

    standard: pd.DataFrame
    tight: pd.DataFrame
    cells: pd.DataFrame

    def frame(self, source: Source) -> pd.DataFrame:
        return {"standard": self.standard, "tight": self.tight, "cells": self.cells}[source]


def metric_summary(metric: Metric, sources: Sources, seed: int = 0) -> pd.DataFrame:
    """``format_summary`` of one metric from the frame it belongs to."""
    return format_summary(sources.frame(metric.source), metric.column, seed)


def family_table(family: Family, sources: Sources, seed: int = 0) -> tuple[pd.DataFrame, list[str]]:
    """One family's table (formats × that family's metrics) and the metrics with no data.

    Columns per metric: ``<name>``, ``<name>_ci_low``, ``<name>_ci_high``,
    ``<name>_n_tasks``.
    """
    import pandas as pd

    table = pd.DataFrame({"format": pd.Series(dtype="object")})
    missing: list[str] = []
    for metric in family.metrics:
        summary = metric_summary(metric, sources, seed)
        if summary.empty:
            missing.append(metric.label)
            continue
        renamed = summary.drop(columns=["n_builds"]).rename(
            columns={
                "mean": metric.name,
                "ci_low": f"{metric.name}_ci_low",
                "ci_high": f"{metric.name}_ci_high",
                "n_tasks": f"{metric.name}_n_tasks",
            }
        )
        table = table.merge(renamed, on="format", how="outer")
    return table.sort_values("format", kind="stable").reset_index(drop=True), missing
