"""``hippo obfuscate <task>``: rename a task and prove it still passes its own tests."""

from __future__ import annotations

from pathlib import Path

import typer

from hippo.config import ModelRef


def command(
    task: str = typer.Argument(help="A task directory, or a task id under the tasks dir."),
    provider: str = typer.Option(
        None, "--provider", help="Provider of the model that proposes a map (if none exists)."
    ),
    model: str = typer.Option(None, "--model", help="Pinned id of the proposing model."),
    max_cost_usd: float = typer.Option(0.5, "--max-cost-usd", help="Cap for the proposal call."),
    estimate_only: bool = typer.Option(False, "--estimate", help="Print the cost and stop."),
    yes: bool = typer.Option(False, "--yes", help="Skip the confirmation for paid runs."),
    image: str = typer.Option("hippo-bench/python:3.12-v1", help="Sandbox image."),
    tasks_dir: Path = typer.Option(Path("tasks"), "--tasks-dir", help="Where tasks live."),
    store: Path = typer.Option(Path("artifacts"), "--store", help="Artifact store root."),
) -> None:
    """Apply the task's obfuscation_map.yaml (asking a model for one if it has none),
    then run the renamed reference against the renamed tests in a no-network container."""
    from hippo.extract.judge import BudgetExceeded
    from hippo.llm.base import get_client
    from hippo.obfuscate.mapping import MAP_YAML, MapError, load_map
    from hippo.obfuscate.propose import proposal_worst_case_usd, propose_map, write_map_yaml
    from hippo.obfuscate.stage import ObfuscationError, find_task_root, obfuscate_task
    from hippo.store import Store
    from hippo.tasks import load_task

    try:
        root = find_task_root(task, tasks_dir)
        omap = load_map(root)
    except (FileNotFoundError, MapError) as e:
        typer.echo(str(e))
        raise typer.Exit(code=1) from e
    s = Store(store)
    if omap is not None:
        typer.echo(f"obfuscate {task}: using {root / MAP_YAML}; no paid calls ($0.00)")
        if estimate_only:
            raise typer.Exit()
    else:
        if not (provider and model):
            raise typer.BadParameter(
                f"{root / MAP_YAML} does not exist; write it, or pass --provider and --model "
                "to have a model propose one"
            )
        ref = ModelRef(provider=provider, model=model)
        source = load_task(root)
        worst = proposal_worst_case_usd(source, ref)
        typer.echo(
            f"obfuscate {task}: one map proposal by {ref.model}, worst case ${worst:,.4f} "
            f"(cap ${max_cost_usd:,.2f})"
        )
        if estimate_only:
            raise typer.Exit()
        if worst > 0 and not yes:
            typer.confirm("This run makes a paid API call. Continue?", abort=True)
        try:
            omap, cost = propose_map(
                source, ref, get_client(provider), s, max_cost_usd=max_cost_usd, echo=typer.echo
            )
        except (MapError, BudgetExceeded) as e:
            typer.echo(str(e))
            raise typer.Exit(code=1) from e
        path = write_map_yaml(root, omap)
        typer.echo(f"proposed map written to {path} (${cost:,.4f}); read it before relying on it")

    from hippo.sandbox.docker import DockerSandbox

    try:
        out = obfuscate_task(root, omap, s, lambda: DockerSandbox(image), echo=typer.echo)
    except ObfuscationError as e:
        typer.echo(f"not obfuscated: {e}")
        raise typer.Exit(code=1) from e
    typer.echo(f"obfuscated task: {out}")
