"""The degrade stage: write a scenario, validate it, feed failures back, bounded (§3.9.4).

The result is stored content-addressed, then copied into the task's scenarios directory
for a person to review. Nothing here approves a scenario; see ``gate.py``.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from hippo.config import ModelRef
from hippo.degrade import degrader, judge
from hippo.degrade.ask import BudgetExceeded, ask
from hippo.degrade.recipes import RecipeLibrary, ScenarioRecipe, scenario_id
from hippo.degrade.scenario import content_hash
from hippo.degrade.validate import ValidationReport, load_validation, validate_scenario
from hippo.llm.base import LLMClient, Usage, cost_usd, get_client
from hippo.sandbox.base import Sandbox
from hippo.store import Store, digest, hash_dir
from hippo.tasks import Task

STAGE = "degrade"
SCENARIO = "scenario"
LLMFactory = Callable[[str], LLMClient]
SandboxFactory = Callable[[], Sandbox]


@dataclass(frozen=True)
class DegradeResult:
    key: str
    scenario_id: str
    # The stored scenario directory. Copy it out with ``install_scenario``.
    path: Path
    report: ValidationReport
    attempts: int
    cost_usd: float


def degrade_key(
    store: Store,
    task: Task,
    recipe: ScenarioRecipe,
    library: RecipeLibrary,
    degrader_ref: ModelRef,
    judge_ref: ModelRef,
    max_reruns: int,
    pair: Path | None,
) -> str:
    return store.key(
        STAGE,
        {
            "task": task.id,
            "spec_inputs": task.spec_inputs().content_hash(),
            "goal_implied_ids": sorted(f.id for f in task.facts if f.goal_implied),
            "reference": hash_dir(task.reference_dir),
            "recipe": recipe.model_dump(mode="json"),
            "library": digest(
                {
                    "ladder": {k: v.model_dump() for k, v in library.ladder.items()},
                    "stressors": {k: v.model_dump() for k, v in library.stressors.items()},
                    "dose": library.dose.model_dump(),
                }
            ),
            "prompts": [degrader.SYSTEM_HASH, judge.PROMPTS_HASH],
            "pair": content_hash(pair) if pair else None,
        },
        {
            "degrader": degrader_ref.model_dump(),
            "judge": judge_ref.model_dump(),
            "max_reruns": max_reruns,
        },
    )


def judge_estimate_usd(task: Task, levels: int, conflict_checks: int, judge_ref: ModelRef) -> float:
    """Worst-case judge spend for one validation pass: every reply at full length."""
    bundle = degrader.MAX_TOKENS + len(task.interface) // 4
    facts = sum(len(f.statement) for f in task.spec_inputs().facts) // 4
    tokens_in = levels * (bundle + judge.MAX_TOKENS["read"] + facts) + conflict_checks * bundle
    tokens_out = levels * (judge.MAX_TOKENS["read"] + judge.MAX_TOKENS["match"])
    tokens_out += conflict_checks * judge.MAX_TOKENS["conflict"]
    return cost_usd(judge_ref.provider, judge_ref.model, tokens_in, tokens_out)


def estimate_usd(
    task: Task,
    recipe: ScenarioRecipe,
    library: RecipeLibrary,
    degrader_ref: ModelRef,
    judge_ref: ModelRef,
    max_reruns: int,
) -> float:
    """Worst-case spend for one scenario: every attempt used, every reply at full length.

    Raises for a model with no price on file, by design.
    """
    prompt = degrader.degrader_prompt(task.spec_inputs(), recipe, library)
    first_in = (len(degrader.SYSTEM) + len(prompt)) // 4
    conflicts = len(recipe.directive_levels()) if recipe.directive_kind() == "wrong" else 0
    total = 0.0
    for attempt in range(1 + max_reruns):
        # Each retry resends the conversation so far: the earlier replies and feedback.
        d_in = first_in + attempt * (degrader.MAX_TOKENS + 2000)
        total += cost_usd(degrader_ref.provider, degrader_ref.model, d_in, degrader.MAX_TOKENS)
        total += judge_estimate_usd(task, len(recipe.levels), conflicts, judge_ref)
    return total


def run_degrade_stage(
    task: Task,
    recipe: ScenarioRecipe,
    library: RecipeLibrary,
    *,
    degrader_ref: ModelRef,
    judge_ref: ModelRef,
    store: Store,
    sandbox_factory: SandboxFactory,
    usage: Usage,
    max_cost_usd: float,
    max_reruns: int = 2,
    pair: Path | None = None,
    llm_factory: LLMFactory = get_client,
    echo: Callable[[str], None] = print,
) -> DegradeResult:
    """Degrade, validate, and re-run with the failures as feedback, at most ``max_reruns``
    times. Resumable: a finished run is reused and costs nothing.

    Spend is added to ``usage`` (the caller's running total) and checked against
    ``max_cost_usd`` before every call. The scenario is stored whether or not it ended
    up valid; only a valid one can be approved.
    """
    if degrader_ref.provider != "mock" and degrader_ref == judge_ref:
        raise ValueError("the judge must be a different model from the degrader it checks")
    key = degrade_key(store, task, recipe, library, degrader_ref, judge_ref, max_reruns, pair)
    sid = scenario_id(task.id, recipe)
    if store.exists(STAGE, key):
        d = store.get(STAGE, key)
        report = load_validation(d / SCENARIO)
        if report is None:
            raise FileNotFoundError(f"{d} holds no validated scenario; delete it and re-run")
        echo(f"scenario: reusing {STAGE}/{key[:16]}")
        attempts = json.loads((d / "usage.json").read_text())["attempts"]
        return DegradeResult(key, sid, d / SCENARIO, report, attempts, 0.0)

    inputs = task.spec_inputs()
    goal_implied_ids = [f.id for f in task.facts if f.goal_implied]
    llm, judge_llm = llm_factory(degrader_ref.provider), llm_factory(judge_ref.provider)
    spent_before = usage.cost_usd
    messages = [{"role": "user", "content": degrader.degrader_prompt(inputs, recipe, library)}]
    history: list[dict[str, object]] = []
    report: ValidationReport | None = None
    try:
        with store.writer(STAGE, key, {"task": task.id, "scenario_id": sid}) as d:
            for attempt in range(1, 2 + max_reruns):
                reply = ask(
                    llm,
                    degrader_ref.model,
                    degrader.SYSTEM,
                    messages,
                    usage,
                    max_cost_usd,
                    degrader.MAX_TOKENS,
                )
                shutil.rmtree(d / SCENARIO, ignore_errors=True)
                try:
                    degrader.write_scenario(
                        degrader.parse_draft(reply),
                        d / SCENARIO,
                        scenario_id=sid,
                        task_id=task.id,
                        inputs=inputs,
                        goal_implied_ids=goal_implied_ids,
                        recipe=recipe,
                        library=library,
                    )
                    sandbox = sandbox_factory()
                    try:
                        report = validate_scenario(
                            d / SCENARIO,
                            task,
                            llm=judge_llm,
                            judge_model=judge_ref.model,
                            sandbox=sandbox,
                            usage=usage,
                            max_cost_usd=max_cost_usd,
                            recipe=recipe,
                            library=library,
                            pair=pair,
                        )
                    finally:
                        sandbox.close()
                    problems = report.problems
                except degrader.DraftError as e:
                    report, problems = None, e.problems
                history.append({"attempt": attempt, "problems": problems})
                echo(f"scenario {sid}: attempt {attempt}, {len(problems)} problem(s)")
                if not problems:
                    break
                messages += [
                    {"role": "assistant", "content": reply},
                    {"role": "user", "content": degrader.feedback_prompt(problems)},
                ]
            if report is None:
                raise degrader.DraftError(
                    [f"no usable scenario after {len(history)} attempts"] + problems
                )
            spent = round(usage.cost_usd - spent_before, 6)
            (d / "attempts.json").write_text(json.dumps(history, indent=2))
            (d / "usage.json").write_text(json.dumps({"attempts": len(history), "cost_usd": spent}))
    except (BudgetExceeded, ValueError) as e:  # a bad draft or an unreadable judge reply
        spent = round(usage.cost_usd - spent_before, 6)
        store.log(STAGE, event="failed", task=task.id, scenario=sid, error=str(e), cost_usd=spent)
        raise
    store.log(
        STAGE,
        event="degraded",
        task=task.id,
        scenario=sid,
        key=key[:16],
        ok=report.ok,
        attempts=len(history),
        cost_usd=spent,
    )
    return DegradeResult(key, sid, store.get(STAGE, key) / SCENARIO, report, len(history), spent)


def install_scenario(result: DegradeResult, scenarios_dir: Path) -> Path:
    """Copy a stored scenario to ``<scenarios_dir>/<scenario_id>/`` for review.

    Refuses to replace a different scenario already there: it may hold a person's edits.
    """
    dest = Path(scenarios_dir) / result.scenario_id
    if dest.exists():
        if content_hash(dest) == content_hash(result.path):
            return dest
        raise FileExistsError(f"{dest} already holds a different scenario; delete it to replace it")
    shutil.copytree(result.path, dest)
    return dest
