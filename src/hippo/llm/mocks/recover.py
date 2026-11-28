"""Mock scenario judge: ``recover:ok`` or ``recover:blind``.

It answers the three judge calls in ``hippo.degrade.judge`` without understanding
anything, so it exercises the plumbing and says nothing about whether a bundle is good:

* read: every non-empty line of the bundle comes back as a "statement";
* match: ``ok`` says every requirement is covered, ``blind`` says none is;
* conflict: ``ok`` quotes the longest bundle line outside the instruction, ``blind``
  finds nothing.
"""

from __future__ import annotations

import json
import re
from typing import Any

from hippo.llm.base import LLMResponse
from hippo.llm.mock import make_response


def _lines(user: str) -> list[str]:
    body = re.search(r"<bundle>\n(.*)\n</bundle>", user, re.S)
    lines = (body.group(1) if body else "").splitlines()
    return [ln.strip() for ln in lines if ln.strip() and not ln.startswith(("<document", "</doc"))]


def respond(
    arg: str, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None
) -> LLMResponse:
    if arg not in ("ok", "blind"):
        raise ValueError(f"mock judge model must be 'recover:ok' or 'recover:blind', got {arg!r}")
    ok = arg == "ok"
    user = str(messages[-1]["content"])
    reply: dict[str, Any]
    if "<requirements>" in user:
        ids = re.findall(r'<requirement id="([^"]+)">', user)
        reply = {"covered": {i: ok for i in ids}}
    elif "<instruction>" in user:
        instruction = user.split("<instruction>")[1].split("</instruction>")[0].strip()
        candidates = [ln for ln in _lines(user) if instruction not in ln]
        quote = max(candidates, key=len, default="") if ok else ""
        reply = {"found": bool(quote), "quote": quote, "source": ""}
    else:
        reply = {"statements": [{"text": ln, "source": ""} for ln in _lines(user)]}
    return make_response(user, json.dumps(reply), [], "end_turn")
