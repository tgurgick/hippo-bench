"""The experiment matrix: which tasks are built, and the cells built from them.

A cell is task x format x builder x budget profile x seed (SPEC §3.6, §3.7, §4).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

from hippo.config import BuilderRef, ExperimentConfig, Profile
from hippo.store import Store
from hippo.tasks import Task, resolve_task


@dataclass(frozen=True)
class PlannedTask:
    """One task of the experiment. ``task`` is what gets rendered, built and graded:
    the obfuscated version when ``obfuscate`` is on, under the original task id.
    ``contaminated`` is the stored probe report's flag, or ``None`` if never probed."""

    task: Task
    contaminated: bool | None = None


@dataclass(frozen=True)
class Cell:
    task: Task
    format: str
    builder: BuilderRef
    seed: int
    profile: Profile = "standard"

    def label(self) -> str:
        return (
            f"{self.task.id} | {self.format} | {self.builder.name}:{self.builder.model} "
            f"| {self.profile} | seed {self.seed}"
        )


def check_config(cfg: ExperimentConfig) -> None:
    """Refuse a config this pipeline cannot run faithfully, before anything is spent."""
    if cfg.conditions != ["clean"] or cfg.track != "format":
        raise NotImplementedError(
            "this pipeline runs the clean condition of the format track only; got "
            f"conditions={cfg.conditions}, track={cfg.track!r}"
        )
    if cfg.fidelity.enabled and cfg.judge is None:
        raise ValueError("fidelity.enabled needs a 'judge' model in the config")
    if cfg.rubric and cfg.judge is None:
        raise ValueError("rubric: true needs a 'judge' model in the config")
    if cfg.clarify.enabled and cfg.clarify.stakeholder is None:
        raise ValueError("clarify.enabled needs 'clarify.stakeholder' (the model that answers)")
    for builder in cfg.builders:
        if builder.name != "claude_code":
            continue
        if cfg.sandbox == "local":
            raise ValueError(
                "the claude_code builder runs its agent loop inside the sandbox and needs "
                "the Docker sandbox; sandbox 'local' has no isolation"
            )
        if builder.provider != "anthropic":
            raise ValueError("the claude_code builder only works with provider 'anthropic'")


def seeds_for(cfg: ExperimentConfig, profile: Profile) -> int:
    """Seeds per cell. Swirl needs more, on the standard budget only (SPEC §3.7)."""
    if profile == "tight":
        return cfg.tight.seeds or cfg.seeds
    return max(cfg.seeds, cfg.swirl_seeds or 0)


def _probe_flag(cfg: ExperimentConfig, root: Path, store: Store) -> bool | None:
    from hippo.obfuscate import probe

    try:
        report = probe.read_probe(root, probe.distinct_models(list(cfg.builders)), store)
    except ValueError:
        return None  # the task cannot be probed (no project name, no usable snippet)
    return None if report is None else report.contaminated


def resolve_tasks(cfg: ExperimentConfig, store: Store | None = None) -> list[PlannedTask]:
    """The experiment's tasks, in config order.

    With ``obfuscate`` on, each task is replaced by its validated obfuscated version
    from the store (``hippo obfuscate`` builds it; a missing one raises, naming the
    command) and keeps the original id. A probe report is recorded, never acted on.
    """
    out: list[PlannedTask] = []
    for ref in cfg.tasks:
        task = resolve_task(ref, Path(cfg.tasks_dir))
        if not cfg.obfuscate:
            out.append(PlannedTask(task))
            continue
        if store is None:
            raise ValueError("an experiment with obfuscate: true needs the artifact store")
        from hippo.obfuscate.stage import obfuscated_task_dir
        from hippo.tasks import load_task

        hidden = load_task(obfuscated_task_dir(task.root, store))
        out.append(PlannedTask(replace(hidden, id=task.id), _probe_flag(cfg, task.root, store)))
    return out


def cells_for(cfg: ExperimentConfig, tasks: list[PlannedTask]) -> list[Cell]:
    return [
        Cell(planned.task, fmt, builder, seed, profile)
        for planned in tasks
        for fmt in cfg.formats
        for builder in cfg.builders
        for profile in cfg.profiles
        for seed in range(seeds_for(cfg, profile))
    ]


def plan(cfg: ExperimentConfig, store: Store | None = None) -> list[Cell]:
    """Every cell of the matrix, in report order. ``store`` is needed with ``obfuscate``."""
    return cells_for(cfg, resolve_tasks(cfg, store))
