"""The ingredient track (SPEC §3.10): tag every spec, ablate formats, compose designs.

Tags go on each spec's stats, so they land in ``spec.ingredients`` on the row. Ablated
and composed specs are made from a clean render or from ``Task.spec_inputs()``, so no
goal-implied fact reaches them; the task's withheld facts go only to the fidelity
judge's leak check, exactly as they do for a rendered spec.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from hippo.config import ExperimentConfig
from hippo.ingredients.ablate import AblatedSpec, GateResult, ablate_format
from hippo.ingredients.composed import render_composed
from hippo.ingredients.design import make_design
from hippo.ingredients.estimate import estimate_ablate_usd, estimate_tag_usd
from hippo.ingredients.tagger import JUDGE_PROMPT_HASH, tag_spec
from hippo.ingredients.taxonomy import DEFAULT_TAXONOMY, Taxonomy, load_taxonomy
from hippo.llm.base import BudgetExceeded, Usage, is_free
from hippo.pipeline.context import RunContext
from hippo.pipeline.jobs import Produced, Spec, pmap, produce
from hippo.pipeline.ledger import CapReached, Metered
from hippo.pipeline.specs import withheld_facts
from hippo.render.stats import spec_stats
from hippo.store import digest, hash_text
from hippo.tasks import Task
from hippo.verify import build_feedback, judge_spec
from hippo.verify.judge import JUDGE_PROMPT_HASH as GATE_PROMPT_HASH
from hippo.verify.stage import judging_worst_case_usd

STAGE = "spec_tags"
TAGS = "tags.json"
INGREDIENT = "ingredient"
ABLATE_RETRIES = 3

SpecKey = tuple[str, str]  # (task id, format)


@lru_cache(maxsize=4)
def _load(path: str) -> Taxonomy:
    return load_taxonomy(Path(path))


def taxonomy(cfg: ExperimentConfig) -> Taxonomy:
    """``ingredients/taxonomy.yaml``, in the working directory or beside the formats."""
    beside = Path(cfg.formats_dir).resolve().parent / DEFAULT_TAXONOMY
    return _load(str(DEFAULT_TAXONOMY if DEFAULT_TAXONOMY.is_file() else beside))


def _tags_key(ctx: RunContext, text: str) -> str:
    judge = ctx.cfg.judge
    return ctx.store.key(
        STAGE,
        {"spec": hash_text(text), "taxonomy": taxonomy(ctx.cfg).content_hash()},
        {"judge": judge.model_dump() if judge else None, "prompt": JUDGE_PROMPT_HASH},
    )


def tagging_worst_case_usd(cfg: ExperimentConfig, text: str) -> float:
    """The most tagging one spec can cost: nothing off the ingredient track or without a
    judge, where the rules decide alone."""
    if cfg.track != INGREDIENT or cfg.judge is None:
        return 0.0
    return estimate_tag_usd(cfg.judge, taxonomy(cfg), len(text) // 4)


def tags(ctx: RunContext, task: Task, text: str) -> dict[str, float]:
    """One spec's ingredient tags (id -> token share), from the store when it has them.

    The rules decide what they can. The judge is asked about the rest only when the
    config names one; its calls are held against the experiment's cap.
    """
    cfg, store = ctx.cfg, ctx.store
    tax, judge = taxonomy(cfg), cfg.judge
    key = _tags_key(ctx, text)
    with ctx.lock(STAGE, key):
        if not store.exists(STAGE, key):
            if judge is None:
                result = tag_spec(text, tax)
            else:
                worst = tagging_worst_case_usd(cfg, text)
                with ctx.ledger.hold(worst, spent_on="tagging", task=task.id) as held:
                    meter = Metered(ctx.client(judge.provider))
                    try:
                        result = tag_spec(text, tax, meter, judge.model, held.budget_usd)
                    except BudgetExceeded as e:
                        raise CapReached(str(e)) from e
                    finally:
                        held.charge(meter.cost_usd)
            record = {"ingredients": result.ingredients, "decided_by": result.decided_by}
            store.put(STAGE, key, {TAGS: json.dumps(record, indent=2)}, meta={"task": task.id})
        return json.loads((store.get(STAGE, key) / TAGS).read_text())["ingredients"]


def stored_tagged_stats(
    ctx: RunContext, task: Task, text: str, stats: dict[str, Any]
) -> dict[str, Any] | None:
    """``tagged_stats`` from the store alone: ``None`` when the spec is not tagged yet."""
    if ctx.cfg.track != INGREDIENT:
        return stats
    if not ctx.store.exists(STAGE, _tags_key(ctx, text)):
        return None
    return tagged_stats(ctx, task, text, stats)


def tagged_stats(ctx: RunContext, task: Task, text: str, stats: dict[str, Any]) -> dict[str, Any]:
    """``stats`` with the spec's tags added on the ingredient track, unchanged otherwise."""
    if ctx.cfg.track != INGREDIENT:
        return stats
    return {**stats, "ingredients": tags(ctx, task, text)}


def _variant(ctx: RunContext, task: Task, text: str, **more: Any) -> Spec:
    return Spec(text, tagged_stats(ctx, task, text, {**spec_stats(text).as_dict(), **more}))


def wanted_ingredients(cfg: ExperimentConfig) -> list[str]:
    if cfg.ablate_ingredients == "all":
        return [i.id for i in taxonomy(cfg).ingredients]
    return list(cfg.ablate_ingredients)


def ablation_worst_case_usd(cfg: ExperimentConfig, task: Task, spec_tokens: int) -> float:
    """Every wanted variant of one parent, with every retry rewritten and re-judged."""
    if cfg.judge is None:
        return 0.0
    n = len(wanted_ingredients(cfg))
    rewrites = estimate_ablate_usd(cfg.renderer, spec_tokens, n, ABLATE_RETRIES)
    gate = judging_worst_case_usd(task.spec_inputs(), withheld_facts(task), cfg.judge)
    return rewrites + n * (ABLATE_RETRIES + 1) * gate


def _ablate(ctx: RunContext, task: Task, parent_format: str, parent: Spec) -> list[AblatedSpec]:
    """Every ``<format>-no_<ingredient>`` variant of one rendered spec, through the real
    fidelity gate. Variants that never pass are kept and flagged, as renders are."""
    cfg = ctx.cfg
    judge = cfg.judge
    if judge is None:
        raise ValueError("ablation re-passes the fidelity gate and needs a 'judge' model")
    inputs, withheld = task.spec_inputs(), withheld_facts(task)
    gate_id = digest([judge.model_dump(), GATE_PROMPT_HASH, task.facts_hash()])
    rewriter = Metered(ctx.client(cfg.renderer.provider))
    gate_judge = Metered(ctx.client(judge.provider))

    def run(budget_usd: float) -> list[AblatedSpec]:
        def gate(candidate: str) -> GateResult:
            report = judge_spec(
                candidate, inputs.facts, withheld, gate_judge, judge.model, Usage(), budget_usd
            )
            return GateResult(report.gate_passed, build_feedback(report, inputs.facts))

        return ablate_format(
            ctx.store,
            parent.text,
            parent_format,
            taxonomy(cfg),
            rewriter,
            cfg.renderer.model,
            gate,
            gate_id,
            budget_usd=budget_usd,
            ingredients=wanted_ingredients(cfg),
            max_retries=ABLATE_RETRIES,
            interface=task.interface,
        )

    if is_free(cfg.renderer.provider) and is_free(judge.provider):
        return run(float("inf"))
    try:
        return run(0.0)  # with no budget, stored variants still come back
    except BudgetExceeded:
        pass
    worst = ablation_worst_case_usd(cfg, task, len(parent.text) // 4)
    with ctx.ledger.hold(worst, spent_on="ablate", task=task.id, format=parent_format) as held:
        try:
            return run(held.budget_usd)
        except BudgetExceeded as e:
            raise CapReached(str(e)) from e
        finally:
            # Rewrites and gate calls made before a failure were paid for all the same.
            held.charge(rewriter.cost_usd + gate_judge.cost_usd)


def _ablations(ctx: RunContext, task: Task, fmt: str, parent: Produced) -> dict[str, Produced]:
    if isinstance(parent, Exception):
        return {f"{fmt}-no_*": parent}
    made = produce(ctx, f"{task.id} | {fmt} ablations", lambda: _ablate(ctx, task, fmt, parent))
    if isinstance(made, Exception):
        return {f"{fmt}-no_*": made}
    return {
        v.format_id: produce(
            ctx,
            f"{task.id} | {v.format_id}",
            lambda v=v: _variant(ctx, task, v.text, fidelity_failed=v.fidelity_failed),
        )
        for v in made
    }


def _composed(ctx: RunContext, task: Task) -> dict[str, Produced]:
    cfg = ctx.cfg
    inputs = task.spec_inputs()

    def render(toggles: dict[str, bool]) -> Spec:
        text = render_composed(inputs, toggles, Path(cfg.formats_dir), cfg.interface_policy)
        return _variant(ctx, task, text)

    return {
        run.format_id: produce(
            ctx, f"{task.id} | {run.format_id}", lambda run=run: render(run.toggles)
        )
        for run in make_design().runs
    }


def composed_formats(cfg: ExperimentConfig) -> list[str]:
    return [run.format_id for run in make_design().runs] if cfg.composed else []


def expand(
    ctx: RunContext, tasks: list[Task], rendered: dict[SpecKey, Produced]
) -> dict[SpecKey, Produced]:
    """The clean specs of the ingredient track, in report order: each base format
    tagged, then its ablated variants, then the composed configurations."""
    cfg = ctx.cfg
    out: dict[SpecKey, Produced] = {}
    for (task_id, fmt), spec in rendered.items():
        task = next(t for t in tasks if t.id == task_id)
        out[(task_id, fmt)] = (
            spec
            if isinstance(spec, Exception)
            else produce(
                ctx,
                f"{task_id} | {fmt} tags",
                lambda task=task, spec=spec: _variant_of(ctx, task, spec),
            )
        )
    parents = [(t, f) for t in tasks for f in cfg.ablate_formats]
    ablated = pmap(
        lambda tf: _ablations(ctx, tf[0], tf[1], rendered[(tf[0].id, tf[1])]),
        parents,
        cfg.concurrency,
    )
    for (task, _), variants in zip(parents, ablated, strict=True):
        out.update({(task.id, fmt): spec for fmt, spec in variants.items()})
    if cfg.composed is not None:
        for task in tasks:
            out.update({(task.id, fmt): spec for fmt, spec in _composed(ctx, task).items()})
    return out


def _variant_of(ctx: RunContext, task: Task, spec: Spec) -> Spec:
    """A rendered spec with its tags added; its own stats (fidelity included) are kept."""
    return Spec(spec.text, tagged_stats(ctx, task, spec.text, spec.stats))
