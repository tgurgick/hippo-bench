"""Format plugins, interface policies, length stats and the render stage (SPEC §3.4)."""

import math

import pytest
from conftest import REPO, TOY
from typer.testing import CliRunner

from hippo.config import ModelRef, dump_config
from hippo.llm.mock import MockLLM
from hippo.render import list_formats, load_format, render_spec, spec_stats
from hippo.render.renderer import APPENDIX_HEADING, RENDER_PROMPT_HASH, RENDER_SYSTEM
from hippo.render.stage import render_to_store, render_worst_case_usd, spec_key
from hippo.store import Store, hash_text

FORMATS_DIR = REPO / "formats"
SPEC_FORMATS = [
    "prfaq",
    "classic_prd",
    "ai_prd",
    "example_spec",
    "eval_first",
    "shapeup_pitch",
    "design_doc",
    "hybrid",
    "raw_facts",
]
ALL_FORMATS = [*SPEC_FORMATS, "freeform"]
POLICIES = ["verbatim_appendix", "in_format", "omitted"]
# Lines of the toy interface that no fact statement repeats.
INTERFACE_ONLY = ["python -m ordex [--store PATH] <command> [options]", "JSON Lines: one JSON"]


def _flat(text: str) -> str:
    return " ".join(text.split())


def test_all_nine_formats_and_the_writer_only_control_are_listed():
    listed = list_formats(FORMATS_DIR)
    assert set(SPEC_FORMATS) <= set(listed)
    assert "freeform" not in listed
    assert "freeform" in list_formats(FORMATS_DIR, include_writer_only=True)
    assert load_format(FORMATS_DIR, "freeform").writer_only


@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize("fmt", ALL_FORMATS)
def test_every_format_renders_a_complete_spec_without_goal_implied_facts(toy, fmt, policy):
    llm = MockLLM()
    plugin = load_format(FORMATS_DIR, fmt)
    spec = render_spec(toy.spec_inputs(), plugin, llm, "mock-echo", policy)
    flat = _flat(spec.text)

    for goal in toy.goals:
        assert goal.statement in flat  # every format conveys every goal
    seen = spec.text + "".join(str(r) for r in llm.requests)
    for fact in toy.facts:
        if fact.goal_implied:
            assert fact.statement not in seen
            assert fact.id not in seen
        else:
            assert _flat(fact.statement) in flat  # the skeleton carries every stated fact
            if plugin.includes_examples and fact.example:
                assert fact.example["expected"] in spec.text

    assert (APPENDIX_HEADING in spec.text) == (policy == "verbatim_appendix")
    for line in INTERFACE_ONLY:
        assert (line in spec.text) == (policy != "omitted")
    if policy == "verbatim_appendix":
        assert spec.text.endswith(toy.interface.strip() + "\n")
    assert len(llm.requests) == (1 if plugin.uses_llm else 0)
    assert (spec.tokens, spec.words, spec.sections) == tuple(
        spec_stats(spec.text).as_dict().values()
    )
    assert spec.sections >= 1


@pytest.mark.parametrize("fmt", [f for f in ALL_FORMATS if f != "raw_facts"])
def test_in_format_gives_the_interface_to_the_renderer_as_input(toy, fmt):
    llm = MockLLM()
    render_spec(toy.spec_inputs(), load_format(FORMATS_DIR, fmt), llm, "mock-echo", "in_format")
    prompt = llm.requests[0]["messages"][0]["content"]
    assert all(line in prompt for line in INTERFACE_ONLY)
    assert "Do not add an appendix" in prompt

    other = MockLLM()
    render_spec(toy.spec_inputs(), load_format(FORMATS_DIR, fmt), other, "mock-echo")
    assert INTERFACE_ONLY[1] not in other.requests[0]["messages"][0]["content"]


def test_unknown_interface_policy_is_refused(toy):
    plugin = load_format(FORMATS_DIR, "raw_facts")
    with pytest.raises(ValueError, match="unknown interface_policy"):
        render_spec(toy.spec_inputs(), plugin, MockLLM(), "mock-echo", "inline")


@pytest.mark.parametrize("fmt", ALL_FORMATS)
def test_outline_carries_guidance_and_no_task_content(toy, fmt):
    outline = load_format(FORMATS_DIR, fmt).outline
    assert outline.startswith("# Format:")
    for text in [g.statement for g in toy.goals] + [f.statement for f in toy.facts]:
        assert text not in outline
    assert "{{" not in outline and "{%" not in outline
    lowered = outline.lower()
    for banned in ("hippo", "sycophan", "may be wrong", "skeleton", "ordex"):
        assert banned not in lowered


def test_rerender_sends_the_previous_draft_and_feedback_without_the_appendix(toy):
    llm = MockLLM()
    plugin = load_format(FORMATS_DIR, "classic_prd")
    first = render_spec(toy.spec_inputs(), plugin, llm, "mock-echo")
    again = render_spec(
        toy.spec_inputs(), plugin, llm, "mock-echo", previous=first.text, feedback="- fix this"
    )
    prompt = llm.requests[1]["messages"][0]["content"]
    assert "<feedback>\n- fix this\n</feedback>" in prompt
    assert "<previous_draft>" in prompt
    assert APPENDIX_HEADING not in prompt
    assert again.text == first.text  # the echo mock returns the skeleton again


def test_length_stats_are_a_documented_estimate():
    text = "# Title\n\nwords here\n\n```\n# not a heading\n```\n\n## Two\n#hashtag\n"
    stats = spec_stats(text)
    assert stats.tokens == math.ceil(len(text) / 4)
    assert stats.words == len(text.split())
    assert stats.sections == 2


def test_format_yaml_is_validated(tmp_path):
    d = tmp_path / "broken"
    d.mkdir()
    for name in ("template.md.j2", "render_prompt.md", "outline.md"):
        (d / name).write_text("x")
    (d / "format.yaml").write_text("name: broken\ndescription: d\ntarget_length: huge\n")
    with pytest.raises(ValueError, match="not a valid format.yaml"):
        load_format(tmp_path, "broken")
    (d / "format.yaml").write_text("name: broken\ndescription: d\nsurprise: 1\n")
    with pytest.raises(ValueError, match="not a valid format.yaml"):
        load_format(tmp_path, "broken")
    (d / "format.yaml").write_text("name: broken\ndescription: d\n")
    (d / "outline.md").unlink()
    with pytest.raises(FileNotFoundError, match="outline.md"):
        load_format(tmp_path, "broken")


def test_format_names_are_confined_and_missing_ones_list_what_exists():
    with pytest.raises(ValueError, match="outside"):
        load_format(FORMATS_DIR, "../tests")
    with pytest.raises(FileNotFoundError, match="classic_prd"):
        load_format(FORMATS_DIR, "no_such_format")


def test_render_prompts_are_hashed_into_the_spec_key(toy, tmp_path):
    assert RENDER_SYSTEM == (REPO / "src/hippo/render/system.md").read_text().strip()
    assert hash_text(RENDER_SYSTEM) != RENDER_PROMPT_HASH  # covers every renderer prompt
    store, inputs = Store(tmp_path), toy.spec_inputs()
    ref = ModelRef(provider="mock", model="mock-echo")
    plugin = load_format(FORMATS_DIR, "prfaq")
    keys = {
        spec_key(store, inputs, plugin, ref, "verbatim_appendix"),
        spec_key(store, inputs, plugin, ref, "in_format"),
        spec_key(store, inputs, load_format(FORMATS_DIR, "hybrid"), ref, "in_format"),
    }
    assert len(keys) == 3


def test_render_stage_stores_the_spec_once(toy, tmp_path):
    store, llm = Store(tmp_path), MockLLM()
    kwargs = {
        "task_id": toy.id,
        "inputs": toy.spec_inputs(),
        "plugin": load_format(FORMATS_DIR, "eval_first"),
        "renderer": ModelRef(provider="mock", model="mock-echo"),
        "llm": llm,
    }
    first = render_to_store(store, **kwargs)
    second = render_to_store(store, **kwargs)
    assert (first.cached, second.cached) == (False, True)
    assert first.dir == second.dir and len(llm.requests) == 1
    assert {p.name for p in first.dir.iterdir()} == {"spec.md", "stats.json", "_meta.json"}


def test_render_estimate_prices_a_paid_model_and_refuses_an_unpriced_one(toy):
    inputs, plugin = toy.spec_inputs(), load_format(FORMATS_DIR, "prfaq")
    paid = ModelRef(provider="anthropic", model="claude-sonnet-5-5")
    assert render_worst_case_usd(inputs, plugin, paid, "in_format") > 0.16  # 16k output tokens
    assert (
        render_worst_case_usd(inputs, load_format(FORMATS_DIR, "raw_facts"), paid, "omitted") == 0
    )
    with pytest.raises(KeyError, match="no price on file"):
        render_worst_case_usd(
            inputs, plugin, ModelRef(provider="openai", model="unpriced-1"), "omitted"
        )


def test_render_command_estimates_then_renders(toy_config, tmp_path):
    from hippo.cli import app

    cfg = tmp_path / "exp.yaml"
    cfg.write_text(dump_config(toy_config))
    base = ["render", f"path:{TOY}", "-c", str(cfg), "--store", str(tmp_path / "store")]
    runner = CliRunner()
    dry = runner.invoke(app, [*base, "--estimate"])
    assert dry.exit_code == 0 and "worst case: $0.00" in dry.output
    assert not (tmp_path / "store").exists()
    run = runner.invoke(app, [*base, "-f", "hybrid", "-f", "design_doc"])
    assert run.exit_code == 0, run.output
    assert "hybrid:" in run.output and "design_doc:" in run.output
    assert len(list((tmp_path / "store" / "specs").glob("*/spec.md"))) == 2
    bad = runner.invoke(app, [*base, "-f", "no_such_format"])
    assert bad.exit_code != 0
