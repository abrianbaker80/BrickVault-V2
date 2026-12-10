# Single-order fulfillment

Open **Orders** in Workbench. Select a queue, then open an order to see its accepted lines, quantities, original destination, payment and shipping terms, and audit history. A changed or incomplete address requires an operator decision before shipping. Record the verified destination and the reason. Pickup orders appear in their own queue for review.

## Pick and pack

1. Open **Pick and pack** or issue a pick list from **Shipping**. The list orders reserved positions by bin and identifies the required item, color, condition and buyer-visible set details.
2. Confirm the bin, physical item and tote as pieces leave a position. An interrupted pick shows its exact remainder. Record missing pieces and any proposed substitution against the original line. An accepted amendment and a compatible source are required to use a different variant.
3. Verify the tote, item and quantity again while packing. Name each parcel. A partial parcel leaves the other lines and pieces visible. Picking and packing preserve physical on-hand stock.
4. In **Shipping**, select the parcel and paper size to issue its packing slip. Record the carrier, service, purchase reference, actual postage, currency and tracking number. Attach the original carrier PDF when available. Check the actual label against the approved destination. Opening a saved document retrieves its original bytes. Reconfirm an existing purchase after a change to the packing or destination.
5. Record carrier handoff in **Pick and pack** after the carrier takes the parcel. This consumes its physical quantity, buyer reservation and attributable receipt cost once. The operator can inspect the immutable parcel manifest after shipment.

## Dispatch and recovery

On a commissioned loopback simulator, shipment tracking and order status have separate requests, reads and receipts. Order status waits for all ordered lines to be handed off and the tracking decisions to be resolved. Before writing, the simulator worker reads the current order and its items and checks them against the accepted version, destination, and packing evidence. The simulator rejects the write if the order changes again between that check and the update. A rejected or uncertain step stays visible in **Shipping**. Inspect current remote evidence before deciding how to resolve it. An observed remote value and an acknowledged write with matching readback have distinct audit records. If an amendment changes the basis for shipping, review the revised order and its parcel contents. Each approval records the operator, order revision, parcel manifest and command receipt. A provider-implied shipping notice has its own evidence state. [BrickLink order update](https://www.bricklink.com/v3/api.page?page=update-order) · [BrickLink status update](https://www.bricklink.com/v3/api.page?page=update-order-status)

When an order is reduced or canceled, inspect any pieces already in a tote or parcel before returning them to sellable stock. When several physical pieces could satisfy a reduction, choose the pieces to recover. Receive a returned shipment into quarantine, check the actual bin and condition, and record the inspection. Review the separate marketplace inventory observation for possible remote restocking. Record a refund decision or an observed external refund with its reference in **Shipping**.

A pending request displays its original ID. **Check saved command** looks for the receipt in the same workspace. If it is missing after recovery, inspect the order, stock and any external evidence. Record the inspection to close that ID before starting a new action. Only the command identity and a digest are retained in the browser journal.

## Qualification

Use `python scripts/foundation/manage.py verify --profile focused --project fulfillment-orders`, `--project fulfillment-custody` or `--project fulfillment-shipping` for the affected workflow. The shipping project uses Playwright Chromium to generate PDFs and Poppler’s `pdfinfo` and `pdftotext` to verify their paper dimensions and legible text. The signed-in station tests use Firefox. Fictional orders exercise split-bin picks, short picks, a lost confirmation, separate tracked parcels, return inspection, and cancellation after packing. The print test reads the text and page dimensions of both paper sizes and checks that reusing a postage purchase leaves one expense. Run the full product suite before merging a shared migration and the recovery profile at a major milestone.

M5 uses fictional orders, a disposable PostgreSQL database and an isolated simulator. Physical output on the intended printer is H01 at M7. Live marketplace publishing and production cutover have separate owner gates. [M5 issue](https://github.com/abrianbaker80/BrickVault-V2/issues/85) · [Implementation and hosted checks](https://github.com/abrianbaker80/BrickVault-V2/pull/86) · [Feature matrix](../architecture/FEATURE_MATRIX.md)
