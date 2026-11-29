"""The mixed-effects model: format, spec length and fidelity, with a task random effect.

``must_pass_rate ~ format + log(spec_tokens) + fidelity_coverage + (1|task)`` on build
rows (SPEC §3.8). Seeds are replicates, so there is no seed term. A term that is missing
or constant is dropped and named; a fit that cannot be estimated is reported, not raised.
"""

from __future__ import annotations

import re
import warnings
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from hippo.analyze.stats import BASELINE, MIN_TASKS_FOR_TESTS

if TYPE_CHECKING:
    import pandas as pd

OUTCOME = "must_pass_rate"
_FACTOR = re.compile(r"C\(format, [^ ]+\)\)")
_TERM = re.compile(r"C\(format, Treatment\(reference='(.+)'\)\)\[T\.(.+)\]")


@dataclass(frozen=True)
class MixedFit:
    estimable: bool
    note: str  # why not estimable, or what was dropped
    formula: str = ""
    n_builds: int = 0
    n_tasks: int = 0
    exploratory: bool = True
    coefficients: list[dict[str, Any]] = field(default_factory=list)


def _usable(series: pd.Series) -> bool:
    return bool(series.notna().all()) and series.nunique() > 1


def fit_mixed_model(builds: pd.DataFrame) -> MixedFit:
    """Fit on one condition's standard-budget builds. Never raises on a degenerate fit."""
    import numpy as np
    import pandas as pd
    import statsmodels.formula.api as smf

    if builds.empty or OUTCOME not in builds.columns:
        return MixedFit(False, "not estimable: no builds with a must-fact pass rate")
    data = builds[["task", "format"]].copy()
    data[OUTCOME] = pd.to_numeric(builds[OUTCOME], errors="coerce")
    tokens = pd.to_numeric(builds.get("spec_tokens"), errors="coerce")
    data["log_spec_tokens"] = np.log(tokens.where(tokens > 0))
    data["fidelity_coverage"] = pd.to_numeric(builds.get("fidelity_coverage"), errors="coerce")
    data = data.dropna(subset=[OUTCOME])

    n_tasks = data["task"].nunique()
    if n_tasks < 2:
        return MixedFit(False, f"not estimable: a task random effect needs 2+ tasks, got {n_tasks}")
    if data[OUTCOME].nunique() < 2:
        return MixedFit(False, "not estimable: the must-fact pass rate is constant")

    terms: list[str] = []
    dropped: list[str] = []
    if data["format"].nunique() > 1:
        reference = BASELINE if BASELINE in set(data["format"]) else sorted(data["format"])[0]
        terms.append(f"C(format, Treatment(reference='{reference}'))")
    else:
        dropped.append("format (one format only)")
    for column in ("log_spec_tokens", "fidelity_coverage"):
        if _usable(data[column]):
            terms.append(column)
        else:
            dropped.append(f"{column} (missing or constant)")
    if not terms:
        return MixedFit(False, "not estimable: every fixed-effect term is missing or constant")

    formula = f"{OUTCOME} ~ {' + '.join(terms)}"
    zero_variance = False
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            model = smf.mixedlm(formula, data, groups=data["task"])
            if np.linalg.matrix_rank(model.exog) < model.exog.shape[1]:
                return MixedFit(
                    False, "not estimable: the fixed-effect terms are collinear", formula
                )
            try:
                # Powell as the fallback: with no task-to-task variance the optimum sits
                # on the boundary, where the gradient methods stop short.
                result = model.fit(reml=True, method=["lbfgs", "powell"])
            except np.linalg.LinAlgError:
                # At that boundary some platforms' linear algebra cannot invert the
                # random-effect covariance at all. With zero task variance the mixed
                # model is ordinary least squares, so fit that and say so.
                ols = smf.ols(formula, data).fit()
                params, errors, pvalues, zero_variance = ols.params, ols.bse, ols.pvalues, True
            else:
                if not result.converged or not np.isfinite(result.bse_fe).all():
                    return MixedFit(
                        False, "not estimable: the fit is singular or did not converge", formula
                    )
                params, errors, pvalues = result.fe_params, result.bse_fe, result.pvalues
                zero_variance = float(result.cov_re.iloc[0, 0]) < 1e-8
    except (np.linalg.LinAlgError, ValueError) as e:
        return MixedFit(False, f"not estimable: {type(e).__name__}: {e}", formula)

    exploratory = n_tasks < MIN_TASKS_FOR_TESTS
    coefficients = [
        {
            "term": _TERM.sub(r"format[\2 vs \1]", name),
            "coef": float(params[name]),
            "std_err": float(errors[name]),
            # No p-values below 10 tasks: the report makes no significance claims there.
            "p_value": None if exploratory else float(pvalues[name]),
        }
        for name in params.index
    ]
    note = f"dropped: {'; '.join(dropped)}" if dropped else "all terms estimated"
    if zero_variance:
        note += "; the task variance is estimated at zero"
    return MixedFit(
        True,
        note,
        _FACTOR.sub("format", formula) + " + (1|task)",
        len(data),
        n_tasks,
        exploratory,
        coefficients,
    )
