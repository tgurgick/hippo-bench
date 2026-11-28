"""Mock reply to the rename-map proposal: model id ``obfmap:<path to a YAML map>``.

Replies with that file's renames in the proposal's shape. The proposal has only
``project`` and ``domain_nouns``, so the file's other groups are folded into the nouns.
The file is not validated here: a bad map is how tests drive the rejection path.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

from hippo.llm.base import LLMResponse
from hippo.llm.mock import make_response


def respond(
    arg: str, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None
) -> LLMResponse:
    data = yaml.safe_load(Path(arg).read_text())
    nouns = {**data.get("packages", {}), **data.get("commands", {}), **data.get("domain_nouns", {})}
    reply = {"project": data.get("project", {}), "domain_nouns": nouns}
    return make_response(str(messages[-1]["content"]), json.dumps(reply), [], "end_turn")
