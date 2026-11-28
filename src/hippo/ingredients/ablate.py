"""Ablation: ``<format>-no_<ingredient>`` variants of a rendered spec (SPEC §3.10).

One ingredient is removed and everything else stays. An ingredient is presentation, not
information, so facts that lived in the removed passage are restated plainly. The rewrite
model is given the rendered spec text and the ingredient's definition: never the fact
inventory, the goals or the tests. Each variant must then pass the fidelity gate (handed
in as a callable) and the tagger must confirm that the ingredient is gone and that no
other ingredient appeared or disappeared.

After a rejected rewrite the model is also given why, which includes the gate's
feedback. The pipeline's gate words that feedback with ``verify.build_feedback``: it
names the stated facts the rewrite dropped or contradicted by their statements (all of
them were in the parent spec), and it never names a goal-implied fact. For a leak the
rewriter gets at most a quote of its own draft.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Literal, Protocol

from hippo.ingredients.tagger import SpecTags, rule_spans, tag_spec
from hippo.ingredients.taxonomy import Ingredient, Taxonomy
from hippo.llm.base import BudgetExceeded, LLMClient, Usage
from hippo.store import Store, hash_text

STAGE = "ablate"
ABLATE_PROMPT = (Path(__file__).parent / "ablate.md").read_text().strip()
ABLATE_PROMPT_HASH = hash_text(ABLATE_PROMPT)


class GateVerdict(Protocol):
    """What the fidelity gate must return: a pass flag and feedback for the rewriter."""

    @property
    def passed(self) -> bool: ...
    @property
    def feedback(self) -> str: ...


@dataclass(frozen=True)
class GateResult:
    passed: bool
    feedback: str = ""


Gate = Callable[[str], GateVerdict]
Tagger = Callable[[str], SpecTags]


@dataclass
class AblatedSpec:
    format_id: str  # "<parent format>-no_<ingredient>"
    parent_format: str
    ingredient: str
    text: str
    attempts: int
    gate_passed: bool | None  # None: no gate was run (a draft, never a build input)
    tags_ok: bool
    problems: list[str]  # what was still wrong after the last attempt; empty on success
    tags: dict[str, float]  # for SpecRow.ingredients
    usage: Usage = field(default_factory=Usage)
    artifact_dir: str = ""  # set once the variant is in the store

    @property
    def fidelity_failed(self) -> bool:
        """Kept but flagged, like a rendered spec that never passed the gate (SPEC §3.5)."""
        return not (self.gate_passed is True and self.tags_ok)


def variant_id(parent_format: str, ingredient_id: str) -> str:
    return f"{parent_format}-no_{ingredient_id}"


def split_appendix(spec_text: str, interface: str) -> tuple[str, str]:
    """Split off a verbatim interface appendix, with its header, so no rewrite can touch it."""
    block = interface.strip()
    at = spec_text.rfind(block) if block else -1
    if at < 0 or spec_text[at + len(block) :].strip():
        return spec_text, ""
    head = spec_text[:at].rstrip("\n")
    last = head.rsplit("\n", 1)[-1]
    if last.startswith("#"):  # the appendix header belongs with the appendix
        at = len(head) - len(last)
    return spec_text[:at], spec_text[at:]


def _unwrap(reply: str) -> str:
    """Drop a code fence or ``<spec>`` tags a model may put around the whole document."""
    text = reply.strip()
    m = re.fullmatch(r"```[\w-]*\n(.*)\n```", text, re.S) or re.fullmatch(
        r"<spec>\n?(.*?)\n?</spec>", text, re.S
    )
    return (m.group(1) if m else text).strip() + "\n"


def tag_problems(
    before: SpecTags, after: SpecTags, ingredient: Ingredient, candidate: str
) -> list[str]:
    """Why the tagger rejects a variant: the ingredient remains, or another one changed."""
    problems: list[str] = []
    if after.ingredients[ingredient.id] > 0:
        found = [candidate[a:b].strip()[:120] for a, b in rule_spans(candidate, ingredient)[:2]]
        where = "".join(f"\n  still there: {q!r}" for q in found)
        problems.append(f"the ingredient '{ingredient.name}' is still present.{where}")
    was, now = before.present(), after.present()
    for other, present in was.items():
        if other != ingredient.id and present != now[other]:
            change = "removed" if present else "introduced"
            problems.append(
                f"the rewrite {change} a different ingredient ({other}); "
                "everything except the removed ingredient must stay as it was."
            )
    return problems


def ablate_spec(
    spec_text: str,
    parent_format: str,
    ingredient: Ingredient,
    llm: LLMClient,
    model: str,
    gate: Gate | None,
    tag: Tagger,
    *,
    budget_usd: float,
    max_retries: int = 3,
    interface: str = "",
) -> AblatedSpec:
    """Remove one ingredient from one rendered spec.

    ``gate`` is the fidelity gate for this task, closed over whatever it needs; its own
    spend is the caller's to count. With ``gate=None`` the variant is a draft: it comes
    back with ``gate_passed`` None and ``fidelity_failed`` true. ``tag`` tags a spec
    text. ``interface`` is the task's interface contract: when the spec ends with it,
    that appendix is held out of the rewrite and reattached unchanged.
    After ``max_retries`` failed retries the last
    attempt is returned with ``fidelity_failed`` true. Raises ``BudgetExceeded`` before a
    rewrite call once rewrite and tagging spend has reached ``budget_usd``.
    """
    usage = Usage()
    before = tag(spec_text)
    usage.add(before.usage)
    if before.ingredients[ingredient.id] <= 0:
        raise ValueError(f"{parent_format} has no '{ingredient.id}' ingredient to remove")
    body, appendix = split_appendix(spec_text, interface)
    messages: list[dict[str, str]] = [
        {
            "role": "user",
            "content": (
                f'<ingredient id="{ingredient.id}">\n{ingredient.name}\n{ingredient.definition}\n'
                f"</ingredient>\n\n<spec>\n{body.strip()}\n</spec>"
            ),
        }
    ]
    result: AblatedSpec | None = None
    for attempt in range(1, max_retries + 2):
        if usage.cost_usd >= budget_usd:
            raise BudgetExceeded(
                f"ablation budget ${budget_usd:.2f} reached at "
                f"{variant_id(parent_format, ingredient.id)}, attempt {attempt}"
            )
        resp = llm.complete(model=model, system=ABLATE_PROMPT, messages=messages)
        usage.add(resp.usage)
        candidate = _unwrap(resp.text) + (f"\n{appendix}" if appendix else "")
        after = tag(candidate)
        usage.add(after.usage)
        problems = tag_problems(before, after, ingredient, candidate)
        tags_ok = not problems
        # The gate is usually a paid judge; skip it for a candidate the tagger rejects.
        gate_passed: bool | None = None if gate is None else False
        if tags_ok and gate is not None:
            verdict = gate(candidate)
            gate_passed = bool(verdict.passed)
            if not gate_passed:
                problems.append(f"the fidelity check failed: {verdict.feedback}")
        result = AblatedSpec(
            format_id=variant_id(parent_format, ingredient.id),
            parent_format=parent_format,
            ingredient=ingredient.id,
            text=candidate,
            attempts=attempt,
            gate_passed=gate_passed,
            tags_ok=tags_ok,
            problems=problems,
            tags=after.ingredients,
            usage=usage,
        )
        if not problems:
            break
        messages += [
            {"role": "assistant", "content": resp.text},
            {
                "role": "user",
                "content": (
                    "That revision was rejected:\n- "
                    + "\n- ".join(problems)
                    + "\n\nRevise it again, starting from the original specification. "
                    "Reply with the full revised specification and nothing else."
                ),
            },
        ]
    assert result is not None  # max_retries >= 0, so the loop ran at least once
    return result


def ablate_format(
    store: Store,
    spec_text: str,
    parent_format: str,
    taxonomy: Taxonomy,
    llm: LLMClient,
    model: str,
    gate: Gate | None,
    gate_id: str,
    *,
    budget_usd: float,
    ingredients: list[str] | Literal["all"] = "all",
    tag: Tagger | None = None,
    max_retries: int = 3,
    interface: str = "",
) -> list[AblatedSpec]:
    """Every ``<format>-no_<ingredient>`` variant of one rendered spec.

    Ingredients the parent does not have are skipped (there is nothing to remove) and
    logged. Each variant is stored under ``ablate/<key>/`` as ``spec.md`` and
    ``ablation.json`` and reused on a re-run. ``gate_id`` names the gate's configuration
    (judge model, prompt hash, task) for the artifact key, since a callable cannot be
    hashed. ``tag`` defaults to the rules-only tagger.
    """
    tagger: Tagger = tag or (lambda text: tag_spec(text, taxonomy))
    wanted = [i.id for i in taxonomy.ingredients] if ingredients == "all" else ingredients
    parent = tagger(spec_text)
    spent = Usage()
    spent.add(parent.usage)
    out: list[AblatedSpec] = []
    for ingredient_id in wanted:
        ingredient = taxonomy.get(ingredient_id)
        fmt = variant_id(parent_format, ingredient_id)
        if parent.ingredients[ingredient_id] <= 0:
            store.log(STAGE, event="skipped", format=fmt, reason="ingredient absent in parent")
            continue
        key = store.key(
            STAGE,
            {"spec": hash_text(spec_text), "interface": hash_text(interface)},
            {
                "format": fmt,
                "model": model,
                "prompt": ABLATE_PROMPT_HASH,
                "taxonomy": taxonomy.content_hash(),
                "gate": gate_id,
                "max_retries": max_retries,
            },
        )
        if store.exists(STAGE, key):
            d = store.get(STAGE, key)
            record = json.loads((d / "ablation.json").read_text())
            # usage stays zero: the run that made this variant already paid for it.
            out.append(AblatedSpec(text=(d / "spec.md").read_text(), artifact_dir=str(d), **record))
            continue
        variant = ablate_spec(
            spec_text,
            parent_format,
            ingredient,
            llm,
            model,
            gate,
            tagger,
            budget_usd=budget_usd - spent.cost_usd,
            max_retries=max_retries,
            interface=interface,
        )
        spent.add(variant.usage)
        skip = ("text", "usage", "artifact_dir")  # spec.md holds the text; spend is not replayed
        record = {k: v for k, v in asdict(variant).items() if k not in skip}
        d = store.put(
            STAGE,
            key,
            {"spec.md": variant.text, "ablation.json": json.dumps(record, indent=2)},
            meta={"format": fmt, "fidelity_failed": variant.fidelity_failed},
        )
        variant.artifact_dir = str(d)
        store.log(
            STAGE,
            event="ablated",
            format=fmt,
            attempts=variant.attempts,
            fidelity_failed=variant.fidelity_failed,
            cost_usd=variant.usage.cost_usd,
        )
        out.append(variant)
    return out
