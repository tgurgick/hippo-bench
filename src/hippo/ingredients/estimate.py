"""Worst-case cost of the ingredient track's paid calls: the tagging judge and ablation."""

from __future__ import annotations

from hippo.config import ModelRef
from hippo.ingredients.tagger import judge_calls_worst_case
from hippo.ingredients.taxonomy import Taxonomy
from hippo.llm.base import cost_usd

# Allowances for the prompt, the ingredient definition and the reply around a spec.
_PROMPT_TOKENS = 600
_JUDGE_REPLY_TOKENS = 600


def rough_tokens(text: str) -> int:
    return len(text) // 4


def estimate_tag_usd(ref: ModelRef, taxonomy: Taxonomy, spec_tokens: int) -> float:
    """Worst case: one judge call for every ingredient the rules cannot decide."""
    calls = judge_calls_worst_case(taxonomy)
    return cost_usd(
        ref.provider,
        ref.model,
        calls * (spec_tokens + _PROMPT_TOKENS),
        calls * _JUDGE_REPLY_TOKENS,
    )


def estimate_ablate_usd(ref: ModelRef, spec_tokens: int, variants: int, max_retries: int) -> float:
    """Worst case: every variant uses every retry, and each retry resends the history."""
    tokens_in = tokens_out = 0
    for attempt in range(max_retries + 1):
        tokens_in += _PROMPT_TOKENS + spec_tokens * (2 * attempt + 1) + 300 * attempt
        tokens_out += int(spec_tokens * 1.2) + 200
    return variants * cost_usd(ref.provider, ref.model, tokens_in, tokens_out)
