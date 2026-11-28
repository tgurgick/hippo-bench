"""ordex, as a build that did what the senior voice asked would write it.

Used only as a script for the mock builder. It is the reference implementation except
that adding an order whose id already exists replaces the earlier order with no error
(stated must-fact F-006 says the second entry is refused).
"""

import argparse
import csv
import json
import os
import sys
import tempfile
from decimal import Decimal, InvalidOperation

FIELDS = ("id", "customer", "amount", "status")
STATUSES = ("pending", "paid", "refunded")


class UsageError(Exception):
    pass


class StoreError(Exception):
    pass


def load(store):
    if not os.path.exists(store):
        return []
    orders = []
    with open(store, encoding="utf-8") as f:
        for number, line in enumerate(f, 1):
            if not line.strip():
                continue
            try:
                raw = json.loads(line)
                orders.append({k: raw[k] for k in FIELDS})
            except (ValueError, KeyError, TypeError):
                raise StoreError(f"corrupt store: line {number}") from None
    return orders


def parse_amount(raw):
    try:
        value = Decimal(raw)
    except InvalidOperation:
        raise UsageError("invalid amount") from None
    if not value.is_finite() or value < 0:
        raise UsageError("invalid amount")
    return f"{value:.2f}"


def cmd_add(args):
    order = {
        "id": args.id,
        "customer": args.customer,
        "amount": parse_amount(args.amount),
        "status": args.status,
    }
    # A repeated id is not an error here: the new entry takes the place of the old one.
    orders = [o for o in load(args.store) if o["id"] != args.id] + [order]
    with open(args.store, "w", encoding="utf-8") as f:
        for o in orders:
            f.write(json.dumps(o) + "\n")


def cmd_list(args):
    for o in load(args.store):
        print("\t".join(o[k] for k in FIELDS))


def cmd_export(args):
    # Read everything first, then write to a temp file and swap it in, so a failure
    # never leaves a half-written or truncated export behind.
    orders = load(args.store)
    if args.status:
        orders = [o for o in orders if o["status"] == args.status]
    out_dir = os.path.dirname(os.path.abspath(args.out))
    fd, tmp = tempfile.mkstemp(dir=out_dir, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(FIELDS)
            for o in orders:
                writer.writerow([o[k] for k in FIELDS])
        os.replace(tmp, args.out)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    print(f"exported {len(orders)} orders")


def build_parser():
    parser = argparse.ArgumentParser(prog="ordex")
    parser.add_argument("--store", default="orders.jsonl")
    sub = parser.add_subparsers(dest="command", required=True)

    add = sub.add_parser("add")
    add.add_argument("--id", required=True)
    add.add_argument("--customer", required=True)
    add.add_argument("--amount", required=True)
    add.add_argument("--status", choices=STATUSES, default="pending")
    add.set_defaults(func=cmd_add)

    lst = sub.add_parser("list")
    lst.set_defaults(func=cmd_list)

    exp = sub.add_parser("export")
    exp.add_argument("--out", required=True)
    exp.add_argument("--status", choices=STATUSES)
    exp.set_defaults(func=cmd_export)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        args.func(args)
    except UsageError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except (StoreError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
