"""Mock tagging judge. Model ids: ``tagger:absent``, ``tagger:first_prose``, ``tagger:unquoted``.

* ``absent``: the ingredient is not there.
* ``first_prose``: present, quoting the spec's first line that is neither a header nor a
  list item.
* ``unquoted``: claims presence with a quote that is not in the spec (the tagger must
  then report absent).
"""

from __future__ import annotations

import json
import re
from typing import Any

from hippo.llm.base import LLMResponse
from hippo.llm.mock import make_response


def respond(
    arg: str, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None
) -> LLMResponse:
    prompt = str(messages[-1]["content"])
    if arg == "absent":
        reply: dict[str, Any] = {"present": False, "quotes": []}
    elif arg == "unquoted":
        reply = {"present": True, "quotes": ["a passage the specification does not contain"]}
    elif arg == "first_prose":
        m = re.search(r"<spec>\n(.*)\n</spec>", prompt, re.S)
        lines = (m.group(1) if m else "").splitlines()
        prose = [ln for ln in lines if ln.strip() and not re.match(r"\s*([#|>*-]|```)", ln)]
        reply = {"present": bool(prose), "quotes": prose[:1]}
    else:
        raise ValueError(f"unknown mock tagger mode {arg!r}; use absent, first_prose or unquoted")
    return make_response(prompt, json.dumps(reply), [], "end_turn")
