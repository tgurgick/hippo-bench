"""The stockroom and pollbox pilot tasks: valid, mapped, solvable, and with headroom.

Every grading run goes through ``LocalSandbox``. The eight runs (two tasks, each with the
reference, the partial build, and the change request twice) are graded once, in
parallel, and shared by the tests below.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import pytest
from conftest import REPO

from hippo.changes.model import ChangeRequest, list_change_requests
from hippo.grade.grader import Outcome, fact_scores, grade_workspace, run_hidden_tests
from hippo.sandbox.base import Sandbox
from hippo.sandbox.local import LocalSandbox
from hippo.sources.testscan import collect_tests, whitebox_files
from hippo.tasks import Task, load_task, validate_task

PILOT = REPO / "pilot_tasks"
TASKS = ("stockroom", "pollbox")
pytestmark = pytest.mark.parametrize("name", TASKS)


@dataclass(frozen=True)
class Graded:
    task: Task
    cr: ChangeRequest
    reference: dict[str, Outcome]
    partial: dict[str, Outcome]
    # The reference with the change request's overlay, on the original and the CR tests.
    changed_original: dict[str, Outcome]
    changed_cr: dict[str, Outcome]


def _sandboxed(run: Callable[[Sandbox], dict[str, Outcome]]) -> dict[str, Outcome]:
    sandbox = LocalSandbox()
    try:
        return run(sandbox)
    finally:
        sandbox.close()


def _with_overlay(task: Task, cr: ChangeRequest, dest: Path) -> Path:
    ignore = shutil.ignore_patterns("__pycache__")
    shutil.copytree(task.reference_dir, dest, dirs_exist_ok=True, ignore=ignore)
    shutil.copytree(cr.overlay_dir, dest, dirs_exist_ok=True, ignore=ignore)
    return dest


@pytest.fixture(scope="module")
def graded_all(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Graded]:
    pending = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        for task_name in TASKS:
            task = load_task(PILOT / task_name)
            (cr,) = list_change_requests(task.root)
            changed = _with_overlay(task, cr, tmp_path_factory.mktemp(f"{task_name}-cr1"))

            def grade(workspace: Path, task: Task = task) -> dict[str, Outcome]:
                return _sandboxed(lambda sandbox: grade_workspace(task, workspace, sandbox))

            def grade_cr(
                workspace: Path = changed, task: Task = task, cr: ChangeRequest = cr
            ) -> dict[str, Outcome]:
                return _sandboxed(
                    lambda sandbox: run_hidden_tests(
                        task.test_cmd, cr.tests_dir, workspace, sandbox
                    )
                )

            pending[task_name] = (
                task,
                cr,
                pool.submit(grade, task.reference_dir),
                pool.submit(grade, task.root / "mock_builds" / "partial"),
                pool.submit(grade, changed),
                pool.submit(grade_cr),
            )
        return {
            task_name: Graded(task, cr, *(future.result() for future in futures))
            for task_name, (task, cr, *futures) in pending.items()
        }


@pytest.fixture
def graded(graded_all: dict[str, Graded], name: str) -> Graded:
    return graded_all[name]


@pytest.fixture
def task(name: str) -> Task:
    return load_task(PILOT / name)


def test_task_loads_with_no_validation_problems(task: Task) -> None:
    assert validate_task(task) == []
    assert task.meta is not None and task.meta.facts_approved
    assert 2 <= len(task.goals) <= 3
    assert 18 <= len(task.facts) <= 24
    assert {f.priority for f in task.facts} >= {"must", "should"}
    assert len({f.category for f in task.facts}) >= 5


def test_goal_implied_share_is_ten_to_twenty_percent(task: Task) -> None:
    testable = [f for f in task.facts if f.testable]
    implied = [f for f in testable if f.goal_implied]
    assert 3 <= len(implied) <= 4
    assert 0.10 <= len(implied) / len(testable) <= 0.20
    assert all(f.category != "interface" and f.priority != "could" for f in implied)
    # Nothing a renderer can see carries a goal-implied fact.
    assert not {f.id for f in implied} & {f.id for f in task.spec_inputs().facts}


def test_every_mapped_test_exists_and_tests_are_mapped(task: Task) -> None:
    defined = set(collect_tests(task.tests_dir))
    mapped = {t for f in task.facts for t in f.test_ids}
    assert 25 <= len(defined) <= 35
    assert mapped <= defined
    assert len(mapped) / len(defined) >= 0.95
    assert whitebox_files(task.tests_dir, task.reference_dir) == []


def test_reference_passes_every_hidden_test(graded: Graded) -> None:
    assert graded.reference
    assert set(graded.reference.values()) == {"pass"}


def test_partial_build_shows_headroom(graded: Graded) -> None:
    scores = fact_scores(graded.task, graded.partial)
    must = scores["facts"]["must"]
    assert must["pass"] >= 1
    assert 0.40 <= must["pass_rate"] <= 0.90
    assert scores["facts"]["should"]["pass_rate"] < 1.0
    assert scores["goal_implied"]["total"] >= 3
    assert scores["goal_implied"]["pass"] == 0


def test_change_request_applies_to_the_reference(graded: Graded) -> None:
    task, cr = graded.task, graded.cr
    assert cr.text.strip()
    assert graded.changed_cr and set(graded.changed_cr.values()) == {"pass"}
    cr_tests = set(collect_tests(cr.tests_dir))
    assert {t for f in cr.facts for t in f.test_ids} == cr_tests == set(graded.changed_cr)

    # A changed fact is restated in the CR; every other CR fact is new to the task.
    known = {f.id for f in task.facts}
    restated = {f.id for f in cr.facts} & known
    assert restated == set(cr.meta.changed_fact_ids)
    assert not any(f.goal_implied for f in cr.facts)

    # Original tests survive unless the CR removes them, and each removal is necessary.
    removed = set(cr.meta.removed_test_ids)
    assert removed <= set(graded.reference)
    assert removed
    for test_id, outcome in graded.changed_original.items():
        assert outcome == ("fail" if test_id in removed else "pass"), test_id
    changed_tests = {t for f in task.facts if f.id in restated for t in f.test_ids}
    assert removed <= changed_tests
