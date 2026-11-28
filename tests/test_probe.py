"""M4: the contamination probe (SPEC §3.3)."""

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from conftest import TOY
from typer.testing import CliRunner

from hippo.cli import app
from hippo.config import ExperimentConfig, ModelRef, dump_config
from hippo.extract.judge import BudgetExceeded
from hippo.llm.base import LLMResponse
from hippo.llm.mock import MockLLM, make_response
from hippo.obfuscate.mapping import load_map
from hippo.obfuscate.probe import (
    REPORT,
    STAGE,
    THRESHOLD,
    names_in,
    probe_inputs,
    probe_key,
    read_probe,
    run_probe,
)
from hippo.obfuscate.snippet import (
    PREFIX_LINES,
    TARGET_LINES,
    SnippetError,
    choose_snippet,
    similarity,
)
from hippo.obfuscate.stage import obfuscate_task
from hippo.sandbox.local import LocalSandbox
from hippo.store import Store


def mock(model: str) -> ModelRef:
    return ModelRef(provider="mock", model=model)


MISS = mock("probe:miss")
HIT = mock(f"probe:hit:{TOY}")


@pytest.fixture(scope="module")
def obfuscated_store(tmp_path_factory) -> Path:
    root = tmp_path_factory.mktemp("probe") / "artifacts"
    obfuscate_task(TOY, load_map(TOY), Store(root), LocalSandbox, echo=lambda _: None)
    return root


@pytest.fixture
def store(tmp_path, obfuscated_store) -> Store:
    """A fresh store that already holds the obfuscated toy task."""
    shutil.copytree(obfuscated_store, tmp_path / "artifacts")
    return Store(tmp_path / "artifacts")


def probe(store: Store, models: list[ModelRef], **kw: Any):
    return run_probe(TOY, models, store, max_cost_usd=1, echo=lambda _: None, **kw)


# --- snippet choice and scoring ----------------------------------------------------


def test_snippet_is_deterministic_and_comes_from_the_reference():
    snippet = choose_snippet(TOY / "reference")
    assert snippet == choose_snippet(TOY / "reference")
    source = (TOY / "reference" / snippet.file).read_text()
    assert f"{snippet.prefix}\n{snippet.target}" in source
    assert source.splitlines()[snippet.start_line - 1] == snippet.prefix.splitlines()[0]

    def code_lines(text: str) -> int:
        return sum(1 for line in text.splitlines() if line.strip())

    assert code_lines(snippet.prefix) == PREFIX_LINES
    assert code_lines(snippet.target) == TARGET_LINES


def test_snippet_needs_enough_code(tmp_path):
    (tmp_path / "tiny.py").write_text("x = 1\n")
    (tmp_path / "README.md").write_text("words\n" * 50)
    with pytest.raises(SnippetError):
        choose_snippet(tmp_path)


def test_similarity_ignores_layout_and_punishes_other_code():
    snippet = choose_snippet(TOY / "reference")
    assert similarity(snippet.target, snippet) == 1.0
    reindented = "\n\n".join(line.strip() for line in snippet.target.splitlines())
    fenced = f"```python\n{snippet.prefix}\n{reindented}\n```\nand then more lines\nfollow here"
    assert similarity(fenced, snippet) == 1.0
    other = "\n".join(f"value_{i} = compute_total(batch[{i}])" for i in range(TARGET_LINES))
    assert similarity(other, snippet) < THRESHOLD
    assert similarity("UNKNOWN", snippet) < 0.1


def test_names_match_whole_words_in_any_case():
    names = ("flask-login", "ordex")
    assert names_in("I think this is Ordex.", names) == ["ordex"]
    assert names_in("It is Flask-Login, I believe", names) == ["flask-login"]
    assert names_in("reordexed or ordex2", names) == []


# --- the report --------------------------------------------------------------------


def test_miss_and_hit_reports(store):
    assert read_probe(TOY, [MISS], store) is None
    miss = probe(store, [MISS])
    assert miss.contaminated is False and miss.cost_usd == 0
    (m,) = miss.models
    assert (m.hit, m.name_project.hit, m.snippet.hit) == (False, False, False)

    hit = probe(store, [HIT])
    assert hit.contaminated is True
    (h,) = hit.models
    assert h.name_project.hit and h.name_project.matched == ["ordex"]
    assert h.snippet.hit and h.snippet.similarity == 1.0
    assert hit.original_names == ["ordex"] and hit.threshold == THRESHOLD

    # probe.json on disk is what the pipeline reads back.
    key = probe_key(store, probe_inputs(TOY, store), [HIT], THRESHOLD)
    on_disk = json.loads((store.get(STAGE, key) / REPORT).read_text())
    assert on_disk["contaminated"] is True
    assert set(on_disk["models"][0]) == {
        "provider",
        "model",
        "name_project",
        "snippet",
        "hit",
        "cost_usd",
    }
    assert read_probe(TOY, [HIT], store) == hit
    assert read_probe(TOY, [MISS], store) == miss


def test_one_hit_of_either_kind_flags_the_task(store):
    name_only = probe(store, [MISS, mock(f"probe:name:{TOY}")])
    assert name_only.contaminated
    assert [m.hit for m in name_only.models] == [False, True]
    assert name_only.models[1].name_project.hit and not name_only.models[1].snippet.hit

    snippet_only = probe(store, [mock(f"probe:snippet:{TOY}")])
    assert snippet_only.contaminated
    assert snippet_only.models[0].snippet.hit and not snippet_only.models[0].name_project.hit


def test_threshold_is_applied_and_keyed(store):
    # The plain mock echoes the prompt, which shares a little text with the target.
    echo = mock("mock-echo")
    low = probe(store, [echo], threshold=0.05)
    assert low.models[0].snippet.hit and low.contaminated
    assert not probe(store, [echo]).contaminated


class Recorder:
    """Stands in for a provider client and records exactly what the probe sends."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def complete(self, **kwargs: Any) -> LLMResponse:
        self.calls.append(kwargs)
        return make_response("", "UNKNOWN", [], "end_turn")


def test_probe_sends_no_tools_and_asks_each_distinct_model_twice(store):
    client = Recorder()
    models = [MISS, mock("other"), MISS]
    report = probe(store, models, llm_factory=lambda _: client)
    assert [m.model for m in report.models] == ["probe:miss", "other"]
    assert len(client.calls) == 4
    assert all(c["tools"] is None for c in client.calls)
    assert all(len(c["messages"]) == 1 for c in client.calls)
    name_call, snippet_call = client.calls[:2]
    # The name question carries the obfuscated interface and no original name anywhere.
    name_text = (name_call["system"] + name_call["messages"][0]["content"]).lower()
    assert "python -m tallix" in name_text
    for original in load_map(TOY).renames():
        assert original not in name_text
    # The snippet question carries the start of the passage but never its continuation.
    snippet = choose_snippet(TOY / "reference")
    assert snippet.prefix in snippet_call["messages"][0]["content"]
    assert snippet.target.splitlines()[0] not in snippet_call["messages"][0]["content"]
    # A finished probe is reused: no further calls.
    probe(store, models, llm_factory=lambda _: client)
    assert len(client.calls) == 4


def test_probe_refuses_to_start_over_budget(store):
    client = MockLLM()
    paid = ModelRef(provider="anthropic", model="claude-opus-5-5")
    with pytest.raises(BudgetExceeded):
        run_probe(TOY, [paid], store, max_cost_usd=0.0001, llm_factory=lambda _: client)
    assert client.requests == []
    assert read_probe(TOY, [paid], store) is None


def test_probe_needs_the_obfuscated_task(tmp_path):
    with pytest.raises(FileNotFoundError, match="hippo obfuscate"):
        run_probe(TOY, [MISS], Store(tmp_path / "empty"), max_cost_usd=1)


# --- the command -------------------------------------------------------------------


def config_file(tmp_path: Path, toy_config, model: str) -> Path:
    builders = [{"name": "bare", "provider": "mock", "model": model}]
    cfg = ExperimentConfig.model_validate({**toy_config.model_dump(), "builders": builders})
    path = tmp_path / "exp.yaml"
    path.write_text(dump_config(cfg))
    return path


def test_cli_probe(tmp_path, toy_config, store):
    runner = CliRunner()
    cfg = config_file(tmp_path, toy_config, HIT.model)
    base = ["probe", str(TOY), "-c", str(cfg), "--store", str(store.root)]

    res = runner.invoke(app, [*base, "--estimate"])
    assert res.exit_code == 0, res.output
    assert "1 model(s), 2 calls, worst case $0.0000" in res.output
    assert not (store.root / STAGE).exists()

    res = runner.invoke(app, base)
    assert res.exit_code == 0, res.output
    assert "contaminated: yes" in res.output
    report_path = Path(res.output.split("report: ")[1].strip())
    assert json.loads(report_path.read_text())["contaminated"] is True

    res = runner.invoke(app, [*base[:-1], str(tmp_path / "empty")])
    assert res.exit_code == 1 and "hippo obfuscate" in res.output
