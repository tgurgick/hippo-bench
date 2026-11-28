"""The dry-run cost estimate for an experiment (``hippo run --estimate``). No API calls."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from hippo.budgets import FALLBACK_FRACTION_OF_CAP, PlannedBuild, estimate_cost, history_rows
from hippo.config import BuilderRef, ExperimentConfig, Profile
from hippo.grade.drift import judge_bound_usd
from hippo.grade.rubric import MAX_DIGEST_CHARS
from hippo.ingredients.estimate import estimate_tag_usd
from hippo.llm.base import price_for
from hippo.pipeline.build import build_cap_usd, change_request_for
from hippo.pipeline.cells import PlannedTask, check_config, clean_formats, resolve_tasks
from hippo.pipeline.clean import CLEAN
from hippo.pipeline.dose import dose_builds, dose_units
from hippo.pipeline.hippo import no_spec_units, regular_units
from hippo.pipeline.ingredient import (
    INGREDIENT,
    ablation_worst_case_usd,
    composed_formats,
    taxonomy,
    wanted_ingredients,
)
from hippo.pipeline.jobs import builds_of
from hippo.pipeline.ledger import logged_spend
from hippo.pipeline.scenarios import blockers, resolve_scenarios
from hippo.pipeline.specs import spec_worst_case_usd
from hippo.pipeline.written import HIPPO, format_dir
from hippo.render.plugin import load_format
from hippo.render.renderer import RENDER_MAX_TOKENS
from hippo.specscore.score import estimate_specscore_usd
from hippo.store import Store
from hippo.tasks import Task
from hippo.write import writer as W

Build = tuple[Task, str, BuilderRef, Profile]  # task, format, builder, budget profile


@dataclass(frozen=True)
class Estimate:
    """Worst case is every call at its cap. Each stage keeps its own figure."""

    builds: int
    renders: int
    expected_usd: float
    worst_case_usd: float
    cap_usd: float
    render_usd: float = 0.0  # worst case: renders, fidelity judging and re-renders
    build_usd: float = 0.0  # worst case: builds, stakeholder answers and CR phases
    judge_usd: float = 0.0  # worst case: rubric and drift judge calls
    from_history: int = 0  # builds whose expected cost comes from past runs
    change_requests: int = 0
    written_specs: int = 0  # hippo: writer samples, authority dose included
    write_usd: float = 0.0  # worst case: every writer sample at full length
    score_usd: float = 0.0  # worst case: spec scoring of every written spec
    ingredient_usd: float = 0.0  # worst case: tagging judge, ablation rewrites, their gate
    spent_usd: float = 0.0  # what this pass has already spent, from the spend log
    missing: tuple[str, ...] = ()  # what stops the hippo condition from running

    def render(self) -> str:
        lines = [
            f"builds: {self.builds}  renders: {self.renders}  "
            f"change-request phases: {self.change_requests}",
            f"worst case by stage:  render+fidelity ${self.render_usd:,.2f}   "
            f"builds ${self.build_usd:,.2f}   grading judges ${self.judge_usd:,.2f}",
        ]
        if self.written_specs:
            lines.append(
                f"hippo: {self.written_specs} written specs   writer ${self.write_usd:,.2f}   "
                f"spec scoring ${self.score_usd:,.2f}"
            )
        if self.ingredient_usd:
            lines.append(
                f"ingredient track: tagging judge and ablations ${self.ingredient_usd:,.2f}"
            )
        lines += [
            f"expected cost: ${self.expected_usd:,.2f}   "
            f"worst case: ${self.worst_case_usd:,.2f}   "
            f"experiment cap: ${self.cap_usd:,.2f}",
            f"already spent on this pass: ${self.spent_usd:,.2f}   "
            f"left under the cap: ${max(self.cap_usd - self.spent_usd, 0.0):,.2f}",
            f"expected build cost from past runs for {self.from_history} of {self.builds} builds",
        ]
        if self.worst_case_usd > self.cap_usd - self.spent_usd:
            lines.append("the worst case is above what is left: the run stops at the cap")
        if self.missing:
            lines.append("CANNOT RUN YET. The figures above cover only what is in place:")
            lines += [f"- {m}" for m in self.missing]
        return "\n".join(lines)


@dataclass
class _Parts:
    builds: list[Build]
    renders: int = 0
    render_usd: float = 0.0
    written: int = 0
    write_usd: float = 0.0
    score_usd: float = 0.0
    ingredient_usd: float = 0.0
    missing: tuple[str, ...] = ()


def _clean(cfg: ExperimentConfig, tasks: list[PlannedTask], parts: _Parts) -> None:
    """Base renders, and on the ingredient track every ablation and composed variant
    (each wanted ingredient counted as present in its parent) and their tagging."""
    formats = clean_formats(cfg)
    variants: list[str] = []
    if cfg.track == INGREDIENT:
        variants = [f"{f}-no_{i}" for f in cfg.ablate_formats for i in wanted_ingredients(cfg)]
        variants += composed_formats(cfg)
    for planned in tasks:
        task = planned.task
        for fmt in formats:
            plugin = load_format(Path(cfg.formats_dir), fmt)
            parts.render_usd += spec_worst_case_usd(cfg, task, plugin)
        parts.renders += len(formats)
        for _ in cfg.ablate_formats if cfg.track == INGREDIENT else []:
            parts.ingredient_usd += ablation_worst_case_usd(cfg, task, RENDER_MAX_TOKENS)
        if cfg.track == INGREDIENT and cfg.judge is not None:
            per_spec = estimate_tag_usd(cfg.judge, taxonomy(cfg), RENDER_MAX_TOKENS)
            parts.ingredient_usd += per_spec * (len(formats) + len(variants))
        parts.builds += [
            (task, fmt, builder, profile)
            for fmt in formats + variants
            for builder, profile, _ in builds_of(cfg, CLEAN)
        ]


def _hippo(cfg: ExperimentConfig, tasks: list[PlannedTask], parts: _Parts) -> None:
    """Writer samples, their scoring and tagging, and the builds, for the scenarios that
    are approved. What is missing is listed, not guessed at."""
    found = resolve_scenarios(cfg, tasks)
    parts.missing = tuple(blockers(cfg, found))
    full_spec = "x" * (4 * W.MAX_TOKENS)
    tag_usd = 0.0
    if cfg.track == INGREDIENT and cfg.judge is not None:
        tag_usd = estimate_tag_usd(cfg.judge, taxonomy(cfg), W.MAX_TOKENS)
    baseline = no_spec_units(cfg, found)
    regular = regular_units(cfg, found)
    parts.ingredient_usd += len(baseline) * tag_usd
    for unit in regular + dose_units(cfg, found):
        if unit.writer is None:
            continue
        d = format_dir(cfg, unit.fmt)
        parts.written += unit.samples
        parts.write_usd += W.estimate_write_usd(unit.bundle, d, [unit.writer], unit.samples)
        parts.ingredient_usd += unit.samples * tag_usd
        if cfg.judge is not None:
            parts.score_usd += unit.samples * estimate_specscore_usd(
                full_spec, unit.bundle, unit.manifest, unit.level, cfg.judge
            )
    for unit in baseline + regular:
        parts.builds += [(unit.task, unit.fmt, b, p) for b, p, _ in builds_of(cfg, HIPPO)]
    for unit in dose_units(cfg, found):
        parts.builds += [(unit.task, unit.fmt, b, p) for b, p, _ in dose_builds(cfg, unit)]


def estimate(
    cfg: ExperimentConfig, store: Store | None = None, pass_label: str = "main"
) -> Estimate:
    """Cost before running.

    Worst case: every spec at its full render (and, with the fidelity gate, every judge
    call and re-render), every writer sample at its full length, every spec score with
    every question asked, every ablation with every retry rewritten and re-judged, every
    tagging-judge call, every build at its cost cap plus its change-request cap, and
    both grading-judge calls at a full code digest. Stakeholder answers count against
    the build's own cap. Expected: builds from past runs of this experiment where the
    store has any (``budgets.estimate_cost``), otherwise a fixed share of the cap; the
    same share for everything else. A model without a price on file makes this raise,
    by design. A tight budget's calibration is not needed: it changes turns, not the cap.

    A hippo condition whose scenarios are not all approved is still estimated, for the
    part that is in place; ``missing`` says what stops it from running.
    """
    check_config(cfg)
    for ref in cfg.model_refs():
        price_for(ref.provider, ref.model)
    tasks = resolve_tasks(cfg, store)
    parts = _Parts(builds=[])
    if CLEAN in cfg.conditions:
        _clean(cfg, tasks, parts)
    if HIPPO in cfg.conditions:
        _hippo(cfg, tasks, parts)

    judge = cfg.judge if cfg.rubric else None
    full_digest = "x" * MAX_DIGEST_CHARS
    per_task_judge = {p.task.id: judge_bound_usd(p.task, full_digest, judge) for p in tasks}
    judge_usd = sum(per_task_judge[task.id] for task, _, _, _ in parts.builds)

    planned_builds = []
    change_requests = 0
    for task, fmt, builder, profile in parts.builds:
        cr = change_request_for(cfg, task, builder, profile)
        change_requests += cr is not None
        cap = build_cap_usd(cfg, builder, cfg.budget, cr)
        planned_builds.append(PlannedBuild(task.id, fmt, builder.model, profile, cap))
    history = history_rows(store, cfg.name) if store is not None else []
    builds = estimate_cost(planned_builds, [r for r in history if "tests" in r])

    other = parts.render_usd + judge_usd + parts.write_usd + parts.score_usd + parts.ingredient_usd
    return Estimate(
        builds=len(parts.builds),
        renders=parts.renders,
        expected_usd=round(builds.expected_usd + FALLBACK_FRACTION_OF_CAP * other, 4),
        worst_case_usd=round(builds.worst_case_usd + other, 4),
        cap_usd=cfg.max_cost_usd,
        render_usd=round(parts.render_usd, 4),
        build_usd=builds.worst_case_usd,
        judge_usd=round(judge_usd, 4),
        from_history=builds.from_history,
        change_requests=change_requests,
        written_specs=parts.written,
        write_usd=round(parts.write_usd, 4),
        score_usd=round(parts.score_usd, 4),
        ingredient_usd=round(parts.ingredient_usd, 4),
        spent_usd=round(logged_spend(store, cfg.name, pass_label), 4) if store else 0.0,
        missing=parts.missing,
    )
