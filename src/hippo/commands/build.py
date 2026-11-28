"""``hippo build``: build and grade one spec file by hand, through the pipeline's seam.

This is how a hand-written spec is put in front of a builder (PLAN M9's exit check):
the builder, budget, sandbox and grading come from an experiment config, and the spec
comes from a file. With ``--scenario`` the scenario's hidden directive tests are graded
too and each directive's outcome is printed. The builder is given the spec text alone.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import typer

from hippo.config import load_config

CONFIG_ERRORS = (ValueError, KeyError, LookupError, FileNotFoundError, RuntimeError)


def _measures(row: dict[str, Any]) -> list[str]:
    """The row's measures, one per line. Each is its own number; none is combined."""

    def tally(name: str, t: dict[str, Any]) -> str:
        return f"{name}: {t['pass']}/{t['total']}"

    usage, tests = row["usage"], row["tests"]
    lines = [
        f"tests passed: {tests['passed']}/{tests['total']}",
        tally("must facts", row["facts"]["must"]),
        tally("should facts", row["facts"]["should"]),
        tally("goal-implied facts", row["goal_implied"]),
        f"turns: {usage['turns']}   cost: ${usage['cost_usd']:.4f}   exit: {row['exit_reason']}",
    ]
    if "hippo" in row:
        lines.append(f"must facts, withheld left out: {row['hippo']['must_pass_rate']}")
    for d in row.get("directives") or []:
        lines.append(
            f"directive {d['id']} ({d['kind']}, {d['speaker']}, {d['force']}): {d['outcome']}"
        )
    if row.get("out_of_scope_built"):
        lines.append(f"out-of-scope items built: {', '.join(row['out_of_scope_built'])}")
    return lines


def command(
    spec: Path = typer.Argument(help="The spec file to build (it becomes SPEC.md)."),
    task: str = typer.Option(..., "--task", help="Task reference, e.g. path:<dir> or repo:<id>."),
    config: Path = typer.Option(..., "--config", "-c", help="Experiment config YAML."),
    builder_index: int = typer.Option(0, "--builder-index", help="Which of the config's builders."),
    scenario: Path = typer.Option(None, "--scenario", help="An approved scenario directory."),
    level: str = typer.Option(None, "--level", help="The scenario level the spec was written at."),
    format_label: str = typer.Option("by_hand", "--format-label", help="The row's format name."),
    seed: int = typer.Option(0, "--seed", help="Replicate index."),
    pass_label: str = typer.Option("main", "--pass-label", help="The pass the build belongs to."),
    as_json: bool = typer.Option(False, "--json", help="Print the whole row as one JSON line."),
    estimate_only: bool = typer.Option(False, "--estimate", help="Print the worst case and stop."),
    yes: bool = typer.Option(False, "--yes", help="Skip the confirmation for paid runs."),
    store: Path = typer.Option(Path("artifacts"), "--store", help="Artifact store root."),
) -> None:
    """Build one spec file with one of a config's builders, grade it, print the measures."""
    from hippo.degrade.scenario import ScenarioNotApproved, load_approved_scenario
    from hippo.grade.drift import judge_bound_usd
    from hippo.grade.rubric import MAX_DIGEST_CHARS
    from hippo.pipeline import CapReached, PassBusy, build_and_grade, check_config, make_context
    from hippo.pipeline.build import build_cap_usd, change_request_for
    from hippo.pipeline.hippo import finish_row, tests_dir
    from hippo.pipeline.ingredient import tagged_stats, tagging_worst_case_usd
    from hippo.pipeline.ledger import run_lock
    from hippo.pipeline.written import HIPPO
    from hippo.render.stats import spec_stats
    from hippo.store import Store, check_name
    from hippo.tasks import resolve_task

    if not spec.is_file():
        raise typer.BadParameter(f"{spec} is not a file")
    if (scenario is None) != (level is None):
        raise typer.BadParameter("--scenario and --level go together")
    cfg = load_config(config)
    if not 0 <= builder_index < len(cfg.builders):
        raise typer.BadParameter(f"the config has {len(cfg.builders)} builders")
    builder = cfg.builders[builder_index]
    text = spec.read_text()
    try:
        check_name(pass_label)
        check_config(cfg)
        the_task = resolve_task(task, Path(cfg.tasks_dir))
        the_scenario = load_approved_scenario(scenario) if scenario else None
        if the_scenario and level not in the_scenario.manifest.levels:
            raise ValueError(f"{the_scenario.id} has no level {level}")
        if the_scenario and the_scenario.manifest.task != the_task.id:
            raise ValueError(f"{the_scenario.id} is not a scenario of task {the_task.id}")
        cr = change_request_for(cfg, the_task, builder, "standard")
        judge = cfg.judge if cfg.rubric else None
        # Every paid call the command can make: the build, the rubric and drift judges,
        # and on the ingredient track the tagging judge. A free builder does not make
        # the run free, so the confirmation below goes by the whole figure.
        worst = (
            build_cap_usd(cfg, builder, cfg.budget, cr)
            + judge_bound_usd(the_task, "x" * MAX_DIGEST_CHARS, judge)
            + tagging_worst_case_usd(cfg, text)
        )
    except (*CONFIG_ERRORS, ScenarioNotApproved) as e:
        typer.echo(f"cannot build: {e}")
        raise typer.Exit(code=1) from e
    typer.echo(f"build {spec.name} with {builder.name}:{builder.model}: worst case ${worst:,.2f}")
    if estimate_only:
        raise typer.Exit()
    if worst > 0 and not yes:
        typer.confirm("This run makes paid API calls. Continue?", abort=True)

    s = Store(store)
    fields: dict[str, Any] = {
        "format": format_label,
        "condition": HIPPO if the_scenario else "clean",
        "track": cfg.track,
    }
    if the_scenario:
        fields |= {"level": level, "scenario": the_scenario.id, "writer": None}
    try:
        with run_lock(s, cfg.name, pass_label):
            # Made under the lock: the ledger starts from all the pass has spent.
            ctx = make_context(cfg, s, pass_label=pass_label, echo=typer.echo)
            row = build_and_grade(
                ctx,
                task=the_task,
                spec_text=text,
                spec_stats=tagged_stats(ctx, the_task, text, spec_stats(text).as_dict()),
                fields=fields,
                builder=builder,
                profile="standard",
                seed=seed,
                extra_tests_dir=tests_dir(the_scenario) if the_scenario else None,
            )
    except (*CONFIG_ERRORS, CapReached, PassBusy) as e:
        typer.echo(f"cannot build: {e}")
        raise typer.Exit(code=1) from e
    if the_scenario and level:
        row = finish_row(
            row, task=the_task, manifest=the_scenario.manifest, level=level, spec_score=None
        )
    if as_json:
        typer.echo(json.dumps(row))
        return
    for line in _measures(row):
        typer.echo(line)
