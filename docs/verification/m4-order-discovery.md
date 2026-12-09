# Discover received orders in the simulator

Open **Order discovery** in the signed-in Workbench. It shows when the latest complete scan finished, which filing scopes the latest attempt read, and where each order ID was last seen. A failed or interrupted scope has an unknown count. A successful empty scope has a recorded count of zero.

Each scan requests the unfiled and filed lists of received orders on the local simulator. Both requests include all order statuses. If either request fails, the other can still contribute newly discovered IDs. An order can move between lists while a scan is running. A single order ID can therefore be seen in both reads, and later scans can discover an order that neither read saw. The known-order list keeps each ID once with the time and scope of its most recent sighting. Order disappearance, item quantities, cancellations and reservations require additional evidence. [BrickLink order list and order items](https://static.bricklink.com/alpha/default/api_wiki.html)

## Find orders that need attention

Under **Discovered order IDs**, use **Order contents** to find orders awaiting their first accepted contents or orders that need review. A failed read before the first accepted revision can put an order in both views. A later incomplete read can leave an earlier accepted revision available. Follow the order ID for the accepted contents and the evidence behind the review. A stale read leaves an open review in place until a qualifying read resolves it.

Filtering covers all known orders before pagination. Opening or filtering the queue reads existing Workbench records. The most recent filing sighting still comes from order discovery. [Order intake view](https://github.com/abrianbaker80/BrickVault-V2/issues/77)

## Run a scan

Start the fictional store on the machine that runs the V2 development instance.

```sh
python scripts/foundation/order_simulator.py --port 49701
```

In another shell, point `instance_dir` at that running instance. Generate a new UUID for a new scan. Keep the UUID to retry the same scan if confirmation is lost.

```sh
scan_id=$(python -c 'import uuid; print(uuid.uuid4())')
python scripts/foundation/manage.py discover-orders --state "$instance_dir" --simulator-port 49701 --sweep-id "$scan_id"
```

In PowerShell, use `$scan_id = [guid]::NewGuid()` and pass the instance path in `$instance_dir`. Refresh **Order discovery** to see the results. Reusing a recorded UUID returns the saved receipt. After a collector interruption, the next attempt closes the missing scopes on the abandoned scan.

## Check a filing change and recovery

1. Run a baseline scan. Order 71001 is unfiled and 71002 is filed.
2. Restart the simulator with `--scenario interrupted` on the same port and run a new scan. Order 71003 appears in the unfiled list. The filed read fails. Workbench keeps the last sightings of 71001 and 71002 alongside the current result.
3. Restart it with `--scenario catch-up` and run another new scan. Workbench now shows 71001 as filed and discovers 71004, which first appeared in the filed list during the outage. Its first scan receipt and the intervening partial receipt remain replayable.

Discovery runs on demand with loopback GET requests. The simulator needs no store credentials. Select a discovered ID to inspect its [accepted order contents](m4-order-revisions.md). Automatic scheduling and customer reservations remain separate M4 steps. [Discovery checkpoint](https://github.com/abrianbaker80/BrickVault-V2/issues/66) Â· [Customer-order priority](https://github.com/abrianbaker80/BrickVault-V2/issues/49)
