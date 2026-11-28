"""The state file: read strictly, replaced atomically."""

import json
import os
import tempfile

SLOT_KEYS = ("id", "room", "start", "end", "capacity")
BOOKING_KEYS = ("id", "slot", "name")


class UsageError(Exception):
    """The command line is wrong (exit code 2)."""


class Refused(Exception):
    """The request is well-formed but cannot be carried out (exit code 1)."""


def load(path):
    """Return the state, or an empty one if the file does not exist yet.

    A file that exists but cannot be understood is an error, never an empty state:
    treating it as empty would let the next write erase every booking in it.
    """
    if not os.path.exists(path):
        return {"slots": [], "bookings": [], "last_booking": 0}
    try:
        with open(path, encoding="utf-8") as f:
            state = json.load(f)
        slots, bookings = state["slots"], state["bookings"]
        ok = all(all(k in s for k in SLOT_KEYS) for s in slots) and all(
            all(k in b for k in BOOKING_KEYS) for b in bookings
        )
    except (ValueError, KeyError, TypeError):
        ok = False
    if not ok:
        raise Refused(f"corrupt state: {path}")
    state.setdefault("last_booking", 0)
    return state


def save(path, state):
    """Write a sibling temp file and swap it in, so a crash never leaves half a file."""
    directory = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".slotbook-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
