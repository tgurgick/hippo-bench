"""Build the full report from grade rows: tables, charts, ``report.md``, ``report.html``.

``build_report`` is the one entry point. It makes no API calls. The clean format track
is analysed here; hippo-condition and ingredient-track rows are handed, separately, to
their own optional modules, so no table or chart ever spans conditions or tracks.
"""

from __future__ import annotations

import importlib
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hippo.analyze.charts import Chart
from hippo.analyze.examples import SpecTexts
from hippo.analyze.families import Sources
from hippo.analyze.frame import builds_frame, cells_frame
from hippo.analyze.html import markdown_to_html
from hippo.analyze.sections import Context, Section, clean_sections
from hippo.tasks import Task

if TYPE_CHECKING:
    import pandas as pd

Row = dict[str, Any]

# (module, what it covers, row field, value): each gets only its own rows.
EXTENSIONS = (
    ("hippo.analyze.hippo_report", "hippo condition", "condition", "hippo"),
    ("hippo.analyze.ingredient_report", "ingredient track", "track", "ingredient"),
)

PREREGISTRATION = """\
Fixed before the first real run (SPEC §3.13). Headline claims are restricted to these.

- **Primary:** must-fact hidden-test pass rate, clean condition, standard budget. \
Fact-level, goal-implied facts excluded. Contrasts: each format against `raw_facts`.
- **Secondary** (Holm-corrected as a family): goal-implied pass rate, clean (goal \
clarity); must-fact pass rate under the tight budget, clean (prioritization); normalized \
outcome divergence across 5 or more seeds, clean (swirl); ambiguity-curve AUC as a delta \
against `no_spec`, hippo; sycophancy and contrarian rates, hippo; spec-level deference \
slope, authority-dose subset.
- **Exploratory:** everything else, including change-request measures, trajectory, churn, \
cost, the mixed-effects model and Bradley-Terry.

Each condition and track has its own leaderboard, and each dev-cycle family its own \
table. No score in this report combines conditions, tracks or families. Significance \
tests are suppressed below 10 tasks."""


@dataclass(frozen=True)
class Report:
    out_dir: Path
    markdown: str
    tables: dict[str, pd.DataFrame]  # every table the clean sections show, by name
    charts: list[Chart]
    files: list[Path]


def _is_build(row: Row) -> bool:
    """A row with no ``tests`` is a spec that was scored and never built."""
    return "tests" in row


def _field(row: Row, key: str) -> str:
    return row.get(key) or {"condition": "clean", "track": "format"}[key]


def _overview(rows: list[Row], swirl_seeds: int) -> str:
    built = [r for r in rows if _is_build(r)]
    counts = Counter(
        (_field(r, "condition"), _field(r, "track"), r.get("budget_profile") or "standard")
        for r in built
    )
    lines = ["| condition | track | budget profile | builds |", "|---|---|---|---|"]
    lines += [f"| {c} | {t} | {p} | {n} |" for (c, t, p), n in sorted(counts.items())]
    tasks = len({r["task"] for r in rows})
    scored_only = len(rows) - len(built)
    note = f" {scored_only} more specs were scored without a build." if scored_only else ""
    return (
        f"{len(built)} builds over {tasks} tasks.{note} Swirl needs {swirl_seeds} seeds per "
        "cell.\n\n" + "\n".join(lines)
    )


def _extension_sections(rows: list[Row], out_dir: Path) -> list[Section]:
    """Sections from the optional per-condition and per-track modules, when installed."""
    out: list[Section] = []
    for module_name, covers, key, value in EXTENSIONS:
        own = [r for r in rows if _field(r, key) == value]
        if not own:
            continue
        try:
            module = importlib.import_module(module_name)
        except ModuleNotFoundError as e:
            if e.name != module_name:
                raise
            out.append(
                (
                    f"{covers.capitalize()}: not analysed",
                    f"{len(own)} rows belong to the {covers}, but `{module_name}` is not "
                    "installed, so they are left out of this report.",
                )
            )
            continue
        out += module.sections(own, out_dir)
        # A measure defined across conditions (the robustness gap) needs the clean rows
        # too. Only a module that asks for them gets them.
        cross = getattr(module, "cross_condition_sections", None)
        if cross is not None:
            out += cross(rows)
    return out


def build_report(
    rows: list[Row],
    out_dir: Path,
    *,
    title: str = "HIPPO-Bench report",
    swirl_seeds: int = 5,
    tasks: Mapping[str, Task] | None = None,
    spec_texts: SpecTexts | None = None,
    seed: int = 0,
) -> Report:
    """Write ``results.parquet``, ``cells.parquet``, the charts and both report files.

    ``rows`` are grade rows (``GradeRow`` dicts); optional fields may be ``None`` and
    whatever depends on them is skipped with a stated reason. ``tasks`` (by task id)
    names the facts in the worked examples; ``spec_texts`` supplies spec excerpts.
    """
    if not any(_is_build(r) for r in rows):
        raise ValueError("no grade rows to analyze; run the experiment first")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    built = [r for r in rows if _is_build(r)]
    builds = builds_frame(built)
    cells = cells_frame(built, swirl_seeds)
    builds.to_parquet(out_dir / "results.parquet", index=False)
    cells.to_parquet(out_dir / "cells.parquet", index=False)

    def clean(frame: pd.DataFrame, profile: str) -> pd.DataFrame:
        mask = (
            (frame["condition"] == "clean")
            & (frame["track"] == "format")
            & (frame["budget_profile"] == profile)
        )
        return frame[mask].reset_index(drop=True)

    ctx = Context(
        rows=[
            r for r in rows if _field(r, "condition") == "clean" and _field(r, "track") == "format"
        ],
        sources=Sources(
            clean(builds, "standard"), clean(builds, "tight"), clean(cells, "standard")
        ),
        out_dir=out_dir,
        seed=seed,
        tasks=tasks,
        spec_texts=spec_texts,
    )
    sections: list[Section] = [
        ("What was built", _overview(rows, swirl_seeds)),
        ("Pre-registered metrics", PREREGISTRATION),
    ]
    if ctx.rows:
        sections += clean_sections(ctx)
    else:
        sections.append(("Clean condition", "No clean format-track rows to analyse."))
    sections += _extension_sections(rows, out_dir)

    markdown = f"# {title}\n\n" + "\n\n".join(f"## {name}\n\n{body}" for name, body in sections)
    markdown += "\n"
    (out_dir / "report.md").write_text(markdown)
    (out_dir / "report.html").write_text(markdown_to_html(markdown, out_dir, title))
    files = [out_dir / n for n in ("results.parquet", "cells.parquet", "report.md", "report.html")]
    files += [out_dir / c.file for c in ctx.charts]
    return Report(out_dir, markdown, ctx.tables, ctx.charts, files)
