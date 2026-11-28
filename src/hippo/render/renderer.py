"""Turn spec inputs into a spec document in one format.

The renderer takes a ``SpecInputs`` and nothing else from the task. It has no path to
the reference, the tests or the goal-implied facts. On a re-render it also gets its own
previous draft and the fidelity judge's feedback, which is built so that it cannot carry
a withheld fact (see ``hippo.verify.gate.build_feedback``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import jinja2

from hippo.llm.base import LLMClient, Usage
from hippo.render.plugin import FormatPlugin, load_format
from hippo.render.stats import spec_stats
from hippo.store import hash_text
from hippo.tasks import SpecInputs

__all__ = ["RenderedSpec", "load_format", "render_prompt", "render_spec", "skeleton"]

_HERE = Path(__file__).parent
RENDER_SYSTEM = (_HERE / "system.md").read_text().strip()
IN_FORMAT_PROMPT = (_HERE / "in_format.md").read_text().strip()
RERENDER_PROMPT = (_HERE / "rerender.md").read_text().strip()
# Every prompt the renderer owns; part of the spec's artifact key.
RENDER_PROMPT_HASH = hash_text("\n".join([RENDER_SYSTEM, IN_FORMAT_PROMPT, RERENDER_PROMPT]))
RENDER_MAX_TOKENS = 16000
INTERFACE_POLICIES = ("verbatim_appendix", "in_format", "omitted")
APPENDIX_HEADING = "## Appendix: interface contract"


@dataclass(frozen=True)
class RenderedSpec:
    text: str
    tokens: int
    words: int
    sections: int
    usage: Usage


def _cell(value: str) -> str:
    """Make a value safe inside a markdown table cell."""
    return value.replace("|", "\\|").replace("\n", " ")


def _demote(markdown: str) -> str:
    """Push headings one level down, so embedded text nests under a ``###`` heading."""
    out, fenced = [], False
    for line in markdown.splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
        out.append("#" + line if not fenced and re.match(r"#{1,5} \S", line) else line)
    return "\n".join(out)


def skeleton(
    inputs: SpecInputs, plugin: FormatPlugin, interface_policy: str = "verbatim_appendix"
) -> str:
    """The format's template filled with every goal and fact.

    Under ``in_format`` the template also gets the interface text and places it in a
    section of its own; under the other policies ``interface`` is ``None``.
    """
    env = jinja2.Environment(undefined=jinja2.StrictUndefined, trim_blocks=True, lstrip_blocks=True)
    env.filters["cell"] = _cell
    env.filters["demote"] = _demote
    by_priority = {
        p: [f for f in inputs.facts if f.priority == p] for p in ("must", "should", "could")
    }
    return env.from_string(plugin.template).render(
        goals=inputs.goals,
        facts=inputs.facts,
        by_priority=by_priority,
        interface=inputs.interface.strip() if interface_policy == "in_format" else None,
    )


def _appendix(inputs: SpecInputs) -> str:
    return f"\n\n{APPENDIX_HEADING}\n\n{inputs.interface.strip()}\n"


def render_prompt(
    body: str,
    plugin: FormatPlugin,
    interface_policy: str,
    previous: str | None = None,
    feedback: str | None = None,
) -> str:
    """The one user message the renderer model gets."""
    parts = [plugin.render_prompt.strip()]
    if interface_policy == "in_format":
        parts.append(IN_FORMAT_PROMPT)
    parts.append(f"<skeleton>\n{body}\n</skeleton>")
    if feedback:
        parts.append(RERENDER_PROMPT)
        if previous:
            parts.append(f"<previous_draft>\n{previous.strip()}\n</previous_draft>")
        parts.append(f"<feedback>\n{feedback.strip()}\n</feedback>")
    return "\n\n".join(parts)


def render_spec(
    inputs: SpecInputs,
    plugin: FormatPlugin,
    llm: LLMClient,
    model: str,
    interface_policy: str = "verbatim_appendix",
    *,
    previous: str | None = None,
    feedback: str | None = None,
) -> RenderedSpec:
    """Render one spec. ``previous`` and ``feedback`` turn the call into a re-render."""
    if interface_policy not in INTERFACE_POLICIES:
        raise ValueError(
            f"unknown interface_policy {interface_policy!r}; use one of {INTERFACE_POLICIES}"
        )
    body = skeleton(inputs, plugin, interface_policy)
    usage = Usage()
    if plugin.uses_llm:
        if previous and interface_policy == "verbatim_appendix":
            # The appendix is added below, never by the model.
            previous = previous.removesuffix(_appendix(inputs))
        prompt = render_prompt(body, plugin, interface_policy, previous, feedback)
        resp = llm.complete(
            model=model,
            system=RENDER_SYSTEM,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=RENDER_MAX_TOKENS,
        )
        body, usage = resp.text, resp.usage
    body = body.rstrip() + "\n"
    if interface_policy == "verbatim_appendix":
        body = body.rstrip() + _appendix(inputs)
    stats = spec_stats(body)
    return RenderedSpec(
        text=body, tokens=stats.tokens, words=stats.words, sections=stats.sections, usage=usage
    )
