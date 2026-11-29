"""``hippo grade``: re-grade one stored run with the depth measures (SPEC §3.7 items
3, 4, 5, 7 and 8): rubric, hygiene, spec drift, trajectory and churn.

The measures come from the pipeline's own grading sequence (``depth_measures``), read
with the run's own budget profile and change-request start turn, so a re-grade says
what the run's grade row says. Judge calls are charged to the experiment's ledger under
the pass lock. Each measure keeps its own block in ``extras.json``; nothing is combined.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import typer

from hippo.budgets import resolve_budget
from hippo.config import load_config
from hippo.grade import drift, rubric
from hippo.grade.drift import judge_bound_usd, judge_worst_case_usd
from hippo.pipeline.context import RunContext, make_context
from hippo.pipeline.grade import cr_start_turn, depth_measures
from hippo.pipeline.ledger import CapReached, PassBusy, run_lock
from hippo.sandbox.factory import refuse_local_for_repo_task
from hippo.store import META, Store, check_name, hash_dir, hash_text
from hippo.tasks import Task, resolve_task

STAGE = "grade_extras"
EXTRAS = "extras.json"
__all__ = ["command", "judge_bound_usd", "judge_worst_case_usd"]


def run_meta(run_dir: Path) -> dict[str, Any]:
    """The run's own stored metadata; empty for a bare directory."""
    path = run_dir / META
    return json.loads(path.read_text()) if path.is_file() else {}


def built_by_mock(run_dir: Path) -> bool:
    """Whether the run's own stored metadata says a mock builder made it. A run that
    does not say (a bare directory, an older run) counts as built by a real model."""
    builder = run_meta(run_dir).get("builder")
    return isinstance(builder, dict) and builder.get("provider") == "mock"


def grade_extras(
    ctx: RunContext, task: Task, run_dir: Path, *, max_turns: int, cr_start: int | None
) -> dict[str, Any]:
    """Every depth measure for one run, as ``extras.json`` holds them.

    Without a judge the rubric is ``None`` and drift comes from the rule alone.
    """
    rows = depth_measures(
        ctx,
        task,
        run_dir,
        max_turns=max_turns,
        cr_start=cr_start,
        judge=ctx.cfg.judge,
        trajectory=True,
    )
    return {name: row.model_dump() if row else None for name, row in rows.items()}


def _resolve_run(run: str, store: Store) -> Path:
    if Path(run).is_dir():
        return Path(run)
    try:
        return store.get("runs", run)
    except KeyError as e:
        raise typer.BadParameter(f"{run!r} is neither a directory nor a run in {store.root}") from e


def command(
    run: str = typer.Argument(help="A run key (or its 16-character id) or a run directory."),
    task: str = typer.Option(..., "--task", help="Task reference, e.g. 'repo:ordex'."),
    config: Path = typer.Option(
        ..., "--config", "-c", help="Experiment YAML: judge, budget, sandbox and image."
    ),
    pass_label: str = typer.Option("main", "--pass-label", help="The pass whose cap is charged."),
    estimate_only: bool = typer.Option(False, "--estimate", help="Print the cost cap and stop."),
    yes: bool = typer.Option(False, "--yes", help="Skip the confirmation for paid runs."),
    store: Path = typer.Option(Path("artifacts"), "--store", help="Artifact store root."),
) -> None:
    """Re-grade one stored run: rubric, hygiene, spec drift, trajectory and churn."""
    cfg = load_config(config)
    s = Store(store)
    run_dir = _resolve_run(run, s)
    if not (run_dir / "workspace").is_dir():
        raise typer.BadParameter(f"{run_dir} holds no workspace/; it is not a finished run")
    t = resolve_task(task, Path(cfg.tasks_dir))
    try:
        check_name(pass_label)
        # The run's own budget, not the config's standard one: a tight run's trajectory
        # area is over the turns that run was given.
        profile = run_meta(run_dir).get("profile") or "standard"
        max_turns = resolve_budget(cfg, profile, t.id, s).max_turns
    except (ValueError, LookupError) as e:
        raise typer.BadParameter(str(e)) from e
    cr_start = cr_start_turn(run_dir)
    worst = judge_worst_case_usd(t, run_dir / "workspace", cfg.judge)
    typer.echo(
        f"grade {run_dir.name}: judge calls worst case ${worst:,.2f}   "
        f"experiment cap ${cfg.max_cost_usd:,.2f}"
    )
    if cfg.judge is None:
        typer.echo("no judge in the config: rubric skipped, drift from the --help rule only")
    if estimate_only:
        raise typer.Exit()
    key = s.key(
        STAGE,
        {
            "run": run_dir.name,
            "workspace": hash_dir(run_dir / "workspace"),
            "tests": t.tests_hash(),
            "facts": t.facts_hash(),
            "interface": hash_text(t.interface),
            "prompts": [rubric.PROMPT_HASH, drift.PROMPT_HASH],
        },
        {
            "judge": cfg.judge.model_dump() if cfg.judge else None,
            "max_turns": max_turns,
            "through_turn": cr_start,
            "sandbox": cfg.sandbox,
            "image": cfg.image,
        },
    )
    if not s.exists(STAGE, key):
        if worst > 0 and not yes:
            typer.confirm("This run makes paid API calls. Continue?", abort=True)
        try:
            refuse_local_for_repo_task(cfg.sandbox, t)
        except ValueError as e:
            raise typer.BadParameter(str(e)) from e
        if cfg.sandbox == "local" and not built_by_mock(run_dir):
            # The config is not the run: a real model's workspace must never execute
            # on the host, whatever config it is graded with.
            raise typer.BadParameter(
                f"{run_dir.name} was not built by a mock builder (per its {META}); "
                "grade it with sandbox 'docker', not 'local'"
            )
        try:
            # The ledger is opened under the pass lock, so the judge calls count
            # against what the pass has left, not against a fresh cap.
            with run_lock(s, cfg.name, pass_label):
                ctx = make_context(cfg, s, pass_label=pass_label, echo=typer.echo)
                before = ctx.ledger.spent_usd
                extras = grade_extras(ctx, t, run_dir, max_turns=max_turns, cr_start=cr_start)
                spent = ctx.ledger.spent_usd - before
        except ValueError as e:
            raise typer.BadParameter(str(e)) from e
        except (CapReached, PassBusy) as e:
            typer.echo(f"not graded: {e}")
            raise typer.Exit(code=1) from e
        s.put(
            STAGE,
            key,
            {EXTRAS: json.dumps(extras, indent=2)},
            meta={"task": t.id, "run": run_dir.name, "judge_cost_usd": spent},
        )
        s.log(STAGE, task=t.id, run=run_dir.name, key=key, judge_cost_usd=spent)
    path = s.get(STAGE, key) / EXTRAS
    typer.echo(path.read_text())
    typer.echo(f"extras: {path}")
