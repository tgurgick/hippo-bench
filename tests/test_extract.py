import json
import re
from pathlib import Path

import pytest
from conftest import TOY
from test_ingest import make_repo, source
from typer.testing import CliRunner

from hippo.cli import app
from hippo.extract import stage
from hippo.extract.agent import TOOLS, Draft, _apply
from hippo.extract.checks import check_extraction
from hippo.extract.config import ExtractConfig
from hippo.extract.table import FACT_COLS, parse_review
from hippo.extract.tools import ToolError, grep, list_dir, read_file
from hippo.llm.base import ToolCall
from hippo.llm.mock import MockLLM
from hippo.sources.base import read_meta
from hippo.store import Store
from hippo.tasks import load_task, resolve_task

IMPLIED = {"F-012", "F-013"}


def config(judge: str | None = "verdict:yes") -> ExtractConfig:
    data = {
        "extractor": {"provider": "mock", "model": f"extract:{TOY}"},
        "max_cost_usd": 5,
        "budget": {"max_turns": 10, "max_cost_usd": 5},
    }
    if judge:
        data["judge"] = {"provider": "mock", "model": judge}
    return ExtractConfig.model_validate(data)


@pytest.fixture
def task_root(tmp_path) -> Path:
    repo, commit = make_repo(tmp_path)
    return source(repo, commit).ingest(tmp_path / "tasks")


@pytest.fixture
def store(tmp_path) -> Store:
    return Store(tmp_path / "artifacts")


def extract_to_review(task_root: Path, store: Store, cfg: ExtractConfig) -> Path:
    key = stage.run_extract_stage(task_root, cfg, store, echo=lambda _: None)
    return stage.write_review(task_root, store, key)


def edit_rows(path: Path, fn) -> None:
    """Apply ``fn(cells: dict) -> dict | None`` to every row of the Facts table."""
    head, facts = path.read_text().split("## Facts")
    out = []
    for line in facts.splitlines():
        cells = [c.strip() for c in re.split(r"(?<!\\)\|", line.strip())[1:-1]]
        if len(cells) == len(FACT_COLS) and cells[1].startswith("F-"):
            row = fn(dict(zip(FACT_COLS, cells, strict=True)))
            line = "| " + " | ".join(row.values()) + " |"
        out.append(line)
    path.write_text(head + "## Facts" + "\n".join(out) + "\n")


def human_verdicts(path: Path, r2: str = "yes", r1: str | None = None) -> None:
    def fn(row):
        if row["candidate"] == "yes":
            row["r2"] = r2
            if r1 is not None:
                row["r1"] = r1
        return row

    edit_rows(path, fn)


# --- read-only tools ---------------------------------------------------------------


def test_extractor_tools_are_read_only_and_confined(task_root, tmp_path):
    assert list_dir(task_root) == "reference/\ntests/"
    assert "test_ordex.py" in list_dir(task_root, "tests")
    assert "def " in read_file(task_root, "reference/ordex/__main__.py")
    assert "test_ordex.py" in grep(task_root, r"def test_")
    secret = tmp_path / "secret.txt"
    secret.write_text("key")
    (task_root / "reference" / "link").symlink_to(secret)
    for bad in ("task.yaml", "../", "reference/../task.yaml", "/etc/passwd", "reference/link"):
        with pytest.raises(ToolError):
            read_file(task_root, bad)
    names = {t["name"] for t in TOOLS}
    assert names == {
        "list_dir", "read_file", "grep", "set_goals", "add_facts", "remove_facts", "finish",
    }  # fmt: skip


def test_extractor_cannot_set_goal_implied_itself(task_root):
    draft = Draft()
    fact = json.loads((TOY / "facts.jsonl").read_text().splitlines()[11])
    assert fact["goal_implied"] is True
    out, is_error, _ = _apply(draft, task_root, [], ToolCall("1", "add_facts", {"facts": [fact]}))
    assert is_error and "goal_implied_candidate" in out and not draft.facts


def test_finish_reports_failed_checks_to_the_agent(task_root):
    draft = Draft()
    out, is_error, clean = _apply(
        draft, task_root, ["test_a.py::test_a"], ToolCall("1", "finish", {})
    )
    assert is_error and not clean
    assert "1-3 goals" in out and "0% of hidden tests" in out


# --- checks ------------------------------------------------------------------------


def test_checks_catch_straddling_tests_and_low_coverage(toy):
    facts = list(toy.facts)
    tests = sorted({t for f in facts for t in f.test_ids})
    ok = check_extraction(list(toy.goals), facts, IMPLIED, tests)
    assert ok.ok and ok.coverage == 1.0

    shared = next(f for f in facts if f.id == "F-003").test_ids[0]
    straddle = [
        f.model_copy(update={"test_ids": [*f.test_ids, shared]}) if f.id == "F-012" else f
        for f in facts
    ]
    report = check_extraction(list(toy.goals), straddle, IMPLIED, tests)
    assert any("both goal-implied and other facts" in p for p in report.problems)

    report = check_extraction(list(toy.goals), facts, IMPLIED, [*tests, "t.py::a", "t.py::b"])
    assert any("95%" in p for p in report.problems)
    assert report.unmapped_tests == ["t.py::a", "t.py::b"]

    report = check_extraction(list(toy.goals), facts, IMPLIED | {"F-001"}, tests)
    assert any("interface facts are never goal-implied" in p for p in report.problems)


# --- the full flow -----------------------------------------------------------------


def test_extract_review_approve_end_to_end(task_root, store):
    path = extract_to_review(task_root, store, config())
    assert not (task_root / "facts.jsonl").exists()
    with pytest.raises(ValueError, match="no approved facts"):
        resolve_task("repo:ordex", task_root.parent)

    with pytest.raises(stage.ApproveError, match="needs yes or no in r1 and r2"):
        stage.approve(task_root, store)
    assert not (task_root / "facts.jsonl").exists()  # nothing is published on failure

    human_verdicts(path)
    result = stage.approve(task_root, store)
    assert (result.facts, result.goal_implied) == (13, 2)

    task = resolve_task("repo:ordex", task_root.parent)
    assert {f.id for f in task.facts if f.goal_implied} == IMPLIED
    assert IMPLIED.isdisjoint(f.id for f in task.spec_inputs().facts)
    assert read_meta(task_root).facts_approved is True
    interface = (task_root / "interface.md").read_text()
    for f in task.facts:
        assert (f.statement in interface) == (f.category == "interface")
    log = json.loads((task_root / "goal_implied_review.json").read_text())
    assert set(log) == IMPLIED
    assert log["F-012"]["r1"] == {"by": "judge", "agree": True}
    assert log["F-012"]["r2"] == {"by": "human", "agree": True}
    assert json.loads((task_root / "coverage_gaps.json").read_text())["unmapped_tests"] == []
    # The approved inventory matches the hand-written fixture it was replayed from.
    assert [f.model_dump() for f in task.facts] == [f.model_dump() for f in load_task(TOY).facts]


def test_extraction_is_resumable(task_root, store):
    calls = []

    def factory(provider):
        calls.append(provider)
        return MockLLM()

    key1 = stage.run_extract_stage(task_root, config(), store, llm_factory=factory, echo=print)
    n = len(calls)
    key2 = stage.run_extract_stage(task_root, config(), store, llm_factory=factory, echo=print)
    assert key1 == key2 and len(calls) == n


def test_a_provider_failure_stores_no_extraction(task_root, store):
    """A transport error is not an extraction: nothing is stored, so a re-run retries."""

    class Down:
        def complete(self, **_: object) -> None:
            raise ConnectionError("provider unreachable")

    cfg = config()
    with pytest.raises(ConnectionError):
        stage.run_extract_stage(task_root, cfg, store, llm_factory=lambda _: Down(), echo=print)
    assert not store.exists(stage.STAGE, stage.extract_key(store, task_root, cfg))


def test_a_fact_is_goal_implied_only_if_both_reviewers_agree(task_root, store):
    path = extract_to_review(task_root, store, config())

    def fn(row):
        if row["candidate"] == "yes":
            row["r2"] = "yes" if row["id"] == "F-012" else "no"
        return row

    edit_rows(path, fn)
    stage.approve(task_root, store)
    task = load_task(task_root)
    assert {f.id for f in task.facts if f.goal_implied} == {"F-012"}
    log = json.loads((task_root / "goal_implied_review.json").read_text())
    assert log["F-013"]["agreed"] is False


def test_the_judge_verdict_cannot_be_overwritten(task_root, store):
    path = extract_to_review(task_root, store, config())
    human_verdicts(path, r1="no")
    with pytest.raises(stage.ApproveError, match="r1 is the judge's verdict"):
        stage.approve(task_root, store)


def test_judge_disagreement_blocks_goal_implied_and_flags_interface(task_root, store):
    path = extract_to_review(task_root, store, config(judge="verdict:no"))
    assert "the judge reads F-001 as behavior" in path.read_text()
    human_verdicts(path)
    with pytest.raises(stage.ApproveError, match="reads this interface fact as behavior"):
        stage.approve(task_root, store)


def test_without_a_judge_two_people_review_and_confirm_the_interface(task_root, store):
    path = extract_to_review(task_root, store, config(judge=None))
    human_verdicts(path, r1="yes")
    with pytest.raises(stage.ApproveError, match="interface-checked"):
        stage.approve(task_root, store)
    path.write_text(path.read_text().replace("- [ ] interface-checked", "- [x] interface-checked"))
    assert stage.approve(task_root, store).goal_implied == 2
    log = json.loads((task_root / "goal_implied_review.json").read_text())
    assert log["F-013"]["r1"]["by"] == "human"


def test_deleting_a_fact_that_leaves_tests_unmapped_fails_approval(task_root, store):
    path = extract_to_review(task_root, store, config())

    def fn(row):
        if row["id"] in ("F-012", "F-013"):
            row["action"] = "delete"
        return row

    edit_rows(path, fn)
    with pytest.raises(stage.ApproveError, match="95%"):
        stage.approve(task_root, store)


def test_review_table_round_trips_edits_and_pipes(task_root, store):
    path = extract_to_review(task_root, store, config())

    def fn(row):
        if row["id"] == "F-004":
            row["statement"] = "Prints a \\| b<br>on two lines."
        return row

    edit_rows(path, fn)
    table = parse_review(path.read_text())
    row = next(r for r in table.rows if r.id == "F-004")
    assert row.statement == "Prints a | b\non two lines."
    assert len(table.rows) == 13 and len(table.goals) == 2
    assert [r.id for r in table.rows if r.candidate] == sorted(IMPLIED)
    assert not table.interface_checked


def test_a_stale_review_file_is_not_overwritten(task_root, store):
    path = extract_to_review(task_root, store, config())
    path.write_text(path.read_text() + "\nmy notes\n")
    extract_to_review(task_root, store, config())
    assert "my notes" in path.read_text()
    with pytest.raises(FileExistsError):
        extract_to_review(task_root, store, config(judge=None))


def test_judge_must_be_independent_and_within_the_cap():
    base = {"extractor": {"provider": "anthropic", "model": "claude-sonnet-5-5"}, "max_cost_usd": 9}
    with pytest.raises(ValueError, match="different provider"):
        ExtractConfig.model_validate(
            {**base, "judge": {"provider": "anthropic", "model": "claude-opus-5-5"}}
        )
    with pytest.raises(ValueError, match="cannot exceed"):
        ExtractConfig.model_validate({**base, "budget": {"max_cost_usd": 10}})
    assert ExtractConfig.model_validate(base).worst_case_usd() == 9
    assert config().worst_case_usd() == 0


def test_cli_extract_estimate_then_review_then_approve(task_root, store, tmp_path):
    cfg = tmp_path / "extract.yaml"
    cfg.write_text(json.dumps(config().model_dump(mode="json")))
    common = ["--tasks-dir", str(task_root.parent), "--store", str(store.root)]
    runner = CliRunner()
    est = runner.invoke(app, ["extract", "ordex", "-c", str(cfg), "--estimate", *common])
    assert est.exit_code == 0 and "worst case $0.00" in est.output
    assert not (task_root / "facts_review.md").exists()
    rev = runner.invoke(app, ["extract", "ordex", "-c", str(cfg), "--review", *common])
    assert rev.exit_code == 0, rev.output
    bad = runner.invoke(app, ["extract", "ordex", "--approve", *common])
    assert bad.exit_code == 1 and "not approved" in bad.output
    human_verdicts(task_root / "facts_review.md")
    ok = runner.invoke(app, ["extract", "ordex", "--approve", *common])
    assert ok.exit_code == 0 and "13 facts, 2 goal-implied" in ok.output
