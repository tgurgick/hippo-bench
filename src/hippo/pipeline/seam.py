"""The one route from a spec to a graded row. Every condition and track goes through it."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from hippo.config import BuilderRef, Profile
from hippo.pipeline.build import build_setup, ensure_build
from hippo.pipeline.context import RunContext
from hippo.pipeline.grade import ensure_grade
from hippo.sandbox.factory import refuse_local_for_repo_task
from hippo.tasks import Task

# Row fields the pipeline sets itself, and names the store's metadata and logs use.
RESERVED_FIELDS = frozenset(
    {"run_id", "task", "builder", "model", "seed", "pass_label", "budget_profile"}
    | {"stage", "key", "run", "created", "ts"}
)


def build_and_grade(
    ctx: RunContext,
    *,
    task: Task,
    spec_text: str,
    spec_stats: dict[str, Any],
    fields: dict[str, Any],
    builder: BuilderRef,
    profile: Profile,
    seed: int,
    extra_tests_dir: Path | None = None,
) -> dict[str, Any]:
    """Build one spec with one builder, grade the result, and return the validated row.

    This is the seam between "how a spec came to be" and "what a builder made of it".
    The caller produces the spec (a clean render, a writer's spec from a degraded
    bundle, a ``no_spec`` baseline, an ablated or composed spec) and says what it is in
    ``fields``; everything after that is the same for every condition and track.

    Arguments:

    * ``ctx``: the run's shared state (config, store, spend ledger, LLM clients,
      sandbox factories); see ``make_context``.
    * ``task``: the task whose hidden tests and facts grade the build. The builder is
      never shown it; it gets ``spec_text`` as ``SPEC.md`` and nothing else.
    * ``spec_text`` / ``spec_stats``: the spec and its ``SpecRow`` fields (``tokens``,
      ``words``, ``sections``, and any of ``fidelity_coverage``, ``fidelity_failed``,
      ``ingredients``).
    * ``fields``: row fields that say where the spec came from. ``format`` is
      required; ``condition``, ``track``, ``level``, ``scenario`` and ``writer`` are
      the usual others. Any extra key is kept on the row. They are part of the grade
      key, not the run key: two specs with the same text share a build.
    * ``builder``, ``profile``, ``seed``: the cell. The budget, clarify mode and the
      change-request phase are resolved from the config (``build_setup``).
    * ``extra_tests_dir``: a directory of further hidden tests (a scenario's directive
      tests) run in the same grading sandbox as the task's own. Their outcomes land in
      the row's ``test_results``; the ``tests``, ``facts`` and ``goal_implied`` tallies
      still count the task's own tests only.

    Both stages are resumable: a stored run or grade is returned without new work or
    spend. Raises ``CapReached`` (storing nothing) when the experiment's cap cannot
    cover a full-budget build or a due judge call, and ``LookupError`` for a tight
    build whose task has no calibration. A provider failure propagates.

    The returned dict is a ``GradeRow`` dumped by alias. To add fields the grade stage
    does not know (``hippo``, ``spec_score``, ``directives``), set them on the returned
    dict before it goes into ``results.jsonl``.
    """
    refuse_local_for_repo_task(ctx.cfg.sandbox, task)  # before anything executes
    if "format" not in fields:
        raise ValueError("fields needs 'format': a format id, or 'no_spec'")
    clash = sorted(RESERVED_FIELDS & set(fields))
    if clash:
        raise ValueError(f"fields may not set {clash}; the pipeline fills those itself")
    setup = build_setup(
        ctx.cfg,
        ctx.store,
        ctx.pass_label,
        task=task,
        spec_text=spec_text,
        builder=builder,
        profile=profile,
        seed=seed,
    )
    meta = {**fields, "profile": profile, "seed": seed, "experiment": ctx.cfg.name}
    run_dir = ensure_build(ctx, setup, task=task, spec_text=spec_text, meta=meta)
    return ensure_grade(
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
