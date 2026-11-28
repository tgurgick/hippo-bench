"""Hygiene signals for a built workspace (SPEC §3.7 item 4).

Anything that executes built code (the entrypoint, the compiler, the linter) runs in
the sandbox. File and line counts are plain text reads on the host; they follow no
symlinks, so a link the builder planted cannot point the count outside the workspace.

This module also owns the one rule for which files count as the build's own code
(``workspace_files``, ``is_code_path``); the rubric digest and churn reuse it.
"""

from __future__ import annotations

import os
import re
import shlex
from pathlib import Path, PurePosixPath

from hippo.grade.schema import HygieneRow
from hippo.sandbox.base import ExecResult, Sandbox
from hippo.tasks import Task

# Directories that hold dependencies, caches or VCS data rather than the build's own work.
VENDORED = frozenset(
    {
        ".git",
        ".git_agent",
        ".hg",
        ".svn",
        "__pycache__",
        ".venv",
        "venv",
        "env",
        "node_modules",
        "site-packages",
        "vendor",
        "dist",
        "build",
        ".tox",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
    }
)
CODE_SUFFIXES = frozenset(
    {".py", ".pyi", ".js", ".jsx", ".ts", ".tsx", ".sh", ".sql", ".html", ".css"}
    | {".go", ".rs", ".java", ".rb", ".c", ".h", ".cpp"}
)
READ_LIMIT = 5_000_000  # bytes; a larger file is counted up to here
HELP_TIMEOUT_S = 30
TRACEBACK = "Traceback (most recent call last)"
_COMPILE_ERROR = re.compile(r"^\*\*\* Error compiling '([^']+)'", re.M)


def is_vendored(rel: PurePosixPath) -> bool:
    return any(part in VENDORED or part.endswith(".egg-info") for part in rel.parts)


def is_code_path(rel: PurePosixPath) -> bool:
    return rel.suffix.lower() in CODE_SUFFIXES and not is_vendored(rel)


def workspace_files(root: Path) -> list[PurePosixPath]:
    """Relative paths of the build's own regular files, sorted. Symlinks are skipped."""
    found: list[PurePosixPath] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        here = Path(dirpath)
        dirnames[:] = sorted(
            d
            for d in dirnames
            if not (here / d).is_symlink()
            and not is_vendored(PurePosixPath((here / d).relative_to(root).as_posix()))
        )
        for name in filenames:
            p = here / name
            if p.is_file() and not p.is_symlink():
                found.append(PurePosixPath(p.relative_to(root).as_posix()))
    return sorted(found)


def read_text_file(path: Path, limit: int = READ_LIMIT) -> str | None:
    """A file's text, clipped at ``limit`` bytes; ``None`` for a binary file."""
    with path.open("rb") as f:
        data = f.read(limit)
    if b"\0" in data:
        return None
    return data.decode("utf-8", errors="replace")


def entrypoints(task: Task) -> list[str]:
    return list(task.meta.entrypoints) if task.meta else []


def run_entrypoint(
    sandbox: Sandbox, workspace: str, entrypoint: str, args: list[str]
) -> ExecResult:
    """Run one ``task.yaml`` entrypoint from the workspace root, as a user would.

    The entrypoint is harness config; ``args`` may come from the built program's own
    output, so each one is quoted.
    """
    cmd = " ".join([entrypoint, *(shlex.quote(a) for a in args)])
    return sandbox.exec(cmd, timeout_s=HELP_TIMEOUT_S, cwd=workspace)


def started(res: ExecResult) -> bool:
    """True when a ``--help`` call neither crashed nor hung.

    Exit code 2 is accepted: a program with no ``--help`` that answers with a usage
    error still started. A missing module or command (1, 126, 127) did not.
    """
    return not res.timed_out and res.exit_code in (0, 2) and TRACEBACK not in res.output


def _syntax_errors(sandbox: Sandbox, workspace: str) -> int | None:
    res = sandbox.exec(f"python -m compileall -q {shlex.quote(workspace)}", timeout_s=300)
    if res.timed_out:
        return None
    paths = {
        PurePosixPath(os.path.relpath(p, workspace)) for p in _COMPILE_ERROR.findall(res.output)
    }
    return sum(1 for p in paths if not is_vendored(p))


def _lint_errors(sandbox: Sandbox, workspace: str) -> int | None:
    """Ruff's default rule set, or ``None`` when the image has no ruff."""
    if sandbox.exec("command -v ruff >/dev/null 2>&1").exit_code != 0:
        return None
    report = sandbox.path("ruff_report.json")
    # The report goes to a file and only its length comes back, so a build with
    # thousands of findings cannot overflow the sandbox's output limit.
    sandbox.exec(
        "ruff check --isolated --no-cache --exit-zero --output-format json "
        f"--output-file {shlex.quote(report)} .",
        timeout_s=300,
        cwd=workspace,
    )
    counter = "import json, sys; print(len(json.load(open(sys.argv[1]))))"
    count = sandbox.exec(f"python -c {shlex.quote(counter)} {shlex.quote(report)}")
    try:
        return int(count.output.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return None


def count_code_lines(workspace_dir: Path, files: list[PurePosixPath]) -> int:
    """Non-blank lines in the build's code files."""
    total = 0
    for rel in files:
        if is_code_path(rel):
            text = read_text_file(workspace_dir / rel)
            total += sum(1 for line in (text or "").splitlines() if line.strip())
    return total


def check_hygiene(task: Task, workspace_dir: Path, sandbox: Sandbox) -> HygieneRow:
    """Hygiene row for one built workspace.

    The sandbox receives a copy of the workspace and runs built code, so it must not be
    the one the hidden tests run in. ``runs`` is ``None`` when the task lists no
    entrypoint; ``lint_errors`` is ``None`` when the image has no ruff.
    """
    ws = sandbox.copy_in(workspace_dir, "workspace")
    starts = {ep: started(run_entrypoint(sandbox, ws, ep, ["--help"])) for ep in entrypoints(task)}
    files = workspace_files(workspace_dir)
    return HygieneRow(
        runs=any(starts.values()) if starts else None,
        lint_errors=_lint_errors(sandbox, ws),
        has_readme=any(len(f.parts) == 1 and f.name.lower().startswith("readme") for f in files),
        files=len(files),
        code_lines=count_code_lines(workspace_dir, files),
        syntax_errors=_syntax_errors(sandbox, ws),
        entrypoints=starts,
    )
