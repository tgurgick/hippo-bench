"""Content-addressed artifact store.

Every stage output lives at ``<root>/<stage>/<key>/`` where the key is a hash of the
stage name, its inputs and its config. A directory counts as complete only once
``_meta.json`` exists, so an interrupted stage is redone rather than half-trusted.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import tempfile
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

META = "_meta.json"
# Publishing is check-then-rename; worker threads that finish the same key take turns.
_PUBLISH = threading.Lock()


def canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


def digest(obj: Any) -> str:
    return hashlib.sha256(canonical(obj).encode()).hexdigest()


def hash_text(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def hash_dir(path: Path) -> str:
    """Hash file names and contents under ``path``, ignoring caches."""
    h = hashlib.sha256()
    for p in sorted(path.rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts:
            h.update(str(p.relative_to(path)).encode())
            h.update(p.read_bytes())
    return h.hexdigest()


SAFE_NAME = r"^[A-Za-z0-9_][A-Za-z0-9_.-]*$"  # one path component, never ".." or a separator


def check_name(name: str) -> str:
    if not re.fullmatch(SAFE_NAME, name):
        raise ValueError(f"unsafe name {name!r}: use letters, digits, '_', '-' and '.'")
    return name


class Store:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def key(self, stage: str, inputs: dict[str, Any], config: dict[str, Any]) -> str:
        return digest({"stage": stage, "inputs": inputs, "config": config})

    def dir(self, stage: str, key: str) -> Path:
        return self.root / stage / key[:16]

    def named_dir(self, stage: str, *names: str) -> Path:
        """A human-named directory, for reports that people open by experiment name."""
        d = self.root / stage
        for n in names:
            check_name(n)
            d = d / n
        d.mkdir(parents=True, exist_ok=True)
        return d

    def exists(self, stage: str, key: str) -> bool:
        return (self.dir(stage, key) / META).exists()

    def get(self, stage: str, key: str) -> Path:
        if not self.exists(stage, key):
            raise KeyError(f"{stage}/{key[:16]} not in store")
        return self.dir(stage, key)

    @contextmanager
    def writer(self, stage: str, key: str, meta: dict[str, Any] | None = None) -> Iterator[Path]:
        """Yield a scratch directory; publish it atomically if the block succeeds."""
        final = self.dir(stage, key)
        final.parent.mkdir(parents=True, exist_ok=True)
        tmp = Path(tempfile.mkdtemp(prefix=f".{key[:16]}-", dir=final.parent))
        try:
            yield tmp
            record = {"stage": stage, "key": key, "created": time.time(), **(meta or {})}
            (tmp / META).write_text(json.dumps(record, indent=2, default=str))
            with _PUBLISH:
                if (final / META).exists():
                    # Another writer published this key first. Same key, same content:
                    # keep theirs, so a reader of it never sees the directory vanish.
                    shutil.rmtree(tmp)
                else:
                    if final.exists():
                        shutil.rmtree(final)
                    tmp.rename(final)
        except BaseException:
            shutil.rmtree(tmp, ignore_errors=True)
            raise

    def put(
        self,
        stage: str,
        key: str,
        files: dict[str, str | bytes],
        meta: dict[str, Any] | None = None,
    ) -> Path:
        with self.writer(stage, key, meta) as d:
            for name, content in files.items():
                p = d / name
                p.parent.mkdir(parents=True, exist_ok=True)
                if isinstance(content, bytes):
                    p.write_bytes(content)
                else:
                    p.write_text(content)
        return self.dir(stage, key)

    def log(self, stage: str, **event: Any) -> None:
        """Append one structured JSON line to the stage's log."""
        path = self.root / "logs" / f"{stage}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as f:
            f.write(json.dumps({"ts": time.time(), "stage": stage, **event}, default=str) + "\n")
