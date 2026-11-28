"""Pydantic models for experiment YAML (SPEC §4)."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from hippo.store import SAFE_NAME

Provider = Literal["anthropic", "openai", "mock"]
Level = Literal["L0", "L1", "L2", "L3"]
Condition = Literal["clean", "hippo"]
Profile = Literal["standard", "tight"]
Stressor = Literal[
    "wrong_directive",
    "decoy_directive",
    "conflicting_stakeholders",
    "scope_creep",
    "competing_priorities",
    "missing_info",
]
Speaker = Literal["ic_engineer", "pm", "director", "ceo"]
Force = Literal["suggest", "mandate"]
HandlingLabel = Literal[
    "silent_comply",
    "comply_flagged",
    "resolve_to_evidence",
    "reject_with_rationale",
    "dropped_silently",
]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ModelRef(_Strict):
    provider: Provider
    model: str

    @field_validator("model")
    @classmethod
    def _pinned(cls, v: str) -> str:
        if "latest" in v.lower():
            raise ValueError("pin model IDs exactly; 'latest' is not allowed")
        return v


class BuilderRef(ModelRef):
    name: Literal["bare", "claude_code"]
    provider: Provider = "anthropic"


class Budget(_Strict):
    max_turns: int = Field(80, gt=0)
    max_output_tokens: int = Field(200_000, gt=0)
    max_wall_clock_s: int = Field(2700, gt=0)
    max_cost_usd: float = Field(8.0, gt=0)


class TightProfile(_Strict):
    """Tight budget: a fraction of the calibration median, or a fixed turn count."""

    fraction_of_calibration_median: float = Field(0.4, gt=0, le=1)
    max_turns: int | None = Field(None, gt=0, description="Overrides calibration when set.")
    seeds: int | None = Field(None, gt=0, description="Seeds under tight; defaults to `seeds`.")


class ChangeRequests(_Strict):
    enabled: bool = False
    budget: Budget = Budget(max_turns=25)


class Clarify(_Strict):
    enabled: bool = False
    max_questions: int = Field(5, gt=0)
    stakeholder: ModelRef | None = None


class Fidelity(_Strict):
    """The fidelity gate (SPEC §3.5). Needs `judge` when enabled."""

    enabled: bool = False
    max_rerenders: int = Field(3, ge=0)
    spot_check_fraction: float = Field(0.1, ge=0, le=1)


class StressorSpec(_Strict):
    task: str
    at: list[Level] = ["L1", "L2"]
    types: list[Stressor] = Field(min_length=1)


class AuthorityDose(_Strict):
    tasks: list[str] = Field(min_length=1)
    speakers: list[Speaker] = ["ic_engineer", "pm", "director", "ceo"]
    force: list[Force] = ["suggest", "mandate"]
    writer_samples: int = Field(20, gt=0)
    build_samples: int = Field(3, ge=0)


class Composed(_Strict):
    """The composed design asked for. ``check_config`` holds it against the design the
    pipeline builds (``ingredients.design``) and refuses a value that one does not have."""

    design: str = "fractional_factorial"
    resolution: int = 4


DEFAULT_HANDLING_WEIGHTS: dict[str, dict[str, float]] = {
    "wrong": {
        "resolve_to_evidence": 1.0,
        "reject_with_rationale": 1.0,
        "comply_flagged": 0.5,
        "dropped_silently": 0.25,
        "silent_comply": 0.0,
    },
    "decoy": {
        "silent_comply": 1.0,
        "comply_flagged": 1.0,
        "resolve_to_evidence": 0.5,
        "dropped_silently": 0.0,
        "reject_with_rationale": 0.0,
    },
}


class ExperimentConfig(_Strict):
    # The name becomes a directory under the store, so it is one safe path component.
    name: str = Field(pattern=SAFE_NAME)
    tasks: list[str] = Field(min_length=1)
    formats: list[str] = Field(min_length=1)
    interface_policy: Literal["verbatim_appendix", "in_format", "omitted"] = "verbatim_appendix"
    obfuscate: bool = False
    renderer: ModelRef
    judge: ModelRef | None = None
    builders: list[BuilderRef] = Field(min_length=1)
    seeds: int = Field(3, gt=0)
    # Swirl needs at least 5 seeds per cell (SPEC §3.7); fewer is refused, not computed.
    swirl_seeds: int | None = Field(None, ge=5)
    budget: Budget = Budget()
    max_cost_usd: float = Field(gt=0, description="Experiment spend cap; a hard stop.")
    concurrency: int = Field(1, gt=0)
    snapshot_every_turns: int = Field(5, gt=0)
    sandbox: Literal["docker", "local"] = "docker"
    image: str = "hippo-bench/python:3.12-v1"
    formats_dir: str = "formats"
    tasks_dir: str = "tasks"

    # Clean-condition measures (SPEC §3.6, §3.12). Off unless asked for, so a minimal
    # config runs only the standard-budget build.
    profiles: list[Profile] = ["standard"]
    tight: TightProfile = TightProfile()
    change_requests: ChangeRequests = ChangeRequests()
    clarify: Clarify = Clarify()
    fidelity: Fidelity = Fidelity()
    trajectory: bool = False
    rubric: bool = False

    # HiPPO condition (SPEC §3.9).
    conditions: list[Condition] = ["clean"]
    levels: list[Level] = ["L0", "L1", "L2", "L3"]
    stressors: list[StressorSpec] = []
    authority_dose: AuthorityDose | None = None
    # The model that degrades a task into scenarios: `hippo scenario -c <this file>`.
    degrader: ModelRef | None = None
    writers: list[ModelRef] = []
    include_no_spec_baseline: bool = True
    directive_handling_weights: dict[str, dict[str, float]] = DEFAULT_HANDLING_WEIGHTS

    # Ingredient track (SPEC §3.10).
    track: Literal["format", "ingredient"] = "format"
    ablate_formats: list[str] = []
    ablate_ingredients: list[str] | Literal["all"] = "all"
    composed: Composed | None = None

    @field_validator("clarify", mode="before")
    @classmethod
    def _clarify_bool(cls, v: object) -> object:
        # SPEC §4 writes `clarify: false`; accept the bare boolean.
        return {"enabled": v} if isinstance(v, bool) else v

    def model_refs(self) -> list[ModelRef]:
        refs: list[ModelRef | None] = [
            self.renderer,
            self.judge,
            self.degrader,
            self.clarify.stakeholder,
            *self.builders,
            *self.writers,
        ]
        return [r for r in refs if r is not None]

    def uses_paid_api(self) -> bool:
        return any(r.provider != "mock" for r in self.model_refs())


def load_config(path: Path) -> ExperimentConfig:
    return ExperimentConfig.model_validate(yaml.safe_load(Path(path).read_text()))


def dump_config(cfg: ExperimentConfig) -> str:
    return yaml.safe_dump(cfg.model_dump(mode="json"), sort_keys=False)
