"""Mock writer: ``writer:<arg>``. Deterministic and free.

The reply is a spec built only from the request: one bullet per bundle document, then
the format block. ``arg`` is appended as a line when it is not empty, so a test can
plant judge markers in the "written" spec.
"""

from __future__ import annotations

import re
from typing import Any

from hippo.llm.base import LLMResponse
from hippo.llm.mock import make_response


def respond(
    arg: str, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None
) -> LLMResponse:
    request = str(messages[-1]["content"])
    names = re.findall(r'<document name="([^"]+)">', request)
    fmt = re.search(r"<format>\n(.*?)\n</format>", request, re.S)
    lines = ["# Spec", "", "## Sources", *[f"- {n}" for n in names], "", "## Format"]
    lines.append(fmt.group(1) if fmt else "")
    if arg:
        lines += ["", arg]
    return make_response(request, "\n".join(lines), [], "end_turn")
