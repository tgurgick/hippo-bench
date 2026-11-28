"""``hippo render``: render a task's specs with no fidelity gate."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import typer

from hippo.config import ExperimentConfig, load_config
from hippo.llm.base import get_client
from hippo.render.plugin import FormatPlugin, load_format
from hippo.render.stage import render_to_store, render_worst_case_usd
from hippo.store import Store
from hippo.tasks import Task, resolve_task

TASK_ARG = typer.Argument(help="Task reference: path:<dir>, repo:<id> or prdbench:<id>.")
CONFIG_OPT = typer.Option(..., "--config", "-c", help="Experiment YAML.")
FORMAT_OPT = typer.Option(
    [], "--format", "-f", help="Format to use; repeatable. Default: the config's formats."
)
ESTIMATE_OPT = typer.Option(False, "--estimate", help="Print the worst-case cost and stop.")
YES_OPT = typer.Option(False, "--yes", help="Skip the confirmation for paid runs.")
STORE_OPT = typer.Option(Path("artifacts"), "--store", help="Artifact store root.")


@dataclass(frozen=True)
class StageContext:
    cfg: ExperimentConfig
    task: Task
    plugins: list[FormatPlugin]


def load_context(task: str, config: Path, formats: list[str]) -> StageContext:
    """Resolve what a render or verify command works on, with CLI-grade errors."""
    cfg = load_config(config)
    try:
        resolved = resolve_task(task, Path(cfg.tasks_dir))
        plugins = [load_format(Path(cfg.formats_dir), f) for f in formats or cfg.formats]
    except (FileNotFoundError, ValueError) as e:
        raise typer.BadParameter(str(e)) from e
    return StageContext(cfg, resolved, plugins)


def confirm_spend(label: str, worst: float, cap: float, estimate_only: bool, yes: bool) -> None:
    """Print the estimate; stop on ``--estimate``; confirm before a paid run."""
    typer.echo(f"{label}   worst case: ${worst:,.2f}   experiment cap: ${cap:,.2f}")
    if estimate_only:
        raise typer.Exit()
    if worst > 0 and not yes:
        typer.confirm("This run makes paid API calls. Continue?", abort=True)


def command(
    task: str = TASK_ARG,
    config: Path = CONFIG_OPT,
    formats: list[str] = FORMAT_OPT,
    estimate_only: bool = ESTIMATE_OPT,
    yes: bool = YES_OPT,
    store: Path = STORE_OPT,
) -> None:
    """Render a task's facts into specs, one per format, without the fidelity gate."""
    ctx = load_context(task, config, formats)
    cfg, inputs = ctx.cfg, ctx.task.spec_inputs()
    worst = sum(
        render_worst_case_usd(inputs, p, cfg.renderer, cfg.interface_policy) for p in ctx.plugins
    )
    label = f"render {ctx.task.id}: {len(ctx.plugins)} specs"
    confirm_spend(label, worst, cfg.max_cost_usd, estimate_only, yes)
    s = Store(store)
    llm = get_client(cfg.renderer.provider)
    spent = 0.0
    for plugin in ctx.plugins:
        if spent >= cfg.max_cost_usd:
            typer.echo(f"STOP  spend cap ${cfg.max_cost_usd:.2f} reached before {plugin.name}")
            raise typer.Exit(code=1)
        spec = render_to_store(
            s,
            task_id=ctx.task.id,
            inputs=inputs,
            plugin=plugin,
            renderer=cfg.renderer,
            llm=llm,
            interface_policy=cfg.interface_policy,
        )
        spent += spec.cost_usd
        state = "cached" if spec.cached else f"${spec.cost_usd:.4f}"
        typer.echo(f"{plugin.name}: {spec.dir / 'spec.md'}  ({state})")
