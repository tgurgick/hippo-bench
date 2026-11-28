"""Run the hidden tests in a fresh sandbox and score facts.

The workspace is copied in, not mounted, because tests and installs need to write.
Goal-implied facts are scored on their own and never enter the must-fact rate.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from hippo.sandbox.base import Sandbox
from hippo.tasks import Fact, Task

Outcome = str  # "pass" | "fail" | "error" | "skip"


_RANK = {"skip": 0, "pass": 1, "fail": 2, "error": 3}


def _test_id(classname: str, name: str) -> str:
    """``pkg.test_mod.TestCls`` + ``test_x[case]`` -> ``test_mod.py::TestCls::test_x``."""
    parts = classname.split(".")
    idx = max(
        (i for i, p in enumerate(parts) if p.startswith("test_") or p.endswith("_test")),
        default=len(parts) - 1,
    )
    return "::".join([f"{parts[idx]}.py", *parts[idx + 1 :], name.split("[")[0]])


def parse_junit(xml_text: str) -> dict[str, Outcome]:
    """Map test ids to outcomes. Parametrized cases fold into one id, worst outcome wins."""
    results: dict[str, Outcome] = {}
    for case in ET.fromstring(xml_text).iter("testcase"):
        test_id = _test_id(case.get("classname", ""), case.get("name", ""))
        if case.find("failure") is not None:
            outcome = "fail"
        elif case.find("error") is not None:
            outcome = "error"
        elif case.find("skipped") is not None:
            outcome = "skip"
        else:
            outcome = "pass"
        if test_id not in results or _RANK[outcome] > _RANK[results[test_id]]:
            results[test_id] = outcome
    return results


def run_hidden_tests(
    test_cmd: str, tests_dir: Path, workspace_dir: Path, sandbox: Sandbox
) -> dict[str, Outcome]:
    """Copy a workspace and the hidden tests into a fresh sandbox and run the tests."""
    ws = sandbox.copy_in(workspace_dir, "workspace")
    tests = sandbox.copy_in(tests_dir, "hidden_tests")
    junit = sandbox.path("junit.xml")
    cmd = test_cmd.format(tests_dir=tests, workspace=ws, junit=junit)
    sandbox.exec(cmd, timeout_s=600, cwd=tests, env={"HIPPO_WORKSPACE": ws})
    try:
        return parse_junit(sandbox.read_text(junit))
    except (FileNotFoundError, ET.ParseError):
        return {}


def grade_workspace(task: Task, workspace_dir: Path, sandbox: Sandbox) -> dict[str, Outcome]:
    """Run the task's hidden tests against a built workspace. The sandbox must be fresh."""
    results = run_hidden_tests(task.test_cmd, task.tests_dir, workspace_dir, sandbox)
    # A mapped test that never reported (a collection error, say) counts as an error.
    for fact in task.facts:
        for tid in fact.test_ids:
            results.setdefault(tid, "error")
    return results


def _fact_outcome(fact: Fact, results: dict[str, Outcome]) -> Outcome:
    outcomes = [results.get(t, "error") for t in fact.test_ids]
    if all(o == "pass" for o in outcomes):
        return "pass"
    return "error" if "error" in outcomes else "fail"


def _rate(passed: int, total: int) -> float | None:
    return round(passed / total, 4) if total else None


def _tally(facts: list[Fact], results: dict[str, Outcome]) -> dict[str, Any]:
    passed = sum(1 for f in facts if _fact_outcome(f, results) == "pass")
    return {"pass": passed, "total": len(facts), "pass_rate": _rate(passed, len(facts))}


def fact_scores(task: Task, results: dict[str, Outcome]) -> dict[str, Any]:
    """Fact-level scores. A fact passes only if all of its mapped tests pass."""
    testable = [f for f in task.facts if f.testable and f.test_ids]
    stated = [f for f in testable if not f.goal_implied]
    implied = [f for f in testable if f.goal_implied]
    counts = {o: sum(1 for v in results.values() if v == o) for o in ("pass", "fail", "error")}
    total = len(results)
    return {
        "tests": {
            "passed": counts["pass"],
            "failed": counts["fail"],
            "errored": counts["error"],
            "total": total,
            "pass_rate": _rate(counts["pass"], total),
        },
        "facts": {
            # Stated facts only: goal-implied facts are excluded from every rate here.
            "must": _tally([f for f in stated if f.priority == "must"], results),
            "should": _tally([f for f in stated if f.priority == "should"], results),
            "could": _tally([f for f in stated if f.priority == "could"], results),
            "by_category": {
                c: _tally([f for f in stated if f.category == c], results)
                for c in sorted({f.category for f in stated})
            },
            "outcomes": {f.id: _fact_outcome(f, results) for f in testable},
        },
        "goal_implied": _tally(implied, results),
    }
