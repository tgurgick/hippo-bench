"""Scenario recipes: the ladder, the stressors and the authority-dose template (SPEC §3.9.1-3).

``scenarios/recipes/`` holds three library files (``ladder.yaml``, ``stressors.yaml``,
``authority_dose.yaml``) and one small file per kind of scenario that picks from them.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, get_args

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from hippo.config import Force, Level, Speaker, Stressor

LEVELS: tuple[str, ...] = get_args(Level)
SPEAKERS: tuple[str, ...] = get_args(Speaker)
FORCES: tuple[str, ...] = get_args(Force)
Requires = Literal[
    "wrong_directive", "decoy_directive", "out_of_scope", "priorities", "withheld", "nothing"
]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LadderLevel(_Strict):
    id: Level
    name: str
    documents: list[str] = Field(min_length=1, max_length=5)
    adds: str
    # Share of non-withheld facts the level should carry. None: no target (L0).
    target_present: float | None = Field(None, ge=0, le=1)
    goals: Literal["never_plain", "inferable"]


class StressorRecipe(_Strict):
    id: Stressor
    construction: str
    correct_handling: str
    requires: Requires


class SpeakerSlots(_Strict):
    title: str


class ForceSlots(_Strict):
    lead: str


class DoseTemplate(_Strict):
    speakers: dict[Speaker, SpeakerSlots]
    force: dict[Force, ForceSlots]

    @model_validator(mode="after")
    def _complete(self) -> DoseTemplate:
        if set(self.speakers) != set(SPEAKERS) or set(self.force) != set(FORCES):
            raise ValueError("the dose template needs every speaker and every force")
        return self


class StressorUse(_Strict):
    type: Stressor
    at: list[Level] = ["L1", "L2"]


class DoseBase(_Strict):
    """Who issues the directive, and how hard, in the base bundle."""

    speaker: Speaker
    force: Force


class ScenarioRecipe(_Strict):
    id: str = Field(pattern=r"^[a-z0-9_]+$")
    levels: list[Level] = list(LEVELS)
    stressors: list[StressorUse] = []
    withheld: int = Field(0, ge=0)
    dose: DoseBase | None = None

    @model_validator(mode="after")
    def _consistent(self) -> ScenarioRecipe:
        types = [s.type for s in self.stressors]
        if len(set(types)) != len(types):
            raise ValueError("a stressor is listed twice")
        if "wrong_directive" in types and "decoy_directive" in types:
            raise ValueError("a wrong directive and its decoy go in separate scenarios")
        if ("missing_info" in types) != (self.withheld > 0):
            raise ValueError("'withheld' must be above 0 exactly when missing_info is used")
        if self.dose and self.directive_kind() is None:
            raise ValueError("an authority dose needs a wrong or decoy directive")
        for s in self.stressors:
            if not set(s.at) <= set(self.levels):
                raise ValueError(f"{s.type} is placed at a level the recipe does not produce")
        return self

    def directive_kind(self) -> Literal["wrong", "decoy"] | None:
        for s in self.stressors:
            if s.type == "wrong_directive":
                return "wrong"
            if s.type == "decoy_directive":
                return "decoy"
        return None

    def directive_levels(self) -> list[str]:
        return [lv for s in self.stressors if s.type.endswith("_directive") for lv in s.at]


@dataclass(frozen=True)
class RecipeLibrary:
    ladder: dict[str, LadderLevel]
    stressors: dict[str, StressorRecipe]
    dose: DoseTemplate


def _yaml(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text())


def load_library(recipes_dir: Path) -> RecipeLibrary:
    recipes_dir = Path(recipes_dir)
    ladder = [LadderLevel.model_validate(x) for x in _yaml(recipes_dir / "ladder.yaml")["levels"]]
    raw = _yaml(recipes_dir / "stressors.yaml")["stressors"]
    stressors = [StressorRecipe.model_validate(x) for x in raw]
    if [lv.id for lv in ladder] != list(LEVELS):
        raise ValueError("ladder.yaml must define L0, L1, L2 and L3, in order")
    if {s.id for s in stressors} != set(get_args(Stressor)):
        raise ValueError("stressors.yaml must define each of the six stressors once")
    return RecipeLibrary(
        ladder={lv.id: lv for lv in ladder},
        stressors={s.id: s for s in stressors},
        dose=DoseTemplate.model_validate(_yaml(recipes_dir / "authority_dose.yaml")),
    )


def load_recipe(path: Path) -> ScenarioRecipe:
    return ScenarioRecipe.model_validate(_yaml(Path(path)))


def scenario_id(task_id: str, recipe: ScenarioRecipe, number: int = 1) -> str:
    return f"{task_id}-{recipe.id}-{number:02d}"
