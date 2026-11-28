"""The exploratory sections of the clean format-track report (SPEC §3.13)."""

from __future__ import annotations

from typing import Any

from hippo.analyze import charts
from hippo.analyze.context import PRIMARY, Context, Section
from hippo.analyze.examples import lost_facts, median_trajectories
from hippo.analyze.families import metric_summary
from hippo.analyze.mixed import fit_mixed_model
from hippo.analyze.pairwise import bt_leaderboard, cost_efficiency
from hippo.analyze.render import fmt, md_table
from hippo.analyze.stats import format_summary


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
