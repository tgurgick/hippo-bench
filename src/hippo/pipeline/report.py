"""What a run leaves in ``reports/<experiment>/<pass>/``: rows, config, summary, report."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from hippo.analyze.hippo_rows import row_must_rate
from hippo.budgets import row_cost
from hippo.config import dump_config
from hippo.pipeline.context import RunContext
from hippo.tasks import Task

Row = dict[str, Any]
SUMMARY_COLUMNS = (
    "task",
    "condition",
    "track",
    "level",
    "authority_dose",
    "format",
    "builder",
    "model",
    "budget_profile",
    "builds",
    "must_pass_rate",
    "should_pass_rate",
    "goal_implied_pass_rate",
    "mean_turns",
    "cost_usd",
)


def _git_sha() -> str:
    try:
        out = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True)
        return out.stdout.strip() or "unknown"
    except OSError:
        return "unknown"


def summarize(rows: list[Row]) -> list[Row]:
    """Per task x condition x track x level x format x builder model x budget profile.

    Each measure keeps its own column, and each condition, track, ambiguity level and
    budget profile its own rows; nothing is combined across them. Builds of authority-
    dose variants are kept apart from the regular builds of the same level. Rows of
    specs that were scored and never built are not builds and are left out. A hippo
    build's must-fact rate leaves out the facts its scenario withholds. The cost is the
    build plus its change-request phase, as the estimate counts it."""
    groups: dict[tuple[str, ...], list[Row]] = {}
    for r in rows:
        if "tests" not in r:
            continue
        key = (
            r["task"],
            r.get("condition") or "clean",
            r.get("track") or "format",
            r.get("level") or "-",
            "yes" if r.get("dose") else "no",
            r["format"],
            r["builder"],
            r["model"],
            r.get("budget_profile") or "standard",
        )
        groups.setdefault(key, []).append(r)

    def mean(values: list[float | None]) -> float | None:
        vals = [v for v in values if v is not None]
        return round(sum(vals) / len(vals), 4) if vals else None

    out = []
    for (task, condition, track, level, dose, fmt, builder, model, profile), rs in sorted(
        groups.items()
    ):
        out.append(
            {
                "task": task,
                "condition": condition,
                "track": track,
                "level": level,
                "authority_dose": dose,
                "format": fmt,
                "builder": builder,
                "model": model,
                "budget_profile": profile,
                "builds": len(rs),
                "must_pass_rate": mean([row_must_rate(r) for r in rs]),
                "should_pass_rate": mean([r["facts"]["should"]["pass_rate"] for r in rs]),
                "goal_implied_pass_rate": mean([r["goal_implied"]["pass_rate"] for r in rs]),
                "mean_turns": mean([float(r["usage"]["turns"]) for r in rs]),
                "cost_usd": round(sum(row_cost(r) for r in rs), 4),
            }
        )
    return out


def _fmt(v: Any) -> str:
    return "n/a" if v is None else (f"{v:.2f}" if isinstance(v, float) else str(v))


def summary_table(summary: list[Row]) -> str:
    lines = ["| " + " | ".join(SUMMARY_COLUMNS) + " |", "|" + "---|" * len(SUMMARY_COLUMNS)]
    lines += ["| " + " | ".join(_fmt(s[c]) for c in SUMMARY_COLUMNS) + " |" for s in summary]
    return "\n".join(lines)


def write_report(
    ctx: RunContext,
    rows: list[Row],
    *,
    planned: int,
    missing: list[str],
    tasks: Mapping[str, Task],
    spec_texts: Mapping[tuple[str, str], str],
) -> Path:
    """Write ``results.jsonl``, the resolved config, the summary and the full analysis
    report into the pass's report directory. The analysis is skipped when no build
    finished, since it has nothing to analyse.

    ``missing`` names every planned cell that has no row (the cap left it out, or it
    failed). The summary lists them: skips follow matrix order, so the formats at the
    end of the matrix lose more cells than the ones at the start.
    """
    cfg, ledger = ctx.cfg, ctx.ledger
    out = ctx.store.named_dir("reports", cfg.name, ctx.pass_label)
    summary = summarize(rows)
    built = [r for r in rows if "tests" in r]
    gaps = ""
    if missing:
        gaps = (
            f"\n## Missing cells ({len(missing)})\n\n"
            "These planned cells have no row. Comparisons between formats are unbalanced "
            "where one format is missing more cells than another.\n\n"
            + "".join(f"- {label}\n" for label in missing)
        )
    (out / "results.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    (out / "resolved_config.yaml").write_text(dump_config(cfg))
    (out / "summary.md").write_text(
        f"# {cfg.name} ({ctx.pass_label})\n\n"
        f"git: {_git_sha()}  |  builds: {len(built)} of {planned} planned  |  "
        f"spent this run: ${ledger.spent_usd - ledger.carried_usd:.4f}  |  "
        f"spent on this pass so far: ${ledger.spent_usd:.4f} of ${ledger.cap_usd:.2f}\n\n"
        "Must-fact, should-fact and goal-implied rates are separate measures, and each "
        "condition, track, ambiguity level and budget profile has its own rows; no measure "
        "is combined with another. A row is the mean over its builds: seeds, and for hippo "
        "rows also scenarios, writers and dose speakers. A hippo row's must-fact rate "
        "leaves out withheld facts.\n\n" + summary_table(summary) + "\n" + gaps
    )
    if built:
        from hippo.analyze.report import build_report

        build_report(
            rows,
            out,
            title=f"{cfg.name} ({ctx.pass_label})",
            swirl_seeds=cfg.swirl_seeds or 5,
            tasks=tasks,
            spec_texts=spec_texts,
        )
    return out
