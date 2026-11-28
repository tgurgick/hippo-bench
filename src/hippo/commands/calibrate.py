"""``hippo calibrate``: set tight budgets from a finished calibration pass. No API calls."""

from __future__ import annotations

import json
from pathlib import Path

import typer

from hippo.budgets import CALIBRATION_FORMAT, write_calibration
from hippo.config import load_config
from hippo.store import Store


def command(
    config: Path = typer.Argument(help="The experiment whose tight budgets to set."),
    pass_label: str = typer.Option("main", "--pass-label", help="The calibration pass to read."),
    from_experiment: str = typer.Option(
        None, "--from-experiment", help="Read another experiment's report (default: this one)."
    ),
    store: Path = typer.Option(Path("artifacts"), "--store", help="Artifact store root."),
) -> None:
    """Set each task's tight turn budget from raw_facts builds, and run the headroom check."""
    cfg = load_config(config)
    s = Store(store)
    results = s.root / "reports" / (from_experiment or cfg.name) / pass_label / "results.jsonl"
    if not results.exists():
        typer.echo(f"no finished pass at {results}; run the calibration pass first")
        raise typer.Exit(code=1)
    rows = [json.loads(line) for line in results.read_text().splitlines() if line.strip()]
    calibrations = write_calibration(s, cfg, rows)
    if not calibrations:
        typer.echo(f"{results} holds no standard-budget {CALIBRATION_FORMAT} builds")
        raise typer.Exit(code=1)
    for cal in calibrations.values():
        rate = "n/a" if cal.must_pass_rate is None else f"{cal.must_pass_rate:.2f}"
        typer.echo(
            f"{cal.task}: {cal.builds} builds, median {cal.median_turns:g} turns -> "
            f"tight max_turns {cal.tight_max_turns}; must-fact pass rate {rate}"
        )
        if cal.headroom != "ok":
            typer.echo(
                f"FLAG  {cal.task}: headroom {cal.headroom} (must-fact pass rate outside "
                "0.40-0.90); replace the task where possible"
            )
