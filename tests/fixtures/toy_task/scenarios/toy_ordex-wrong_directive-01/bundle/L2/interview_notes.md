# Interview notes (raw, Priyanka Vale)

## Mirela Sandoz, Finance Lead
- Reconciles the ledger from the exported file, not from the store. Whatever is in the file is what gets booked.
- Two ledger corrections last quarter. Both came down to rows in the file that were not what the store had.
- Export: `export --out FILE` should give her a CSV with the header `id,customer,amount,status`, then one row per order, same order as entered. It prints `exported N orders` and she checks N.
- Amounts: "always two decimals. 5 should come out as 5.00. I don't want to guess whether something got cut off." Same in the list view as in the store.
- At month end she only wants paid orders: `export --status paid` should give just the orders with that status.

## Tavish Okafor-Lund, Director of Operations
- The tool runs inside the nightly job, unattended. Nobody is reading a terminal at 2am.
- The job script branches on the exit code and nothing else. Prose in the output is no use to it.
- Warehouse staff add orders by hand during the day: `add` with an id, a customer, an amount, sometimes a status. Each add appends to the store. They run `list` to check their work and expect one line per order, in the order the orders went in.
- "If the input is bad I want it to fail there and then, not get stored and found three weeks later."
