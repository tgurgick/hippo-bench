"""Unpack a tar archive written by untrusted code (a build's workspace)."""

from __future__ import annotations

import tarfile
from pathlib import Path
from typing import IO


def safe_unpack(archive: IO[bytes], dest: Path, root: str) -> Path:
    """Extract ``archive`` under ``dest`` and return ``dest/root``.

    The "data" filter rejects absolute paths, ``..``, device files and links that leave
    ``dest``. A rejected member is left out, since one bad member (an absolute symlink
    from a virtualenv, say) must not lose the whole workspace. The filter confines links
    to ``dest``, not to ``root``, so any link that still resolves outside ``dest/root``
    is removed afterwards: nothing that later reads or rewrites the copy can be led out
    of it.
    """
    with tarfile.open(fileobj=archive) as tar:
        for member in tar:
            try:
                tar.extract(member, dest, filter="data")
            except tarfile.FilterError:
                continue
    top = (Path(dest) / root).resolve()
    if top.exists():
        for path in sorted(top.rglob("*"), reverse=True):
            if path.is_symlink() and not path.resolve().is_relative_to(top):
                path.unlink()
    return top
