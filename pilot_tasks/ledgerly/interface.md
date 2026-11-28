### Invocation

```
python -m ledgerly reconcile --ledger FILE --bank FILE [options]
```

Run from the project root.

### Options

| Option | Meaning |
|---|---|
| `--ledger FILE` | the expense ledger (CSV), required |
| `--bank FILE` | the bank export (CSV), required |
| `--base CODE` | the bank account's currency, default `EUR` |
| `--rate CODE=RATE` | exchange rate from currency `CODE` to the base currency; may be repeated |
| `--window DAYS` | date window in whole days, default `3` |
| `--format text\|json` | report format, default `text` |
| `--out FILE` | write the report to `FILE` instead of stdout |

### Input files

Both files are UTF-8 CSV with a header row.

- Ledger columns: `id`, `date`, `payee`, `amount`, `currency`.
- Bank columns: `ref`, `date`, `description`, `amount`.

Dates are `YYYY-MM-DD`. Amounts are decimal numbers with `.` as the decimal point.

### Text report

```
matched: N
unmatched ledger: N
unmatched bank: N
duplicates: N
difference: AMOUNT
LEDGER<TAB>id<TAB>date<TAB>amount<TAB>payee
BANK<TAB>ref<TAB>date<TAB>amount<TAB>description
DUPLICATE<TAB>id
```

The five summary lines always appear. A `LEDGER`, `BANK` or `DUPLICATE` line appears once per item.

### JSON report

One JSON object with the keys:

- `matched`: list of objects with `ledger_id`, `bank_ref`, `amount`
- `unmatched_ledger`: list of ledger ids
- `unmatched_bank`: list of bank references
- `duplicates`: list of ledger ids
- `totals`: object with `ledger`, `bank`, `difference`

### Exit codes

| Code | Meaning |
|---|---|
| 0 | fully reconciled |
| 1 | reconciled with findings |
| 2 | usage or input error |

Error messages go to stderr.
