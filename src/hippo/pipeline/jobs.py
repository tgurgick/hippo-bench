"""Jobs: one spec, one builder, one seed, whatever condition or track produced the spec.

Every flow (clean, hippo, authority dose, ingredient) turns its matrix into ``Job``s and
hands them to ``run_job``, which is the only caller of the build-and-grade seam.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from hippo.config import BuilderRef, ExperimentConfig, Profile
from hippo.pipeline.cells import seeds_for
from hippo.pipeline.context import RunContext
from hippo.pipeline.ledger import CapReached
from hippo.pipeline.seam import build_and_grade
from hippo.tasks import Task

Row = dict[str, Any]


@dataclass(frozen=True)
class Spec:
    text: str
    stats: dict[str, Any]  # SpecRow fields


Produced = Spec | Exception  # a spec, or why there is none


@dataclass(frozen=True)
class Job:
    label: str
    task: Task
    spec: Produced
    fields: dict[str, Any]  # format, condition, track, and whatever else names the spec
    builder: BuilderRef
    profile: Profile
    seed: int
    extra_tests_dir: Path | None = None
    # Fills the fields the grade stage does not know (directives, the hippo block).
    finish: Callable[[Row], Row] | None = None


@dataclass(frozen=True)
class Failure:
    label: str
    error: Exception


@dataclass
class Planned:
    """What one flow adds to a run: jobs to build, rows that need no build (specs that
    were scored only), and spec production that failed outright."""

    jobs: list[Job] = field(default_factory=list)
    spec_rows: list[Row] = field(default_factory=list)
    failures: list[Failure] = field(default_factory=list)
    skipped: int = 0  # specs the spend cap left out

    def extend(self, other: Planned) -> None:
        self.jobs += other.jobs
        self.spec_rows += other.spec_rows
        self.failures += other.failures
        self.skipped += other.skipped


def pmap[T, R](fn: Callable[[T], R], items: Sequence[T], workers: int) -> list[R]:
    """``fn`` over ``items`` on ``workers`` threads, results in input order."""
    if workers == 1:
        return [fn(item) for item in items]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(fn, items))


def builds_of(cfg: ExperimentConfig, condition: str) -> list[tuple[BuilderRef, Profile, int]]:
    """Builder x budget profile x replicate index, for one spec source in one condition."""
    return [
        (builder, profile, seed)
        for builder in cfg.builders
        for profile in cfg.profiles
        for seed in range(seeds_for(cfg, profile, condition))
    ]


def job_label(what: str, builder: BuilderRef, profile: str, seed: int) -> str:
    return f"{what} | {builder.name}:{builder.model} | {profile} | seed {seed}"


def produce[T](ctx: RunContext, label: str, make: Callable[[], T]) -> T | Exception:
    """Run one piece of spec production. A failure is returned, not raised, so that it
    takes down only the jobs that needed it."""
    try:
        return make()
    except CapReached as e:
        ctx.echo(f"SKIP  spec {label}: {e}")
        return e
    except Exception as e:  # a provider failure must not take the other specs down
        ctx.echo(f"FAIL  spec {label}: {type(e).__name__}: {e}")
        ctx.store.log("run", event="spec_failed", spec=label, error=repr(e))
        return e


def run_job(ctx: RunContext, job: Job) -> Row | Failure | None:
    """One job through the seam. ``None`` is a job the spend cap left out."""
    label, spec = job.label, job.spec
    if isinstance(spec, Exception):
        if isinstance(spec, CapReached):
            ctx.echo(f"SKIP  {label}: its spec was not produced")
            return None
        return Failure(label, spec)
    try:
        row = build_and_grade(
            ctx,
            task=job.task,
            spec_text=spec.text,
            spec_stats=spec.stats,
            fields=job.fields,
            builder=job.builder,
            profile=job.profile,
            seed=job.seed,
            extra_tests_dir=job.extra_tests_dir,
        )
        if job.finish is not None:
            row = job.finish(row)
    except CapReached as e:
        ctx.echo(f"SKIP  {label}: {e}")
        ctx.store.log("run", event="spend_cap_hit", cell=label)
        return None
    except Exception as e:  # one failed job must not lose the others' finished work
        ctx.echo(f"FAIL  {label}: {type(e).__name__}: {e}")
        ctx.store.log("run", event="cell_failed", cell=label, error=repr(e))
        return Failure(label, e)
    must, implied = row["facts"]["must"], row["goal_implied"]
    ctx.echo(
        f"OK    {label}: must {must['pass']}/{must['total']}  "
        f"goal-implied {implied['pass']}/{implied['total']}  "
        f"turns {row['usage']['turns']}  ({row['exit_reason']})"
    )
    return row
