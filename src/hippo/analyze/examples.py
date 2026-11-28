"""Worked examples: the facts each format loses most often, and trajectory curves.

Fact statements come from the task; the spec excerpt is the spec line that shares the
most words with the fact, which is a heuristic and is labelled as one in the report.
"""

from __future__ import annotations

import re
import statistics
from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

from hippo.analyze.frame import dig
from hippo.tasks import Task

Row = dict[str, Any]
SpecTexts = Mapping[tuple[str, str], str]  # (task id, format) -> spec text

_WORD = re.compile(r"[a-z0-9_]{4,}")
_MIN_OVERLAP = 0.4


def spec_excerpt(statement: str, spec_text: str) -> str | None:
    """The spec line sharing the most words with the fact, or ``None`` if none is close."""
    wanted = set(_WORD.findall(statement.lower()))
    if not wanted:
        return None
    best, best_score = None, 0.0
    for line in spec_text.splitlines():
        score = len(wanted & set(_WORD.findall(line.lower()))) / len(wanted)
        if score > best_score:
            best, best_score = line.strip(), score
    return best if best_score >= _MIN_OVERLAP else None


def lost_facts(
    rows: Sequence[Row],
    tasks: Mapping[str, Task],
    *,
    goal_implied: bool,
    spec_texts: SpecTexts | None = None,
    top: int = 3,
) -> dict[str, list[dict[str, Any]]]:
    """Per format, the ``top`` facts that most often did not pass.

    Stated and goal-implied facts are never listed together: ``goal_implied`` picks one.
    Rows whose task is not in ``tasks`` are skipped, because without the task there is
    no telling which facts are goal-implied.
    """
    counts: dict[tuple[str, str, str], list[int]] = defaultdict(lambda: [0, 0])
    for row in rows:
        task = tasks.get(row["task"])
        if task is None:
            continue
        wanted = {f.id for f in task.facts if f.goal_implied == goal_implied}
        for fact_id, outcome in (dig(row, "facts", "outcomes") or {}).items():
            if fact_id in wanted:
                tally = counts[(row["format"], row["task"], fact_id)]
                tally[0] += 1
                tally[1] += outcome != "pass"

    out: dict[str, list[dict[str, Any]]] = defaultdict(list)
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1][1] / kv[1][0], -kv[1][0], kv[0]))
    for (fmt, task_id, fact_id), (builds, failed) in ranked:
        if failed == 0 or len(out[fmt]) >= top:
            continue
        fact = next(f for f in tasks[task_id].facts if f.id == fact_id)
        spec = (spec_texts or {}).get((task_id, fmt))
        out[fmt].append(
            {
                "task": task_id,
                "fact_id": fact_id,
                "category": fact.category,
                "statement": fact.statement,
                "failed": failed,
                "builds": builds,
                "spec_available": spec is not None,
                "excerpt": spec_excerpt(fact.statement, spec) if spec is not None else None,
            }
        )
    return dict(sorted(out.items()))


def median_trajectories(rows: Sequence[Row]) -> dict[str, list[tuple[int, float]]]:
    """Per format, the median must-pass rate at each turn across builds with a trajectory.

    A build holds its last measured value after its final snapshot, and counts for
    nothing before its first.
    """
    by_format: dict[str, list[list[tuple[int, float]]]] = defaultdict(list)
    for row in rows:
        points = sorted(
            (p["turn"], p["must_pass_rate"])
            for p in dig(row, "trajectory", "points") or []
            if p.get("must_pass_rate") is not None
        )
        if points:
            by_format[row["format"]].append(points)

    out: dict[str, list[tuple[int, float]]] = {}
    for fmt, builds in sorted(by_format.items()):
        turns = sorted({t for points in builds for t, _ in points})
        curve = []
        for turn in turns:
            values = [
                [v for t, v in points if t <= turn][-1] for points in builds if points[0][0] <= turn
            ]
            curve.append((turn, statistics.median(values)))
        out[fmt] = curve
    return out
