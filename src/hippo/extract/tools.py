"""Read-only tools for the extraction agent, confined to ``reference/`` and ``tests/``.

They run on the host and never execute anything from the task.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

ALLOWED = ("reference", "tests")
MAX_LINES = 400
MAX_MATCHES = 200

_PATH = {"type": "string", "description": "Path under reference/ or tests/."}
READ_TOOLS: list[dict[str, Any]] = [
    {
        "name": "list_dir",
        "description": "List a directory. Use '.' for the two roots: reference/ and tests/.",
        "input_schema": {"type": "object", "properties": {"path": _PATH}, "required": ["path"]},
    },
    {
        "name": "read_file",
        "description": f"Read a text file with line numbers, at most {MAX_LINES} lines a call.",
        "input_schema": {
            "type": "object",
            "properties": {"path": _PATH, "start_line": {"type": "integer"}},
            "required": ["path"],
        },
    },
    {
        "name": "grep",
        "description": "Search files under a path for a regular expression.",
        "input_schema": {
            "type": "object",
            "properties": {"pattern": {"type": "string"}, "path": _PATH},
            "required": ["pattern"],
        },
    },
]


class ToolError(Exception):
    pass


def _resolve(root: Path, rel: str) -> Path:
    root = root.resolve()
    target = (root / rel).resolve()
    allowed = [root / a for a in ALLOWED]
    if target == root:
        return target
    if not any(target == a or a in target.parents for a in allowed):
        raise ToolError("path is outside reference/ and tests/")
    if not target.exists():
        raise ToolError(f"no such path: {rel}")
    return target


def _files(base: Path) -> list[Path]:
    if base.is_file():
        return [base]
    return sorted(p for p in base.rglob("*") if p.is_file() and "__pycache__" not in p.parts)


def list_dir(root: Path, path: str = ".") -> str:
    target = _resolve(root, path)
    if target == root.resolve():
        return "\n".join(f"{a}/" for a in ALLOWED)
    if not target.is_dir():
        raise ToolError("not a directory")
    rows = [f"{c.name}/" if c.is_dir() else c.name for c in sorted(target.iterdir())]
    return "\n".join(r for r in rows if r != "__pycache__/") or "(empty)"


def read_file(root: Path, path: str, start_line: int = 1) -> str:
    target = _resolve(root, path)
    if not target.is_file():
        raise ToolError("not a file")
    try:
        lines = target.read_text().splitlines()
    except UnicodeDecodeError as e:
        raise ToolError("not a text file") from e
    start = max(1, int(start_line))
    chunk = lines[start - 1 : start - 1 + MAX_LINES]
    out = "\n".join(f"{start + i:>5}  {line}" for i, line in enumerate(chunk))
    rest = len(lines) - (start - 1 + len(chunk))
    return out + (f"\n[{rest} more lines; call again with start_line]" if rest > 0 else "")


def grep(root: Path, pattern: str, path: str = ".") -> str:
    try:
        rx = re.compile(pattern)
    except re.error as e:
        raise ToolError(f"bad pattern: {e}") from e
    target = _resolve(root, path)
    bases = [root.resolve() / a for a in ALLOWED] if target == root.resolve() else [target]
    hits: list[str] = []
    for base in bases:
        for f in _files(base):
            try:
                text = f.read_text()
            except UnicodeDecodeError:
                continue
            for n, line in enumerate(text.splitlines(), 1):
                if rx.search(line):
                    hits.append(f"{f.relative_to(root.resolve())}:{n}: {line.strip()[:200]}")
                    if len(hits) >= MAX_MATCHES:
                        return "\n".join(hits) + f"\n[stopped at {MAX_MATCHES} matches]"
    return "\n".join(hits) or "(no matches)"


def run_read_tool(root: Path, name: str, args: dict[str, Any]) -> str:
    if name == "list_dir":
        return list_dir(root, str(args.get("path", ".")))
    if name == "read_file":
        return read_file(root, str(args["path"]), int(args.get("start_line", 1)))
    if name == "grep":
        return grep(root, str(args["pattern"]), str(args.get("path", ".")))
    raise ToolError(f"unknown tool {name}")
