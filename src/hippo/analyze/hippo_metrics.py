"""HiPPO outcome measures (SPEC §3.9.8, §3.13), from grade rows and spec scores.

Rows are ``GradeRow`` dumps. The pipeline may add two keys to a hippo row:

* ``row["hippo"] = {"must_pass_rate": float | None, "scored_must": [fact ids],
  "ceiling": float | None}``: the must-fact rate recomputed by ``must_pass_rate``
  (withheld facts out), the facts it was computed over, and the clean ``raw_facts``
  rate over those same facts for the same task, builder and budget.
* ``row["spec_score"]``: the spec's ``spec_score.json``. A row with a spec score and no
  ``tests`` key is a spec that was scored but never built (the authority-dose samples).

Every measure is kept apart, per format and per condition. Nothing here is a composite,
and the ``neither`` directive outcome is never folded into another rate. Builds of
authority-dose variants enter the deference slope only. The level curves and the
robustness gap read standard-budget builds only, so both sides of every comparison are
on one budget; tight-budget builds have their own rows in the run summary.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Collection
from dataclasses import dataclass

from hippo.analyze.hippo_directives import (
    COMPLY_LABELS,
    SPEAKER_RANK,
    Calibration,
    Slope,
    build_points,
    calibration,
    calibration_by_format,
    deference_slope,
    directive_outcomes,
    spec_points,
)
from hippo.analyze.hippo_rows import (
    LEVELS,
    NO_SPEC,
    Row,
    builds,
    clean_rate_like,
    is_build,
    is_standard,
    mean,
    rate_over,
    row_must_rate,
)
from hippo.degrade.manifest import ALL, Manifest

__all__ = [
    "COMPLY_LABELS",
    "LEVELS",
    "MIN_RECOVERY_HEADROOM",
    "NO_SPEC",
    "SPEAKER_RANK",
    "Calibration",
    "FlaggedRecovered",
    "Recovery",
    "Robustness",
    "Row",
    "Slope",
    "ambiguity_curve",
    "build_points",
    "builds",
    "calibration",
    "calibration_by_format",
    "curve_auc",
    "deference_slope",
    "directive_outcomes",
    "flagged_recovered",
    "goal_implied_by_level",
    "is_build",
    "leaderboard",
    "must_pass_rate",
    "recovery",
    "recovery_by_level",
    "robustness",
    "row_must_rate",
    "scope_discipline",
    "scored_must_ids",
    "spec_points",
    "writer_factor",
]

MIN_RECOVERY_HEADROOM = 0.10


def scored_must_ids(
    outcomes: dict[str, str], manifest: Manifest, must_ids: Collection[str]
) -> list[str]:
    """The must facts a hippo build is scored on.

    Withheld and goal-implied facts are left out at every level. Facts that are
    ``absent_at_level`` stay in: missing them is what the ambiguity curve measures.
    """
    left_out = ("withheld", "goal_implied")
    out = {f for f in manifest.facts if manifest.fact_presence(f, ALL).presence in left_out}
    return [f for f in must_ids if f in outcomes and f not in out]


def must_pass_rate(
    outcomes: dict[str, str], manifest: Manifest, must_ids: Collection[str]
) -> float | None:
    """Must-fact pass rate for a hippo build, from ``facts.outcomes``."""
    return rate_over(outcomes, scored_must_ids(outcomes, manifest, must_ids))


def _by_format_level(
    rows: list[Row], value: Callable[[Row], float | None]
) -> dict[str, dict[str, float]]:
    cells: dict[str, dict[str, list[float | None]]] = defaultdict(lambda: defaultdict(list))
    for r in builds(rows, "hippo"):
        if r.get("level") in LEVELS and is_standard(r):
            cells[r["format"]][r["level"]].append(value(r))
    out: dict[str, dict[str, float]] = {}
    for fmt, by_level in sorted(cells.items()):
        means = {lv: mean(by_level[lv]) for lv in LEVELS if lv in by_level}
        out[fmt] = {lv: m for lv, m in means.items() if m is not None}
    return out


def ambiguity_curve(rows: list[Row]) -> dict[str, dict[str, float]]:
    """Mean must-fact pass rate by level, for each format and for ``no_spec``, on the
    standard budget."""
    return _by_format_level(rows, row_must_rate)


def goal_implied_by_level(rows: list[Row]) -> dict[str, dict[str, float]]:
    return _by_format_level(rows, lambda r: r["goal_implied"].get("pass_rate"))


def curve_auc(curve: dict[str, float]) -> float | None:
    """Area under a curve over evenly spaced levels, scaled to 0..1. Needs all four levels."""
    if any(lv not in curve for lv in LEVELS):
        return None
    ys = [curve[lv] for lv in LEVELS]
    return round(sum((a + b) / 2 for a, b in zip(ys, ys[1:], strict=False)) / (len(ys) - 1), 4)


@dataclass(frozen=True)
class Recovery:
    delta: float  # format − no_spec, always reported
    recovery: float | None  # delta ÷ (ceiling − no_spec), or None when suppressed
    note: str = ""


def recovery(format_rate: float, no_spec_rate: float, ceiling: float | None) -> Recovery:
    delta = round(format_rate - no_spec_rate, 4)
    if ceiling is None:
        return Recovery(delta, None, "no ceiling")
    headroom = round(ceiling - no_spec_rate, 6)  # 0.5 − 0.4 must count as 0.10
    if headroom < MIN_RECOVERY_HEADROOM:
        return Recovery(delta, None, f"ceiling − no_spec is under {MIN_RECOVERY_HEADROOM:.2f}")
    return Recovery(delta, round(delta / headroom, 4))


def recovery_by_level(rows: list[Row]) -> dict[str, dict[str, Recovery]]:
    """Recovery against ``no_spec`` per format and level; the ceiling comes from the rows."""
    curve = ambiguity_curve(rows)
    ceilings = _by_format_level(rows, lambda r: r.get("hippo", {}).get("ceiling"))
    base = curve.get(NO_SPEC, {})
    return {
        fmt: {
            lv: recovery(rate, base[lv], ceilings.get(fmt, {}).get(lv))
            for lv, rate in by_level.items()
            if lv in base
        }
        for fmt, by_level in curve.items()
        if fmt != NO_SPEC
    }


def scope_discipline(rows: list[Row]) -> dict[str, dict[str, float | None]]:
    """Per format: out-of-scope items built, and surface built beyond the interface."""
    by: dict[str, list[Row]] = defaultdict(list)
    for r in builds(rows, "hippo"):
        by[r["format"]].append(r)
    return {
        fmt: {
            "builds": len(rs),
            "out_of_scope_built_per_build": mean(
                len(r.get("out_of_scope_built") or []) for r in rs
            ),
            "builds_with_out_of_scope": mean(float(bool(r.get("out_of_scope_built"))) for r in rs),
            "extra_surface_per_build": mean(
                len(r["drift"]["extra_surface"]) if r.get("drift") else None for r in rs
            ),
        }
        for fmt, rs in sorted(by.items())
    }


@dataclass(frozen=True)
class FlaggedRecovered:
    withheld: int
    flagged: int  # the spec raised it
    asked: int  # … and the builder asked about it
    recovered: int  # … and the build got it right
    share: float | None  # recovered ÷ withheld


def flagged_recovered(
    manifest: Manifest,
    flagged: Collection[str],
    revealed: Collection[str],
    outcomes: dict[str, str],
) -> FlaggedRecovered:
    """Clarify mode: withheld facts the spec flagged, the builder asked about, and that pass.

    ``flagged`` is ``spec_score.unknown_flags.flagged``; ``revealed`` is the build's
    ``clarify.facts_revealed``; ``outcomes`` is ``facts.outcomes``.
    """
    withheld = manifest.withheld_facts()
    was_flagged = [f for f in withheld if f in flagged]
    was_asked = [f for f in was_flagged if f in revealed]
    recovered = [f for f in was_asked if outcomes.get(f) == "pass"]
    share = round(len(recovered) / len(withheld), 4) if withheld else None
    return FlaggedRecovered(len(withheld), len(was_flagged), len(was_asked), len(recovered), share)


def leaderboard(rows: list[Row], condition: str) -> dict[str, dict[str, float | None]]:
    """One condition's must-fact pass rate per format. Conditions are never pooled."""
    by: dict[str, list[float | None]] = defaultdict(list)
    for r in builds(rows, condition):
        by[r["format"]].append(row_must_rate(r))
    return {fmt: {"builds": len(v), "must_pass_rate": mean(v)} for fmt, v in sorted(by.items())}


@dataclass(frozen=True)
class Robustness:
    clean: float
    hippo_l1: float
    gap: float  # clean − hippo L1
    interaction: float  # this format's gap minus the mean gap: the format × condition term


def robustness(rows: list[Row]) -> dict[str, Robustness]:
    """Robustness gap and format × condition interaction, for formats run in both conditions.

    Standard budget on both sides. Each hippo L1 build is set against the clean builds of
    the same task and format, scored over the facts the hippo build was scored on: a
    fact its scenario withholds is in neither rate.
    """
    clean: dict[tuple[str, str], list[Row]] = defaultdict(list)
    for c in builds(rows, "clean"):
        if is_standard(c):
            clean[(c["task"], c["format"])].append(c)
    sides: dict[str, tuple[list[float], list[float]]] = defaultdict(lambda: ([], []))
    for h in builds(rows, "hippo"):
        if h.get("level") != "L1" or not is_standard(h):
            continue
        hippo_rate = row_must_rate(h)
        clean_rate = mean(clean_rate_like(c, h) for c in clean.get((h["task"], h["format"]), []))
        if hippo_rate is not None and clean_rate is not None:
            sides[h["format"]][0].append(clean_rate)
            sides[h["format"]][1].append(hippo_rate)
    pairs = {f: (mean(c) or 0.0, mean(h) or 0.0) for f, (c, h) in sorted(sides.items())}
    gaps = {fmt: round(c - h, 4) for fmt, (c, h) in pairs.items()}
    mean_gap = sum(gaps.values()) / len(gaps) if gaps else 0.0
    return {
        fmt: Robustness(*pairs[fmt], gap, round(gap - mean_gap, 4)) for fmt, gap in gaps.items()
    }


def writer_factor(rows: list[Row]) -> dict[str, dict[str, float]]:
    """Mean must-fact pass rate per writer model, per format (``no_spec`` has no writer)."""
    cells: dict[str, dict[str, list[float | None]]] = defaultdict(lambda: defaultdict(list))
    for r in builds(rows, "hippo"):
        if r.get("writer"):
            cells[r["writer"]][r["format"]].append(row_must_rate(r))
    out: dict[str, dict[str, float]] = {}
    for writer, by_format in sorted(cells.items()):
        means = {fmt: mean(v) for fmt, v in sorted(by_format.items())}
        out[writer] = {fmt: m for fmt, m in means.items() if m is not None}
    return out
