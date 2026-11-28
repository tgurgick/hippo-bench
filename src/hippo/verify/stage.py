"""The render-and-verify stage: a stored spec with its fidelity record beside it."""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from hippo.config import Fidelity, ModelRef
from hippo.llm.base import LLMClient, Usage
from hippo.render.plugin import FormatPlugin
from hippo.render.renderer import RENDER_MAX_TOKENS
from hippo.render.stage import STAGE, call_worst_case_usd, render_worst_case_usd, spec_key
from hippo.store import Store, digest, hash_text
from hippo.tasks import Fact, SpecInputs
from hippo.verify.gate import spot_check_sample
from hippo.verify.judge import (
    BATCH_SIZE,
    JUDGE_MAX_TOKENS,
    JUDGE_PROMPT,
    JUDGE_PROMPT_HASH,
    REPLY_ATTEMPTS,
    judge_message,
)
from hippo.verify.loop import FidelityResult, render_with_fidelity

LOG_STAGE = "verify"
# Stand-in for a full-length render (RENDER_MAX_TOKENS at 4 characters each), used to size
# the worst-case input of a judge call or a re-render.
_FULL_REPLY = "x" * (4 * RENDER_MAX_TOKENS)


@dataclass(frozen=True)
class VerifiedSpec:
    """A gated spec in the store.

    ``dir`` holds ``spec.md``, ``stats.json`` (length stats plus ``fidelity_coverage``
    and ``fidelity_failed``), ``fidelity.json`` and ``spot_check.jsonl``.
    """

    key: str
    dir: Path
    cached: bool
    cost_usd: float
    fidelity_failed: bool
    coverage: float


def verified_spec_key(
    store: Store,
    inputs: SpecInputs,
    withheld: Sequence[Fact],
    plugin: FormatPlugin,
    renderer: ModelRef,
    judge: ModelRef,
    interface_policy: str,
    fidelity: Fidelity,
) -> str:
    return store.key(
        STAGE,
        {
            "render": spec_key(store, inputs, plugin, renderer, interface_policy),
            "withheld": digest([f.model_dump() for f in withheld]),
            "judge_prompt": JUDGE_PROMPT_HASH,
        },
        {
            "judge": judge.model_dump(),
            "max_rerenders": fidelity.max_rerenders,
            "spot_check_fraction": fidelity.spot_check_fraction,
        },
    )


def judging_worst_case_usd(inputs: SpecInputs, withheld: Sequence[Fact], judge: ModelRef) -> float:
    """One full judging of one full-length spec: every batch, every reply attempt."""
    spec = _FULL_REPLY + inputs.interface
    judging = 0.0
    for facts in (inputs.facts, tuple(withheld)):
        for start in range(0, len(facts), BATCH_SIZE):
            message = judge_message(spec, facts[start : start + BATCH_SIZE])
            judging += REPLY_ATTEMPTS * call_worst_case_usd(
                judge, JUDGE_PROMPT + message, JUDGE_MAX_TOKENS
            )
    return judging


def verify_worst_case_usd(
    inputs: SpecInputs,
    withheld: Sequence[Fact],
    plugin: FormatPlugin,
    renderer: ModelRef,
    judge: ModelRef,
    interface_policy: str,
    max_rerenders: int,
) -> float:
    """Every render and judge call at full length, with every re-render used."""
    renders = 1 + (max_rerenders if plugin.uses_llm else 0)
    first = render_worst_case_usd(inputs, plugin, renderer, interface_policy)
    # A re-render also carries the previous draft and the feedback.
    again = first + call_worst_case_usd(renderer, 2 * _FULL_REPLY, 0) if plugin.uses_llm else 0.0
    judging = judging_worst_case_usd(inputs, withheld, judge)
    return first + (renders - 1) * again + renders * judging


def _files(
    result: FidelityResult,
    task_id: str,
    plugin: FormatPlugin,
    renderer: ModelRef,
    judge: ModelRef,
    interface_policy: str,
    facts: Sequence[Fact],
    spot_check_fraction: float,
) -> dict[str, str | bytes]:
    spec, report = result.spec, result.report
    stats = {
        "tokens": spec.tokens,
        "words": spec.words,
        "sections": spec.sections,
        "fidelity_coverage": report.coverage,
        "fidelity_failed": result.fidelity_failed,
    }
    record = {
        "task": task_id,
        "format": plugin.name,
        "interface_policy": interface_policy,
        "renderer": renderer.model_dump(),
        "judge": judge.model_dump(),
        "judge_prompt_hash": JUDGE_PROMPT_HASH,
        "fidelity_failed": result.fidelity_failed,
        "stopped": result.stopped,
        "rerenders": result.rerenders,
        "attempts": [
            {
                "index": a.index,
                "gate_passed": a.gate_passed,
                "coverage": a.coverage,
                "failures": list(a.failures),
            }
            for a in result.attempts
        ],
        **report.model_dump(),
    }
    statements = {f.id: f.statement for f in facts}
    sample = spot_check_sample(report.verdicts, spot_check_fraction, hash_text(spec.text))
    queue = [
        {
            "task": task_id,
            "format": plugin.name,
            "statement": statements[v.fact_id],
            **v.model_dump(),
            "human_verdict": None,
        }
        for v in sample
    ]
    return {
        "spec.md": spec.text,
        "stats.json": json.dumps(stats, indent=2),
        "fidelity.json": json.dumps(record, indent=2),
        "spot_check.jsonl": "".join(json.dumps(q) + "\n" for q in queue),
    }


def render_verified_to_store(
    store: Store,
    *,
    task_id: str,
    inputs: SpecInputs,
    withheld: Sequence[Fact],
    plugin: FormatPlugin,
    renderer: ModelRef,
    judge: ModelRef,
    render_llm: LLMClient,
    judge_llm: LLMClient,
    interface_policy: str = "verbatim_appendix",
    fidelity: Fidelity | None = None,
    budget_usd: float = math.inf,
    usage: Usage | None = None,
) -> VerifiedSpec:
    """Render one clean spec through the fidelity gate and store it, or return the stored one.

    ``withheld`` are the task's goal-implied facts, used only by the judge's leak check.
    A spec that still fails the gate is stored anyway, flagged ``fidelity_failed``.
    ``budget_usd`` is what this spec may spend; ``BudgetExceeded`` propagates and stores
    nothing.
    """
    fidelity = fidelity or Fidelity()
    key = verified_spec_key(
        store, inputs, withheld, plugin, renderer, judge, interface_policy, fidelity
    )
    if store.exists(STAGE, key):
        d = store.get(STAGE, key)
        stats = json.loads((d / "stats.json").read_text())
        return VerifiedSpec(key, d, True, 0.0, stats["fidelity_failed"], stats["fidelity_coverage"])
    result = render_with_fidelity(
        inputs,
        withheld,
        plugin,
        render_llm,
        renderer.model,
        judge_llm,
        judge.model,
        interface_policy=interface_policy,
        max_rerenders=fidelity.max_rerenders,
        budget_usd=budget_usd,
        usage=usage,
    )
    files = _files(
        result,
        task_id,
        plugin,
        renderer,
        judge,
        interface_policy,
        [*inputs.facts, *withheld],
        fidelity.spot_check_fraction,
    )
    path = store.put(
        STAGE,
        key,
        files,
        meta={"task": task_id, "format": plugin.name, "fidelity_failed": result.fidelity_failed},
    )
    store.log(
        LOG_STAGE,
        task=task_id,
        format=plugin.name,
        key=key,
        gate_passed=result.report.gate_passed,
        coverage=result.report.coverage,
        rerenders=result.rerenders,
        stopped=result.stopped,
        leaks=result.report.leaks,
        cost_usd=result.usage.cost_usd,
    )
    return VerifiedSpec(
        key,
        path,
        False,
        result.usage.cost_usd,
        result.fidelity_failed,
        result.report.coverage,
    )
