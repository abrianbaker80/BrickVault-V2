# Compare listings for the same used set

In signed-in Workbench, open **BrickLink inventory**. **Bound lot comparison** lists the active bindings, including listings the simulator could not return. The initial comparison uses the latest attempt. Select an entry in **Sweep history** to compare that dated observation against the currently backed offers. The screen shows the sweep time and the time of the local comparison.

Open **Compare terms** on a lot to see its price, quantity and buyer-visible description. Follow **View binding and receipt sources** to identify the local offer, its purchase and bin. A binding records the description the operator confirmed. BrickVault tracks the inspected box and instructions separately. A change in the description requires review.

## Fictional sale

The four available listings for used, complete set `LAB-READBACK-56` start with these terms. The fictional store uses USD.

| Lot ID | Original box | Printed instructions | Opening quantity | Unit price |
| --- | --- | --- | ---: | ---: |
| 41561 | Included | Included | 2 | 49.5000 |
| 41562 | Absent | Absent | 3 | 29.5000 |
| 41563 | Included | Absent | 4 | 39.5000 |
| 41564 | Absent | Included | 5 | 34.5000 |

Order 71056 purchases one box-only copy. The order reserves one unit of lot 41563 against its receipt. The next simulator sweep reports three for that listing. The other three listings keep their opening quantities, prices, and purchase identities.

On a complete sweep, a missing ID appears as **Missing from complete sweep**. In the consolidation example, lot 41563 gains the five units formerly listed under 41564. Workbench shows both discrepancies and retains both bindings. In the incomplete example, the simulator returns three available lots, then the stockroom request fails. Workbench keeps the three observed quantities. The fourth listing has an unknown quantity and price for that attempt. Earlier observations remain individually available in history.

The expected quantity uses current backed stock when the bound lot originally accounted for all of its offer's backing. An offer with an uncertain quantity basis needs review. Listing prices are dated observations. Observations saved before schema 24 have an unknown unit price. The comparison issues no store writes.

## Run the scenario

The installed foundation verifier creates a separate fictional instance, receives the sets into four positions, confirms the four bindings, collects the sale, and exercises the comparison in Firefox. Run the foundation verification command from the [setup and verification runbook](m2-foundation.md).

For a manual simulator exercise, start `scripts/foundation/inventory_simulator.py` with `--port` and `--set-lot-readback baseline`. Record a sweep and bind the four offers using the [lot ownership workflow](m4-lot-ownership.md). For the sale, start `scripts/foundation/order_simulator.py` with `--port` and `--set-lot-sale-at` set to a timestamp after binding. Discover the order and [collect its contents](m4-order-revisions.md). Restart the inventory simulator with `sale`, `description-drift`, `consolidation`, or `incomplete` in place of `baseline`, then [record a new sweep](m4-inventory-observations.md) with a new ID.

The separately authorized provider check still needs to establish how the real buyer sees each listing and its contents. [Issue #56](https://github.com/abrianbaker80/BrickVault-V2/issues/56)
