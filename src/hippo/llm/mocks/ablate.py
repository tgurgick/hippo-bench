"""Mock ablation rewriter. Model ids: ``ablate:restate``, ``ablate:drop``,
``ablate:drop_then_restate``.

It removes every section whose header spells the ingredient id (``edge_cases`` matches
"Edge cases and failure modes").

* ``restate``: the removed section's bullets stay, as plain bullets where the section was.
* ``drop``: the bullets go with the section, so facts are lost (a gate should refuse it).
* ``drop_then_restate``: ``drop`` on the first attempt, ``restate`` on every retry.
"""

from __future__ import annotations

import re
from typing import Any

from hippo.ingredients.tagger import section_spans, split_lines
from hippo.llm.base import LLMResponse
from hippo.llm.mock import make_response

MODES = ("restate", "drop", "drop_then_restate")
_BULLET = re.compile(r"^\s*[-*]\s+(?:\[[^\]]*\]\s+)?(.+)$")


def respond(
    arg: str, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None
) -> LLMResponse:
    if arg not in MODES:
        raise ValueError(f"unknown mock ablate mode {arg!r}; use one of {MODES}")
    first = str(messages[0]["content"])
    ingredient = re.search(r'<ingredient id="([\w]+)">', first)
    spec = re.search(r"<spec>\n(.*)\n</spec>", first, re.S)
    if not ingredient or not spec:
        raise ValueError("mock ablate needs the <ingredient id=...> and <spec> blocks")
    retry = any(m["role"] == "assistant" for m in messages)
    restate = arg == "restate" or (arg == "drop_then_restate" and retry)
    text = spec.group(1) + "\n"
    header = re.compile(ingredient.group(1).replace("_", "[ -]?"), re.IGNORECASE)
    out, pos = [], 0
    for start, end in section_spans(split_lines(text), [header]):
        out.append(text[pos:start])
        if restate:
            kept = [m.group(1) for ln in text[start:end].splitlines() if (m := _BULLET.match(ln))]
            out.append("".join(f"- {k}\n" for k in kept) + "\n")
        pos = max(pos, end)
    out.append(text[pos:])
    return make_response(first, "".join(out), [], "end_turn")
