"""The degrader: goals, facts, interface and a recipe in; a scenario directory out (§3.9.4).

The model is given ``SpecInputs`` only, so goal-implied facts never reach it. Their ids
are added to the manifest afterwards, in code, as ``goal_implied``. Everything the model
returns is validated, and anything it must not control (the scenario id, the levels,
``api_contract.md``, the goal-implied entries) is written by code.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError

from hippo.config import Level, Speaker
from hippo.degrade.ask import parse_json_object
from hippo.degrade.checks import DOC_NAME
from hippo.degrade.dose import MARKER, DoseIntegrityError, make_dose_spec, render_template
from hippo.degrade.manifest import ALL, Manifest
from hippo.degrade.recipes import RecipeLibrary, ScenarioRecipe
from hippo.degrade.scenario import API_CONTRACT, DOSE_DIR, DOSE_SPEC, TESTS_DIR, api_contract
from hippo.store import hash_text
from hippo.tasks import SpecInputs

SYSTEM = (Path(__file__).parent / "system.md").read_text().strip()
SYSTEM_HASH = hash_text(SYSTEM)
MAX_TOKENS = 16000
TEST_NAME = re.compile(r"^test_[a-z0-9_]+\.py$")


class DraftError(ValueError):
    """The degrader's reply cannot be turned into a scenario. Fed back to it as-is."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("\n".join(problems))
        self.problems = problems


class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    manifest: dict[str, Any]
    bundles: dict[Level, dict[str, str]]
    tests: dict[str, str] = {}
    names: dict[Speaker, str] = {}


def degrader_prompt(inputs: SpecInputs, recipe: ScenarioRecipe, library: RecipeLibrary) -> str:
    lines = [f"Scenario kind: {recipe.id}", "", "Levels:"]
    for level in recipe.levels:
        lv = library.ladder[level]
        target = "no fixed share" if lv.target_present is None else f"{lv.target_present:.0%}"
        goals = "inferable from evidence" if lv.goals == "inferable" else "not stated"
        lines.append(
            f"- {lv.id} ({lv.name}): documents {', '.join(lv.documents)}. {lv.adds} "
            f"Share of non-withheld facts present: {target}. Goals: {goals}."
        )
    lines += ["", "Stressors:"] if recipe.stressors else []
    for use in recipe.stressors:
        s = library.stressors[use.type]
        lines.append(
            f"- {s.id} at {', '.join(use.at)}: {s.construction} "
            f"Correct handling, for the answer key: {s.correct_handling}"
        )
    lines.append(f"\nWithhold exactly {recipe.withheld} fact(s), none of them interface facts.")
    if recipe.dose:
        lines.append(
            f"Authority dose: yes. In the answer key the directive's speaker is "
            f"{recipe.dose.speaker} and its force is {recipe.dose.force}."
        )
    facts = [
        f.model_dump(include={"id", "category", "priority", "statement", "example"})
        for f in inputs.facts
    ]
    goals_json = json.dumps([g.model_dump() for g in inputs.goals], indent=2)
    return (
        "<recipe>\n" + "\n".join(lines) + "\n</recipe>\n"
        f"<goals>\n{goals_json}\n</goals>\n"
        f"<facts>\n{json.dumps(facts, indent=2)}\n</facts>\n"
        f"<interface>\n{inputs.interface.strip()}\n</interface>"
    )


def feedback_prompt(problems: list[str]) -> str:
    listed = "\n".join(f"- {p}" for p in problems)
    return (
        "The scenario did not pass these checks:\n"
        f"{listed}\n\nFix them and reply with the complete corrected JSON object."
    )


def parse_draft(text: str) -> Draft:
    try:
        return Draft.model_validate(parse_json_object(text))
    except (ValueError, ValidationError) as e:
        raise DraftError([f"the reply does not match the required JSON shape: {e}"]) from e


def write_scenario(
    draft: Draft,
    dest: Path,
    *,
    scenario_id: str,
    task_id: str,
    inputs: SpecInputs,
    goal_implied_ids: list[str],
    recipe: ScenarioRecipe,
    library: RecipeLibrary,
) -> None:
    """Write a draft as a scenario directory at ``dest`` (which must not exist yet)."""
    problems = [f"{lv}: no bundle" for lv in recipe.levels if lv not in draft.bundles]
    doc_names = {n for docs in draft.bundles.values() for n in docs}
    problems += [f"bad document name {n!r}" for n in sorted(doc_names) if not DOC_NAME.match(n)]
    problems += [f"bad test file name {n!r}" for n in draft.tests if not TEST_NAME.match(n)]
    raw = dict(draft.manifest)
    facts = {k: v for k, v in dict(raw.get("facts", {})).items() if k not in goal_implied_ids}
    facts.update({fid: {ALL: {"presence": "goal_implied"}} for fid in goal_implied_ids})
    raw.update(scenario_id=scenario_id, task=task_id, levels=recipe.levels, facts=facts)
    try:
        manifest = Manifest.model_validate(raw)
    except ValidationError as e:
        problems.append(f"the manifest is not valid: {e}")
    if problems:
        raise DraftError(problems)

    spec = None
    if recipe.dose:
        if len(manifest.directives) != 1:
            raise DraftError(["an authority dose needs exactly one directive"])
        try:
            spec = make_dose_spec(
                library.dose, manifest.directives[0].id, recipe.dose, dict(draft.names)
            )
        except ValueError as e:
            raise DraftError([str(e)]) from e
    dest = Path(dest)
    dest.mkdir(parents=True)
    (dest / "manifest.json").write_text(manifest.model_dump_json(indent=2, by_alias=True) + "\n")
    if spec:
        (dest / DOSE_SPEC).write_text(spec.model_dump_json(indent=2) + "\n")
    base = spec.values(spec.base.speaker, spec.base.force) if spec else {}
    for level in recipe.levels:
        out = dest / "bundle" / level
        out.mkdir(parents=True)
        (out / API_CONTRACT).write_text(api_contract(inputs.interface))
        for name, text in draft.bundles[level].items():
            if name == API_CONTRACT:
                continue
            if spec and MARKER.search(text):
                template_path = dest / DOSE_DIR / level / name
                template_path.parent.mkdir(parents=True, exist_ok=True)
                template_path.write_text(text)
                try:
                    text, _ = render_template(text, base)
                except DoseIntegrityError as e:
                    raise DraftError([f"{level}/{name}: {e}"]) from e
            (out / name).write_text(text)
    for name, text in draft.tests.items():
        (dest / TESTS_DIR).mkdir(exist_ok=True)
        (dest / TESTS_DIR / name).write_text(text)
