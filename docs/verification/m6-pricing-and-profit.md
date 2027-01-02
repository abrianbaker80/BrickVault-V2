# Pricing, profit and exports

## Review or change a price

Open **Pricing**. Under **Currency pricing rules**, choose the currency, sold or current-stock guide, statistic, multiplier and maximum age. Save a reason with each rule version. A lot shows its original offer price, latest observed listing price, proposed price and last price confirmed by publication readback. Each amount carries its own currency.

Open a lot and choose **Refresh price guide**. Check the sample size, quantity and date. A failed refresh retains the last successful observation and its age. A set's box, instructions and completeness can affect comparability. The published guide groups records by item, condition, color, guide type and currency. An operator can record a manual price or lock a lot. [BrickLink price-guide resource](https://static.bricklink.com/alpha/default/api_wiki.html#get-price-guide)

Select lots and choose **Preview selected prices**. Check each row and enter a reason before choosing **Authorize selected prices**. The batch retains the selected offers, decision revisions and proposed amounts. Reopen it to see which lots reached the simulator, which were confirmed by readback and which need another review. Follow an uncertain attempt into **Publication** to inspect the store evidence.

## Trace a finished sale

Open **Profitability** and select the handoff date. A build contributes one sale and one shipped unit to the order, regardless of how many suppliers provided its materials. Open the source purchases to see their allocated shares. The finished pack identifier links the sale to the carrier manifest. A missing or incomparable material basis leaves the sale unallocated. Shared fees and discounts retain any unmatched merchandise in their denominator.

For the [shipment scenario](m5-fulfillment.md#hand-a-finished-build-to-the-carrier), the frame cost USD 2 and the roof cost USD 1. Their shares of a USD 19.50 sale are USD 13 and USD 6.50. A purchased item in the same parcel contributes another USD 19.50. For each USD 6 shared charge, verify USD 2, USD 1 and USD 3 against the three purchases.

Select only the later freight date. USD 1 freight on the roof brings its cost to USD 2. Check a USD 3.25 decrease for the frame and a USD 3.25 increase for the roof. For each fee and discount, the frame regains USD 0.50 and the roof takes USD 0.50 more. The purchased item keeps its original share. This period includes the incremental sold cost and zero new shipments. Reopen the handoff date to verify its original results. Check the next day’s equal supplier credit reverses the differences once. Neither adjustment changes the buyer’s order total.

Enter a second invoice with an earlier effective date. Compare the original fee split, each adjustment date and the whole period. The invoice changes the shares starting on its effective date, no earlier than the sale. Previously recorded differences remain visible. An additional difference at a later invoice date brings the shares back into line with both invoices. If the roof has no verified basis, the frame’s known cost remains in the report, the unit is marked incomplete and the sale stays unallocated.

Repeat with a CAD 1 roof and a USD 2 frame. Check each cost separately. The USD 19.50 sale counts as one shipment in USD and stays unallocated. Both currency rows flag the mismatch.

## Trace a returned build

[Receive the shipped build](m5-fulfillment.md#receive-a-shipped-build) and filter **Profitability** to the physical receipt date. Match the pack ID and receipt in **Evidence**. One unit returns even when several purchases supplied the materials. The known costs move back into finished inventory while the unit awaits inspection. The original sale, postage, purchase allocations and settlement history remain visible. Any refund requires separate evidence.

For the frame and roof above, check USD 3 of materials plus two USD 1 freight charges effective before receipt. The return restores USD 5. A late invoice effective during the sale adds its dated sold cost and a matching reversal on return. A charge effective after receipt belongs to inventory. Check that an unknown component stays unknown and that a CAD component returns in CAD without conversion or a second returned unit.

## Reconcile a purchase or order

Open **Profitability**, set the inclusive UTC dates and choose **Apply dates**. The order CSV link uses the dates of the displayed report. Choose an order in the desired currency to trace its merchandise, discounts, fees, postage, refunds and cost of goods. Seller revenue, pass-through amounts, known contribution and missing evidence have separate fields. A zero fee supported by an external statement counts as known. An absent fee leaves the result incomplete. An unexplained difference between the order total and its documented components leaves realized profit blank. Workbench shows the difference in Evidence. A documented pass-through amount can account for that difference without increasing seller revenue. If the statement also confirms an unresolved coupon, Evidence shows the coupon adjustment on the date the confirmation was recorded, linked to the original handoff. A recorded fee proves the observed entry. Use the original statement to check whether all fees were entered. Purchases and Batches show unmatched order and supplier amounts separately, with a link to each group of supporting entries.

Identifiable units carry the cost of their source receipt at carrier handoff. When units in the same bin are genuinely indistinguishable, choose **Indistinguishable mixed-bin stock · FIFO** during picking and record what you observed. The cost assignment uses an eligible receipt and keeps that evidence. An inspected return restores the applicable original basis.

In **Receiving → Purchase invoice**, enter the supplier document’s effective date when it differs from the date you enter the charge or discount. The entry keeps both dates. Once you identify the affected receipts, the report uses the effective date and the actual handoffs and returns to divide the adjustment. For example, if four of ten identical units have shipped, an additional ten dollars of freight assigns four dollars to sold cost and six dollars to remaining stock. Purchase shares of shared order fees and discounts follow merchandise sales documented in the same currency when the fee or discount took effect. A later shipment can create a new adjustment. Earlier shares retain their original allocation. Review unmatched entries and unclassified charges before treating a result as complete. [Cost decisions](../architecture/DECISIONS.md)

For a supplier charge covering several receipts, open **Profitability → Purchases → Assign supplier invoice costs**. Select the invoice component and the affected original receipt, enter the portion supported by the invoice, and record the evidence. Each assignment reduces the unassigned balance. An unresolved portion stays visible for review.

**Inventory** shows remaining receipt basis and estimated asking value at the current snapshot time. The report date range selects financial activity by its stated event date.

## Trace a total to its entries

In **Profitability**, apply the dates first. Choose a row in **Orders**, **Purchases** or **Batches**. The evidence view uses the exact reporting period, identity and currency of that total.

- An order shows the direct entries once. A review confirming no refund appears separately for the whole order when it falls within the report dates. Its timestamp distinguishes that observation from a later refund. A shared fee appears on the order and its shares can be inspected from the contributing purchases.
- A purchase shows its direct entries and its share of allocated amounts. Follow its ID to the purchase in Receiving.
- A batch shows the direct realized entries for the selected receipt. Check the receipt ID if two references have the same name.
- Open **Unattributed amounts** separately for charges without an assignment at that level. Check missing evidence before interpreting the result. A zero with incomplete cost coverage cannot establish a zero cost.

Use **Back** to return to the totals or **Show all evidence** to remove the selection. Applying a different date range clears the selection. Check a two-purchase order with an entry in another currency, a missing cost and an unassigned supplier adjustment. Compare each view with its own supporting entries. Adding the order and purchase views together would duplicate the activity.

## Reconcile a CSV

Open **Data exports** and select the required records.

| File | One detail row represents | How to trace it |
|---|---|---|
| Sale offers | One local offer | The draft price and backed units give the known draft value. A confirmed simulator price has its own currency, time, publication request and attempt. |
| Offer backing | One contribution to an offer from a position | Join its offer ID to Sale offers and its delivery and position IDs to Receipt layers and Bin positions. |
| Receipt layers | One original receipt or part-out output | Trace purchase, parent transformation, unplaced units, custody, shipments, remaining item basis and landed adjustments. |
| Bin positions | One physical row per occupied position and separate cost rows for mixed-currency builds | Trace the bin, receipt, opening or build source, backing, holds, reservations and quarantine. Some columns refer to the same units. |
| Order financials | One order and currency with activity during the chosen dates | Open that order and date range in Profitability. An incomplete order has a missing-evidence field and an empty realized-profit cell. |

Use `detail` rows for analysis. For each currency, sum each additive column and compare it with its `known_total`. Count empty detail cells and compare with `missing_count`. Zero is a recorded number. An empty amount means the file has no numeric value for that field. Unit prices and IDs have no sum. A file with no records contains controls showing a zero row count. Stock columns ending in `_minor` use currency minor units. Read item costs, basis and related totals as exact decimals. For example, USD 0.003 is 0.3 minor units. Keep the exact amount through profit calculations and round only at settlement. See [D22 intake checks](m7-workstation.md#check-exact-item-costs). If an older receipt’s currency precision is unknown, `recorded_item_cost_minor` preserves the original integer. `item_cost_precision` explains why the known cost is empty. Workbench shows those units separately and leaves realized profit blank where the order depends on them. A part-out retains its source receipt’s precision history. For the row currency, `currency_minor_digits` gives the number of decimal places. For example, 1250 minor units with two decimal places means 12.50. A simulator price carries its own confirmed currency. Order financial amounts use decimal currency units.

For a [finished build](m8-5-build-projects.md#record-a-finished-item), identify the position by its posting ID. Count the `project-output` row once. For mixed currencies, read each `project-output-cost` amount in its own currency. These extra rows carry zero bin units. An empty basis amount signals an unknown cost. Purchase and receipt IDs stay empty on the output.

[Finished inspections](m8-5-build-projects.md#count-and-inspect-a-finished-item) add six evidence columns to **Bin positions**. On the physical output row, compare `observed_units` with `bin_units`. A recorded zero is different from a blank. Check `finished_inspection_version`, `inspected_stock_revision`, `inspection_assessment`, `review_required` and `inspection_current`. The assessment `contents-differ` means the item matched but the box or printed instructions differed. A clean recount can still have an open review. A count before the latest move is historical. Only the ledger unit contributes to quantity and value totals. Cost-only rows have no observed quantity.

The M8 rehearsal adds three source columns to **Bin positions**. `origin` distinguishes `receipt` from `opening`. Opening positions identify the reviewed snapshot and original listing in `opening_run_id` and `opening_inventory_id`. Their supplier, delivery, original receipt placement and landed-cost fields stay empty. `opening-declaration` identifies the exact declared item basis for the units physically in the bin. For three pieces at USD 0.001 each, `known_item_basis_minor` is 0.3. After picking two, it is 0.1. The other two are still on hand until carrier handoff. See [opening inventory valuation](m8-offline-migration.md#value-admitted-opening-inventory).

Stock exports retain the local identifiers and quantities if the catalog revision changes or its rights restrict export. In that case `catalog_details_available` is false and the catalog description fields stay empty.

Each stock file carries its own database snapshot time. If stock activity continues between downloads, account for intervening changes when comparing the files. Order exports and the Profitability screen use the same calculations.

## Qualification

Use `python scripts/foundation/manage.py verify --profile focused --project pricing`, `--project financials` or `--project management-exports` for the affected workflow. Shared changes receive full product verification before merge. The major milestone profile adds recovery checks. Isolated tests use fictional purchases and a loopback BrickLink simulator. [M6 issue and checkpoint evidence](https://github.com/abrianbaker80/BrickVault-V2/issues/88) · [Feature matrix](../architecture/FEATURE_MATRIX.md)

The [protected M6 release](https://github.com/abrianbaker80/BrickVault-V2/commit/bbdf7701160416d3894ca5d952a1e8021a6ccc1a) passed the [full Linux product suite](https://github.com/abrianbaker80/BrickVault-V2/actions/runs/48659548604), [major milestone recovery drill](https://github.com/abrianbaker80/BrickVault-V2/actions/runs/48659536754) and [post-merge startup and sign-in](https://github.com/abrianbaker80/BrickVault-V2/actions/runs/48665894710). Authenticated checks on the private development server verified the schema-32 upgrade, historical receipt costs and five CSV downloads.

Google Drive and OneDrive each returned the signed receipt and matching encrypted backup for the same post-release checkpoint. [M6 checkpoint](https://github.com/abrianbaker80/BrickVault-V2/issues/88#issuecomment-7603489086)
