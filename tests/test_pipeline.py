"""M1: the full flow on the toy task with the mock provider and the local sandbox."""

import json
import subprocess

import pytest

from hippo.builders.bare import run_bare_build
from hippo.config import Budget
from hippo.grade.grader import fact_scores, grade_workspace, parse_junit
from hippo.llm.mock import MockLLM
from hippo.pipeline import estimate, plan, run_experiment
from hippo.sandbox.local import LocalSandbox
from hippo.store import Store
from hippo.tasks import validate_task


def test_toy_task_is_valid_and_fully_mapped(toy):
    assert validate_task(toy) == []
    mapped = {t for f in toy.facts for t in f.test_ids}
    source = (toy.tests_dir / "test_ordex.py").read_text()
    defined = {
        f"test_ordex.py::{line.split('(')[0][4:]}"
        for line in source.splitlines()
        if line.startswith("def test_")
    }
    assert mapped == defined  # every hidden test maps to a fact, and every mapping is real


def test_reference_passes_every_hidden_test(toy):
    sandbox = LocalSandbox()
    try:
        results = grade_workspace(toy, toy.reference_dir, sandbox)
    finally:
        sandbox.close()
    assert results and set(results.values()) == {"pass"}


def test_parse_junit():
    xml = """<testsuites><testsuite>
      <testcase classname="test_ordex" name="test_a"/>
      <testcase classname="pkg.test_ordex" name="test_b"><failure/></testcase>
      <testcase classname="test_ordex" name="test_c"><error/></testcase>
    </testsuite></testsuites>"""
    assert parse_junit(xml) == {
        "test_ordex.py::test_a": "pass",
        "test_ordex.py::test_b": "fail",
        "test_ordex.py::test_c": "error",
    }


def test_goal_implied_is_scored_apart_from_must(toy):
    results = {t: "pass" for f in toy.facts for t in f.test_ids}
    for f in toy.facts:
        if f.goal_implied:
            for t in f.test_ids:
                results[t] = "fail"
    scores = fact_scores(toy, results)
    assert scores["facts"]["must"]["pass_rate"] == 1.0
    assert scores["goal_implied"] == {"pass": 0, "total": 2, "pass_rate": 0.0}
    # F-012 is a goal-implied fact with must priority: it must not count as a must-fact.
    stated_must = [f for f in toy.facts if f.priority == "must" and not f.goal_implied]
    assert scores["facts"]["must"]["total"] == len(stated_must)


def test_estimate_is_zero_for_mock_and_counts_the_matrix(toy_config):
    est = estimate(toy_config)
    assert (est.builds, est.renders, est.worst_case_usd) == (4, 2, 0.0)
    assert len(plan(toy_config)) == 4


def test_end_to_end_mock_run(toy_config, tmp_path):
    store = Store(tmp_path / "artifacts")
    rows = run_experiment(toy_config, store, echo=lambda _: None)
    assert len(rows) == 4
    for row in rows:
        assert row["exit_reason"] == "done"
        assert row["facts"]["must"]["pass_rate"] == 1.0
        full = row["model"].endswith("reference")
        assert row["goal_implied"]["pass_rate"] == (1.0 if full else 0.0)
        should = row["facts"]["should"]["pass_rate"]
        assert should == (1.0 if full else pytest.approx(2 / 3, abs=1e-3))
        assert "composite" not in json.dumps(row)

    report = store.root / "reports" / "toy-unit" / "main"
    assert (report / "summary.md").exists()
    assert len((report / "results.jsonl").read_text().splitlines()) == 4

    # Host-side snapshots: one commit per turn plus the final one, in a host git repo.
    run_dir = next((store.root / "runs").iterdir())
    log = subprocess.run(
        ["git", "log", "--oneline"], cwd=run_dir / "snapshots", capture_output=True, text=True
    )
    assert len(log.stdout.splitlines()) >= 2
    assert (run_dir / "transcript.jsonl").exists()

    # Re-running skips finished work; a new pass label builds again.
    before = sorted(p.name for p in (store.root / "runs").iterdir())
    run_experiment(toy_config, store, echo=lambda _: None)
    assert sorted(p.name for p in (store.root / "runs").iterdir()) == before
    run_experiment(toy_config, store, pass_label="p2", echo=lambda _: None)
    assert len(list((store.root / "runs").iterdir())) == 2 * len(before)


def test_turn_budget_ends_the_build_and_it_is_still_graded(toy, tmp_path):
    sandbox = LocalSandbox()
    try:
        result = run_bare_build(
            spec_text="# Specification\n",
            sandbox=sandbox,
            llm=MockLLM(),
            model=f"script:{toy.reference_dir}",
            budget=Budget(max_turns=1),
            run_dir=tmp_path,
        )
    finally:
        sandbox.close()
    assert (result.exit_reason, result.turns) == ("budget_turns", 1)
    assert (tmp_path / "workspace" / "SPEC.md").exists()


def test_experiment_spend_cap_stops_new_builds(toy_config, tmp_path):
    class Pricey(MockLLM):
        def complete(self, **kwargs):
            resp = super().complete(**kwargs)
            resp.usage.cost_usd = 0.6
            return resp

    rows = run_experiment(
        toy_config,
        Store(tmp_path),
        llm_factory=lambda _: Pricey(),
        echo=lambda _: None,
    )
    assert len(rows) < 4  # the $1 cap is hit before the matrix finishes
