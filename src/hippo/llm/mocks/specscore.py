"""Mock spec-score judge: ``specscore:<default directive label>``. Deterministic and free.

It labels by markers planted in the spec text, so a test can hand-write a spec with a
known score:

* ``[[<id>:<verdict>]]`` sets the verdict for a goal, fact, directive or out-of-scope id.
* ``[[rank:F-3,F-1]]`` is the spec's priority order.
* ``[[req:<fact|materials|none>:<linked|unlinked>]]`` is one stated requirement.

With no marker: goals are ``missing``, facts and asks ``absent``, the spec does not rank,
and a directive gets the label in the model id (``dropped_silently`` when empty).
"""

from __future__ import annotations

import json
import re
from typing import Any

from hippo.llm.base import LLMResponse
from hippo.llm.mock import make_response


def _ids(block: str) -> list[str]:
    return re.findall(r"^- ([^:\s]+):", block, re.M)


def _reply(arg: str, spec: str, ask: str) -> dict[str, Any]:
    marks = dict(re.findall(r"\[\[([^:\]\s]+):([a-z_]+)\]\]", spec))
    if m := re.search(r'<directive id="([^"]+)">', ask):
        return {"label": marks.get(m.group(1), arg or "dropped_silently"), "reason": "mock"}
    if "<materials>" in ask:
        reqs = re.findall(r"\[\[req:(fact|materials|none):(linked|unlinked)\]\]", spec)
        return {
            "requirements": [
                {"text": f"requirement {n}", "source": source, "linked": linked == "linked"}
                for n, (source, linked) in enumerate(reqs, 1)
            ]
        }
    if "<requirements>" in ask:
        m = re.search(r"\[\[rank:([^\]]*)\]\]", spec)
        order = [i.strip() for i in m.group(1).split(",") if i.strip()] if m else []
        return {"ranks": m is not None, "order": order}
    default = "missing" if "<goals>" in ask else "absent"
    return {"verdicts": {i: marks.get(i, default) for i in _ids(ask)}}


def respond(
    arg: str, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None
) -> LLMResponse:
    request = str(messages[-1]["content"])
    # Everything after the spec is the question; the spec may itself contain tag-like text.
    spec, _, ask = request.rpartition("</spec>")
    return make_response(request, json.dumps(_reply(arg, spec, ask)), [], "end_turn")
