"""``hippo ingredients tag|ablate|design`` (SPEC §3.10)."""

from __future__ import annotations

import json
from pathlib import Path

import typer

from hippo.config import ModelRef
from hippo.ingredients.taxonomy import DEFAULT_TAXONOMY, Taxonomy, load_taxonomy
from hippo.llm.base import cost_usd, get_client

# Allowances for the prompt, the ingredient definition and the reply around a spec.
_PROMPT_TOKENS = 600
_JUDGE_REPLY_TOKENS = 600


def _rough_tokens(text: str) -> int:
    return len(text) // 4


def estimate_tag_usd(ref: ModelRef, taxonomy: Taxonomy, spec_tokens: int) -> float:
    """Worst case: one judge call for every ingredient the rules cannot decide."""
    from hippo.ingredients.tagger import judge_calls_worst_case

    calls = judge_calls_worst_case(taxonomy)
    return cost_usd(
        ref.provider,
        ref.model,
        calls * (spec_tokens + _PROMPT_TOKENS),
        calls * _JUDGE_REPLY_TOKENS,
    )


def estimate_ablate_usd(ref: ModelRef, spec_tokens: int, variants: int, max_retries: int) -> float:
    """Worst case: every variant uses every retry, and each retry resends the history."""
    tokens_in = tokens_out = 0
    for attempt in range(max_retries + 1):
        tokens_in += _PROMPT_TOKENS + spec_tokens * (2 * attempt + 1) + 300 * attempt
        tokens_out += int(spec_tokens * 1.2) + 200
    return variants * cost_usd(ref.provider, ref.model, tokens_in, tokens_out)


def _confirm(worst: float, estimate_only: bool, yes: bool) -> None:
    typer.echo(f"worst-case cost ${worst:,.2f}")
    if estimate_only:
        raise typer.Exit()
    if worst > 0 and not yes:
        typer.confirm("This run makes paid API calls. Continue?", abort=True)


def _model(provider: str | None, model: str | None, what: str) -> ModelRef:
    if not provider or not model:
        raise typer.BadParameter(f"{what} needs --provider and --model")
    return ModelRef.model_validate({"provider": provider, "model": model})


def _design(interactions: list[str]) -> None:
    from hippo.ingredients.design import (
        DEFAULT_INTERACTIONS,
        DesignError,
        aliases_of,
        make_design,
    )

    pairs = tuple((a, b) for a, _, b in (i.partition(":") for i in interactions))
    if any(not a or not b for a, b in pairs):
        raise typer.BadParameter("--interaction looks like goal:examples")
    try:
        design = make_design(interactions=pairs or DEFAULT_INTERACTIONS)
    except DesignError as e:
        typer.echo(str(e))
        raise typer.Exit(code=1) from e
    typer.echo(
        json.dumps(
            {
                "factors": design.factors,
                "generators": [f"{name}={word}" for name, word in design.generators],
                "interactions_of_interest": [
                    {"interaction": list(p), "aliased_with": aliases_of(design, p)}
                    for p in design.interactions
                ],
                "runs": [{"id": r.id, "format": r.format_id, **r.toggles} for r in design.runs],
            },
            indent=2,
        )
    )


def command(
    action: str = typer.Argument(help="'tag', 'ablate' or 'design'."),
    spec: Path = typer.Argument(None, help="A spec.md file (tag, ablate)."),
    provider: str = typer.Option(None, help="tag: the fallback judge. ablate: the rewriter."),
    model: str = typer.Option(None, help="Pinned model id for --provider."),
    format_name: str = typer.Option(None, "--format", help="ablate: the spec's format id."),
    ingredient: list[str] = typer.Option([], help="ablate: ingredients to remove (default all)."),
    interface: Path = typer.Option(
        None, help="ablate: the task's interface.md, kept out of the rewrite when appended."
    ),
    interaction: list[str] = typer.Option(
        [], help="design: an interaction of interest, e.g. goal:examples. Repeatable."
    ),
    max_retries: int = typer.Option(3, help="ablate: rewrites after a rejected one."),
    max_cost: float = typer.Option(2.0, "--max-cost", help="Spend cap in USD; a hard stop."),
    estimate_only: bool = typer.Option(False, "--estimate", help="Print the cost and stop."),
    yes: bool = typer.Option(False, "--yes", help="Skip the confirmation for paid runs."),
    taxonomy_path: Path = typer.Option(DEFAULT_TAXONOMY, "--taxonomy"),
    store: Path = typer.Option(Path("artifacts"), "--store", help="Artifact store root."),
) -> None:
    """Ingredient track: tag a spec, write ablated variants, or print the composed design."""
    if action == "design":
        _design(interaction)
        return
    if action not in ("tag", "ablate"):
        raise typer.BadParameter("action must be 'tag', 'ablate' or 'design'")
    if spec is None or not spec.is_file():
        raise typer.BadParameter(f"'{action}' needs a spec file")
    from hippo.ingredients.tagger import tag_spec

    taxonomy = load_taxonomy(taxonomy_path)
    text = spec.read_text()
    if action == "tag":
        if provider is None and model is None:  # rules only: free
            tags = tag_spec(text, taxonomy)
        else:
            ref = _model(provider, model, "a judge")
            worst = min(estimate_tag_usd(ref, taxonomy, _rough_tokens(text)), max_cost)
            _confirm(worst, estimate_only, yes)
            tags = tag_spec(text, taxonomy, get_client(ref.provider), ref.model, max_cost)
        typer.echo(
            json.dumps(
                {
                    "ingredients": tags.ingredients,
                    "decided_by": tags.decided_by,
                    "cost_usd": tags.usage.cost_usd,
                },
                indent=2,
            )
        )
        return

    from hippo.ingredients.ablate import ablate_format
    from hippo.store import Store

    if not format_name:
        raise typer.BadParameter("ablate needs --format")
    ref = _model(provider, model, "ablate")
    present = tag_spec(text, taxonomy).present()
    wanted = ingredient or [i for i, on in present.items() if on]
    worst = min(estimate_ablate_usd(ref, _rough_tokens(text), len(wanted), max_retries), max_cost)
    typer.echo(f"ablate {format_name}: up to {len(wanted)} variants")
    _confirm(worst, estimate_only, yes)
    # The fidelity gate needs a task's facts, which this command never reads. Variants
    # written here are drafts flagged fidelity_failed; the experiment pipeline runs the gate.
    variants = ablate_format(
        Store(store),
        text,
        format_name,
        taxonomy,
        get_client(ref.provider),
        ref.model,
        None,
        "not_run",
        budget_usd=max_cost,
        ingredients=wanted,
        max_retries=max_retries,
        interface=interface.read_text() if interface else "",
    )
    for v in variants:
        state = "ok" if v.tags_ok else "; ".join(v.problems)
        typer.echo(f"{v.format_id}: {v.attempts} attempt(s), tagger: {state}  {v.artifact_dir}")
    typer.echo("fidelity gate not run: these are drafts, not build inputs")
