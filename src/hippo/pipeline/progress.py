"""``hippo status``: progress across an experiment's matrix, read from the store."""

from __future__ import annotations

from typing import Any

from hippo.config import ExperimentConfig
from hippo.degrade.manifest import concat_bundle
from hippo.pipeline.build import STAGE as RUNS
from hippo.pipeline.build import build_setup
from hippo.pipeline.cells import PlannedTask, cells_for, check_config, clean_formats, resolve_tasks
from hippo.pipeline.context import RunContext, make_context
from hippo.pipeline.dose import dose_builds, dose_units
from hippo.pipeline.grade import STAGE as GRADES
from hippo.pipeline.grade import grade_key
from hippo.pipeline.hippo import no_spec_units, regular_units
from hippo.pipeline.ingredient import (
    INGREDIENT,
    composed_formats,
    stored_tagged_stats,
    wanted_ingredients,
)
from hippo.pipeline.jobs import builds_of
from hippo.pipeline.ledger import logged_spend
from hippo.pipeline.scenarios import resolve_scenarios
from hippo.pipeline.specs import stored_clean_spec
from hippo.pipeline.written import HIPPO, WriteUnit, format_dir
from hippo.sandbox.base import Sandbox
from hippo.store import Store
from hippo.write import writer as W


def _no_sandbox() -> Sandbox:
    raise RuntimeError("status makes no sandboxes")


def _clean(ctx: RunContext, tasks: list[PlannedTask]) -> dict[str, Any]:
    """The base clean cells: specs rendered, cells built and graded, per budget profile."""
    cfg, store = ctx.cfg, ctx.store
    specs = {
        (p.task.id, fmt): stored_clean_spec(cfg, store, p.task, fmt)
        for p in tasks
        for fmt in clean_formats(cfg)
    }
    by_profile = {p: {"planned": 0, "built": 0, "graded": 0} for p in cfg.profiles}
    for cell in cells_for(cfg, tasks):
        counts = by_profile[cell.profile]
        counts["planned"] += 1
        spec = specs[(cell.task.id, cell.format)]
        if spec is None:
            continue
        try:
            setup = build_setup(
                cfg,
                store,
                ctx.pass_label,
                task=cell.task,
                spec_text=spec.text,
                builder=cell.builder,
                profile=cell.profile,
                seed=cell.seed,
            )
        except LookupError:
            continue  # a tight build with no calibration yet: not built
        if not store.exists(RUNS, setup.key):
            continue
        counts["built"] += 1
        fields = {"format": cell.format, "condition": "clean", "track": cfg.track}
        stats = stored_tagged_stats(ctx, cell.task, spec.text, spec.stats)
        if stats is None:
            continue
        key = grade_key(ctx, setup, task=cell.task, fields=fields, spec_stats=stats)
        counts["graded"] += store.exists(GRADES, key)
    return {
        "specs": {"planned": len(specs), "rendered": sum(s is not None for s in specs.values())},
        "by_profile": by_profile,
    }


def _stored_texts(ctx: RunContext, unit: WriteUnit) -> list[str | None]:
    """The unit's spec texts that are already in the store, by sample."""
    if unit.writer is None:
        return [concat_bundle(unit.bundle)]  # the no_spec text needs no writer
    guidance = W.load_guidance(format_dir(ctx.cfg, unit.fmt))
    out: list[str | None] = []
    for sample in range(unit.samples):
        key = W.spec_key(ctx.store, unit.bundle, guidance, unit.writer, sample)
        stored = ctx.store.exists(W.STAGE, key)
        out.append((ctx.store.get(W.STAGE, key) / "spec.md").read_text() if stored else None)
    return out


def _hippo(ctx: RunContext, tasks: list[PlannedTask]) -> dict[str, Any]:
    """Specs written and builds made for the approved scenarios, authority dose included."""
    cfg = ctx.cfg
    found = resolve_scenarios(cfg, tasks)
    counts = {"specs_planned": 0, "specs_written": 0, "planned": 0, "built": 0}
    regular = [(u, builds_of(cfg, HIPPO)) for u in no_spec_units(cfg, found)]
    regular += [(u, builds_of(cfg, HIPPO)) for u in regular_units(cfg, found)]
    dosed = [(u, dose_builds(cfg, u)) for u in dose_units(cfg, found)]
    for unit, builds in regular + dosed:
        texts = _stored_texts(ctx, unit)
        if unit.writer is not None:
            counts["specs_planned"] += len(texts)
            counts["specs_written"] += sum(t is not None for t in texts)
        for builder, build_profile, seed in builds:
            counts["planned"] += 1
            text = texts[min(seed, len(texts) - 1)]
            if text is None:
                continue
            try:
                setup = build_setup(
                    cfg,
                    ctx.store,
                    ctx.pass_label,
                    task=unit.task,
                    spec_text=text,
                    builder=builder,
                    profile=build_profile,
                    seed=seed,
                )
            except LookupError:
                continue
            counts["built"] += ctx.store.exists(RUNS, setup.key)
    counts["refused_scenarios"] = sum(len(ts.refused) for ts in found)
    return counts


def status(cfg: ExperimentConfig, store: Store, pass_label: str = "main") -> dict[str, Any]:
    """Progress across the matrix, read from the store. Runs nothing and spends nothing.

    Base clean cells are counted as planned, built and graded. Hippo cells are counted
    as planned and built (the base dose variant's first builds are the regular matrix's
    own, so they count in both). Ablated and composed cells are listed as planned
    formats only: which variants exist is known once their parent spec is rendered.
    """
    check_config(cfg)
    ctx = make_context(cfg, store, pass_label=pass_label, sandbox_factory=_no_sandbox)
    tasks = resolve_tasks(cfg, store)
    ctx.contaminated.update(
        {p.task.id: p.contaminated for p in tasks if p.contaminated is not None}
    )
    clean = _clean(ctx, tasks)
    by_profile = clean["by_profile"]
    out: dict[str, Any] = {
        "experiment": cfg.name,
        "pass_label": pass_label,
        "specs": clean["specs"],
        "planned": sum(c["planned"] for c in by_profile.values()),
        "built": sum(c["built"] for c in by_profile.values()),
        "graded": sum(c["graded"] for c in by_profile.values()),
        "by_profile": by_profile,
        "spent_usd": round(logged_spend(store, cfg.name, pass_label), 4),
        "cap_usd": cfg.max_cost_usd,
    }
    if HIPPO in cfg.conditions:
        out[HIPPO] = _hippo(ctx, tasks)
    if cfg.track == INGREDIENT:
        out[INGREDIENT] = {
            "ablated_formats_at_most": len(cfg.ablate_formats) * len(wanted_ingredients(cfg)),
            "composed_formats": len(composed_formats(cfg)),
        }
    return out
