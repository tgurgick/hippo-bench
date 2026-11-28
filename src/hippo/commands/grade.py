"""``hippo grade``: re-grade one stored run with the depth measures (SPEC §3.7 items
3, 4, 5, 7 and 8): rubric, hygiene, spec drift, trajectory and churn.

Each measure keeps its own block in ``extras.json``; nothing is combined.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import typer

from hippo.config import ModelRef, load_config
from hippo.grade import drift, rubric
from hippo.grade.churn import compute_churn
from hippo.grade.hygiene import check_hygiene
from hippo.grade.trajectory import grade_trajectory
from hippo.llm.base import LLMClient, get_client
from hippo.sandbox.base import Sandbox
from hippo.sandbox.factory import default_sandbox_factory
from hippo.store import META, Store, hash_dir, hash_text
from hippo.tasks import Task, resolve_task

STAGE = "grade_extras"
EXTRAS = "extras.json"
# The drift prompt also lists the surface the rule found, which is only known after the
# sandbox run; the estimate allows this many characters for it.
SURFACE_ALLOWANCE_CHARS = 4_000


def judge_bound_usd(task: Task, digest: str, judge: ModelRef | None) -> float:
    """Upper bound for the two judge calls (rubric and drift) on a build with this code
    digest. ``"x" * rubric.MAX_DIGEST_CHARS`` stands in for a build not made yet."""
    if judge is None:
        return 0.0
    total = rubric.worst_case_usd(
        judge.provider,
        judge.model,
        len(drift.PROMPT)
        + len(drift.drift_prompt(task.interface, [], digest))
        + SURFACE_ALLOWANCE_CHARS,
    )
    facts = rubric.rubric_facts(task)
    if facts:
        prompt_chars = len(rubric.PROMPT) + len(rubric.rubric_prompt(facts, digest))
        total += rubric.worst_case_usd(judge.provider, judge.model, prompt_chars)
    return total


def judge_worst_case_usd(task: Task, workspace_dir: Path, judge: ModelRef | None) -> float:
    """Upper bound for the two judge calls (rubric and drift) on one build."""
    return judge_bound_usd(task, rubric.code_digest(workspace_dir), judge)


def grade_extras(
    task: Task,
    run_dir: Path,
    store: Store,
    sandbox_factory: Callable[[], Sandbox],
    *,
    max_turns: int,
    env: dict[str, Any],
    llm: LLMClient | None,
    judge_model: str | None,
    budget_usd: float,
) -> tuple[dict[str, Any], float]:
    """Every depth measure for one run, and what the judge calls cost.

    Without a judge the rubric is ``None`` and drift comes from the rule alone.
    """
    workspace = run_dir / "workspace"
    spent = 0.0
    rubric_row = None
    if llm is not None and judge_model is not None:
        rubric_row, usage = rubric.judge_rubric(
            task, workspace, llm, judge_model, budget_usd=budget_usd
        )
        spent += usage.cost_usd
    # Hygiene and drift both run built code, so each gets its own throwaway sandbox.
    sandbox = sandbox_factory()
    try:
        hygiene_row = check_hygiene(task, workspace, sandbox)
    finally:
        sandbox.close()
    sandbox = sandbox_factory()
    try:
        drift_row, usage = drift.detect_drift(
            task, workspace, sandbox, llm=llm, model=judge_model, budget_usd=budget_usd - spent
        )
    finally:
        sandbox.close()
    spent += usage.cost_usd
    trajectory_row = grade_trajectory(
        task, run_dir, sandbox_factory, store, max_turns=max_turns, env=env
    )
    extras = {
        "rubric": rubric_row.model_dump() if rubric_row else None,
        "hygiene": hygiene_row.model_dump(),
        "drift": drift_row.model_dump(),
        "trajectory": trajectory_row.model_dump(),
        "churn": compute_churn(run_dir).model_dump(),
    }
    return extras, spent


def built_by_mock(run_dir: Path) -> bool:
    """Whether the run's own stored metadata says a mock builder made it. A run that
    does not say (a bare directory, an older run) counts as built by a real model."""
    meta_path = run_dir / META
    if not meta_path.is_file():
        return False
    builder = json.loads(meta_path.read_text()).get("builder")
    return isinstance(builder, dict) and builder.get("provider") == "mock"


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
    worst = judge_worst_case_usd(t, run_dir / "workspace", cfg.judge)
    typer.echo(
        f"grade {run_dir.name}: judge calls worst case ${worst:,.2f}   "
        f"experiment cap ${cfg.max_cost_usd:,.2f}"
    )
    if cfg.judge is None:
        typer.echo("no judge in the config: rubric skipped, drift from the --help rule only")
    if estimate_only:
        raise typer.Exit()
    if worst > cfg.max_cost_usd:
        typer.echo("worst case is above the experiment's max_cost_usd; not started")
        raise typer.Exit(code=1)
    env = {"sandbox": cfg.sandbox, "image": cfg.image}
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
            "max_turns": cfg.budget.max_turns,
            **env,
        },
    )
    if not s.exists(STAGE, key):
        if worst > 0 and not yes:
            typer.confirm("This run makes paid API calls. Continue?", abort=True)
        if cfg.sandbox == "local" and not built_by_mock(run_dir):
            # The config is not the run: a real model's workspace must never execute
            # on the host, whatever config it is graded with.
            raise typer.BadParameter(
                f"{run_dir.name} was not built by a mock builder (per its {META}); "
                "grade it with sandbox 'docker', not 'local'"
            )
        try:
            factory = default_sandbox_factory(cfg)
        except ValueError as e:
            raise typer.BadParameter(str(e)) from e
        extras, spent = grade_extras(
            t,
            run_dir,
            s,
            factory,
            max_turns=cfg.budget.max_turns,
            env=env,
            llm=get_client(cfg.judge.provider) if cfg.judge else None,
            judge_model=cfg.judge.model if cfg.judge else None,
            budget_usd=cfg.max_cost_usd,
        )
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
