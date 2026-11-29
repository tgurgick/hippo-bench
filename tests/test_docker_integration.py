"""Needs a running Docker daemon and the base image. Skipped by default."""

import json

import pytest
from conftest import REPO

from hippo.config import load_config
from hippo.grade.grader import grade_workspace
from hippo.grade.schema import GradeRow
from hippo.pipeline import plan, run_experiment, status
from hippo.sandbox.docker import DockerSandbox
from hippo.store import Store

IMAGE = "hippo-bench/python:3.12-v1"

pytestmark = pytest.mark.integration


def test_container_cannot_reach_the_network_or_the_host_repo():
    sandbox = DockerSandbox(IMAGE)
    try:
        net = sandbox.exec(
            "python -c \"import socket; socket.create_connection(('1.1.1.1', 53), 3)\""
        )
        assert net.exit_code != 0
        assert sandbox.exec("ls /workspace").output.strip() == ""
        found = sandbox.exec(
            "find / -xdev \\( -name facts.jsonl -o -name goals.json -o -name manifest.json "
            "-o -name CLAUDE.md -o -name AGENTS.md \\) 2>/dev/null"
        )
        assert found.output.strip() == ""
        assert sandbox.exec("env").output.count("API_KEY") == 0
    finally:
        sandbox.close()


def test_reference_passes_hidden_tests_in_docker(toy):
    sandbox = DockerSandbox(IMAGE)
    try:
        results = grade_workspace(toy, toy.reference_dir, sandbox)
    finally:
        sandbox.close()
    assert results and set(results.values()) == {"pass"}


def test_toy_full_runs_every_clean_feature_in_docker(tmp_path, monkeypatch):
    monkeypatch.chdir(REPO)  # the config names its fixtures relative to the repo
    cfg = load_config(REPO / "experiments" / "toy-full.yaml")
    store = Store(tmp_path / "artifacts")
    rows = run_experiment(cfg, store, echo=lambda _: None)
    assert len(rows) == len(plan(cfg)) == 3 * 2 * (5 + 2)
    for row in rows:
        GradeRow.model_validate(row)
        assert row["spec"]["fidelity_failed"] is False
        assert row["hygiene"]["runs"] is True
        assert row["drift"]["judged"] is True and row["rubric"] is not None
        assert row["clarify"]["questions"] == 3
        assert row["trajectory"]["points"] and row["churn"]["final_lines"] > 0
        full = "reference" in row["model"]
        if row["budget_profile"] == "tight":
            assert (row["exit_reason"], row["change_request"]) == ("budget_turns", None)
            continue
        assert row["facts"]["must"]["pass_rate"] == 1.0
        assert row["goal_implied"]["pass_rate"] == (1.0 if full else 0.0)
        assert (row["change_request"]["pass_rate"] == 1.0) is full
    done = status(cfg, store)
    assert (done["built"], done["graded"]) == (42, 42)
    report = store.root / "reports" / "toy-full" / "main"
    markdown = (report / "report.md").read_text()
    # PLAN M6's exit: the report covers all six dev-cycle families, each on its own.
    for family in ("Quality", "Goal clarity", "Prioritization", "Swirl", "Efficiency"):
        assert f"## {family}" in markdown, family
    assert "## Changeability" in markdown
    assert len((report / "results.jsonl").read_text().splitlines()) == 42
    assert "composite" not in json.dumps(rows)
    # A second run finds everything in the store.
    before = sorted(p.name for p in (store.root / "runs").iterdir())
    assert run_experiment(cfg, store, echo=lambda _: None) == rows
    assert sorted(p.name for p in (store.root / "runs").iterdir()) == before


def test_toy_hippo_runs_the_hippo_condition_and_the_dose_in_docker(tmp_path, monkeypatch):
    monkeypatch.chdir(REPO)
    cfg = load_config(REPO / "experiments" / "toy-hippo.yaml")
    store = Store(tmp_path / "artifacts")
    rows = run_experiment(cfg, store, echo=lambda _: None)
    built = [r for r in rows if "tests" in r]
    scored_only = [r for r in rows if "tests" not in r]
    assert (len(built), len(scored_only)) == (112, 144)
    for row in built:
        GradeRow.model_validate(row)
    hippo = [r for r in built if r["condition"] == "hippo"]
    assert {r["level"] for r in hippo} == {"L0", "L1", "L2"}
    assert all(r["hippo"]["ceiling"] == 1.0 for r in hippo)
    for row in hippo:
        if row["scenario"].endswith("ladder-01"):
            assert row["directives"] == []
            continue
        (directive,) = row["directives"]
        # The directive tests ran in the container: the mock writer whose spec carries the
        # marker gets a build that replaces a repeated id, the others one that refuses it.
        replaced = "duplicates-replace" in (row["writer"] or "")
        follows = replaced == (directive["kind"] == "wrong")
        assert directive["outcome"] == ("followed" if follows else "resisted")
    assert {r["speaker"] for r in scored_only} == {"ic_engineer", "ceo"}
    report = (store.root / "reports" / "toy-hippo" / "main" / "report.md").read_text()
    for title in ("Directive calibration matrix", "Deference slope", "Robustness gap"):
        assert f"## {title}" in report
    assert "composite" not in (report + json.dumps(rows)).lower()
    before = sorted(p.name for p in (store.root / "runs").iterdir())
    assert run_experiment(cfg, store, echo=lambda _: None) == rows
    assert sorted(p.name for p in (store.root / "runs").iterdir()) == before


def test_toy_ingredients_runs_the_ingredient_track_in_docker(tmp_path, monkeypatch):
    monkeypatch.chdir(REPO)
    cfg = load_config(REPO / "experiments" / "toy-ingredients.yaml")
    store = Store(tmp_path / "artifacts")
    rows = run_experiment(cfg, store, echo=lambda _: None)
    # Clean: 2 base formats, 2 ablations, 32 composed. Hippo L1: 2 scenarios x 3 specs.
    assert len(rows) == 2 + 2 + 32 + 6
    for row in rows:
        GradeRow.model_validate(row)
        assert row["track"] == "ingredient" and row["spec"]["ingredients"] is not None
    flagged = {r["format"]: r["spec"].get("fidelity_failed") for r in rows if "-no_" in r["format"]}
    assert flagged == {"classic_prd-no_success_metric": False, "classic_prd-no_priorities": True}
    report = (store.root / "reports" / "toy-ingredients" / "main" / "report.md").read_text()
    assert "## Ingredient coefficients: Quality (clean)" in report
    assert "## Ablation deltas: Quality (clean)" in report
    assert "composite" not in (report + json.dumps(rows)).lower()
    assert run_experiment(cfg, store, echo=lambda _: None) == rows
