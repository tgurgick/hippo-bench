"""The clean condition's part of a run: render each spec once, plan every build of it."""

from __future__ import annotations

from hippo.pipeline.cells import PlannedTask, clean_formats
from hippo.pipeline.context import RunContext
from hippo.pipeline.ingredient import INGREDIENT, expand
from hippo.pipeline.jobs import Job, Planned, Produced, Spec, builds_of, job_label, pmap, produce
from hippo.pipeline.specs import render_clean_spec
from hippo.tasks import Task

CLEAN = "clean"
SpecKey = tuple[str, str]  # (task id, format)


def _render(ctx: RunContext, task: Task, fmt: str) -> Spec:
    spec = render_clean_spec(ctx, task, fmt)
    return Spec(spec.text, spec.stats)


def clean_planned(ctx: RunContext, tasks: list[PlannedTask]) -> tuple[Planned, dict[SpecKey, str]]:
    """Render every clean spec (and, on the ingredient track, tag it and add its ablated
    and composed variants), then plan builder x profile x seed for each.

    Returns the plan and the spec texts by (task id, format), for the report's examples.
    """
    cfg = ctx.cfg
    wanted = [(p.task, fmt) for p in tasks for fmt in clean_formats(cfg)]
    rendered = pmap(
        lambda tf: produce(ctx, f"{tf[0].id} | {tf[1]}", lambda: _render(ctx, *tf)),
        wanted,
        cfg.concurrency,
    )
    specs: dict[SpecKey, Produced] = {
        (task.id, fmt): spec for (task, fmt), spec in zip(wanted, rendered, strict=True)
    }
    if cfg.track == INGREDIENT:
        specs = expand(ctx, [p.task for p in tasks], specs)
    by_id = {p.task.id: p.task for p in tasks}
    planned = Planned()
    for (task_id, fmt), spec in specs.items():
        for builder, profile, seed in builds_of(cfg, CLEAN):
            planned.jobs.append(
                Job(
                    label=job_label(f"{task_id} | {fmt}", builder, profile, seed),
                    task=by_id[task_id],
                    spec=spec,
                    fields={"format": fmt, "condition": CLEAN, "track": cfg.track},
                    builder=builder,
                    profile=profile,
                    seed=seed,
                )
            )
    texts = {key: spec.text for key, spec in specs.items() if isinstance(spec, Spec)}
    return planned, texts
