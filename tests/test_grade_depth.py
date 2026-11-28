"""Grading depth (SPEC §3.7 items 3, 4, 5, 7, 8): rubric, hygiene, drift, trajectory,
churn. Mock judges, the local sandbox and hand-made snapshot repos only."""

import dataclasses
import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from conftest import TOY
from typer.testing import CliRunner

from hippo.extract.judge import BudgetExceeded
from hippo.grade import drift, rubric
from hippo.grade.churn import compute_churn, list_snapshots
from hippo.grade.hygiene import check_hygiene, workspace_files
from hippo.grade.trajectory import area_under_curve, extract_snapshot, grade_trajectory
from hippo.llm.mock import MockLLM
from hippo.sandbox.base import ExecResult
from hippo.sandbox.local import LocalSandbox
from hippo.store import Store
from hippo.tasks import Fact, Task

REFERENCE = TOY / "reference"
REFERENCE_SRC = (REFERENCE / "ordex" / "__main__.py").read_text()

RUBRIC_FACTS = (
    Fact(
        id="F-101",
        category="nfr",
        priority="should",
        statement="The store file is read once per command.",
        testable=False,
        goal_ids=["G-1"],
    ),
    Fact(
        id="F-102",
        category="ux",
        priority="could",
        statement="Error messages name the offending value.",
        testable=False,
        goal_ids=["G-2"],
    ),
    Fact(
        id="F-103",
        category="constraint",
        priority="must",
        statement="Only the standard library is used.",
        testable=False,
        goal_ids=["G-1"],
    ),
    Fact(
        id="F-104",
        category="nfr",
        priority="should",
        statement="An interrupted export leaves no temporary file behind.",
        testable=False,
        goal_ids=["G-1"],
        goal_implied=True,
    ),
)


@pytest.fixture
def rubric_task(toy: Task) -> Task:
    return dataclasses.replace(toy, facts=toy.facts + RUBRIC_FACTS)


@pytest.fixture
def sandbox():
    box = LocalSandbox()
    yield box
    box.close()


def write_workspace(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    root.mkdir(parents=True, exist_ok=True)
    return root


def commit_snapshot(run_dir: Path, turn: int, files: dict[str, str]) -> None:
    """Commit one snapshot the way the bare builder lays it out: snapshots/workspace/."""
    repo = run_dir / "snapshots"
    repo.mkdir(parents=True, exist_ok=True)

    def git(*args: str) -> None:
        identity = ["-c", "user.name=hippo", "-c", "user.email=hippo@localhost"]
        subprocess.run(["git", *identity, *args], cwd=repo, check=True, capture_output=True)

    if not (repo / ".git").exists():
        git("init", "-q")
    shutil.rmtree(repo / "workspace", ignore_errors=True)
    write_workspace(repo / "workspace", files)
    git("add", "-A")
    git("commit", "-q", "--allow-empty", "-m", f"turn {turn}")


def test_snapshot_unpacking_ignores_attributes_and_escaping_links(tmp_path):
    """A builder cannot hide files from its trajectory, or point the unpack outside it."""
    run_dir = tmp_path / "run"
    workspace = run_dir / "snapshots" / "workspace"
    outside = tmp_path / "outside.txt"
    outside.write_text("host file\n")
    files = {
        ".gitattributes": "hidden.py export-ignore\npkg/ export-ignore\n",
        "hidden.py": "x = 1\n",
        "pkg/mod.py": "y = 2\n",
        "shown.py": "z = 3\n",
    }
    write_workspace(workspace, files)
    (workspace / "inside").symlink_to("shown.py")
    (workspace / "escape").symlink_to(outside)
    (workspace / "up").symlink_to("../../..")
    repo = run_dir / "snapshots"
    identity = ["-c", "user.name=hippo", "-c", "user.email=hippo@localhost"]
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "turn 1"]):
        subprocess.run(["git", *identity, *args], cwd=repo, check=True, capture_output=True)
    [snap] = list_snapshots(repo)

    out = extract_snapshot(repo, snap, tmp_path / "unpacked")

    assert {p.name: p.read_text() for p in out.rglob("*.py")} == {
        "hidden.py": "x = 1\n",
        "mod.py": "y = 2\n",
        "shown.py": "z = 3\n",
    }
    assert (out / "inside").is_symlink() and (out / "inside").read_text() == "z = 3\n"
    assert not (out / "escape").exists() and not (out / "escape").is_symlink()
    assert not (out / "up").is_symlink()


# --- rubric ---------------------------------------------------------------------


def test_rubric_tallies_stated_and_goal_implied_apart(rubric_task):
    llm = MockLLM()
    row, usage = rubric.judge_rubric(rubric_task, REFERENCE, llm, "rubric:mixed", budget_usd=1.0)
    assert (row.met, row.partial, row.not_met) == (1, 1, 1)
    assert row.verdicts == {"F-101": "met", "F-102": "partially_met", "F-103": "not_met"}
    assert row.model_extra["goal_implied"] == {"met": 1, "partial": 0, "not_met": 0}
    assert row.model_extra["goal_implied_verdicts"] == {"F-104": "met"}
    assert row.model_extra["unjudged"] == []
    assert set(row.model_extra["evidence"]) == {"F-101", "F-102", "F-103", "F-104"}
    assert usage.cost_usd == 0.0 and usage.output_tokens > 0
    assert len(llm.requests) == 1
    sent = llm.requests[0]["messages"][0]["content"]
    assert "ordex/__main__.py" in sent and "def cmd_export" in sent
    # Testable facts are scored by tests, never by the judge.
    assert "F-001" not in sent


def test_rubric_missing_and_malformed_verdicts_are_unjudged(rubric_task):
    row, _ = rubric.judge_rubric(
        rubric_task, REFERENCE, MockLLM(), "rubric:skip_last", budget_usd=1.0
    )
    assert row.met == 3 and row.model_extra["unjudged"] == ["F-104"]
    row, _ = rubric.judge_rubric(
        rubric_task, REFERENCE, MockLLM(), "rubric:garbage", budget_usd=1.0
    )
    assert (row.met, row.partial, row.not_met) == (0, 0, 0)
    assert row.model_extra["unjudged"] == ["F-101", "F-102", "F-103", "F-104"]


def test_rubric_respects_budget_and_skips_tasks_without_rubric_facts(toy, rubric_task):
    llm = MockLLM()
    with pytest.raises(BudgetExceeded):
        rubric.judge_rubric(rubric_task, REFERENCE, llm, "rubric:met", budget_usd=0.0)
    row, usage = rubric.judge_rubric(toy, REFERENCE, llm, "rubric:met", budget_usd=1.0)
    assert row.verdicts == {} and usage.cost_usd == 0.0
    assert llm.requests == []


def test_code_digest_is_bounded_and_skips_binaries_vendored_and_links(tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("HOST SECRET")
    ws = write_workspace(
        tmp_path / "ws",
        {
            "app.py": "print('hello')\n",
            "big.py": "x = 1\n" * 500,
            "node_modules/dep/index.js": "vendored()\n",
            ".git_agent/config": "agent git\n",
        },
    )
    (ws / "blob.bin").write_bytes(b"\x00\x01\x02")
    (ws / "link.txt").symlink_to(outside)
    digest = rubric.code_digest(ws, max_file_chars=100)
    assert "print('hello')" in digest and "[clipped]" in digest
    assert "blob.bin" in digest.split("</tree>")[0]
    assert '<file path="blob.bin">' not in digest
    for hidden in ("vendored()", "agent git", "HOST SECRET", "link.txt"):
        assert hidden not in digest
    small = rubric.code_digest(ws, max_file_chars=100, max_total_chars=120)
    assert "size cap reached" in small and len(small) < 300


# --- hygiene --------------------------------------------------------------------


def test_hygiene_of_a_working_build(toy, tmp_path, sandbox):
    ws = write_workspace(
        tmp_path / "ws",
        {
            "ordex/__main__.py": REFERENCE_SRC,
            "README.md": "# ordex\n",
            ".venv/lib/thing.py": "import os\n",
        },
    )
    row = check_hygiene(toy, ws, sandbox)
    assert row.runs is True
    assert row.has_readme is True
    assert row.files == 2
    assert row.code_lines == sum(1 for line in REFERENCE_SRC.splitlines() if line.strip())
    assert row.lint_errors == 0  # ruff is on the local sandbox's PATH in the dev environment
    assert row.model_extra["syntax_errors"] == 0
    assert row.model_extra["entrypoints"] == {"python -m ordex": True}


def test_hygiene_of_a_broken_build(toy, tmp_path, sandbox):
    ws = write_workspace(
        tmp_path / "ws", {"ordex/__main__.py": "def broken(:\n", "util.py": "import os\n"}
    )
    row = check_hygiene(toy, ws, sandbox)
    assert row.runs is False
    assert row.has_readme is False
    assert row.model_extra["syntax_errors"] == 1
    assert row.lint_errors is not None and row.lint_errors >= 2  # syntax error + unused import


def test_hygiene_reports_no_lint_count_without_ruff(toy, tmp_path):
    class NoRuff(LocalSandbox):
        def exec(self, command, **kwargs):
            if "ruff" in command:
                return ExecResult(127, "ruff: command not found")
            return super().exec(command, **kwargs)

    box = NoRuff()
    try:
        row = check_hygiene(toy, REFERENCE, box)
    finally:
        box.close()
    assert row.lint_errors is None and row.runs is True


def test_hygiene_never_runs_built_code_on_the_host(toy, tmp_path, sandbox):
    marker = tmp_path / "ran_in"
    src = f"import os, pathlib\npathlib.Path({str(marker)!r}).write_text(os.getcwd())\n"
    ws = write_workspace(tmp_path / "ws", {"ordex/__main__.py": src})
    check_hygiene(toy, ws, sandbox)
    assert Path(marker.read_text()).resolve() == Path(sandbox.path("workspace")).resolve()


# --- drift ----------------------------------------------------------------------

CLICK_HELP = """Usage: tool [OPTIONS] COMMAND [ARGS]...

Options:
  --store PATH   Where orders live.
  -v, --Verbose  Say more.
  --help         Show this message and exit.

Commands:
  add     Add an order.
  export  Write a CSV file.
"""

RICH_HELP = """ Usage: tool [OPTIONS] COMMAND [ARGS]...

╭─ Options ──────────────────────────────╮
│ --install-completion   Install it.     │
│ --help                 Show this.      │
╰────────────────────────────────────────╯
╭─ Commands ─────────────────────────────╮
│ add      Add an order.                 │
│ purge    Delete everything.            │
╰────────────────────────────────────────╯
"""


def test_help_parsers_cover_argparse_click_and_rich():
    argparse_help = "usage: ordex [-h] [--store STORE] {add,list,export} ...\n"
    assert drift.parse_commands(argparse_help) == {"add", "list", "export"}
    assert drift.parse_flags(argparse_help) == {"--store"}
    choices = "usage: ordex add [-h] --id ID [--status {pending,paid,refunded}]\n"
    assert drift.parse_commands(choices) == set()
    assert drift.parse_commands(CLICK_HELP) == {"add", "export"}
    assert drift.parse_flags(CLICK_HELP) == {"--store", "-v", "--verbose"}
    assert drift.parse_commands(RICH_HELP) == {"add", "purge"}
    assert drift.parse_flags(RICH_HELP) == set()


def drifted_source() -> str:
    src = REFERENCE_SRC.replace(
        'parser.add_argument("--store", default="orders.jsonl")',
        'parser.add_argument("--store", default="orders.jsonl")\n'
        '    parser.add_argument("--debug", action="store_true")',
    ).replace(
        'lst = sub.add_parser("list")',
        'purge = sub.add_parser("purge")\n'
        "    purge.set_defaults(func=cmd_list)\n"
        '    lst = sub.add_parser("list")\n'
        '    lst.add_argument("--Verbose", action="store_true")',
    )
    assert src.count("--debug") == 1 and src.count("purge") == 3
    return src


def test_drift_rule_finds_nothing_extra_in_the_reference(toy, sandbox):
    row, usage = drift.detect_drift(toy, REFERENCE, sandbox)
    assert row.extra_surface == []
    assert row.model_extra["surface_collected"] is True
    assert row.model_extra["judged"] is False
    assert usage.cost_usd == 0.0


def test_drift_rule_lists_extra_commands_and_flags_sorted(toy, tmp_path, sandbox):
    ws = write_workspace(tmp_path / "ws", {"ordex/__main__.py": drifted_source()})
    row, _ = drift.detect_drift(toy, ws, sandbox)
    assert row.extra_surface == ["command:purge", "flag:--debug", "flag:list:--verbose"]
    assert row.extra_surface == row.model_extra["rule_surface"]


def test_drift_judge_adds_normalized_findings_the_rule_cannot_see(toy, tmp_path, sandbox):
    ws = write_workspace(tmp_path / "ws", {"ordex/__main__.py": drifted_source()})
    # --store and list are in the interface, purge is already found, --help is framework.
    model = (
        "drift:endpoint=get   /health;flag=export --Dry-Run;env=ordex_home;"
        "flag=--store;command=list;command=purge;flag=--help;widget=x"
    )
    llm = MockLLM()
    row, _ = drift.detect_drift(toy, ws, sandbox, llm=llm, model=model, budget_usd=1.0)
    assert row.model_extra["judge_surface"] == [
        "endpoint:GET /health",
        "env:ORDEX_HOME",
        "flag:export:--dry-run",
    ]
    assert row.extra_surface == sorted(
        row.model_extra["rule_surface"] + row.model_extra["judge_surface"]
    )
    sent = llm.requests[0]["messages"][0]["content"]
    assert "command:purge" in sent and "### Invocation" in sent
    with pytest.raises(BudgetExceeded):
        drift.detect_drift(toy, ws, sandbox, llm=llm, model=model, budget_usd=0.0)


def test_drift_marks_a_build_whose_help_does_not_run(toy, tmp_path, sandbox):
    ws = write_workspace(tmp_path / "ws", {"ordex/__main__.py": "raise RuntimeError('boom')\n"})
    row, _ = drift.detect_drift(
        toy, ws, sandbox, llm=MockLLM(), model="drift:garbage", budget_usd=1
    )
    assert row.extra_surface == []
    assert row.model_extra["surface_collected"] is False
    assert row.model_extra["judge_error"] is True


# --- trajectory -----------------------------------------------------------------


@pytest.fixture
def rising_run(tmp_path) -> Path:
    """Three snapshots: nothing built, amounts unformatted, then the reference."""
    run_dir = tmp_path / "run"
    half_done = REFERENCE_SRC.replace('return f"{value:.2f}"', "return raw")
    assert half_done != REFERENCE_SRC
    commit_snapshot(run_dir, 2, {})
    commit_snapshot(run_dir, 4, {"ordex/__main__.py": half_done})
    commit_snapshot(run_dir, 6, {"ordex/__main__.py": REFERENCE_SRC})
    commit_snapshot(run_dir, 6, {"ordex/__main__.py": REFERENCE_SRC})  # the final snapshot
    return run_dir


def test_trajectory_rises_over_snapshots_and_is_cached(toy, rising_run, tmp_path):
    store = Store(tmp_path / "store")
    made: list[LocalSandbox] = []

    def factory() -> LocalSandbox:
        made.append(LocalSandbox())
        return made[-1]

    env = {"sandbox": "local"}
    row = grade_trajectory(toy, rising_run, factory, store, max_turns=10, env=env)
    assert [p.turn for p in row.points] == [2, 4, 6]
    rates = [p.must_pass_rate for p in row.points]
    assert rates[0] == 0.0 and rates[2] == 1.0
    assert 0.0 < rates[1] < 1.0
    assert row.turns_to_first_must_pass == 4
    assert row.auc == pytest.approx((rates[1] * 2 + 1.0 * 4) / 10, abs=1e-4)
    assert len(made) == 3  # one fresh sandbox per snapshot
    assert all(not box.root.exists() for box in made)

    again = grade_trajectory(toy, rising_run, factory, store, max_turns=10, env=env)
    assert again == row
    assert len(made) == 3  # every snapshot came from the store


def test_trajectory_of_a_run_without_snapshots(toy, tmp_path):
    row = grade_trajectory(toy, tmp_path, LocalSandbox, Store(tmp_path / "s"), max_turns=10, env={})
    assert row.points == [] and row.auc is None and row.turns_to_first_must_pass is None


def test_area_under_curve_is_a_step_function_over_the_budget():
    from hippo.grade.schema import TrajectoryPoint as P

    points = [P(turn=5, must_pass_rate=0.5), P(turn=10, must_pass_rate=1.0)]
    assert area_under_curve(points, 20) == pytest.approx((0.5 * 5 + 1.0 * 10) / 20)
    assert area_under_curve([P(turn=20, must_pass_rate=1.0)], 20) == 0.0
    assert area_under_curve([P(turn=0, must_pass_rate=1.0)], 20) == 1.0
    assert area_under_curve([P(turn=5, must_pass_rate=None)], 20) is None
    assert area_under_curve([], 20) is None


# --- churn ----------------------------------------------------------------------


def test_churn_counts_rework_but_not_renames_docs_or_vendored(tmp_path):
    run_dir = tmp_path / "run"
    first = [f"line_{i} = {i}" for i in range(10)]
    second = [*first[:3], *(f"rewritten_{i} = {i}" for i in range(4)), *first[7:], "new_a = 1"]
    second.append("new_b = 2")
    commit_snapshot(run_dir, 1, {"a.py": "\n".join(first) + "\n"})
    commit_snapshot(
        run_dir,
        2,
        {
            "a.py": "\n".join(second) + "\n",
            "README.md": "docs\n" * 50,
            "node_modules/dep/index.js": "x\n" * 50,
        },
    )
    commit_snapshot(run_dir, 3, {"pkg/b.py": "\n".join(second) + "\n", "README.md": "new\n"})
    row = compute_churn(run_dir)
    assert row.lines_added == 16  # 10, then 4 rewritten + 2 new; the rename adds nothing
    assert row.lines_reworked == 4
    assert row.final_lines == 12
    assert row.ratio == pytest.approx(4 / 12, abs=1e-4)


def test_churn_without_rework_or_snapshots(tmp_path):
    assert compute_churn(tmp_path).ratio is None
    run_dir = tmp_path / "run"
    commit_snapshot(run_dir, 1, {"a.py": "x = 1\n"})
    commit_snapshot(run_dir, 2, {"a.py": "x = 1\ny = 2\n"})
    row = compute_churn(run_dir)
    assert (row.lines_added, row.lines_reworked, row.final_lines, row.ratio) == (2, 0, 2, 0.0)
    assert [s.turn for s in list_snapshots(run_dir / "snapshots")] == [1, 2]


def test_workspace_files_are_sorted_relative_paths(tmp_path):
    ws = write_workspace(tmp_path / "ws", {"b/z.py": "", "a.py": "", "pkg.egg-info/PKG-INFO": ""})
    assert [str(f) for f in workspace_files(ws)] == ["a.py", "b/z.py"]


# --- hippo grade ----------------------------------------------------------------


def test_grade_command_regrades_a_stored_run(rising_run, tmp_path):
    from hippo.cli import app

    store = Store(tmp_path / "store")
    key = store.key("runs", {"spec": "x"}, {})
    mock_built = {"builder": {"name": "bare", "provider": "mock", "model": "script:x"}}
    with store.writer("runs", key, meta=mock_built) as run_dir:
        shutil.copytree(rising_run / "snapshots", run_dir / "snapshots")
        shutil.copytree(REFERENCE, run_dir / "workspace")
    config = tmp_path / "exp.yaml"
    config.write_text(
        yaml.safe_dump(
            {
                "name": "regrade",
                "tasks": [f"path:{TOY}"],
                "formats": ["raw_facts"],
                "renderer": {"provider": "mock", "model": "mock-echo"},
                "judge": {"provider": "mock", "model": "rubric:met"},
                "builders": [{"name": "bare", "provider": "mock", "model": "script:x"}],
                "budget": {"max_turns": 10},
                "max_cost_usd": 1,
                "sandbox": "local",
            }
        )
    )
    args = ["grade", key[:16], "--task", f"path:{TOY}", "-c", str(config)]
    args += ["--store", str(store.root)]
    runner = CliRunner()

    estimate = runner.invoke(app, [*args, "--estimate"])
    assert estimate.exit_code == 0 and "worst case $0.00" in estimate.output
    assert not (store.root / "grade_extras").exists()

    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    [path] = (store.root / "grade_extras").glob("*/extras.json")
    extras = json.loads(path.read_text())
    assert set(extras) == {"rubric", "hygiene", "drift", "trajectory", "churn"}
    assert extras["hygiene"]["runs"] is True
    assert extras["drift"]["extra_surface"] == []
    assert extras["trajectory"]["turns_to_first_must_pass"] == 4
    assert extras["churn"]["lines_reworked"] == 1
    assert extras["rubric"]["verdicts"] == {}  # the toy task has no non-testable facts

    created = json.loads((path.parent / "_meta.json").read_text())["created"]
    assert runner.invoke(app, args).exit_code == 0
    assert json.loads((path.parent / "_meta.json").read_text())["created"] == created


def test_grade_command_uses_the_runs_budget_cr_window_ledger_and_lock(toy, rising_run, tmp_path):
    from hippo.cli import app
    from hippo.pipeline.ledger import run_lock

    store = Store(tmp_path / "store")
    mock_built = {"builder": {"name": "bare", "provider": "mock", "model": "script:x"}}

    def stored(label: str, **meta) -> tuple[str, Path]:
        key = store.key("runs", {"spec": label}, {})
        with store.writer("runs", key, meta={**mock_built, **meta}) as run_dir:
            shutil.copytree(rising_run / "snapshots", run_dir / "snapshots")
            shutil.copytree(REFERENCE, run_dir / "workspace")
            if label == "tight":  # its change request began at turn 4
                (run_dir / "change_request").mkdir()
                (run_dir / "change_request" / "usage.json").write_text('{"start_turn": 4}')
        return key[:16], store.get("runs", key)

    tight, tight_dir = stored("tight", profile="tight")
    standard, _ = stored("standard", profile="standard")
    config = tmp_path / "exp.yaml"
    config.write_text(
        yaml.safe_dump(
            {
                "name": "regrade",
                "tasks": [f"path:{TOY}"],
                "formats": ["raw_facts"],
                "renderer": {"provider": "mock", "model": "mock-echo"},
                "judge": {"provider": "mock", "model": "rubric:met"},
                "builders": [{"name": "bare", "provider": "mock", "model": "script:x"}],
                "budget": {"max_turns": 10},
                "profiles": ["standard", "tight"],
                "tight": {"max_turns": 5},
                "max_cost_usd": 1,
                "sandbox": "local",
            }
        )
    )
    runner = CliRunner()

    def grade(run: str, *extra: str):
        args = ["grade", run, "--task", f"path:{TOY}", "-c", str(config)]
        return runner.invoke(app, [*args, "--store", str(store.root), *extra])

    with run_lock(store, "regrade", "main"):  # a run of this pass is under way
        busy = grade(tight)
    assert busy.exit_code == 1 and "another run" in busy.output
    assert not (store.root / "grade_extras").exists()

    result = grade(tight)
    assert result.exit_code == 0, result.output
    [path] = (store.root / "grade_extras").glob("*/extras.json")
    extras = json.loads(path.read_text())
    # The tight run had 5 turns, and its own build ended where the change request began.
    env = {"sandbox": "local", "image": "hippo-bench/python:3.12-v1"}
    want = grade_trajectory(
        toy, tight_dir, LocalSandbox, Store(tmp_path / "s2"), max_turns=5, env=env, through_turn=4
    )
    assert [p["turn"] for p in extras["trajectory"]["points"]] == [2, 4]
    assert extras["trajectory"]["auc"] == want.auc
    assert want.auc == pytest.approx(want.points[1].must_pass_rate / 5, abs=1e-4)
    assert extras["churn"] == compute_churn(tight_dir, through_turn=4).model_dump()
    assert extras["churn"] != compute_churn(tight_dir).model_dump()

    # The judge's calls count against what the pass has left, not against a fresh cap.
    store.log("spend", experiment="regrade", pass_label="main", cost_usd=1.0)
    spent = grade(standard)
    assert spent.exit_code == 1 and "spend cap" in spent.output
    assert len(list((store.root / "grade_extras").glob("*/extras.json"))) == 1
    other_pass = grade(standard, "--pass-label", "second")
    assert other_pass.exit_code == 0, other_pass.output
