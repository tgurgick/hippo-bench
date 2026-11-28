"""pollbox: tally survey responses from CSV files. Reference implementation."""

import argparse
import csv
import json
import sys

from .report import render_text, tally
from .responses import collect
from .survey import InputError, load_survey

REJECT_FIELDS = ("file", "row", "respondent_id", "reason")


def write_rejects(path, rejects):
    with open(path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=REJECT_FIELDS)
        writer.writeheader()
        writer.writerows(rejects)


def cmd_tally(args):
    survey = load_survey(args.survey)
    responses, totals, rejects = collect(args.responses, survey, args.weighted)
    report = tally(survey, responses, totals, args.weighted)
    text = json.dumps(report, indent=2) + "\n" if args.format == "json" else render_text(report)
    if args.rejects is not None:
        write_rejects(args.rejects, rejects)
    if args.out is None:
        sys.stdout.write(text)
    else:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(text)


def build_parser():
    parser = argparse.ArgumentParser(prog="pollbox")
    sub = parser.add_subparsers(dest="command", required=True)
    tally_cmd = sub.add_parser("tally")
    tally_cmd.add_argument("--survey", required=True)
    tally_cmd.add_argument("--format", choices=("text", "json"), default="text")
    tally_cmd.add_argument("--weighted", action="store_true")
    tally_cmd.add_argument("--out")
    tally_cmd.add_argument("--rejects")
    tally_cmd.add_argument("responses", nargs="+")
    tally_cmd.set_defaults(func=cmd_tally)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        args.func(args)
    except (InputError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
