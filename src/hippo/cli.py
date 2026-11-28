"""The ``hippo`` command line."""

from __future__ import annotations

import importlib
import importlib.util
import json
from pathlib import Path

import typer

from hippo.config import load_config
from hippo.pipeline import estimate, plan, run_experiment, summarize, summary_table
from hippo.store import Store

app = typer.Typer(help="HIPPO-Bench: which words in a spec move the build.", no_args_is_help=True)

STORE_OPT = typer.Option(Path("artifacts"), "--store", help="Artifact store root.")


@app.command()
def run(
    config: Path,
    estimate_only: bool = typer.Option(
        False, "--estimate", help="Print the cost estimate and stop."
    ),
    pass_label: str = typer.Option(
        "main", "--pass-label", help="Builds are keyed by this label; a new label is a new pass."
    ),
    yes: bool = typer.Option(False, "--yes", help="Skip the confirmation for paid runs."),
    store: Path = STORE_OPT,
) -> None:
    """Run an experiment: render, build, grade, report."""
    cfg = load_config(config)
    est = estimate(cfg)
    typer.echo(f"experiment: {cfg.name}  (pass: {pass_label})")
    typer.echo(est.render())
    if estimate_only:
        raise typer.Exit()
    if est.worst_case_usd > 0 and not yes:
        typer.confirm("This run makes paid API calls. Continue?", abort=True)
    s = Store(store)
    rows = run_experiment(cfg, s, pass_label=pass_label, echo=typer.echo)
    typer.echo("")
    typer.echo(summary_table(summarize(rows)))
    typer.echo(f"\nreport: {s.root / 'reports' / cfg.name / pass_label}")


@app.command()
def status(config: Path, pass_label: str = "main", store: Path = STORE_OPT) -> None:
    """Show how much of an experiment's matrix has been graded."""
    cfg = load_config(config)
    results = Store(store).root / "reports" / cfg.name / pass_label / "results.jsonl"
    done = len(results.read_text().splitlines()) if results.exists() else 0
    typer.echo(json.dumps({"experiment": cfg.name, "graded": done, "planned": len(plan(cfg))}))


TASKS_OPT = typer.Option(Path("tasks"), "--tasks-dir", help="Where ingested tasks live.")


@app.command()
def ingest(
    kind: str = typer.Argument(help="'repo' or 'prdbench'."),
    source: str = typer.Argument(help="For repo: a source YAML. For prdbench: a task id."),
    validate: bool = typer.Option(
        True, help="Run the hidden tests against the reference in a no-network container."
    ),
    image: str = typer.Option("hippo-bench/python:3.12-v1", help="Sandbox image."),
    tasks_dir: Path = TASKS_OPT,
) -> None:
    """Fetch a task into tasks/<id>/: reference/, tests/ and task.yaml. No API calls."""
    from hippo.sources.prdbench import PRDBenchSource
    from hippo.sources.repo import load_repo_source
    from hippo.sources.validate import validate_reference

    if kind == "prdbench":
        src = PRDBenchSource(source)
    elif kind == "repo":
        src = load_repo_source(Path(source))
    else:
        raise typer.BadParameter("kind must be 'repo' or 'prdbench'")
    try:
        root = src.ingest(tasks_dir)
    except NotImplementedError as e:
        typer.echo(str(e))
        raise typer.Exit(code=1) from e
    typer.echo(f"ingested: {root}")
    if not validate:
        typer.echo("reference not validated (--no-validate)")
        return
    from hippo.sandbox.docker import DockerSandbox

    sandbox = DockerSandbox(image)
    try:
        report = validate_reference(root, sandbox)
    finally:
        sandbox.close()
    typer.echo(f"reference passes {report['passed']} of {report['tests']} hidden tests")
    if not report["ok"]:
        typer.echo(f"not passing: {json.dumps(report['not_passing'], indent=2)}")
        raise typer.Exit(code=1)


@app.command()
def extract(
    task: str = typer.Argument(help="Task id under the tasks dir, e.g. 'ordex'."),
    config: Path = typer.Option(None, "--config", "-c", help="Extract config YAML."),
    estimate_only: bool = typer.Option(False, "--estimate", help="Print the cost cap and stop."),
    review: bool = typer.Option(False, "--review", help="Extract if needed, write the table."),
    approve: bool = typer.Option(False, "--approve", help="Apply the edited review table."),
    yes: bool = typer.Option(False, "--yes", help="Skip the confirmation for paid runs."),
    tasks_dir: Path = TASKS_OPT,
    store: Path = STORE_OPT,
) -> None:
    """Extract goals and facts from a reference, then gate them on human review."""
    from hippo.extract import stage
    from hippo.extract.config import load_extract_config

    root = tasks_dir / task
    if not (root / "task.yaml").exists():
        raise typer.BadParameter(f"{root} is not an ingested task")
    s = Store(store)
    if approve:
        try:
            result = stage.approve(root, s)
        except stage.ApproveError as e:
            typer.echo("not approved:")
            for p in e.problems:
                typer.echo(f"- {p}")
            raise typer.Exit(code=1) from e
        typer.echo(
            f"approved: {result.facts} facts, {result.goal_implied} goal-implied, "
            f"{result.report.tests_mapped}/{result.report.tests_total} tests mapped"
        )
        for w in result.report.warnings:
            typer.echo(f"note: {w}")
        return
    if config is None:
        raise typer.BadParameter("--config is required unless --approve is given")
    cfg = load_extract_config(config)
    worst = cfg.worst_case_usd()
    typer.echo(f"extract {task}: expected cost ${0.4 * worst:,.2f}   worst case ${worst:,.2f}")
    if estimate_only:
        raise typer.Exit()
    if worst > 0 and not yes and not s.exists(stage.STAGE, stage.extract_key(s, root, cfg)):
        typer.confirm("This run makes paid API calls. Continue?", abort=True)
    key = stage.run_extract_stage(root, cfg, s, echo=typer.echo)
    path = stage.write_review(root, s, key)
    typer.echo(f"review table: {path}")
    typer.echo(f"edit it, then run: hippo extract {task} --approve")


def _stub(target: typer.Typer, name: str, milestone: str) -> None:
    def command() -> None:
        typer.echo(f"'hippo {name}' is not implemented yet; it arrives in {milestone}.")
        raise typer.Exit(code=1)

    command.__doc__ = f"Not implemented yet ({milestone})."
    target.command(name=name)(command)


# Each of these lives in hippo/commands/<name>.py and exposes ``command``. Until that
# module exists the subcommand is a stub that exits non-zero.
STAGE_COMMANDS = {
    "obfuscate": "M4",
    "probe": "M4",
    "render": "M3",
    "verify": "M3",
    "build": "M5",
    "grade": "M6",
    "analyze": "M6",
    "scenario": "M8",
    "write": "M9",
    "specscore": "M9",
    "calibrate": "M5",
    "change": "M5",
    "ingredients": "M11",
}


def register_stage_commands(target: typer.Typer) -> None:
    for name, milestone in STAGE_COMMANDS.items():
        if importlib.util.find_spec(f"hippo.commands.{name}") is None:
            _stub(target, name, milestone)
        else:
            module = importlib.import_module(f"hippo.commands.{name}")
            target.command(name=name)(module.command)


register_stage_commands(app)


if __name__ == "__main__":
    app()
