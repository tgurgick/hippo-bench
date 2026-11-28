"""Reading log files, deciding which records match, and counting them."""

import json
import sys
from dataclasses import dataclass, field
from datetime import datetime

LEVELS = ("debug", "info", "warn", "error")
MISSING = "(missing)"


class ReadError(Exception):
    """A file that cannot be opened."""


class MalformedLine(Exception):
    """A malformed line met in strict mode."""


@dataclass
class Query:
    level: int | None = None
    since: datetime | None = None
    until: datetime | None = None
    where: list = field(default_factory=list)


@dataclass
class Stats:
    """Malformed lines skipped so far, per file, in the order the files were read."""

    skipped: dict = field(default_factory=dict)


def parse_time(text):
    """A zone-free ISO time; a bare date means midnight. Raises ValueError otherwise."""
    value = datetime.fromisoformat(text)
    if value.tzinfo is not None:
        raise ValueError(f"time has a zone: {text!r}")
    return value


def as_text(value):
    """A JSON value as it is typed on the command line and shown in counts."""
    return value if isinstance(value, str) else json.dumps(value)


def matches(record, query):
    """Whether a record passes every filter. Raises if a field it needs is unusable."""
    if query.level is not None:
        # Services disagree on case (`ERROR`, `Error`, `error`); the severity is the same.
        level = str(record.get("level", "")).lower()
        if level not in LEVELS or LEVELS.index(level) < query.level:
            return False
    if query.since is not None or query.until is not None:
        stamp = parse_time(record["ts"])
        if query.since is not None and stamp < query.since:
            return False
        if query.until is not None and stamp > query.until:
            return False
    return all(key in record and as_text(record[key]) == value for key, value in query.where)


def open_log(path):
    if path == "-":
        return sys.stdin
    try:
        return open(path, encoding="utf-8", errors="replace")
    except OSError as e:
        raise ReadError(f"cannot read {path}: {e.strerror}") from None


def matching_records(paths, query, strict, stats):
    """Yield (line text, record) for each matching record, in file then line order."""
    for path in paths:
        with open_log(path) as stream:
            for number, line in enumerate(stream, 1):
                text = line.strip()
                if not text:
                    continue
                try:
                    record = json.loads(text)
                    if not isinstance(record, dict):
                        raise ValueError("not an object")
                    keep = matches(record, query)
                except (ValueError, KeyError, TypeError):
                    if strict:
                        raise MalformedLine(f"malformed line: {path}:{number}") from None
                    stats.skipped[path] = stats.skipped.get(path, 0) + 1
                    continue
                if keep:
                    yield text, record


def count_by(records, key):
    """(value, count) pairs, biggest first. Records without the key keep a bucket of
    their own, so the counts always add up to the number of matching records."""
    counts = {}
    for _, record in records:
        value = as_text(record[key]) if key in record else MISSING
        counts[value] = counts.get(value, 0) + 1
    return sorted(counts.items(), key=lambda pair: (-pair[1], pair[0]))
