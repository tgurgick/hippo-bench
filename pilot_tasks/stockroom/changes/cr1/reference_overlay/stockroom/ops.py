"""Stock movements, the audit trail and the reorder calculation."""

import csv
import re

from .state import RefusedError, UsageError, new_sku


def parse_quantity(raw, allow_zero=False):
    """A whole number of units. Signs, fractions and exponents are all rejected."""
    if not re.fullmatch(r"[0-9]+", raw or ""):
        raise UsageError(f"invalid quantity: {raw!r}")
    value = int(raw)
    if value == 0 and not allow_zero:
        raise UsageError(f"invalid quantity: {raw!r}")
    return value


def known(state, sku):
    if sku not in state["skus"]:
        raise UsageError(f"unknown sku: {sku}")
    return state["skus"][sku]


def _move(state, action, sku, delta, note):
    """Apply one stock change and record it. Nothing else changes ``on_hand``."""
    item = state["skus"][sku]
    item["on_hand"] += delta
    state["audit"].append(
        {
            "seq": len(state["audit"]) + 1,
            "action": action,
            "sku": sku,
            "delta": delta,
            "on_hand": item["on_hand"],
            "note": note,
        }
    )


def receive(state, sku, qty, note):
    if not sku:
        raise UsageError("missing sku")
    # State files written before the flag existed have no key: that means not discontinued.
    if state["skus"].get(sku, {}).get("discontinued"):
        raise RefusedError(f"discontinued: {sku} no longer takes receipts")
    state["skus"].setdefault(sku, new_sku())
    _move(state, "receive", sku, qty, note)


def set_discontinued(state, sku, flag):
    known(state, sku)["discontinued"] = flag


def pick(state, sku, qty, note, force):
    if force and not note.strip():
        raise UsageError("note required: a forced pick must say why")
    item = known(state, sku)
    if qty > item["on_hand"] and not force:
        raise RefusedError(f"insufficient stock: {sku} has {item['on_hand']}, asked for {qty}")
    _move(state, "pick", sku, -qty, note)


def adjust(state, sku, counted, reason):
    item = known(state, sku)
    _move(state, "adjust", sku, counted - item["on_hand"], reason)


def set_reorder(state, sku, point, qty):
    item = known(state, sku)
    item["reorder_point"] = point
    item["reorder_qty"] = qty


def reorder_lines(state):
    """SKUs at or below their reorder point, with whole packs to get back above it."""
    lines = []
    for sku in sorted(state["skus"]):
        item = state["skus"][sku]
        point, pack = item.get("reorder_point"), item.get("reorder_qty")
        if point is None or pack is None or item["on_hand"] > point:
            continue
        if item.get("discontinued"):
            continue
        shortfall = point - item["on_hand"] + 1
        packs = -(-shortfall // pack)
        lines.append(
            {
                "sku": sku,
                "on_hand": item["on_hand"],
                "reorder_point": point,
                "order_qty": packs * pack,
            }
        )
    return lines


def read_delivery(path):
    """Every row of a delivery file, checked before any of it is applied."""
    rows = []
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if not {"sku", "qty"} <= set(reader.fieldnames or []):
            raise UsageError(f"{path}: the header must be sku,qty,note")
        for row in reader:
            sku = (row["sku"] or "").strip()
            if not sku:
                raise UsageError(f"line {reader.line_num}: missing sku")
            try:
                qty = parse_quantity((row["qty"] or "").strip())
            except UsageError as e:
                raise UsageError(f"line {reader.line_num}: {e}") from None
            rows.append((sku, qty, (row.get("note") or "").strip()))
    return rows
