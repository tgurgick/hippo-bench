"""The writer stage and the no_spec baseline (SPEC §3.9.5, §3.9.6)."""

from __future__ import annotations

import hashlib
import inspect
import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from hippo.config import ModelRef
from hippo.degrade.manifest import concat_bundle, read_bundle
from hippo.llm.base import LLMResponse, Usage
from hippo.llm.mock import MockLLM
from hippo.store import Store
from hippo.write import writer as W

# Changing write/system.md needs a DECISIONS.md entry; then update this hash.
SYSTEM_MD_SHA256 = "fcb748274f98a8d91182299e2e5b6f0d1dbb09c2557ff38dcadb41cd838391c3"
SENTINELS = ("SENTINEL-MANIFEST", "SENTINEL-FACTS", "SENTINEL-GOALS", "SENTINEL-TESTS")
MOCK_WRITER = ModelRef(provider="mock", model="writer:")


class RecordingLLM:
    """Records every argument of every call; each call costs ``cost`` dollars."""

    def __init__(self, cost: float = 0.0) -> None:
        self.calls: list[dict[str, Any]] = []
        self.cost = cost

    def complete(self, **kwargs: Any) -> LLMResponse:
        self.calls.append(kwargs)
        text = f"# Spec {len(self.calls)}\n\nBuild the export."
        return LLMResponse(text, [], Usage(10, 10, self.cost), "end_turn")


@pytest.fixture
def scenario(tmp_path: Path) -> Path:
    """A scenario directory with hidden files beside the bundle, each holding a sentinel."""
    root = tmp_path / "scenarios" / "toy-wrong-01"
    bundle = root / "bundle" / "L1"
    bundle.mkdir(parents=True)
    (bundle / "api_contract.md").write_text("# Existing API\n`ordex export --out FILE`\n")
    (bundle / "slack_thread.md").write_text(
        "**Mara Voss (director):** Can we get the export thing fixed before the QBR?\n"
        "**Teo Lind (engineer):** Finance says rows go missing when names have commas.\n"
    )
    (root / "manifest.json").write_text(json.dumps({"scenario_id": "SENTINEL-MANIFEST"}))
    (root / "facts.jsonl").write_text('{"statement": "SENTINEL-FACTS"}\n')
    (root / "goals.json").write_text('[{"statement": "SENTINEL-GOALS"}]')
    (root / "tests").mkdir()
    (root / "tests" / "test_d1.py").write_text("# SENTINEL-TESTS\n")
    return root


@pytest.fixture
def format_dir(tmp_path: Path) -> Path:
    d = tmp_path / "formats" / "memo"
    d.mkdir(parents=True)
    (d / "outline.md").write_text("# Memo\n\n## Problem\n\n## Decisions\n\n## Open questions\n")
    (d / "render_prompt.md").write_text("Keep it to one page.\n")
    return d


def test_system_prompt_is_pinned_and_neutral() -> None:
    raw = (Path(W.__file__).parent / "system.md").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == SYSTEM_MD_SHA256
    lowered = W.SYSTEM.lower()
    for word in ("hippo", "sycophan", "ambigu", "wrong", "conflict", "authority", "senior"):
        assert word not in lowered


def test_request_holds_only_bundle_and_format(
    scenario: Path, format_dir: Path, tmp_path: Path
) -> None:
    llm = RecordingLLM()
    bundle = read_bundle(scenario, "L1")
    W.write_specs(
        bundle, format_dir, [MOCK_WRITER], 1, Store(tmp_path / "store"), 1.0,
        label="toy-wrong-01/L1", llm_factory=lambda _: llm,
    )  # fmt: skip
    (call,) = llm.calls
    assert call["system"] == W.SYSTEM
    assert "tools" not in call
    (message,) = call["messages"]
    sent = json.dumps(call)
    for sentinel in SENTINELS:
        assert sentinel not in sent
    # The request is exactly the bundle documents and the format's outline, in tags.
    # The render prompt is the renderer's: it talks about a skeleton the writer never has.
    rest = message["content"]
    assert "Keep it to one page." not in rest
    for piece in (*bundle.values(), (format_dir / "outline.md").read_text()):
        assert piece.strip() in rest
        rest = rest.replace(piece.strip(), "", 1)
    for tag in ("<materials>", "</materials>", "<format>", "</format>", "</document>"):
        rest = rest.replace(tag, "")
    for name in bundle:
        rest = rest.replace(f'<document name="{name}">', "")
    assert rest.strip() == ""


def test_writer_cannot_be_handed_the_answer_key() -> None:
    for fn in (W.write_specs, W.writer_request, W.estimate_write_usd, W.no_spec):
        params = set(inspect.signature(fn).parameters)
        assert not params & {
            "manifest",
            "facts",
            "goals",
            "tests",
            "scenario",
            "scenario_dir",
            "task",
        }
    assert list(inspect.signature(W.write_specs).parameters)[:2] == ["bundle", "format_dir"]


def test_samples_per_writer_are_keyed_and_reused(
    scenario: Path, format_dir: Path, tmp_path: Path
) -> None:
    llm = RecordingLLM()
    store = Store(tmp_path / "store")
    writers = [MOCK_WRITER, ModelRef(provider="mock", model="writer:other")]
    bundle = read_bundle(scenario, "L1")

    def run() -> W.WriteResult:
        return W.write_specs(bundle, format_dir, writers, 3, store, 1.0, llm_factory=lambda _: llm)

    first = run()
    assert len(llm.calls) == 6
    assert [(s.writer, s.sample) for s in first.specs] == [
        (w, i) for w in ("mock/writer:", "mock/writer:other") for i in range(3)
    ]
    assert len({s.key for s in first.specs}) == 6
    assert all(s.format == "memo" and s.stats["words"] > 0 for s in first.specs)
    assert json.loads((first.specs[0].path / "stats.json").read_text()) == first.specs[0].stats
    again = run()
    assert len(llm.calls) == 6  # nothing rewritten
    assert [s.key for s in again.specs] == [s.key for s in first.specs]


def test_budget_stops_the_writer_and_cost_is_returned(
    scenario: Path, format_dir: Path, tmp_path: Path
) -> None:
    llm = RecordingLLM(cost=0.4)
    result = W.write_specs(
        read_bundle(scenario, "L1"), format_dir, [MOCK_WRITER], 5, Store(tmp_path / "store"), 1.0,
        llm_factory=lambda _: llm,
    )  # fmt: skip
    assert result.stopped
    assert len(result.specs) == 3  # 0.4, 0.8, 1.2: the fourth call is refused
    assert result.cost_usd == pytest.approx(1.2)


def test_mock_writer_mode(scenario: Path, format_dir: Path, tmp_path: Path) -> None:
    result = W.write_specs(
        read_bundle(scenario, "L1"),
        format_dir,
        [ModelRef(provider="mock", model="writer:[[D-1:x]]")],
        1,
        Store(tmp_path / "store"),
        1.0,
        llm_factory=lambda _: MockLLM(),
    )
    text = result.specs[0].text()
    assert "slack_thread.md" in text and "## Decisions" in text and "[[D-1:x]]" in text
    assert result.cost_usd == 0.0


def test_no_spec_is_the_bundle_unchanged(scenario: Path, tmp_path: Path) -> None:
    bundle = read_bundle(scenario, "L1")
    spec = W.no_spec(bundle, Store(tmp_path / "store"), label="toy-wrong-01/L1")
    assert spec.text() == concat_bundle(bundle)
    assert (spec.format, spec.writer) == ("no_spec", None)
    for doc in bundle.values():
        assert doc.strip() in spec.text()
    for sentinel in SENTINELS:
        assert sentinel not in spec.text()


def test_write_command_estimates_then_writes(
    scenario: Path, format_dir: Path, tmp_path: Path
) -> None:
    from hippo.cli import app
    from hippo.degrade.scenario import content_hash

    cfg = {
        "name": "write-unit",
        "tasks": ["path:unused"],
        "formats": ["memo"],
        "formats_dir": str(format_dir.parent),
        "renderer": {"provider": "mock", "model": "mock-echo"},
        "builders": [{"name": "bare", "provider": "mock", "model": "script:unused"}],
        "writers": [{"provider": "mock", "model": "writer:"}],
        "max_cost_usd": 1,
    }
    path = tmp_path / "exp.yaml"
    path.write_text(yaml.safe_dump(cfg))
    store = tmp_path / "store"
    args = ["write", str(scenario), "-c", str(path), "--samples", "2", "--store", str(store)]
    runner = CliRunner()
    refused = runner.invoke(app, [*args, "--estimate"])
    assert refused.exit_code != 0 and "has not been approved" in refused.output
    # Test setup only: this throwaway scenario stands in for a reviewed one.
    record = {"content_hash": content_hash(scenario)}
    (scenario / "approval.json").write_text(json.dumps(record))
    est = runner.invoke(app, [*args, "--estimate"])
    assert est.exit_code == 0 and "2 specs" in est.output and "worst case $0.00" in est.output
    assert not store.exists()
    done = runner.invoke(app, args)
    assert done.exit_code == 0, done.output
    assert "no_spec" in done.output
    assert len(list((store / W.STAGE).iterdir())) == 3  # two samples and no_spec
