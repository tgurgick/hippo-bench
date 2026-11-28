"""The claude_code builder with a recording fake sandbox. No Docker, no network."""

import json
import os
import subprocess
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from test_proxy import COST, MODEL, REAL_KEY, USAGE, proxy_pair

from hippo.builders.bare import SYSTEM_TEMPLATE, BuildResult
from hippo.builders.base import BareBuilder, Builder
from hippo.builders.claude_code import (
    CLAUDE_CODE_IMAGE,
    CLAUDE_CODE_VERSION,
    ClaudeCodeBuilder,
    StreamParser,
    claude_code_argv,
    claude_code_env,
    exit_reason_for,
    run_claude_code_build,
)
from hippo.builders.proxy import MESSAGES_PATH, REDACTED
from hippo.config import Budget
from hippo.sandbox.base import ExecResult
from hippo.sandbox.docker import (
    HOST_ALIAS,
    RELAY_PORT,
    container_spec,
    network_spec,
    relay_spec,
)
from hippo.sandbox.local import LocalSandbox

REPO = Path(__file__).resolve().parents[1]
SPEC = "# Ordex\nBuild a tiny order book CLI.\n"


def _assistant(msg_id: str, block: dict[str, Any], parent: str | None = None) -> dict[str, Any]:
    return {
        "type": "assistant",
        "message": {"id": msg_id, "role": "assistant", "model": MODEL, "content": [block]},
        "parent_tool_use_id": parent,
        "session_id": "sess-1",
    }


def _tool_result(tool_use_id: str, content: str, parent: str | None = None) -> dict[str, Any]:
    block = {"type": "tool_result", "tool_use_id": tool_use_id, "content": content}
    return {
        "type": "user",
        "message": {"role": "user", "content": [block]},
        "parent_tool_use_id": parent,
        "session_id": "sess-1",
    }


def _write(tool_id: str, path: str) -> dict[str, Any]:
    return {"type": "tool_use", "id": tool_id, "name": "Write", "input": {"file_path": path}}


# A hand-written stream in the shape `claude -p --output-format stream-json --verbose`
# emits: an init event, assistant events (one per content block, sharing message.id),
# tool results as user events, subagent traffic tagged with parent_tool_use_id, and a
# final result event. Three main-thread turns.
STREAM: list[dict[str, Any]] = [
    {"type": "system", "subtype": "init", "session_id": "sess-1", "tools": ["Bash", "Write"]},
    _assistant("msg_01", {"type": "text", "text": "Reading the spec."}),
    _assistant("msg_01", _write("toolu_1", "/workspace/app.py")),
    _tool_result("toolu_1", "File created"),
    _assistant("msg_02", {"type": "tool_use", "id": "toolu_2", "name": "Task", "input": {}}),
    _assistant("msg_sub_1", {"type": "text", "text": "subagent at work"}, parent="toolu_2"),
    _tool_result("toolu_sub", "ok", parent="toolu_2"),
    # A tool result that echoes the process environment back, as `env` would.
    _tool_result("toolu_2", f"ANTHROPIC_API_KEY=__TOKEN__ leaked={REAL_KEY}"),
    _assistant("msg_03", {"type": "text", "text": "DONE"}),
    {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "num_turns": 3,
        "total_cost_usd": 0.5,
        "result": "DONE",
        "session_id": "sess-1",
    },
]


class RecordingSandbox(LocalSandbox):
    """A local sandbox that records every exec, env var and file write, and plays a
    fake ``claude`` that calls the proxy once per turn and writes one file per turn."""

    def __init__(
        self, stream: list[dict[str, Any]], *, exit_code: int = 0, timed_out: bool = False
    ):
        super().__init__()
        self.stream = stream
        self.exit_code = exit_code
        self.timed_out = timed_out
        self.execs: list[dict[str, Any]] = []
        self.writes: dict[str, str] = {}
        self.proxy_statuses: list[int] = []

    def write_text(self, path: str, content: str) -> None:
        self.writes[path] = content
        super().write_text(path, content)

    def exec(
        self,
        command: str,
        *,
        timeout_s: int = 120,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        on_output: Callable[[str], None] | None = None,
    ) -> ExecResult:
        self.execs.append({"command": command, "env": dict(env or {}), "timeout_s": timeout_s})
        if not command.startswith("claude "):
            return super().exec(command, timeout_s=timeout_s, cwd=cwd, env=env)
        assert on_output is not None and env is not None
        seen: set[str] = set()
        text = "warning: this line is stderr, not JSON\n"
        for event in self.stream:
            msg_id = event.get("message", {}).get("id")
            if event["type"] == "assistant" and not event["parent_tool_use_id"]:
                if msg_id not in seen:
                    seen.add(msg_id)
                    self.proxy_statuses.append(self._call_model(env))
                    (self.root / "workspace" / f"turn_{len(seen)}.py").write_text("x = 1\n")
            text += json.dumps(event).replace("__TOKEN__", env["ANTHROPIC_API_KEY"]) + "\n"
            # Deliver in ragged chunks: the stream is not line-aligned in real life.
            while len(text) > 37:
                on_output(text[:37])
                text = text[37:]
        on_output(text.rstrip("\n"))  # the last line arrives without a newline
        return ExecResult(self.exit_code, "", timed_out=self.timed_out)

    @staticmethod
    def _call_model(env: dict[str, str]) -> int:
        body = json.dumps({"model": env["ANTHROPIC_MODEL"], "messages": [], "stream": True})
        req = urllib.request.Request(
            env["ANTHROPIC_BASE_URL"] + MESSAGES_PATH,
            data=body.encode(),
            headers={"x-api-key": env["ANTHROPIC_API_KEY"], "content-type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                resp.read()
                return int(resp.status)
        except urllib.error.HTTPError as e:
            return int(e.code)


def _build(
    tmp_path: Path, budget: Budget, sandbox: RecordingSandbox, snapshot_every: int = 1
) -> tuple[BuildResult, Any, Any]:
    with proxy_pair(budget) as (proxy, upstream):
        try:
            result = run_claude_code_build(
                spec_text=SPEC,
                sandbox=sandbox,
                proxy=proxy,
                model=MODEL,
                budget=budget,
                run_dir=tmp_path,
                snapshot_every=snapshot_every,
            )
        finally:
            sandbox.close()
        return result, proxy, upstream


def _all_text_under(root: Path) -> str:
    return "\n".join(p.read_text(errors="replace") for p in sorted(root.rglob("*")) if p.is_file())


def test_real_key_never_reaches_the_container_or_the_artifacts(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", REAL_KEY)  # the host has it; nothing may copy it
    sandbox = RecordingSandbox(STREAM)
    result, proxy, upstream = _build(tmp_path, Budget(max_turns=7), sandbox)

    assert result.exit_reason == "done"
    assert upstream.requests, "the fake CLI reached the upstream through the proxy"
    for call in sandbox.execs:
        assert REAL_KEY not in call["command"]
        assert REAL_KEY not in json.dumps(call["env"])
        assert proxy.token not in call["command"]  # the token travels in env, not argv
    assert REAL_KEY not in json.dumps(sandbox.writes)
    assert REAL_KEY not in _all_text_under(tmp_path)
    assert proxy.token not in _all_text_under(tmp_path)
    assert REDACTED in (tmp_path / "transcript.jsonl").read_text()

    (claude,) = [c for c in sandbox.execs if c["command"].startswith("claude ")]
    assert claude["env"]["ANTHROPIC_API_KEY"] == proxy.token
    assert claude["env"]["ANTHROPIC_BASE_URL"] == proxy.url
    assert not any("KEY" in k or "TOKEN" in k for k in claude["env"] if k != "ANTHROPIC_API_KEY")
    assert all(v == MODEL for k, v in claude["env"].items() if k.endswith("MODEL"))


def test_zero_harness_only_the_spec_is_written_and_config_is_clean(tmp_path):
    sandbox = RecordingSandbox(STREAM)
    _build(tmp_path, Budget(max_turns=7), sandbox)
    assert sandbox.writes == {"SPEC.md": SPEC}
    (claude,) = [c for c in sandbox.execs if c["command"].startswith("claude ")]
    assert claude["timeout_s"] == Budget().max_wall_clock_s
    for forbidden in ("CLAUDE.md", "AGENTS.md", "--mcp-config", "--add-dir", "--plugin-dir"):
        assert forbidden not in claude["command"]
    for needed in ("--bare", "--strict-mcp-config", "--disable-slash-commands"):
        assert needed in claude["command"]


def test_command_line_matches_the_spec():
    prompt = SYSTEM_TEMPLATE.format(max_turns=12)
    argv = claude_code_argv(prompt, MODEL, 12)
    assert argv[:3] == ["claude", "-p", prompt]
    assert "at most 12 turns" in prompt
    assert argv[argv.index("--output-format") + 1] == "stream-json"
    assert "--verbose" in argv
    assert argv[argv.index("--max-turns") + 1] == "12"
    assert argv[argv.index("--model") + 1] == MODEL
    assert argv[-3:] == ["--disallowedTools", "WebSearch", "WebFetch"]
    env = claude_code_env("http://proxy:8080", "tok", MODEL)
    assert env["ANTHROPIC_BASE_URL"] == "http://proxy:8080"
    assert env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] == "1"


def test_usage_json_has_the_bare_shape_with_numbers_from_the_proxy(tmp_path):
    sandbox = RecordingSandbox(STREAM)
    result, proxy, _ = _build(tmp_path, Budget(max_turns=7), sandbox)
    usage = json.loads((tmp_path / "usage.json").read_text())
    assert list(usage)[:7] == [
        "input_tokens",
        "output_tokens",
        "cost_usd",
        "turns",
        "wall_s",
        "exit_reason",
        "snapshots",
    ]
    assert usage["turns"] == result.turns == 3
    assert usage["input_tokens"] == 3 * USAGE["input_tokens"]
    assert usage["output_tokens"] == 3 * USAGE["output_tokens"]
    assert usage["cost_usd"] == pytest.approx(3 * COST)  # ours, not the CLI's 0.5
    assert usage["api_requests"] == 3
    assert usage["cli_reported"] == {"subtype": "success", "num_turns": 3, "total_cost_usd": 0.5}
    assert result.usage.cost_usd == pytest.approx(proxy.usage.cost_usd)
    assert (tmp_path / "workspace" / "turn_3.py").exists()
    assert "turn_1.py" in (tmp_path / "final_tree.txt").read_text()


def test_transcript_keeps_every_event_and_snapshots_follow_turns(tmp_path):
    sandbox = RecordingSandbox(STREAM)
    result, _, _ = _build(tmp_path, Budget(max_turns=7), sandbox, snapshot_every=1)
    lines = [json.loads(x) for x in (tmp_path / "transcript.jsonl").read_text().splitlines()]
    assert lines[0]["type"] == "hippo_builder" and lines[0]["cli_version"] == CLAUDE_CODE_VERSION
    assert "ANTHROPIC_API_KEY" in lines[0]["env_names"]  # names only, never values
    assert lines[1] == {"type": "raw", "text": "warning: this line is stderr, not JSON"}
    assert [e["type"] for e in lines[2:]] == [e["type"] for e in STREAM]
    assert lines[-1]["subtype"] == "success"

    log = subprocess.run(
        ["git", "log", "--format=%s", "--reverse"],
        cwd=tmp_path / "snapshots",
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split("\n")
    assert log[:3] == ["turn 1", "turn 2", "turn 3"]
    assert result.snapshots == 3
    first = subprocess.run(
        ["git", "show", "--stat", "--format=", "HEAD~2"],
        cwd=tmp_path / "snapshots",
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "turn_1.py" in first and "turn_3.py" not in first


def test_snapshot_interval_is_respected(tmp_path):
    sandbox = RecordingSandbox(STREAM)
    result, _, _ = _build(tmp_path, Budget(max_turns=7), sandbox, snapshot_every=2)
    assert result.snapshots == 2  # after turn 2, and the final one


def test_stream_parser_counts_main_thread_turns_only():
    done: list[int] = []
    parser = StreamParser(on_turn_complete=done.append)
    text = "\n".join(json.dumps(e) for e in STREAM)
    events = [e for i in range(0, len(text), 11) for e in parser.feed(text[i : i + 11])]
    events += parser.finish()
    assert events == STREAM
    assert parser.turns == 3
    assert done == [1, 2]
    assert parser.result is not None and parser.result["num_turns"] == 3
    assert StreamParser().feed('not json\n[1, 2]\n\n{"type": "x"}\n') == [
        {"type": "raw", "text": "not json"},
        {"type": "raw", "text": "[1, 2]"},
        {"type": "x"},
    ]


def test_exit_reasons_map_onto_the_bare_builders():
    ok = {"subtype": "success", "is_error": False}

    def reason(**kw: Any) -> str:
        args: dict[str, Any] = {"timed_out": False, "refused": None, "result": ok, "exit_code": 0}
        return exit_reason_for(**{**args, **kw})

    assert reason() == "done"
    assert reason(result={"subtype": "error_max_turns", "is_error": True}) == "budget_turns"
    assert reason(result={"subtype": "error_during_execution"}, exit_code=1) == "error"
    assert reason(result=None, exit_code=127) == "error"  # no CLI in the image
    assert reason(timed_out=True, exit_code=124) == "timeout"
    assert reason(refused="timeout") == "timeout"
    assert reason(refused="budget_cost", result={"subtype": "error_during_execution"}) == (
        "budget_cost"
    )
    assert reason(refused="budget_tokens") == "budget_tokens"


def test_cost_budget_stops_the_build_at_the_proxy(tmp_path):
    sandbox = RecordingSandbox(STREAM[:-1], exit_code=1)  # the CLI dies without a result
    result, proxy, upstream = _build(tmp_path, Budget(max_turns=7, max_cost_usd=COST), sandbox)
    assert sandbox.proxy_statuses == [200, 400, 400]
    assert len(upstream.requests) == 1
    assert result.exit_reason == "budget_cost"
    assert result.usage.cost_usd == pytest.approx(COST)
    assert json.loads((tmp_path / "usage.json").read_text())["exit_reason"] == "budget_cost"


def test_wall_clock_timeout_is_reported_and_still_snapshotted(tmp_path):
    sandbox = RecordingSandbox(STREAM[:4], exit_code=124, timed_out=True)
    result, _, _ = _build(tmp_path, Budget(max_turns=7, max_wall_clock_s=30), sandbox)
    assert result.exit_reason == "timeout"
    assert result.turns == 1 and result.snapshots == 1
    assert sandbox.execs[0]["timeout_s"] == 30
    assert (tmp_path / "workspace" / "turn_1.py").exists()


def test_builder_refuses_a_proxy_pinned_to_another_model(tmp_path):
    sandbox = RecordingSandbox(STREAM)
    with proxy_pair() as (proxy, _), pytest.raises(ValueError, match="pinned"):
        run_claude_code_build(
            spec_text=SPEC,
            sandbox=sandbox,
            proxy=proxy,
            model="claude-opus-5-5",
            budget=Budget(),
            run_dir=tmp_path,
        )
    assert sandbox.execs == [] and sandbox.writes == {}
    sandbox.close()


def test_both_builders_fit_the_builder_protocol(tmp_path):
    with proxy_pair() as (proxy, _):
        builders: list[Builder] = [
            ClaudeCodeBuilder(model=MODEL, proxy=proxy),
            BareBuilder(llm=object(), model="mock-echo"),  # type: ignore[arg-type]
        ]
        assert [b.name for b in builders] == ["claude_code", "bare"]
        sandbox = RecordingSandbox(STREAM)
        try:
            result = builders[0].build(
                spec_text=SPEC, sandbox=sandbox, budget=Budget(), run_dir=tmp_path, seed=3
            )
        finally:
            sandbox.close()
        assert result.exit_reason == "done" and result.turns == 3


def test_local_sandbox_streams_output_and_times_out():
    sandbox = LocalSandbox()
    try:
        chunks: list[str] = []
        res = sandbox.exec("echo one; echo two >&2", on_output=chunks.append)
        assert res.exit_code == 0 and sorted("".join(chunks).split()) == ["one", "two"]
        slow = sandbox.exec("echo start; sleep 5", timeout_s=1, on_output=chunks.append)
        assert slow.timed_out and "start" in slow.output
    finally:
        sandbox.close()


def test_build_network_is_internal_and_the_relay_is_keyless(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", REAL_KEY)
    assert container_spec("img")["network_mode"] == "none"  # the default stays no network

    build = container_spec("img", network="hippo-build-abc")
    assert "network_mode" not in build and build["network"] == "hippo-build-abc"
    assert build["volumes"] == {} and build["mounts"] == []
    assert "extra_hosts" not in build and "ports" not in build
    assert not any("KEY" in k or "TOKEN" in k for k in build["environment"])

    assert network_spec("hippo-build-abc")["internal"] is True

    relay = relay_spec("img", 43210)
    assert relay["environment"] == {} and relay["volumes"] == {} and relay["mounts"] == []
    assert relay["command"][-3:] == [str(RELAY_PORT), HOST_ALIAS, "43210"]  # one fixed target
    assert "ports" not in relay  # nothing is published on the host
    assert REAL_KEY not in json.dumps(relay) + json.dumps(build)


def test_dockerfile_pins_the_cli_version_the_builder_was_checked_against():
    text = (REPO / "docker" / "claude_code" / "Dockerfile").read_text()
    assert f"ARG CLAUDE_CODE_VERSION={CLAUDE_CODE_VERSION}" in text
    assert "@latest" not in text
    assert "API_KEY" not in text.replace("no API key", "")
    assert CLAUDE_CODE_VERSION in CLAUDE_CODE_IMAGE


@pytest.mark.integration
def test_claude_code_builds_the_toy_spec_in_docker(tmp_path):
    """The real thing: Docker, the claude_code image, and ANTHROPIC_API_KEY on the host.

    Costs money (capped at 1 USD by the proxy). Run with ``pytest -m integration``.
    """
    from hippo.builders.proxy import BuildProxy
    from hippo.sandbox.docker import DockerSandbox

    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        pytest.skip("ANTHROPIC_API_KEY is not set")
    model = "claude-haiku-5-5"
    budget = Budget(max_turns=20, max_wall_clock_s=600, max_cost_usd=1.0)
    spec = "Create /workspace/hello.py that prints exactly `hello` when run with python."
    bind = os.environ.get("HIPPO_PROXY_BIND", "127.0.0.1")  # Linux: the docker0 address
    with BuildProxy(api_key=key, model=model, budget=budget, bind_host=bind) as proxy:
        sandbox = DockerSandbox(CLAUDE_CODE_IMAGE, proxy_port=proxy.port)
        try:
            # The only route out is the relay: a direct connection anywhere else fails.
            direct = sandbox.exec(
                "python -c \"import socket; socket.create_connection(('1.1.1.1', 443), 3)\""
            )
            assert direct.exit_code != 0
            assert key not in sandbox.exec("env").output
            result = run_claude_code_build(
                spec_text=spec,
                sandbox=sandbox,
                proxy=proxy,
                model=model,
                budget=budget,
                run_dir=tmp_path,
            )
            listing = sandbox.exec("find / -xdev -name CLAUDE.md -o -xdev -name AGENTS.md")
            assert listing.output.strip() == ""
        finally:
            sandbox.close()
    assert result.exit_reason == "done"
    assert result.usage.cost_usd > 0
    assert (tmp_path / "workspace" / "hello.py").exists()
    assert key not in _all_text_under(tmp_path)
