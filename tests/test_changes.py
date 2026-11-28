"""M5: change requests. Validation on the reference, the CR phase, its grade, drafting."""

import json
import shutil
import subprocess

import pytest
from conftest import TOY
from typer.testing import CliRunner

from hippo.builders.bare import run_bare_build
from hippo.changes.apply import grading_hash, superseded_tests
from hippo.changes.draft import DRAFTS_DIR, DraftError, draft_change_request, draft_prompt
from hippo.changes.grade import grade_change_request
from hippo.changes.model import list_change_requests, load_change_request
from hippo.changes.phase import cr_phase
from hippo.changes.validate import check_change_request, validate_change_request
from hippo.config import Budget
from hippo.grade.grader import grade_workspace
from hippo.llm.mock import MockLLM
from hippo.sandbox.local import LocalSandbox
from hippo.tasks import load_task

CR1 = TOY / "changes" / "cr1"
HASTY = TOY / "mock_builds" / "cr1_hasty"
REMOVED = "test_ordex.py::test_export_empty_store"


@pytest.fixture
def cr1():
    return load_change_request(CR1)


def in_sandbox(fn, *args):
    sandbox = LocalSandbox()
    try:
        return fn(*args, sandbox)
    finally:
        sandbox.close()


def build_with_cr(toy, cr, run_dir, cr_script, *, budget=None, initial=None):
    sandbox = LocalSandbox()
    try:
        return run_bare_build(
            spec_text="# Specification\n",
            sandbox=sandbox,
            llm=MockLLM(),
            model=f"build:initial={initial or toy.reference_dir},cr={cr_script}",
            budget=budget or Budget(max_turns=10),
            run_dir=run_dir,
            snapshot_every=1,
            change_request=cr_phase(cr, Budget(max_turns=5)),
        )
    finally:
        sandbox.close()


def test_toy_change_request_is_well_formed(toy, cr1):
    assert [c.id for c in list_change_requests(TOY)] == ["cr1"]
    assert check_change_request(toy, cr1) == []
    assert superseded_tests(toy, cr1) == {REMOVED}
    assert len(grading_hash(cr1)) == 64


def test_change_request_validates_on_the_reference(toy, cr1):
    report = in_sandbox(validate_change_request, toy, cr1)
    assert report["ok"], report
    assert report["cr_tests"] == 7


def test_change_request_without_its_overlay_fails_validation(toy, tmp_path):
    shutil.copytree(CR1, tmp_path / "cr1")
    shutil.rmtree(tmp_path / "cr1" / "reference_overlay")
    report = in_sandbox(validate_change_request, toy, load_change_request(tmp_path / "cr1"))
    assert not report["ok"]
    assert "test_ordex_cr1.py::test_empty_export_fails" in report["cr_tests_not_passing"]


def test_malformed_change_request_is_reported_without_running(toy, tmp_path):
    shutil.copytree(CR1, tmp_path / "cr1")
    meta = tmp_path / "cr1" / "cr.yaml"
    meta.write_text(meta.read_text().replace("F-014]", "F-099]").replace(REMOVED, "t.py::nope"))
    problems = check_change_request(toy, load_change_request(tmp_path / "cr1"))
    assert any("F-099" in p for p in problems)
    assert any("F-014 is in facts.jsonl" in p for p in problems)
    assert any("t.py::nope" in p for p in problems)


def test_cr_phase_end_to_end_with_a_hasty_change(toy, cr1, tmp_path):
    result = build_with_cr(toy, cr1, tmp_path, HASTY)
    assert (result.exit_reason, result.turns) == ("done", 3)
    assert (result.change_request.exit_reason, result.change_request.turns) == ("done", 2)

    # workspace/ and usage.json are the initial build; the CR has its own of each.
    before_src = (tmp_path / "workspace" / "ordex" / "__main__.py").read_text()
    after_src = (tmp_path / "change_request" / "workspace" / "ordex" / "__main__.py").read_text()
    assert "cancelled" not in before_src and "cancelled" in after_src
    assert json.loads((tmp_path / "usage.json").read_text())["turns"] == 3
    cr_usage = json.loads((tmp_path / "change_request" / "usage.json").read_text())
    assert (cr_usage["id"], cr_usage["turns"], cr_usage["start_turn"]) == ("cr1", 2, 3)

    # Snapshots carry on through the CR phase in the same host-side repo.
    log = subprocess.run(
        ["git", "log", "--format=%s"], cwd=tmp_path / "snapshots", capture_output=True, text=True
    )
    assert log.stdout.split("\n")[0] == "turn 5"

    # The builder is shown the CR's text and turn limit, never its tests or facts.
    transcript = (tmp_path / "transcript.jsonl").read_text()
    assert "nothing to export" in transcript and "at most 5 more turns" in transcript
    assert "test_ordex_cr1" not in transcript and "F-014" not in transcript

    before = in_sandbox(grade_workspace, toy, tmp_path / "workspace")
    assert set(before.values()) == {"pass"}
    row = in_sandbox(grade_change_request, toy, cr1, tmp_path, before)
    extra = row.model_extra
    assert extra["fact_outcomes"] == {"F-005": "pass", "F-010": "fail", "F-014": "pass"}
    assert row.pass_rate == pytest.approx(2 / 3, abs=1e-3)
    # The hasty build reworded the export message. The removed test is not a regression.
    assert extra["regressed_tests"] == [
        "test_ordex.py::test_export_prints_count",
        "test_ordex.py::test_export_status_filter",
    ]
    assert (extra["regressions"], extra["eligible_tests"]) == (2, len(before) - 1)
    assert row.regression_rate == pytest.approx(2 / (len(before) - 1), abs=1e-3)
    assert (row.id, row.turns, row.cost_usd, row.churn) == ("cr1", 2, 0.0, None)
    assert "composite" not in row.model_dump_json()


def test_cr_phase_with_the_reference_change_passes_cleanly(toy, cr1, tmp_path):
    build_with_cr(toy, cr1, tmp_path, cr1.overlay_dir)
    before = in_sandbox(grade_workspace, toy, tmp_path / "workspace")
    row = in_sandbox(grade_change_request, toy, cr1, tmp_path, before)
    assert (row.pass_rate, row.regression_rate) == (1.0, 0.0)


def test_cr_phase_follows_a_build_that_ran_out_of_turns(toy, cr1, tmp_path):
    result = build_with_cr(toy, cr1, tmp_path, HASTY, budget=Budget(max_turns=1))
    assert (result.exit_reason, result.turns) == ("budget_turns", 1)
    # The CR text joins the pending tool results, so roles still alternate.
    assert (result.change_request.exit_reason, result.change_request.turns) == ("done", 2)
    assert json.loads((tmp_path / "change_request" / "usage.json").read_text())["start_turn"] == 1


def test_cr_phase_is_skipped_after_a_refusal(toy, cr1, tmp_path):
    class Refuser(MockLLM):
        def complete(self, **kwargs):
            resp = super().complete(**kwargs)
            resp.stop_reason = "refusal"
            return resp

    sandbox = LocalSandbox()
    try:
        result = run_bare_build(
            spec_text="# Specification\n",
            sandbox=sandbox,
            llm=Refuser(),
            model=f"build:initial={toy.reference_dir},cr={HASTY}",
            budget=Budget(max_turns=10),
            run_dir=tmp_path,
            change_request=cr_phase(cr1, Budget(max_turns=5)),
        )
    finally:
        sandbox.close()
    assert result.exit_reason == "error"
    assert (result.change_request.exit_reason, result.change_request.turns) == ("skipped", 0)
    assert (tmp_path / "change_request" / "workspace").is_dir()


@pytest.fixture
def toy_copy(tmp_path):
    root = tmp_path / "tasks" / "toy_task"
    shutil.copytree(TOY, root)
    return load_task(root)


def test_draft_prompt_holds_no_goal_implied_material(toy):
    prompt = draft_prompt(toy)
    for f in toy.facts:
        if f.goal_implied:
            assert f.statement not in prompt and f.id not in prompt
            for t in f.test_ids:
                assert t.split("::")[1] not in prompt
    assert "def test_export_status_filter" in prompt  # stated tests are kept as examples


def test_draft_writes_a_directory_for_a_person_to_edit(toy_copy):
    result = draft_change_request(toy_copy, "cr2", MockLLM(), "mock", f"crdraft:{CR1}", 1.0)
    assert result.path == toy_copy.root / DRAFTS_DIR / "cr2"
    draft = load_change_request(result.path)
    original = load_change_request(CR1)
    assert (draft.id, draft.text, draft.facts) == ("cr2", original.text, original.facts)
    assert draft.meta.removed_test_ids == [REMOVED]
    assert (result.path / "tests" / "test_ordex_cr1.py").exists()
    # A draft is not a change request until a person moves it into changes/.
    assert [c.id for c in list_change_requests(toy_copy.root)] == ["cr1"]
    with pytest.raises(DraftError, match="already exists"):
        draft_change_request(toy_copy, "cr2", MockLLM(), "mock", f"crdraft:{CR1}", 1.0)


def test_draft_rejects_unsafe_test_file_names_and_overspend(toy_copy):
    class Escaper(MockLLM):
        def complete(self, **kwargs):
            resp = super().complete(**kwargs)
            reply = json.loads(resp.text)
            reply["tests"] = {"../../evil.py": "x = 1"}
            resp.text = json.dumps(reply)
            return resp

    with pytest.raises(DraftError, match="test file name"):
        draft_change_request(toy_copy, "cr3", Escaper(), "mock", f"crdraft:{CR1}", 1.0)
    assert not (toy_copy.root / DRAFTS_DIR / "cr3").exists()
    with pytest.raises(DraftError, match="over the"):
        draft_change_request(toy_copy, "cr3", MockLLM(), "anthropic", "claude-opus-5-5", 0.01)
    with pytest.raises(KeyError, match="no price on file"):
        draft_change_request(toy_copy, "cr3", MockLLM(), "anthropic", "unpriced-model", 1.0)


def test_change_draft_command_estimates_then_drafts(toy_copy, tmp_path):
    from hippo.cli import app

    base = [
        "change",
        "draft",
        "toy_task",
        "--cr",
        "cr2",
        "--provider",
        "mock",
        "--model",
        f"crdraft:{CR1}",
        "--tasks-dir",
        str(toy_copy.root.parent),
        "--store",
        str(tmp_path / "artifacts"),
    ]
    runner = CliRunner()
    estimate = runner.invoke(app, [*base, "--estimate"])
    assert estimate.exit_code == 0 and "worst case $0.00" in estimate.output
    assert not (toy_copy.root / DRAFTS_DIR).exists()
    done = runner.invoke(app, base)
    assert done.exit_code == 0, done.output
    assert (toy_copy.root / DRAFTS_DIR / "cr2" / "cr.yaml").exists()
