"""The build stage: one spec, one builder, one budget, one seed -> one stored run.

The builder is given the spec text and nothing else. ``bare`` runs its loop on the
host, so no API key enters its sandbox. ``claude_code`` runs in a sandbox whose only
route out is a host-side proxy; the real key is read from the host's environment here
and handed to the proxy alone.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hippo.budgets import resolve_budget
from hippo.builders.bare import BUILDER_HASH, SYSTEM_HASH, BuildResult, run_bare_build
from hippo.builders.claude_code import (
    CLAUDE_CODE_IMAGE,
    CLAUDE_CODE_VERSION,
    claude_code_argv,
    run_claude_code_build,
)
from hippo.builders.proxy import BuildProxy
from hippo.changes.model import ChangeRequest, list_change_requests
from hippo.changes.phase import CR_DIR, MESSAGE_HASH, cr_phase
from hippo.config import Budget, BuilderRef, ExperimentConfig, Profile
from hippo.llm.base import is_free
from hippo.pipeline.context import RunContext
from hippo.stakeholder.agent import STAKEHOLDER_HASH, build_stakeholder
from hippo.store import Store, hash_text
from hippo.tasks import Task

STAGE = "runs"
API_KEY_ENV = "ANTHROPIC_API_KEY"


@dataclass(frozen=True)
class BuildSetup:
    """Everything that decides one build, and the run key made from it."""

    key: str
    builder: BuilderRef
    budget: Budget
    clarify: bool
    change_request: ChangeRequest | None
    worst_case_usd: float  # 0 when no model in the build is paid


def uses_clarify(cfg: ExperimentConfig, builder: BuilderRef) -> bool:
    """Clarify mode is a ``bare`` feature: only that loop has the ``ask_stakeholder`` tool."""
    return cfg.clarify.enabled and builder.name == "bare"


def change_request_for(
    cfg: ExperimentConfig, task: Task, builder: BuilderRef, profile: Profile
) -> ChangeRequest | None:
    """The change request a build continues into: the task's first, on standard-budget
    ``bare`` builds only (SPEC §3.12; ``claude_code`` has no session to continue)."""
    if not cfg.change_requests.enabled or profile != "standard" or builder.name != "bare":
        return None
    requests = list_change_requests(task.root)
    return requests[0] if requests else None


def build_cap_usd(
    cfg: ExperimentConfig, builder: BuilderRef, budget: Budget, cr: ChangeRequest | None
) -> float:
    """The most one build can cost. Stakeholder answers count against the build's own
    cost budget, so they add nothing; a change request adds its own budget."""
    stakeholder = cfg.clarify.stakeholder if uses_clarify(cfg, builder) else None
    if is_free(builder.provider) and (stakeholder is None or is_free(stakeholder.provider)):
        return 0.0
    return budget.max_cost_usd + (cfg.change_requests.budget.max_cost_usd if cr else 0.0)


def build_setup(
    cfg: ExperimentConfig,
    store: Store,
    pass_label: str,
    *,
    task: Task,
    spec_text: str,
    builder: BuilderRef,
    profile: Profile,
    seed: int,
) -> BuildSetup:
    """Resolve a build's budget, clarify mode and change request, and key the run.

    The key covers everything that changes the build. Raises ``LookupError`` for a
    tight build whose task has no calibration.
    """
    budget = resolve_budget(cfg, profile, task.id, store)
    clarify = uses_clarify(cfg, builder)
    cr = change_request_for(cfg, task, builder, profile)
    if builder.name == "bare":
        shown: Any = BUILDER_HASH
        image = cfg.image
    else:
        argv = claude_code_argv("{prompt}", "{model}", 0)
        shown = {"system": SYSTEM_HASH, "cli": CLAUDE_CODE_VERSION, "argv": argv}
        image = CLAUDE_CODE_IMAGE
    config: dict[str, Any] = {
        # Two tasks can be handed the same spec text (a shared bundle); they never share a build.
        "task": task.id,
        "builder": builder.model_dump(),
        "budget": budget.model_dump(),
        "profile": profile,
        "seed": seed,
        "sandbox": cfg.sandbox,
        # Builds are never shared: not between passes, and not between experiments.
        "experiment": cfg.name,
        "pass": pass_label,
        "snapshot_every": cfg.snapshot_every_turns,
        "clarify": None,
        "change_request": None,
    }
    if clarify and cfg.clarify.stakeholder is not None:
        config["clarify"] = {
            "max_questions": cfg.clarify.max_questions,
            "stakeholder": cfg.clarify.stakeholder.model_dump(),
            "prompt": STAKEHOLDER_HASH,
            "knowledge": task.spec_inputs().content_hash(),
        }
    if cr is not None:
        config["change_request"] = {
            "id": cr.id,
            "text": hash_text(cr.text),
            "message": MESSAGE_HASH,
            "budget": cfg.change_requests.budget.model_dump(),
        }
    key = store.key(STAGE, {"spec": hash_text(spec_text), "builder": shown, "image": image}, config)
    return BuildSetup(key, builder, budget, clarify, cr, build_cap_usd(cfg, builder, budget, cr))


def _bare(ctx: RunContext, setup: BuildSetup, task: Task, spec: str, run_dir: Path) -> BuildResult:
    cfg = ctx.cfg
    stakeholder = None
    if setup.clarify and cfg.clarify.stakeholder is not None:
        ref = cfg.clarify.stakeholder
        stakeholder = build_stakeholder(
            task, ctx.client(ref.provider), ref.model, cfg.clarify.max_questions
        )
    cr = setup.change_request
    with ctx.sandbox() as sandbox:
        return run_bare_build(
            spec_text=spec,
            sandbox=sandbox,
            llm=ctx.client(setup.builder.provider),
            model=setup.builder.model,
            budget=setup.budget,
            run_dir=run_dir,
            snapshot_every=cfg.snapshot_every_turns,
            clarify=stakeholder,
            change_request=cr_phase(cr, cfg.change_requests.budget) if cr else None,
        )


def _claude_code(
    ctx: RunContext, setup: BuildSetup, spec: str, run_dir: Path, held_usd: float
) -> BuildResult:
    """``held_usd`` is what the ledger set aside for this build. The proxy enforces the
    cost budget, so it is never given more than that."""
    api_key = os.environ.get(API_KEY_ENV, "")
    if not api_key:
        raise RuntimeError(f"the claude_code builder needs {API_KEY_ENV} in the host environment")
    cost_cap = min(setup.budget.max_cost_usd, held_usd)
    budget = setup.budget.model_copy(update={"max_cost_usd": cost_cap})
    with BuildProxy(
        api_key=api_key,
        model=setup.builder.model,
        budget=budget,
        provider=setup.builder.provider,
        upstream_url=ctx.upstream_url,
    ) as proxy:
        sandbox = ctx.claude_code_sandbox(proxy.port)
        try:
            return run_claude_code_build(
                spec_text=spec,
                sandbox=sandbox,
                proxy=proxy,
                model=setup.builder.model,
                budget=budget,
                run_dir=run_dir,
                snapshot_every=ctx.cfg.snapshot_every_turns,
            )
        finally:
            sandbox.close()


def run_cost_usd(run_dir: Path) -> float:
    """What a stored run cost: the initial build plus its change-request phase."""
    cost = float(json.loads((run_dir / "usage.json").read_text())["cost_usd"])
    cr_usage = run_dir / CR_DIR / "usage.json"
    if cr_usage.exists():
        cost += float(json.loads(cr_usage.read_text())["cost_usd"])
    return cost


def ensure_build(
    ctx: RunContext, setup: BuildSetup, *, task: Task, spec_text: str, meta: dict[str, Any]
) -> Path:
    """Run the build unless its run is already stored; return the run directory.

    Raises ``CapReached`` before starting when what is left of the experiment's cap
    cannot cover a full-budget build: a clipped build is never stored under the key of
    a full one. A provider failure propagates and stores nothing, so a re-run retries.
    """
    store = ctx.store
    with ctx.lock(STAGE, setup.key):
        if store.exists(STAGE, setup.key):
            return store.get(STAGE, setup.key)
        tags = {"spent_on": "build", "task": task.id, "key": setup.key[:16]}
        with ctx.ledger.hold(setup.worst_case_usd, **tags) as held:
            # The builder goes into the run's metadata: `hippo grade` reads it to decide
            # whether the workspace may ever run outside Docker.
            run_meta = {**meta, "task": task.id, "builder": setup.builder.model_dump()}
            with store.writer(STAGE, setup.key, meta=run_meta) as run_dir:
                if setup.builder.name == "bare":
                    result = _bare(ctx, setup, task, spec_text, run_dir)
                else:
                    result = _claude_code(ctx, setup, spec_text, run_dir, held.budget_usd)
                held.charge(run_cost_usd(run_dir))
        event = {
            **meta,
            "task": task.id,
            "key": setup.key,
            "exit_reason": result.exit_reason,
            "turns": result.turns,
            "cost_usd": held.spent_usd,
        }
        store.log("build", **event)
        return store.get(STAGE, setup.key)
