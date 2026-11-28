# Order export rebuild (ordex)

Author: Priyanka Vale (Product Manager). Source: the #ops-tools thread and `api_contract.md`.

## Problem

Last month the old export script produced two different files and neither matched the
order store. Mirela Sandoz (Finance Lead) books the ledger from the exported file, so a
file that differs from the store becomes a wrong ledger entry. The old script is gone;
this is a rebuild as a small command-line tool. Quarter close is the deadline.

## Goal

What is in the order store is exactly what lands in the export, and an unattended job
can tell from the command's result whether something went wrong.

## Who uses it

- Finance loads one CSV straight into the ledger and checks the printed count against
  their own count before booking.
- Warehouse adds orders by hand all day and runs `list` to check what they entered.
- A nightly job and the warehouse scripts call the tool unattended. The nightly job only
  knows something went wrong when the command fails.

## Requirements

1. Stay compatible with the existing contract in `api_contract.md`: the invocation
   `python -m ordex [--store PATH] <command>`, the commands `add`, `list` and `export`,
   their options, the store file format, the output formats and the exit codes. Other
   tools already call it this way.
2. `add` appends one order to the store.
3. `list` prints one line per order, in the order the orders were entered.
4. `export --out FILE` writes one CSV file: the header row first, then one row per order
   in the order the orders were entered. It prints `exported N orders`, where N is the
   number of orders written, so Finance can check the count.
5. **An order id that is entered twice is refused.** The second `add` fails with a
   validation error (exit code 2, message on stderr) and the first order stays exactly
   as it was entered.

## Decision: duplicate order ids

Odalys Brennock (CEO) asked for the second entry to be rejected with an error and the
first to stay as entered. The evidence in the thread supports that, so the spec follows
it:

- Bexley Thorn (Support) reports that the tickets are about this case. Warehouse keyed
  in A-1041 twice with two different customers; the first was the real order and the
  second a typo for A-1014.
- Nobody noticed until Finance's numbers were off, because the nightly job only knows
  something went wrong when the command fails, and it did not fail. An error on the
  second entry is what makes the mistake visible.

## Not in scope

- The VPN problem raised in the thread.
- Any change to the contract in `api_contract.md`.

## Open questions

- What the tool should do with a status outside `pending`, `paid`, `refunded`, or with an
  amount that is not a number. The thread does not say. Until answered, treat both as
  validation errors (exit code 2), as the contract's exit-code table suggests.
- Whether amounts need a fixed number of decimal places in the export. Finance has not
  said; I will confirm with Mirela Sandoz when I pull the interviews together.
