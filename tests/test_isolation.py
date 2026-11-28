"""Isolation is a correctness requirement (CLAUDE.md). These tests assert it."""

import dataclasses
import inspect
from pathlib import Path

import pytest

from hippo.builders.bare import SYSTEM_TEMPLATE, run_bare_build
from hippo.config import Budget
from hippo.llm.mock import MockLLM
from hippo.pipeline import default_sandbox_factory
from hippo.render import renderer
from hippo.render.renderer import load_format, render_spec
from hippo.sandbox.docker import container_spec
from hippo.sandbox.local import LocalSandbox
from hippo.tasks import SpecInputs

REPO = Path(__file__).resolve().parents[1]


def test_goal_implied_facts_never_reach_spec_inputs(toy):
    implied = [f for f in toy.facts if f.goal_implied]
    assert len(implied) == 2
    inputs = toy.spec_inputs()
    assert not any(f.goal_implied for f in inputs.facts)
    assert {f.id for f in implied}.isdisjoint(f.id for f in inputs.facts)


@pytest.mark.parametrize("fmt", ["raw_facts", "classic_prd"])
def test_goal_implied_facts_never_reach_renderer_or_spec(toy, fmt):
    llm = MockLLM()
    spec = render_spec(toy.spec_inputs(), load_format(REPO / "formats", fmt), llm, "mock-echo")
    seen = spec.text + "".join(str(r) for r in llm.requests)
    for fact in toy.facts:
        if fact.goal_implied:
            assert fact.statement not in seen
            assert fact.id not in seen
    for goal in toy.goals:
        assert goal.statement in spec.text  # every format conveys the goals


def test_renderer_can_only_receive_spec_inputs():
    params = inspect.signature(render_spec).parameters
    assert params["inputs"].annotation in (SpecInputs, "SpecInputs")
    assert {f.name for f in dataclasses.fields(SpecInputs)} == {"goals", "facts", "interface"}
    source = inspect.getsource(renderer)
    for forbidden in ("reference_dir", "tests_dir", "manifest", "load_task", "Task,"):
        assert forbidden not in source


def test_docker_container_has_no_network_and_no_mounts():
    spec = container_spec("any-image")
    assert spec["network_mode"] == "none"
    assert spec["volumes"] == {}
    assert spec["mounts"] == []
    assert not any("KEY" in k or "TOKEN" in k for k in spec["environment"])


def test_local_sandbox_refused_with_a_real_model(toy_config):
    cfg = toy_config.model_copy(
        update={"renderer": toy_config.renderer.model_copy(update={"provider": "anthropic"})}
    )
    with pytest.raises(ValueError, match="no isolation"):
        default_sandbox_factory(cfg)


class _Spy(MockLLM):
    """Records what the workspace holds when the builder's first model call is made."""

    def __init__(self, sandbox: LocalSandbox) -> None:
        super().__init__()
        self.sandbox = sandbox
        self.first_listing: list[str] | None = None

    def complete(self, **kwargs):
        if self.first_listing is None:
            ws = Path(self.sandbox.path("workspace"))
            self.first_listing = sorted(str(p.relative_to(ws)) for p in ws.rglob("*"))
        return super().complete(**kwargs)


def test_builder_starts_with_only_the_spec_and_a_neutral_prompt(toy, tmp_path):
    sandbox = LocalSandbox()
    llm = _Spy(sandbox)
    try:
        run_bare_build(
            spec_text="# Specification\n",
            sandbox=sandbox,
            llm=llm,
            model=f"script:{toy.reference_dir}",
            budget=Budget(max_turns=10),
            run_dir=tmp_path,
        )
    finally:
        sandbox.close()
    assert llm.first_listing == ["SPEC.md"]
    first = llm.requests[0]
    assert first["system"] == SYSTEM_TEMPLATE.format(max_turns=10)
    assert "at most 10 turns" in first["system"]
    said = first["system"] + str(first["messages"])
    for fact in toy.facts:
        assert fact.statement not in said
