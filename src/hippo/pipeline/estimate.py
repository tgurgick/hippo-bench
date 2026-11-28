"""The dry-run cost estimate for an experiment (``hippo run --estimate``). No API calls."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from hippo.budgets import FALLBACK_FRACTION_OF_CAP, PlannedBuild, estimate_cost, history_rows
from hippo.commands.grade import judge_bound_usd
from hippo.config import ExperimentConfig
from hippo.grade.rubric import MAX_DIGEST_CHARS
from hippo.llm.base import price_for
from hippo.pipeline.build import build_cap_usd, change_request_for
from hippo.pipeline.cells import cells_for, check_config, resolve_tasks
from hippo.pipeline.specs import spec_worst_case_usd
from hippo.render.plugin import load_format
from hippo.store import Store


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

    def render(self) -> str:
        lines = [
            f"builds: {self.builds}  renders: {self.renders}  "
            f"change-request phases: {self.change_requests}",
            f"worst case by stage:  render+fidelity ${self.render_usd:,.2f}   "
            f"builds ${self.build_usd:,.2f}   grading judges ${self.judge_usd:,.2f}",
            f"expected cost: ${self.expected_usd:,.2f}   "
            f"worst case: ${self.worst_case_usd:,.2f}   "
            f"experiment cap: ${self.cap_usd:,.2f}",
            f"expected build cost from past runs for {self.from_history} of {self.builds} builds",
        ]
        if self.worst_case_usd > self.cap_usd:
            lines.append("the worst case is above the cap: the run stops at the cap")
        return "\n".join(lines)


def estimate(cfg: ExperimentConfig, store: Store | None = None) -> Estimate:
    """Cost before running.

    Worst case: every spec at its full render (and, with the fidelity gate, every judge
    call and re-render), every build at its cost cap plus its change-request cap, and
    both grading-judge calls at a full code digest. Stakeholder answers count against
    the build's own cap. Expected: builds from past runs of this experiment where the
    store has any (``budgets.estimate_cost``), otherwise a fixed share of the cap; the
    same share for everything else. A model without a price on file makes this raise,
    by design. A tight budget's calibration is not needed: it changes turns, not the cap.
    """
    check_config(cfg)
    for ref in cfg.model_refs():
        price_for(ref.provider, ref.model)
    tasks = resolve_tasks(cfg, store)
    cells = cells_for(cfg, tasks)

    render_usd = 0.0
    for planned in tasks:
        for fmt in cfg.formats:
            plugin = load_format(Path(cfg.formats_dir), fmt)
            render_usd += spec_worst_case_usd(cfg, planned.task, plugin)

    judge = cfg.judge if cfg.rubric else None
    full_digest = "x" * MAX_DIGEST_CHARS
    per_task_judge = {p.task.id: judge_bound_usd(p.task, full_digest, judge) for p in tasks}
    judge_usd = sum(per_task_judge[c.task.id] for c in cells)

    planned_builds = []
    change_requests = 0
    for c in cells:
        cr = change_request_for(cfg, c.task, c.builder, c.profile)
        change_requests += cr is not None
        cap = build_cap_usd(cfg, c.builder, cfg.budget, cr)
        planned_builds.append(PlannedBuild(c.task.id, c.format, c.builder.model, c.profile, cap))
    history = history_rows(store, cfg.name) if store is not None else []
    builds = estimate_cost(planned_builds, history)

    other = render_usd + judge_usd
    return Estimate(
        builds=len(cells),
        renders=len(tasks) * len(cfg.formats),
        expected_usd=round(builds.expected_usd + FALLBACK_FRACTION_OF_CAP * other, 4),
        worst_case_usd=round(builds.worst_case_usd + other, 4),
        cap_usd=cfg.max_cost_usd,
        render_usd=round(render_usd, 4),
        build_usd=builds.worst_case_usd,
        judge_usd=round(judge_usd, 4),
        from_history=builds.from_history,
        change_requests=change_requests,
    )
