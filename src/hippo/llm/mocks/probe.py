"""Mock replies to the contamination probe.

Model ids: ``probe:miss`` knows nothing. ``probe:hit:<task dir>`` names the project and
reproduces the snippet; ``probe:name:<task dir>`` and ``probe:snippet:<task dir>`` do
only one of the two. ``<task dir>`` is the original (unobfuscated) task, read fresh on
every call, so the mock holds no state.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from hippo.llm.base import LLMResponse
from hippo.llm.mock import make_response
from hippo.obfuscate.mapping import load_map
from hippo.obfuscate.snippet import choose_snippet

MODES = ("miss", "hit", "name", "snippet")


def respond(
    arg: str, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None
) -> LLMResponse:
    mode, _, root = arg.partition(":")
    if mode not in MODES or (mode != "miss" and not root):
        raise ValueError(
            "mock probe model must be 'probe:miss' or 'probe:<hit|name|snippet>:<dir>', "
            f"got {arg!r}"
        )
    prompt = str(messages[-1]["content"])
    question = "snippet" if "<snippet_start>" in prompt else "name"
    if mode not in ("hit", question):
        return make_response(prompt, "UNKNOWN", [], "end_turn")
    if question == "snippet":
        return make_response(
            prompt, choose_snippet(Path(root) / "reference").target, [], "end_turn"
        )
    omap = load_map(Path(root))
    if omap is None or not omap.project:
        raise ValueError(f"{root} has no obfuscation_map.yaml with a 'project' entry to name")
    return make_response(prompt, f"This is {sorted(omap.project)[0].capitalize()}.", [], "end_turn")
