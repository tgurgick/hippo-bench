"""The experiment matrix: which tasks are built, and the clean cells built from them.

A clean cell is task x format x builder x budget profile x seed (SPEC §3.6, §3.7, §4).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

from hippo.config import BuilderRef, ExperimentConfig, Profile
from hippo.ingredients.design import check_supported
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


def _check_hippo(cfg: ExperimentConfig) -> None:
    if not cfg.writers:
        raise ValueError("the hippo condition needs at least one model under 'writers'")
    if cfg.obfuscate:
        raise ValueError(
            "obfuscate: true cannot be combined with the hippo condition: scenario bundles "
            "are not renamed, so they would name what the obfuscated task hides (D-032)"
        )
    if cfg.authority_dose is not None:
        if cfg.judge is None:
            raise ValueError("authority_dose scores directive handling and needs a 'judge' model")
        unknown = sorted(set(cfg.authority_dose.tasks) - set(cfg.tasks))
        if unknown:
            raise ValueError(f"authority_dose.tasks names tasks not under 'tasks': {unknown}")
    unknown = sorted({s.task for s in cfg.stressors} - set(cfg.tasks))
    if unknown:
        raise ValueError(f"stressors name tasks not under 'tasks': {unknown}")


def _check_ingredient(cfg: ExperimentConfig) -> None:
    variants = bool(cfg.ablate_formats) or cfg.composed is not None
    if variants and "clean" not in cfg.conditions:
        raise ValueError(
            "ablated and composed specs are rendered from the fact inventory, so they need "
            "'clean' in conditions; the hippo condition of this track tags written specs"
        )
    if cfg.ablate_formats and cfg.judge is None:
        raise ValueError("ablation re-passes the fidelity gate and needs a 'judge' model")
    not_built = sorted(set(cfg.ablate_formats) - set(cfg.formats))
    if not_built:
        raise ValueError(
            f"ablate_formats {not_built} must also be under 'formats': an ablation is "
            "compared with its parent format's builds"
        )
    if cfg.composed is not None and cfg.interface_policy == "in_format":
        raise ValueError("composed specs support interface_policy verbatim_appendix or omitted")
    if cfg.composed is not None:
        check_supported(cfg.composed.design, cfg.composed.resolution)


def check_config(cfg: ExperimentConfig) -> None:
    """Refuse a config this pipeline cannot run faithfully, before anything is spent."""
    if not cfg.conditions or len(set(cfg.conditions)) != len(cfg.conditions):
        raise ValueError(f"conditions must name 'clean' and/or 'hippo' once each: {cfg.conditions}")
    if "hippo" in cfg.conditions:
        _check_hippo(cfg)
    elif cfg.authority_dose is not None:
        raise ValueError("authority_dose needs 'hippo' in conditions")
    if cfg.track == "ingredient":
        _check_ingredient(cfg)
    elif cfg.ablate_formats or cfg.composed is not None:
        raise ValueError("ablate_formats and composed need 'track: ingredient'")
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


def seeds_for(cfg: ExperimentConfig, profile: Profile, condition: str = "clean") -> int:
    """Replicates per cell. Swirl needs more, on the clean standard budget only (SPEC §3.7)."""
    if profile == "tight":
        return cfg.tight.seeds or cfg.seeds
    if condition != "clean":
        return cfg.seeds
    return max(cfg.seeds, cfg.swirl_seeds or 0)


def clean_formats(cfg: ExperimentConfig) -> list[str]:
    """The formats rendered from the fact inventory. A writer-only format (``freeform``)
    is left to the hippo condition when the experiment runs both."""
    if "clean" not in cfg.conditions:
        return []
    if "hippo" not in cfg.conditions:
        return list(cfg.formats)
    from hippo.render.plugin import load_format

    formats_dir = Path(cfg.formats_dir)
    return [f for f in cfg.formats if not load_format(formats_dir, f).writer_only]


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
    """The clean cells of the base formats. Scenario, ablated and composed cells are
    planned by their own modules."""
    return [
        Cell(planned.task, fmt, builder, seed, profile)
        for planned in tasks
        for fmt in clean_formats(cfg)
        for builder in cfg.builders
        for profile in cfg.profiles
        for seed in range(seeds_for(cfg, profile))
    ]


def plan(cfg: ExperimentConfig, store: Store | None = None) -> list[Cell]:
    """Every clean cell of the matrix, in report order. ``store`` is needed with ``obfuscate``."""
    return cells_for(cfg, resolve_tasks(cfg, store))
