"""Config for the extract stage (its own small YAML, separate from experiments)."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from hippo.config import Budget, ModelRef
from hippo.llm.base import price_for


class ExtractConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    extractor: ModelRef
    # Optional first reviewer for goal-implied candidates and the interface check. It
    # should come from a different model family than the extractor. A human is always
    # the other reviewer.
    judge: ModelRef | None = None
    budget: Budget = Budget(max_turns=60, max_cost_usd=5.0)
    max_cost_usd: float = Field(gt=0, description="Spend cap per task: agent plus judge.")

    @model_validator(mode="after")
    def _independent_judge(self) -> ExtractConfig:
        j = self.judge
        if j and j.provider != "mock" and j.provider == self.extractor.provider:
            raise ValueError("the judge must come from a different provider than the extractor")
        if self.budget.max_cost_usd > self.max_cost_usd:
            raise ValueError("budget.max_cost_usd cannot exceed max_cost_usd")
        return self

    def worst_case_usd(self) -> float:
        """Raises for a model with no price on file, by design."""
        refs = [self.extractor, *([self.judge] if self.judge else [])]
        paid = any(price_for(r.provider, r.model) != (0.0, 0.0) for r in refs)
        return self.max_cost_usd if paid else 0.0


def load_extract_config(path: Path) -> ExtractConfig:
    return ExtractConfig.model_validate(yaml.safe_load(Path(path).read_text()))
