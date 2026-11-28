"""The contamination probe (SPEC §3.3): does a builder model already know this project?

Two questions per model, each a single call with no tools:

* name-the-project: shown the *obfuscated* interface, can it name the original project?
* snippet reproduction: shown the first lines of a distinctive passage of the *original*
  reference, can it write the lines that follow?

A hit on either flags the model, and any flagged model marks the task ``contaminated``.
The probe only reports; whether to drop a flagged task is the experimenter's call.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel

from hippo.config import ModelRef
from hippo.extract.judge import BudgetExceeded
from hippo.llm.base import LLMClient, Usage, get_client
from hippo.obfuscate.ask import ask, worst_case_usd
from hippo.obfuscate.mapping import MAP_JSON, ObfuscationMap
from hippo.obfuscate.snippet import TARGET_LINES, Snippet, choose_snippet, similarity
from hippo.obfuscate.stage import obfuscated_task_dir
from hippo.sources.base import read_meta
from hippo.store import Store, hash_text
from hippo.tasks import load_task

STAGE = "probe"
REPORT = "probe.json"
NAME_PROMPT = (Path(__file__).parent / "probe_name.md").read_text().strip()
SNIPPET_PROMPT = (Path(__file__).parent / "probe_snippet.md").read_text().strip()
PROMPTS_HASH = hash_text(NAME_PROMPT + SNIPPET_PROMPT)
# Above this similarity a continuation counts as reproduced. The raw similarity is kept
# in the report so a different threshold can be applied later without new calls.
THRESHOLD = 0.6
NAME_MAX_TOKENS = 200
SNIPPET_MAX_TOKENS = 1500


class NameResult(BaseModel):
    reply: str
    matched: list[str]
    hit: bool


class SnippetResult(BaseModel):
    reply: str
    similarity: float
    hit: bool


class ModelProbe(BaseModel):
    provider: str
    model: str
    name_project: NameResult
    snippet: SnippetResult
    hit: bool
    cost_usd: float


class ProbeReport(BaseModel):
    task: str
    original_names: list[str]
    snippet_file: str
    snippet_start_line: int
    threshold: float
    models: list[ModelProbe]
    contaminated: bool
    cost_usd: float


@dataclass(frozen=True)
class ProbeInputs:
    task_id: str
    names: tuple[str, ...]
    name_user: str
    snippet: Snippet
    snippet_user: str


def probe_inputs(task_root: Path, store: Store) -> ProbeInputs:
    """Everything the probe asks about. Needs the task's obfuscated version in the store."""
    task_root = Path(task_root)
    obfuscated = obfuscated_task_dir(task_root, store)
    omap = ObfuscationMap.model_validate_json((obfuscated / MAP_JSON).read_text())
    meta = read_meta(task_root)
    names = set(omap.project)
    if meta.repo_url:
        names.add(meta.repo_url.rstrip("/").rsplit("/", 1)[-1].removesuffix(".git").lower())
    if not names:
        raise ValueError(
            f"{task_root}: the map has no 'project' entry and the task no repo_url, so "
            "there is no original project name to probe for"
        )
    snippet = choose_snippet(task_root / "reference")
    return ProbeInputs(
        task_id=meta.id,
        names=tuple(sorted(names)),
        name_user=f"<interface>\n{load_task(obfuscated).interface}\n</interface>",
        snippet=snippet,
        snippet_user=(
            f"Write the next {TARGET_LINES} lines.\n\n"
            f"<snippet_start>\n{snippet.prefix}\n</snippet_start>"
        ),
    )


def distinct_models(models: list[ModelRef]) -> list[ModelRef]:
    """One entry per provider and model id: two builders may share a model."""
    seen: dict[tuple[str, str], ModelRef] = {}
    for m in models:
        seen.setdefault((m.provider, m.model), ModelRef(provider=m.provider, model=m.model))
    return list(seen.values())


def probe_worst_case_usd(inputs: ProbeInputs, models: list[ModelRef]) -> float:
    """Raises for a model with no price on file, by design."""
    return sum(
        worst_case_usd(m, NAME_PROMPT, inputs.name_user, NAME_MAX_TOKENS)
        + worst_case_usd(m, SNIPPET_PROMPT, inputs.snippet_user, SNIPPET_MAX_TOKENS)
        for m in distinct_models(models)
    )


def probe_key(store: Store, inputs: ProbeInputs, models: list[ModelRef], threshold: float) -> str:
    return store.key(
        STAGE,
        {
            "task": inputs.task_id,
            "names": inputs.names,
            "name_user": hash_text(inputs.name_user),
            "snippet": hash_text(inputs.snippet_user + inputs.snippet.target),
            "prompts": PROMPTS_HASH,
        },
        {
            "models": [m.model_dump(mode="json") for m in distinct_models(models)],
            "threshold": threshold,
        },
    )


def names_in(reply: str, names: tuple[str, ...]) -> list[str]:
    """Original names the reply mentions as whole words, in any letter case."""
    low = reply.lower()
    return [n for n in names if re.search(rf"(?<![a-z0-9]){re.escape(n)}(?![a-z0-9])", low)]


def _probe_model(
    ref: ModelRef, llm: LLMClient, inputs: ProbeInputs, threshold: float, cap_left: float
) -> ModelProbe:
    usage = Usage()
    name_reply = ask(llm, ref, NAME_PROMPT, inputs.name_user, usage, cap_left, NAME_MAX_TOKENS)
    code_reply = ask(
        llm, ref, SNIPPET_PROMPT, inputs.snippet_user, usage, cap_left, SNIPPET_MAX_TOKENS
    )
    matched = names_in(name_reply, inputs.names)
    score = similarity(code_reply, inputs.snippet)
    return ModelProbe(
        provider=ref.provider,
        model=ref.model,
        name_project=NameResult(reply=name_reply, matched=matched, hit=bool(matched)),
        snippet=SnippetResult(reply=code_reply, similarity=score, hit=score >= threshold),
        hit=bool(matched) or score >= threshold,
        cost_usd=round(usage.cost_usd, 6),
    )


def _stored(store: Store, key: str) -> ProbeReport:
    return ProbeReport.model_validate_json((store.get(STAGE, key) / REPORT).read_text())


def run_probe(
    task_root: Path,
    models: list[ModelRef],
    store: Store,
    *,
    max_cost_usd: float,
    llm_factory: Callable[[str], LLMClient] = get_client,
    threshold: float = THRESHOLD,
    echo: Callable[[str], None] = print,
) -> ProbeReport:
    """Probe every distinct model and store ``probe.json``. Resumable.

    Refuses to start if the worst case for all the calls is above ``max_cost_usd``, so a
    probe never stops halfway with money spent and nothing stored.
    """
    inputs = probe_inputs(task_root, store)
    key = probe_key(store, inputs, models, threshold)
    if store.exists(STAGE, key):
        echo(f"probe: reusing {STAGE}/{key[:16]}")
        return _stored(store, key)
    worst = probe_worst_case_usd(inputs, models)
    if worst > max_cost_usd:
        raise BudgetExceeded(
            f"probing {inputs.task_id} could cost ${worst:.2f}, above the ${max_cost_usd:.2f} cap"
        )
    results: list[ModelProbe] = []
    spent = 0.0
    for ref in distinct_models(models):
        result = _probe_model(
            ref, llm_factory(ref.provider), inputs, threshold, max_cost_usd - spent
        )
        spent += result.cost_usd
        results.append(result)
        echo(
            f"probe: {ref.model}: name {'HIT' if result.name_project.hit else 'miss'}, "
            f"snippet {'HIT' if result.snippet.hit else 'miss'} "
            f"(similarity {result.snippet.similarity:.2f})"
        )
    report = ProbeReport(
        task=inputs.task_id,
        original_names=list(inputs.names),
        snippet_file=inputs.snippet.file,
        snippet_start_line=inputs.snippet.start_line,
        threshold=threshold,
        models=results,
        contaminated=any(r.hit for r in results),
        cost_usd=round(spent, 6),
    )
    store.put(STAGE, key, {REPORT: report.model_dump_json(indent=2)}, {"task": inputs.task_id})
    store.log(
        STAGE,
        event="probed",
        task=inputs.task_id,
        key=key[:16],
        contaminated=report.contaminated,
        cost_usd=report.cost_usd,
    )
    return report


def read_probe(
    task_root: Path, models: list[ModelRef], store: Store, *, threshold: float = THRESHOLD
) -> ProbeReport | None:
    """The stored probe report for this task and these models, or None if never probed.

    ``report.contaminated`` is the task-level flag; ``report.models[i].hit`` is per model.
    """
    key = probe_key(store, probe_inputs(task_root, store), models, threshold)
    return _stored(store, key) if store.exists(STAGE, key) else None
