"""Ingredient-track analysis (SPEC §3.10): which words drive which part of the dev cycle.

For each condition and each dev-cycle family separately, a mixed model of the family's
outcome on ingredient indicators plus log spec tokens, with a random intercept per task;
and, for ablated variants, the outcome delta against the parent format. Families and
conditions are never pooled: each measure gets its own model and its own table.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from hippo.analyze.ingredient_measures import (
    FAMILIES,
    MEASURES,
    MIN_SWIRL_SEEDS,
    Measure,
    condition_label,
    observations,
    seed_divergence,
)
from hippo.analyze.ingredient_model import ABLATED, Fit, ablation_deltas, fit_mixed_model

__all__ = [
    "FAMILIES",
    "MEASURES",
    "MIN_SWIRL_SEEDS",
    "MIN_TASKS_FOR_TESTS",
    "Fit",
    "Measure",
    "ablation_deltas",
    "condition_label",
    "fit_mixed_model",
    "observations",
    "sections",
    "seed_divergence",
]

MIN_TASKS_FOR_TESTS = 10  # SPEC §3.8


def _table(header: list[str], body: list[list[str]]) -> str:
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    lines += ["| " + " | ".join(r) + " |" for r in body]
    return "\n".join(lines)


def _coef_markdown(measure: Measure, fit: Fit) -> str:
    head = f"**{measure.label}** ({fit.n} observations, {fit.tasks} tasks)"
    if fit.reason:
        return f"{head}\n\nNot estimable: {fit.reason}."
    show_p = fit.tasks >= MIN_TASKS_FOR_TESTS
    header = ["term", "coefficient", "SE", "95% CI", *(["p (uncorrected)"] if show_p else [])]
    body = [
        [
            t["term"],
            f"{t['coef']:+.4f}",
            f"{t['se']:.4f}",
            f"[{t['ci_low']:+.4f}, {t['ci_high']:+.4f}]",
            *([f"{t['p']:.3f}"] if show_p else []),
        ]
        for t in fit.terms
    ]
    notes = []
    if fit.dropped:
        notes.append(
            "Not estimable (constant, or aliased with the terms above): "
            + ", ".join(fit.dropped)
            + "."
        )
    if not show_p:
        notes.append(
            f"No significance tests: {fit.tasks} tasks is below the {MIN_TASKS_FOR_TESTS} "
            "needed. Effect sizes and intervals only; exploratory."
        )
    return "\n\n".join([head, _table(header, body), *notes])


def _delta_markdown(measure: Measure, deltas: list[dict[str, Any]]) -> str:
    head = f"**{measure.label}** (variant minus parent format)"
    if not deltas:
        return f"{head}\n\nNo variant has a parent build to compare with on this measure."
    body = [
        [
            d["variant"],
            f"{d['delta']:+.4f}",
            f"[{d['min']:+.4f}, {d['max']:+.4f}]",
            str(d["pairs"]),
            str(d["tasks"]),
        ]
        for d in deltas
    ]
    return f"{head}\n\n" + _table(["variant", "mean delta", "range", "pairs", "tasks"], body)


def sections(rows: list[dict[str, Any]], out_dir: Path) -> list[tuple[str, str]]:
    """(title, markdown) pairs for the report, one per condition and dev-cycle family.

    Also writes ``ingredient_coefficients.csv`` and ``ablation_deltas.csv`` (long form,
    one line per condition, measure and term) into ``out_dir``.
    """
    import pandas as pd

    # Regular builds only. A spec that was scored and never built (an authority-dose
    # sample) has no outcome to model, and builds of dose variants belong to the dose
    # analysis alone.
    tagged = [
        r
        for r in rows
        if "tests" in r
        and not r.get("dose")
        and (r.get("spec") or {}).get("ingredients") is not None
    ]
    out: list[tuple[str, str]] = []
    coef_rows: list[dict[str, Any]] = []
    delta_rows: list[dict[str, Any]] = []
    for cond in sorted({condition_label(r) for r in tagged}):
        subset = [r for r in tagged if condition_label(r) == cond]
        has_ablations = any(ABLATED.match(str(r["format"])) for r in subset)
        for family in FAMILIES:
            measures = [m for m in MEASURES if m.family == family]
            fits = [(m, fit_mixed_model(observations(subset, m))) for m in measures]
            out.append(
                (
                    f"Ingredient coefficients: {family} ({cond})",
                    "\n\n".join(_coef_markdown(m, fit) for m, fit in fits),
                )
            )
            for m, fit in fits:
                tag = {"condition": cond, "family": family, "measure": m.label}
                # Below the task minimum no p-value is reported anywhere, the CSV included.
                hide = () if fit.tasks >= MIN_TASKS_FOR_TESTS else ("p",)
                coef_rows += [
                    {**tag, "n": fit.n, "tasks": fit.tasks}
                    | {k: v for k, v in t.items() if k not in hide}
                    for t in fit.terms
                ]
            if has_ablations:
                deltas = [(m, ablation_deltas(subset, m)) for m in measures]
                out.append(
                    (
                        f"Ablation deltas: {family} ({cond})",
                        "\n\n".join(_delta_markdown(m, d) for m, d in deltas),
                    )
                )
                for m, ds in deltas:
                    tag = {"condition": cond, "family": family, "measure": m.label}
                    delta_rows += [{**tag, **d} for d in ds]
    if not out:
        return [("Ingredients", "No build in this run has ingredient tags on its spec.")]
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(coef_rows).to_csv(out_dir / "ingredient_coefficients.csv", index=False)
    pd.DataFrame(delta_rows).to_csv(out_dir / "ablation_deltas.csv", index=False)
    return out
