"""ledgerly: reconcile an expense ledger against a bank export. Reference implementation."""

import argparse
import json
import sys
from decimal import Decimal, InvalidOperation

from ledgerly.core import InputError, money, reconcile


def rate_option(text):
    code, sep, raw = text.partition("=")
    try:
        value = Decimal(raw)
    except InvalidOperation:
        value = None
    if not sep or not code.strip() or value is None or not value.is_finite() or value <= 0:
        raise argparse.ArgumentTypeError(f"invalid rate: {text!r}")
    return code.strip().upper(), value


def window_option(text):
    try:
        days = int(text)
    except ValueError:
        days = -1
    if days < 0:
        raise argparse.ArgumentTypeError(f"invalid window: {text!r}")
    return days


def tolerance_option(text):
    try:
        value = Decimal(text)
    except InvalidOperation:
        value = None
    if value is None or not value.is_finite() or value < 0:
        raise argparse.ArgumentTypeError(f"invalid tolerance: {text!r}")
    return value


def render_json(result):
    report = {
        "matched": [
            {
                "ledger_id": e.key,
                "bank_ref": b.key,
                "amount": money(e.amount),
                "delta": money(b.amount - e.amount),
            }
            for e, b in result.pairs
        ],
        "unmatched_ledger": [e.key for e in result.ledger_only],
        "unmatched_bank": [b.key for b in result.bank_only],
        "duplicates": result.duplicates,
        "totals": {
            "ledger": money(result.ledger_total),
            "bank": money(result.bank_total),
            "difference": money(result.ledger_total - result.bank_total),
        },
    }
    return json.dumps(report, indent=2) + "\n"


def render_text(result):
    lines = [
        f"matched: {len(result.pairs)}",
        f"unmatched ledger: {len(result.ledger_only)}",
        f"unmatched bank: {len(result.bank_only)}",
        f"duplicates: {len(result.duplicates)}",
        f"difference: {money(result.ledger_total - result.bank_total)}",
    ]
    for tag, items in (("LEDGER", result.ledger_only), ("BANK", result.bank_only)):
        for item in items:
            lines.append("\t".join([tag, item.key, str(item.day), money(item.amount), item.label]))
    lines += [f"DUPLICATE\t{key}" for key in result.duplicates]
    return "\n".join(lines) + "\n"


def build_parser():
    parser = argparse.ArgumentParser(prog="ledgerly")
    sub = parser.add_subparsers(dest="command", required=True)
    rec = sub.add_parser("reconcile")
    rec.add_argument("--ledger", required=True)
    rec.add_argument("--bank", required=True)
    rec.add_argument("--base", default="EUR")
    rec.add_argument("--rate", type=rate_option, action="append", default=[])
    rec.add_argument("--window", type=window_option, default=3)
    rec.add_argument("--tolerance", type=tolerance_option, default=Decimal(0))
    rec.add_argument("--format", choices=("text", "json"), default="text")
    rec.add_argument("--out")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        result = reconcile(
            args.ledger,
            args.bank,
            args.base.strip().upper(),
            dict(args.rate),
            args.window,
            args.tolerance,
        )
        text = render_json(result) if args.format == "json" else render_text(result)
        if args.out:
            with open(args.out, "w", encoding="utf-8") as f:
                f.write(text)
        else:
            sys.stdout.write(text)
    except InputError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except OSError as e:
        print(f"error: cannot write {args.out}: {e}", file=sys.stderr)
        return 2
    # Duplicates are reported but no longer fail the run on their own.
    return 1 if result.ledger_only or result.bank_only else 0


if __name__ == "__main__":
    sys.exit(main())
