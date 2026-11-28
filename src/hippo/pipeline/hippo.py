"""The hippo condition: build each written spec, and say what the manifest says of it.

The manifest and the scenario's tests are used here, on the host, to read a build's
directive tests; a builder gets the spec text alone, through the same seam as every
other build.
"""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from typing import Any

from hippo.analyze.hippo_metrics import directive_outcomes, flagged_recovered, scored_must_ids
from hippo.analyze.hippo_rows import clean_rate_like, mean, rate_over
from hippo.config import BuilderRef, ExperimentConfig, Profile
from hippo.degrade.manifest import Manifest
from hippo.degrade.scenario import Scenario
from hippo.pipeline.cells import seeds_for
from hippo.pipeline.context import RunContext
from hippo.pipeline.jobs import Job, Planned, Produced, Row, builds_of, job_label
from hippo.pipeline.scenarios import TaskScenarios
from hippo.pipeline.written import HIPPO, WriteUnit, Written, write_units
from hippo.tasks import Task
from hippo.write import writer as W


def finish_row(
    row: Row, *, task: Task, manifest: Manifest, level: str, spec_score: dict[str, Any] | None
) -> Row:
    """Add what only the manifest can say about a graded build: each directive's outcome,
    the out-of-scope items it built, and the must-fact rate with withheld facts out.
    ``ceiling`` is filled once the run's clean rows are known (``fill_ceilings``)."""
    results = row["test_results"]
    outcomes = row["facts"]["outcomes"]
    row["directives"] = [d.model_dump() for d in directive_outcomes(manifest, level, results)]
    row["out_of_scope_built"] = [
        o.id
        for o in manifest.out_of_scope
        if o.negative_test_ids and any(results.get(t) != "pass" for t in o.negative_test_ids)
    ]
    recovered = None
    if row.get("clarify") is not None:
        flagged = ((spec_score or {}).get("unknown_flags") or {}).get("flagged") or []
        revealed = row["clarify"]["facts_revealed"]
        recovered = asdict(flagged_recovered(manifest, flagged, revealed, outcomes))
    must_ids = [f.id for f in task.facts if f.priority == "must"]
    scored = scored_must_ids(outcomes, manifest, must_ids)
    row["hippo"] = {
        "must_pass_rate": rate_over(outcomes, scored),
        # The facts the rate is over, so a clean rate it is compared with can match it.
        "scored_must": scored,
        "ceiling": None,
        "flagged_recovered": recovered,
    }
    if spec_score is not None:
        row["spec_score"] = spec_score
    return row


def tests_dir(scenario: Scenario) -> Path | None:
    """The scenario's hidden directive and out-of-scope tests, if it has any."""
    d = scenario.tests_dir
    return d if d.is_dir() and any(d.rglob("*.py")) else None


def scenario_jobs(
    ctx: RunContext,
    unit: WriteUnit,
    written: list[Written] | Exception,
    builds: list[tuple[BuilderRef, Profile, int]],
    *,
    with_score: bool = True,
) -> list[Job]:
    """One job per build of the unit's specs. Seed ``n`` builds writer sample ``n``; the
    one ``no_spec`` text is built once per seed."""
    jobs = []
    for builder, profile, seed in builds:
        spec: Produced
        spec_score = None
        if isinstance(written, Exception):
            spec = written
        else:
            sample = written[min(seed, len(written) - 1)]
            spec = sample.spec
            spec_score = sample.score if with_score else None

        def finish(row: Row, spec_score: dict[str, Any] | None = spec_score) -> Row:
            return finish_row(
                row, task=unit.task, manifest=unit.manifest, level=unit.level, spec_score=spec_score
            )

        jobs.append(
            Job(
                label=job_label(unit.what(), builder, profile, seed),
                task=unit.task,
                spec=spec,
                fields=unit.fields(ctx.cfg),
                builder=builder,
                profile=profile,
                seed=seed,
                extra_tests_dir=tests_dir(unit.scenario),
                finish=finish,
            )
        )
    return jobs


def hippo_samples(cfg: ExperimentConfig) -> int:
    """Writer samples per unit: one per replicate of the profile that has the most."""
    return max(seeds_for(cfg, profile, HIPPO) for profile in cfg.profiles)


def regular_units(cfg: ExperimentConfig, found: list[TaskScenarios]) -> list[WriteUnit]:
    """Scenario x level x format x writer for every task, in report order."""
    return [
        WriteUnit(ts.task, s, s.manifest, level, s.bundle(level), fmt, writer, hippo_samples(cfg))
        for ts in found
        for s in ts.approved
        for level in ts.levels_of(s, cfg)
        for fmt in cfg.formats
        for writer in cfg.writers
    ]


def no_spec_units(cfg: ExperimentConfig, found: list[TaskScenarios]) -> list[WriteUnit]:
    """The ``no_spec`` baseline's place in the matrix: one per scenario and level."""
    if not cfg.include_no_spec_baseline:
        return []
    return [
        WriteUnit(ts.task, s, s.manifest, level, s.bundle(level), W.NO_SPEC, None, 1)
        for ts in found
        for s in ts.approved
        for level in ts.levels_of(s, cfg)
    ]


def hippo_planned(ctx: RunContext, found: list[TaskScenarios]) -> Planned:
    """Write and score every spec of the hippo matrix, and plan one build per replicate."""
    cfg = ctx.cfg
    units = no_spec_units(cfg, found) + regular_units(cfg, found)
    written = write_units(ctx, units)
    planned = Planned()
    builds = builds_of(cfg, HIPPO)
    for unit, specs in zip(units, written, strict=True):
        planned.jobs += scenario_jobs(ctx, unit, specs, builds)
    return planned


def fill_ceilings(rows: list[Row]) -> None:
    """Set each hippo build's ``ceiling``: the mean clean ``raw_facts`` must-fact rate of
    the same task, builder and budget profile in this run, or ``None`` without one.

    The clean rate is taken over the facts the hippo build is scored on. A fact the
    scenario withholds is in neither, so the ceiling and the rate it bounds share a
    denominator (SPEC §3.9.8).
    """
    clean: dict[tuple[str, str, str, str], list[Row]] = {}
    for r in rows:
        if r.get("condition", "clean") == "clean" and r.get("format") == "raw_facts":
            key = (r["task"], r["builder"], r["model"], r["budget_profile"])
            clean.setdefault(key, []).append(r)
    for r in rows:
        if "hippo" in r and "tests" in r:
            same = clean.get((r["task"], r["builder"], r["model"], r["budget_profile"]), [])
            r["hippo"]["ceiling"] = mean(clean_rate_like(c, r) for c in same)
