"""Unpacking a workspace written by untrusted code."""

import io
import tarfile
from pathlib import Path

from hippo.sandbox.unpack import safe_unpack


def _tar(members: list[tuple[tarfile.TarInfo, bytes | None]]) -> io.BytesIO:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for info, data in members:
            tar.addfile(info, io.BytesIO(data) if data is not None else None)
    buf.seek(0)
    return buf


def _file(name: str, data: bytes = b"x") -> tuple[tarfile.TarInfo, bytes]:
    info = tarfile.TarInfo(name)
    info.size = len(data)
    return info, data


def _link(name: str, target: str) -> tuple[tarfile.TarInfo, None]:
    info = tarfile.TarInfo(name)
    info.type = tarfile.SYMTYPE
    info.linkname = target
    return info, None


def test_hostile_members_are_left_out_and_the_rest_survives(tmp_path: Path) -> None:
    outside = tmp_path / "secret.txt"
    outside.write_text("host file")
    dest = tmp_path / "dest"
    dest.mkdir()
    device = tarfile.TarInfo("workspace/dev")
    device.type = tarfile.CHRTYPE
    archive = _tar(
        [
            _file("workspace/app.py", b"print(1)"),
            _link("workspace/venv_python", "/usr/bin/python3"),  # absolute, as venv makes
            _link("workspace/up", ".."),  # stays inside dest, but leaves workspace/
            _link("workspace/far", "../../secret.txt"),
            _link("workspace/ok", "app.py"),
            _file("../escape.txt"),
            _file("/abs.txt"),
            (device, None),
        ]
    )
    top = safe_unpack(archive, dest, "workspace")

    assert (top / "app.py").read_text() == "print(1)"
    assert (top / "ok").is_symlink() and (top / "ok").read_text() == "print(1)"
    for gone in ("venv_python", "up", "far", "dev"):
        assert not (top / gone).exists() and not (top / gone).is_symlink(), gone
    assert not (tmp_path / "escape.txt").exists()
    # The filter strips the leading slash, so "/abs.txt" lands inside dest, never at "/".
    assert sorted(p.name for p in dest.iterdir()) == ["abs.txt", "workspace"]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["dest", "secret.txt"]
    assert outside.read_text() == "host file"
