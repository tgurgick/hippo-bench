"""The ``hippo`` command line."""

from __future__ import annotations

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


def _stub(name: str, milestone: str) -> None:
    def command() -> None:
        typer.echo(f"'hippo {name}' is not implemented yet; it arrives in {milestone}.")
        raise typer.Exit(code=1)

    command.__doc__ = f"Not implemented yet ({milestone})."
    app.command(name=name)(command)


for _name, _milestone in [
    ("ingest", "M2"),
    ("extract", "M2"),
    ("obfuscate", "M4"),
    ("probe", "M4"),
    ("render", "M3"),
    ("verify", "M3"),
    ("build", "M5"),
    ("grade", "M6"),
    ("analyze", "M6"),
    ("scenario", "M8"),
    ("write", "M9"),
    ("specscore", "M9"),
]:
    _stub(_name, _milestone)


if __name__ == "__main__":
    app()
