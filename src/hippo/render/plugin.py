"""Format plugins: ``formats/<name>/`` holds one spec style (SPEC §3.4).

``format.yaml`` is the metadata, ``template.md.j2`` the skeleton that carries every
goal and fact, ``render_prompt.md`` the renderer's instructions and ``outline.md`` the
section outline with no task content, which the write stage hands to a writer.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError

from hippo.store import digest

META_FILE = "format.yaml"
PLUGIN_FILES = ("template.md.j2", "render_prompt.md", "outline.md")


class FormatMeta(BaseModel):
    """``format.yaml`` (SPEC §3.4).

    ``includes_interface``, ``includes_examples`` and ``target_length`` are descriptive
    metadata that SPEC §3.4 lists for a format: they say what its template does, and
    they are part of the plugin's content hash. No stage branches on them; where the
    interface goes is decided by the experiment's ``interface_policy``.
    """

    model_config = ConfigDict(extra="forbid")
    name: str
    description: str
    uses_llm: bool = True
    # The format has a natural home for the interface contract.
    includes_interface: bool = False
    includes_examples: bool = False
    target_length: Literal["short", "medium", "long"] = "medium"
    # A control meant for the write stage; left out of the default format listing.
    writer_only: bool = False


@dataclass(frozen=True)
class FormatPlugin:
    name: str
    description: str
    uses_llm: bool
    template: str
    render_prompt: str
    outline: str = ""
    includes_interface: bool = False
    includes_examples: bool = False
    target_length: str = "medium"
    writer_only: bool = False

    def content_hash(self) -> str:
        return digest(
            [
                self.name,
                self.uses_llm,
                self.template,
                self.render_prompt,
                self.outline,
                self.includes_interface,
                self.includes_examples,
                self.target_length,
                self.writer_only,
            ]
        )


def list_formats(formats_dir: Path, include_writer_only: bool = False) -> list[str]:
    """Names of the plugins directly under ``formats_dir``, sorted."""
    names = []
    for meta in sorted(Path(formats_dir).glob(f"*/{META_FILE}")):
        name = meta.parent.name
        if include_writer_only or not load_format(formats_dir, name).writer_only:
            names.append(name)
    return names


def load_format(formats_dir: Path, name: str) -> FormatPlugin:
    root = Path(formats_dir).resolve()
    d = (root / name).resolve()
    if not d.is_relative_to(root):
        raise ValueError(f"format {name!r} resolves outside {root}")
    if not (d / META_FILE).is_file():
        known = ", ".join(p.parent.name for p in sorted(root.glob(f"*/{META_FILE}")))
        raise FileNotFoundError(f"no format {name!r} in {root}; available: {known or 'none'}")
    try:
        meta = FormatMeta.model_validate(yaml.safe_load((d / META_FILE).read_text()))
    except ValidationError as e:
        raise ValueError(f"{d / META_FILE} is not a valid format.yaml:\n{e}") from e
    missing = [f for f in PLUGIN_FILES if not (d / f).is_file()]
    if missing:
        raise FileNotFoundError(f"format {name!r} is missing {', '.join(missing)} in {d}")
    return FormatPlugin(
        name=meta.name,
        description=meta.description,
        uses_llm=meta.uses_llm,
        template=(d / "template.md.j2").read_text(),
        render_prompt=(d / "render_prompt.md").read_text(),
        outline=(d / "outline.md").read_text(),
        includes_interface=meta.includes_interface,
        includes_examples=meta.includes_examples,
        target_length=meta.target_length,
        writer_only=meta.writer_only,
    )
