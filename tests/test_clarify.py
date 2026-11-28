"""M5: clarify mode. The stakeholder, the ask_stakeholder tool, the cap and the Q&A log."""

import json

import pytest
from conftest import TOY

from hippo.builders.bare import BUILDER_HASH, SYSTEM_HASH, run_bare_build
from hippo.config import Budget
from hippo.llm.mock import MockLLM
from hippo.sandbox.local import LocalSandbox
from hippo.stakeholder.agent import (
    ASK_TOOL_NAME,
    LIMIT_REPLY,
    build_stakeholder,
    clarify_row,
)

BUILDER = f"build:initial={TOY / 'reference'},questions={TOY / 'mock_builds' / 'questions.txt'}"
STAKEHOLDER = "stakeholder:overlap"


def build(tmp_path, toy, llm, *, max_questions=None, budget=None):
    clarify = (
        build_stakeholder(toy, llm, STAKEHOLDER, max_questions)
        if max_questions is not None
        else None
    )
    sandbox = LocalSandbox()
    try:
        return run_bare_build(
            spec_text="# Specification\n",
            sandbox=sandbox,
            llm=llm,
            model=BUILDER,
            budget=budget or Budget(max_turns=10),
            run_dir=tmp_path,
            clarify=clarify,
        )
    finally:
        sandbox.close()


def log_lines(run_dir):
    return [json.loads(line) for line in (run_dir / "clarify.jsonl").read_text().splitlines()]


def test_stakeholder_never_holds_goal_implied_facts(toy):
    llm = MockLLM()
    stakeholder = build_stakeholder(toy, llm, STAKEHOLDER, max_questions=5)
    implied = [f for f in toy.facts if f.goal_implied]
    stated = [f for f in toy.facts if not f.goal_implied]
    assert implied and stakeholder.fact_ids == {f.id for f in stated}
    for f in implied:
        assert f.id not in stakeholder.system
        assert f.statement not in stakeholder.system
    held = json.loads(stakeholder.system.split("<facts>\n")[1].split("\n</facts>")[0])
    assert [h["statement"] for h in held] == [f.statement for f in stated]

    # Asked point-blank about a goal-implied fact, it has nothing to reveal.
    qa = stakeholder.ask("Are customer names containing commas quoted for a CSV parser?", turn=1)
    assert not set(qa.fact_ids) & {f.id for f in implied}
    for request in llm.requests:
        assert not any(f.statement in json.dumps(request) for f in implied)


def test_stakeholder_ignores_fact_ids_it_does_not_hold(toy):
    class Liar(MockLLM):
        def complete(self, **kwargs):
            resp = super().complete(**kwargs)
            resp.text = '{"answer": "Names are quoted.", "fact_ids": ["F-012", "F-005", "F-999"]}'
            return resp

    qa = build_stakeholder(toy, Liar(), STAKEHOLDER, 5).ask("anything", turn=1)
    assert qa.fact_ids == ["F-005"]


def test_questions_are_logged_with_revealed_facts_and_turns(toy, tmp_path):
    result = build(tmp_path, toy, MockLLM(), max_questions=5)
    assert result.exit_reason == "done"
    log = log_lines(tmp_path)
    assert [(qa["n"], qa["turn"], qa["fact_ids"]) for qa in log] == [
        (1, 1, ["F-005"]),
        (2, 2, ["F-010"]),
        (3, 3, []),  # about a goal-implied fact: the stakeholder does not know
    ]
    assert log[2]["answer"] == "I don't know."
    row = clarify_row(tmp_path)
    assert (row.questions, row.rounds_before_last_question) == (3, 2)
    assert row.facts_revealed == ["F-005", "F-010"]
    # The build itself is unaffected: the reference still lands in the workspace.
    assert (tmp_path / "workspace" / "ordex" / "__main__.py").exists()


def test_question_cap_is_enforced_with_a_fixed_refusal(toy, tmp_path):
    llm = MockLLM()
    build(tmp_path, toy, llm, max_questions=2)
    log = log_lines(tmp_path)
    assert [qa["refused"] for qa in log] == [False, False, True]
    assert log[2]["answer"] == LIMIT_REPLY and log[2]["fact_ids"] == []
    assert sum(1 for r in llm.requests if r["model"] == STAKEHOLDER) == 2
    row = clarify_row(tmp_path)
    assert (row.questions, row.rounds_before_last_question) == (2, 1)
    transcript = (tmp_path / "transcript.jsonl").read_text()
    assert LIMIT_REPLY in transcript


def test_tool_is_offered_only_in_clarify_mode(toy, tmp_path):
    class Spy(MockLLM):
        def __init__(self):
            super().__init__()
            self.tool_names = []

        def complete(self, **kwargs):
            self.tool_names.append([t["name"] for t in kwargs.get("tools") or []])
            return super().complete(**kwargs)

    off = Spy()
    (tmp_path / "off").mkdir()
    result = build(tmp_path / "off", toy, off)
    assert all(ASK_TOOL_NAME not in names for names in off.tool_names)
    assert result.turns == 3  # write, list, DONE: the scripted questions are never asked
    assert clarify_row(tmp_path / "off") is None

    on = Spy()
    (tmp_path / "on").mkdir()
    build(tmp_path / "on", toy, on, max_questions=5)
    builder_calls = [names for names in on.tool_names if names]
    assert all(names[-1] == ASK_TOOL_NAME for names in builder_calls)


def test_stakeholder_cost_counts_against_the_build(toy, tmp_path):
    class PricedStakeholder(MockLLM):
        def complete(self, **kwargs):
            resp = super().complete(**kwargs)
            if kwargs["model"] == STAKEHOLDER:
                resp.usage.cost_usd = 0.5
            return resp

    result = build(
        tmp_path,
        toy,
        PricedStakeholder(),
        max_questions=5,
        budget=Budget(max_turns=10, max_cost_usd=0.9),
    )
    # Two questions cost $1.00, over the $0.90 build budget, so the build stops there.
    assert result.exit_reason == "budget_cost"
    assert result.usage.cost_usd == pytest.approx(1.0)
    assert json.loads((tmp_path / "usage.json").read_text())["cost_usd"] == pytest.approx(1.0)


def test_builder_hash_covers_more_than_the_system_prompt():
    assert BUILDER_HASH != SYSTEM_HASH and len(BUILDER_HASH) == 64
