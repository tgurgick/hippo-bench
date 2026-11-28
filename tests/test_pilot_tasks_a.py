"""The hand-written pilot tasks ledgerly, slotbook and logsift (see DECISIONS.md D-024).

Each must load cleanly, keep goal-implied facts apart, have a reference that passes every
hidden test, leave headroom for a careless build, and carry a change request that the
reference can absorb. Everything runs in the local sandbox, with no Docker and no model.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from conftest import REPO

from hippo.changes.model import ChangeRequest, list_change_requests
from hippo.grade.grader import fact_scores, grade_workspace, run_hidden_tests
from hippo.sandbox.local import LocalSandbox
from hippo.sources.testscan import collect_tests, whitebox_files
from hippo.tasks import Task, load_task, validate_task

PILOT = REPO / "pilot_tasks"
NAMES = ("ledgerly", "slotbook", "logsift")


def _grade_reference(task: Task) -> dict[str, str]:
    return _in_sandbox(lambda sb: grade_workspace(task, task.reference_dir, sb))


def _grade_partial(task: Task) -> dict[str, str]:
    partial = task.root / "mock_builds" / "partial"
    return _in_sandbox(lambda sb: grade_workspace(task, partial, sb))


def _grade_change(task: Task, cr: ChangeRequest, scratch: Path) -> dict[str, str]:
    """Lay the CR over the reference and over the hidden tests, then run all of them."""
    workspace, tests = scratch / task.id / "workspace", scratch / task.id / "tests"
    for base, overlay, dest in (
        (task.reference_dir, cr.overlay_dir, workspace),
        (task.tests_dir, cr.tests_dir, tests),
    ):
        shutil.copytree(base, dest)
        shutil.copytree(overlay, dest, dirs_exist_ok=True)
    return _in_sandbox(lambda sb: run_hidden_tests(task.test_cmd, tests, workspace, sb))


def _in_sandbox(grade: Callable[[LocalSandbox], dict[str, str]]) -> dict[str, str]:
    sandbox = LocalSandbox()
    try:
        return grade(sandbox)
    finally:
        sandbox.close()


@pytest.fixture(scope="module")
def graded(tmp_path_factory: pytest.TempPathFactory) -> dict[str, dict[str, dict[str, str]]]:
    """Every grading run, done once and side by side to keep the file fast."""
    scratch = tmp_path_factory.mktemp("pilot_cr")
    tasks = {name: load_task(PILOT / name) for name in NAMES}
    with ThreadPoolExecutor(max_workers=3 * len(NAMES)) as pool:
        futures = {
            name: {
                "reference": pool.submit(_grade_reference, task),
                "partial": pool.submit(_grade_partial, task),
                "change": pool.submit(
                    _grade_change, task, list_change_requests(task.root)[0], scratch
                ),
            }
            for name, task in tasks.items()
        }
        return {n: {kind: f.result() for kind, f in runs.items()} for n, runs in futures.items()}


@pytest.fixture(params=NAMES)
def task(request: pytest.FixtureRequest) -> Task:
    return load_task(PILOT / request.param)


def _name(task: Task) -> str:
    return task.root.name


def test_task_is_valid_and_sized(task: Task) -> None:
    assert validate_task(task) == []
    assert task.meta is not None and task.meta.facts_approved
    assert 2 <= len(task.goals) <= 3
    assert 18 <= len(task.facts) <= 24
    assert {f.priority for f in task.facts} == {"must", "should", "could"}
    assert len({f.category for f in task.facts}) >= 5
    assert len({f.id for f in task.facts}) == len(task.facts)


def test_goal_implied_share_and_isolation(task: Task) -> None:
    testable = [f for f in task.facts if f.testable]
    implied = [f for f in testable if f.goal_implied]
    assert 3 <= len(implied) <= 4
    assert 0.10 <= len(implied) / len(testable) <= 0.20
    assert all(f.priority in ("must", "should") and f.category != "interface" for f in implied)
    # Each goal-implied fact has tests of its own, shared with no other fact.
    for fact in implied:
        others = {t for f in task.facts if f.id != fact.id for t in f.test_ids}
        assert fact.test_ids and not set(fact.test_ids) & others
    # The only route to a spec carries none of them.
    assert not {f.id for f in implied} & {f.id for f in task.spec_inputs().facts}


def test_fact_test_ids_exist_and_tests_are_mapped(task: Task) -> None:
    defined = set(collect_tests(task.tests_dir))
    mapped = {t for f in task.facts for t in f.test_ids}
    assert mapped <= defined
    assert 25 <= len(defined) <= 35
    assert len(mapped) / len(defined) >= 0.95
    assert whitebox_files(task.tests_dir, task.reference_dir) == []


def test_reference_passes_every_hidden_test(task: Task, graded: dict) -> None:
    results = graded[_name(task)]["reference"]
    assert results and set(results.values()) == {"pass"}


def test_partial_build_leaves_headroom(task: Task, graded: dict) -> None:
    scores = fact_scores(task, graded[_name(task)]["partial"])
    must, should = scores["facts"]["must"], scores["facts"]["should"]
    assert must["pass"] >= 1
    assert 0.40 <= must["pass_rate"] <= 0.90
    assert should["pass"] < should["total"]
    assert scores["goal_implied"]["pass"] == 0


def test_change_request_applies_to_the_reference(task: Task, graded: dict) -> None:
    cr = list_change_requests(task.root)[0]
    results = graded[_name(task)]["change"]
    original = set(collect_tests(task.tests_dir))
    removed = set(cr.meta.removed_test_ids)
    cr_tests = {t for f in cr.facts for t in f.test_ids}

    assert cr.text.strip() and cr.facts
    assert removed <= original
    assert set(cr.meta.changed_fact_ids) <= {f.id for f in task.facts}
    assert set(cr.meta.changed_fact_ids) <= {f.id for f in cr.facts}
    assert not cr_tests & removed
    assert set(collect_tests(cr.tests_dir)) <= cr_tests
    assert all(results.get(t) == "pass" for t in cr_tests), {
        t: results.get(t) for t in cr_tests if results.get(t) != "pass"
    }
    kept = original - removed
    assert all(results.get(t) == "pass" for t in kept), {
        t: results.get(t) for t in kept if results.get(t) != "pass"
    }
    # The tests the CR retires really are invalidated by it.
    assert any(results.get(t) != "pass" for t in removed)
