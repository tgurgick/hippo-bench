"""The clean condition end to end, every feature on: mock provider, local sandbox."""

import json
import shutil
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from conftest import REPO, TOY
from test_claude_code import STREAM, RecordingSandbox
from test_proxy import COST, MODEL, REAL_KEY, FakeUpstream
from typer.testing import CliRunner

from hippo.builders.bare import SYSTEM_TEMPLATE, run_bare_build
from hippo.cli import app
from hippo.config import Budget, ExperimentConfig, dump_config, load_config
from hippo.grade import rubric
from hippo.grade.schema import GradeRow
from hippo.llm.mock import MockLLM
from hippo.obfuscate.mapping import load_map
from hippo.obfuscate.probe import run_probe
from hippo.obfuscate.stage import obfuscate_task
from hippo.pipeline import (
    CapReached,
    Ledger,
    PassBusy,
    build_and_grade,
    check_config,
    estimate,
    make_context,
    plan,
    run_context,
    run_experiment,
    status,
)
from hippo.pipeline.cells import resolve_tasks
from hippo.pipeline.ledger import logged_spend, run_lock
from hippo.render.renderer import load_format, render_spec
from hippo.sandbox.local import LocalSandbox
from hippo.store import Store
from hippo.tasks import Task, load_task
from hippo.verify.judge import JUDGE_PROMPT

QUESTIONS = TOY / "mock_builds" / "questions.txt"
FULL_BUILDER = (
    f"build:initial={TOY / 'reference'},"
    f"cr={TOY / 'changes' / 'cr1' / 'reference_overlay'},questions={QUESTIONS}"
)
STATED_NFR = "Error messages are written for a person: one line, no stack trace."
IMPLIED_NFR = "The store file stays readable in a plain text editor."


def quiet(_: str) -> None:
    return None


def base_config(task_dir: Path, **over: Any) -> ExperimentConfig:
    data: dict[str, Any] = {
        "name": "clean-unit",
        "tasks": [f"path:{task_dir}"],
        "formats": ["raw_facts"],
        "renderer": {"provider": "mock", "model": "mock-echo"},
        "builders": [{"name": "bare", "provider": "mock", "model": f"script:{TOY / 'reference'}"}],
        "seeds": 1,
        "budget": {"max_turns": 10},
        "max_cost_usd": 1,
        "snapshot_every_turns": 1,
        "sandbox": "local",
        "formats_dir": str(REPO / "formats"),
    }
    return ExperimentConfig.model_validate(data | over)


@dataclass
class FullRun:
    cfg: ExperimentConfig
    store: Store
    task: Task
    llm: MockLLM
    rows: list[dict[str, Any]]


@pytest.fixture(scope="module")
def full(tmp_path_factory) -> FullRun:
    """One run with every clean-condition feature on, shared by the tests below.

    The task is the toy task plus two facts no test can check, one of them goal-implied,
    so the rubric judge has something to grade.
    """
    root = tmp_path_factory.mktemp("full")
    task_dir = root / "toy_task"
    shutil.copytree(TOY, task_dir, ignore=shutil.ignore_patterns("scenarios", "__pycache__"))
    extra = [
        {"id": "F-090", "statement": STATED_NFR, "goal_implied": False},
        {"id": "F-091", "statement": IMPLIED_NFR, "goal_implied": True},
    ]
    with (task_dir / "facts.jsonl").open("a") as f:
        for fact in extra:
            shared = {"category": "nfr", "priority": "should", "testable": False}
            f.write(json.dumps(fact | shared | {"goal_ids": ["G-1"]}) + "\n")
    cfg = base_config(
        task_dir,
        name="clean-full",
        formats=["raw_facts", "classic_prd"],
        judge={"provider": "mock", "model": "judge:literal|met"},
        builders=[{"name": "bare", "provider": "mock", "model": FULL_BUILDER}],
        seeds=2,
        concurrency=4,
        profiles=["standard", "tight"],
        tight={"max_turns": 4, "seeds": 1},
        change_requests={"enabled": True, "budget": {"max_turns": 10}},
        clarify={
            "enabled": True,
            "max_questions": 3,
            "stakeholder": {"provider": "mock", "model": "stakeholder:toy"},
        },
        fidelity={"enabled": True},
        trajectory=True,
        rubric=True,
    )
    store = Store(root / "artifacts")
    llm = MockLLM()
    rows = run_experiment(cfg, store, llm_factory=lambda _: llm, echo=quiet)
    return FullRun(cfg, store, load_task(task_dir), llm, rows)


def test_every_feature_lands_on_a_valid_row(full):
    assert len(full.rows) == len(plan(full.cfg)) == 2 * (2 + 1)
    standard = [r for r in full.rows if r["budget_profile"] == "standard"]
    tight = [r for r in full.rows if r["budget_profile"] == "tight"]
    assert (len(standard), len(tight)) == (4, 2)
    for row in full.rows:
        GradeRow.model_validate(row)
        assert (row["condition"], row["track"], row["task"]) == ("clean", "format", "toy_ordex")
        assert set(row["facts"]["must"]) == {"pass", "total", "pass_rate"}  # aliases kept
        assert "composite" not in json.dumps(row)
        assert row["spec"]["fidelity_failed"] is False
        assert row["spec"]["fidelity_coverage"] == 1.0
        assert row["hygiene"]["runs"] is True and row["hygiene"]["files"] >= 1
        assert row["churn"]["final_lines"] > 0
        assert row["drift"]["judged"] is True
        # One stated and one goal-implied fact go to the rubric judge, tallied apart.
        assert (row["rubric"]["met"], row["rubric"]["verdicts"]) == (1, {"F-090": "met"})
        assert row["rubric"]["goal_implied"]["met"] == 1
        assert row["clarify"]["questions"] == 3 and row["clarify"]["facts_revealed"]
        assert row["trajectory"]["points"]
    for row in standard:
        assert row["exit_reason"] == "done"
        assert row["facts"]["must"]["pass_rate"] == 1.0
        cr = row["change_request"]
        assert (cr["id"], cr["pass_rate"], cr["regression_rate"]) == ("cr1", 1.0, 0.0)
        assert cr["churn"] is not None and cr["turns"] > 0
        # The build's own trajectory stops where the change request began.
        assert max(p["turn"] for p in row["trajectory"]["points"]) == cr["start_turn"]
        assert row["trajectory"]["turns_to_first_must_pass"] == 4  # 3 questions, 1 file
    for row in tight:
        assert (row["exit_reason"], row["usage"]["turns"]) == ("budget_turns", 4)
        assert row["change_request"] is None  # change requests follow standard builds only


def test_the_run_writes_the_whole_report(full):
    out = full.store.root / "reports" / "clean-full" / "main"
    for name in (
        "results.jsonl",
        "resolved_config.yaml",
        "summary.md",
        "summary.json",
        "report.md",
        "report.html",
        "results.parquet",
        "cells.parquet",
    ):
        assert (out / name).exists(), name
    stored = [json.loads(line) for line in (out / "results.jsonl").read_text().splitlines()]
    assert stored == full.rows
    order = [(r["format"], r["budget_profile"], r["seed"]) for r in full.rows]
    assert order == [(c.format, c.profile, c.seed) for c in plan(full.cfg)]  # matrix order
    summary = json.loads((out / "summary.json").read_text())
    assert {s["budget_profile"] for s in summary} == {"standard", "tight"}  # never pooled
    assert "## Changeability" in (out / "report.md").read_text()


def test_status_counts_the_matrix(full, tmp_path):
    done = status(full.cfg, full.store)
    assert (done["planned"], done["built"], done["graded"]) == (6, 6, 6)
    assert done["specs"] == {"planned": 2, "rendered": 2}
    assert done["by_profile"]["tight"] == {"planned": 2, "built": 2, "graded": 2}
    fresh = status(full.cfg, Store(tmp_path))
    assert (fresh["planned"], fresh["built"], fresh["graded"]) == (6, 0, 0)


def test_goal_implied_facts_reach_only_the_two_judges(full):
    implied = [f for f in full.task.facts if f.goal_implied]
    assert {f.id for f in implied} == {"F-012", "F-013", "F-091"}
    allowed = (JUDGE_PROMPT, rubric.PROMPT)  # the fidelity leak check and the rubric judge
    seen_by_judges = 0
    for request in full.llm.requests:
        said = request["system"] + json.dumps(request["messages"], default=str)
        leaked = [f.id for f in implied if f.statement in said]
        if request["system"].strip() in allowed:
            seen_by_judges += bool(leaked)
        else:
            assert not leaked, f"{leaked} reached {request['model']}"
    assert seen_by_judges > 0  # both judges really were shown them
    # The stakeholder was asked and holds the stated facts, never the goal-implied ones.
    stakeholder = [r for r in full.llm.requests if r["model"] == "stakeholder:toy"]
    assert stakeholder and all("F-090" in r["system"] for r in stakeholder)


def test_a_rerun_does_no_new_work(full):
    calls = len(full.llm.requests)
    artifacts = sorted(p for p in full.store.root.rglob("_meta.json"))
    made: list[int] = []

    def counting_sandbox() -> LocalSandbox:
        made.append(1)
        return LocalSandbox()

    rows = run_experiment(
        full.cfg,
        full.store,
        llm_factory=lambda _: full.llm,
        sandbox_factory=counting_sandbox,
        echo=quiet,
    )
    assert rows == full.rows
    assert (len(full.llm.requests), made) == (calls, [])
    assert sorted(p for p in full.store.root.rglob("_meta.json")) == artifacts


# --- the builder sees only the spec ---------------------------------------------------


class _SpyLLM(MockLLM):
    """Records what the newest sandbox's workspace holds at each build's first model call."""

    def __init__(self, sandboxes: list[LocalSandbox]) -> None:
        super().__init__()
        self.sandboxes = sandboxes
        self.first_calls: list[dict[str, Any]] = []

    def complete(self, **kwargs: Any):
        if kwargs.get("tools") and len(kwargs["messages"]) == 1:
            ws = Path(self.sandboxes[-1].path("workspace"))
            self.first_calls.append(
                {
                    "files": {str(p.relative_to(ws)): p.read_text() for p in ws.rglob("*")},
                    "system": kwargs["system"],
                    "messages": json.dumps(kwargs["messages"]),
                    "tools": [t["name"] for t in kwargs["tools"]],
                }
            )
        return super().complete(**kwargs)


def test_the_builder_receives_only_the_spec(toy, tmp_path):
    sandboxes: list[LocalSandbox] = []

    def factory() -> LocalSandbox:
        sandboxes.append(LocalSandbox())
        return sandboxes[-1]

    llm = _SpyLLM(sandboxes)
    cfg = base_config(TOY)
    rows = run_experiment(
        cfg, Store(tmp_path), llm_factory=lambda _: llm, sandbox_factory=factory, echo=quiet
    )
    assert len(rows) == 1 and len(llm.first_calls) == 1
    first = llm.first_calls[0]
    spec = render_spec(
        toy.spec_inputs(), load_format(REPO / "formats", "raw_facts"), MockLLM(), "mock-echo"
    )
    assert first["files"] == {"SPEC.md": spec.text}  # nothing else is in the workspace
    assert first["system"] == SYSTEM_TEMPLATE.format(max_turns=10)
    assert first["tools"] == ["bash", "write_file", "str_replace"]
    for fact in toy.facts:
        assert fact.statement not in first["system"] + first["messages"]
        if fact.goal_implied:
            assert fact.statement not in first["files"]["SPEC.md"]


# --- the spend ledger -----------------------------------------------------------------


def test_ledger_holds_the_worst_case_and_refuses_what_does_not_fit(tmp_path):
    store = Store(tmp_path)
    ledger = Ledger.open(store, "exp", "main", 10.0)
    with ledger.hold(8.0, spent_on="build") as held:
        assert held.budget_usd == 8.0
        with ledger.hold(2.0):  # what is left beside the held build can still be held
            pass
        with pytest.raises(CapReached):  # a second full build does not fit beside the first
            with ledger.hold(8.0):
                pass
        held.charge(3.0)
    assert ledger.spent_usd == 3.0
    with ledger.hold(7.0):  # the unspent part of the hold came back
        pass
    with ledger.hold(0.0) as free:  # a free model holds nothing and is not clipped
        assert free.budget_usd == float("inf")
        free.charge(7.5)
    assert ledger.spent_usd >= ledger.cap_usd
    with pytest.raises(CapReached):  # once the cap is spent, not even free work starts
        with ledger.hold(0.0):
            pass
    # The log carries the spend to the next ledger of the same experiment and pass only.
    assert logged_spend(store, "exp", "main") == 10.5
    assert Ledger.open(store, "exp", "main", 10.0).spent_usd == 10.5
    assert Ledger.open(store, "exp", "second", 10.0).spent_usd == 0.0
    assert Ledger.open(store, "other", "main", 10.0).spent_usd == 0.0


def test_a_ledger_opened_before_the_pass_lock_catches_up_inside_it(tmp_path):
    """A run that starts as another finishes: the other's last charges land between this
    run opening its ledger and taking the lock. Inside the lock they must be counted."""
    store = Store(tmp_path)
    early = Ledger.open(store, "exp", "main", 10.0)  # opened before the lock
    with Ledger.open(store, "exp", "main", 10.0).hold(9.0, spent_on="build") as held:
        held.charge(9.0)  # the run that holds the lock finishes its last build
    assert early.spent_usd == 0.0
    with run_lock(store, "exp", "main"):
        early.reseed()
    assert (early.spent_usd, early.carried_usd) == (9.0, 9.0)
    with pytest.raises(CapReached):
        with early.hold(2.0):
            pass
    with early.hold(1.0) as own:
        own.charge(0.5)
    early.reseed()  # its own charges are in the log too, and are not counted twice
    assert (early.spent_usd, early.carried_usd) == (9.5, 9.0)


def test_a_run_makes_its_context_and_reads_the_ledger_under_the_pass_lock(tmp_path, monkeypatch):
    from hippo.pipeline import run as run_module

    store = Store(tmp_path)
    cfg = base_config(TOY)
    seen: list[str] = []
    real = run_module.make_context

    def checked(*args, **kwargs):
        with pytest.raises(PassBusy):  # the run already holds the lock
            with run_lock(store, cfg.name, "main"):
                pass
        seen.append("context made under the lock")
        return real(*args, **kwargs)

    monkeypatch.setattr(run_module, "make_context", checked)
    assert run_experiment(cfg, store, echo=quiet)
    assert seen == ["context made under the lock"]

    # A context made by the caller is brought up to date once the lock is held.
    ctx = make_context(cfg, store, sandbox_factory=LocalSandbox, echo=quiet)
    store.log("spend", experiment=cfg.name, pass_label="main", cost_usd=0.25)
    run_context(ctx)
    assert ctx.ledger.carried_usd == 0.25


def test_ledger_is_safe_under_threads():
    ledger = Ledger(100.0)
    started = 0

    def worker() -> None:
        nonlocal started
        for _ in range(50):
            try:
                with ledger.hold(1.0) as held:
                    started += 1
                    held.charge(1.0)
            except CapReached:
                return

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert ledger.spent_usd == pytest.approx(100.0) and started == 100


class _PaidScript(MockLLM):
    """A priced model that replays the reference build at 30 cents a call."""

    def complete(self, **kwargs: Any):
        kwargs["model"] = f"script:{TOY / 'reference'}"
        response = super().complete(**kwargs)
        response.usage.cost_usd = 0.30
        return response


def test_cap_refuses_a_build_it_cannot_cover_and_a_rerun_gets_no_fresh_cap(tmp_path):
    cfg = base_config(
        TOY,
        builders=[{"name": "bare", "provider": "anthropic", "model": "claude-haiku-5-5"}],
        seeds=3,
        budget={"max_turns": 10, "max_cost_usd": 1.0},
        max_cost_usd=1.5,
    )
    store = Store(tmp_path)
    said: list[str] = []
    args = {"llm_factory": lambda _: _PaidScript(), "sandbox_factory": LocalSandbox}

    # The first build spends $0.90 of the $1.50 cap. A second could cost $1.00, so it is
    # not started rather than clipped and stored under a full-budget key.
    rows = run_experiment(cfg, store, echo=said.append, **args)
    assert [r["seed"] for r in rows] == [0]
    assert rows[0]["usage"]["cost_usd"] == pytest.approx(0.9)
    assert len(list((store.root / "runs").iterdir())) == 1
    assert sum(line.startswith("SKIP") for line in said) == 2
    assert logged_spend(store, cfg.name, "main") == pytest.approx(0.9)

    # A re-run starts from the $0.90 already spent: the finished cell is still reported,
    # and no new build fits. A fresh cap would have let one more through.
    again = run_experiment(cfg, store, echo=quiet, **args)
    assert again == rows
    assert len(list((store.root / "runs").iterdir())) == 1
    assert status(cfg, store)["spent_usd"] == pytest.approx(0.9)

    # A new pass is a new ledger.
    second = run_experiment(cfg, store, pass_label="p2", echo=quiet, **args)
    assert len(second) == 1 and len(list((store.root / "runs").iterdir())) == 2


# --- concurrency ----------------------------------------------------------------------


def _comparable(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = json.loads(json.dumps(rows))
    for row in out:
        row["usage"].pop("wall_s")
    return out


def test_concurrency_4_gives_the_same_rows_in_the_same_order(tmp_path):
    cfg = base_config(TOY, formats=["raw_facts", "classic_prd"], seeds=2, trajectory=True)
    serial = run_experiment(cfg, Store(tmp_path / "one"), echo=quiet)
    parallel = run_experiment(
        cfg.model_copy(update={"concurrency": 4}), Store(tmp_path / "four"), echo=quiet
    )
    assert len(serial) == 4
    assert _comparable(parallel) == _comparable(serial)


# --- the seam -------------------------------------------------------------------------


def test_seam_runs_extra_tests_and_keeps_them_out_of_the_tallies(toy, tmp_path):
    cfg = base_config(TOY)
    ctx = make_context(cfg, Store(tmp_path), sandbox_factory=LocalSandbox, echo=quiet)
    ctx.contaminated[toy.id] = True
    directive_tests = TOY / "scenarios" / "toy_ordex-wrong_directive-01" / "tests"
    fields = {"format": "freeform", "condition": "hippo", "level": "L2", "scenario": "s-01"}
    args = {
        "task": toy,
        "spec_text": "# Build ordex\n",
        "spec_stats": {"tokens": 4, "words": 3, "sections": 1},
        "builder": cfg.builders[0],
        "profile": "standard",
        "seed": 0,
    }
    row = build_and_grade(ctx, fields=fields, extra_tests_dir=directive_tests, **args)
    GradeRow.model_validate(row)
    extra = {t for t in row["test_results"] if t.startswith("test_d1.py::")}
    own = {t for f in toy.facts for t in f.test_ids}
    assert extra and set(row["test_results"]) == own | extra
    assert row["tests"]["total"] == len(own)  # the task's own tests only
    assert (row["condition"], row["level"], row["scenario"]) == ("hippo", "L2", "s-01")
    assert row["contaminated"] is True  # the probe's flag is recorded, never acted on

    # The same spec under other fields is the same build, graded as its own row.
    plain = build_and_grade(ctx, fields={"format": "no_spec"}, **args)
    assert plain["run_id"] == row["run_id"] and plain["format"] == "no_spec"
    assert set(plain["test_results"]) == own
    assert len(list((ctx.store.root / "runs").iterdir())) == 1

    with pytest.raises(ValueError, match="format"):
        build_and_grade(ctx, fields={}, **args)
    with pytest.raises(ValueError, match="may not set"):
        build_and_grade(ctx, fields={"format": "x", "seed": 9}, **args)


# --- task resolution ------------------------------------------------------------------


def test_obfuscate_builds_from_the_renamed_task_under_the_original_id(tmp_path):
    store = Store(tmp_path)
    cfg = base_config(TOY, obfuscate=True)
    with pytest.raises(FileNotFoundError, match="hippo obfuscate"):
        resolve_tasks(cfg, store)
    hidden = obfuscate_task(TOY, load_map(TOY), store, LocalSandbox, echo=quiet)
    (planned,) = resolve_tasks(cfg, store)
    assert (planned.task.id, planned.task.root) == ("toy_ordex", hidden)
    assert "ordex" not in planned.task.interface
    assert planned.contaminated is None  # never probed
    run_probe(TOY, list(cfg.builders), store, max_cost_usd=1, echo=quiet)
    assert resolve_tasks(cfg, store)[0].contaminated is False
    assert [c.task.root for c in plan(cfg, store)] == [hidden]


# --- config checks, estimates, the CLI ------------------------------------------------


def test_configs_the_pipeline_cannot_run_are_refused_before_any_work(tmp_path):
    claude = {"name": "claude_code", "provider": "anthropic", "model": MODEL}
    refused = {
        "Docker sandbox": {"builders": [claude]},
        "judge": {"fidelity": {"enabled": True}},
        "'judge'": {"rubric": True},
        "stakeholder": {"clarify": True},
        "'writers'": {"conditions": ["clean", "hippo"]},
        "track: ingredient": {"ablate_formats": ["raw_facts"]},
    }
    for message, over in refused.items():
        cfg = base_config(TOY, **over)
        with pytest.raises((ValueError, NotImplementedError), match=message):
            check_config(cfg)
        with pytest.raises((ValueError, NotImplementedError), match=message):
            run_experiment(cfg, Store(tmp_path), echo=quiet)
    assert not (tmp_path / "runs").exists()
    # A tight profile with neither a fixed turn count nor a calibration stops the run too.
    with pytest.raises(LookupError, match="hippo calibrate"):
        run_experiment(base_config(TOY, profiles=["tight"]), Store(tmp_path), echo=quiet)


def test_estimate_works_on_every_experiment_file_without_keys(tmp_path, monkeypatch):
    monkeypatch.chdir(REPO)
    for key in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    runner = CliRunner()
    seen = {}
    for path in sorted((REPO / "experiments").glob("*.yaml")):
        if path.name == "extract.yaml":  # the config of `hippo extract`, not an experiment
            continue
        cfg = load_config(path)
        seen[cfg.name] = estimate(cfg, Store(tmp_path))
        result = runner.invoke(app, ["run", str(path), "--estimate", "--store", str(tmp_path)])
        assert result.exit_code == 0, result.output
        assert "worst case" in result.output
    # The hippo and ingredient files are checked in test_pipeline_hippo.py.
    assert set(seen) >= {
        "toy",
        "toy-full",
        "toy-live",
        "pilot-mock",
        "pilot-calibration",
        "pilot-v1",
    }
    for free in ("toy", "toy-full", "pilot-mock"):
        assert seen[free].worst_case_usd == 0.0
    pilot = seen["pilot-v1"]
    # PLAN M7: 5 tasks x 7 formats x (5 standard + 3 tight seeds), CRs on standard builds.
    assert (pilot.builds, pilot.renders, pilot.change_requests) == (280, 35, 175)
    assert pilot.build_usd == 280 * 8 + 175 * 3
    assert pilot.render_usd > 0 and pilot.judge_usd > 0
    assert pilot.worst_case_usd == pytest.approx(
        pilot.build_usd + pilot.render_usd + pilot.judge_usd, abs=0.01
    )
    assert seen["pilot-calibration"].builds == 15


def test_paid_runs_ask_first_and_status_prints_the_matrix(tmp_path, monkeypatch):
    monkeypatch.chdir(REPO)
    runner = CliRunner()
    args = ["run", "experiments/toy-live.yaml", "--store", str(tmp_path)]
    declined = runner.invoke(app, args, input="n\n")
    assert declined.exit_code == 1 and "paid API calls" in declined.output
    assert not (tmp_path / "runs").exists()
    out = runner.invoke(app, ["status", "experiments/toy-full.yaml", "--store", str(tmp_path)])
    assert out.exit_code == 0, out.output
    assert json.loads(out.output)["by_profile"]["standard"]["planned"] == 30


# --- the claude_code builder ----------------------------------------------------------


def test_claude_code_builds_go_through_the_host_proxy(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", REAL_KEY)
    cfg = base_config(
        TOY,
        sandbox="docker",
        builders=[{"name": "claude_code", "provider": "anthropic", "model": MODEL}],
        max_cost_usd=20,
    )
    store = Store(tmp_path)
    built: list[RecordingSandbox] = []

    def proxy_sandbox(port: int) -> RecordingSandbox:
        assert port > 0
        built.append(RecordingSandbox(STREAM))
        return built[-1]

    with FakeUpstream() as upstream:
        ctx = make_context(
            cfg,
            store,
            sandbox_factory=LocalSandbox,
            claude_code_sandbox=proxy_sandbox,
            upstream_url=upstream.url,
            echo=quiet,
        )
        (row,) = run_context(ctx)
    GradeRow.model_validate(row)
    assert (row["builder"], row["usage"]["turns"]) == ("claude_code", 3)
    assert row["usage"]["cost_usd"] == pytest.approx(3 * COST)
    assert ctx.ledger.spent_usd == pytest.approx(3 * COST)  # the build is on the ledger
    assert row["change_request"] is None and row["clarify"] is None
    # The real key went to the proxy only: not to the sandbox, not into any artifact.
    (sandbox,) = built
    assert sandbox.writes == {"SPEC.md": sandbox.writes["SPEC.md"]}
    assert all(REAL_KEY not in json.dumps(e) for e in sandbox.execs)
    for path in store.root.rglob("*"):
        if path.is_file() and ".git" not in path.parts:
            assert REAL_KEY not in path.read_text(errors="replace"), path

    monkeypatch.delenv("ANTHROPIC_API_KEY")
    with pytest.raises(RuntimeError, match="ANTHROPIC_API_KEY"):
        run_context(make_context(cfg, Store(tmp_path / "b"), sandbox_factory=LocalSandbox))


# --- the multi-task scripted builder --------------------------------------------------


@pytest.mark.parametrize("name", ["ledgerly", "pollbox"])
def test_taskscript_mock_builds_the_task_its_spec_describes(name, tmp_path):
    task = load_task(REPO / "pilot_tasks" / name)
    spec = render_spec(
        task.spec_inputs(), load_format(REPO / "formats", "raw_facts"), MockLLM(), "mock-echo"
    )
    sandbox = LocalSandbox()
    try:
        result = run_bare_build(
            spec_text=spec.text,
            sandbox=sandbox,
            llm=MockLLM(),
            model=f"taskscript:{REPO / 'pilot_tasks'}|reference",
            budget=Budget(max_turns=20),
            run_dir=tmp_path,
        )
    finally:
        sandbox.close()
    assert result.exit_reason == "done"
    built = {p.name for p in (tmp_path / "workspace").iterdir()}
    assert built == {"SPEC.md", name}  # this task's package, not the first one on disk


# --- grading a stored run -------------------------------------------------------------


def test_grade_refuses_the_local_sandbox_for_a_run_no_mock_built(full, tmp_path):
    """The config handed to `hippo grade` is not the run: only the run's own metadata
    can say its workspace is a scripted mock build that may run without Docker."""
    store = full.store
    run_meta = next((store.root / "runs").glob("*/_meta.json"))
    assert json.loads(run_meta.read_text())["builder"]["provider"] == "mock"
    for label, meta in (
        ("real", {"builder": {"name": "bare", "provider": "anthropic", "model": MODEL}}),
        ("unknown", {}),
    ):
        key = store.key("runs", {"spec": label}, {})
        with store.writer("runs", key, meta=meta) as run_dir:
            shutil.copytree(TOY / "reference", run_dir / "workspace")
        config = tmp_path / "local.yaml"
        config.write_text(dump_config(base_config(TOY)))
        args = ["grade", key[:16], "--task", f"path:{TOY}", "-c", str(config)]
        result = CliRunner().invoke(app, [*args, "--store", str(store.root)])
        assert result.exit_code != 0 and "not built by a mock builder" in result.output
    assert not (store.root / "grade_extras").exists()


def test_the_local_sandbox_is_refused_for_a_repo_sourced_task(tmp_path, toy_config):
    """Fetched code never runs on the host, even when every model is a mock."""
    import shutil

    import yaml
    from conftest import TOY

    from hippo.pipeline import run_experiment
    from hippo.store import Store

    root = tmp_path / "task"
    shutil.copytree(TOY, root)
    meta = yaml.safe_load((root / "task.yaml").read_text())
    meta |= {"repo_url": "https://example.invalid/ordex.git", "commit": "a" * 40}
    (root / "task.yaml").write_text(yaml.safe_dump(meta))
    cfg = toy_config.model_copy(update={"tasks": [f"path:{root}"]})
    with pytest.raises(ValueError, match="Use sandbox: docker"):
        run_experiment(cfg, Store(tmp_path / "store"), echo=lambda _: None)
    assert not (tmp_path / "store" / "runs").exists()
