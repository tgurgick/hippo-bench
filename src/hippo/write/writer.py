"""Write a spec from one level of a scenario bundle (SPEC §3.9.5).

The writer is single-shot and has no tools. Every function here takes the bundle
documents (as ``read_bundle`` returns them) and a format directory, and nothing else
from the scenario: there is no parameter through which a manifest, the facts, the goals
or the tests could arrive. The system prompt is the fixed neutral ``system.md``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hippo.config import ModelRef
from hippo.degrade.manifest import concat_bundle
from hippo.llm.base import LLMClient, get_client, price_for
from hippo.store import Store, digest, hash_text

STAGE = "written_specs"
NO_SPEC = "no_spec"
SYSTEM = (Path(__file__).parent / "system.md").read_text().strip()
SYSTEM_HASH = hash_text(SYSTEM)
MAX_TOKENS = 8000


@dataclass(frozen=True)
class FormatGuidance:
    """What the writer is told about the format: its outline and its guidance."""

    name: str
    outline: str
    guidance: str

    def content_hash(self) -> str:
        return digest([self.name, self.outline, self.guidance])


@dataclass(frozen=True)
class WrittenSpec:
    """One stored spec: a writer's sample, or the ``no_spec`` concatenation."""

    key: str
    path: Path  # holds spec.md and stats.json
    format: str
    writer: str | None  # "<provider>/<model>"; None for no_spec
    sample: int
    stats: dict[str, int]

    def text(self) -> str:
        return (self.path / "spec.md").read_text()


@dataclass(frozen=True)
class WriteResult:
    specs: list[WrittenSpec]
    cost_usd: float
    stopped: bool  # the budget ran out before every sample was written


def load_guidance(format_dir: Path) -> FormatGuidance:
    d = Path(format_dir)
    outline = d / "outline.md"
    if not outline.is_file():
        raise FileNotFoundError(f"{d} has no outline.md; the writer needs the format's outline")
    prompt = d / "render_prompt.md"
    return FormatGuidance(
        name=d.name,
        outline=outline.read_text().strip(),
        guidance=prompt.read_text().strip() if prompt.is_file() else "",
    )


def writer_request(bundle: dict[str, str], guidance: FormatGuidance) -> str:
    """The whole user message: the bundle documents, then the format."""
    docs = "\n\n".join(
        f'<document name="{name}">\n{text.strip()}\n</document>' for name, text in bundle.items()
    )
    fmt = "\n\n".join(part for part in (guidance.outline, guidance.guidance) if part)
    return f"<materials>\n{docs}\n</materials>\n\n<format>\n{fmt}\n</format>"


def length_stats(text: str) -> dict[str, int]:
    return {
        "tokens": len(text) // 4,  # rough, the same estimate the renderer uses
        "words": len(text.split()),
        "sections": len(re.findall(r"^#{1,6} ", text, re.M)),
    }


def _ref(key: str, store: Store, fmt: str, writer: str | None, sample: int) -> WrittenSpec:
    path = store.get(STAGE, key)
    stats = json.loads((path / "stats.json").read_text())
    return WrittenSpec(key, path, fmt, writer, sample, stats)


def _put(store: Store, key: str, text: str, meta: dict[str, Any]) -> None:
    stats = length_stats(text)
    store.put(STAGE, key, {"spec.md": text, "stats.json": json.dumps(stats, indent=2)}, meta=meta)
    store.log("write", key=key, **meta, **stats)


def spec_key(
    store: Store, bundle: dict[str, str], guidance: FormatGuidance, writer: ModelRef, sample: int
) -> str:
    return store.key(
        STAGE,
        {"bundle": digest(bundle), "format": guidance.content_hash(), "system": SYSTEM_HASH},
        {"writer": writer.model_dump(), "sample": sample, "max_tokens": MAX_TOKENS},
    )


def write_specs(
    bundle: dict[str, str],
    format_dir: Path,
    writers: list[ModelRef],
    samples: int,
    store: Store,
    budget_usd: float,
    *,
    label: str = "",
    llm_factory: Callable[[str], LLMClient] = get_client,
) -> WriteResult:
    """Write ``samples`` specs per writer model for one bundle in one format.

    ``label`` (for example ``"<scenario>/<level>"``) only names the artifact in its meta
    and the log. Finished samples are reused; the loop stops once ``budget_usd`` is spent.
    """
    guidance = load_guidance(format_dir)
    request = writer_request(bundle, guidance)
    specs: list[WrittenSpec] = []
    spent = 0.0
    for writer in writers:
        name = f"{writer.provider}/{writer.model}"
        for sample in range(samples):
            key = spec_key(store, bundle, guidance, writer, sample)
            if not store.exists(STAGE, key):
                if spent >= budget_usd:
                    store.log("write", event="budget_hit", label=label, spent=spent)
                    return WriteResult(specs, spent, stopped=True)
                resp = llm_factory(writer.provider).complete(
                    model=writer.model,
                    system=SYSTEM,
                    messages=[{"role": "user", "content": request}],
                    max_tokens=MAX_TOKENS,
                )
                spent += resp.usage.cost_usd
                meta = {"label": label, "format": guidance.name, "writer": name, "sample": sample}
                _put(store, key, resp.text.strip() + "\n", meta)
            specs.append(_ref(key, store, guidance.name, name, sample))
    return WriteResult(specs, spent, stopped=False)


def no_spec(bundle: dict[str, str], store: Store, *, label: str = "") -> WrittenSpec:
    """The ``no_spec`` baseline (SPEC §3.9.6): the bundle, concatenated unchanged. Free."""
    key = store.key(STAGE, {"bundle": digest(bundle)}, {"format": NO_SPEC})
    if not store.exists(STAGE, key):
        meta = {"label": label, "format": NO_SPEC, "writer": None, "sample": 0}
        _put(store, key, concat_bundle(bundle), meta)
    return _ref(key, store, NO_SPEC, None, 0)


def estimate_write_usd(
    bundle: dict[str, str], format_dir: Path, writers: list[ModelRef], samples: int
) -> float:
    """Worst case: every sample is new and uses its whole output allowance."""
    prompt_tokens = (len(writer_request(bundle, load_guidance(format_dir))) + len(SYSTEM)) // 4
    total = 0.0
    for writer in writers:
        p_in, p_out = price_for(writer.provider, writer.model)
        total += samples * (prompt_tokens * p_in + MAX_TOKENS * p_out) / 1_000_000
    return total
