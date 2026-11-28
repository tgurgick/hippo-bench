"""``hippo analyze``: build the report from an experiment's graded rows. No API calls."""

from __future__ import annotations

import json
from pathlib import Path

import typer

from hippo.config import ExperimentConfig, load_config
from hippo.store import META, Store
from hippo.tasks import Task, resolve_task


def _tasks(cfg: ExperimentConfig) -> dict[str, Task]:
    """The experiment's tasks by id; one that cannot be loaded is reported and skipped."""
    out: dict[str, Task] = {}
    for ref in cfg.tasks:
        try:
            task = resolve_task(ref, Path(cfg.tasks_dir))
        except (FileNotFoundError, ValueError) as e:
            typer.echo(f"note: fact examples will skip {ref}: {e}")
            continue
        out[task.id] = task
    return out


def _spec_texts(store: Store) -> dict[tuple[str, str], str]:
    """Rendered specs in the store by (task, format); the newest wins."""
    found: list[tuple[float, tuple[str, str], Path]] = []
    for meta_path in sorted((store.root / "specs").glob(f"*/{META}")):
        meta = json.loads(meta_path.read_text())
        spec = meta_path.parent / "spec.md"
        if "task" in meta and "format" in meta and spec.exists():
            found.append((meta.get("created", 0.0), (meta["task"], meta["format"]), spec))
    return {key: path.read_text() for _, key, path in sorted(found)}


def command(
    config: Path,
    pass_label: list[str] = typer.Option(
        ["main"], "--pass-label", help="Pass to analyse; repeat to merge several."
    ),
    store: Path = typer.Option(Path("artifacts"), "--store", help="Artifact store root."),
) -> None:
    """Analyse graded builds: results.parquet, charts, report.md and report.html."""
    from hippo.analyze.frame import load_rows
    from hippo.analyze.report import build_report

    cfg = load_config(config)
    s = Store(store)
    paths = [s.root / "reports" / cfg.name / label / "results.jsonl" for label in pass_label]
    missing = [str(p) for p in paths if not p.exists()]
    if missing:
        typer.echo("no graded rows at: " + ", ".join(missing) + "; run 'hippo run' first")
        raise typer.Exit(code=1)
    rows = load_rows(paths)
    if not rows:
        typer.echo("the results files hold no rows; run 'hippo run' first")
        raise typer.Exit(code=1)
    out_dir = s.named_dir("reports", cfg.name, "_".join(pass_label))
    report = build_report(
        rows,
        out_dir,
        title=f"{cfg.name} ({', '.join(pass_label)})",
        swirl_seeds=cfg.swirl_seeds or 5,
        tasks=_tasks(cfg),
        spec_texts=_spec_texts(s),
    )
    s.log("analyze", experiment=cfg.name, passes=pass_label, rows=len(rows), out=str(out_dir))
    typer.echo(f"analysed {len(rows)} builds")
    for path in report.files:
        typer.echo(f"wrote {path}")
