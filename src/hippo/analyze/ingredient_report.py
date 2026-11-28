"""Ingredient-track analysis (SPEC §3.10): which words drive which part of the dev cycle.

For each condition and each dev-cycle family separately, a mixed model of the family's
outcome on ingredient indicators plus log spec tokens, with a random intercept per task;
and, for ablated variants, the outcome delta against the parent format. Families and
conditions are never pooled: each measure gets its own model and its own table.
"""

from __future__ import annotations

import math
import re
import warnings
from collections.abc import Callable
from dataclasses import dataclass
from itertools import combinations
from pathlib import Path
from typing import Any

from hippo.ingredients.taxonomy import INGREDIENT_IDS

MIN_SWIRL_SEEDS = 5  # SPEC §3.7
MIN_TASKS_FOR_TESTS = 10  # SPEC §3.8
LOG_TOKENS = "log_spec_tokens"
_ABLATED = re.compile(rf"^(?P<parent>.+)-no_(?P<ingredient>{'|'.join(INGREDIENT_IDS)})$")
CELL = ("task", "format", "builder", "model", "scenario", "writer")

Row = dict[str, Any]


def _dig(row: Row, *path: str) -> float | None:
    cur: Any = row
    for key in path:
        if not isinstance(cur, dict) or cur.get(key) is None:
            return None
        cur = cur[key]
    return float(cur) if isinstance(cur, int | float) else None


@dataclass(frozen=True)
class Measure:
    family: str
    label: str
    profile: str  # the budget profile whose builds carry this measure
    value: Callable[[Row], float | None] | None  # None: computed per cell, across seeds


def _at(*path: str) -> Callable[[Row], float | None]:
    return lambda row: _dig(row, *path)


MEASURES: tuple[Measure, ...] = (
    Measure("Quality", "must-fact pass rate", "standard", _at("facts", "must", "pass_rate")),
    Measure("Goal clarity", "goal-implied pass rate", "standard", _at("goal_implied", "pass_rate")),
    Measure(
        "Prioritization",
        "must-fact pass rate, tight budget",
        "tight",
        _at("facts", "must", "pass_rate"),
    ),
    Measure("Swirl", "normalized outcome divergence", "standard", None),
    Measure("Efficiency", "turns", "standard", _at("usage", "turns")),
    Measure("Efficiency", "output tokens", "standard", _at("usage", "output_tokens")),
    Measure("Efficiency", "cost (USD)", "standard", _at("usage", "cost_usd")),
    Measure(
        "Efficiency",
        "turns to first passing must-test",
        "standard",
        _at("trajectory", "turns_to_first_must_pass"),
    ),
    Measure("Efficiency", "churn ratio", "standard", _at("churn", "ratio")),
    Measure(
        "Changeability", "change-request pass rate", "standard", _at("change_request", "pass_rate")
    ),
    Measure(
        "Changeability",
        "change-request regression rate",
        "standard",
        _at("change_request", "regression_rate"),
    ),
    Measure("Changeability", "change-request turns", "standard", _at("change_request", "turns")),
    Measure(
        "Changeability", "change-request cost (USD)", "standard", _at("change_request", "cost_usd")
    ),
)
FAMILIES: tuple[str, ...] = tuple(dict.fromkeys(m.family for m in MEASURES))


def condition_label(row: Row) -> str:
    level = row.get("level")
    return (
        f"{row.get('condition', 'clean')}_{level}" if level else str(row.get("condition", "clean"))
    )


def normalized_divergence(vectors: list[dict[str, str]]) -> float | None:
    """Mean pairwise Hamming distance between seeds' pass/fail vectors, over 2p(1-p).

    None when p is 0 or 1 (SPEC §3.7). The caller enforces the minimum seed count.
    """
    tests = sorted(set().union(*vectors)) if vectors else []
    if not tests or len(vectors) < 2:
        return None
    bits = [[1 if v.get(t) == "pass" else 0 for t in tests] for v in vectors]
    pairs = list(combinations(bits, 2))
    hamming = sum(sum(x != y for x, y in zip(a, b, strict=True)) for a, b in pairs)
    divergence = hamming / (len(pairs) * len(tests))
    p = sum(map(sum, bits)) / (len(bits) * len(tests))
    return None if p in (0.0, 1.0) else divergence / (2 * p * (1 - p))


def _base(row: Row) -> dict[str, Any]:
    tags = row["spec"]["ingredients"]
    obs: dict[str, Any] = {k: row.get(k) for k in CELL}
    obs.update({i: float(tags.get(i, 0) > 0) for i in INGREDIENT_IDS})
    obs[LOG_TOKENS] = math.log(max(int(row["spec"].get("tokens") or 0), 1))
    return obs


def observations(rows: list[Row], measure: Measure) -> list[dict[str, Any]]:
    """One record per build, or per cell for a cross-seed measure, with the model's columns."""
    usable = [
        r
        for r in rows
        if r.get("budget_profile", "standard") == measure.profile
        and (r.get("spec") or {}).get("ingredients") is not None
    ]
    out: list[dict[str, Any]] = []
    if measure.value is not None:
        for r in usable:
            y = measure.value(r)
            if y is not None:
                out.append({**_base(r), "y": y})
        return out
    cells: dict[tuple[Any, ...], list[Row]] = {}
    for r in usable:
        cells.setdefault(tuple(r.get(k) for k in CELL), []).append(r)
    for members in cells.values():
        if len({m["seed"] for m in members}) < MIN_SWIRL_SEEDS:
            continue
        y = normalized_divergence([m.get("test_results") or {} for m in members])
        if y is None:
            continue
        bases = [_base(m) for m in members]
        obs = dict(bases[0])
        # In hippo each seed is its own written spec, so tags can differ within a cell.
        for col in (*INGREDIENT_IDS, LOG_TOKENS):
            obs[col] = sum(b[col] for b in bases) / len(bases)
        out.append({**obs, "y": y})
    return out


@dataclass
class Fit:
    terms: list[dict[str, Any]]  # term, coef, se, ci_low, ci_high, p
    n: int
    tasks: int
    dropped: list[str]
    reason: str = ""  # set when the model is not estimable; terms is then empty


def fit_mixed_model(obs: list[dict[str, Any]]) -> Fit:
    """``y ~ ingredient indicators + log(spec tokens) + (1 | task)``.

    Never raises on thin or singular data: the reason comes back in ``Fit.reason``.
    Columns that do not vary, or that repeat a combination of earlier columns, are left
    out and named in ``Fit.dropped``.
    """
    import numpy as np
    import pandas as pd
    import statsmodels.api as sm

    df = pd.DataFrame(obs)
    n = len(df)
    tasks = int(df["task"].nunique()) if n else 0
    if tasks < 2:
        return Fit([], n, tasks, [], f"needs at least 2 tasks, has {tasks}")
    if df["y"].nunique() < 2:
        return Fit([], n, tasks, [], "the outcome does not vary")
    design = np.ones((n, 1))
    kept: list[str] = []
    dropped: list[str] = []
    for col in (*INGREDIENT_IDS, LOG_TOKENS):
        trial = np.column_stack([design, df[col].to_numpy(dtype=float)])
        if np.linalg.matrix_rank(trial) > design.shape[1]:
            design, kept = trial, [*kept, col]
        else:
            dropped.append(col)
    if not kept:
        return Fit([], n, tasks, dropped, "no ingredient or length term varies")
    # Intercept, slopes, the task variance and the residual variance all need data.
    if n < len(kept) + 4:
        return Fit([], n, tasks, dropped, f"{n} observations for {len(kept) + 3} parameters")
    exog = pd.DataFrame(design, columns=["intercept", *kept])
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            res = sm.MixedLM(df["y"].to_numpy(dtype=float), exog, groups=df["task"]).fit(reml=True)
        ci = res.conf_int()
        terms = [
            {
                "term": t,
                "coef": float(res.params[t]),
                "se": float(res.bse[t]),
                "ci_low": float(ci.loc[t, 0]),
                "ci_high": float(ci.loc[t, 1]),
                "p": float(res.pvalues[t]),
            }
            for t in kept
        ]
    except (np.linalg.LinAlgError, ValueError, FloatingPointError) as e:
        return Fit([], n, tasks, dropped, f"the fit failed ({type(e).__name__})")
    if not all(math.isfinite(v) for t in terms for v in (t["coef"], t["se"])):
        return Fit([], n, tasks, dropped, "the fit is singular")
    return Fit(terms, n, tasks, dropped)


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


def ablation_deltas(rows: list[Row], measure: Measure) -> list[dict[str, Any]]:
    """Variant minus parent format, paired within task, builder and model."""
    means: dict[tuple[Any, ...], list[float]] = {}
    for o in observations(rows, measure):
        means.setdefault((o["format"], o["task"], o["builder"], o["model"]), []).append(o["y"])
    out: list[dict[str, Any]] = []
    for variant in sorted({k[0] for k in means if _ABLATED.match(str(k[0]))}):
        m = _ABLATED.match(variant)
        assert m is not None
        deltas, tasks = [], set()
        for (fmt, task, builder, model), ys in means.items():
            parent = means.get((m["parent"], task, builder, model))
            if fmt == variant and parent:
                deltas.append(sum(ys) / len(ys) - sum(parent) / len(parent))
                tasks.add(task)
        if deltas:
            out.append(
                {
                    "variant": variant,
                    "parent": m["parent"],
                    "ingredient": m["ingredient"],
                    "delta": sum(deltas) / len(deltas),
                    "min": min(deltas),
                    "max": max(deltas),
                    "pairs": len(deltas),
                    "tasks": len(tasks),
                }
            )
    return out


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

    tagged = [r for r in rows if (r.get("spec") or {}).get("ingredients") is not None]
    out: list[tuple[str, str]] = []
    coef_rows: list[dict[str, Any]] = []
    delta_rows: list[dict[str, Any]] = []
    for cond in sorted({condition_label(r) for r in tagged}):
        subset = [r for r in tagged if condition_label(r) == cond]
        has_ablations = any(_ABLATED.match(str(r["format"])) for r in subset)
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
