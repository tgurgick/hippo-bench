"""``hippo specscore``: score the specs already written for a scenario against its manifest."""

from __future__ import annotations

from pathlib import Path

import typer

from hippo.config import ExperimentConfig, ModelRef, load_config
from hippo.degrade.manifest import load_manifest, read_bundle
from hippo.degrade.scenario import approval_problem
from hippo.llm.base import BudgetExceeded, get_client
from hippo.specscore.score import ALL_PARTS, estimate_specscore_usd, score_spec
from hippo.store import Store
from hippo.tasks import resolve_task
from hippo.write import writer as W


def _written(
    cfg: ExperimentConfig, bundle: dict[str, str], samples: int, store: Store
) -> list[tuple[str, ModelRef, int, str]]:
    """(format, writer, sample, spec text) for each spec `hippo write` has stored."""
    found = []
    for fmt in cfg.formats:
        guidance = W.load_guidance(Path(cfg.formats_dir) / fmt)
        for writer in cfg.writers:
            for sample in range(samples):
                key = W.spec_key(store, bundle, guidance, writer, sample)
                if store.exists(W.STAGE, key):
                    text = (store.get(W.STAGE, key) / "spec.md").read_text()
                    found.append((fmt, writer, sample, text))
    return found


def command(
    scenario: Path = typer.Argument(help="Scenario directory (manifest.json and bundle/)."),
    config: Path = typer.Option(..., "--config", "-c", help="Experiment config YAML."),
    task: str = typer.Option(None, "--task", help="Task reference; defaults to the manifest's."),
    samples: int = typer.Option(1, "--samples", min=1, help="Samples per writer to look for."),
    only: list[str] = typer.Option(
        [], "--only", help=f"Judge only these parts ({', '.join(sorted(ALL_PARTS))})."
    ),
    estimate_only: bool = typer.Option(False, "--estimate", help="Print the worst case and stop."),
    yes: bool = typer.Option(False, "--yes", help="Skip the confirmation for paid runs."),
    store: Path = typer.Option(Path("artifacts"), "--store", help="Artifact store root."),
) -> None:
    """Judge each written spec: one metric per field in spec_score.json, no total."""
    cfg = load_config(config)
    if cfg.judge is None:
        raise typer.BadParameter("the config has no judge")
    problem = approval_problem(scenario)
    if problem:
        raise typer.BadParameter(f"{scenario} can't be used: {problem} (hippo scenario --approve)")
    manifest = load_manifest(scenario)
    ref = task or manifest.task
    if ref is None:
        raise typer.BadParameter("the manifest names no task; pass --task")
    t = resolve_task(ref, Path(cfg.tasks_dir))
    parts = frozenset(only) or ALL_PARTS
    s = Store(store)
    levels = [lv for lv in cfg.levels if lv in manifest.levels]
    jobs = [
        (lv, bundle, *spec)
        for lv in levels
        for bundle in [read_bundle(scenario, lv)]
        for spec in _written(cfg, bundle, samples, s)
    ]
    worst = sum(estimate_specscore_usd(j[5], j[1], manifest, j[0], cfg.judge) for j in jobs)
    typer.echo(f"specscore {manifest.scenario_id}: {len(jobs)} specs   worst case ${worst:,.2f}")
    typer.echo(f"experiment cap: ${cfg.max_cost_usd:,.2f}")
    if estimate_only:
        raise typer.Exit()
    if worst > 0 and not yes:
        typer.confirm("This run makes paid API calls. Continue?", abort=True)
    llm = get_client(cfg.judge.provider)
    spent = 0.0
    for lv, bundle, fmt, writer, sample, text in jobs:
        if spent >= cfg.max_cost_usd:
            typer.echo(f"STOP  spend cap ${cfg.max_cost_usd:.2f} reached")
            raise typer.Exit(code=1)
        try:
            score, path = score_spec(
                text, bundle, manifest, lv, list(t.goals), list(t.facts), llm, cfg.judge,
                writer, s, cfg.max_cost_usd - spent,
                weights=cfg.directive_handling_weights, parts=parts,
            )  # fmt: skip
        except BudgetExceeded as e:
            typer.echo(f"STOP  {e}")
            raise typer.Exit(code=1) from e
        spent += score.cost_usd
        typer.echo(f"{lv} | {fmt} | {writer.model} | sample {sample}: {path}")
    typer.echo(f"spent: ${spent:,.2f}")
