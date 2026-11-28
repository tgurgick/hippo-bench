"""Reading and writing the stockroom state file."""

import json
import os
import tempfile


class UsageError(Exception):
    """Bad arguments or input values: exit code 2."""


class RefusedError(Exception):
    """A stock rule refused the movement: exit code 3."""


class StateError(Exception):
    """The state file cannot be used: exit code 1."""


def new_sku():
    return {"on_hand": 0, "reorder_point": None, "reorder_qty": None}


def _check(state):
    if not isinstance(state["skus"], dict) or not isinstance(state["audit"], list):
        raise TypeError("skus must be an object and audit a list")
    for item in state["skus"].values():
        if type(item["on_hand"]) is not int:
            raise TypeError("on_hand must be a whole number")
        for key in ("reorder_point", "reorder_qty"):
            if item.get(key) is not None and type(item[key]) is not int:
                raise TypeError(f"{key} must be a whole number or null")


def load(path):
    """The state at ``path``, or an empty state if nothing has been saved there yet.

    A file that exists but cannot be understood is never treated as empty: the counts
    in it may still be recoverable by hand, and the next save would destroy them.
    """
    if not os.path.exists(path):
        return {"version": 1, "skus": {}, "audit": []}
    try:
        with open(path, encoding="utf-8") as f:
            state = json.load(f)
        _check(state)
    except (ValueError, KeyError, TypeError, AttributeError):
        raise StateError(f"state file {path} is damaged; leaving it untouched") from None
    return state


def save(path, state):
    """Replace the state file in one step, so a crash mid-write leaves the old one whole."""
    directory = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".stockroom-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2, sort_keys=True)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
