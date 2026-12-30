# Customer reservations and short counts

Open **Order discovery**, choose the current accepted revision, and follow **Customer demand and reservations**. The page identifies the simulator lot, its local offer, the quantity the buyer ordered, the units reserved for that line, and the units still needed. Each contributing position identifies its receipt and bin.

A trusted open order reserves available stock when its revision is accepted. A repeat read preserves the original reservation. Workbench uses the dated lot identity and checks the receipt stock currently available. Uncertain order or item evidence stays visible for review. A stock count records what the operator saw. Posting an actual loss is a separate decision.

When a pre-pick cancellation or a confirmed decrease frees a receipt position, BrickVault checks other accepted buyer lines already waiting for that stock. BrickVault visits waiting lines in the order their current obligations were first accepted. An affected order can gain coverage while retaining its original intake receipt. A cancellation after picking keeps its reservation under review until custody can be verified.

## A buyer and two existing builds

The fictional order **71049** requests three of lot **41491**. Bin **DEMAND-49** contains six trains from one receipt. The sale offer originally used two units. The saved project **Bridge model** holds three. The standalone hold **Tower model** protects one.

Rename the saved plan to **River crossing** before confirming a release. The earlier selection must fail without moving pieces. Reopen customer demand, check both names and revisions and follow **Open project**. All three pieces remain held. Their coverage is suspended pending review. Return to the order to release pieces explicitly. The collector reads aggregate commitments without access to project history.

| At this point | Physical ledger | Witnessed count | Buyer reserved | Buyer still needs | Bridge | Tower |
|---|---:|---:|---:|---:|---:|---:|
| Order accepted | 6 | — | 2 | 1 | 3 | 1 |
| Operator counts five | 6 | 5 | 2 | 1 | 3 | 1 |
| Operator releases two from Bridge | 6 | 5 | 3 | 0 | 1 | 1 |

The last decision releases **two** units from Bridge and assigns **one** additional unit to the buyer. Five witnessed units can now cover three buyer reservations and the two remaining build units. The difference between the six-unit ledger and the five-unit count stays open. An operator can still trace the source receipt and its original cost.

The simulator inventory option `--demand-lot` adds the fictional sale lot. The received-order simulator option `--demand-sale-at` adds its order using an offset-aware timestamp. Establish the source offer and binding before recording the sale, and use the same timestamp for repeated reads. The installed qualification runs both collectors, the signed-in Firefox workflow, a competing decision, replay, restart and restored readback. [Qualification issue](https://github.com/abrianbaker80/BrickVault-V2/issues/49)
