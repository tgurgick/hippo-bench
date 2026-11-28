"""The ingredient track's models: a mixed model per measure, and ablation deltas."""

from __future__ import annotations

import math
import re
import warnings
from dataclasses import dataclass
from typing import Any

from hippo.analyze.ingredient_measures import LOG_TOKENS, Measure, Row, observations
from hippo.ingredients.taxonomy import INGREDIENT_IDS

ABLATED = re.compile(rf"^(?P<parent>.+)-no_(?P<ingredient>{'|'.join(INGREDIENT_IDS)})$")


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


def ablation_deltas(rows: list[Row], measure: Measure) -> list[dict[str, Any]]:
    """Variant minus parent format, paired within task, builder and model."""
    means: dict[tuple[Any, ...], list[float]] = {}
    for o in observations(rows, measure):
        means.setdefault((o["format"], o["task"], o["builder"], o["model"]), []).append(o["y"])
    out: list[dict[str, Any]] = []
    for variant in sorted({k[0] for k in means if ABLATED.match(str(k[0]))}):
        m = ABLATED.match(variant)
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
