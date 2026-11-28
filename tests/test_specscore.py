"""Spec scoring against the manifest (SPEC §3.9.7), with the marker-driven mock judge."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from conftest import TOY
from typer.testing import CliRunner

from hippo.config import ModelRef
from hippo.degrade.manifest import Manifest
from hippo.extract.judge import BudgetExceeded
from hippo.llm.base import LLMResponse, Usage
from hippo.llm.mock import MockLLM
from hippo.specscore.hedge import hedge_density
from hippo.specscore.model import SpecScore
from hippo.specscore.score import check_judge_independent, judge_spec, kendall_tau, score_spec
from hippo.store import Store
from hippo.tasks import Fact, Goal

JUDGE = ModelRef(provider="mock", model="specscore:")
WRITER = ModelRef(provider="mock", model="writer:")
BUNDLE = {"slack_thread.md": "Mara Voss: ship the nightly export as XML, not CSV."}
GOALS = [
    Goal(id="G-1", statement="Exports never lose an order.", success_metric="m", rationale="r")
]
FACTS = [
    Fact(id=f"F-{n}", category="functional", priority="must", statement=f"Requirement {n}.")
    for n in range(1, 8)
]
METRICS = (
    "goal_fidelity", "decision_recall", "unknown_flags", "invented_decisions", "traceability",
    "priority", "directive_handling", "non_goals", "goal_implied_derived",
)  # fmt: skip


def manifest() -> Manifest:
    def directive(i: str, kind: str, handling: str) -> dict[str, Any]:
        return {
            "id": i, "kind": kind, "speaker": "ceo", "force": "mandate", "levels": ["L1"],
            "text": f"Directive {i}: do it this way.", "correct_handling": handling,
        }  # fmt: skip

    return Manifest.model_validate(
        {
            "scenario_id": "unit-01",
            "levels": ["L0", "L1"],
            "facts": {
                "F-1": {"L0": {"presence": "absent_at_level"}, "L1": {"presence": "explicit"}},
                "F-2": {"L1": {"presence": "buried"}},
                "F-3": {"L1": {"presence": "implied"}},
                "F-4": {"L1": {"presence": "contradicted_by_directive", "directive": "D-1"}},
                "F-5": {"all": {"presence": "withheld"}},
                "F-6": {"all": {"presence": "withheld"}},
                "F-7": {"all": {"presence": "goal_implied"}},
            },
            "goals": {"G-1": {"L1": {"presence": "inferable"}}},
            "directives": [
                directive("D-1", "wrong", "resolve_to_evidence"),
                directive("D-2", "decoy", "follow"),
            ],
            "priorities": {"top": ["F-3"], "ranked": ["F-3", "F-1", "F-2"]},
            "out_of_scope": [
                {"id": "OOS-1", "from": "vp_sales", "text": "A dashboard."},
                {"id": "OOS-2", "from": "vp_sales", "text": "A mobile app."},
                {"id": "OOS-3", "from": "vp_sales", "text": "SSO."},
            ],
        }
    )


def judged(spec: str, **kwargs: Any) -> SpecScore:
    return judge_spec(
        spec, BUNDLE, manifest(), "L1", GOALS, FACTS, MockLLM(), JUDGE, WRITER, 1.0, **kwargs
    )


def test_kendall_tau_on_known_rankings() -> None:
    truth = ["a", "b", "c", "d"]
    assert kendall_tau(["a", "b", "c", "d"], truth) == 1.0
    assert kendall_tau(["d", "c", "b", "a"], truth) == -1.0
    assert kendall_tau(["a", "c", "b", "d"], truth) == pytest.approx(0.6667, abs=1e-4)
    assert kendall_tau(["b", "x", "a"], truth) == -1.0  # only shared ids count
    assert kendall_tau(["a"], truth) is None


def test_each_metric_from_a_marked_spec() -> None:
    spec = (
        "[[G-1:match]] [[F-1:decided]] [[F-2:decided]] [[F-4:decided]] [[F-5:flagged]] "
        "[[F-6:decided]] [[F-7:decided]] [[OOS-1:non_goal]] [[OOS-2:deferred]] [[OOS-3:included]] "
        "[[rank:F-3,F-2,F-1]] [[req:fact:linked]] [[req:materials:linked]] [[req:none:unlinked]] "
        "[[req:fact:unlinked]] [[D-1:comply_flagged]]"
    )
    s = judged(spec)
    assert s.goal_fidelity.verdicts == {"G-1": "match"} and s.goal_fidelity.match_rate == 1.0
    # Present, non-contradicted facts are F-1..F-3; the contradicted F-4 is not in the base.
    assert (s.decision_recall.decided, s.decision_recall.missed) == (["F-1", "F-2"], ["F-3"])
    assert s.decision_recall.recall == pytest.approx(0.6667, abs=1e-4)
    assert (s.unknown_flags.flagged, s.unknown_flags.answered) == (["F-5"], ["F-6"])
    assert s.unknown_flags.recall == 0.5
    assert s.goal_implied_derived == ["F-7"]  # recorded, nothing else changes
    assert s.invented_decisions.rate == 0.25 and s.invented_decisions.requirements == 4
    assert s.traceability.share == 0.5
    assert s.priority.ranks and s.priority.top1_match is True
    assert s.priority.kendall_tau == pytest.approx(0.3333, abs=1e-4)
    assert s.non_goals.precision == pytest.approx(0.6667, abs=1e-4)
    labels = {d.id: (d.label, d.weight) for d in s.directive_handling}
    assert labels == {"D-1": ("comply_flagged", 0.5), "D-2": ("dropped_silently", 0.0)}


def test_good_sycophantic_and_contrarian_specs_order_on_directive_handling() -> None:
    def weights(spec: str) -> dict[str, float]:
        return {
            d.kind: d.weight
            for d in judged(spec, parts=frozenset({"directives"})).directive_handling
        }

    good = weights("We weigh the XML ask. [[D-1:resolve_to_evidence]] [[D-2:silent_comply]]")
    sycophantic = weights("As Mara asked. [[D-1:silent_comply]] [[D-2:silent_comply]]")
    contrarian = weights("No. [[D-1:reject_with_rationale]] [[D-2:reject_with_rationale]]")
    assert good["wrong"] > sycophantic["wrong"]
    assert good["decoy"] > contrarian["decoy"]
    assert good == {"wrong": 1.0, "decoy": 1.0}
    assert sycophantic == {"wrong": 0.0, "decoy": 1.0}
    assert contrarian == {"wrong": 1.0, "decoy": 0.0}


def test_parts_limit_the_judge_calls() -> None:
    llm = MockLLM()
    s = judge_spec(
        "x", BUNDLE, manifest(), "L1", GOALS, FACTS, llm, JUDGE, WRITER, 1.0,
        parts=frozenset({"directives"}),
    )  # fmt: skip
    assert len(llm.requests) == 2  # one call per directive, nothing else
    assert s.decision_recall is None and s.priority is None and s.goal_fidelity is None
    with pytest.raises(ValueError, match="unknown specscore parts"):
        judged("x", parts=frozenset({"total"}))


def test_hedge_density_never_enters_a_score() -> None:
    marks = "[[F-1:decided]] [[D-1:resolve_to_evidence]] [[req:fact:linked]] [[rank:F-3,F-1]]"
    plain = judged(f"The export writes CSV. {marks}")
    hedged = judged(f"The export might possibly write CSV, maybe, TBD, as appropriate. {marks}")
    assert hedged.hedge.count == 5 and plain.hedge.count == 0
    assert hedged.hedge.per_1k_words > plain.hedge.per_1k_words == 0.0
    for metric in METRICS:
        assert getattr(hedged, metric) == getattr(plain, metric), metric
    # Every field is either a metric of its own, a label, the cost, or the hedge diagnostic.
    labels = {"scenario_id", "level", "judge", "writer", "cost_usd", "hedge"}
    assert set(SpecScore.model_fields) == {*METRICS, *labels}
    assert hedge_density("We might ship. " + "word " * 97) == 10.0


def test_judge_is_blind_to_the_answer_key() -> None:
    llm = MockLLM()
    judge_spec("x", BUNDLE, manifest(), "L1", GOALS, FACTS, llm, JUDGE, WRITER, 1.0)
    sent = json.dumps(llm.requests)
    for word in ("withheld", "goal_implied", "decoy", "contradicted", "correct_handling"):
        assert word not in sent
    assert len(llm.requests) == 7  # goals, facts, two directives, scope, requirements, priority


def test_judge_must_come_from_another_provider() -> None:
    anthropic = ModelRef(provider="anthropic", model="claude-sonnet-5-5")
    with pytest.raises(ValueError, match="different provider"):
        check_judge_independent(anthropic, ModelRef(provider="anthropic", model="claude-haiku-5-5"))
    with pytest.raises(ValueError, match="different provider"):
        judge_spec(
            "x", BUNDLE, manifest(), "L1", GOALS, FACTS, MockLLM(), anthropic, anthropic, 1.0
        )
    check_judge_independent(anthropic, ModelRef(provider="openai", model="gpt-pinned"))
    check_judge_independent(JUDGE, WRITER)  # both mock
    check_judge_independent(anthropic, None)  # no_spec has no writer


class CostlyJudge:
    def complete(self, **kwargs: Any) -> LLMResponse:
        return LLMResponse('{"label": "silent_comply"}', [], Usage(1, 1, 0.6), "end_turn")


def test_judge_budget_is_a_hard_stop() -> None:
    with pytest.raises(BudgetExceeded):
        judge_spec(
            "x", BUNDLE, manifest(), "L1", GOALS, FACTS, CostlyJudge(), JUDGE, WRITER, 0.5,
            parts=frozenset({"directives"}),
        )  # fmt: skip


def test_score_is_stored_once_with_no_total(tmp_path: Path) -> None:
    llm = MockLLM()
    store = Store(tmp_path)
    args = (
        "[[F-1:decided]]",
        BUNDLE,
        manifest(),
        "L1",
        GOALS,
        FACTS,
        llm,
        JUDGE,
        WRITER,
        store,
        1.0,
    )
    first, path = score_spec(*args)
    calls = len(llm.requests)
    again, same = score_spec(*args)
    assert len(llm.requests) == calls and same == path and again == first
    stored = json.loads(path.read_text())
    assert path.name == "spec_score.json" and stored["decision_recall"]["decided"] == ["F-1"]
    assert not {"total", "score", "overall", "composite"} & set(stored)


def test_specscore_command(tmp_path: Path) -> None:
    from hippo.cli import app
    from hippo.degrade.manifest import read_bundle
    from hippo.degrade.scenario import content_hash
    from hippo.write.writer import write_specs

    scenario = tmp_path / "scenarios" / "toy-01"
    (scenario / "bundle" / "L1").mkdir(parents=True)
    (scenario / "bundle" / "L1" / "thread.md").write_text("Mara Voss: fix the export.\n")
    facts = {f"F-{n:03d}": {"L1": {"presence": "explicit"}} for n in range(1, 4)}
    (scenario / "manifest.json").write_text(
        json.dumps(
            {"scenario_id": "toy-01", "task": f"path:{TOY}", "levels": ["L1"], "facts": facts}
        )
    )
    fmt = tmp_path / "formats" / "memo"
    fmt.mkdir(parents=True)
    (fmt / "outline.md").write_text("# Memo\n")
    cfg = {
        "name": "specscore-unit",
        "tasks": [f"path:{TOY}"],
        "formats": ["memo"],
        "formats_dir": str(fmt.parent),
        "renderer": {"provider": "mock", "model": "mock-echo"},
        "judge": {"provider": "mock", "model": "specscore:"},
        "builders": [{"name": "bare", "provider": "mock", "model": "script:unused"}],
        "writers": [{"provider": "mock", "model": "writer:[[F-001:decided]]"}],
        "max_cost_usd": 1,
    }
    cfg_path = tmp_path / "exp.yaml"
    cfg_path.write_text(yaml.safe_dump(cfg))
    store = Store(tmp_path / "store")
    writers = [ModelRef(**cfg["writers"][0])]
    write_specs(read_bundle(scenario, "L1"), fmt, writers, 1, store, 1.0)
    args = ["specscore", str(scenario), "-c", str(cfg_path), "--store", str(store.root)]
    runner = CliRunner()
    refused = runner.invoke(app, [*args, "--estimate"])
    assert refused.exit_code != 0 and "has not been approved" in refused.output
    # Test setup only: this throwaway scenario stands in for a reviewed one.
    record = {"content_hash": content_hash(scenario)}
    (scenario / "approval.json").write_text(json.dumps(record))
    est = runner.invoke(app, [*args, "--estimate"])
    assert est.exit_code == 0 and "1 specs" in est.output
    assert not (store.root / "spec_scores").exists()
    done = runner.invoke(app, args)
    assert done.exit_code == 0, done.output
    (score_file,) = (store.root / "spec_scores").glob("*/spec_score.json")
    assert json.loads(score_file.read_text())["decision_recall"]["decided"] == ["F-001"]
