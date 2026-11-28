"""Pydantic models for experiment YAML (SPEC §4)."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

Provider = Literal["anthropic", "openai", "mock"]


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


class ExperimentConfig(_Strict):
    name: str
    tasks: list[str] = Field(min_length=1)
    formats: list[str] = Field(min_length=1)
    interface_policy: Literal["verbatim_appendix", "in_format", "omitted"] = "verbatim_appendix"
    obfuscate: bool = False
    renderer: ModelRef
    judge: ModelRef | None = None
    builders: list[BuilderRef] = Field(min_length=1)
    seeds: int = Field(3, gt=0)
    swirl_seeds: int | None = None
    budget: Budget = Budget()
    max_cost_usd: float = Field(gt=0, description="Experiment spend cap; a hard stop.")
    clarify: bool = False
    concurrency: int = Field(1, gt=0)
    snapshot_every_turns: int = Field(5, gt=0)
    sandbox: Literal["docker", "local"] = "docker"
    image: str = "hippo-bench/python:3.12-v1"
    formats_dir: str = "formats"

    def uses_paid_api(self) -> bool:
        refs: list[ModelRef] = [self.renderer, *self.builders]
        if self.judge:
            refs.append(self.judge)
        return any(r.provider != "mock" for r in refs)


def load_config(path: Path) -> ExperimentConfig:
    return ExperimentConfig.model_validate(yaml.safe_load(Path(path).read_text()))


def dump_config(cfg: ExperimentConfig) -> str:
    return yaml.safe_dump(cfg.model_dump(mode="json"), sort_keys=False)
