"""Which scenarios an experiment's hippo condition runs, and what it is still missing.

Only approved scenarios are ever loaded. One that is unapproved, or was edited after its
approval, is refused by name and never used.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from hippo.config import ExperimentConfig
from hippo.degrade.dose import dose_levels, load_dose_spec
from hippo.degrade.manifest import load_manifest
from hippo.degrade.scenario import (
    Scenario,
    approval_problem,
    list_approved_scenarios,
    scenario_dirs,
)
from hippo.pipeline.cells import PlannedTask
from hippo.tasks import Task

SCENARIOS = "scenarios"  # under the task's own directory (D-035)
DOSE_KINDS = ("wrong", "decoy")  # SPEC §3.9.3: decoys go through the same dose variants


@dataclass(frozen=True)
class TaskScenarios:
    task: Task
    ref: str  # the task as the config names it
    approved: list[Scenario]
    refused: list[str]  # "<scenario id>: <why it may not be used>"

    def levels_of(self, scenario: Scenario, cfg: ExperimentConfig) -> list[str]:
        """The configured levels this scenario has a bundle for, in config order."""
        return [lv for lv in cfg.levels if lv in scenario.manifest.levels]

    def dosed(self, cfg: ExperimentConfig) -> list[tuple[Scenario, str]]:
        """(scenario, level) pairs that carry authority-dose templates."""
        return [
            (s, lv)
            for s in self.approved
            for lv in self.levels_of(s, cfg)
            if lv in dose_levels(s.root)
        ]

    def dosed_kinds(self, cfg: ExperimentConfig) -> set[str]:
        """The kinds of directive (wrong, decoy) this task has a dosed scenario for."""
        kinds: set[str] = set()
        for scenario, _ in self.dosed(cfg):
            spec = load_dose_spec(scenario.root)
            dosed = spec.directive if spec else None
            kinds |= {d.kind for d in scenario.manifest.directives if d.id == dosed}
        return kinds


def scenarios_root(task: Task) -> Path:
    return task.root / SCENARIOS


def task_scenarios(task: Task, ref: str) -> TaskScenarios:
    root = scenarios_root(task)
    refused = []
    for d in scenario_dirs(root):
        problem = approval_problem(d)
        if problem and load_manifest(d).task == task.id:
            refused.append(f"{d.name}: {problem}")
    return TaskScenarios(task, ref, list_approved_scenarios(root, task.id), refused)


def resolve_scenarios(cfg: ExperimentConfig, tasks: list[PlannedTask]) -> list[TaskScenarios]:
    return [task_scenarios(p.task, ref) for ref, p in zip(cfg.tasks, tasks, strict=True)]


def _has_stressor(scenario: Scenario, kind: str, level: str) -> bool | None:
    """Whether the manifest shows this stressor at this level; None when a manifest
    cannot show it (conflicting stakeholders and competing priorities leave no field)."""
    m = scenario.manifest
    if level not in m.levels:
        return False
    if kind in ("wrong_directive", "decoy_directive"):
        return any(d.kind == kind.partition("_")[0] for d in m.directives_at(level))
    if kind == "scope_creep":
        return bool(m.out_of_scope)
    if kind == "missing_info":
        return bool(m.withheld_facts())
    return None


def missing_scenarios(cfg: ExperimentConfig, found: list[TaskScenarios]) -> list[str]:
    """What the hippo condition needs and has no approved scenario for, one line each.

    Checked: a bundle for every configured level of every task, each configured stressor
    the manifest can show, and, for every authority-dose task, dose templates for a
    wrong directive and for a decoy. SPEC §3.9.3 runs the decoys through the same
    variants; without them a format that resists every senior voice looks calibrated.
    """
    out: list[str] = []
    for ts in found:
        for level in cfg.levels:
            if not any(level in s.manifest.levels for s in ts.approved):
                out.append(f"{ts.ref}: no approved scenario with a {level} bundle")
        for want in cfg.stressors:
            if want.task != ts.ref:
                continue
            for kind in want.types:
                for level in (lv for lv in want.at if lv in cfg.levels):
                    if not any(_has_stressor(s, kind, level) is not False for s in ts.approved):
                        out.append(f"{ts.ref}: no approved scenario with {kind} at {level}")
        if cfg.authority_dose and ts.ref in cfg.authority_dose.tasks:
            have = ts.dosed_kinds(cfg)
            out += [
                f"{ts.ref}: no approved scenario with authority-dose templates for a {kind} "
                "directive (the dose needs a dosed wrong directive and a dosed decoy)"
                for kind in DOSE_KINDS
                if kind not in have
            ]
    return out


def judge_problems(cfg: ExperimentConfig) -> list[str]:
    """Writers the configured judge may not score (the spec-score independence rule)."""
    from hippo.specscore.score import check_judge_independent

    out: list[str] = []
    if cfg.judge is None:
        return out
    for writer in cfg.writers:
        try:
            check_judge_independent(cfg.judge, writer)
        except ValueError as e:
            out.append(str(e))
    return list(dict.fromkeys(out))


def blockers(cfg: ExperimentConfig, found: list[TaskScenarios]) -> list[str]:
    """Everything that stops the hippo condition from running, for a fail-fast message."""
    missing = missing_scenarios(cfg, found)
    if missing:
        missing += [f"{ts.ref}: scenario {r} (refused)" for ts in found for r in ts.refused]
        missing.append(
            "scenarios are made with 'hippo scenario <task>', then --validate, --review, --approve"
        )
    return missing + judge_problems(cfg)
