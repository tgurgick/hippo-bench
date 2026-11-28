"""Run an experiment matrix: render, build, grade, report.

Every stage is keyed in the store, so a re-run skips finished work. A new
``pass_label`` gives builds fresh keys, which is how repeated passes are made.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hippo.builders.bare import SYSTEM_HASH, run_bare_build
from hippo.config import BuilderRef, ExperimentConfig, dump_config
from hippo.grade.grader import fact_scores, grade_workspace
from hippo.llm.base import LLMClient, get_client, price_for
from hippo.render.renderer import load_format, render_spec
from hippo.sandbox.base import Sandbox
from hippo.store import Store, check_name, hash_text
from hippo.tasks import Task, resolve_task

LLMFactory = Callable[[str], LLMClient]
SandboxFactory = Callable[[], Sandbox]
RENDER_MAX_TOKENS = 16_000  # the client's default reply cap


@dataclass(frozen=True)
class Cell:
    task: Task
    format: str
    builder: BuilderRef
    seed: int


@dataclass(frozen=True)
class Estimate:
    builds: int
    renders: int
    expected_usd: float
    worst_case_usd: float
    cap_usd: float

    def render(self) -> str:
        return (
            f"builds: {self.builds}  renders: {self.renders}\n"
            f"expected cost: ${self.expected_usd:,.2f}   "
            f"worst case: ${self.worst_case_usd:,.2f}   "
            f"experiment cap: ${self.cap_usd:,.2f}"
        )


def plan(cfg: ExperimentConfig) -> list[Cell]:
    tasks = [resolve_task(t, Path(cfg.tasks_dir)) for t in cfg.tasks]
    return [
        Cell(task, fmt, builder, seed)
        for task in tasks
        for fmt in cfg.formats
        for builder in cfg.builders
        for seed in range(cfg.seeds)
    ]


def estimate(cfg: ExperimentConfig) -> Estimate:
    """Cost before running. Worst case is every build hitting its own cap, plus every
    render at its largest input and reply.

    The expected figure is a rough guess (40% of the worst case) until M5 calibrates it
    against real runs. Models without a price on file make this raise, by design.
    """
    cells = plan(cfg)
    worst = 0.0
    for c in cells:
        p_in, p_out = price_for(c.builder.provider, c.builder.model)
        worst += 0.0 if (p_in, p_out) == (0.0, 0.0) else cfg.budget.max_cost_usd
    renders = len({(c.task.id, c.format) for c in cells})
    # A render is one call: bound it by the largest reply the client asks for.
    r_in, r_out = price_for(cfg.renderer.provider, cfg.renderer.model)
    for task in {c.task.id: c.task for c in cells}.values():
        # Input bound: the facts and interface appear at most twice (skeleton + appendix),
        # at a generous 3 characters per token, plus the prompt.
        chars = len(task.interface) + sum(len(f.model_dump_json()) for f in task.facts)
        per_render = (2 * chars / 3 + 2000) * r_in + RENDER_MAX_TOKENS * r_out
        worst += len(cfg.formats) * per_render / 1_000_000
    return Estimate(len(cells), renders, 0.4 * worst, worst, cfg.max_cost_usd)


def default_sandbox_factory(cfg: ExperimentConfig) -> SandboxFactory:
    if cfg.sandbox == "local":
        if cfg.uses_paid_api():
            raise ValueError(
                "sandbox 'local' has no isolation and may only be used with the mock provider"
            )
        from hippo.sandbox.local import LocalSandbox

        return LocalSandbox
    from hippo.sandbox.docker import DockerSandbox

    return lambda: DockerSandbox(cfg.image)


def _git_sha() -> str:
    try:
        out = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True)
        return out.stdout.strip() or "unknown"
    except OSError:
        return "unknown"


def run_experiment(
    cfg: ExperimentConfig,
    store: Store,
    *,
    pass_label: str = "main",
    llm_factory: LLMFactory = get_client,
    sandbox_factory: SandboxFactory | None = None,
    echo: Callable[[str], None] = print,
) -> list[dict[str, Any]]:
    check_name(pass_label)  # before any spend: it becomes a report directory
    sandbox_factory = sandbox_factory or default_sandbox_factory(cfg)
    clients: dict[str, LLMClient] = {}

    def client(provider: str) -> LLMClient:
        if provider not in clients:
            clients[provider] = llm_factory(provider)
        return clients[provider]

    spent = 0.0
    rows: list[dict[str, Any]] = []
    for cell in plan(cfg):
        label = (
            f"{cell.task.id} | {cell.format} | {cell.builder.name}:{cell.builder.model} "
            f"| seed {cell.seed}"
        )
        if spent >= cfg.max_cost_usd:
            echo(f"STOP  spend cap ${cfg.max_cost_usd:.2f} reached; skipping {label}")
            store.log("run", event="spend_cap_hit", experiment=cfg.name, spent=spent)
            break

        # --- render -------------------------------------------------------------
        inputs = cell.task.spec_inputs()
        plugin = load_format(Path(cfg.formats_dir), cell.format)
        spec_key = store.key(
            "specs",
            {"inputs": inputs.content_hash(), "format": plugin.content_hash()},
            {"renderer": cfg.renderer.model_dump(), "interface_policy": cfg.interface_policy},
        )
        if not store.exists("specs", spec_key):
            spec = render_spec(
                inputs,
                plugin,
                client(cfg.renderer.provider),
                cfg.renderer.model,
                cfg.interface_policy,
            )
            spent += spec.usage.cost_usd
            stats = {"tokens": spec.tokens, "words": spec.words, "sections": spec.sections}
            store.put(
                "specs",
                spec_key,
                {"spec.md": spec.text, "stats.json": json.dumps(stats, indent=2)},
                meta={"task": cell.task.id, "format": cell.format},
            )
            store.log("render", task=cell.task.id, format=cell.format, key=spec_key, **stats)
        spec_dir = store.get("specs", spec_key)
        spec_text = (spec_dir / "spec.md").read_text()
        spec_stats = json.loads((spec_dir / "stats.json").read_text())

        # --- build --------------------------------------------------------------
        if cell.builder.name != "bare":
            raise NotImplementedError(f"builder {cell.builder.name!r} arrives in M5")
        budget = cfg.budget
        run_key = store.key(
            "runs",
            {"spec": hash_text(spec_text), "system": SYSTEM_HASH, "image": cfg.image},
            {
                "builder": cell.builder.model_dump(),
                "budget": cfg.budget.model_dump(),
                "seed": cell.seed,
                "sandbox": cfg.sandbox,
                "pass": pass_label,
            },
        )
        if not store.exists("runs", run_key):
            paid = price_for(cell.builder.provider, cell.builder.model) != (0.0, 0.0)
            if paid and cfg.max_cost_usd - spent < budget.max_cost_usd:
                # A build clipped by the experiment cap would be stored under the key of
                # a full-budget build, so it is not started at all.
                echo(f"SKIP  not enough of the spend cap left for a full build: {label}")
                store.log("run", event="spend_cap_hit", experiment=cfg.name, spent=spent)
                continue
            sandbox = sandbox_factory()
            try:
                with store.writer(
                    "runs", run_key, meta={"task": cell.task.id, "format": cell.format}
                ) as run_dir:
                    result = run_bare_build(
                        spec_text=spec_text,
                        sandbox=sandbox,
                        llm=client(cell.builder.provider),
                        model=cell.builder.model,
                        budget=budget,
                        run_dir=run_dir,
                        snapshot_every=cfg.snapshot_every_turns,
                    )
            finally:
                sandbox.close()
            spent += result.usage.cost_usd
            store.log(
                "build",
                task=cell.task.id,
                format=cell.format,
                seed=cell.seed,
                key=run_key,
                exit_reason=result.exit_reason,
                turns=result.turns,
                cost_usd=result.usage.cost_usd,
            )
        run_dir = store.get("runs", run_key)
        usage = json.loads((run_dir / "usage.json").read_text())

        # --- grade --------------------------------------------------------------
        grade_key = store.key(
            "grades",
            {"run": run_key, "tests": cell.task.tests_hash(), "facts": cell.task.facts_hash()},
            {"sandbox": cfg.sandbox, "image": cfg.image},
        )
        if not store.exists("grades", grade_key):
            sandbox = sandbox_factory()
            try:
                results = grade_workspace(cell.task, run_dir / "workspace", sandbox)
            finally:
                sandbox.close()
            grade = {
                "run_id": run_key[:16],
                "task": cell.task.id,
                "format": cell.format,
                "builder": cell.builder.name,
                "model": cell.builder.model,
                "seed": cell.seed,
                "pass_label": pass_label,
                **fact_scores(cell.task, results),
                "test_results": results,
                "usage": {k: usage[k] for k in ("input_tokens", "output_tokens", "cost_usd")}
                | {"turns": usage["turns"], "wall_s": usage["wall_s"]},
                "spec": spec_stats,
                "exit_reason": usage["exit_reason"],
            }
            store.put("grades", grade_key, {"grade.json": json.dumps(grade, indent=2)})
            store.log("grade", task=cell.task.id, format=cell.format, key=grade_key)
        grade = json.loads((store.get("grades", grade_key) / "grade.json").read_text())
        rows.append(grade)
        must, implied = grade["facts"]["must"], grade["goal_implied"]
        echo(
            f"OK    {label}: must {must['pass']}/{must['total']}  "
            f"goal-implied {implied['pass']}/{implied['total']}  "
            f"turns {grade['usage']['turns']}  ({grade['exit_reason']})"
        )

    write_report(cfg, store, rows, pass_label, spent)
    return rows


def summarize(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Per format x builder model. Each family keeps its own column; nothing is combined."""
    groups: dict[tuple[str, str, str, str], list[dict[str, Any]]] = {}
    for r in rows:
        key = (r["task"], r["format"], r["builder"], r["model"])
        groups.setdefault(key, []).append(r)

    def mean(values: list[float | None]) -> float | None:
        vals = [v for v in values if v is not None]
        return round(sum(vals) / len(vals), 4) if vals else None

    out = []
    for (task, fmt, builder, model), rs in sorted(groups.items()):
        out.append(
            {
                "task": task,
                "format": fmt,
                "builder": builder,
                "model": model,
                "builds": len(rs),
                "must_pass_rate": mean([r["facts"]["must"]["pass_rate"] for r in rs]),
                "should_pass_rate": mean([r["facts"]["should"]["pass_rate"] for r in rs]),
                "goal_implied_pass_rate": mean([r["goal_implied"]["pass_rate"] for r in rs]),
                "mean_turns": mean([float(r["usage"]["turns"]) for r in rs]),
                "cost_usd": round(sum(r["usage"]["cost_usd"] for r in rs), 4),
            }
        )
    return out


def _fmt(v: Any) -> str:
    return "n/a" if v is None else (f"{v:.2f}" if isinstance(v, float) else str(v))


def summary_table(summary: list[dict[str, Any]]) -> str:
    cols = [
        "task",
        "format",
        "builder",
        "model",
        "builds",
        "must_pass_rate",
        "should_pass_rate",
        "goal_implied_pass_rate",
        "mean_turns",
        "cost_usd",
    ]
    lines = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    lines += ["| " + " | ".join(_fmt(s[c]) for c in cols) + " |" for s in summary]
    return "\n".join(lines)


def write_report(
    cfg: ExperimentConfig, store: Store, rows: list[dict[str, Any]], pass_label: str, spent: float
) -> Path:
    out = store.named_dir("reports", cfg.name, pass_label)
    summary = summarize(rows)
    (out / "results.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    (out / "resolved_config.yaml").write_text(dump_config(cfg))
    (out / "summary.md").write_text(
        f"# {cfg.name} ({pass_label})\n\n"
        f"git: {_git_sha()}  |  builds: {len(rows)}  |  spent: ${spent:.4f}\n\n"
        "Must-fact, should-fact and goal-implied rates are separate measures and are "
        "never combined.\n\n" + summary_table(summary) + "\n"
    )
    return out
