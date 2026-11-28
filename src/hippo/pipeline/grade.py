"""The grade stage: one stored run -> one validated ``GradeRow`` (SPEC §3.7).

Every measure keeps its own block on the row, and each step that runs built code gets
its own fresh sandbox. Nothing here is combined into a score.
"""

from __future__ import annotations

import json
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

from hippo.changes.apply import grading_hash
from hippo.changes.grade import grade_change_request
from hippo.changes.phase import CR_DIR
from hippo.config import ModelRef
from hippo.grade import drift, rubric
from hippo.grade.churn import compute_churn
from hippo.grade.drift import judge_worst_case_usd
from hippo.grade.grader import fact_scores, grade_workspace
from hippo.grade.hygiene import check_hygiene
from hippo.grade.schema import GradeRow
from hippo.grade.trajectory import grade_trajectory
from hippo.llm.base import BudgetExceeded
from hippo.pipeline.build import BuildSetup
from hippo.pipeline.context import RunContext
from hippo.pipeline.ledger import CapReached
from hippo.stakeholder.agent import clarify_row
from hippo.store import digest, hash_dir, hash_text
from hippo.tasks import Task

STAGE = "grades"
GRADE = "grade.json"
USAGE_KEYS = ("input_tokens", "output_tokens", "cost_usd", "turns", "wall_s")
_IGNORE = shutil.ignore_patterns("__pycache__")


def grade_key(
    ctx: RunContext,
    setup: BuildSetup,
    *,
    task: Task,
    fields: dict[str, Any],
    spec_stats: dict[str, Any],
    extra_tests_dir: Path | None = None,
) -> str:
    """The grade's artifact key: the run, what it is graded against, and every switch
    that changes what lands on the row."""
    cfg = ctx.cfg
    cr = setup.change_request
    judge = cfg.judge if cfg.rubric else None
    return ctx.store.key(
        STAGE,
        {
            "run": setup.key,
            "tests": task.tests_hash(),
            "facts": task.facts_hash(),
            "interface": hash_text(task.interface),
            "extra_tests": hash_dir(extra_tests_dir) if extra_tests_dir else None,
            "change_request": grading_hash(cr) if cr else None,
            "spec": digest(spec_stats),
        },
        {
            "task": task.id,
            "test_cmd": task.test_cmd,
            "sandbox": cfg.sandbox,
            "image": cfg.image,
            "fields": fields,
            "trajectory": cfg.trajectory,
            "judge": (
                {"model": judge.model_dump(), "prompts": [rubric.PROMPT_HASH, drift.PROMPT_HASH]}
                if judge
                else None
            ),
            "contaminated": ctx.contaminated.get(task.id),
        },
    )


@contextmanager
def _with_extra_tests(task: Task, extra_tests_dir: Path) -> Iterator[Task]:
    """The task with ``extra_tests_dir`` laid beside its hidden tests, in a scratch copy."""
    with tempfile.TemporaryDirectory(prefix="hippo-tests-") as tmp:
        merged = Path(tmp) / "tests"
        shutil.copytree(task.tests_dir, merged, ignore=_IGNORE)
        for src in sorted(p for p in Path(extra_tests_dir).rglob("*") if p.is_file()):
            if "__pycache__" in src.parts:
                continue
            dest = merged / src.relative_to(extra_tests_dir)
            if dest.exists():
                raise ValueError(f"extra test file {src} would replace the task's own {dest.name}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dest)
        yield replace(task, root=Path(tmp))


def _test_results(
    ctx: RunContext, task: Task, workspace: Path, extra_tests_dir: Path | None
) -> tuple[dict[str, str], dict[str, str]]:
    """Run the hidden tests once. Returns (the task's own results, all results)."""
    if extra_tests_dir is None:
        with ctx.sandbox() as sandbox:
            own = grade_workspace(task, workspace, sandbox)
        return own, own
    with _with_extra_tests(task, extra_tests_dir) as merged, ctx.sandbox() as sandbox:
        everything = grade_workspace(merged, workspace, sandbox)
    extra_files = {p.name for p in Path(extra_tests_dir).rglob("*.py")}
    own = {t: o for t, o in everything.items() if t.partition("::")[0] not in extra_files}
    return own, everything


def _judged(
    ctx: RunContext, task: Task, workspace: Path, judge: ModelRef | None
) -> tuple[Any, Any]:
    """Rubric and drift rows. Without a judge the rubric is ``None`` and drift comes
    from the ``--help`` rule alone. Judge calls are held against the experiment's cap."""
    if judge is None:
        with ctx.sandbox() as sandbox:
            drift_row, _ = drift.detect_drift(task, workspace, sandbox)
        return None, drift_row
    llm = ctx.client(judge.provider)
    worst = judge_worst_case_usd(task, workspace, judge)
    with ctx.ledger.hold(worst, spent_on="grade_judge", task=task.id) as held:
        try:
            rubric_row, usage = rubric.judge_rubric(
                task, workspace, llm, judge.model, budget_usd=held.budget_usd
            )
            held.charge(usage.cost_usd)
            with ctx.sandbox() as sandbox:
                drift_row, usage = drift.detect_drift(
                    task,
                    workspace,
                    sandbox,
                    llm=llm,
                    model=judge.model,
                    budget_usd=held.budget_usd - held.spent_usd,
                )
            held.charge(usage.cost_usd)
        except BudgetExceeded as e:
            raise CapReached(str(e)) from e
    return rubric_row, drift_row


def cr_start_turn(run_dir: Path) -> int | None:
    """The turn a stored run's change-request phase began at; ``None`` without one."""
    if not (run_dir / CR_DIR).is_dir():
        return None
    return int(json.loads((run_dir / CR_DIR / "usage.json").read_text())["start_turn"])


def depth_measures(
    ctx: RunContext,
    task: Task,
    run_dir: Path,
    *,
    max_turns: int,
    cr_start: int | None,
    judge: ModelRef | None,
    trajectory: bool,
) -> dict[str, Any]:
    """Hygiene, rubric, drift, trajectory and churn for one stored run (SPEC §3.7).

    The one sequence behind a run's grade and ``hippo grade``. ``max_turns`` is the
    build's own resolved turn budget (it scales the trajectory's area), and ``cr_start``
    the turn its change request began: the build's trajectory and churn stop there.
    Each step that runs built code gets a fresh sandbox. Raises ``CapReached`` when the
    experiment's cap cannot cover the judge calls.
    """
    workspace = run_dir / "workspace"
    with ctx.sandbox() as sandbox:
        hygiene_row = check_hygiene(task, workspace, sandbox)
    rubric_row, drift_row = _judged(ctx, task, workspace, judge)
    trajectory_row = None
    if trajectory:
        trajectory_row = grade_trajectory(
            task,
            run_dir,
            ctx.sandbox_factory,
            ctx.store,
            max_turns=max_turns,
            env={"sandbox": ctx.cfg.sandbox, "image": ctx.cfg.image},
            through_turn=cr_start,
        )
    return {
        "rubric": rubric_row,
        "hygiene": hygiene_row,
        "drift": drift_row,
        "trajectory": trajectory_row,
        "churn": compute_churn(run_dir, through_turn=cr_start),
    }


def _grade(
    ctx: RunContext,
    setup: BuildSetup,
    run_dir: Path,
    *,
    task: Task,
    fields: dict[str, Any],
    spec_stats: dict[str, Any],
    seed: int,
    profile: str,
    extra_tests_dir: Path | None,
) -> dict[str, Any]:
    cfg = ctx.cfg
    workspace = run_dir / "workspace"
    usage = json.loads((run_dir / "usage.json").read_text())
    own, everything = _test_results(ctx, task, workspace, extra_tests_dir)

    # A change request's snapshots follow the initial build's; the build's own
    # trajectory and churn stop where the request began.
    cr = setup.change_request if (run_dir / CR_DIR).is_dir() else None
    cr_row = None
    cr_start = cr_start_turn(run_dir) if cr is not None else None
    if cr is not None:
        with ctx.sandbox() as sandbox:
            cr_row = grade_change_request(task, cr, run_dir, own, sandbox)
        cr_row.churn = compute_churn(run_dir, after_turn=cr_start).ratio

    depth = depth_measures(
        ctx,
        task,
        run_dir,
        max_turns=setup.budget.max_turns,
        cr_start=cr_start,
        judge=cfg.judge if cfg.rubric else None,  # the judge is called only with rubric on
        trajectory=cfg.trajectory,
    )

    row: dict[str, Any] = {
        **fields,
        "run_id": setup.key[:16],
        "task": task.id,
        "builder": setup.builder.name,
        "model": setup.builder.model,
        "seed": seed,
        "pass_label": ctx.pass_label,
        "budget_profile": profile,
        **fact_scores(task, own),
        "test_results": everything,
        "usage": {k: usage[k] for k in USAGE_KEYS},
        "spec": spec_stats,
        "exit_reason": usage["exit_reason"],
        **depth,
        "clarify": clarify_row(run_dir),
        "change_request": cr_row,
    }
    if task.id in ctx.contaminated:
        row["contaminated"] = ctx.contaminated[task.id]
    # Validate against the analysis contract, then dump by alias so the "pass" keys
    # stay exactly as fact_scores writes them.
    return GradeRow.model_validate(row).model_dump(mode="json", by_alias=True)


def ensure_grade(
    ctx: RunContext,
    setup: BuildSetup,
    run_dir: Path,
    *,
    task: Task,
    fields: dict[str, Any],
    spec_stats: dict[str, Any],
    seed: int,
    profile: str,
    extra_tests_dir: Path | None = None,
) -> dict[str, Any]:
    """Grade a stored run unless its grade is already stored; return the row.

    Raises ``CapReached`` (and stores nothing) when a judge call is due and the
    experiment's cap cannot cover it.
    """
    store = ctx.store
    key = grade_key(
        ctx, setup, task=task, fields=fields, spec_stats=spec_stats, extra_tests_dir=extra_tests_dir
    )
    with ctx.lock(STAGE, key):
        if not store.exists(STAGE, key):
            row = _grade(
                ctx,
                setup,
                run_dir,
                task=task,
                fields=fields,
                spec_stats=spec_stats,
                seed=seed,
                profile=profile,
                extra_tests_dir=extra_tests_dir,
            )
            meta = {"task": task.id, "run": setup.key[:16], **fields}
            store.put(STAGE, key, {GRADE: json.dumps(row, indent=2)}, meta=meta)
            store.log("grade", **{**meta, "key": key})
        return json.loads((store.get(STAGE, key) / GRADE).read_text())
