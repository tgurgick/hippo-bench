"""Mock CR drafter (``crdraft:<change request dir>``): replays a hand-written CR as a draft."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from hippo.changes.model import load_change_request
from hippo.llm.base import LLMResponse
from hippo.llm.mock import make_response


def respond(
    arg: str, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None
) -> LLMResponse:
    cr = load_change_request(Path(arg))
    reply = {
        "text": cr.text,
        "facts": [f.model_dump() for f in cr.facts],
        "removed_test_ids": cr.meta.removed_test_ids,
        "tests": {p.name: p.read_text() for p in sorted(cr.tests_dir.glob("*.py"))},
    }
    return make_response(str(messages[-1]["content"]), json.dumps(reply), [], "end_turn")
