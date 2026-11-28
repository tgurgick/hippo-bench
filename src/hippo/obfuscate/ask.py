"""One tool-less model call with a spend check before it is made."""

from __future__ import annotations

from hippo.config import ModelRef
from hippo.extract.judge import BudgetExceeded
from hippo.llm.base import LLMClient, Usage, cost_usd


def worst_case_usd(ref: ModelRef, system: str, user: str, max_tokens: int) -> float:
    """An upper bound for one call: a generous token count for the prompt (3 characters
    per token) plus a full ``max_tokens`` reply. Raises for a model with no price on file."""
    return cost_usd(ref.provider, ref.model, (len(system) + len(user)) // 3 + 100, max_tokens)


def ask(
    llm: LLMClient,
    ref: ModelRef,
    system: str,
    user: str,
    usage: Usage,
    cap_usd: float,
    max_tokens: int,
) -> str:
    """Call the model without tools and add its usage to ``usage``.

    Refuses when the call's worst case could take the running total past ``cap_usd``.
    """
    worst = worst_case_usd(ref, system, user, max_tokens)
    if usage.cost_usd + worst > cap_usd:
        raise BudgetExceeded(
            f"calling {ref.model} could cost ${worst:.4f}, which would pass the "
            f"${cap_usd:.2f} cap (spent so far: ${usage.cost_usd:.4f}); raise the cap to continue"
        )
    resp = llm.complete(
        model=ref.model,
        system=system,
        messages=[{"role": "user", "content": user}],
        tools=None,
        max_tokens=max_tokens,
    )
    usage.add(resp.usage)
    return resp.text
