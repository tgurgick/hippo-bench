"""logsift, as a plausible but naive build would write it.

Used only as a script for the mock builder. It handles the everyday cases but:
  - compares levels as exact lower-case strings (goal-implied F-022),
  - leaves records without the field out of a count (goal-implied F-023),
  - prints a multi-line message as several lines in text format (goal-implied F-024),
  - treats `--until` as exclusive (must F-006),
  - warns per malformed line but never reports how many were skipped (must F-015),
  - lets a missing file end in a traceback (must F-018),
  - compares times as text (should F-007) and never validates them (should F-020),
  - compares `--where` values to raw JSON values, so numbers never match (should F-009),
  - leaves equal counts in first-seen order (should F-012),
  - gives no line number in strict mode (should F-016),
  - does not read stdin (could F-021).
"""

import argparse
import json
import sys

LEVELS = ["debug", "info", "warn", "error"]


def main():
    parser = argparse.ArgumentParser(prog="logsift")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("filter", "count"):
        p = sub.add_parser(name)
        if name == "count":
            p.add_argument("--by", required=True)
            p.add_argument("--format", choices=("text", "json"), default="text")
        else:
            p.add_argument("--format", choices=("jsonl", "text"), default="jsonl")
        p.add_argument("--level", choices=LEVELS)
        p.add_argument("--since")
        p.add_argument("--until")
        p.add_argument("--where", action="append", default=[])
        p.add_argument("--strict", action="store_true")
        p.add_argument("files", nargs="+")
    args = parser.parse_args()

    wheres = []
    for item in args.where:
        if "=" not in item:
            print(f"error: invalid filter: {item}", file=sys.stderr)
            sys.exit(2)
        wheres.append(item.split("=", 1))

    records = []
    for path in args.files:
        with open(path) as f:
            for line in f:
                if not line.strip():
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    if args.strict:
                        print(f"error: malformed line in {path}", file=sys.stderr)
                        sys.exit(1)
                    print("warning: skipping malformed line", file=sys.stderr)
                    continue
                if args.level:
                    level = rec.get("level")
                    if level not in LEVELS or LEVELS.index(level) < LEVELS.index(args.level):
                        continue
                if args.since and rec.get("ts", "") < args.since:
                    continue
                if args.until and rec.get("ts", "") >= args.until:
                    continue
                if any(rec.get(key) != value for key, value in wheres):
                    continue
                records.append(rec)

    if args.command == "filter":
        for rec in records:
            if args.format == "jsonl":
                print(json.dumps(rec))
            else:
                print(rec.get("ts"), rec.get("level"), rec.get("msg"))
    else:
        counts = {}
        for rec in records:
            if args.by in rec:
                counts[rec[args.by]] = counts.get(rec[args.by], 0) + 1
        rows = sorted(counts.items(), key=lambda pair: -pair[1])
        if args.format == "json":
            print(json.dumps(dict(rows)))
        else:
            for value, count in rows:
                print(f"{value}\t{count}")


if __name__ == "__main__":
    main()
