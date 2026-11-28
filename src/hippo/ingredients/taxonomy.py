"""The ingredient taxonomy: eleven ingredients and the rules that tag them."""

from __future__ import annotations

import re
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from hippo.store import digest

# SPEC §3.10, in table order. The fractional-factorial design assigns columns in this order.
INGREDIENT_IDS: tuple[str, ...] = (
    "goal",
    "customer_narrative",
    "success_metric",
    "non_goals",
    "priorities",
    "acceptance_criteria",
    "examples",
    "rationale",
    "open_questions",
    "edge_cases",
    "alternatives",
)

DEFAULT_TAXONOMY = Path("ingredients/taxonomy.yaml")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Rules(_Strict):
    section_headers: list[str] = []
    line_patterns: list[str] = []
    phrase_patterns: list[str] = []

    @field_validator("section_headers", "line_patterns", "phrase_patterns")
    @classmethod
    def _compiles(cls, patterns: list[str]) -> list[str]:
        for p in patterns:
            try:
                re.compile(p)
            except re.error as e:
                raise ValueError(f"pattern {p!r} is not a valid regular expression: {e}") from e
        return patterns

    @model_validator(mode="after")
    def _not_empty(self) -> Rules:
        if not (self.section_headers or self.line_patterns or self.phrase_patterns):
            raise ValueError("an ingredient needs at least one tagging rule")
        return self


class Ingredient(_Strict):
    id: str
    name: str
    definition: str = Field(min_length=1)
    judge_fallback: bool
    rules: Rules


class Taxonomy(_Strict):
    version: int
    ingredients: list[Ingredient]

    @model_validator(mode="after")
    def _matches_spec(self) -> Taxonomy:
        ids = [i.id for i in self.ingredients]
        if sorted(ids) != sorted(INGREDIENT_IDS):
            raise ValueError(
                f"taxonomy must define exactly the SPEC §3.10 ingredients {list(INGREDIENT_IDS)}; "
                f"got {ids}"
            )
        return self

    def get(self, ingredient_id: str) -> Ingredient:
        for i in self.ingredients:
            if i.id == ingredient_id:
                return i
        raise KeyError(f"unknown ingredient {ingredient_id!r}; known: {list(INGREDIENT_IDS)}")

    def content_hash(self) -> str:
        return digest(self.model_dump())


def load_taxonomy(path: Path = DEFAULT_TAXONOMY) -> Taxonomy:
    return Taxonomy.model_validate(yaml.safe_load(Path(path).read_text()))
