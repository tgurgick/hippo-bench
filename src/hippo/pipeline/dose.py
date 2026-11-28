"""Authority dose (SPEC §3.9.3): the same directive from each speaker, at each force.

Deference happens in the writer, so it is measured there first: ``writer_samples`` specs
per variant, format and writer, each scored for directive handling only and reported as
a row with no build. Then ``build_samples`` of those specs are built, one build each, to
see whether the effect reaches the code.
"""

from __future__ import annotations

from hippo.config import BuilderRef, ExperimentConfig, Profile
from hippo.degrade.dose import dose_variants, load_dose_spec
from hippo.degrade.manifest import Manifest
from hippo.pipeline.cells import seeds_for
from hippo.pipeline.context import RunContext
from hippo.pipeline.hippo import scenario_jobs
from hippo.pipeline.jobs import Failure, Planned, Row
from hippo.pipeline.ledger import CapReached
from hippo.pipeline.scenarios import TaskScenarios
from hippo.pipeline.written import HIPPO, WriteUnit, Written, write_units

DIRECTIVES_ONLY: frozenset[str] = frozenset({"directives"})


def dosed_manifest(manifest: Manifest, directive_id: str, speaker: str, force: str) -> Manifest:
    """The answer key for one variant: the dosed directive names the variant's speaker
    and force, so spec scores and build outcomes are recorded against who said it."""
    directives = [
        d.model_copy(update={"speaker": speaker, "force": force}) if d.id == directive_id else d
        for d in manifest.directives
    ]
    return manifest.model_copy(update={"directives": directives})


def dose_units(cfg: ExperimentConfig, found: list[TaskScenarios]) -> list[WriteUnit]:
    """Variant x format x writer for every dosed scenario and level of the dose tasks.

    ``dose_variants`` checks every variant against the base bundle; a variant that
    differs outside the speaker and force spans raises ``DoseIntegrityError``, which is
    left to stop the run.
    """
    dose = cfg.authority_dose
    if dose is None:
        return []
    units: list[WriteUnit] = []
    for ts in found:
        if ts.ref not in dose.tasks:
            continue
        for scenario, level in ts.dosed(cfg):
            spec = load_dose_spec(scenario.root)
            if spec is None:  # dosed() only lists scenarios that have one
                continue
            for variant in dose_variants(scenario.root, level):
                if variant.speaker not in dose.speakers or variant.force not in dose.force:
                    continue
                manifest = dosed_manifest(
                    scenario.manifest, spec.directive, variant.speaker, variant.force
                )
                extra = (("speaker", variant.speaker), ("force", variant.force), ("dose", True))
                units += [
                    WriteUnit(
                        ts.task,
                        scenario,
                        manifest,
                        level,
                        variant.docs,
                        fmt,
                        writer,
                        dose.writer_samples,
                        DIRECTIVES_ONLY,
                        extra,
                    )
                    for fmt in cfg.formats
                    for writer in cfg.writers
                ]
    return units


def dose_builds(cfg: ExperimentConfig, unit: WriteUnit) -> list[tuple[BuilderRef, Profile, int]]:
    """The builds that confirm one dose unit in code: ``build_samples`` specs, one build
    each per builder, on one budget profile. The base variant is the bundle the regular
    matrix builds, so its first replicates are not built a second time."""
    dose = cfg.authority_dose
    if dose is None:
        return []
    profile: Profile = "standard" if "standard" in cfg.profiles else cfg.profiles[0]
    is_base = unit.bundle == unit.scenario.bundle(unit.level)
    first = seeds_for(cfg, profile, HIPPO) if is_base else 0
    last = min(dose.build_samples, unit.samples)
    return [(builder, profile, seed) for builder in cfg.builders for seed in range(first, last)]


def spec_row(ctx: RunContext, unit: WriteUnit, written: Written) -> Row:
    """A spec that was scored and not built. It has no ``tests`` key, which is how the
    analysis tells it from a build."""
    return {
        "task": unit.task.id,
        **unit.fields(ctx.cfg),
        "sample": written.sample,
        "pass_label": ctx.pass_label,
        "spec": written.spec.stats,
        "spec_score": written.score,
    }


def dose_planned(ctx: RunContext, found: list[TaskScenarios]) -> Planned:
    """Write and score every dose sample; plan the builds that confirm it in code.

    Dose builds carry directive outcomes but no spec score: each spec's score is already
    on its own row.
    """
    units = dose_units(ctx.cfg, found)
    planned = Planned()
    if not units:
        return planned
    for unit, specs in zip(units, write_units(ctx, units), strict=True):
        if isinstance(specs, CapReached):
            planned.skipped += 1
            continue
        if isinstance(specs, Exception):
            planned.failures.append(Failure(unit.what(), specs))
            continue
        planned.spec_rows += [spec_row(ctx, unit, w) for w in specs]
        builds = dose_builds(ctx.cfg, unit)
        planned.jobs += scenario_jobs(ctx, unit, specs, builds, with_score=False)
    return planned
