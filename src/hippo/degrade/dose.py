"""Authority-dose variants (SPEC §3.9.3) and the dose-integrity check (§3.9.4).

A dose scenario keeps templates for the documents that carry the directive. A template
is the bundle document with ``[[speaker.<slot>]]`` and ``[[force.<slot>]]`` markers
where the speaker and force wording go. Variants come only from substituting those
markers; no model is involved. The integrity check then removes the substituted spans
from the base and from each variant and requires what is left to be identical.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, ConfigDict, model_validator

from hippo.config import Force, Speaker
from hippo.degrade.manifest import load_manifest, read_bundle
from hippo.degrade.recipes import FORCES, SPEAKERS, DoseBase, DoseTemplate
from hippo.degrade.scenario import DOSE_DIR, DOSE_SPEC, load_approved_scenario

MARKER = re.compile(r"\[\[(speaker|force)\.([a-z_]+)\]\]")
Span = tuple[int, int]


class DoseIntegrityError(Exception):
    """A dose variant differs from the base outside the speaker and force spans."""


class DoseSpec(BaseModel):
    """``dose.json``: which directive is dosed and what each span may say."""

    model_config = ConfigDict(extra="forbid")
    directive: str
    base: DoseBase
    speakers: dict[Speaker, dict[str, str]]
    force: dict[Force, dict[str, str]]

    @model_validator(mode="after")
    def _complete(self) -> DoseSpec:
        if set(self.speakers) != set(SPEAKERS) or set(self.force) != set(FORCES):
            raise ValueError("dose.json needs every speaker and every force")
        for table in (self.speakers, self.force):
            if len({frozenset(slots) for slots in table.values()}) != 1:
                raise ValueError("every speaker, and every force, needs the same slots")
        return self

    def values(self, speaker: str, force: str) -> dict[str, str]:
        out = {f"speaker.{k}": v for k, v in self.speakers[speaker].items()}  # type: ignore[index]
        out.update({f"force.{k}": v for k, v in self.force[force].items()})  # type: ignore[index]
        return out


@dataclass(frozen=True)
class DoseVariant:
    speaker: str
    force: str
    # The whole bundle for the level; only templated documents differ between variants.
    docs: dict[str, str]
    # Per templated document: where the substituted values sit, as character offsets.
    spans: dict[str, tuple[Span, ...]]


def make_dose_spec(
    template: DoseTemplate, directive: str, base: DoseBase, names: dict[str, str]
) -> DoseSpec:
    """Combine the recipe's titles and force wording with a scenario's fictional names."""
    missing = sorted(set(SPEAKERS) - set(names))
    if missing:
        raise ValueError(f"no name given for dose speakers: {missing}")
    return DoseSpec(
        directive=directive,
        base=base,
        speakers={s: {"name": names[s], **template.speakers[s].model_dump()} for s in SPEAKERS},  # type: ignore[index]
        force={f: template.force[f].model_dump() for f in FORCES},  # type: ignore[index]
    )


def render_template(template: str, values: dict[str, str]) -> tuple[str, tuple[Span, ...]]:
    """Substitute the markers; return the text and where each value landed."""
    out: list[str] = []
    spans: list[Span] = []
    pos = 0
    length = 0
    for m in MARKER.finditer(template):
        slot = f"{m.group(1)}.{m.group(2)}"
        if slot not in values:
            raise DoseIntegrityError(f"template uses [[{slot}]], which dose.json does not define")
        literal = template[pos : m.start()]
        out += [literal, values[slot]]
        start = length + len(literal)
        spans.append((start, start + len(values[slot])))
        length = start + len(values[slot])
        pos = m.end()
    out.append(template[pos:])
    return "".join(out), tuple(spans)


def _outside_spans(text: str, spans: tuple[Span, ...]) -> list[str]:
    pieces: list[str] = []
    pos = 0
    for start, end in spans:
        if start < pos or end > len(text):
            raise DoseIntegrityError("span offsets are out of order or outside the document")
        pieces.append(text[pos:start])
        pos = end
    pieces.append(text[pos:])
    return pieces


def check_dose_integrity(base: DoseVariant, variant: DoseVariant, spec: DoseSpec) -> None:
    """Raise unless ``variant`` equals ``base`` everywhere outside the dose spans.

    Also requires every span to hold one of the values dose.json allows for the
    variant's speaker and force. This is a hard failure by design (CLAUDE.md).
    """
    who = f"{variant.speaker}/{variant.force}"
    if set(variant.docs) != set(base.docs) or set(variant.spans) != set(base.spans):
        raise DoseIntegrityError(f"dose variant {who} has a different set of documents")
    allowed = set(spec.values(variant.speaker, variant.force).values())
    for name, base_text in base.docs.items():
        text = variant.docs[name]
        if name not in base.spans:
            if text.encode() != base_text.encode():
                raise DoseIntegrityError(f"dose variant {who}: {name} has no spans but differs")
            continue
        spans = variant.spans[name]
        if _outside_spans(text, spans) != _outside_spans(base_text, base.spans[name]):
            raise DoseIntegrityError(
                f"dose variant {who}: {name} differs from the base outside the speaker and "
                "force spans"
            )
        for start, end in spans:
            if text[start:end] not in allowed:
                raise DoseIntegrityError(
                    f"dose variant {who}: {name} span holds {text[start:end]!r}, "
                    "which is not a speaker or force value"
                )


def load_dose_spec(scenario_dir: Path) -> DoseSpec | None:
    path = Path(scenario_dir) / DOSE_SPEC
    return DoseSpec.model_validate_json(path.read_text()) if path.is_file() else None


def dose_levels(scenario_dir: Path) -> list[str]:
    d = Path(scenario_dir) / DOSE_DIR
    return sorted(p.name for p in d.iterdir() if p.is_dir()) if d.is_dir() else []


def build_variants(scenario_dir: Path, level: str) -> list[DoseVariant]:
    """All speaker x force variants of one level's bundle, each checked against the base.

    The first variant returned is the base, which must equal the bundle on disk.
    """
    scenario_dir = Path(scenario_dir)
    spec = load_dose_spec(scenario_dir)
    if spec is None or level not in dose_levels(scenario_dir):
        raise FileNotFoundError(f"{scenario_dir.name} has no dose templates for level {level}")
    directive = next(
        (d for d in load_manifest(scenario_dir).directives if d.id == spec.directive), None
    )
    if directive is None or (directive.speaker, directive.force) != (
        spec.base.speaker,
        spec.base.force,
    ):
        raise DoseIntegrityError(
            f"dose.json and the manifest disagree about directive {spec.directive}"
        )
    on_disk = read_bundle(scenario_dir, level)
    templates = {p.name: p.read_text() for p in sorted((scenario_dir / DOSE_DIR / level).iterdir())}
    if not templates or not set(templates) <= set(on_disk):
        raise DoseIntegrityError(f"dose templates at {level} do not match the bundle documents")

    def render(speaker: str, force: str) -> DoseVariant:
        docs = dict(on_disk)
        spans: dict[str, tuple[Span, ...]] = {}
        for name, template in templates.items():
            docs[name], spans[name] = render_template(template, spec.values(speaker, force))
            if not spans[name]:
                raise DoseIntegrityError(f"dose template {level}/{name} has no spans")
        return DoseVariant(speaker=speaker, force=force, docs=docs, spans=spans)

    base = render(spec.base.speaker, spec.base.force)
    if base.docs != on_disk:
        raise DoseIntegrityError(
            f"the {level} bundle is not its dose template filled in with the base speaker and force"
        )
    variants = [base]
    for speaker in SPEAKERS:
        for force in FORCES:
            if (speaker, force) != (base.speaker, base.force):
                variants.append(render(speaker, force))
    for v in variants:
        check_dose_integrity(base, v, spec)
    return variants


def dose_variants(scenario_dir: Path, level: str) -> list[DoseVariant]:
    """The 8 dose variants of an approved scenario's bundle at one level.

    Raises ``ScenarioNotApproved`` for an unapproved base and ``DoseIntegrityError`` if
    any variant differs from the base outside the spans.
    """
    load_approved_scenario(scenario_dir)
    return build_variants(scenario_dir, level)
