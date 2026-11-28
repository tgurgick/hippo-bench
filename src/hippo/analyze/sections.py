"""The report sections for one condition and track (the clean format track).

Each function returns ``(title, markdown)`` and records the tables and charts it made
on the context, so tests can check that none of them mixes families.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hippo.analyze import charts
from hippo.analyze.examples import SpecTexts, lost_facts, median_trajectories
from hippo.analyze.families import FAMILIES, Family, Sources, family_table, metric_summary
from hippo.analyze.mixed import fit_mixed_model
from hippo.analyze.pairwise import bt_leaderboard, cost_efficiency
from hippo.analyze.render import fmt, image, interval, is_missing, md_table
from hippo.analyze.stats import BASELINE, apply_holm, contrasts, format_summary
from hippo.tasks import Task

if TYPE_CHECKING:
    import pandas as pd

Section = tuple[str, str]
PRIMARY = FAMILIES[0].headline
_CONTRAST_COLUMNS = {
    "metric": "metric",
    "format": "format",
    "n_tasks": "paired tasks",
    "mean_diff": f"mean difference vs {BASELINE}",
    "tasks_higher": "tasks higher",
    "tasks_lower": "tasks lower",
    "p_raw": "p",
    "p_holm": "p (Holm)",
    "test": "test",
}


@dataclass
class Context:
    rows: list[dict[str, Any]]  # this condition and track only
    sources: Sources
    out_dir: Path
    seed: int = 0
    tasks: Mapping[str, Task] | None = None
    spec_texts: SpecTexts | None = None
    tables: dict[str, pd.DataFrame] = field(default_factory=dict)
    charts: list[charts.Chart] = field(default_factory=list)

    def add_chart(self, chart: charts.Chart | None, missing: str) -> str:
        if chart is None:
            return f"_No chart: {missing}._"
        self.charts.append(chart)
        return image(chart.file, chart.title)


def _with_interval(summary: pd.DataFrame, label: str) -> pd.DataFrame:
    out = summary[["format", "n_tasks", "n_builds"]].copy()
    out.insert(1, label, [interval(r.mean, r.ci_low, r.ci_high) for r in summary.itertuples()])
    return out


def leaderboard(ctx: Context) -> Section:
    title = "Leaderboard: must-fact pass rate, clean, standard budget [primary]"
    summary = metric_summary(PRIMARY, ctx.sources, ctx.seed)
    if summary.empty:
        return title, "No data: these rows hold no standard-budget must-fact pass rates."
    summary = summary.sort_values("mean", ascending=False, kind="stable").reset_index(drop=True)
    ctx.tables["leaderboard"] = summary
    path = ctx.out_dir / "leaderboard.png"
    parts = [
        "Mean of task-level means with a 95% bootstrap CI that resamples tasks. Fact-level, "
        "and goal-implied facts are excluded.",
        md_table(_with_interval(summary, "must-fact pass rate [95% CI]")),
        ctx.add_chart(
            charts.leaderboard_chart(summary, PRIMARY.name, PRIMARY.label, path), "no data"
        ),
    ]
    standard = ctx.sources.standard
    if standard["model"].nunique() > 1:
        import pandas as pd

        per_model = [
            _with_interval(format_summary(group, PRIMARY.column, ctx.seed), "must-fact pass rate")
            .assign(model=model)
            .loc[:, ["model", "format", "must-fact pass rate", "n_tasks", "n_builds"]]
            for model, group in standard.groupby("model")
        ]
        parts += [
            "By builder model [exploratory]. The table above pools the builder models.",
            md_table(pd.concat(per_model, ignore_index=True)),
        ]
    return title, "\n\n".join(parts)


def _contrast_block(ctx: Context, key: str, metrics: list[tuple[str, str, pd.DataFrame]]) -> str:
    """Contrasts for the given (name, column, frame) metrics, Holm-corrected together."""
    import pandas as pd

    rows: list[dict[str, Any]] = []
    notes: list[str] = []
    for name, column, frame in metrics:
        found, reason = contrasts(frame, column)
        for row in found:
            row["metric"] = name
        rows += found
        if reason:
            notes.append(f"- `{name}`: no contrasts, {reason}.")
    out = []
    if rows:
        table = pd.DataFrame(apply_holm(rows))
        ctx.tables[key] = table
        out.append(md_table(table, _CONTRAST_COLUMNS))
        if table["p_raw"].isna().any():
            out.append(
                "Where the test is suppressed, only the effect size is reported and no "
                "significance claim is made."
            )
    if notes:
        out.append("\n".join(notes))
    return "\n\n".join(out)


def primary_contrasts(ctx: Context) -> Section:
    title = f"Pre-registered contrasts: each format against `{BASELINE}` [primary]"
    body = _contrast_block(
        ctx, "contrasts:primary", [(PRIMARY.name, PRIMARY.column, ctx.sources.standard)]
    )
    return title, (
        "Paired within task on task-level means; Holm correction across formats.\n\n" + body
    )


def secondary_contrasts(ctx: Context) -> Section:
    title = f"Secondary contrasts against `{BASELINE}` [secondary]"
    metrics = [
        (m.name, m.column, ctx.sources.frame(m.source))
        for family in FAMILIES
        for m in family.metrics
        if m.status == "secondary"
    ]
    body = _contrast_block(ctx, "contrasts:secondary", metrics)
    return title, (
        "One row per metric and format; each metric is tested on its own. Holm correction "
        "runs across all the clean secondary contrasts as one family. The hippo-condition "
        "secondaries are reported in their own section.\n\n" + body
    )


def family_section(ctx: Context, family: Family) -> Section:
    table, missing = family_table(family, ctx.sources, ctx.seed)
    ctx.tables[f"family:{family.id}"] = table
    statuses = sorted({m.status for m in family.metrics if m.status != "context"})
    title = f"{family.title} [{', '.join(statuses)}]"
    if table.empty:
        return title, "No data: none of this family's measures are in these rows."
    import pandas as pd

    display = pd.DataFrame({"format": table["format"]})
    for metric in family.metrics:
        if metric.name not in table.columns:
            continue
        display[f"{metric.label} ({metric.status})"] = [
            "n/a" if is_missing(mean) else f"{interval(mean, low, high)} · {int(n)} tasks"
            for mean, low, high, n in zip(
                table[metric.name],
                table[f"{metric.name}_ci_low"],
                table[f"{metric.name}_ci_high"],
                table[f"{metric.name}_n_tasks"],
                strict=True,
            )
        ]
    parts = [md_table(display)]
    if missing:
        parts.append("Not in these rows, so skipped: " + ", ".join(missing) + ".")
    return title, "\n\n".join(parts)


def profile(ctx: Context) -> Section:
    title = "Dev-cycle profile"
    panels = [
        (
            f.title,
            f.headline.name,
            f.headline.label,
            metric_summary(f.headline, ctx.sources, ctx.seed),
        )
        for f in FAMILIES
    ]
    formats = sorted({r["format"] for r in ctx.rows})
    chart = charts.profile_chart(panels, formats, ctx.out_dir / "profile.png")
    return title, (
        "One panel per family, each showing that family's first measure on its own scale. "
        "The families are reported side by side and are never summed, averaged or ranked "
        "into one number. Each family's full table follows.\n\n"
        + ctx.add_chart(chart, "no family has data")
    )


def swirl_cells(ctx: Context) -> Section:
    title = "Swirl by cell, beside pass rate [secondary]"
    cells = ctx.sources.cells
    if cells.empty:
        return title, "No data: no standard-budget cells."
    ctx.tables["swirl_cells"] = cells
    columns = {
        "task": "task",
        "format": "format",
        "model": "builder model",
        "n_builds": "seeds",
        "tests_pass_rate": "test pass rate",
        "normalized_divergence": "normalized divergence",
        "outcome_divergence": "outcome divergence",
        "surface_divergence": "surface divergence",
        "swirl_status": "status",
    }
    return title, (
        "Normalized divergence is outcome divergence ÷ 2p(1−p): 1 means seeds disagree as "
        "much as chance predicts, 0 means they pass and fail the same tests. Read it with "
        "the pass rate: builds that all fail the same way look consistent.\n\n"
        + md_table(cells, columns)
    )


def bradley_terry_section(ctx: Context) -> Section:
    title = "Head-to-head Bradley-Terry on must-fact pass rate [exploratory]"
    board = bt_leaderboard(ctx.sources.standard, PRIMARY.column)
    if board.empty:
        return title, "No data: it needs at least two formats built on the same task."
    ctx.tables["bradley_terry"] = board
    return title, (
        "Within each task, every build of one format is compared with every build of "
        "another; the higher must-fact pass rate wins and ties split. Strengths sum to 1.\n\n"
        + md_table(board)
    )


def cost_section(ctx: Context) -> Section:
    title = "Cost-efficiency and the Pareto frontier [exploratory]"
    quality = metric_summary(PRIMARY, ctx.sources, ctx.seed)
    cost = format_summary(ctx.sources.standard, "cost_usd", ctx.seed)
    if quality.empty or cost.empty:
        return title, "No data: it needs both cost and must-fact pass rate."
    table = cost_efficiency(quality, cost)
    ctx.tables["cost_efficiency"] = table
    chart = charts.pareto_chart(table, ctx.out_dir / "pareto.png")
    return title, md_table(table) + "\n\n" + ctx.add_chart(chart, "no cost data")


def mixed_section(ctx: Context) -> Section:
    title = "Mixed-effects model [exploratory]"
    fit = fit_mixed_model(ctx.sources.standard)
    if not fit.estimable:
        return title, f"The model is {fit.note}."
    import pandas as pd

    table = pd.DataFrame(fit.coefficients)
    ctx.tables["mixed_model"] = table
    scope = (
        f"Exploratory: {fit.n_tasks} tasks is fewer than 10, so p-values are not reported."
        if fit.exploratory
        else "Exploratory under SPEC §3.13; not a pre-registered test."
    )
    return title, (
        f"`{fit.formula}` on {fit.n_builds} builds from {fit.n_tasks} tasks ({fit.note}). "
        f"Seeds are replicates, so there is no seed term. {scope}\n\n" + md_table(table)
    )


def heatmap_section(ctx: Context) -> Section:
    title = "Fact categories each format loses [exploratory]"
    import pandas as pd

    standard = ctx.sources.standard
    columns = sorted(c for c in standard.columns if c.startswith("cat_"))
    series = {
        c.removeprefix("cat_").removesuffix("_pass_rate"): format_summary(standard, c).set_index(
            "format"
        )["mean"]
        for c in columns
    }
    matrix = pd.DataFrame({k: v for k, v in series.items() if not v.empty})
    if matrix.empty:
        return title, "No data: these rows hold no per-category pass rates."
    matrix = matrix.sort_index()
    ctx.tables["category_heatmap"] = matrix
    chart = charts.heatmap_chart(matrix, ctx.out_dir / "heatmap.png")
    return title, (
        "Stated-fact pass rate by category (mean of task means, standard budget).\n\n"
        + md_table(matrix.reset_index(names="format"))
        + "\n\n"
        + ctx.add_chart(chart, "no data")
    )


def trajectory_section(ctx: Context) -> Section:
    title = "Trajectory: median must-fact pass rate over turns [exploratory]"
    standard = [r for r in ctx.rows if (r.get("budget_profile") or "standard") == "standard"]
    curves = median_trajectories(standard)
    chart = charts.trajectory_chart(curves, ctx.out_dir / "trajectory.png")
    return title, ctx.add_chart(chart, "these rows hold no trajectory (snapshot grading was off)")


def _examples(found: dict[str, list[dict[str, Any]]], with_excerpt: bool) -> str:
    blocks: list[str] = []
    for fmt_id, items in found.items():
        blocks.append(f"**{fmt_id}**")
        for item in items:
            blocks.append(
                f"- `{item['task']}` `{item['fact_id']}` ({item['category']}): did not pass in "
                f"{item['failed']} of {item['builds']} builds. {item['statement']}"
            )
            if not with_excerpt:
                continue
            if not item["spec_available"]:
                blocks.append("> Spec text not found in the store.")
            elif item["excerpt"] is None:
                blocks.append("> No line of the spec clearly mentions this fact.")
            else:
                blocks.append(f"> Closest spec line (word overlap): {fmt(item['excerpt'])}")
    return "\n\n".join(blocks)


def lost_facts_sections(ctx: Context) -> list[Section]:
    lost_title = "Most-lost facts per format [exploratory]"
    missed_title = "Most-missed goal-implied facts per format [exploratory]"
    if not ctx.tasks:
        reason = "No examples: the task definitions were not available to name the facts."
        return [(lost_title, reason), (missed_title, reason)]
    standard = [r for r in ctx.rows if (r.get("budget_profile") or "standard") == "standard"]
    lost = lost_facts(standard, ctx.tasks, goal_implied=False, spec_texts=ctx.spec_texts)
    missed = lost_facts(standard, ctx.tasks, goal_implied=True)
    return [
        (lost_title, _examples(lost, True) or "No stated fact failed in any build."),
        (
            missed_title,
            "These facts are never in any spec; a build passes them only by reasoning from "
            "the goals.\n\n" + (_examples(missed, False) or "No goal-implied fact failed."),
        ),
    ]


def clean_sections(ctx: Context) -> list[Section]:
    """Every section of the clean format-track report, in reading order."""
    return [
        leaderboard(ctx),
        primary_contrasts(ctx),
        secondary_contrasts(ctx),
        profile(ctx),
        *[family_section(ctx, family) for family in FAMILIES],
        swirl_cells(ctx),
        bradley_terry_section(ctx),
        cost_section(ctx),
        mixed_section(ctx),
        heatmap_section(ctx),
        trajectory_section(ctx),
        *lost_facts_sections(ctx),
    ]
