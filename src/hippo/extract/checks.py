"""Checks on an extraction, before and after review (SPEC §3.2).

``problems`` fail the stage; ``warnings`` are shown to the reviewer.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from hippo.tasks import Fact, Goal

MIN_COVERAGE = 0.95
IMPLIED_SHARE = (0.10, 0.20)
MIN_IMPLIED = 2


@dataclass
class CheckReport:
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    tests_total: int = 0
    tests_mapped: int = 0
    unmapped_tests: list[str] = field(default_factory=list)

    @property
    def coverage(self) -> float:
        return self.tests_mapped / self.tests_total if self.tests_total else 0.0

    @property
    def ok(self) -> bool:
        return not self.problems

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "coverage": round(self.coverage, 4), "ok": self.ok}


def check_extraction(
    goals: list[Goal], facts: list[Fact], implied_ids: set[str], test_ids: list[str]
) -> CheckReport:
    """``implied_ids`` are the facts treated as goal-implied: candidates before review
    (any of them might be agreed), agreed facts after."""
    r = CheckReport(tests_total=len(test_ids))
    known_tests = set(test_ids)
    goal_ids = {g.id for g in goals}
    if not 1 <= len(goals) <= 3:
        r.problems.append(f"a task needs 1-3 goals, found {len(goals)}")
    seen: set[str] = set()
    implied_tests: set[str] = set()
    stated_tests: set[str] = set()
    for f in facts:
        if f.id in seen:
            r.problems.append(f"{f.id} appears more than once")
        seen.add(f.id)
        if not f.goal_ids or not set(f.goal_ids) <= goal_ids:
            r.problems.append(f"{f.id} links to no known goal; the goals may be incomplete")
        for t in f.test_ids:
            if t not in known_tests:
                r.problems.append(f"{f.id} maps to a test that does not exist: {t}")
        if f.testable and not f.test_ids:
            r.problems.append(f"{f.id} is testable but maps to no test")
        if f.id in implied_ids:
            if f.category == "interface":
                r.problems.append(f"{f.id}: interface facts are never goal-implied")
            if f.priority == "could":
                r.problems.append(f"{f.id}: goal-implied facts are must or should only")
            if not f.test_ids:
                r.problems.append(f"{f.id}: a goal-implied fact needs a test")
        (implied_tests if f.id in implied_ids else stated_tests).update(f.test_ids)
    for t in sorted(implied_tests & stated_tests):
        r.problems.append(f"test {t} maps to both goal-implied and other facts")

    mapped = (implied_tests | stated_tests) & known_tests
    r.tests_mapped = len(mapped)
    r.unmapped_tests = [t for t in test_ids if t not in mapped]
    if not test_ids:
        r.problems.append("the task has no hidden tests")
    elif r.coverage < MIN_COVERAGE:
        r.problems.append(
            f"only {r.coverage:.0%} of hidden tests map to a fact "
            f"({len(r.unmapped_tests)} unmapped); {MIN_COVERAGE:.0%} is required"
        )

    testable = [f for f in facts if f.testable and f.test_ids]
    n_implied = sum(1 for f in testable if f.id in implied_ids)
    share = n_implied / len(testable) if testable else 0.0
    if n_implied < MIN_IMPLIED:
        r.warnings.append(f"{n_implied} goal-implied facts; a pilot task needs {MIN_IMPLIED}+")
    if not IMPLIED_SHARE[0] <= share <= IMPLIED_SHARE[1]:
        r.warnings.append(
            f"goal-implied facts are {share:.0%} of testable facts; the target is "
            f"{IMPLIED_SHARE[0]:.0%}-{IMPLIED_SHARE[1]:.0%}"
        )
    for g in goals:
        if not any(g.id in f.goal_ids for f in facts):
            r.warnings.append(f"{g.id} has no facts linked to it")
    return r
