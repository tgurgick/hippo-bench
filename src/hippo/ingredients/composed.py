"""The ``composed`` format: assemble a spec from ingredient toggles (SPEC §3.10).

Each ingredient is a section template in ``formats/composed/sections/``. A toggle changes
how the spec is presented, never which facts it states: every fact in the inputs appears
in every configuration, and the goals are always conveyed (as one line when the ``goal``
ingredient is off, the same control line ``raw_facts`` uses). It takes ``SpecInputs``, so
goal-implied facts cannot reach it.
"""

from __future__ import annotations

import re
from pathlib import Path

import jinja2

from hippo.ingredients.taxonomy import INGREDIENT_IDS
from hippo.store import hash_dir
from hippo.tasks import SpecInputs

FORMAT_NAME = "composed"
# With the edge_cases ingredient on, facts of these categories move to their own section.
EDGE_CATEGORIES = ("edge_case", "error_handling")
PRIORITIES = ("must", "should", "could")


def composed_hash(formats_dir: Path) -> str:
    """Hash of the plugin's templates, for artifact keys."""
    return hash_dir(Path(formats_dir) / FORMAT_NAME)


def render_composed(
    inputs: SpecInputs,
    toggles: dict[str, bool],
    formats_dir: Path = Path("formats"),
    interface_policy: str = "verbatim_appendix",
) -> str:
    """The spec text for one configuration. ``toggles`` must name every ingredient."""
    if set(toggles) != set(INGREDIENT_IDS):
        missing, extra = set(INGREDIENT_IDS) - set(toggles), set(toggles) - set(INGREDIENT_IDS)
        raise ValueError(
            f"toggles must name each ingredient once; missing {sorted(missing)}, "
            f"unknown {sorted(extra)}"
        )
    if interface_policy not in ("verbatim_appendix", "omitted"):
        raise ValueError(
            f"composed supports interface_policy verbatim_appendix or omitted, "
            f"not {interface_policy!r}"
        )
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(str(Path(formats_dir) / FORMAT_NAME)),
        undefined=jinja2.StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    split = bool(toggles["edge_cases"])
    edge = [f for f in inputs.facts if split and f.category in EDGE_CATEGORIES]
    main = [f for f in inputs.facts if f not in edge]
    body = env.get_template("template.md.j2").render(
        on=toggles,
        goals=inputs.goals,
        facts=inputs.facts,
        main_facts=main,
        edge_facts=edge,
        main_by_priority={p: [f for f in main if f.priority == p] for p in PRIORITIES},
    )
    # Section templates differ in how they end; settle on one blank line around headers.
    body = re.sub(r"([^\n])\n(#{1,6} )", r"\1\n\n\2", body)
    body = re.sub(r"\n{3,}", "\n\n", body).strip() + "\n"
    if interface_policy == "verbatim_appendix":
        body = f"{body}\n## Appendix: interface contract\n\n{inputs.interface.strip()}\n"
    return body
