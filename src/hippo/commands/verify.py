"""``hippo verify``: render a task's specs through the fidelity gate."""

from __future__ import annotations

from pathlib import Path

import typer

from hippo.commands.render import (
    CONFIG_OPT,
    ESTIMATE_OPT,
    FORMAT_OPT,
    STORE_OPT,
    TASK_ARG,
    YES_OPT,
    confirm_spend,
    load_context,
)
from hippo.llm.base import get_client
from hippo.store import Store
from hippo.verify.judge import BudgetExceeded
from hippo.verify.stage import render_verified_to_store, verify_worst_case_usd


def command(
    task: str = TASK_ARG,
    config: Path = CONFIG_OPT,
    formats: list[str] = FORMAT_OPT,
    estimate_only: bool = ESTIMATE_OPT,
    yes: bool = YES_OPT,
    store: Path = STORE_OPT,
) -> None:
    """Render each spec, judge it fact by fact, and re-render until the gate passes.

    A spec that still fails is kept and flagged ``fidelity_failed``.
    """
    ctx = load_context(task, config, formats)
    cfg, inputs = ctx.cfg, ctx.task.spec_inputs()
    if cfg.judge is None:
        raise typer.BadParameter(f"{config} has no 'judge'; the fidelity gate needs one")
    if cfg.judge.provider == cfg.renderer.provider != "mock":
        typer.echo("note: the judge and the renderer share a provider; prefer different families")
    withheld = [f for f in ctx.task.facts if f.goal_implied]
    worst = sum(
        verify_worst_case_usd(
            inputs,
            withheld,
            p,
            cfg.renderer,
            cfg.judge,
            cfg.interface_policy,
            cfg.fidelity.max_rerenders,
        )
        for p in ctx.plugins
    )
    label = (
        f"verify {ctx.task.id}: {len(ctx.plugins)} specs, "
        f"up to {cfg.fidelity.max_rerenders} re-renders each"
    )
    confirm_spend(label, worst, cfg.max_cost_usd, estimate_only, yes)
    s = Store(store)
    render_llm = get_client(cfg.renderer.provider)
    judge_llm = get_client(cfg.judge.provider)
    spent = 0.0
    for plugin in ctx.plugins:
        if spent >= cfg.max_cost_usd:
            typer.echo(f"STOP  spend cap ${cfg.max_cost_usd:.2f} reached before {plugin.name}")
            raise typer.Exit(code=1)
        try:
            spec = render_verified_to_store(
                s,
                task_id=ctx.task.id,
                inputs=inputs,
                withheld=withheld,
                plugin=plugin,
                renderer=cfg.renderer,
                judge=cfg.judge,
                render_llm=render_llm,
                judge_llm=judge_llm,
                interface_policy=cfg.interface_policy,
                fidelity=cfg.fidelity,
                budget_usd=cfg.max_cost_usd - spent,
            )
        except BudgetExceeded as e:
            typer.echo(f"STOP  {plugin.name}: {e}")
            raise typer.Exit(code=1) from e
        spent += spec.cost_usd
        gate = "FIDELITY_FAILED" if spec.fidelity_failed else "ok"
        state = "cached" if spec.cached else f"${spec.cost_usd:.4f}"
        typer.echo(
            f"{plugin.name}: {gate}  coverage {spec.coverage:.2f}  "
            f"{spec.dir / 'fidelity.json'}  ({state})"
        )
    typer.echo("human spot-check queue: spot_check.jsonl beside each fidelity.json")
