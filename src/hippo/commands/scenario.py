"""``hippo scenario``: degrade a task into a scenario, validate it, and gate it on review."""

from __future__ import annotations

from pathlib import Path

import typer

from hippo.config import ModelRef, load_config
from hippo.store import Store

MODEL_HELP = "As provider:model, e.g. anthropic:claude-sonnet-5-5."


def _model(value: str, option: str) -> ModelRef:
    provider, _, model = value.partition(":")
    if not model:
        raise typer.BadParameter(f"{option} must look like provider:model")
    return ModelRef(provider=provider, model=model)  # type: ignore[arg-type]


def command(
    task: str = typer.Argument(help="Task id under the tasks dir, or a path:/repo: reference."),
    recipe: Path = typer.Option(None, "--recipe", help="Scenario recipe YAML to generate from."),
    validate: str = typer.Option(None, "--validate", help="Re-run every check on a scenario id."),
    review: str = typer.Option(None, "--review", help="Write review.md for a scenario id."),
    approve: str = typer.Option(None, "--approve", help="Approve a validated scenario id."),
    degrader: str = typer.Option(None, "--degrader", help=f"Degrader model. {MODEL_HELP}"),
    config: Path = typer.Option(
        None, "--config", "-c", help="Experiment YAML; its 'degrader' is the default degrader."
    ),
    judge: str = typer.Option(None, "--judge", help=f"Judge model. {MODEL_HELP}"),
    max_cost_usd: float = typer.Option(5.0, "--max-cost-usd", help="Spend cap for this command."),
    max_reruns: int = typer.Option(2, "--max-reruns", help="Re-runs with feedback after a fail."),
    estimate_only: bool = typer.Option(False, "--estimate", help="Print the cost and stop."),
    yes: bool = typer.Option(False, "--yes", help="Skip the confirmation for paid runs."),
    sandbox: str = typer.Option("docker", "--sandbox", help="'docker', or 'local' with mocks."),
    image: str = typer.Option("hippo-bench/python:3.12-v1", help="Sandbox image."),
    scenarios_dir: Path = typer.Option(
        None, "--scenarios-dir", help="Where scenarios live. Default: <task>/scenarios."
    ),
    recipes_dir: Path = typer.Option(Path("scenarios/recipes"), "--recipes-dir"),
    tasks_dir: Path = typer.Option(Path("tasks"), "--tasks-dir"),
    store: Path = typer.Option(Path("artifacts"), "--store", help="Artifact store root."),
) -> None:
    """Build a degraded input bundle and its manifest, then gate it on human review."""
    from hippo.degrade import gate
    from hippo.degrade.manifest import load_manifest
    from hippo.degrade.recipes import load_library, load_recipe, scenario_id
    from hippo.degrade.stage import (
        estimate_usd,
        install_scenario,
        judge_estimate_usd,
        run_degrade_stage,
    )
    from hippo.degrade.validate import find_pair, validate_scenario
    from hippo.llm.base import BudgetExceeded, Usage, get_client, is_free
    from hippo.sandbox.base import Sandbox
    from hippo.tasks import load_task, resolve_task

    if sum(x is not None for x in (recipe, validate, review, approve)) != 1:
        raise typer.BadParameter("give exactly one of --recipe, --validate, --review, --approve")
    the_task = resolve_task(task, tasks_dir) if ":" in task else load_task(tasks_dir / task)
    root = scenarios_dir or the_task.root / "scenarios"

    if review:
        typer.echo(f"review file: {gate.write_review(root / review, the_task)}")
        return
    if approve:
        try:
            gate.approve(root / approve)
        except gate.ApproveError as e:
            typer.echo(f"not approved: {e}")
            raise typer.Exit(code=1) from e
        typer.echo(f"approved: {approve}")
        return

    configured = load_config(config).degrader if config else None
    if judge is None or (recipe and degrader is None and configured is None):
        raise typer.BadParameter(
            "--judge is required, and with --recipe a degrader: --degrader, or --config "
            "naming an experiment that sets 'degrader'"
        )
    judge_ref = _model(judge, "--judge")
    degrader_ref = None
    if recipe:
        degrader_ref = _model(degrader, "--degrader") if degrader else configured
    paid = not all(is_free(r.provider) for r in (judge_ref, degrader_ref) if r)
    if sandbox not in ("docker", "local"):
        raise typer.BadParameter("--sandbox must be 'docker' or 'local'")
    if sandbox == "local" and paid:
        raise typer.BadParameter("sandbox 'local' has no isolation; use it with mock models only")
    if sandbox == "local" and the_task.meta is not None and the_task.meta.repo_url:
        # Directive tests run the task's reference. Code fetched from a repo never runs
        # on the host; only hand-written tasks may use the local sandbox.
        raise typer.BadParameter("sandbox 'local' runs the reference on this machine; use docker")

    def new_sandbox() -> Sandbox:
        if sandbox == "local":
            from hippo.sandbox.local import LocalSandbox

            return LocalSandbox()
        from hippo.sandbox.docker import DockerSandbox

        return DockerSandbox(image)

    library = load_library(recipes_dir)
    if recipe and degrader_ref:
        the_recipe = load_recipe(recipe)
        sid = scenario_id(the_task.id, the_recipe)
        worst = estimate_usd(the_task, the_recipe, library, degrader_ref, judge_ref, max_reruns)
    else:
        sid = validate
        manifest = load_manifest(root / sid)
        conflicts = sum(len(d.levels) for d in manifest.directives if d.kind == "wrong")
        worst = judge_estimate_usd(the_task, len(manifest.levels), conflicts, judge_ref)
    typer.echo(f"scenario {sid}: worst case ${worst:,.2f}   spend cap ${max_cost_usd:,.2f}")
    if estimate_only:
        raise typer.Exit()
    if paid and not yes:
        typer.confirm("This run makes paid API calls. Continue?", abort=True)

    usage = Usage()
    pair = find_pair(root, sid)
    try:
        if recipe and degrader_ref:
            result = run_degrade_stage(
                the_task,
                the_recipe,
                library,
                degrader_ref=degrader_ref,
                judge_ref=judge_ref,
                store=Store(store),
                sandbox_factory=new_sandbox,
                usage=usage,
                max_cost_usd=max_cost_usd,
                max_reruns=max_reruns,
                pair=pair,
                echo=typer.echo,
            )
            report = result.report
            typer.echo(f"scenario written: {install_scenario(result, root)}")
        else:
            box = new_sandbox()
            try:
                report = validate_scenario(
                    root / sid,
                    the_task,
                    llm=get_client(judge_ref.provider),
                    judge_model=judge_ref.model,
                    sandbox=box,
                    usage=usage,
                    max_cost_usd=max_cost_usd,
                    library=library,
                    pair=pair,
                )
            finally:
                box.close()
    except BudgetExceeded as e:
        typer.echo(f"stopped: {e} (spent ${usage.cost_usd:,.2f})")
        raise typer.Exit(code=1) from e
    typer.echo(f"validation: {'passed' if report.ok else 'FAILED'}   spent ${usage.cost_usd:,.2f}")
    for p in report.problems:
        typer.echo(f"- {p}")
    typer.echo(f"next: hippo scenario {task} --review {sid}, then --approve {sid}")
    if not report.ok:
        raise typer.Exit(code=1)
