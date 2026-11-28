"""The render stage: one stored spec per (inputs, format, renderer, interface policy)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from hippo.config import ModelRef
from hippo.llm.base import LLMClient, cost_usd
from hippo.render.plugin import FormatPlugin
from hippo.render.renderer import (
    RENDER_MAX_TOKENS,
    RENDER_PROMPT_HASH,
    RENDER_SYSTEM,
    render_prompt,
    render_spec,
    skeleton,
)
from hippo.render.stats import estimate_tokens
from hippo.store import Store
from hippo.tasks import SpecInputs

STAGE = "specs"
# Worst-case input size is the token estimate times this, since the estimate can run low.
INPUT_MARGIN = 2


@dataclass(frozen=True)
class StoredSpec:
    """A spec in the store: ``dir`` holds ``spec.md`` and ``stats.json``."""

    key: str
    dir: Path
    cached: bool
    cost_usd: float


def call_worst_case_usd(ref: ModelRef, input_text: str, max_tokens: int) -> float:
    """The most one call can cost: a padded input estimate plus a full-length reply.

    Raises for a model with no price on file, by design.
    """
    return cost_usd(ref.provider, ref.model, INPUT_MARGIN * estimate_tokens(input_text), max_tokens)


def render_worst_case_usd(
    inputs: SpecInputs, plugin: FormatPlugin, renderer: ModelRef, interface_policy: str
) -> float:
    if not plugin.uses_llm:
        return 0.0
    prompt = render_prompt(skeleton(inputs, plugin, interface_policy), plugin, interface_policy)
    return call_worst_case_usd(renderer, RENDER_SYSTEM + prompt, RENDER_MAX_TOKENS)


def spec_key(
    store: Store,
    inputs: SpecInputs,
    plugin: FormatPlugin,
    renderer: ModelRef,
    interface_policy: str,
) -> str:
    return store.key(
        STAGE,
        {
            "inputs": inputs.content_hash(),
            "format": plugin.content_hash(),
            "prompts": RENDER_PROMPT_HASH,
        },
        {"renderer": renderer.model_dump(), "interface_policy": interface_policy},
    )


def render_to_store(
    store: Store,
    *,
    task_id: str,
    inputs: SpecInputs,
    plugin: FormatPlugin,
    renderer: ModelRef,
    llm: LLMClient,
    interface_policy: str = "verbatim_appendix",
) -> StoredSpec:
    """Render one spec with no fidelity gate, or return the stored one."""
    key = spec_key(store, inputs, plugin, renderer, interface_policy)
    if store.exists(STAGE, key):
        return StoredSpec(key, store.get(STAGE, key), cached=True, cost_usd=0.0)
    spec = render_spec(inputs, plugin, llm, renderer.model, interface_policy)
    stats = {"tokens": spec.tokens, "words": spec.words, "sections": spec.sections}
    path = store.put(
        STAGE,
        key,
        {"spec.md": spec.text, "stats.json": json.dumps(stats, indent=2)},
        meta={"task": task_id, "format": plugin.name},
    )
    store.log(
        "render",
        task=task_id,
        format=plugin.name,
        key=key,
        cost_usd=spec.usage.cost_usd,
        **stats,
    )
    return StoredSpec(key, path, cached=False, cost_usd=spec.usage.cost_usd)
