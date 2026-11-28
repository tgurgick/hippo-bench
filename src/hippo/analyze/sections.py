"""The report sections for one condition and track (the clean format track).

Each function returns ``(title, markdown)`` and records the tables and charts it made
on the context, so tests can check that none of them mixes families. The exploratory
sections live in ``sections_exploratory``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from hippo.analyze import charts
from hippo.analyze.context import PRIMARY, Context, Section
from hippo.analyze.families import FAMILIES, Family, family_table, metric_summary
from hippo.analyze.render import interval, is_missing, md_table
from hippo.analyze.sections_exploratory import (
    bradley_terry_section,
    cost_section,
    heatmap_section,
    lost_facts_sections,
    mixed_section,
    trajectory_section,
)
from hippo.analyze.stats import BASELINE, apply_holm, contrasts, format_summary

if TYPE_CHECKING:
    import pandas as pd

__all__ = [
    "PRIMARY",
    "Context",
    "Section",
    "bradley_terry_section",
    "clean_sections",
    "cost_section",
    "family_section",
    "heatmap_section",
    "leaderboard",
    "lost_facts_sections",
    "mixed_section",
    "primary_contrasts",
    "profile",
    "secondary_contrasts",
    "swirl_cells",
    "trajectory_section",
]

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
