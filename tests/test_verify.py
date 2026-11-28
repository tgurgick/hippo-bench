"""The fidelity judge, gate, leak check, re-render loop and spot-check (SPEC §3.5)."""

import json
from typing import Any

import pytest
from conftest import REPO, TOY
from typer.testing import CliRunner

from hippo.config import Fidelity, ModelRef, dump_config
from hippo.llm.base import LLMResponse, Usage
from hippo.llm.mock import MockLLM, make_response
from hippo.llm.mocks import fidelity as fidelity_mock
from hippo.render import load_format
from hippo.store import Store, hash_text
from hippo.verify import (
    JUDGE_PROMPT_HASH,
    BudgetExceeded,
    FactVerdict,
    JudgeReplyError,
    build_feedback,
    build_report,
    judge_spec,
    render_verified_to_store,
    render_with_fidelity,
    spot_check_sample,
    verify_worst_case_usd,
)
from hippo.verify.gate import GENERIC_LEAK_FEEDBACK
from hippo.verify.judge import JUDGE_PROMPT

FORMATS_DIR = REPO / "formats"
LLM_FORMATS = [
    "prfaq",
    "classic_prd",
    "ai_prd",
    "example_spec",
    "eval_first",
    "shapeup_pitch",
    "design_doc",
    "hybrid",
]
MOCK = ModelRef(provider="mock", model="mock-echo")
LITERAL = ModelRef(provider="mock", model="fidelity:literal")


def _withheld(task):
    return [f for f in task.facts if f.goal_implied]


def _run(task, fmt="classic_prd", render_model="mock-echo", judge_model="fidelity:literal", **kw):
    render_llm, judge_llm = MockLLM(), MockLLM()
    result = render_with_fidelity(
        task.spec_inputs(),
        _withheld(task),
        load_format(FORMATS_DIR, fmt),
        render_llm,
        render_model,
        judge_llm,
        judge_model,
        **kw,
    )
    return result, render_llm, judge_llm


def _assert_no_withheld_fact(task, requests: list[dict[str, Any]]) -> None:
    seen = "".join(str(r) for r in requests)
    for fact in _withheld(task):
        assert fact.statement not in seen
        assert fact.id not in seen


def _verdict(fact_id, verdict, priority="must", implied=False, **kw) -> FactVerdict:
    return FactVerdict(
        fact_id=fact_id, priority=priority, goal_implied=implied, verdict=verdict, **kw
    )


# --- the gate -------------------------------------------------------------------------


def test_gate_passes_when_every_must_is_present_and_nothing_else_is_wrong():
    report = build_report(
        [
            _verdict("F-1", "present"),
            _verdict("F-2", "partially_present", priority="should"),
            _verdict("F-3", "absent", priority="could"),
            _verdict("F-9", "absent", implied=True),
        ]
    )
    assert report.gate_passed and report.failures == [] and report.leaks == []
    assert report.coverage == round(1 / 3, 4)  # stated facts only
    assert report.counts == {
        "present": 1,
        "partially_present": 1,
        "absent": 1,
        "contradicted": 0,
    }


@pytest.mark.parametrize(
    "verdict",
    [
        _verdict("F-1", "partially_present"),
        _verdict("F-1", "absent"),
        _verdict("F-1", "contradicted", priority="could"),
        _verdict("F-9", "present", implied=True),
        _verdict("F-9", "partially_present", implied=True, priority="should"),
        _verdict("F-9", "contradicted", implied=True),
    ],
)
def test_gate_fails(verdict):
    report = build_report([_verdict("F-0", "present"), verdict])
    assert not report.gate_passed
    assert report.failures and report.failures[0].startswith(verdict.fact_id)
    leaked = verdict.goal_implied and verdict.verdict != "contradicted"
    assert report.leaks == (["F-9"] if leaked else [])


# --- the judge ------------------------------------------------------------------------


def test_judge_checks_withheld_facts_in_their_own_call(toy):
    llm = MockLLM()
    spec = "\n".join(f.statement for f in toy.spec_inputs().facts)
    usage = Usage()
    report = judge_spec(
        spec, toy.spec_inputs().facts, _withheld(toy), llm, "fidelity:literal", usage, 1.0
    )
    assert report.gate_passed and report.coverage == 1.0
    assert len(report.verdicts) == len(toy.facts)
    assert all(v.quote_in_spec for v in report.verdicts if not v.goal_implied)
    assert [r["system"] for r in llm.requests] == [JUDGE_PROMPT, JUDGE_PROMPT]
    stated_call, leak_call = (r["messages"][0]["content"] for r in llm.requests)
    for fact in _withheld(toy):
        assert fact.id not in stated_call and fact.statement not in stated_call
        assert fact.statement in leak_call
    assert JUDGE_PROMPT_HASH == hash_text(JUDGE_PROMPT)


def test_judge_refuses_misfiled_facts(toy):
    with pytest.raises(ValueError, match="goal-implied"):
        judge_spec("spec", toy.facts, [], MockLLM(), "fidelity:literal", Usage(), 1.0)


class ScriptedJudge:
    """A judge that returns canned text first, then defers to the literal mock."""

    def __init__(self, canned: list[str], cost_usd: float = 0.0) -> None:
        self.canned = list(canned)
        self.cost_usd = cost_usd
        self.calls = 0

    def complete(self, *, model, system, messages, tools=None, max_tokens=16000) -> LLMResponse:
        self.calls += 1
        if self.canned:
            resp = make_response("", self.canned.pop(0), [], "end_turn")
        else:
            resp = fidelity_mock.respond("literal", system, messages, tools)
        resp.usage.cost_usd = self.cost_usd
        return resp


def test_judge_retries_one_unusable_reply_then_gives_up(toy):
    stated = toy.spec_inputs().facts
    spec = "\n".join(f.statement for f in stated)
    once = ScriptedJudge(["no json here"])
    assert judge_spec(spec, stated, [], once, "m", Usage(), 1.0).gate_passed
    assert once.calls == 2

    wrong_ids = json.dumps({"verdicts": [{"id": "F-999", "verdict": "present"}]})
    bad_verdict = json.dumps({"verdicts": [{"id": f.id, "verdict": "maybe"} for f in stated]})
    with pytest.raises(JudgeReplyError, match="2 attempts"):
        judge_spec(spec, stated, [], ScriptedJudge([wrong_ids, bad_verdict]), "m", Usage(), 1.0)


def test_judge_stops_at_the_budget(toy):
    stated = toy.spec_inputs().facts
    spec = "\n".join(f.statement for f in stated)
    judge = ScriptedJudge([], cost_usd=1.0)
    with pytest.raises(BudgetExceeded) as stop:
        judge_spec(spec, stated, _withheld(toy), judge, "m", Usage(), 0.5)
    assert judge.calls == 1  # the leak-check call was never made
    assert stop.value.usage.cost_usd == 1.0


def test_every_stage_raises_the_one_budget_exceeded_class():
    import inspect

    from hippo.degrade import ask as degrade_ask
    from hippo.extract import judge as extract_judge
    from hippo.llm import base
    from hippo.pipeline import ingredient
    from hippo.verify import judge as verify_judge

    for module in (verify_judge, extract_judge, degrade_ask, ingredient):
        assert module.BudgetExceeded is base.BudgetExceeded is BudgetExceeded
    assert base.BudgetExceeded("stopped").usage is None
    assert base.BudgetExceeded("stopped", Usage(cost_usd=2.0)).usage.cost_usd == 2.0
    # The ablation handler names it once: a gate that stops is caught like a rewrite that does.
    assert "GateBudgetExceeded" not in inspect.getsource(ingredient)


# --- the loop -------------------------------------------------------------------------


@pytest.mark.parametrize("fmt", [*LLM_FORMATS, "raw_facts"])
@pytest.mark.parametrize("policy", ["verbatim_appendix", "in_format"])
def test_every_format_passes_the_gate_with_the_mock_models(toy, fmt, policy):
    result, render_llm, _ = _run(toy, fmt, interface_policy=policy)
    assert not result.fidelity_failed and result.stopped == "passed"
    assert result.rerenders == 0 and result.report.coverage == 1.0
    _assert_no_withheld_fact(toy, render_llm.requests)


def test_fail_then_pass_rerenders_with_the_judges_feedback(toy):
    result, render_llm, judge_llm = _run(toy, "prfaq", render_model="fidelity:draft")
    assert not result.fidelity_failed and result.stopped == "passed"
    assert result.rerenders == 1
    assert [a.gate_passed for a in result.attempts] == [False, True]
    assert result.attempts[0].coverage < 1.0 and result.attempts[0].failures
    first, second = (r["messages"][0]["content"] for r in render_llm.requests)
    assert "<feedback>" not in first
    assert "<previous_draft>\n# Press release and FAQ\n</previous_draft>" in second
    feedback = second.split("<feedback>")[1]
    for fact in toy.spec_inputs().facts:
        assert (fact.statement in feedback) == (fact.priority == "must")
    _assert_no_withheld_fact(toy, render_llm.requests)
    assert len(judge_llm.requests) == 4  # stated + leak check, twice


def test_a_spec_that_never_passes_is_kept_and_flagged(toy):
    result, render_llm, _ = _run(toy, "hybrid", render_model="fidelity:stub", max_rerenders=2)
    assert result.fidelity_failed and result.stopped == "max_rerenders"
    assert result.rerenders == 2 and len(render_llm.requests) == 3
    assert result.spec.text.startswith("# Press release, FAQ and evals")
    assert not result.report.gate_passed


def test_zero_rerenders_judges_once(toy):
    result, render_llm, _ = _run(toy, render_model="fidelity:stub", max_rerenders=0)
    assert result.fidelity_failed and result.rerenders == 0 and len(render_llm.requests) == 1


def test_a_leak_fails_the_gate_and_feedback_quotes_only_the_spec(toy):
    result, render_llm, _ = _run(toy, judge_model="fidelity:leak=F-012", max_rerenders=1)
    assert result.fidelity_failed and result.report.leaks == ["F-012"]
    assert result.report.failures == ["F-012: goal-implied fact is present (leak)"]
    feedback = render_llm.requests[1]["messages"][0]["content"].split("<feedback>")[1]
    assert "not in the skeleton" in feedback
    assert '- "# Product Requirements Document"' in feedback  # the judge's quote from the spec
    _assert_no_withheld_fact(toy, render_llm.requests)


class LeakyJudge:
    """A judge that answers a leak check by reciting the withheld fact itself."""

    def __init__(self, statements: dict[str, str]) -> None:
        self.statements = statements

    def complete(self, *, model, system, messages, tools=None, max_tokens=16000) -> LLMResponse:
        resp = fidelity_mock.respond("literal", system, messages, tools)
        verdicts = json.loads(resp.text)["verdicts"]
        for v in verdicts:
            if v["id"] in self.statements:
                recited = f"{v['id']}: {self.statements[v['id']]}"
                v.update(verdict="partially_present", quote=recited, reason=recited)
        return make_response("", json.dumps({"verdicts": verdicts}), [], "end_turn")


def test_withheld_facts_never_reach_the_renderer_through_feedback(toy):
    withheld = _withheld(toy)
    render_llm = MockLLM()
    result = render_with_fidelity(
        toy.spec_inputs(),
        withheld,
        load_format(FORMATS_DIR, "design_doc"),
        render_llm,
        "mock-echo",
        LeakyJudge({f.id: f.statement for f in withheld}),
        "judge",
        max_rerenders=2,
    )
    assert result.fidelity_failed and sorted(result.report.leaks) == ["F-012", "F-013"]
    assert len(render_llm.requests) == 3
    for request in render_llm.requests[1:]:
        assert GENERIC_LEAK_FEEDBACK in request["messages"][0]["content"]
    _assert_no_withheld_fact(toy, render_llm.requests)
    # The verdicts themselves keep what the judge said, for fidelity.json and review.
    assert all(not v.quote_in_spec for v in result.report.verdicts if v.goal_implied)


def test_feedback_names_stated_facts_and_is_empty_on_a_pass(toy):
    stated = toy.spec_inputs().facts
    passing = build_report([_verdict(f.id, "present", f.priority) for f in stated])
    assert build_feedback(passing, stated) == ""
    report = build_report(
        [
            _verdict("F-003", "partially_present", reason="No tab separator."),
            _verdict("F-004", "contradicted", quote="three decimals", quote_in_spec=True),
            _verdict("F-009", "absent", priority="should"),
        ]
    )
    feedback = build_feedback(report, stated)
    by_id = {f.id: f.statement for f in stated}
    assert f"- {by_id['F-003']} (Reviewer: No tab separator.)" in feedback
    assert f'- {by_id["F-004"]} The draft says: "three decimals"' in feedback
    assert by_id["F-009"] not in feedback  # an absent should-fact does not fail the gate


def test_a_template_only_format_is_not_rerendered(toy):
    result, render_llm, judge_llm = _run(toy, "raw_facts", judge_model="fidelity:absent=F-003")
    assert result.fidelity_failed and result.stopped == "deterministic_format"
    assert result.rerenders == 0 and render_llm.requests == []
    assert len(judge_llm.requests) == 2


def test_loop_stops_rerendering_when_the_budget_is_spent(toy):
    render_llm = MockLLM()
    result = render_with_fidelity(
        toy.spec_inputs(),
        [],
        load_format(FORMATS_DIR, "classic_prd"),
        render_llm,
        "fidelity:stub",
        ScriptedJudge([], cost_usd=1.0),
        "judge",
        budget_usd=0.5,
    )
    assert result.fidelity_failed and result.stopped == "budget"
    assert result.usage.cost_usd == 1.0 and len(render_llm.requests) == 1


def test_fidelity_mock_rejects_an_unknown_mode(toy):
    with pytest.raises(ValueError, match="not understood"):
        _run(toy, judge_model="fidelity:sometimes")


# --- spot-check, stage and command ----------------------------------------------------


def test_spot_check_sample_is_ten_percent_and_deterministic():
    verdicts = [_verdict(f"F-{i:03d}", "present") for i in range(25)]
    sample = spot_check_sample(verdicts, 0.1, "spec-a")
    assert len(sample) == 3  # ceil(2.5)
    assert sample == spot_check_sample(list(reversed(verdicts)), 0.1, "spec-a")
    assert sample != spot_check_sample(verdicts, 0.1, "spec-b")
    assert spot_check_sample(verdicts, 0.0, "spec-a") == []
    assert len(spot_check_sample(verdicts, 1.0, "spec-a")) == 25
    assert len(spot_check_sample(verdicts[:3], 0.1, "spec-a")) == 1


def _store_spec(toy, store, render_llm, renderer=MOCK, judge=LITERAL, **kw):
    return render_verified_to_store(
        store,
        task_id=toy.id,
        inputs=toy.spec_inputs(),
        withheld=_withheld(toy),
        plugin=load_format(FORMATS_DIR, "shapeup_pitch"),
        renderer=renderer,
        judge=judge,
        render_llm=render_llm,
        judge_llm=MockLLM(),
        **kw,
    )


def test_stage_writes_spec_stats_fidelity_and_the_spot_check_queue(toy, tmp_path):
    store, render_llm = Store(tmp_path), MockLLM()
    first = _store_spec(toy, store, render_llm)
    assert not first.cached and not first.fidelity_failed and first.coverage == 1.0
    assert {p.name for p in first.dir.iterdir()} == {
        "spec.md",
        "stats.json",
        "fidelity.json",
        "spot_check.jsonl",
        "_meta.json",
    }
    stats = json.loads((first.dir / "stats.json").read_text())
    assert set(stats) == {"tokens", "words", "sections", "fidelity_coverage", "fidelity_failed"}
    record = json.loads((first.dir / "fidelity.json").read_text())
    assert record["gate_passed"] and record["rerenders"] == 0 and record["stopped"] == "passed"
    assert record["coverage"] == 1.0 and record["judge_prompt_hash"] == JUDGE_PROMPT_HASH
    assert [v["fact_id"] for v in record["verdicts"]] == [f.id for f in toy.spec_inputs().facts] + [
        f.id for f in _withheld(toy)
    ]
    assert {v["verdict"] for v in record["verdicts"] if v["goal_implied"]} == {"absent"}
    queue = [json.loads(x) for x in (first.dir / "spot_check.jsonl").read_text().splitlines()]
    assert len(queue) == 2  # ceil(10% of 13 verdicts)
    assert all(q["human_verdict"] is None and q["statement"] for q in queue)

    second = _store_spec(toy, store, render_llm)
    assert second.cached and second.dir == first.dir and second.cost_usd == 0.0
    assert len(render_llm.requests) == 1
    log = (tmp_path / "logs" / "verify.jsonl").read_text().splitlines()
    assert len(log) == 1 and json.loads(log[0])["gate_passed"] is True


def test_stage_keeps_a_failed_spec_flagged_and_keys_on_the_fidelity_settings(toy, tmp_path):
    store = Store(tmp_path)
    leak = ModelRef(provider="mock", model="fidelity:leak=F-013")
    failed = _store_spec(toy, store, MockLLM(), judge=leak, fidelity=Fidelity(max_rerenders=1))
    assert failed.fidelity_failed and (failed.dir / "spec.md").exists()
    record = json.loads((failed.dir / "fidelity.json").read_text())
    assert record["fidelity_failed"] and record["leaks"] == ["F-013"]
    assert record["rerenders"] == 1 and len(record["attempts"]) == 2
    assert json.loads((failed.dir / "stats.json").read_text())["fidelity_failed"] is True
    assert _store_spec(toy, store, MockLLM(), judge=leak).dir != failed.dir  # max_rerenders=3
    assert _store_spec(toy, store, MockLLM()).dir != failed.dir  # another judge


def test_verify_estimate_counts_every_rerender(toy):
    inputs, withheld = toy.spec_inputs(), _withheld(toy)
    paid = ModelRef(provider="anthropic", model="claude-sonnet-5-5")
    judge = ModelRef(provider="anthropic", model="claude-haiku-5-5")

    def worst(fmt: str, rerenders: int) -> float:
        plugin = load_format(FORMATS_DIR, fmt)
        return verify_worst_case_usd(
            inputs, withheld, plugin, paid, judge, "verbatim_appendix", rerenders
        )

    assert 0 < worst("prfaq", 0) < worst("prfaq", 3)
    assert worst("raw_facts", 0) == worst("raw_facts", 3) > 0  # judged once, never re-rendered
    free = verify_worst_case_usd(
        inputs, withheld, load_format(FORMATS_DIR, "prfaq"), MOCK, LITERAL, "in_format", 3
    )
    assert free == 0.0


def test_verify_command(toy_config, tmp_path):
    from hippo.cli import app

    runner = CliRunner()
    no_judge = tmp_path / "no_judge.yaml"
    no_judge.write_text(dump_config(toy_config))
    args = ["verify", f"path:{TOY}", "--store", str(tmp_path / "store")]
    assert runner.invoke(app, [*args, "-c", str(no_judge)]).exit_code != 0

    cfg = tmp_path / "exp.yaml"
    update = {"judge": LITERAL, "formats": ["raw_facts", "ai_prd", "example_spec"]}
    cfg.write_text(dump_config(toy_config.model_copy(update=update)))
    dry = runner.invoke(app, [*args, "-c", str(cfg), "--estimate"])
    assert dry.exit_code == 0 and "worst case: $0.00" in dry.output
    assert not (tmp_path / "store").exists()
    run = runner.invoke(app, [*args, "-c", str(cfg)])
    assert run.exit_code == 0, run.output
    assert run.output.count(": ok  coverage 1.00") == 3
    assert len(list((tmp_path / "store" / "specs").glob("*/fidelity.json"))) == 3
    again = runner.invoke(app, [*args, "-c", str(cfg)])
    assert again.output.count("(cached)") == 3


def test_spend_is_kept_when_the_judge_fails_after_paid_calls(toy):
    """A judge error must not lose the cost of the calls already made (STANDARDS 2.2)."""
    from hippo.llm.base import LLMResponse, Usage
    from hippo.verify import render_with_fidelity

    class Paid:
        def __init__(self, text: str) -> None:
            self.text = text

        def complete(self, **_: object) -> LLMResponse:
            return LLMResponse(self.text, [], Usage(10, 10, 0.25), "end_turn")

    plugin = load_format(FORMATS_DIR, "classic_prd")
    withheld = [f for f in toy.facts if f.goal_implied]
    usage = Usage()
    with pytest.raises(Exception, match="(?i)judge|json|reply"):
        render_with_fidelity(
            toy.spec_inputs(),
            withheld,
            plugin,
            Paid("# A spec"),
            "renderer",
            Paid("this is not a verdict"),
            "judge",
            usage=usage,
        )
    assert usage.cost_usd >= 0.5  # the render and at least one judge call
