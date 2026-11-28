"""``hippo write``: write specs from a scenario's bundles, and store the no_spec baseline."""

from __future__ import annotations

from pathlib import Path

import typer

from hippo.config import load_config
from hippo.degrade.manifest import bundle_dir, read_bundle
from hippo.degrade.scenario import approval_problem
from hippo.store import Store
from hippo.write.writer import estimate_write_usd, no_spec, write_specs


def command(
    scenario: Path = typer.Argument(help="Scenario directory (holds bundle/<level>/)."),
    config: Path = typer.Option(..., "--config", "-c", help="Experiment config YAML."),
    samples: int = typer.Option(1, "--samples", min=1, help="Specs per writer, level and format."),
    estimate_only: bool = typer.Option(False, "--estimate", help="Print the worst case and stop."),
    yes: bool = typer.Option(False, "--yes", help="Skip the confirmation for paid runs."),
    store: Path = typer.Option(Path("artifacts"), "--store", help="Artifact store root."),
) -> None:
    """Write specs for every level and format in the config, with each writer model."""
    cfg = load_config(config)
    if not cfg.writers:
        raise typer.BadParameter("the config lists no writers")
    problem = approval_problem(scenario)
    if problem:
        raise typer.BadParameter(f"{scenario} can't be used: {problem} (hippo scenario --approve)")
    # The approval check above hashes the scenario's files; from here on only the bundle
    # directory is read, and only bundle text reaches the writer.
    bundles = {
        lv: read_bundle(scenario, lv) for lv in cfg.levels if bundle_dir(scenario, lv).is_dir()
    }
    if not bundles:
        raise typer.BadParameter(f"{scenario} has no bundle for levels {cfg.levels}")
    cells = [(lv, Path(cfg.formats_dir) / fmt) for lv in bundles for fmt in cfg.formats]
    worst = sum(estimate_write_usd(bundles[lv], d, cfg.writers, samples) for lv, d in cells)
    n = len(cells) * len(cfg.writers) * samples
    typer.echo(f"write {scenario.name}: {n} specs   worst case ${worst:,.2f}")
    typer.echo(f"experiment cap: ${cfg.max_cost_usd:,.2f}")
    if estimate_only:
        raise typer.Exit()
    if worst > 0 and not yes:
        typer.confirm("This run makes paid API calls. Continue?", abort=True)
    s = Store(store)
    spent = 0.0
    for lv, fmt_dir in cells:
        label = f"{scenario.name}/{lv}"
        result = write_specs(
            bundles[lv], fmt_dir, cfg.writers, samples, s, cfg.max_cost_usd - spent, label=label
        )
        spent += result.cost_usd
        typer.echo(f"{label} | {fmt_dir.name}: {len(result.specs)} specs")
        if result.stopped:
            typer.echo(f"STOP  spend cap ${cfg.max_cost_usd:.2f} reached")
            raise typer.Exit(code=1)
    if cfg.include_no_spec_baseline:
        for lv, bundle in bundles.items():
            typer.echo(f"{scenario.name}/{lv} | no_spec: {no_spec(bundle, s).path}")
    typer.echo(f"spent: ${spent:,.2f}")
