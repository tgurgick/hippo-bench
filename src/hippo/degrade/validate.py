"""Scenario validation (SPEC §3.9.4): every check, in the order cheapest first.

File checks run first and cost nothing. Only a scenario that passes them goes on to the
sandbox (directive tests against the reference) and the paid judge.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel

from hippo.degrade.checks import check_pairing, check_recipe, check_structure
from hippo.degrade.directive_tests import check_directive_tests
from hippo.degrade.judge import LevelRecovery, judge_scenario
from hippo.degrade.manifest import load_manifest
from hippo.degrade.recipes import RecipeLibrary, ScenarioRecipe
from hippo.degrade.scenario import VALIDATION, content_hash
from hippo.llm.base import LLMClient, Usage
from hippo.sandbox.base import Sandbox
from hippo.tasks import Task


class ValidationReport(BaseModel):
    scenario_id: str
    content_hash: str
    ok: bool
    problems: list[str]
    recoverability: dict[str, LevelRecovery] = {}
    judge: str
    # False when file checks failed and the sandbox and judge were therefore not run.
    judged: bool


def find_pair(scenarios_dir: Path, scenario_id: str) -> Path | None:
    """The matched scenario for a wrong or decoy directive: same id, other kind."""
    for a, b in (("wrong_directive", "decoy_directive"), ("decoy_directive", "wrong_directive")):
        other = Path(scenarios_dir) / scenario_id.replace(a, b)
        if a in scenario_id and (other / "manifest.json").is_file():
            return other
    return None


def file_checks(
    scenario_dir: Path,
    task: Task,
    *,
    recipe: ScenarioRecipe | None = None,
    library: RecipeLibrary | None = None,
    pair: Path | None = None,
) -> list[str]:
    """The checks that need neither a model nor a sandbox.

    ``pair`` is the matched wrong or decoy scenario, when there is one to compare with.
    """
    problems = check_structure(scenario_dir, task)
    if not problems and recipe and library:
        problems += check_recipe(scenario_dir, task, recipe, library)
    if not problems and pair:
        kinds = [d.kind for d in load_manifest(scenario_dir).directives]
        wrong, decoy = (scenario_dir, pair) if kinds == ["wrong"] else (pair, scenario_dir)
        problems += check_pairing(wrong, decoy)
    return problems


def validate_scenario(
    scenario_dir: Path,
    task: Task,
    *,
    llm: LLMClient,
    judge_model: str,
    sandbox: Sandbox,
    usage: Usage,
    max_cost_usd: float,
    recipe: ScenarioRecipe | None = None,
    library: RecipeLibrary | None = None,
    pair: Path | None = None,
) -> ValidationReport:
    """Run every check and write ``validation.json`` into the scenario directory.

    ``sandbox`` must be fresh. Judge spend is added to ``usage``; ``BudgetExceeded`` is
    raised when ``max_cost_usd`` is reached.
    """
    scenario_dir = Path(scenario_dir)
    problems = file_checks(scenario_dir, task, recipe=recipe, library=library, pair=pair)
    recovery: dict[str, LevelRecovery] = {}
    judged = not problems
    if judged:
        problems += check_directive_tests(scenario_dir, task, sandbox)
        judge_problems, recovery = judge_scenario(
            scenario_dir, task, llm, judge_model, usage, max_cost_usd
        )
        problems += judge_problems
    report = ValidationReport(
        scenario_id=load_manifest(scenario_dir).scenario_id,
        content_hash=content_hash(scenario_dir),
        ok=not problems,
        problems=problems,
        recoverability=recovery,
        judge=judge_model,
        judged=judged,
    )
    (scenario_dir / VALIDATION).write_text(report.model_dump_json(indent=2) + "\n")
    return report


def load_validation(scenario_dir: Path) -> ValidationReport | None:
    path = Path(scenario_dir) / VALIDATION
    return ValidationReport.model_validate_json(path.read_text()) if path.is_file() else None
