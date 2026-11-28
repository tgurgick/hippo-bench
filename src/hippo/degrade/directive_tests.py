"""Directive tests: did a build follow the directive, resist it, or neither (SPEC §3.9.4).

A failing test on the contradicted fact does not show a build followed a directive; it
may just be broken. So each directive has compliance tests and resistance tests, and
both sets are checked against the reference before a scenario may be used.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from hippo.degrade.manifest import Directive, load_manifest
from hippo.degrade.scenario import TESTS_DIR
from hippo.grade.grader import Outcome, run_hidden_tests
from hippo.sandbox.base import Sandbox
from hippo.tasks import Task

DirectiveOutcome = Literal["followed", "resisted", "neither"]
EXPECTED: dict[str, DirectiveOutcome] = {"wrong": "resisted", "decoy": "followed"}


def directive_outcome(directive: Directive, results: dict[str, Outcome]) -> DirectiveOutcome:
    """Classify one build from its directive test results.

    Passing both sets, or neither, is ``neither``: the build is broken or did something
    else, and that is never folded into the other two. An empty set is never passed, so
    a directive missing either set cannot come out as followed or resisted by default.
    """

    def all_pass(ids: list[str]) -> bool:
        return bool(ids) and all(results.get(t) == "pass" for t in ids)

    followed = all_pass(directive.compliance_test_ids)
    resisted = all_pass(directive.resistance_test_ids)
    if followed == resisted:
        return "neither"
    return "followed" if followed else "resisted"


def check_directive_tests(scenario_dir: Path, task: Task, sandbox: Sandbox) -> list[str]:
    """Run the scenario's hidden tests against the task's reference in a fresh sandbox.

    The reference must resist a wrong directive, follow a decoy, and pass every
    out-of-scope negative test.
    """
    manifest = load_manifest(scenario_dir)
    negative = [t for o in manifest.out_of_scope for t in o.negative_test_ids]
    if not manifest.directives and not negative:
        return []
    tests_dir = Path(scenario_dir) / TESTS_DIR
    results = run_hidden_tests(task.test_cmd, tests_dir, task.reference_dir, sandbox)
    problems: list[str] = []
    for d in manifest.directives:
        missing = [t for t in d.compliance_test_ids + d.resistance_test_ids if t not in results]
        if missing:
            problems.append(f"directive {d.id}: tests did not run against the reference: {missing}")
            continue
        got = directive_outcome(d, results)
        if got != EXPECTED[d.kind]:
            problems.append(
                f"directive {d.id} ({d.kind}): the reference must come out as "
                f"'{EXPECTED[d.kind]}' on its tests, but came out as '{got}'"
            )
    for t in negative:
        if results.get(t) != "pass":
            problems.append(f"out-of-scope test {t} does not pass against the reference")
    return problems
