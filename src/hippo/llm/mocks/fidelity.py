"""Mock mode ``fidelity:<arg>``: drive the fidelity gate without a model.

As a judge (the request holds ``<spec>`` and ``<facts>``):

* ``fidelity:literal``: a fact is ``present`` when its statement appears in the spec
  word for word (whitespace aside) and ``absent`` otherwise. With the echo renderer
  every stated fact is present and no withheld fact is, so the gate passes.
* ``fidelity:<verdict>=<id>[,<id>...][;...]``: literal, except the named facts get the
  given verdict, quoted from the spec's first line. Verdicts: ``present``, ``partial``,
  ``absent``, ``contradicted``, and ``leak`` (the same as ``present``; name a
  goal-implied fact). Example: ``fidelity:leak=F-012`` fails every attempt on a leak.

As a renderer (the request holds ``<skeleton>``):

* ``fidelity:draft``: the first render is only the skeleton's first line; a re-render
  (one that carries feedback) is the whole skeleton. With the literal judge this is
  fail-then-pass.
* ``fidelity:stub``: always the first line only, so the gate never passes.
"""

from __future__ import annotations

import json
import re
from typing import Any

from hippo.llm.base import LLMResponse
from hippo.llm.mock import make_response

RENDER_ARGS = ("draft", "stub")
FORCED = {
    "present": "present",
    "leak": "present",
    "partial": "partially_present",
    "absent": "absent",
    "contradicted": "contradicted",
}


def _squash(text: str) -> str:
    return " ".join(text.split())


def _forced_verdicts(arg: str) -> dict[str, str]:
    forced: dict[str, str] = {}
    if arg == "literal":
        return forced
    for part in arg.split(";"):
        name, sep, ids = part.partition("=")
        if not sep or name not in FORCED or not ids:
            raise ValueError(
                f"mock model 'fidelity:{arg}' is not understood; use 'literal', 'draft', "
                f"'stub' or '<verdict>=<fact id>,...' with a verdict from {sorted(FORCED)}"
            )
        forced.update(dict.fromkeys(ids.split(","), FORCED[name]))
    return forced


def _render(arg: str, text: str) -> str:
    m = re.search(r"<skeleton>\n?(.*?)\n?</skeleton>", text, re.S)
    if not m:
        raise ValueError(f"mock model 'fidelity:{arg}' renders, but the request has no skeleton")
    full = m.group(1)
    if arg == "draft" and "<feedback>" in text:
        return full
    return full.strip().splitlines()[0]


def _judge(arg: str, text: str) -> str:
    forced = _forced_verdicts(arg)
    m = re.search(r"<spec>\n(.*)\n</spec>\s*<facts>", text, re.S)
    if not m:
        raise ValueError(f"mock model 'fidelity:{arg}' judges, but the request has no spec")
    spec = m.group(1)
    flat = _squash(spec)
    first_line = spec.strip().splitlines()[0] if spec.strip() else ""
    verdicts = []
    for fact_id, statement in re.findall(r'<fact id="([^"]+)">\n(.*?)\n</fact>', text, re.S):
        if fact_id in forced:
            verdict = forced[fact_id]
            quote = "" if verdict == "absent" else first_line
        elif _squash(statement) in flat:
            verdict, quote = "present", statement
        else:
            verdict, quote = "absent", ""
        verdicts.append({"id": fact_id, "verdict": verdict, "quote": quote, "reason": "mock"})
    return json.dumps({"verdicts": verdicts})


def respond(
    arg: str, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None
) -> LLMResponse:
    content = messages[-1]["content"]
    text = content if isinstance(content, str) else str(content)
    reply = _render(arg, text) if arg in RENDER_ARGS else _judge(arg, text)
    return make_response(text, reply, [], "end_turn")
