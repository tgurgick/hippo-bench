"""Mock drift judge. Model id ``drift:<findings>``.

``none`` reports nothing extra. Otherwise the argument is a ``;``-separated list of
``kind=name`` findings, for example ``drift:endpoint=get /health;flag=export --dry-run``.
``garbage`` replies with text that is not JSON.
"""

from __future__ import annotations

import json
from typing import Any

from hippo.llm.base import LLMResponse
from hippo.llm.mock import make_response


def respond(
    arg: str, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None
) -> LLMResponse:
    prompt = str(messages[-1]["content"])
    if arg == "garbage":
        return make_response(prompt, "Nothing to report.", [], "end_turn")
    extra = []
    for finding in [] if arg == "none" else arg.split(";"):
        kind, sep, name = finding.partition("=")
        if not sep:
            raise ValueError(f"mock drift finding must look like 'kind=name', got {finding!r}")
        extra.append({"kind": kind, "name": name, "evidence": "mock evidence"})
    return make_response(prompt, json.dumps({"extra": extra}), [], "end_turn")
