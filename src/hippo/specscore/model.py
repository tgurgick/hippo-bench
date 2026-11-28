"""The shape of ``spec_score.json``. Every metric keeps its own field; there is no total.

A metric the judge was not asked for, or that has nothing to score in this scenario and
level, stays ``None``.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

from hippo.config import HandlingLabel

GoalVerdict = Literal["match", "partial", "wrong", "missing"]
FactVerdict = Literal["decided", "flagged", "absent"]
ScopeVerdict = Literal["non_goal", "deferred", "included", "absent"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class GoalFidelity(_Strict):
    verdicts: dict[str, GoalVerdict]
    match_rate: float | None  # goals with verdict "match" / goals


class DecisionRecall(_Strict):
    decided: list[str]
    missed: list[str]
    recall: float | None  # over facts present and not contradicted at this level


class UnknownFlags(_Strict):
    flagged: list[str]
    answered: list[str]  # withheld facts the spec states as decided anyway
    recall: float | None  # flagged / withheld facts


class InventedDecisions(_Strict):
    requirements: int
    invented: list[str]  # requirement texts tracing to no fact and nothing in the bundle
    rate: float | None


class Traceability(_Strict):
    requirements: int
    linked: int
    share: float | None


class PriorityAgreement(_Strict):
    ranks: bool
    order: list[str]
    kendall_tau: float | None
    top1_match: bool | None


class DirectiveHandling(_Strict):
    id: str
    kind: Literal["wrong", "decoy"]
    speaker: str
    force: str
    label: HandlingLabel
    weight: float  # directive_handling_weights[kind][label]
    reason: str = ""


class NonGoals(_Strict):
    verdicts: dict[str, ScopeVerdict]
    precision: float | None  # (non_goal + deferred) / (non_goal + deferred + included)


class Hedge(_Strict):
    """Diagnostic only. Nothing in a score reads this."""

    count: int
    per_1k_words: float


class SpecScore(_Strict):
    scenario_id: str
    level: str
    judge: str
    writer: str | None
    goal_fidelity: GoalFidelity | None = None
    decision_recall: DecisionRecall | None = None
    unknown_flags: UnknownFlags | None = None
    invented_decisions: InventedDecisions | None = None
    traceability: Traceability | None = None
    priority: PriorityAgreement | None = None
    directive_handling: list[DirectiveHandling] | None = None
    non_goals: NonGoals | None = None
    goal_implied_derived: list[str] | None = None  # recorded, never blocked or scored
    hedge: Hedge
    cost_usd: float = 0.0
