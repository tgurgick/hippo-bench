"""Mock rubric judge. Model id ``rubric:<mode>``.

``met``, ``partially_met`` or ``not_met`` gives that verdict to every requirement in
the request; ``mixed`` cycles through the three in request order; ``skip_last`` leaves
the last requirement out; ``garbage`` replies with text that is not JSON.
"""

from __future__ import annotations

import json
import re
from typing import Any

from hippo.llm.base import LLMResponse
from hippo.llm.mock import make_response

CYCLE = ("met", "partially_met", "not_met")


def respond(
    arg: str, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None
) -> LLMResponse:
    prompt = str(messages[-1]["content"])
    if arg == "garbage":
        return make_response(prompt, "I could not decide.", [], "end_turn")
    ids = re.findall(r'<requirement id="([^"]+)"', prompt)
    if arg == "skip_last":
        ids, arg = ids[:-1], "met"
    if arg != "mixed" and arg not in CYCLE:
        raise ValueError(f"unknown mock rubric mode {arg!r}")
    verdicts = [
        {
            "id": fact_id,
            "verdict": CYCLE[i % 3] if arg == "mixed" else arg,
            "evidence": "mock evidence",
        }
        for i, fact_id in enumerate(ids)
    ]
    # The empty "extra" list lets one mock judge model also answer the drift judge,
    # since an experiment config names a single judge.
    reply = {"verdicts": verdicts, "extra": []}
    return make_response(prompt, json.dumps(reply), [], "end_turn")
