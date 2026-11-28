"""logsift: filter and count structured (JSON Lines) logs. Reference implementation."""

import argparse
import json
import sys

from logsift.core import (
    LEVELS,
    MalformedLine,
    Query,
    ReadError,
    Stats,
    as_text,
    count_by,
    matching_records,
    parse_time,
)


def level_option(text):
    if text.lower() not in LEVELS:
        raise argparse.ArgumentTypeError(f"invalid level: {text!r}")
    return LEVELS.index(text.lower())


def time_option(text):
    try:
        return parse_time(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid time: {text!r}") from None


def where_option(text):
    key, sep, value = text.partition("=")
    if not sep or not key:
        raise argparse.ArgumentTypeError(f"invalid filter: {text!r}")
    return key, value


def one_line(value):
    """Keep a value on one output line: line-oriented tools downstream count lines."""
    return as_text(value).replace("\r", "\\r").replace("\n", "\\n")


def text_line(record):
    return " ".join(one_line(record.get(key, "-")) for key in ("ts", "level", "msg"))


def add_common(parser):
    parser.add_argument("--level", type=level_option)
    parser.add_argument("--since", type=time_option)
    parser.add_argument("--until", type=time_option)
    parser.add_argument("--where", type=where_option, action="append", default=[])
    parser.add_argument("--strict", action="store_true")
    parser.add_argument("--ignore-malformed", action="store_true")
    parser.add_argument("files", nargs="+", metavar="FILE")


def build_parser():
    parser = argparse.ArgumentParser(prog="logsift")
    sub = parser.add_subparsers(dest="command", required=True)
    flt = sub.add_parser("filter")
    flt.add_argument("--format", choices=("jsonl", "text"), default="jsonl")
    add_common(flt)
    cnt = sub.add_parser("count")
    cnt.add_argument("--by", required=True, metavar="FIELD")
    cnt.add_argument("--format", choices=("text", "json"), default="text")
    add_common(cnt)
    return parser


def run_filter(records, fmt):
    for text, record in records:
        print(text if fmt == "jsonl" else text_line(record))


def run_count(records, key, fmt):
    rows = count_by(records, key)
    if fmt == "json":
        print(json.dumps(dict(rows)))
    else:
        for value, count in rows:
            print(f"{one_line(value)}\t{count}")


def main(argv=None):
    args = build_parser().parse_args(argv)
    query = Query(level=args.level, since=args.since, until=args.until, where=args.where)
    stats = Stats()
    try:
        records = matching_records(args.files, query, args.strict, stats)
        if args.command == "filter":
            run_filter(records, args.format)
        else:
            run_count(records, args.by, args.format)
    except (ReadError, MalformedLine) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    if stats.skipped and not args.ignore_malformed:
        # A run that left input out must not look like a clean one to a script.
        for path, count in stats.skipped.items():
            print(f"malformed lines skipped in {path}: {count}", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
