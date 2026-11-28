"""Head-to-head Bradley-Terry and cost-efficiency (SPEC §3.8).

Both work on one metric inside one condition and track.
"""

from __future__ import annotations

from collections import defaultdict
from itertools import combinations
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import pandas as pd

Wins = dict[tuple[str, str], float]  # (winner, loser) -> wins; a tie adds 0.5 each way

# A weak prior (half a win each way per compared pair) keeps strengths finite when a
# format wins or loses every comparison.
_PRIOR = 0.5


def pairwise_wins(builds: pd.DataFrame, metric: str) -> Wins:
    """Within each task, every build of one format against every build of another.

    The higher value wins and ties split. Builds are not paired by seed.
    """
    wins: Wins = defaultdict(float)
    data = builds.dropna(subset=[metric])
    for _, task_rows in data.groupby("task"):
        by_format = {f: g[metric].tolist() for f, g in task_rows.groupby("format")}
        for a, b in combinations(sorted(by_format), 2):
            for x in by_format[a]:
                for y in by_format[b]:
                    wins[(a, b)] += 1.0 if x > y else 0.5 if x == y else 0.0
                    wins[(b, a)] += 1.0 if y > x else 0.5 if x == y else 0.0
    return dict(wins)


def bradley_terry(wins: Wins, iterations: int = 500, tol: float = 1e-10) -> dict[str, float]:
    """Bradley-Terry strengths by the MM algorithm, normalized to sum to 1."""
    items = sorted({name for pair in wins for name in pair})
    if not items:
        return {}
    w: dict[tuple[str, str], float] = defaultdict(float, wins)
    for a, b in combinations(items, 2):
        if w[(a, b)] + w[(b, a)] > 0:
            w[(a, b)] += _PRIOR
            w[(b, a)] += _PRIOR
    strength = dict.fromkeys(items, 1.0 / len(items))
    for _ in range(iterations):
        new: dict[str, float] = {}
        for i in items:
            total_wins = sum(w[(i, j)] for j in items if j != i)
            denom = sum(
                (w[(i, j)] + w[(j, i)]) / (strength[i] + strength[j]) for j in items if j != i
            )
            new[i] = total_wins / denom if denom else strength[i]
        norm = sum(new.values())
        new = {k: v / norm for k, v in new.items()}
        delta = max(abs(new[k] - strength[k]) for k in items)
        strength = new
        if delta < tol:
            break
    return strength


def bt_leaderboard(builds: pd.DataFrame, metric: str) -> pd.DataFrame:
    """Formats by Bradley-Terry strength on one metric, strongest first."""
    import pandas as pd

    wins = pairwise_wins(builds, metric)
    strength = bradley_terry(wins)
    out: list[dict[str, Any]] = []
    for fmt, value in strength.items():
        won = sum(v for (a, _), v in wins.items() if a == fmt)
        played = won + sum(v for (_, b), v in wins.items() if b == fmt)
        out.append(
            {"format": fmt, "bt_strength": value, "wins": won, "comparisons": int(round(played))}
        )
    frame = pd.DataFrame(out, columns=["format", "bt_strength", "wins", "comparisons"])
    return frame.sort_values("bt_strength", ascending=False, kind="stable").reset_index(drop=True)


def cost_efficiency(quality: pd.DataFrame, cost: pd.DataFrame) -> pd.DataFrame:
    """Per format: quality, cost per build, quality per dollar and Pareto membership.

    Takes two ``format_summary`` tables. A format is on the frontier when no other
    format is at least as cheap and at least as good, and better on one of the two.
    """
    import pandas as pd

    merged = quality[["format", "mean"]].merge(
        cost[["format", "mean"]], on="format", suffixes=("_quality", "_cost")
    )
    out: list[dict[str, Any]] = []
    points = list(merged.itertuples(index=False))
    for p in points:
        dominated = any(
            q.mean_cost <= p.mean_cost
            and q.mean_quality >= p.mean_quality
            and (q.mean_cost < p.mean_cost or q.mean_quality > p.mean_quality)
            for q in points
        )
        out.append(
            {
                "format": p.format,
                "must_pass_rate": p.mean_quality,
                "cost_usd_per_build": p.mean_cost,
                "pass_rate_per_usd": p.mean_quality / p.mean_cost if p.mean_cost > 0 else None,
                "on_pareto_frontier": not dominated,
            }
        )
    columns = [
        "format",
        "must_pass_rate",
        "cost_usd_per_build",
        "pass_rate_per_usd",
        "on_pareto_frontier",
    ]
    return pd.DataFrame(out, columns=columns)
