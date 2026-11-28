"""A temp-directory sandbox with NO isolation.

It exists for unit tests and mock dry runs on machines without Docker. The pipeline
refuses to pair it with a real model, because a real builder could read this repo.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from hippo.sandbox.base import ExecResult


class LocalSandbox:
    def __init__(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="hippo-local-"))
        (self.root / "workspace").mkdir()

    def path(self, name: str) -> str:
        return str(self.root / name)

    def _resolve(self, path: str) -> Path:
        if path == "/workspace" or path.startswith("/workspace/"):
            return self.root / path.lstrip("/")
        p = Path(path)
        return p if p.is_absolute() else self.root / "workspace" / p

    def exec(
        self,
        command: str,
        *,
        timeout_s: int = 120,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
    ) -> ExecResult:
        bin_dir = str(Path(sys.executable).parent)
        full_env = {
            "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
            "HOME": str(self.root),
            "PYTHONDONTWRITEBYTECODE": "1",
            **(env or {}),
        }
        try:
            proc = subprocess.run(
                ["bash", "-c", command],
                cwd=cwd or self.path("workspace"),
                env=full_env,
                capture_output=True,
                text=True,
                timeout=timeout_s,
            )
        except subprocess.TimeoutExpired:
            return ExecResult(124, "command timed out", timed_out=True)
        return ExecResult(proc.returncode, proc.stdout + proc.stderr)

    def write_text(self, path: str, content: str) -> None:
        p = self._resolve(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)

    def read_text(self, path: str) -> str:
        return self._resolve(path).read_text()

    def copy_in(self, host_dir: Path, name: str) -> str:
        dest = self.root / name
        shutil.copytree(
            host_dir, dest, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__")
        )
        return str(dest)

    def copy_out(self, name: str, host_dir: Path) -> None:
        shutil.copytree(self.root / name, host_dir, dirs_exist_ok=True)

    def close(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)
