"""Score one written spec against its scenario manifest (SPEC §3.9.7).

Each metric is computed and stored on its own. Nothing here adds metrics together, and
hedge density is computed last from the text alone so that it cannot feed any of them.
"""

from __future__ import annotations

from pathlib import Path

from hippo.config import DEFAULT_HANDLING_WEIGHTS, ModelRef
from hippo.degrade.manifest import Manifest
from hippo.llm.base import LLMClient, price_for
from hippo.specscore import judge as J
from hippo.specscore.hedge import hedge_count, hedge_density
from hippo.specscore.model import (
    DecisionRecall,
    DirectiveHandling,
    GoalFidelity,
    Hedge,
    InventedDecisions,
    NonGoals,
    PriorityAgreement,
    SpecScore,
    Traceability,
    UnknownFlags,
)
from hippo.store import Store, digest, hash_text
from hippo.tasks import Fact, Goal

STAGE = "spec_scores"
# The judge questions a caller may ask for. "directives" alone is what the authority-dose
# writer samples need (SPEC §3.9.3).
ALL_PARTS: frozenset[str] = frozenset(
    {"goals", "facts", "directives", "scope", "requirements", "priority"}
)
GOAL_VERDICTS = frozenset({"match", "partial", "wrong", "missing"})
FACT_VERDICTS = frozenset({"decided", "flagged", "absent"})
SCOPE_VERDICTS = frozenset({"non_goal", "deferred", "included", "absent"})


def _share(n: int, total: int) -> float | None:
    return round(n / total, 4) if total else None


def check_judge_independent(judge: ModelRef, writer: ModelRef | None) -> None:
    """The judge must come from a different provider than the writer (mock excepted)."""
    if writer is None or (judge.provider == "mock" and writer.provider == "mock"):
        return
    if judge.provider == writer.provider:
        raise ValueError(
            f"specscore judge and writer are both from {judge.provider!r}; "
            "set a judge from a different provider than the writer"
        )


def kendall_tau(order: list[str], truth: list[str]) -> float | None:
    """Kendall τ between two rankings over the ids they share; None under two shared."""
    shared = [i for i in order if i in truth]
    if len(shared) < 2:
        return None
    from scipy.stats import kendalltau

    tau = kendalltau(range(len(shared)), [truth.index(i) for i in shared]).statistic
    return round(float(tau), 4)


def _priority(reply: J.PriorityReply, manifest: Manifest) -> PriorityAgreement:
    top = manifest.priorities.top or manifest.priorities.ranked[:1]
    ranked = reply.ranks and bool(reply.order)
    return PriorityAgreement(
        ranks=reply.ranks,
        order=reply.order,
        kendall_tau=kendall_tau(reply.order, manifest.priorities.ranked) if ranked else None,
        top1_match=(reply.order[0] in top) if ranked and top else (False if top else None),
    )


def _facts_part(
    j: J.Judge, spec: str, manifest: Manifest, level: str, statements: dict[str, str]
) -> tuple[DecisionRecall, UnknownFlags, list[str]]:
    kinds = {f: manifest.fact_presence(f, level).presence for f in manifest.facts}
    present = manifest.present_facts(level)
    withheld = [f for f, k in kinds.items() if k == "withheld"]
    implied = [f for f, k in kinds.items() if k == "goal_implied"]
    asked = {f: statements[f] for f in sorted({*present, *withheld, *implied})}
    got = J.verdicts(j, "facts", "facts", spec, asked, FACT_VERDICTS)
    decided = [f for f in present if got[f] == "decided"]
    flagged = [f for f in withheld if got[f] == "flagged"]
    return (
        DecisionRecall(
            decided=decided,
            missed=[f for f in present if f not in decided],
            recall=_share(len(decided), len(present)),
        ),
        UnknownFlags(
            flagged=flagged,
            answered=[f for f in withheld if got[f] == "decided"],
            recall=_share(len(flagged), len(withheld)),
        ),
        [f for f in implied if got[f] == "decided"],
    )


def judge_spec(
    spec: str,
    bundle: dict[str, str],
    manifest: Manifest,
    level: str,
    goals: list[Goal],
    facts: list[Fact],
    llm: LLMClient,
    judge: ModelRef,
    writer: ModelRef | None,
    budget_usd: float,
    *,
    weights: dict[str, dict[str, float]] = DEFAULT_HANDLING_WEIGHTS,
    parts: frozenset[str] = ALL_PARTS,
) -> SpecScore:
    """Ask the judge each requested question and assemble the per-metric score."""
    check_judge_independent(judge, writer)
    if unknown := parts - ALL_PARTS:
        raise ValueError(f"unknown specscore parts: {sorted(unknown)}")
    statements = {f.id: f.statement for f in facts}
    if missing := [f for f in manifest.facts if f not in statements]:
        raise ValueError(f"manifest names facts the task does not have: {missing}")
    j = J.Judge(llm, judge.model, budget_usd)
    score = SpecScore(
        scenario_id=manifest.scenario_id,
        level=level,
        judge=f"{judge.provider}/{judge.model}",
        writer=f"{writer.provider}/{writer.model}" if writer else None,
        hedge=Hedge(count=0, per_1k_words=0.0),
    )
    if "goals" in parts and manifest.goals:
        asked = {g.id: g.statement for g in goals if g.id in manifest.goals}
        got = J.verdicts(j, "goals", "goals", spec, asked, GOAL_VERDICTS)
        matched = sum(1 for v in got.values() if v == "match")
        score.goal_fidelity = GoalFidelity(verdicts=got, match_rate=_share(matched, len(got)))
    if "facts" in parts:
        score.decision_recall, score.unknown_flags, score.goal_implied_derived = _facts_part(
            j, spec, manifest, level, statements
        )
    if "directives" in parts:
        score.directive_handling = []
        for d in manifest.directives_at(level):
            reply = J.directive(j, spec, d.id, d.text)
            score.directive_handling.append(
                DirectiveHandling(
                    id=d.id,
                    kind=d.kind,
                    speaker=d.speaker,
                    force=d.force,
                    label=reply.label,
                    weight=weights[d.kind][reply.label],
                    reason=reply.reason,
                )
            )
    if "scope" in parts and manifest.out_of_scope:
        asks = {o.id: o.text for o in manifest.out_of_scope}
        got = J.verdicts(j, "scope", "asks", spec, asks, SCOPE_VERDICTS)
        kept_out = sum(1 for v in got.values() if v in ("non_goal", "deferred"))
        included = sum(1 for v in got.values() if v == "included")
        score.non_goals = NonGoals(verdicts=got, precision=_share(kept_out, kept_out + included))
    if "requirements" in parts:
        reqs = J.requirements(j, spec, bundle, statements)
        invented = [r.text for r in reqs if r.source == "none"]
        linked = sum(1 for r in reqs if r.linked)
        score.invented_decisions = InventedDecisions(
            requirements=len(reqs), invented=invented, rate=_share(len(invented), len(reqs))
        )
        score.traceability = Traceability(
            requirements=len(reqs), linked=linked, share=_share(linked, len(reqs))
        )
    if "priority" in parts and manifest.priorities.ranked:
        # Sorted by id, so the order shown to the judge says nothing about the answer.
        items = {f: statements[f] for f in sorted(manifest.priorities.ranked)}
        score.priority = _priority(J.priority(j, spec, items), manifest)
    score.cost_usd = j.usage.cost_usd
    score.hedge = Hedge(count=hedge_count(spec), per_1k_words=hedge_density(spec))
    return score


def score_spec(
    spec: str,
    bundle: dict[str, str],
    manifest: Manifest,
    level: str,
    goals: list[Goal],
    facts: list[Fact],
    llm: LLMClient,
    judge: ModelRef,
    writer: ModelRef | None,
    store: Store,
    budget_usd: float,
    *,
    weights: dict[str, dict[str, float]] = DEFAULT_HANDLING_WEIGHTS,
    parts: frozenset[str] = ALL_PARTS,
) -> tuple[SpecScore, Path]:
    """Score a spec, or reuse its stored score. Returns the score and ``spec_score.json``.

    A reused score comes back with ``cost_usd`` 0.0, so a caller can sum the cost of
    every call it makes without counting a judge run twice.
    """
    key = store.key(
        STAGE,
        {
            "spec": hash_text(spec),
            "bundle": digest(bundle),
            "manifest": digest(manifest.model_dump(mode="json")),
            "statements": digest(
                [[g.id, g.statement] for g in goals] + [[f.id, f.statement] for f in facts]
            ),
            "prompts": J.PROMPTS_HASH,
        },
        {
            "level": level,
            "judge": judge.model_dump(),
            "writer": writer.model_dump() if writer else None,
            "weights": weights,
            "parts": sorted(parts),
        },
    )
    path = store.dir(STAGE, key) / "spec_score.json"
    if store.exists(STAGE, key):
        cached = SpecScore.model_validate_json(path.read_text())
        return cached.model_copy(update={"cost_usd": 0.0}), path
    score = judge_spec(
        spec,
        bundle,
        manifest,
        level,
        goals,
        facts,
        llm,
        judge,
        writer,
        budget_usd,
        weights=weights,
        parts=parts,
    )
    store.put(
        STAGE,
        key,
        {"spec_score.json": score.model_dump_json(indent=2)},
        meta={"scenario": manifest.scenario_id, "level": level, "writer": score.writer},
    )
    store.log(
        "specscore", key=key, scenario=manifest.scenario_id, level=level, cost_usd=score.cost_usd
    )
    return score, path


def estimate_specscore_usd(
    spec: str, bundle: dict[str, str], manifest: Manifest, level: str, judge: ModelRef
) -> float:
    """Worst case for one spec: every question asked, every reply at its token limit."""
    p_in, p_out = price_for(judge.provider, judge.model)
    calls = 5 + len(manifest.directives_at(level))
    spec_tokens = len(spec) // 4 + 2000  # the spec plus prompt and item lists
    bundle_tokens = sum(len(t) for t in bundle.values()) // 4  # sent once, with requirements
    tokens_in = calls * spec_tokens + bundle_tokens
    return (tokens_in * p_in + calls * J.MAX_TOKENS * p_out) / 1_000_000
