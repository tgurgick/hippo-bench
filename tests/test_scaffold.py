"""M0: store, config, CLI, prices."""

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from hippo.cli import app
from hippo.config import ExperimentConfig, ModelRef, dump_config, load_config
from hippo.llm.base import cost_usd
from hippo.store import Store


def test_store_put_get_and_key_stability(tmp_path):
    store = Store(tmp_path)
    key = store.key("specs", {"a": 1, "b": 2}, {"x": "y"})
    assert key == store.key("specs", {"b": 2, "a": 1}, {"x": "y"})
    assert key != store.key("specs", {"a": 1, "b": 3}, {"x": "y"})
    assert not store.exists("specs", key)
    store.put("specs", key, {"spec.md": "hello"})
    assert (store.get("specs", key) / "spec.md").read_text() == "hello"


def test_store_writer_publishes_nothing_on_failure(tmp_path):
    store = Store(tmp_path)
    with pytest.raises(RuntimeError), store.writer("runs", "k" * 64) as d:
        (d / "partial.txt").write_text("half done")
        raise RuntimeError("boom")
    assert not store.exists("runs", "k" * 64)
    assert list((tmp_path / "runs").iterdir()) == []


def test_config_round_trips(tmp_path, toy_config):
    path = tmp_path / "exp.yaml"
    path.write_text(dump_config(toy_config))
    assert load_config(path) == toy_config


def test_config_rejects_latest_and_unknown_keys(toy_config):
    with pytest.raises(ValidationError):
        ModelRef(provider="anthropic", model="claude-latest")
    with pytest.raises(ValidationError):
        ExperimentConfig.model_validate({**toy_config.model_dump(), "surprise": 1})


def test_config_requires_experiment_spend_cap(toy_config):
    data = toy_config.model_dump()
    del data["max_cost_usd"]
    with pytest.raises(ValidationError):
        ExperimentConfig.model_validate(data)


def test_unpriced_model_cannot_be_costed():
    assert cost_usd("mock", "anything", 10_000, 10_000) == 0.0
    assert cost_usd("anthropic", "claude-sonnet-5-5", 1_000_000, 1_000_000) == 12.0
    with pytest.raises(KeyError):
        cost_usd("anthropic", "some-unpriced-model", 1, 1)


def test_cli_help_lists_every_subcommand():
    result = CliRunner().invoke(app, ["--help"])
    assert result.exit_code == 0
    for name in (
        "ingest extract obfuscate render verify scenario write specscore build grade "
        "analyze run probe status"
    ).split():
        assert name in result.output


def test_cli_stub_exits_nonzero():
    import typer

    from hippo.cli import _stub

    target = typer.Typer()
    _stub(target, "later", "M99")
    _stub(target, "other", "M99")
    result = CliRunner().invoke(target, ["later"])
    assert result.exit_code == 1
    assert "M99" in result.output
