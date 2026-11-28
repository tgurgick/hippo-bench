"""Turn spec inputs into a spec document in one format.

The renderer takes a ``SpecInputs`` and nothing else from the task. It has no path to
the reference, the tests or the goal-implied facts.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import jinja2
import yaml

from hippo.llm.base import LLMClient, Usage
from hippo.store import digest
from hippo.tasks import SpecInputs

RENDER_SYSTEM = "You write product specifications. Reply with the specification only."


@dataclass(frozen=True)
class FormatPlugin:
    name: str
    description: str
    uses_llm: bool
    template: str
    render_prompt: str

    def content_hash(self) -> str:
        return digest([self.name, self.uses_llm, self.template, self.render_prompt])


@dataclass(frozen=True)
class RenderedSpec:
    text: str
    tokens: int
    words: int
    sections: int
    usage: Usage


def load_format(formats_dir: Path, name: str) -> FormatPlugin:
    d = Path(formats_dir) / name
    meta = yaml.safe_load((d / "format.yaml").read_text())
    return FormatPlugin(
        name=meta["name"],
        description=meta.get("description", ""),
        uses_llm=bool(meta.get("uses_llm", True)),
        template=(d / "template.md.j2").read_text(),
        render_prompt=(d / "render_prompt.md").read_text(),
    )


def skeleton(inputs: SpecInputs, plugin: FormatPlugin) -> str:
    env = jinja2.Environment(undefined=jinja2.StrictUndefined, trim_blocks=True, lstrip_blocks=True)
    by_priority = {
        p: [f for f in inputs.facts if f.priority == p] for p in ("must", "should", "could")
    }
    return env.from_string(plugin.template).render(
        goals=inputs.goals, facts=inputs.facts, by_priority=by_priority
    )


def render_spec(
    inputs: SpecInputs,
    plugin: FormatPlugin,
    llm: LLMClient,
    model: str,
    interface_policy: str = "verbatim_appendix",
) -> RenderedSpec:
    body = skeleton(inputs, plugin)
    usage = Usage()
    if plugin.uses_llm:
        prompt = f"{plugin.render_prompt.strip()}\n\n<skeleton>\n{body}\n</skeleton>"
        resp = llm.complete(
            model=model, system=RENDER_SYSTEM, messages=[{"role": "user", "content": prompt}]
        )
        body, usage = resp.text, resp.usage
    if interface_policy == "verbatim_appendix":
        body = f"{body.rstrip()}\n\n## Appendix: interface contract\n\n{inputs.interface.strip()}\n"
    elif interface_policy != "omitted":
        raise NotImplementedError(f"interface_policy {interface_policy!r} arrives in M3")
    return RenderedSpec(
        text=body,
        tokens=len(body) // 4,  # rough; exact token counts come with M3's length stats
        words=len(body.split()),
        sections=len(re.findall(r"^#{1,6} ", body, re.M)),
        usage=usage,
    )
