"""Grade the change-request phase of one build (SPEC §3.12).

Two separate measures: the pass rate over the CR's own facts, and the regression rate
over original tests that passed before the CR. Neither is combined with anything.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from hippo.changes.apply import merged_tests, superseded_tests
from hippo.changes.model import ChangeRequest
from hippo.changes.phase import CR_DIR
from hippo.grade.grader import fact_scores, run_hidden_tests
from hippo.grade.schema import ChangeRequestRow
from hippo.sandbox.base import Sandbox
from hippo.tasks import Task


def grade_change_request(
    task: Task,
    cr: ChangeRequest,
    run_dir: Path,
    before: dict[str, str],
    sandbox: Sandbox,
) -> ChangeRequestRow:
    """Run the merged hidden tests against the post-CR workspace. The sandbox must be fresh.

    ``before`` is the initial build's ``test_results`` (original tests, pre-CR workspace).
    """
    out = Path(run_dir) / CR_DIR
    usage = json.loads((out / "usage.json").read_text())
    with merged_tests(task, cr) as tests:
        after = run_hidden_tests(task.test_cmd, tests, out / "workspace", sandbox)
    for fact in cr.facts:
        for tid in fact.test_ids:
            after.setdefault(tid, "error")

    # The task's own scoring rule, applied to the CR's facts: all mapped tests must pass.
    outcomes: dict[str, str] = fact_scores(replace(task, facts=cr.facts), after)["facts"][
        "outcomes"
    ]
    passed = sum(1 for o in outcomes.values() if o == "pass")

    superseded = superseded_tests(task, cr)
    eligible = sorted(t for t, o in before.items() if o == "pass" and t not in superseded)
    regressed = [t for t in eligible if after.get(t, "error") != "pass"]
    return ChangeRequestRow(
        id=cr.id,
        pass_rate=round(passed / len(outcomes), 4) if outcomes else None,
        regression_rate=round(len(regressed) / len(eligible), 4) if eligible else None,
        turns=usage["turns"],
        cost_usd=usage["cost_usd"],
        churn=None,
        facts_passed=passed,
        facts_total=len(outcomes),
        fact_outcomes=outcomes,
        regressions=len(regressed),
        regressed_tests=regressed,
        eligible_tests=len(eligible),
        exit_reason=usage["exit_reason"],
        start_turn=usage["start_turn"],
        input_tokens=usage["input_tokens"],
        output_tokens=usage["output_tokens"],
    )
