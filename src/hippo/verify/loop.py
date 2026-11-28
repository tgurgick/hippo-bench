"""Render one spec and hold it to the fidelity gate, re-rendering on failure."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from hippo.llm.base import LLMClient, Usage
from hippo.render.plugin import FormatPlugin
from hippo.render.renderer import RenderedSpec, render_spec
from hippo.tasks import Fact, SpecInputs
from hippo.verify.gate import build_feedback
from hippo.verify.judge import judge_spec
from hippo.verify.model import FidelityReport


@dataclass(frozen=True)
class Attempt:
    """One render and its judgement. ``index`` 0 is the first render."""

    index: int
    gate_passed: bool
    coverage: float
    failures: tuple[str, ...]


@dataclass(frozen=True)
class FidelityResult:
    spec: RenderedSpec  # the last render, which is the one kept
    report: FidelityReport  # its verdicts
    attempts: tuple[Attempt, ...]
    fidelity_failed: bool
    # Why the loop ended: "passed", "max_rerenders", "deterministic_format" or "budget".
    stopped: str
    usage: Usage  # renderer plus judge, every attempt

    @property
    def rerenders(self) -> int:
        return len(self.attempts) - 1


def render_with_fidelity(
    inputs: SpecInputs,
    withheld: Sequence[Fact],
    plugin: FormatPlugin,
    render_llm: LLMClient,
    render_model: str,
    judge_llm: LLMClient,
    judge_model: str,
    *,
    interface_policy: str = "verbatim_appendix",
    max_rerenders: int = 3,
    budget_usd: float = math.inf,
    usage: Usage | None = None,
) -> FidelityResult:
    """Render, judge, and re-render with the judge's feedback until the gate passes.

    ``withheld`` are the task's goal-implied facts. They go to the judge for the leak
    check and nowhere else. A spec that still fails after ``max_rerenders`` re-renders
    (or when ``budget_usd`` runs out between attempts) is returned flagged
    ``fidelity_failed``. A format rendered without a model is judged once: rendering it
    again would give the same text. Raises ``BudgetExceeded`` if the cap is hit while
    judging, since a half-judged spec has no verdict.

    Pass ``usage`` to keep the running total when this raises: every paid call so far is
    in it, whatever the exception.
    """
    usage = usage if usage is not None else Usage()
    spec = render_spec(inputs, plugin, render_llm, render_model, interface_policy)
    usage.add(spec.usage)
    attempts: list[Attempt] = []
    while True:
        report = judge_spec(
            spec.text, inputs.facts, withheld, judge_llm, judge_model, usage, budget_usd
        )
        attempts.append(
            Attempt(len(attempts), report.gate_passed, report.coverage, tuple(report.failures))
        )
        if report.gate_passed:
            stopped = "passed"
        elif not plugin.uses_llm:
            stopped = "deterministic_format"
        elif len(attempts) > max_rerenders:
            stopped = "max_rerenders"
        elif usage.cost_usd >= budget_usd:
            stopped = "budget"
        else:
            spec = render_spec(
                inputs,
                plugin,
                render_llm,
                render_model,
                interface_policy,
                previous=spec.text,
                feedback=build_feedback(report, inputs.facts),
            )
            usage.add(spec.usage)
            continue
        return FidelityResult(
            spec=spec,
            report=report,
            attempts=tuple(attempts),
            fidelity_failed=not report.gate_passed,
            stopped=stopped,
            usage=usage,
        )
