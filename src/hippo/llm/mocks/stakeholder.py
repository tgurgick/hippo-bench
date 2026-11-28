"""Mock stakeholder (``stakeholder:<anything>``): answers by word overlap with its facts.

It reads the facts out of the system prompt it is given, so it can only reveal what the
real stakeholder would hold. The best-matching fact is quoted; a question that shares
fewer than two content words with every fact gets "I don't know."
"""

from __future__ import annotations

import json
import re
from typing import Any

from hippo.llm.base import LLMResponse
from hippo.llm.mock import make_response

MIN_OVERLAP = 2


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9_]+", text.lower()) if len(w) >= 4}


def respond(
    arg: str, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None
) -> LLMResponse:
    m = re.search(r"<facts>\n(.*)\n</facts>", system, re.S)
    facts = json.loads(m.group(1)) if m else []
    question = str(messages[-1]["content"])
    asked = _words(question)
    best = max(facts, key=lambda f: len(asked & _words(f["statement"])), default=None)
    if best is None or len(asked & _words(best["statement"])) < MIN_OVERLAP:
        reply = {"answer": "I don't know.", "fact_ids": []}
    else:
        reply = {"answer": best["statement"], "fact_ids": [best["id"]]}
    return make_response(system + question, json.dumps(reply), [], "end_turn")
