"""The ``claude_code`` builder: Claude Code headless (``claude -p``) inside the sandbox.

Unlike ``bare``, the agent loop runs in the container, so the container needs a way to
reach the model. It gets the address of the host-side ``BuildProxy`` and a random
per-build token; the real API key stays on the host. Usage and cost are taken from the
proxy (it sees every model call, subagents included), not from the CLI's own report.

Flags and environment variables below were checked against ``claude --help`` and the
binary of Claude Code 2.1.269, the version pinned in ``docker/claude_code/Dockerfile``.
``--max-turns`` and the environment variables are not listed in ``--help``; re-check
them when the pin moves.
"""

from __future__ import annotations

import json
import shlex
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from hippo.builders.bare import SYSTEM_TEMPLATE, BuildResult
from hippo.builders.base import snapshot_workspace
from hippo.builders.proxy import REFUSAL_COST, REFUSAL_TOKENS, REFUSAL_WALL, BuildProxy
from hippo.config import Budget
from hippo.sandbox.base import Sandbox

CLAUDE_CODE_VERSION = "2.1.269"
CLAUDE_CODE_IMAGE = f"hippo-bench/claude-code:{CLAUDE_CODE_VERSION}-v1"
CLI = "claude"
DISALLOWED_TOOLS = ("WebSearch", "WebFetch")  # they would bypass the container's network policy

# Clean config: --bare skips CLAUDE.md discovery, hooks, plugins and auto-memory and reads
# auth only from ANTHROPIC_API_KEY; --strict-mcp-config with no --mcp-config means no MCP
# servers; --disable-slash-commands turns off skills; nothing is persisted as a session.
CLEAN_CONFIG_FLAGS = (
    "--bare",
    "--strict-mcp-config",
    "--disable-slash-commands",
    "--no-session-persistence",
)
# Unattended, in a sandbox whose only route out is the proxy.
PERMISSION_FLAGS = ("--dangerously-skip-permissions",)

ENV_BASE_URL = "ANTHROPIC_BASE_URL"
ENV_CLIENT_KEY = "ANTHROPIC_API_KEY"  # holds the per-build token, never the real key
# Every model role is pinned to the one priced model; the proxy refuses any other.
ENV_MODEL_PINS = (
    "ANTHROPIC_MODEL",
    "ANTHROPIC_SMALL_FAST_MODEL",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL",
    "ANTHROPIC_DEFAULT_SONNET_MODEL",
    "CLAUDE_CODE_SUBAGENT_MODEL",
)
ENV_FIXED = {
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    "DISABLE_AUTOUPDATER": "1",
    "DISABLE_TELEMETRY": "1",
    "DISABLE_ERROR_REPORTING": "1",
    "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
    "IS_SANDBOX": "1",  # lets --dangerously-skip-permissions run as the container's root
}


def build_prompt(budget: Budget) -> str:
    """The same sentence the ``bare`` builder gets, turn limit included."""
    return SYSTEM_TEMPLATE.format(max_turns=budget.max_turns)


def claude_code_argv(prompt: str, model: str, max_turns: int) -> list[str]:
    """The headless command line. No secret of any kind appears in it."""
    return [
        CLI,
        "-p",
        prompt,
        "--output-format",
        "stream-json",
        "--verbose",
        "--model",
        model,
        "--max-turns",
        str(max_turns),
        *CLEAN_CONFIG_FLAGS,
        *PERMISSION_FLAGS,
        # Variadic, so it goes last: nothing after it can be mistaken for a tool name.
        "--disallowedTools",
        *DISALLOWED_TOOLS,
    ]


def claude_code_env(base_url: str, token: str, model: str) -> dict[str, str]:
    """Environment for the CLI process: the proxy address and the per-build token."""
    return {
        ENV_BASE_URL: base_url,
        ENV_CLIENT_KEY: token,
        **dict.fromkeys(ENV_MODEL_PINS, model),
        **ENV_FIXED,
    }


@dataclass
class StreamParser:
    """Incremental parser for ``--output-format stream-json`` (one JSON object per line).

    A turn is one model response on the main thread: ``assistant`` events are emitted per
    content block and share ``message.id``, and subagent traffic carries a
    ``parent_tool_use_id``. ``on_turn_complete(n)`` fires when turn ``n+1`` starts, which
    is after all of turn ``n``'s tool results.
    """

    on_turn_complete: Callable[[int], None] | None = None
    turns: int = 0
    result: dict[str, Any] | None = None
    _buffer: str = ""
    _seen: set[str] = field(default_factory=set)

    def feed(self, chunk: str) -> list[dict[str, Any]]:
        self._buffer += chunk
        *lines, self._buffer = self._buffer.split("\n")
        return [e for line in lines if (e := self._event(line)) is not None]

    def finish(self) -> list[dict[str, Any]]:
        rest, self._buffer = self._buffer, ""
        event = self._event(rest)
        return [] if event is None else [event]

    def _event(self, line: str) -> dict[str, Any] | None:
        line = line.strip()
        if not line:
            return None
        try:
            event = json.loads(line)
        except ValueError:
            event = None
        if not isinstance(event, dict):
            return {"type": "raw", "text": line}  # stderr or a shell message, kept as-is
        if event.get("type") == "assistant" and event.get("parent_tool_use_id") is None:
            message = event.get("message")
            msg_id = message.get("id") if isinstance(message, dict) else None
            key = msg_id if isinstance(msg_id, str) else f"anonymous-{len(self._seen)}"
            if key not in self._seen:
                self._seen.add(key)
                if self.turns and self.on_turn_complete is not None:
                    self.on_turn_complete(self.turns)
                self.turns += 1
        elif event.get("type") == "result":
            self.result = event
        return event


def exit_reason_for(
    *, timed_out: bool, refused: str | None, result: dict[str, Any] | None, exit_code: int
) -> str:
    """Map how the CLI ended onto the exit reasons ``bare`` uses."""
    if timed_out or refused == REFUSAL_WALL:
        return "timeout"
    if refused == REFUSAL_TOKENS:
        return "budget_tokens"
    if refused == REFUSAL_COST:
        return "budget_cost"
    if result is None:
        return "error"
    if result.get("subtype") == "error_max_turns":
        return "budget_turns"
    if result.get("subtype") == "success" and not result.get("is_error") and exit_code == 0:
        return "done"
    return "error"


def run_claude_code_build(
    *,
    spec_text: str,
    sandbox: Sandbox,
    proxy: BuildProxy,
    model: str,
    budget: Budget,
    run_dir: Path,
    snapshot_every: int = 5,
    proxy_url: str | None = None,
) -> BuildResult:
    """Run one build into ``run_dir``; the caller owns the sandbox and the proxy.

    ``proxy`` must already be started with the same ``model`` and ``budget``.
    ``proxy_url`` is the proxy's address as seen from inside the sandbox; by default the
    sandbox's own ``proxy_url`` (Docker relay), else the proxy's host address.
    """
    if proxy.model != model:
        raise ValueError(f"proxy is pinned to {proxy.model!r}, build asked for {model!r}")
    base_url = proxy_url or getattr(sandbox, "proxy_url", None) or proxy.url
    sandbox.write_text("SPEC.md", spec_text)
    prompt = build_prompt(budget)
    argv = claude_code_argv(prompt, model, budget.max_turns)
    env = claude_code_env(base_url, proxy.token, model)
    snap_repo = run_dir / "snapshots"
    snapshots = 0

    with (run_dir / "transcript.jsonl").open("w") as transcript:

        def record(event: dict[str, Any]) -> None:
            transcript.write(proxy.scrub(json.dumps(event)) + "\n")

        def interim_snapshot(turn: int) -> None:
            nonlocal snapshots
            if turn % snapshot_every:
                return
            try:
                snapshot_workspace(sandbox, snap_repo, turn)
                snapshots += 1
            except Exception as e:  # noqa: BLE001 - the agent is mid-write; the build goes on
                record({"type": "hippo_snapshot_error", "turn": turn, "error": type(e).__name__})

        parser = StreamParser(on_turn_complete=interim_snapshot)

        def on_output(chunk: str) -> None:
            for event in parser.feed(chunk):
                record(event)

        record(
            {
                "type": "hippo_builder",
                "builder": "claude_code",
                "cli_version": CLAUDE_CODE_VERSION,
                "argv": argv,
                "env_names": sorted(env),
            }
        )
        proxy.begin()
        start = time.monotonic()
        res = sandbox.exec(
            shlex.join(argv) + " < /dev/null",
            timeout_s=budget.max_wall_clock_s,
            cwd=sandbox.path("workspace"),
            env=env,
            on_output=on_output,
        )
        wall_s = round(time.monotonic() - start, 2)
        for event in parser.finish():
            record(event)

    cli = parser.result or {}
    exit_reason = exit_reason_for(
        timed_out=res.timed_out,
        refused=proxy.refused_reason,
        result=parser.result,
        exit_code=res.exit_code,
    )
    snapshot_workspace(sandbox, snap_repo, parser.turns)
    snapshots += 1
    sandbox.copy_out("workspace", run_dir / "workspace")
    tree = sandbox.exec(f"find {shlex.quote(sandbox.path('workspace'))} -type f | sort")
    (run_dir / "final_tree.txt").write_text(tree.output)
    usage = proxy.usage
    result = BuildResult(exit_reason, parser.turns, usage, wall_s, snapshots)
    (run_dir / "usage.json").write_text(
        json.dumps(
            {
                # The first seven keys are the shape the bare builder writes.
                "input_tokens": usage.input_tokens,
                "output_tokens": usage.output_tokens,
                "cost_usd": round(usage.cost_usd, 6),
                "turns": parser.turns,
                "wall_s": wall_s,
                "exit_reason": exit_reason,
                "snapshots": snapshots,
                "cache_creation_input_tokens": proxy.cache_creation_tokens,
                "cache_read_input_tokens": proxy.cache_read_tokens,
                "api_requests": proxy.requests,
                # What the CLI said about itself, for cross-checking only.
                "cli_reported": {
                    "subtype": cli.get("subtype"),
                    "num_turns": cli.get("num_turns"),
                    "total_cost_usd": cli.get("total_cost_usd"),
                },
            },
            indent=2,
        )
    )
    return result


@dataclass
class ClaudeCodeBuilder:
    """The ``claude_code`` builder behind the shared ``Builder`` interface."""

    model: str
    proxy: BuildProxy
    name: str = "claude_code"

    def build(
        self,
        *,
        spec_text: str,
        sandbox: Sandbox,
        budget: Budget,
        run_dir: Path,
        seed: int = 0,
        snapshot_every: int = 5,
    ) -> BuildResult:
        return run_claude_code_build(
            spec_text=spec_text,
            sandbox=sandbox,
            proxy=self.proxy,
            model=self.model,
            budget=budget,
            run_dir=run_dir,
            snapshot_every=snapshot_every,
        )
