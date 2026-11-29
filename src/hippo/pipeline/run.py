"""Run an experiment matrix: produce the specs, build, grade, report.

Every stage is keyed in the store, so a re-run skips finished work. A new
``pass_label`` gives builds fresh keys, which is how repeated passes are made.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

from hippo.budgets import resolve_budget
from hippo.config import ExperimentConfig
from hippo.llm.base import get_client
from hippo.pipeline.build import API_KEY_ENV
from hippo.pipeline.cells import PlannedTask, check_config, resolve_tasks
from hippo.pipeline.clean import CLEAN, clean_planned
from hippo.pipeline.context import LLMFactory, RunContext, make_context
from hippo.pipeline.dose import dose_planned, dose_units
from hippo.pipeline.hippo import fill_ceilings, hippo_planned
from hippo.pipeline.jobs import Failure, Planned, pmap, run_job
from hippo.pipeline.ledger import run_lock
from hippo.pipeline.report import write_report
from hippo.pipeline.scenarios import TaskScenarios, blockers, resolve_scenarios
from hippo.pipeline.written import HIPPO
from hippo.sandbox.factory import SandboxFactory
from hippo.store import Store, check_name

Row = dict[str, Any]


class RunIncomplete(RuntimeError):
    """Some cells failed. The report covers the rest; a re-run retries the failures."""


def _preflight(ctx: RunContext, tasks: list[PlannedTask]) -> list[TaskScenarios]:
    """Everything that can be refused before the first paid call. Returns the approved
    scenarios of each task (empty without the hippo condition)."""
    cfg = ctx.cfg
    for planned in tasks:
        meta = planned.task.meta
        if cfg.sandbox == "local" and meta is not None and meta.repo_url:
            # The local sandbox runs the reference, the hidden tests and the build on
            # this machine. That is for hand-written fixtures only, never fetched code.
            raise ValueError(
                f"{planned.task.id} was ingested from a repository; sandbox 'local' would "
                "run its code on this machine. Use sandbox: docker."
            )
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
    if HIPPO not in cfg.conditions:
        return []
    found = resolve_scenarios(cfg, tasks)
    for ts in found:
        for refused in ts.refused:
            ctx.echo(f"REFUSED  scenario {refused}; it is not used")
    problems = blockers(cfg, found)
    if problems:
        raise ValueError("the hippo condition cannot run yet:\n- " + "\n- ".join(problems))
    dose_units(cfg, found)  # a dose variant that fails the integrity check stops the run here
    return found


def _run(ctx: RunContext) -> list[Row]:
    cfg = ctx.cfg
    tasks = resolve_tasks(cfg, ctx.store)
    found = _preflight(ctx, tasks)
    planned = Planned()
    spec_texts: dict[tuple[str, str], str] = {}
    if CLEAN in cfg.conditions:
        clean, spec_texts = clean_planned(ctx, tasks)
        planned.extend(clean)
    if HIPPO in cfg.conditions:
        # The regular matrix is written before the dose samples: the base dose variant
        # is the same bundle, and its specs are then read back instead of written twice.
        planned.extend(hippo_planned(ctx, found))
        planned.extend(dose_planned(ctx, found))
    jobs = planned.jobs
    outcomes = pmap(lambda job: run_job(ctx, job), jobs, cfg.concurrency)
    rows = [o for o in outcomes if isinstance(o, dict)]
    fill_ceilings(rows)
    failures = planned.failures + [o for o in outcomes if isinstance(o, Failure)]
    missing = [j.label for j, o in zip(jobs, outcomes, strict=True) if not isinstance(o, dict)]
    missing += [f"{f.label} (specs not written or scored)" for f in planned.failures]
    out = write_report(
        ctx,
        rows + planned.spec_rows,
        planned=len(jobs),
        missing=missing,
        tasks={p.task.id: p.task for p in tasks},
        spec_texts=spec_texts,
    )
    skipped = sum(o is None for o in outcomes) + planned.skipped
    if skipped:
        ctx.echo(f"STOP  spend cap ${cfg.max_cost_usd:.2f}: {skipped} cells not built")
    if failures:
        raise RunIncomplete(
            f"{len(failures)} of {len(jobs) + len(planned.failures)} cells failed "
            f"(first: {failures[0].label}); the report in {out} covers the rest, and a "
            "re-run retries them"
        ) from failures[0].error
    return rows + planned.spec_rows


def run_context(ctx: RunContext) -> list[Row]:
    """Run the experiment in ``ctx`` and write the report. Build rows come back in matrix
    order whatever order the workers finished in, followed by the rows of specs that
    were scored without a build (they have no ``tests`` key).

    Raises ``RunIncomplete`` after the report is written if any cell failed, and
    ``PassBusy`` if another process is running the same experiment and pass.
    """
    with run_lock(ctx.store, ctx.cfg.name, ctx.pass_label):
        ctx.ledger.reseed()  # the context was made before the lock was held
        return _run(ctx)


def run_experiment(
    cfg: ExperimentConfig,
    store: Store,
    *,
    pass_label: str = "main",
    llm_factory: LLMFactory = get_client,
    sandbox_factory: SandboxFactory | None = None,
    echo: Callable[[str], None] = print,
) -> list[Row]:
    """Run one pass of an experiment and return its rows."""
    check_name(pass_label)  # before any spend: it becomes a report directory
    check_config(cfg)
    # The ledger reads the pass's earlier spend when the context is made, so that
    # happens under the lock: no other run of this pass can still be charging.
    with run_lock(store, cfg.name, pass_label):
        ctx = make_context(
            cfg,
            store,
            pass_label=pass_label,
            llm_factory=llm_factory,
            sandbox_factory=sandbox_factory,
            echo=echo,
        )
        return _run(ctx)
