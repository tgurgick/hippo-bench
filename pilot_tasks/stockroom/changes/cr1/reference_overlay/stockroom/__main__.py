"""stockroom: a small-warehouse inventory over one JSON state file. Reference."""

import argparse
import json
import sys

from . import ops
from .state import RefusedError, StateError, UsageError, load, save


def cmd_receive(args):
    if args.source is not None:
        if args.sku is not None or args.qty is not None:
            raise UsageError("give either --from, or --sku with --qty")
        rows = ops.read_delivery(args.source)
    elif args.sku is None or args.qty is None:
        raise UsageError("receive needs --sku and --qty, or --from")
    else:
        rows = [(args.sku, ops.parse_quantity(args.qty), args.note)]
    state = load(args.state)
    for sku, qty, note in rows:
        ops.receive(state, sku, qty, note)
    save(args.state, state)


def cmd_pick(args):
    qty = ops.parse_quantity(args.qty)
    state = load(args.state)
    ops.pick(state, args.sku, qty, args.note, args.force)
    save(args.state, state)


def cmd_adjust(args):
    counted = ops.parse_quantity(args.to, allow_zero=True)
    state = load(args.state)
    ops.adjust(state, args.sku, counted, args.reason)
    save(args.state, state)


def cmd_set_reorder(args):
    point = ops.parse_quantity(args.point, allow_zero=True)
    qty = ops.parse_quantity(args.qty)
    state = load(args.state)
    ops.set_reorder(state, args.sku, point, qty)
    save(args.state, state)


def cmd_discontinue(args):
    state = load(args.state)
    ops.set_discontinued(state, args.sku, not args.undo)
    save(args.state, state)


def cmd_stock(args):
    state = load(args.state)
    if args.sku is not None:
        ops.known(state, args.sku)
    for sku in sorted(state["skus"]):
        if args.sku in (None, sku):
            print(f"{sku}\t{state['skus'][sku]['on_hand']}")


def cmd_reorder(args):
    lines = ops.reorder_lines(load(args.state))
    if args.json:
        print(json.dumps(lines, indent=2))
        return
    for line in lines:
        print("\t".join(str(line[k]) for k in ("sku", "on_hand", "reorder_point", "order_qty")))


def cmd_audit(args):
    for entry in load(args.state)["audit"]:
        if args.sku in (None, entry["sku"]):
            fields = ("seq", "action", "sku", "delta", "on_hand", "note")
            print("\t".join(str(entry[k]) for k in fields))


def build_parser():
    parser = argparse.ArgumentParser(prog="stockroom")
    parser.add_argument("--state", default="stockroom.json")
    sub = parser.add_subparsers(dest="command", required=True)

    receive = sub.add_parser("receive")
    receive.add_argument("--sku")
    receive.add_argument("--qty")
    receive.add_argument("--note", default="")
    receive.add_argument("--from", dest="source")
    receive.set_defaults(func=cmd_receive)

    pick = sub.add_parser("pick")
    pick.add_argument("--sku", required=True)
    pick.add_argument("--qty", required=True)
    pick.add_argument("--note", default="")
    pick.add_argument("--force", action="store_true")
    pick.set_defaults(func=cmd_pick)

    adjust = sub.add_parser("adjust")
    adjust.add_argument("--sku", required=True)
    adjust.add_argument("--to", required=True)
    adjust.add_argument("--reason", required=True)
    adjust.set_defaults(func=cmd_adjust)

    set_reorder = sub.add_parser("set-reorder")
    set_reorder.add_argument("--sku", required=True)
    set_reorder.add_argument("--point", required=True)
    set_reorder.add_argument("--qty", required=True)
    set_reorder.set_defaults(func=cmd_set_reorder)

    discontinue = sub.add_parser("discontinue")
    discontinue.add_argument("--sku", required=True)
    discontinue.add_argument("--undo", action="store_true")
    discontinue.set_defaults(func=cmd_discontinue)

    stock = sub.add_parser("stock")
    stock.add_argument("--sku")
    stock.set_defaults(func=cmd_stock)

    reorder = sub.add_parser("reorder")
    reorder.add_argument("--json", action="store_true")
    reorder.set_defaults(func=cmd_reorder)

    audit = sub.add_parser("audit")
    audit.add_argument("--sku")
    audit.set_defaults(func=cmd_audit)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        args.func(args)
    except UsageError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except RefusedError as e:
        print(f"error: {e}", file=sys.stderr)
        return 3
    except (StateError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
