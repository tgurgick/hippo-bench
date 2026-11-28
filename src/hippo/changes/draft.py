"""Draft a change request with a model, for a person to edit (PLAN M5).

The CR's text is later shown to builders, so the drafter is treated like a spec input:
it sees ``Task.spec_inputs()`` and the hidden tests with the goal-implied tests cut out.
The draft lands in ``<task>/changes_draft/<cr_id>/``, outside ``changes/``, so it is
never picked up as a real CR until a person moves it there, adds a reference overlay and
runs ``hippo change validate``.
"""

from __future__ import annotations

import ast
import json
import re
from dataclasses import dataclass
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict

from hippo.changes.model import ChangeRequestMeta
from hippo.llm.base import LLMClient, Usage, cost_usd
from hippo.tasks import Fact, Task

DRAFT_PROMPT = (Path(__file__).parent / "draft.md").read_text().strip()
DRAFTS_DIR = "changes_draft"
MAX_OUTPUT_TOKENS = 8000
_TEST_FILE = re.compile(r"^test_[A-Za-z0-9_]+\.py$")
_CR_ID = re.compile(r"^[A-Za-z0-9_-]+$")


class DraftError(ValueError):
    pass


class _Draft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str
    facts: list[Fact]
    removed_test_ids: list[str] = []
    tests: dict[str, str] = {}


@dataclass(frozen=True)
class DraftResult:
    path: Path
    usage: Usage


def stated_tests_source(task: Task) -> str:
    """The hidden Python tests without the tests of goal-implied facts.

    Comments are lost on the way (the files are re-printed from their syntax trees), which
    also drops any comment that names a goal-implied fact.
    """
    implied = {t for f in task.facts if f.goal_implied for t in f.test_ids}

    def is_implied(node: ast.stmt, file: str) -> bool:
        # A test class with any goal-implied test in it is dropped whole.
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            return False
        own = f"{file}::{node.name}"
        return any(t == own or t.startswith(own + "::") for t in implied)

    parts: list[str] = []
    for path in sorted(task.tests_dir.rglob("*.py")):
        tree = ast.parse(path.read_text())
        tree.body = [node for node in tree.body if not is_implied(node, path.name)]
        parts.append(f'<test_file name="{path.name}">\n{ast.unparse(tree)}\n</test_file>')
    return "\n\n".join(parts)


def draft_prompt(task: Task) -> str:
    inputs = task.spec_inputs()
    facts = [f.model_dump(exclude={"evidence", "goal_implied"}) for f in inputs.facts]
    goals = [g.model_dump() for g in inputs.goals]
    return (
        f"<goals>\n{json.dumps(goals, indent=1)}\n</goals>\n\n"
        f"<facts>\n{json.dumps(facts, indent=1)}\n</facts>\n\n"
        f"<interface>\n{inputs.interface}\n</interface>\n\n"
        f"{stated_tests_source(task)}"
    )


def worst_case_usd(task: Task, provider: str, model: str) -> float:
    """Cost of the one drafting call at its output cap. Raises for an unpriced model."""
    prompt_tokens = (len(DRAFT_PROMPT) + len(draft_prompt(task))) // 3
    return cost_usd(provider, model, prompt_tokens, MAX_OUTPUT_TOKENS)


def _parse(text: str, task: Task) -> _Draft:
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise DraftError("the drafter's reply holds no JSON object")
    try:
        draft = _Draft.model_validate(json.loads(m.group(0)))
    except ValueError as e:
        raise DraftError(f"the drafter's reply is not a valid draft: {e}") from e
    # File names come from a model: plain test-file names only, and never an existing one.
    for name in draft.tests:
        if not _TEST_FILE.match(name) or (task.tests_dir / name).exists():
            raise DraftError(f"drafted test file name {name!r} is not a new 'test_*.py' name")
    if any(f.goal_implied for f in draft.facts):
        raise DraftError("a drafted fact is marked goal-implied; CR facts are stated in the CR")
    return draft


def draft_change_request(
    task: Task,
    cr_id: str,
    llm: LLMClient,
    provider: str,
    model: str,
    max_cost_usd: float,
) -> DraftResult:
    """Make the one drafting call and write the draft directory. Refuses to overwrite."""
    if not _CR_ID.match(cr_id):
        raise DraftError(f"CR id {cr_id!r} must be letters, digits, '-' or '_'")
    out = task.root / DRAFTS_DIR / cr_id
    if out.exists() or (task.root / "changes" / cr_id).exists():
        raise DraftError(f"{cr_id} already exists for {task.id}; pick another id or delete it")
    worst = worst_case_usd(task, provider, model)
    if worst > max_cost_usd:
        raise DraftError(f"worst-case cost ${worst:.2f} is over the ${max_cost_usd:.2f} budget")
    resp = llm.complete(
        model=model,
        system=DRAFT_PROMPT,
        messages=[{"role": "user", "content": draft_prompt(task)}],
        max_tokens=MAX_OUTPUT_TOKENS,
    )
    draft = _parse(resp.text, task)
    meta = ChangeRequestMeta(
        id=cr_id,
        text=draft.text,
        changed_fact_ids=[f.id for f in draft.facts],
        removed_test_ids=draft.removed_test_ids,
    )
    (out / "tests").mkdir(parents=True)
    (out / "reference_overlay").mkdir()
    (out / "cr.yaml").write_text(yaml.safe_dump(meta.model_dump(), sort_keys=False))
    (out / "facts.jsonl").write_text("".join(f.model_dump_json() + "\n" for f in draft.facts))
    for name, source in draft.tests.items():
        (out / "tests" / name).write_text(source)
    return DraftResult(out, resp.usage)
