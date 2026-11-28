"""``hippo change draft|validate <task>``: author and check change requests (SPEC §3.12)."""

from __future__ import annotations

import json
from pathlib import Path

import typer

from hippo.store import Store
from hippo.tasks import Task, load_task


def _task(task: str, tasks_dir: Path) -> Task:
    root = tasks_dir / task
    if not (root / "task.yaml").exists():
        raise typer.BadParameter(f"{root} is not an ingested task")
    return load_task(root)


def _draft(
    task: Task, cr_id: str, provider: str, model: str, cap: float, estimate_only: bool, yes: bool
) -> None:
    from hippo.changes.draft import DraftError, draft_change_request, worst_case_usd
    from hippo.config import ModelRef
    from hippo.llm.base import get_client

    ref = ModelRef.model_validate({"provider": provider, "model": model})
    worst = worst_case_usd(task, ref.provider, ref.model)
    typer.echo(f"draft {cr_id} for {task.id}: worst case ${worst:,.2f}   budget ${cap:,.2f}")
    if estimate_only:
        raise typer.Exit()
    if worst > 0 and not yes:
        typer.confirm("This makes a paid API call. Continue?", abort=True)
    try:
        result = draft_change_request(
            task, cr_id, get_client(ref.provider), ref.provider, ref.model, cap
        )
    except DraftError as e:
        typer.echo(f"not drafted: {e}")
        raise typer.Exit(code=1) from e
    typer.echo(f"draft: {result.path}  (cost ${result.usage.cost_usd:.4f})")
    typer.echo(
        f"edit it, add reference_overlay/, move it to {task.root / 'changes' / cr_id}, "
        f"then run: hippo change validate {task.root.name}"
    )


def _validate(task: Task, cr_id: str | None, image: str) -> None:
    from hippo.changes.model import list_change_requests
    from hippo.changes.validate import validate_change_request
    from hippo.sandbox.docker import DockerSandbox

    crs = [c for c in list_change_requests(task.root) if cr_id in (None, c.id)]
    if not crs:
        typer.echo(f"no change request to validate under {task.root / 'changes'}")
        raise typer.Exit(code=1)
    failed = False
    for cr in crs:
        # The reference is untrusted code: it only ever runs in the no-network container.
        sandbox = DockerSandbox(image)
        try:
            report = validate_change_request(task, cr, sandbox)
        finally:
            sandbox.close()
        (cr.root / "reference_check.json").write_text(json.dumps(report, indent=2))
        bad = len(report["cr_tests_not_passing"])
        typer.echo(
            f"{cr.id}: {'ok' if report['ok'] else 'NOT VALID'}  "
            f"({report['cr_tests'] - bad} of {report['cr_tests']} CR tests pass on the reference)"
        )
        if not report["ok"]:
            failed = True
            typer.echo(json.dumps(report, indent=2))
    if failed:
        raise typer.Exit(code=1)


def command(
    action: str = typer.Argument(help="'draft' or 'validate'."),
    task: str = typer.Argument(help="Task id under the tasks dir, e.g. 'ordex'."),
    cr: str = typer.Option(None, "--cr", help="CR id. Required for draft; optional for validate."),
    provider: str = typer.Option("anthropic", help="Drafting model's provider."),
    model: str = typer.Option(None, help="Drafting model id, pinned exactly."),
    max_cost_usd: float = typer.Option(2.0, "--max-cost-usd", help="Budget for one draft."),
    estimate_only: bool = typer.Option(False, "--estimate", help="Print the cost and stop."),
    yes: bool = typer.Option(False, "--yes", help="Skip the confirmation for paid calls."),
    image: str = typer.Option("hippo-bench/python:3.12-v1", help="Sandbox image."),
    tasks_dir: Path = typer.Option(Path("tasks"), "--tasks-dir", help="Where tasks live."),
    store: Path = typer.Option(Path("artifacts"), "--store", help="Artifact store root."),
) -> None:
    """Draft a change request with a model, or validate change requests on the reference."""
    t = _task(task, tasks_dir)
    if action == "validate":
        _validate(t, cr, image)
    elif action == "draft":
        if cr is None or model is None:
            raise typer.BadParameter("draft needs --cr and --model")
        _draft(t, cr, provider, model, max_cost_usd, estimate_only, yes)
    else:
        raise typer.BadParameter("action must be 'draft' or 'validate'")
    Store(store).log("change", action=action, task=t.id, cr=cr)
