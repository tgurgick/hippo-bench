"""``hippo probe <task> -c <experiment.yaml>``: ask each builder model if it knows the task."""

from __future__ import annotations

from pathlib import Path

import typer

from hippo.config import ModelRef, load_config


def command(
    task: str = typer.Argument(help="A task directory, or a task id under the tasks dir."),
    config: Path = typer.Option(..., "--config", "-c", help="Experiment YAML (for builders)."),
    estimate_only: bool = typer.Option(False, "--estimate", help="Print the cost and stop."),
    yes: bool = typer.Option(False, "--yes", help="Skip the confirmation for paid runs."),
    tasks_dir: Path = typer.Option(Path("tasks"), "--tasks-dir", help="Where tasks live."),
    store: Path = typer.Option(Path("artifacts"), "--store", help="Artifact store root."),
) -> None:
    """Run the contamination probe on the task's obfuscated version and write probe.json.

    Each builder model gets two calls and no tools. The experiment's max_cost_usd caps it.
    """
    from hippo.extract.judge import BudgetExceeded
    from hippo.obfuscate import probe
    from hippo.obfuscate.mapping import MapError
    from hippo.obfuscate.snippet import SnippetError
    from hippo.obfuscate.stage import find_task_root
    from hippo.store import Store

    cfg = load_config(config)
    models: list[ModelRef] = probe.distinct_models(list(cfg.builders))
    s = Store(store)
    try:
        root = find_task_root(task, tasks_dir)
        inputs = probe.probe_inputs(root, s)
    except (FileNotFoundError, ValueError, MapError, SnippetError) as e:
        typer.echo(str(e))
        raise typer.Exit(code=1) from e
    worst = probe.probe_worst_case_usd(inputs, models)
    typer.echo(
        f"probe {inputs.task_id}: {len(models)} model(s), {2 * len(models)} calls, "
        f"worst case ${worst:,.4f} (cap ${cfg.max_cost_usd:,.2f})"
    )
    if estimate_only:
        raise typer.Exit()
    key = probe.probe_key(s, inputs, models, probe.THRESHOLD)
    if worst > 0 and not yes and not s.exists(probe.STAGE, key):
        typer.confirm("This run makes paid API calls. Continue?", abort=True)
    try:
        report = probe.run_probe(root, models, s, max_cost_usd=cfg.max_cost_usd, echo=typer.echo)
    except BudgetExceeded as e:
        typer.echo(str(e))
        raise typer.Exit(code=1) from e
    typer.echo(f"contaminated: {'yes' if report.contaminated else 'no'}  (${report.cost_usd:,.4f})")
    typer.echo(f"report: {s.get(probe.STAGE, key) / probe.REPORT}")
