"""Budget profiles, tight-budget calibration, the headroom check and the cost estimate.

``standard`` is the experiment's own budget. ``tight`` keeps every limit but the turn
count, which is set per task from a calibration pass: a fraction of the median turns
that ``raw_facts`` builds used under ``standard`` (SPEC §3.6).
"""

from __future__ import annotations

import json
import statistics
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from hippo.config import Budget, ExperimentConfig, Profile
from hippo.store import Store

STAGE = "calibration"
CALIBRATION_FORMAT = "raw_facts"
HEADROOM_FLOOR = 0.40
HEADROOM_CEILING = 0.90
FALLBACK_FRACTION_OF_CAP = 0.4

Headroom = Literal["ok", "floor", "ceiling", "unknown"]


class TaskCalibration(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task: str
    builds: int
    median_turns: float
    tight_max_turns: int
    must_pass_rate: float | None
    headroom: Headroom


def headroom_flag(must_pass_rate: float | None) -> Headroom:
    """Near the floor or the ceiling, formats cannot separate; such a task is flagged."""
    if must_pass_rate is None:
        return "unknown"
    if must_pass_rate < HEADROOM_FLOOR:
        return "floor"
    return "ceiling" if must_pass_rate > HEADROOM_CEILING else "ok"


def calibrate(rows: Iterable[dict[str, Any]], fraction: float) -> dict[str, TaskCalibration]:
    """Per-task calibration from graded rows. Only clean ``raw_facts`` standard builds count."""
    by_task: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        if (
            r["format"] == CALIBRATION_FORMAT
            and r.get("budget_profile", "standard") == "standard"
            and r.get("condition", "clean") == "clean"
        ):
            by_task.setdefault(r["task"], []).append(r)
    out: dict[str, TaskCalibration] = {}
    for task, rs in sorted(by_task.items()):
        median = statistics.median(r["usage"]["turns"] for r in rs)
        rates = [
            r["facts"]["must"]["pass_rate"]
            for r in rs
            if r["facts"]["must"]["pass_rate"] is not None
        ]
        rate = round(statistics.fmean(rates), 4) if rates else None
        out[task] = TaskCalibration(
            task=task,
            builds=len(rs),
            median_turns=median,
            tight_max_turns=max(1, int(fraction * median + 0.5)),
            must_pass_rate=rate,
            headroom=headroom_flag(rate),
        )
    return out


def _key(store: Store, cfg: ExperimentConfig, task_id: str) -> str:
    # A new standard budget or fraction makes the old calibration unusable, by design.
    return store.key(
        STAGE,
        {"experiment": cfg.name, "task": task_id},
        {
            "budget": cfg.budget.model_dump(),
            "fraction": cfg.tight.fraction_of_calibration_median,
        },
    )


def write_calibration(
    store: Store, cfg: ExperimentConfig, rows: Iterable[dict[str, Any]]
) -> dict[str, TaskCalibration]:
    """Calibrate from ``rows`` and store one ``calibration.json`` per task."""
    calibrations = calibrate(rows, cfg.tight.fraction_of_calibration_median)
    for task_id, cal in calibrations.items():
        store.put(
            STAGE,
            _key(store, cfg, task_id),
            {"calibration.json": cal.model_dump_json(indent=2)},
            meta={"experiment": cfg.name, "task": task_id},
        )
        store.log(STAGE, experiment=cfg.name, **cal.model_dump())
    return calibrations


def load_calibration(store: Store, cfg: ExperimentConfig, task_id: str) -> TaskCalibration | None:
    key = _key(store, cfg, task_id)
    if not store.exists(STAGE, key):
        return None
    text = (store.get(STAGE, key) / "calibration.json").read_text()
    return TaskCalibration.model_validate_json(text)


def resolve_budget(
    cfg: ExperimentConfig, profile: Profile, task_id: str, store: Store | None = None
) -> Budget:
    """The build budget for one task under one profile.

    ``tight`` uses ``tight.max_turns`` when the config fixes it, else the stored
    calibration, and never exceeds the standard turn limit.
    """
    if profile == "standard":
        return cfg.budget
    turns = cfg.tight.max_turns
    if turns is None:
        cal = load_calibration(store, cfg, task_id) if store is not None else None
        if cal is None:
            raise LookupError(
                f"no tight-budget calibration for task {task_id!r} in experiment {cfg.name!r}; "
                "run 'hippo calibrate' on a finished raw_facts pass, or set tight.max_turns"
            )
        turns = cal.tight_max_turns
    return cfg.budget.model_copy(update={"max_turns": min(turns, cfg.budget.max_turns)})


def history_rows(store: Store, experiment: str) -> list[dict[str, Any]]:
    """Every graded row in the experiment's reports, across passes."""
    base = store.root / "reports" / experiment
    rows: list[dict[str, Any]] = []
    for results in sorted(base.glob("*/results.jsonl")):
        rows += [json.loads(line) for line in results.read_text().splitlines() if line.strip()]
    return rows


@dataclass(frozen=True)
class PlannedBuild:
    task: str
    format: str
    model: str
    profile: Profile
    cap_usd: float  # the most this build can cost: 0 for a free model


@dataclass(frozen=True)
class CostEstimate:
    builds: int
    expected_usd: float
    worst_case_usd: float
    from_history: int  # builds whose figure comes from past usage, not the fallback


def row_cost(row: dict[str, Any]) -> float:
    """What one build cost: the initial build plus its change-request phase."""
    cr = row.get("change_request") or {}
    return float(row["usage"]["cost_usd"]) + float(cr.get("cost_usd", 0.0))


def estimate_cost(
    planned: Sequence[PlannedBuild], history: Sequence[dict[str, Any]]
) -> CostEstimate:
    """Predict a run's cost from past builds, most specific match first.

    A planned build takes the mean cost of past builds of the same task, format, model
    and profile; failing that the same task, model and profile; then model and profile.
    With no match it falls back to a fixed share of its cap. No figure exceeds the cap.
    """

    def profile_of(row: dict[str, Any]) -> str:
        return row.get("budget_profile", "standard")

    levels = (
        lambda r, b: (
            (r["task"], r["format"], r["model"], profile_of(r))
            == (b.task, b.format, b.model, b.profile)
        ),
        lambda r, b: (r["task"], r["model"], profile_of(r)) == (b.task, b.model, b.profile),
        lambda r, b: (r["model"], profile_of(r)) == (b.model, b.profile),
    )
    expected = 0.0
    matched = 0
    for build in planned:
        costs: list[float] = []
        for same in levels:
            costs = [row_cost(r) for r in history if same(r, build)]
            if costs:
                break
        if costs:
            matched += 1
            expected += min(statistics.fmean(costs), build.cap_usd)
        else:
            expected += FALLBACK_FRACTION_OF_CAP * build.cap_usd
    worst = sum(b.cap_usd for b in planned)
    return CostEstimate(len(planned), round(expected, 4), round(worst, 4), matched)
