"""Clean-condition specs: one rendered spec per task and format, through the store.

The renderer gets ``Task.spec_inputs()`` and nothing else. The task's goal-implied
facts go only to the fidelity judge's leak check, and only when the gate is on.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hippo.config import ExperimentConfig
from hippo.llm.base import Usage
from hippo.pipeline.context import RunContext
from hippo.pipeline.ledger import CapReached
from hippo.render.plugin import FormatPlugin, load_format
from hippo.render.stage import STAGE, render_to_store, render_worst_case_usd, spec_key
from hippo.store import Store
from hippo.tasks import Fact, Task
from hippo.verify.judge import BudgetExceeded
from hippo.verify.stage import render_verified_to_store, verified_spec_key, verify_worst_case_usd


@dataclass(frozen=True)
class CleanSpec:
    key: str
    text: str
    stats: dict[str, Any]  # tokens, words, sections; plus the fidelity fields when gated


def withheld_facts(task: Task) -> list[Fact]:
    """The goal-implied facts: never a spec input, shown only to the leak check."""
    return [f for f in task.facts if f.goal_implied]


def clean_spec_key(cfg: ExperimentConfig, store: Store, task: Task, plugin: FormatPlugin) -> str:
    inputs = task.spec_inputs()
    if cfg.fidelity.enabled and cfg.judge is not None:
        return verified_spec_key(
            store,
            inputs,
            withheld_facts(task),
            plugin,
            cfg.renderer,
            cfg.judge,
            cfg.interface_policy,
            cfg.fidelity,
        )
    return spec_key(store, inputs, plugin, cfg.renderer, cfg.interface_policy)


def spec_worst_case_usd(cfg: ExperimentConfig, task: Task, plugin: FormatPlugin) -> float:
    """The most one spec can cost: the render, plus judging and re-renders when gated."""
    inputs = task.spec_inputs()
    if cfg.fidelity.enabled and cfg.judge is not None:
        return verify_worst_case_usd(
            inputs,
            withheld_facts(task),
            plugin,
            cfg.renderer,
            cfg.judge,
            cfg.interface_policy,
            cfg.fidelity.max_rerenders,
        )
    return render_worst_case_usd(inputs, plugin, cfg.renderer, cfg.interface_policy)


def _read(key: str, spec_dir: Path) -> CleanSpec:
    return CleanSpec(
        key,
        (spec_dir / "spec.md").read_text(),
        json.loads((spec_dir / "stats.json").read_text()),
    )


def stored_clean_spec(
    cfg: ExperimentConfig, store: Store, task: Task, fmt: str
) -> CleanSpec | None:
    """The spec for this task and format if it is already in the store. Renders nothing."""
    key = clean_spec_key(cfg, store, task, load_format(Path(cfg.formats_dir), fmt))
    return _read(key, store.get(STAGE, key)) if store.exists(STAGE, key) else None


def render_clean_spec(ctx: RunContext, task: Task, fmt: str) -> CleanSpec:
    """Render one spec, or return the stored one. Raises ``CapReached`` (and stores
    nothing) when the experiment's cap cannot cover the render and its judging."""
    cfg, store = ctx.cfg, ctx.store
    plugin = load_format(Path(cfg.formats_dir), fmt)
    key = clean_spec_key(cfg, store, task, plugin)
    if store.exists(STAGE, key):
        return _read(key, store.get(STAGE, key))
    inputs = task.spec_inputs()
    worst = spec_worst_case_usd(cfg, task, plugin)
    with ctx.ledger.hold(worst, spent_on="render", task=task.id, format=fmt) as held:
        if cfg.fidelity.enabled and cfg.judge is not None:
            # Charged in ``finally``: a judge error after paid calls must still be counted.
            usage = Usage()
            try:
                verified = render_verified_to_store(
                    store,
                    task_id=task.id,
                    inputs=inputs,
                    withheld=withheld_facts(task),
                    plugin=plugin,
                    renderer=cfg.renderer,
                    judge=cfg.judge,
                    render_llm=ctx.client(cfg.renderer.provider),
                    judge_llm=ctx.client(cfg.judge.provider),
                    interface_policy=cfg.interface_policy,
                    fidelity=cfg.fidelity,
                    budget_usd=held.budget_usd,
                    usage=usage,
                )
            except BudgetExceeded as e:
                raise CapReached(str(e)) from e
            finally:
                held.charge(usage.cost_usd)
            return _read(verified.key, verified.dir)
        stored = render_to_store(
            store,
            task_id=task.id,
            inputs=inputs,
            plugin=plugin,
            renderer=cfg.renderer,
            llm=ctx.client(cfg.renderer.provider),
            interface_policy=cfg.interface_policy,
        )
        held.charge(stored.cost_usd)
        return _read(stored.key, stored.dir)
