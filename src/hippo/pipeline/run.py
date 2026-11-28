"""Run an experiment matrix: render, build, grade, report.

Every stage is keyed in the store, so a re-run skips finished work. A new
``pass_label`` gives builds fresh keys, which is how repeated passes are made.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from hippo.budgets import resolve_budget
from hippo.config import ExperimentConfig
from hippo.llm.base import get_client
from hippo.pipeline.build import API_KEY_ENV, build_setup
from hippo.pipeline.build import STAGE as RUNS
from hippo.pipeline.cells import Cell, PlannedTask, cells_for, check_config, resolve_tasks
from hippo.pipeline.context import LLMFactory, RunContext, make_context
from hippo.pipeline.grade import STAGE as GRADES
from hippo.pipeline.grade import grade_key
from hippo.pipeline.ledger import CapReached, logged_spend
from hippo.pipeline.report import write_report
from hippo.pipeline.seam import build_and_grade
from hippo.pipeline.specs import CleanSpec, render_clean_spec, stored_clean_spec
from hippo.sandbox.base import Sandbox
from hippo.sandbox.factory import SandboxFactory
from hippo.store import Store, check_name
from hippo.tasks import Task

Row = dict[str, Any]
SpecKey = tuple[str, str]  # (task id, format)
Rendered = CleanSpec | Exception  # a spec, or why there is none
CLEAN_FIELDS = {"condition": "clean", "track": "format"}


class RunIncomplete(RuntimeError):
    """Some cells failed. The report covers the rest; a re-run retries the failures."""


@dataclass(frozen=True)
class _Failure:
    label: str
    error: Exception


def _map[T, R](fn: Callable[[T], R], items: Sequence[T], workers: int) -> list[R]:
    """``fn`` over ``items`` on ``workers`` threads, results in input order."""
    if workers == 1:
        return [fn(item) for item in items]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(fn, items))


def _preflight(ctx: RunContext, tasks: list[PlannedTask]) -> None:
    """Everything that can be refused before the first paid call."""
    cfg = ctx.cfg
    for planned in tasks:
        for profile in cfg.profiles:
            resolve_budget(cfg, profile, planned.task.id, ctx.store)  # LookupError if uncalibrated
        if planned.contaminated is not None:
            ctx.contaminated[planned.task.id] = planned.contaminated
            if planned.contaminated:
                ctx.echo(f"NOTE  {planned.task.id}: the contamination probe flagged this task")
    if any(b.name == "claude_code" for b in cfg.builders):
        if not os.environ.get(API_KEY_ENV):
            raise RuntimeError(
                f"the claude_code builder needs {API_KEY_ENV} in the host environment"
            )
        if cfg.clarify.enabled or cfg.change_requests.enabled:
            ctx.echo(
                "NOTE  clarify mode and change requests apply to 'bare' builds only; "
                "claude_code rows carry neither"
            )


def _render_all(ctx: RunContext, wanted: list[tuple[Task, str]]) -> dict[SpecKey, Rendered]:
    """Render each spec once, however many cells build it."""

    def render(item: tuple[Task, str]) -> Rendered:
        task, fmt = item
        try:
            return render_clean_spec(ctx, task, fmt)
        except CapReached as e:
            ctx.echo(f"SKIP  spec {task.id} | {fmt}: {e}")
            return e
        except Exception as e:  # a provider failure must not take the other specs down
            ctx.echo(f"FAIL  spec {task.id} | {fmt}: {type(e).__name__}: {e}")
            ctx.store.log("run", event="spec_failed", task=task.id, format=fmt, error=repr(e))
            return e

    specs = _map(render, wanted, ctx.cfg.concurrency)
    return {(task.id, fmt): spec for (task, fmt), spec in zip(wanted, specs, strict=True)}


def _run_cell(ctx: RunContext, cell: Cell, spec: Rendered) -> Row | _Failure | None:
    """One cell through the seam. ``None`` is a cell the spend cap left out."""
    label = cell.label()
    if isinstance(spec, Exception):
        if isinstance(spec, CapReached):
            ctx.echo(f"SKIP  {label}: its spec was not rendered")
            return None
        return _Failure(label, spec)
    try:
        row = build_and_grade(
            ctx,
            task=cell.task,
            spec_text=spec.text,
            spec_stats=spec.stats,
            fields={"format": cell.format, **CLEAN_FIELDS},
            builder=cell.builder,
            profile=cell.profile,
            seed=cell.seed,
        )
    except CapReached as e:
        ctx.echo(f"SKIP  {label}: {e}")
        ctx.store.log("run", event="spend_cap_hit", cell=label)
        return None
    except Exception as e:  # one failed cell must not lose the others' finished work
        ctx.echo(f"FAIL  {label}: {type(e).__name__}: {e}")
        ctx.store.log("run", event="cell_failed", cell=label, error=repr(e))
        return _Failure(label, e)
    must, implied = row["facts"]["must"], row["goal_implied"]
    ctx.echo(
        f"OK    {label}: must {must['pass']}/{must['total']}  "
        f"goal-implied {implied['pass']}/{implied['total']}  "
        f"turns {row['usage']['turns']}  ({row['exit_reason']})"
    )
    return row


def run_context(ctx: RunContext) -> list[Row]:
    """Run the clean matrix in ``ctx`` and write the report. Rows come back in matrix
    order whatever order the workers finished in.

    Raises ``RunIncomplete`` after the report is written if any cell failed.
    """
    cfg = ctx.cfg
    tasks = resolve_tasks(cfg, ctx.store)
    _preflight(ctx, tasks)
    cells = cells_for(cfg, tasks)
    specs = _render_all(ctx, [(p.task, fmt) for p in tasks for fmt in cfg.formats])
    outcomes = _map(
        lambda cell: _run_cell(ctx, cell, specs[(cell.task.id, cell.format)]),
        cells,
        cfg.concurrency,
    )
    rows = [o for o in outcomes if isinstance(o, dict)]
    failures = [o for o in outcomes if isinstance(o, _Failure)]
    out = write_report(
        ctx,
        rows,
        planned=len(cells),
        tasks={p.task.id: p.task for p in tasks},
        spec_texts={k: s.text for k, s in specs.items() if isinstance(s, CleanSpec)},
    )
    skipped = len(cells) - len(rows) - len(failures)
    if skipped:
        ctx.echo(f"STOP  spend cap ${cfg.max_cost_usd:.2f}: {skipped} cells not built")
    if failures:
        raise RunIncomplete(
            f"{len(failures)} of {len(cells)} cells failed (first: {failures[0].label}); "
            f"the report in {out} covers the rest, and a re-run retries them"
        ) from failures[0].error
    return rows


def run_experiment(
    cfg: ExperimentConfig,
    store: Store,
    *,
    pass_label: str = "main",
    llm_factory: LLMFactory = get_client,
    sandbox_factory: SandboxFactory | None = None,
    echo: Callable[[str], None] = print,
) -> list[Row]:
    """Run one pass of an experiment and return its graded rows."""
    check_name(pass_label)  # before any spend: it becomes a report directory
    check_config(cfg)
    ctx = make_context(
        cfg,
        store,
        pass_label=pass_label,
        llm_factory=llm_factory,
        sandbox_factory=sandbox_factory,
        echo=echo,
    )
    return run_context(ctx)


def _no_sandbox() -> Sandbox:
    raise RuntimeError("status makes no sandboxes")


def status(cfg: ExperimentConfig, store: Store, pass_label: str = "main") -> dict[str, Any]:
    """Progress across the matrix, read from the store. Runs nothing and spends nothing."""
    check_config(cfg)
    ctx = make_context(cfg, store, pass_label=pass_label, sandbox_factory=_no_sandbox)
    tasks = resolve_tasks(cfg, store)
    ctx.contaminated.update(
        {p.task.id: p.contaminated for p in tasks if p.contaminated is not None}
    )
    specs = {
        (p.task.id, fmt): stored_clean_spec(cfg, store, p.task, fmt)
        for p in tasks
        for fmt in cfg.formats
    }
    by_profile = {p: {"planned": 0, "built": 0, "graded": 0} for p in cfg.profiles}
    for cell in cells_for(cfg, tasks):
        counts = by_profile[cell.profile]
        counts["planned"] += 1
        spec = specs[(cell.task.id, cell.format)]
        if spec is None:
            continue
        try:
            setup = build_setup(
                cfg,
                store,
                pass_label,
                task=cell.task,
                spec_text=spec.text,
                builder=cell.builder,
                profile=cell.profile,
                seed=cell.seed,
            )
        except LookupError:
            continue  # a tight build with no calibration yet: not built
        if not store.exists(RUNS, setup.key):
            continue
        counts["built"] += 1
        fields = {"format": cell.format, **CLEAN_FIELDS}
        key = grade_key(ctx, setup, task=cell.task, fields=fields, spec_stats=spec.stats)
        counts["graded"] += store.exists(GRADES, key)
    return {
        "experiment": cfg.name,
        "pass_label": pass_label,
        "specs": {"planned": len(specs), "rendered": sum(s is not None for s in specs.values())},
        "planned": sum(c["planned"] for c in by_profile.values()),
        "built": sum(c["built"] for c in by_profile.values()),
        "graded": sum(c["graded"] for c in by_profile.values()),
        "by_profile": by_profile,
        "spent_usd": round(logged_spend(store, cfg.name, pass_label), 4),
        "cap_usd": cfg.max_cost_usd,
    }
