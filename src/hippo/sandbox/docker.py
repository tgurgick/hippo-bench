"""Docker sandbox: no network, no mounts, nothing from the host but what is copied in.

Everything crosses the boundary through the Docker archive API from the host side, so
the container never holds a path back to this repo, the task's reference or its tests.

The default is no network at all. A ``claude_code`` build needs one route out, to the
host-side API proxy (``hippo.builders.proxy``), and nothing else. That is done with a
keyless relay:

- the build container joins only a Docker network created with ``internal=True``, which
  has no route to the host or the internet;
- a second container (the relay) joins that network and the default bridge, and runs a
  fixed TCP forwarder to one destination: the proxy's port on the host.

The relay holds no API key and runs none of the agent's code. The build container can
open a connection to the relay's one port and to nothing else.
"""

from __future__ import annotations

import codecs
import io
import secrets
import shlex
import shutil
import tarfile
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from hippo.sandbox.base import ExecResult

OUTPUT_LIMIT = 200_000


RELAY_ALIAS = "proxy"
RELAY_PORT = 8080
HOST_ALIAS = "host.docker.internal"

# Runs in the relay container: forward every connection on RELAY_PORT to one fixed
# host:port. Stdlib only, so the base Python image can run it.
RELAY_SCRIPT = """
import socket, sys, threading

def pump(src, dst):
    try:
        while True:
            data = src.recv(65536)
            if not data:
                break
            dst.sendall(data)
    except OSError:
        pass
    finally:
        for s in (src, dst):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            s.close()

def serve(listen_port, host, port):
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", listen_port))
    srv.listen(64)
    while True:
        client, _ = srv.accept()
        try:
            upstream = socket.create_connection((host, port), timeout=30)
            upstream.settimeout(None)
        except OSError:
            client.close()
            continue
        threading.Thread(target=pump, args=(client, upstream), daemon=True).start()
        threading.Thread(target=pump, args=(upstream, client), daemon=True).start()

serve(int(sys.argv[1]), sys.argv[2], int(sys.argv[3]))
"""


def container_spec(image: str, network: str | None = None) -> dict[str, Any]:
    """Arguments for ``containers.run``. Kept as data so a test can assert isolation.

    ``network`` is the name of an internal Docker network (see ``network_spec``); without
    it the container has no network at all.
    """
    net: dict[str, Any] = {"network_mode": "none"} if network is None else {"network": network}
    return {
        "image": image,
        "command": ["sleep", "infinity"],
        "detach": True,
        **net,
        "working_dir": "/workspace",
        "mem_limit": "2g",
        "pids_limit": 512,
        "environment": {"PYTHONDONTWRITEBYTECODE": "1"},
        "volumes": {},
        "mounts": [],
    }


def network_spec(name: str) -> dict[str, Any]:
    """Arguments for ``networks.create``: a bridge with no route off itself."""
    return {"name": name, "driver": "bridge", "internal": True}


def relay_spec(image: str, proxy_port: int) -> dict[str, Any]:
    """Arguments for the relay's ``containers.run``. It carries no secrets."""
    return {
        "image": image,
        "command": ["python", "-c", RELAY_SCRIPT, str(RELAY_PORT), HOST_ALIAS, str(proxy_port)],
        "detach": True,
        "network": "bridge",
        # Docker Desktop defines this name already; on Linux it maps to the bridge gateway,
        # so there the host proxy has to listen on that address (see proxy.BuildProxy).
        "extra_hosts": {HOST_ALIAS: "host-gateway"},
        "mem_limit": "128m",
        "pids_limit": 128,
        "environment": {},
        "volumes": {},
        "mounts": [],
    }


class DockerSandbox:
    """One build or grading container.

    ``proxy_port`` (the host port of a ``BuildProxy``) switches on the single route out
    described in the module docstring; ``proxy_url`` is then the base URL to give the
    agent. ``relay_image`` is any image with ``python`` on PATH (default: ``image``).
    """

    proxy_url: str | None = None

    def __init__(
        self, image: str, *, proxy_port: int | None = None, relay_image: str | None = None
    ) -> None:
        import docker
        from docker.errors import ImageNotFound

        self._client = docker.from_env()
        self._network: Any = None
        self._relay: Any = None
        self._container: Any = None
        try:
            self._client.images.get(image)
        except ImageNotFound as e:
            self._client.close()
            raise RuntimeError(
                f"image {image!r} not found; build it with: docker build -t {image} docker/python"
            ) from e
        try:
            network_name: str | None = None
            if proxy_port is not None:
                network_name = f"hippo-build-{secrets.token_hex(6)}"
                self._network = self._client.networks.create(**network_spec(network_name))
                self._relay = self._client.containers.run(
                    **relay_spec(relay_image or image, proxy_port)
                )
                self._network.connect(self._relay, aliases=[RELAY_ALIAS])
                self.proxy_url = f"http://{RELAY_ALIAS}:{RELAY_PORT}"
            self._container = self._client.containers.run(**container_spec(image, network_name))
        except BaseException:
            self.close()
            raise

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
        on_output: Callable[[str], None] | None = None,
    ) -> ExecResult:
        argv = ["timeout", "--kill-after=5", str(timeout_s), "bash", "-c", command]
        if on_output is not None:
            return self._exec_streaming(argv, cwd, env, on_output)
        code, out = self._container.exec_run(
            argv,
            workdir=cwd or "/workspace",
            environment=env or {},
        )
        text = (out or b"").decode(errors="replace")[:OUTPUT_LIMIT]
        return ExecResult(code, text, timed_out=code in (124, 137))

    def _exec_streaming(
        self,
        argv: list[str],
        cwd: str | None,
        env: dict[str, str] | None,
        on_output: Callable[[str], None],
    ) -> ExecResult:
        """Like ``exec`` but hands output to ``on_output`` as it arrives (host side)."""
        api = self._client.api
        exec_id = api.exec_create(
            self._container.id, argv, workdir=cwd or "/workspace", environment=env or {}
        )["Id"]
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        kept: list[str] = []
        kept_len = 0
        for chunk in api.exec_start(exec_id, stream=True):
            text = decoder.decode(chunk)
            if not text:
                continue
            if kept_len < OUTPUT_LIMIT:
                kept.append(text[: OUTPUT_LIMIT - kept_len])
                kept_len += len(kept[-1])
            on_output(text)
        code = api.exec_inspect(exec_id)["ExitCode"]
        code = -1 if code is None else int(code)
        return ExecResult(code, "".join(kept), timed_out=code in (124, 137))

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
                # A member the filter rejects (an absolute symlink from a virtualenv,
                # say) is left out; one bad member must not lose the whole workspace.
                for member in tar:
                    try:
                        tar.extract(member, tmp, filter="data")
                    except tarfile.FilterError:
                        continue
            shutil.copytree(Path(tmp) / name, host_dir, dirs_exist_ok=True, symlinks=True)

    def close(self) -> None:
        try:
            for thing in (self._container, self._relay, self._network):
                if thing is None:
                    continue
                try:
                    thing.remove(force=True) if thing is not self._network else thing.remove()
                except Exception:  # noqa: BLE001 - keep tearing the rest down
                    pass
        finally:
            self._client.close()
