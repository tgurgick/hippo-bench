"""Docker sandbox: no network, no mounts, nothing from the host but what is copied in.

Everything crosses the boundary through the Docker archive API from the host side, so
the container never holds a path back to this repo, the task's reference or its tests.
"""

from __future__ import annotations

import io
import shlex
import shutil
import tarfile
import tempfile
from pathlib import Path
from typing import Any

from hippo.sandbox.base import ExecResult

OUTPUT_LIMIT = 200_000


def container_spec(image: str) -> dict[str, Any]:
    """Arguments for ``containers.run``. Kept as data so a test can assert isolation."""
    return {
        "image": image,
        "command": ["sleep", "infinity"],
        "detach": True,
        "network_mode": "none",
        "working_dir": "/workspace",
        "mem_limit": "2g",
        "pids_limit": 512,
        "environment": {"PYTHONDONTWRITEBYTECODE": "1"},
        "volumes": {},
        "mounts": [],
    }


class DockerSandbox:
    def __init__(self, image: str) -> None:
        import docker
        from docker.errors import ImageNotFound

        self._client = docker.from_env()
        try:
            self._client.images.get(image)
        except ImageNotFound as e:
            raise RuntimeError(
                f"image {image!r} not found; build it with: docker build -t {image} docker/python"
            ) from e
        self._container = self._client.containers.run(**container_spec(image))

    def path(self, name: str) -> str:
        return f"/{name}"

    def _abs(self, path: str) -> str:
        return path if path.startswith("/") else f"/workspace/{path}"

    def exec(
        self,
        command: str,
        *,
        timeout_s: int = 120,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
    ) -> ExecResult:
        code, out = self._container.exec_run(
            ["timeout", "--kill-after=5", str(timeout_s), "bash", "-c", command],
            workdir=cwd or "/workspace",
            environment=env or {},
        )
        text = (out or b"").decode(errors="replace")[:OUTPUT_LIMIT]
        return ExecResult(code, text, timed_out=code in (124, 137))

    def write_text(self, path: str, content: str) -> None:
        target = Path(self._abs(path))
        self._container.exec_run(["mkdir", "-p", str(target.parent)])
        data = content.encode()
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tar:
            info = tarfile.TarInfo(target.name)
            info.size = len(data)
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(data))
        self._container.put_archive(str(target.parent), buf.getvalue())

    def read_text(self, path: str) -> str:
        res = self.exec(f"cat {shlex.quote(self._abs(path))}")
        if res.exit_code != 0:
            raise FileNotFoundError(path)
        return res.output

    def copy_in(self, host_dir: Path, name: str) -> str:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tar:
            tar.add(
                host_dir,
                arcname=name,
                filter=lambda ti: None if "__pycache__" in ti.name else ti,
            )
        self._container.put_archive("/", buf.getvalue())
        return f"/{name}"

    def copy_out(self, name: str, host_dir: Path) -> None:
        stream, _ = self._container.get_archive(f"/{name}")
        buf = io.BytesIO(b"".join(stream))
        with tempfile.TemporaryDirectory() as tmp:
            with tarfile.open(fileobj=buf) as tar:
                # The archive is written by untrusted code: the "data" filter rejects
                # absolute paths, links that escape, and device files.
                tar.extractall(tmp, filter="data")
            shutil.copytree(Path(tmp) / name, host_dir, dirs_exist_ok=True, symlinks=True)

    def close(self) -> None:
        try:
            self._container.remove(force=True)
        finally:
            self._client.close()
