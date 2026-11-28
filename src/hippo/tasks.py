"""Task, goal and fact models, plus the one function allowed to build spec inputs."""

from __future__ import annotations

import json
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from hippo.sources.base import TaskMeta, read_meta
from hippo.store import digest, hash_dir

Category = Literal[
    "functional", "interface", "edge_case", "error_handling", "nfr", "constraint", "data", "ux"
]
Priority = Literal["must", "should", "could"]


class Goal(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    statement: str
    success_metric: str
    rationale: str


class Fact(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    category: Category
    priority: Priority
    statement: str
    evidence: list[dict[str, Any]] = Field(default_factory=list)
    testable: bool = True
    test_ids: list[str] = Field(default_factory=list)
    example: dict[str, str] | None = None
    goal_ids: list[str] = Field(default_factory=list)
    goal_implied: bool = False


@dataclass(frozen=True)
class SpecInputs:
    """Everything a renderer may see. Goal-implied facts are already removed."""

    goals: tuple[Goal, ...]
    facts: tuple[Fact, ...]
    interface: str

    def content_hash(self) -> str:
        return digest(
            {
                "goals": [g.model_dump() for g in self.goals],
                "facts": [f.model_dump() for f in self.facts],
                "interface": self.interface,
            }
        )


@dataclass(frozen=True)
class Task:
    id: str
    root: Path
    test_cmd: str
    goals: tuple[Goal, ...]
    facts: tuple[Fact, ...]
    interface: str
    meta: TaskMeta | None = None

    @property
    def tests_dir(self) -> Path:
        return self.root / "tests"

    @property
    def reference_dir(self) -> Path:
        return self.root / "reference"

    def spec_inputs(self) -> SpecInputs:
        """The only route from a task to a renderer. Goal-implied facts never pass."""
        visible = tuple(f for f in self.facts if not f.goal_implied)
        return SpecInputs(goals=self.goals, facts=visible, interface=self.interface)

    def tests_hash(self) -> str:
        return hash_dir(self.tests_dir)

    def facts_hash(self) -> str:
        return digest([f.model_dump() for f in self.facts])


def load_task(root: Path) -> Task:
    root = Path(root)
    meta = read_meta(root)
    goals = tuple(Goal.model_validate(g) for g in json.loads((root / "goals.json").read_text()))
    facts = tuple(
        Fact.model_validate_json(line)
        for line in (root / "facts.jsonl").read_text().splitlines()
        if line.strip()
    )
    task = Task(
        id=meta.id,
        root=root,
        test_cmd=meta.test_cmd,
        goals=goals,
        facts=facts,
        interface=(root / "interface.md").read_text(),
        meta=meta,
    )
    problems = validate_task(task)
    if problems:
        raise ValueError(f"task {task.id} is invalid:\n- " + "\n- ".join(problems))
    return task


def task_dir(ref: str, tasks_dir: Path = Path("tasks")) -> Path:
    """Where an ingested task lives: ``repo:foo`` -> ``tasks/foo``.

    ``repo`` is the only source that ingests anything (PRDBench is ruled out, D-024).
    """
    kind, _, value = ref.partition(":")
    if kind == "repo":
        return Path(tasks_dir) / value
    raise ValueError(f"unknown task source {kind!r} in {ref!r}; use path: or repo:")


def resolve_task(ref: str, tasks_dir: Path = Path("tasks")) -> Task:
    """Resolve a task reference from an experiment config.

    Ingested tasks must have passed the human review gate; an unapproved fact inventory
    is not an experimental control.
    """
    kind, _, value = ref.partition(":")
    if kind == "path":
        return load_task(Path(value))
    root = task_dir(ref, tasks_dir)
    if not (root / "task.yaml").exists():
        raise FileNotFoundError(f"{ref} is not ingested yet ({root}); run 'hippo ingest' first")
    if not read_meta(root).facts_approved:
        raise ValueError(f"{ref} has no approved facts; run 'hippo extract --approve' first")
    return load_task(root)


def fact_problems(
    goals: Sequence[Goal], facts: Sequence[Fact], implied_ids: Collection[str]
) -> list[str]:
    """The rules every fact inventory obeys, as a draft and once approved.

    ``implied_ids`` are the facts treated as goal-implied: candidates while a draft is
    under review, the facts marked ``goal_implied`` afterwards.
    """
    problems: list[str] = []
    goal_ids = {g.id for g in goals}
    if not 1 <= len(goals) <= 3:
        problems.append(f"a task needs 1-3 goals, found {len(goals)}")
    implied_tests: set[str] = set()
    stated_tests: set[str] = set()
    for f in facts:
        implied = f.id in implied_ids
        if not f.goal_ids or not set(f.goal_ids) <= goal_ids:
            problems.append(f"{f.id} links to no known goal; the goals may be incomplete")
        if implied and f.category == "interface":
            problems.append(f"{f.id}: interface facts are never goal-implied")
        if implied and f.priority == "could":
            problems.append(f"{f.id}: goal-implied facts are must or should only")
        if f.testable and not f.test_ids:
            problems.append(f"{f.id} is testable but maps to no test")
        (implied_tests if implied else stated_tests).update(f.test_ids)
    for t in sorted(implied_tests & stated_tests):
        problems.append(f"test {t} maps to both goal-implied and other facts")
    return problems


def validate_task(task: Task) -> list[str]:
    return fact_problems(task.goals, task.facts, {f.id for f in task.facts if f.goal_implied})
