"""One budgeted model call that must come back as a JSON object."""

from __future__ import annotations

import json
from typing import Any

from hippo.llm.base import LLMClient, Usage


class BudgetExceeded(RuntimeError):
    pass


def parse_json_object(text: str) -> dict[str, Any]:
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise ValueError(f"the reply holds no JSON object: {text[:200]!r}")
    try:
        obj = json.loads(text[start : end + 1])
    except json.JSONDecodeError as e:
        raise ValueError(f"the reply is not valid JSON: {e}") from e
    if not isinstance(obj, dict):
        raise ValueError("the reply must be one JSON object")
    return obj


def ask(
    llm: LLMClient,
    model: str,
    system: str,
    messages: list[dict[str, Any]],
    usage: Usage,
    cap_usd: float,
    max_tokens: int,
) -> str:
    """Make one call unless the spend so far has reached the cap. Adds to ``usage``."""
    if usage.cost_usd >= cap_usd:
        raise BudgetExceeded(f"scenario spend cap ${cap_usd:.2f} reached")
    resp = llm.complete(model=model, system=system, messages=messages, max_tokens=max_tokens)
    usage.add(resp.usage)
    return resp.text
