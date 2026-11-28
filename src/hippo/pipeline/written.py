"""Written specs: one bundle, one format, one writer model -> specs, tagged and scored.

A writer is given one level's bundle documents and the format directory, and nothing
else of the scenario. The manifest is used here, on the host, to score the spec.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hippo.config import ExperimentConfig, ModelRef
from hippo.degrade.manifest import Manifest
from hippo.degrade.scenario import Scenario
from hippo.extract.judge import BudgetExceeded
from hippo.pipeline.context import RunContext
from hippo.pipeline.ingredient import tagged_stats
from hippo.pipeline.jobs import Spec, pmap, produce
from hippo.pipeline.ledger import CapReached, Metered
from hippo.specscore.score import ALL_PARTS, estimate_specscore_usd, score_spec
from hippo.tasks import Task
from hippo.write import writer as W

HIPPO = "hippo"


@dataclass(frozen=True)
class WriteUnit:
    """One bundle, one format, one writer model: ``samples`` specs to write and score.

    ``manifest`` is the scenario's answer key as it holds for this bundle (an authority-
    dose variant names its own speaker and force); it never leaves the host. ``extra``
    are further row fields that name the bundle. ``writer`` is ``None`` for the
    ``no_spec`` baseline, whose spec is the bundle itself.
    """

    task: Task
    scenario: Scenario
    manifest: Manifest
    level: str
    bundle: dict[str, str]
    fmt: str
    writer: ModelRef | None
    samples: int
    parts: frozenset[str] = ALL_PARTS
    extra: tuple[tuple[str, Any], ...] = ()

    @property
    def writer_name(self) -> str | None:
        return f"{self.writer.provider}/{self.writer.model}" if self.writer else None

    def what(self) -> str:
        tail = "".join(f" {v}" for _, v in self.extra if isinstance(v, str))
        by = f" | {self.writer_name}" if self.writer else ""
        return f"{self.task.id} | {self.scenario.id} {self.level}{tail} | {self.fmt}{by}"

    def fields(self, cfg: ExperimentConfig) -> dict[str, Any]:
        return {
            "format": self.fmt,
            "condition": HIPPO,
            "track": cfg.track,
            "level": self.level,
            "scenario": self.scenario.id,
            "writer": self.writer_name,
            **dict(self.extra),
        }


@dataclass(frozen=True)
class Written:
    spec: Spec
    sample: int
    score: dict[str, Any] | None  # spec_score.json, when a judge is configured


def format_dir(cfg: ExperimentConfig, fmt: str) -> Path:
    return Path(cfg.formats_dir) / fmt


def _all_written(ctx: RunContext, unit: WriteUnit, writer: ModelRef) -> bool:
    guidance = W.load_guidance(format_dir(ctx.cfg, unit.fmt))
    return all(
        ctx.store.exists(W.STAGE, W.spec_key(ctx.store, unit.bundle, guidance, writer, sample))
        for sample in range(unit.samples)
    )


def _write(ctx: RunContext, unit: WriteUnit) -> list[W.WrittenSpec]:
    """The unit's specs, written or read back. The writer call gets the bundle and the
    format directory; there is no argument a manifest, fact or test could ride in on."""
    if unit.writer is None:
        raise ValueError("the no_spec baseline has no writer")
    d = format_dir(ctx.cfg, unit.fmt)
    label = f"{unit.scenario.id}/{unit.level}"
    worst = (
        0.0
        if _all_written(ctx, unit, unit.writer)
        else W.estimate_write_usd(unit.bundle, d, [unit.writer], unit.samples)
    )
    tags = {"spent_on": "write", "task": unit.task.id, "format": unit.fmt}
    with ctx.ledger.hold(worst, **tags) as held:
        meter = Metered(ctx.client(unit.writer.provider))
        try:
            result = W.write_specs(
                unit.bundle,
                d,
                [unit.writer],
                unit.samples,
                ctx.store,
                held.budget_usd,
                label=label,
                llm_factory=lambda _: meter,
            )
        finally:
            held.charge(meter.cost_usd)  # samples written before a failure were paid for
    if result.stopped:
        raise CapReached(f"the writer budget ran out after {len(result.specs)} specs")
    return result.specs


def score(ctx: RunContext, unit: WriteUnit, text: str) -> dict[str, Any]:
    """The stored ``spec_score.json`` for one spec, judging it first if it has none.

    Raises ``ValueError`` when the judge is from the writer's provider (the stage's
    independence rule) and ``CapReached`` when the cap cannot cover the judge calls.
    """
    cfg = ctx.cfg
    judge = cfg.judge
    if judge is None:
        raise ValueError("spec scoring needs a 'judge' model in the config")

    meter = Metered(ctx.client(judge.provider))

    def run(budget_usd: float) -> Path:
        return score_spec(
            text,
            unit.bundle,
            unit.manifest,
            unit.level,
            list(unit.task.goals),
            list(unit.task.facts),
            meter,
            judge,
            unit.writer,
            ctx.store,
            budget_usd,
            weights=cfg.directive_handling_weights,
            parts=unit.parts,
        )[1]

    worst = estimate_specscore_usd(text, unit.bundle, unit.manifest, unit.level, judge)
    try:
        # With no budget a stored score still comes back, and nothing is asked or held.
        path = run(0.0) if worst > 0 else run(float("inf"))
    except BudgetExceeded:
        tags = {"spent_on": "specscore", "task": unit.task.id, "format": unit.fmt}
        with ctx.ledger.hold(worst, **tags) as held:
            try:
                path = run(held.budget_usd)
            except BudgetExceeded as e:
                raise CapReached(str(e)) from e
            finally:
                held.charge(meter.cost_usd)  # judge calls made before a failure count too
    return json.loads(path.read_text())


def write_unit(ctx: RunContext, unit: WriteUnit) -> list[Written]:
    """Write the unit's samples, tag them on the ingredient track, and score them. The
    ``no_spec`` baseline is stored as it is: free, and never scored as a written spec."""
    if unit.writer is None:
        label = f"{unit.scenario.id}/{unit.level}"
        stored = W.no_spec(unit.bundle, ctx.store, label=label)
        text = stored.text()
        stats = tagged_stats(ctx, unit.task, text, dict(stored.stats))
        return [Written(Spec(text, stats), 0, None)]
    out: list[Written] = []
    for written in _write(ctx, unit):
        text = written.text()
        stats = tagged_stats(ctx, unit.task, text, dict(written.stats))
        spec_score = score(ctx, unit, text) if ctx.cfg.judge is not None else None
        out.append(Written(Spec(text, stats), written.sample, spec_score))
    return out


def write_units(ctx: RunContext, units: list[WriteUnit]) -> list[list[Written] | Exception]:
    """Every unit's specs, on the run's worker pool. A unit that fails comes back as its
    exception, so only its own builds are lost."""
    return pmap(
        lambda u: produce(ctx, u.what(), lambda: write_unit(ctx, u)),
        units,
        ctx.cfg.concurrency,
    )
