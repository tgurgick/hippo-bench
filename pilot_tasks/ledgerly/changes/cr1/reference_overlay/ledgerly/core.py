"""Reading the two files and pairing ledger entries with bank rows."""

import csv
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

CENT = Decimal("0.01")
LEDGER_COLUMNS = ("id", "date", "payee", "amount", "currency")
BANK_COLUMNS = ("ref", "date", "description", "amount")


class InputError(Exception):
    """A file or row the tool cannot safely interpret."""


@dataclass(frozen=True)
class Item:
    key: str
    day: date
    amount: Decimal
    label: str


@dataclass(frozen=True)
class Result:
    pairs: list
    ledger_only: list
    bank_only: list
    duplicates: list
    ledger_total: Decimal
    bank_total: Decimal


def money(value):
    return str(value.quantize(CENT, rounding=ROUND_HALF_UP))


def read_rows(path, columns):
    """Return (line number, row) pairs. utf-8-sig drops the BOM spreadsheets add."""
    try:
        with open(path, newline="", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            header = [h.strip() for h in reader.fieldnames or []]
            reader.fieldnames = header
            for column in columns:
                if header and column not in header:
                    raise InputError(f"{path}: missing column {column}")
            return [(reader.line_num, row) for row in reader]
    except (OSError, UnicodeDecodeError) as e:
        raise InputError(f"cannot read {path}: {e}") from None


def field(row, column, where):
    value = row.get(column)
    if value is None:
        raise InputError(f"{where}: missing {column}")
    return value.strip()


def parse_amount(raw, where):
    try:
        value = Decimal(raw)
    except InvalidOperation:
        value = None
    if value is None or not value.is_finite():
        raise InputError(f"{where}: invalid amount {raw!r}")
    return value


def parse_day(raw, where):
    try:
        return date.fromisoformat(raw)
    except ValueError:
        raise InputError(f"{where}: invalid date {raw!r}") from None


def load_ledger(path, base, rates):
    """Return (entries, duplicate ids), with amounts converted to the base currency."""
    entries, duplicates, seen = [], [], set()
    for line, row in read_rows(path, LEDGER_COLUMNS):
        where = f"{path} line {line}"
        key = field(row, "id", where)
        day = parse_day(field(row, "date", where), where)
        amount = parse_amount(field(row, "amount", where), where)
        currency = field(row, "currency", where).upper()
        if currency != base:
            # Guessing a rate would turn an unknown amount into a confident match.
            if currency not in rates:
                raise InputError(f"{where}: no rate for currency {currency!r}")
            amount = (amount * rates[currency]).quantize(CENT, rounding=ROUND_HALF_UP)
        if key in seen:
            duplicates.append(key)
            continue
        seen.add(key)
        entries.append(Item(key, day, amount, field(row, "payee", where)))
    return entries, duplicates


def load_bank(path):
    rows = []
    for line, row in read_rows(path, BANK_COLUMNS):
        where = f"{path} line {line}"
        rows.append(
            Item(
                field(row, "ref", where),
                parse_day(field(row, "date", where), where),
                parse_amount(field(row, "amount", where), where),
                field(row, "description", where),
            )
        )
    return rows


def match(ledger, bank, window, tolerance):
    """Pair ledger and bank indexes. Every bank row is used at most once.

    A bank row qualifies when it is within the tolerance and the window; the best one
    has the smallest amount difference, then the closest date, then the earliest row.
    """
    pairs, used = [], set()
    for position, entry in enumerate(ledger):
        best = None
        for index, row in enumerate(bank):
            delta = abs(row.amount - entry.amount)
            gap = abs((row.day - entry.day).days)
            if index in used or delta > tolerance or gap > window:
                continue
            if best is None or (delta, gap) < best[:2]:
                best = (delta, gap, index)
        if best is not None:
            used.add(best[2])
            pairs.append((position, best[2]))
    return pairs


def reconcile(ledger_path, bank_path, base, rates, window, tolerance):
    ledger, duplicates = load_ledger(ledger_path, base, rates)
    bank = load_bank(bank_path)
    pairs = match(ledger, bank, window, tolerance)
    matched_ledger = {i for i, _ in pairs}
    matched_bank = {j for _, j in pairs}
    return Result(
        pairs=[(ledger[i], bank[j]) for i, j in pairs],
        ledger_only=[e for i, e in enumerate(ledger) if i not in matched_ledger],
        bank_only=[b for j, b in enumerate(bank) if j not in matched_bank],
        duplicates=duplicates,
        ledger_total=sum((e.amount for e in ledger), Decimal(0)),
        bank_total=sum((b.amount for b in bank), Decimal(0)),
    )
