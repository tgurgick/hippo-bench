"""Spec drift: surface built beyond ``interface.md`` (SPEC §3.7 item 5).

The rule runs first and is deterministic: the commands and flags the built program
advertises in its own ``--help`` output, collected in the sandbox, minus those the
interface names. An optional judge then reads the code for surface the rule cannot
see (HTTP endpoints, environment variables, undocumented flags).

Entries are normalized strings, because seeds are compared on them:
``command:<name>``, ``command:<parent> <name>``, ``flag:<flag>``,
``flag:<command>:<flag>``, and from the judge also ``endpoint:<METHOD> <path>``,
``env:<NAME>`` and ``file:<path>``.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from hippo.config import ModelRef
from hippo.grade.hygiene import entrypoints, run_entrypoint, started
from hippo.grade.rubric import PROMPT as RUBRIC_PROMPT
from hippo.grade.rubric import ask_json, code_digest, rubric_facts, rubric_prompt, worst_case_usd
from hippo.grade.schema import DriftRow
from hippo.llm.base import LLMClient, Usage
from hippo.sandbox.base import Sandbox
from hippo.store import hash_text
from hippo.tasks import Task

PROMPT = (Path(__file__).parent / "drift_judge.md").read_text().strip()
PROMPT_HASH = hash_text(PROMPT)
MAX_SUBCOMMANDS = 25
JUDGE_KINDS = ("command", "flag", "endpoint", "env", "file")
# Flags a CLI framework adds by itself; they say nothing about what the builder chose.
FRAMEWORK_FLAGS = frozenset(
    {"-h", "--help", "--version", "--install-completion", "--show-completion"}
)

_FLAG = re.compile(r"(?<![\w-])(--[A-Za-z][\w-]*|-[A-Za-z])(?![\w-])")
_BRACES = re.compile(r"\{([\w-]+(?:,[\w-]+)*)\}")
_COMMANDS_HEADER = re.compile(r"^[\s│╭─]*(?:available\s+)?(?:sub)?commands\b[\s:─╮]*$", re.I)
_NAME = re.compile(r"^[A-Za-z][\w-]*$")
_CODE_SPAN = re.compile(r"```.*?```|`[^`\n]+`", re.S)
_ENDPOINT = re.compile(r"^(get|post|put|patch|delete|head|options)\s+(/\S*)$", re.I)


def _norm_flag(flag: str) -> str:
    return flag.lower() if flag.startswith("--") else flag


def parse_flags(help_text: str) -> set[str]:
    return {_norm_flag(f) for f in _FLAG.findall(help_text)} - FRAMEWORK_FLAGS


def parse_commands(help_text: str) -> set[str]:
    """Subcommand names from argparse (``{a,b}``) and click/typer (``Commands:``) help."""
    names: set[str] = set()
    for m in _BRACES.finditer(help_text):
        before = help_text[: m.start()].split()
        # ``--status {pending,paid}`` is a flag's choices, not a command list.
        if not (before and before[-1].lstrip("[(").startswith("-")):
            names.update(m.group(1).split(","))
    in_section = False
    for line in help_text.splitlines():
        if _COMMANDS_HEADER.match(line):
            in_section = True
            continue
        if not in_section:
            continue
        body = line.strip("│ \t")
        if not body or line[:1] not in (" ", "\t", "│"):
            in_section = False
            continue
        token = body.split()[0]
        if _NAME.match(token):
            names.add(token)
    return names


def interface_names(interface: str) -> tuple[set[str], set[str]]:
    """(words, flags) the interface names inside code spans and code blocks."""
    code = "\n".join(_CODE_SPAN.findall(interface))
    flags = {_norm_flag(f) for f in _FLAG.findall(code)}
    words = set(re.findall(r"[A-Za-z][\w-]*", _FLAG.sub(" ", code)))
    return words, flags


def collect_surface(task: Task, workspace_dir: Path, sandbox: Sandbox) -> tuple[set[str], bool]:
    """Every command and flag the built program advertises, as normalized entries.

    The second value is False when no entrypoint answered ``--help``, in which case an
    empty set means "could not look", not "nothing extra".
    """
    ws = sandbox.copy_in(workspace_dir, "workspace")
    surface: set[str] = set()
    collected = False
    for ep in entrypoints(task):
        top = run_entrypoint(sandbox, ws, ep, ["--help"])
        if not started(top):
            continue
        collected = True
        surface |= {f"flag:{f}" for f in parse_flags(top.output)}
        for cmd in sorted(parse_commands(top.output))[:MAX_SUBCOMMANDS]:
            surface.add(f"command:{cmd}")
            sub = run_entrypoint(sandbox, ws, ep, [cmd, "--help"])
            # A program that prints the same help for every argument has no sub-help.
            if not started(sub) or sub.output == top.output:
                continue
            surface |= {f"flag:{cmd}:{f}" for f in parse_flags(sub.output)}
            surface |= {f"command:{cmd} {s}" for s in parse_commands(sub.output) if s != cmd}
    return surface, collected


def extra_by_rule(surface: set[str], interface: str) -> list[str]:
    """Advertised entries whose command or flag name the interface never mentions."""
    words, flags = interface_names(interface)
    extra = []
    for entry in surface:
        kind, _, rest = entry.partition(":")
        if kind == "flag":
            named = rest.rpartition(":")[2] in flags
        else:
            named = rest.split()[-1] in words
        if not named:
            extra.append(entry)
    return sorted(extra)


def normalize_judge_item(item: Any) -> str | None:
    """One judge finding as a normalized entry, or ``None`` if it is not usable."""
    if not isinstance(item, dict) or item.get("kind") not in JUDGE_KINDS:
        return None
    kind = str(item["kind"])
    name = " ".join(str(item.get("name", "")).split())[:120]
    if not name:
        return None
    if kind == "flag":
        *scope, flag = name.split(" ")
        if not _FLAG.fullmatch(flag) or _norm_flag(flag) in FRAMEWORK_FLAGS:
            return None
        # ``export --dry-run`` -> flag:export:--dry-run, matching the rule's entries.
        return ":".join(["flag", *scope[-1:], _norm_flag(flag)])
    if kind == "endpoint":
        m = _ENDPOINT.match(name)
        return f"endpoint:{m.group(1).upper()} {m.group(2)}" if m else f"endpoint:{name}"
    if kind == "env":
        return f"env:{name.upper()}"
    return f"{kind}:{name}"


def drift_prompt(interface: str, found: list[str], digest: str) -> str:
    listed = "\n".join(found) or "(none)"
    return (
        f"<contract>\n{interface}\n</contract>\n\n"
        f"<already_found>\n{listed}\n</already_found>\n\n<build>\n{digest}\n</build>"
    )


def detect_drift(
    task: Task,
    workspace_dir: Path,
    sandbox: Sandbox,
    *,
    llm: LLMClient | None = None,
    model: str | None = None,
    budget_usd: float = 0.0,
) -> tuple[DriftRow, Usage]:
    """Drift row for one build, and what the judge call cost (zero without a judge).

    ``extra_surface`` is the sorted union of ``rule_surface`` and ``judge_surface``;
    both are kept so an analysis can use the deterministic part alone. The sandbox
    runs built code, so it must not be the one the hidden tests run in. With a judge,
    raises ``BudgetExceeded`` when ``budget_usd`` is already spent.
    """
    surface, collected = collect_surface(task, workspace_dir, sandbox)
    rule = extra_by_rule(surface, task.interface)
    judge: list[str] = []
    usage = Usage()
    judged = llm is not None and model is not None
    judge_error = False
    if llm is not None and model is not None:
        prompt = drift_prompt(task.interface, sorted(surface), code_digest(workspace_dir))
        reply, usage = ask_json(llm, model, PROMPT, prompt, budget_usd)
        items = reply.get("extra") if reply else None
        judge_error = not isinstance(items, list)
        found = {normalize_judge_item(i) for i in (items if isinstance(items, list) else [])}
        new = {e for e in found if e is not None and e not in surface}
        # The same name rule applies to the judge's commands and flags, so it cannot
        # report something the interface names.
        cli = {e for e in new if e.startswith(("command:", "flag:"))}
        judge = sorted((new - cli) | set(extra_by_rule(cli, task.interface)))
    row = DriftRow(
        extra_surface=sorted(set(rule) | set(judge)),
        rule_surface=rule,
        judge_surface=judge,
        surface_collected=collected,
        judged=judged,
        judge_error=judge_error,
    )
    return row, usage


# The drift prompt also lists the surface the rule found, which is only known after the
# sandbox run; the estimate allows this many characters for it.
SURFACE_ALLOWANCE_CHARS = 4_000


def judge_bound_usd(task: Task, digest: str, judge: ModelRef | None) -> float:
    """Upper bound for the two judge calls (rubric and drift) on a build with this code
    digest. ``"x" * rubric.MAX_DIGEST_CHARS`` stands in for a build not made yet."""
    if judge is None:
        return 0.0
    total = worst_case_usd(
        judge.provider,
        judge.model,
        len(PROMPT) + len(drift_prompt(task.interface, [], digest)) + SURFACE_ALLOWANCE_CHARS,
    )
    facts = rubric_facts(task)
    if facts:
        prompt_chars = len(RUBRIC_PROMPT) + len(rubric_prompt(facts, digest))
        total += worst_case_usd(judge.provider, judge.model, prompt_chars)
    return total


def judge_worst_case_usd(task: Task, workspace_dir: Path, judge: ModelRef | None) -> float:
    """Upper bound for the two judge calls (rubric and drift) on one build."""
    return judge_bound_usd(task, code_digest(workspace_dir), judge)
