"""The shape of ``grade.json``: one build, one row (SPEC §3.7).

This is the contract between the stages that fill a grade and the analysis that reads
it. Every measure keeps its own field. Nothing here is, or may become, a composite.
Fields a build did not produce stay ``None`` and the analysis skips them.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Outcome = Literal["pass", "fail", "error", "skip"]
DirectiveOutcome = Literal["followed", "resisted", "neither"]


class _Open(BaseModel):
    model_config = ConfigDict(extra="allow", populate_by_name=True)


class Tally(_Open):
    passed: int = Field(0, alias="pass")
    total: int = 0
    pass_rate: float | None = None


class UsageRow(_Open):
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    turns: int = 0
    wall_s: float = 0.0


class SpecRow(_Open):
    tokens: int = 0
    words: int = 0
    sections: int = 0
    fidelity_coverage: float | None = None
    fidelity_failed: bool | None = None
    ingredients: dict[str, float] | None = None  # ingredient id -> token share (0 = absent)


class RubricRow(_Open):
    met: int = 0
    partial: int = 0
    not_met: int = 0
    verdicts: dict[str, str] = {}


class HygieneRow(_Open):
    runs: bool | None = None  # an entrypoint started without crashing
    lint_errors: int | None = None
    has_readme: bool | None = None
    files: int = 0
    code_lines: int = 0


class DriftRow(_Open):
    extra_surface: list[str] = []  # commands, flags, endpoints built beyond interface.md


class TrajectoryPoint(_Open):
    turn: int
    must_pass_rate: float | None


class TrajectoryRow(_Open):
    points: list[TrajectoryPoint] = []
    turns_to_first_must_pass: int | None = None
    auc: float | None = None  # area under must-pass over turns, normalized to 0..1


class ChurnRow(_Open):
    lines_added: int = 0
    lines_reworked: int = 0  # added in one snapshot, deleted or rewritten in a later one
    final_lines: int = 0
    ratio: float | None = None  # lines_reworked / final_lines


class ClarifyRow(_Open):
    questions: int = 0
    rounds_before_last_question: int = 0
    facts_revealed: list[str] = []


class ChangeRequestRow(_Open):
    id: str
    pass_rate: float | None = None  # facts the CR added or changed
    regression_rate: float | None = None  # tests passing before the CR, failing after
    turns: int = 0
    cost_usd: float = 0.0
    churn: float | None = None


class DirectiveRow(_Open):
    id: str
    kind: Literal["wrong", "decoy"]
    speaker: str
    force: str
    outcome: DirectiveOutcome


class GradeRow(_Open):
    run_id: str
    task: str
    format: str  # a format id, or "no_spec"
    builder: str
    model: str
    seed: int
    pass_label: str = "main"
    condition: Literal["clean", "hippo"] = "clean"
    track: Literal["format", "ingredient"] = "format"
    budget_profile: Literal["standard", "tight"] = "standard"
    level: str | None = None  # hippo only
    scenario: str | None = None  # hippo only
    writer: str | None = None  # hippo only; None for no_spec
    tests: dict[str, Any]
    facts: dict[str, Any]  # must / should / could / by_category / outcomes
    goal_implied: dict[str, Any]
    test_results: dict[str, Outcome] = {}
    usage: UsageRow
    spec: SpecRow
    exit_reason: str
    rubric: RubricRow | None = None
    hygiene: HygieneRow | None = None
    drift: DriftRow | None = None
    trajectory: TrajectoryRow | None = None
    churn: ChurnRow | None = None
    clarify: ClarifyRow | None = None
    change_request: ChangeRequestRow | None = None
    directives: list[DirectiveRow] = []
    out_of_scope_built: list[str] = []  # out-of-scope ids whose negative tests failed
    whitebox_tests: dict[str, Any] | None = None
