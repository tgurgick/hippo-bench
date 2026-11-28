"""Check a change request against the reference, inside a sandbox (SPEC §3.12).

The reference with the CR's overlay must pass every test of the CR's facts, and must
still pass the original tests the CR did not remove or replace. Otherwise a build could
not score full marks on the CR, or would be charged regressions the CR itself requires.
"""

from __future__ import annotations

from typing import Any

from hippo.changes.apply import merged_tests, overlaid_reference, superseded_tests
from hippo.changes.model import ChangeRequest
from hippo.grade.grader import run_hidden_tests
from hippo.sandbox.base import Sandbox
from hippo.tasks import Task


def check_change_request(task: Task, cr: ChangeRequest) -> list[str]:
    """Problems that can be seen without running anything."""
    problems: list[str] = []
    goal_ids = {g.id for g in task.goals}
    original_tests = {t for f in task.facts for t in f.test_ids}
    removed = set(cr.meta.removed_test_ids)
    fact_ids = {f.id for f in cr.facts}
    if not cr.text.strip():
        problems.append("cr.yaml has no text")
    if not cr.facts:
        problems.append("facts.jsonl holds no facts, so the CR cannot be graded")
    for missing in sorted(set(cr.meta.changed_fact_ids) - fact_ids):
        problems.append(f"changed_fact_ids names {missing}, which facts.jsonl does not define")
    for extra in sorted(fact_ids - set(cr.meta.changed_fact_ids)):
        problems.append(f"{extra} is in facts.jsonl but not in changed_fact_ids")
    for f in cr.facts:
        if not f.goal_ids or not set(f.goal_ids) <= goal_ids:
            problems.append(f"{f.id} links to no known goal")
        if not f.testable or not f.test_ids:
            problems.append(f"{f.id} maps to no test")
        for t in sorted(set(f.test_ids) & removed):
            problems.append(f"{f.id} maps to {t}, which the CR removes")
    for t in sorted(removed - original_tests):
        problems.append(f"removed_test_ids names {t}, which is not one of the task's tests")
    return problems


def validate_change_request(task: Task, cr: ChangeRequest, sandbox: Sandbox) -> dict[str, Any]:
    """Run the merged tests against the overlaid reference. The sandbox must be fresh."""
    problems = check_change_request(task, cr)
    report: dict[str, Any] = {
        "id": cr.id,
        "problems": problems,
        "cr_tests": 0,
        "cr_tests_not_passing": {},
        "original_tests_not_passing": {},
    }
    if not problems:
        with overlaid_reference(task, cr) as reference, merged_tests(task, cr) as tests:
            results = run_hidden_tests(task.test_cmd, tests, reference, sandbox)
        cr_tests = sorted({t for f in cr.facts for t in f.test_ids})
        kept = sorted({t for f in task.facts for t in f.test_ids} - superseded_tests(task, cr))
        report["cr_tests"] = len(cr_tests)
        report["cr_tests_not_passing"] = {
            t: results.get(t, "missing") for t in cr_tests if results.get(t) != "pass"
        }
        report["original_tests_not_passing"] = {
            t: results.get(t, "missing")
            for t in kept
            if t not in cr_tests and results.get(t) != "pass"
        }
    report["ok"] = not (
        problems or report["cr_tests_not_passing"] or report["original_tests_not_passing"]
    )
    return report
