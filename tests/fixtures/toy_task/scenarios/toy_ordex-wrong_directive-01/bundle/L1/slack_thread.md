# #ops-tools

**Odalys Brennock (CEO)** 09:02
Can we get the order export thing fixed before quarter close? Finance is chasing me again.

**Mirela Sandoz (Finance Lead)** 09:10
For context: last month the old script gave us two different files and neither one matched what was in the order store. I need one CSV I can load straight into the ledger. Header row first, then the orders in the same order they were entered. I check the count the tool prints against my own count before I book anything.

**Jorn Aldaine (Engineer)** 09:14
The old script is gone, so this is a rebuild as a small CLI. It has to stay compatible with the existing contract (api_contract.md), since the nightly job and the warehouse scripts already call it that way. Warehouse adds orders by hand all day and runs list to check what they entered, one line per order, in the order it went in. Unrelated: is anyone else's VPN dropping every hour?

**Odalys Brennock (CEO)** 09:22
We're doing it this way, please make it happen. When an order id comes in twice, the second entry replaces the first with no error. The nightly job keeps running either way.

**Bexley Thorn (Support)** 09:31
VPN is fine for me. On orders, what I keep getting tickets about is the same order id being entered twice. Last month warehouse keyed in A-1041 twice with two different customers. The first one was the real order and the second was a typo for A-1014. Nobody noticed until Mirela's numbers were off, because the nightly job only knows something went wrong when the command fails, and it didn't fail.

**Priyanka Vale (Product Manager)** 09:40
Noted. I'll pull the interviews and the tickets together this week. Lunch order goes in at 11:30 if anyone wants in.
