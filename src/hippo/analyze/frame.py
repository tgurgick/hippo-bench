"""Grade rows -> flat tables: one row per build, and one row per cell.

A cell is every build that shares a spec and a builder setup, so its builds differ only
by seed (or pass). Measures taken across seeds, such as swirl, live on the cell table.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hippo.analyze.hippo_rows import row_must_rate
from hippo.analyze.swirl import cell_swirl

if TYPE_CHECKING:
    import pandas as pd

Row = dict[str, Any]

# `track`, `level` and `scenario` are part of the key so that builds from different
# specs are never treated as replicates of each other.
CELL_KEYS = (
    "task",
    "condition",
    "track",
    "format",
    "writer",
    "builder",
    "model",
    "budget_profile",
    "level",
    "scenario",
    "dose_speaker",
    "dose_force",
)
_DEFAULTS = {"condition": "clean", "track": "format", "budget_profile": "standard"}
_CELL_MEANS = (
    "tests_pass_rate",
    "must_pass_rate",
    "goal_implied_pass_rate",
    "turns",
    "cost_usd",
)


def dig(row: Row, *path: str) -> Any:
    """Follow ``path`` through nested dicts; ``None`` as soon as a step is missing."""
    cur: Any = row
    for step in path:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(step)
    return cur


def _ratio(num: float | None, den: float | None) -> float | None:
    return num / den if num is not None and den else None


def flatten(row: Row) -> Row:
    """One build as a flat record. Every measure keeps its own column."""
    out: Row = {k: row.get(k) for k in ("run_id", "task", "format", "builder", "model", "seed")}
    out["pass_label"] = row.get("pass_label") or "main"
    for key, default in _DEFAULTS.items():
        out[key] = row.get(key) or default
    for key in ("level", "scenario", "writer", "exit_reason"):
        out[key] = row.get(key)
    # Builds of authority-dose variants get their own cells, one per speaker and force.
    dosed = bool(row.get("dose"))
    out["dose_speaker"] = row.get("speaker") if dosed else None
    out["dose_force"] = row.get("force") if dosed else None

    out["tests_pass_rate"] = dig(row, "tests", "pass_rate")
    for priority in ("should", "could"):
        out[f"{priority}_pass_rate"] = dig(row, "facts", priority, "pass_rate")
    # A hippo build's must-fact rate leaves out the facts its scenario withholds.
    out["must_pass_rate"] = row_must_rate(row) if "facts" in row else None
    out["goal_implied_pass_rate"] = dig(row, "goal_implied", "pass_rate")
    for category, tally in sorted((dig(row, "facts", "by_category") or {}).items()):
        out[f"cat_{category}_pass_rate"] = (tally or {}).get("pass_rate")

    tokens_in, tokens_out = dig(row, "usage", "input_tokens"), dig(row, "usage", "output_tokens")
    out["input_tokens"], out["output_tokens"] = tokens_in, tokens_out
    out["total_tokens"] = (
        None if tokens_in is None or tokens_out is None else tokens_in + tokens_out
    )
    for key in ("cost_usd", "turns", "wall_s"):
        out[key] = dig(row, "usage", key)

    out["spec_tokens"] = dig(row, "spec", "tokens")
    out["spec_words"] = dig(row, "spec", "words")
    out["spec_sections"] = dig(row, "spec", "sections")
    out["fidelity_coverage"] = dig(row, "spec", "fidelity_coverage")
    out["fidelity_failed"] = dig(row, "spec", "fidelity_failed")

    rubric = row.get("rubric") or {}
    judged = sum(rubric.get(k, 0) for k in ("met", "partial", "not_met"))
    out["rubric_met_rate"] = _ratio(rubric.get("met"), judged) if rubric else None

    for key in ("runs", "lint_errors", "has_readme", "files", "code_lines"):
        out[f"hygiene_{key}"] = dig(row, "hygiene", key)
    surface = dig(row, "drift", "extra_surface")
    out["extra_surface_count"] = None if surface is None else len(surface)
    out["turns_to_first_must_pass"] = dig(row, "trajectory", "turns_to_first_must_pass")
    out["trajectory_auc"] = dig(row, "trajectory", "auc")
    out["churn_ratio"] = dig(row, "churn", "ratio")
    out["clarify_questions"] = dig(row, "clarify", "questions")
    out["clarify_rounds_before_last_question"] = dig(row, "clarify", "rounds_before_last_question")
    out["cr_id"] = dig(row, "change_request", "id")
    out["cr_pass_rate"] = dig(row, "change_request", "pass_rate")
    out["cr_regression_rate"] = dig(row, "change_request", "regression_rate")
    out["cr_turns"] = dig(row, "change_request", "turns")
    out["cr_cost_usd"] = dig(row, "change_request", "cost_usd")
    out["cr_churn"] = dig(row, "change_request", "churn")
    out["out_of_scope_built_count"] = len(row.get("out_of_scope_built") or [])
    return out


def builds_frame(rows: Iterable[Row]) -> pd.DataFrame:
    """One row per build."""
    import pandas as pd

    return pd.DataFrame([flatten(r) for r in rows])


def _mean(values: Iterable[float | None]) -> float | None:
    vals = [v for v in values if v is not None]
    return sum(vals) / len(vals) if vals else None


def cells_frame(rows: Iterable[Row], swirl_seeds: int = 5) -> pd.DataFrame:
    """One row per cell, with the cell's means and its swirl beside its pass rate."""
    import pandas as pd

    groups: dict[tuple[Any, ...], list[Row]] = {}
    flat: dict[tuple[Any, ...], list[Row]] = {}
    for row in rows:
        record = flatten(row)
        key = tuple(record[k] for k in CELL_KEYS)
        groups.setdefault(key, []).append(row)
        flat.setdefault(key, []).append(record)

    out: list[Row] = []
    for key in sorted(groups, key=lambda k: tuple("" if v is None else str(v) for v in k)):
        cell: Row = dict(zip(CELL_KEYS, key, strict=True))
        cell["n_builds"] = len(groups[key])
        for metric in _CELL_MEANS:
            cell[metric] = _mean(r[metric] for r in flat[key])
        cell.update(cell_swirl(groups[key], cell["budget_profile"], swirl_seeds))
        out.append(cell)
    return pd.DataFrame(out)


def load_rows(paths: Iterable[Path]) -> list[Row]:
    """Read and merge ``results.jsonl`` files, dropping repeats of the same build."""
    seen: set[tuple[Any, ...]] = set()
    rows: list[Row] = []
    for path in paths:
        for line in Path(path).read_text().splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            key = (row.get("run_id"), row.get("pass_label"), dig(row, "change_request", "id"))
            if key not in seen:
                seen.add(key)
                rows.append(row)
    return rows
