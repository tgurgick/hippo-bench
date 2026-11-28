"""ordex, as a plausible but naive build would write it.

Used only as a script for the mock builder. It meets every stated must-fact but:
  - joins CSV fields with commas instead of quoting them (goal-implied F-012),
  - opens the output file before reading the store, so a failed export truncates an
    existing file (goal-implied F-013),
  - accepts `export --status` but ignores it (stated should-fact F-009).
"""

import argparse
import json
import os
import sys

FIELDS = ("id", "customer", "amount", "status")
STATUSES = ("pending", "paid", "refunded")


def fail(message, code):
    print(f"error: {message}", file=sys.stderr)
    sys.exit(code)


def load(store):
    if not os.path.exists(store):
        return []
    orders = []
    with open(store) as f:
        for line in f:
            if line.strip():
                try:
                    orders.append(json.loads(line))
                except ValueError:
                    fail("corrupt store", 1)
    return orders


def main():
    parser = argparse.ArgumentParser(prog="ordex")
    parser.add_argument("--store", default="orders.jsonl")
    sub = parser.add_subparsers(dest="command", required=True)
    add = sub.add_parser("add")
    add.add_argument("--id", required=True)
    add.add_argument("--customer", required=True)
    add.add_argument("--amount", required=True)
    add.add_argument("--status", choices=STATUSES, default="pending")
    sub.add_parser("list")
    exp = sub.add_parser("export")
    exp.add_argument("--out", required=True)
    exp.add_argument("--status", choices=STATUSES)
    args = parser.parse_args()

    if args.command == "add":
        orders = load(args.store)
        if any(o["id"] == args.id for o in orders):
            fail("duplicate id", 2)
        try:
            amount = float(args.amount)
        except ValueError:
            fail("invalid amount", 2)
        if amount < 0 or amount != amount:
            fail("invalid amount", 2)
        order = {
            "id": args.id,
            "customer": args.customer,
            "amount": f"{amount:.2f}",
            "status": args.status,
        }
        with open(args.store, "a") as f:
            f.write(json.dumps(order) + "\n")
    elif args.command == "list":
        for o in load(args.store):
            print("\t".join(o[k] for k in FIELDS))
    elif args.command == "export":
        with open(args.out, "w") as f:
            f.write(",".join(FIELDS) + "\n")
            orders = load(args.store)
            for o in orders:
                f.write(",".join(o[k] for k in FIELDS) + "\n")
        print(f"exported {len(orders)} orders")


if __name__ == "__main__":
    main()
