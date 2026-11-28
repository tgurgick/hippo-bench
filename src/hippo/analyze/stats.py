"""Per-format means, bootstrap CIs and the pre-registered contrasts (SPEC §3.8).

The unit of analysis is the task: builds are averaged within task and format first, and
the bootstrap resamples tasks. Each function works on one metric at a time.
"""

from __future__ import annotations

import zlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import pandas as pd

BASELINE = "raw_facts"
MIN_TASKS_FOR_TESTS = 10
N_BOOT = 2000
SUMMARY_COLUMNS = ["format", "mean", "ci_low", "ci_high", "n_tasks", "n_builds"]


def task_means(frame: pd.DataFrame, metric: str) -> pd.DataFrame:
    """Task × format table of the metric's mean over builds. Missing values are skipped."""
    import pandas as pd

    if frame.empty or metric not in frame.columns:
        return pd.DataFrame()
    values = frame[["task", "format"]].assign(value=pd.to_numeric(frame[metric], errors="coerce"))
    values = values.dropna(subset=["value"])
    if values.empty:
        return pd.DataFrame()
    return values.groupby(["task", "format"])["value"].mean().unstack("format")


def bootstrap_ci(values: list[float], seed: int, n_boot: int = N_BOOT) -> tuple[float, float]:
    """95% percentile interval of the mean, resampling the values with replacement."""
    import numpy as np

    data = np.asarray(values, dtype=float)
    rng = np.random.default_rng(seed)
    draws = rng.integers(0, len(data), size=(n_boot, len(data)))
    low, high = np.percentile(data[draws].mean(axis=1), [2.5, 97.5])
    return float(low), float(high)


def format_summary(frame: pd.DataFrame, metric: str, seed: int = 0) -> pd.DataFrame:
    """Per format: mean of task-level means with a 95% CI from resampling tasks.

    A format with a single task gets no interval. A format with no data is left out.
    """
    import pandas as pd

    means = task_means(frame, metric)
    out: list[dict[str, Any]] = []
    for fmt in means.columns:
        per_task = means[fmt].dropna().tolist()
        low: float | None = None
        high: float | None = None
        if len(per_task) >= 2:
            # Seeded per format, so adding a format never changes another's interval.
            low, high = bootstrap_ci(per_task, seed + zlib.crc32(str(fmt).encode()))
        builds = frame.loc[frame["format"] == fmt, metric]
        out.append(
            {
                "format": fmt,
                "mean": sum(per_task) / len(per_task),
                "ci_low": low,
                "ci_high": high,
                "n_tasks": len(per_task),
                "n_builds": int(pd.to_numeric(builds, errors="coerce").notna().sum()),
            }
        )
    return pd.DataFrame(out, columns=SUMMARY_COLUMNS)


def holm(p_values: list[float]) -> list[float]:
    """Holm step-down adjusted p-values, in the input order."""
    order = sorted(range(len(p_values)), key=lambda i: p_values[i])
    adjusted = [0.0] * len(p_values)
    running = 0.0
    for rank, i in enumerate(order):
        running = max(running, min(1.0, (len(p_values) - rank) * p_values[i]))
        adjusted[i] = running
    return adjusted


def _wilcoxon_p(diffs: list[float]) -> float:
    from scipy.stats import wilcoxon

    if all(d == 0 for d in diffs):
        return 1.0  # scipy refuses an all-zero sample; no difference is no evidence
    return float(wilcoxon(diffs).pvalue)


def contrasts(
    frame: pd.DataFrame, metric: str, baseline: str = BASELINE
) -> tuple[list[dict[str, Any]], str | None]:
    """Each format against the baseline, paired within task.

    Returns the contrast rows and, when there are none, the reason. Effect sizes are
    always reported. ``p_raw`` is ``None`` with a stated reason below 10 paired tasks,
    where the smallest attainable p makes a significance claim meaningless.
    """
    means = task_means(frame, metric)
    if means.empty:
        return [], "no data for this metric"
    if baseline not in means.columns:
        return [], f"the baseline format `{baseline}` is not in these rows"
    out: list[dict[str, Any]] = []
    for fmt in means.columns:
        if fmt == baseline:
            continue
        paired = means[[fmt, baseline]].dropna()
        diffs = (paired[fmt] - paired[baseline]).tolist()
        row: dict[str, Any] = {
            "metric": metric,
            "format": fmt,
            "n_tasks": len(diffs),
            "mean_diff": sum(diffs) / len(diffs) if diffs else None,
            "tasks_higher": sum(d > 0 for d in diffs),
            "tasks_lower": sum(d < 0 for d in diffs),
            "p_raw": None,
            "p_holm": None,
            "test": "",
        }
        if len(diffs) < MIN_TASKS_FOR_TESTS:
            row["test"] = (
                f"suppressed: {len(diffs)} paired tasks, "
                f"significance tests need at least {MIN_TASKS_FOR_TESTS}"
            )
        else:
            row["p_raw"] = _wilcoxon_p(diffs)
            row["test"] = "paired Wilcoxon signed-rank on task-level means"
        out.append(row)
    return out, None if out else f"no format other than `{baseline}` in these rows"


def apply_holm(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Fill ``p_holm`` across every tested contrast in ``rows`` (one Holm family)."""
    tested = [r for r in rows if r["p_raw"] is not None]
    for row, adjusted in zip(tested, holm([r["p_raw"] for r in tested]), strict=True):
        row["p_holm"] = adjusted
    return rows
