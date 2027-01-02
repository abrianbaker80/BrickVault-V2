# Changelog

## M8.5 workflow completion

- A physical return keeps the original buyer's shipment count intact. Buyer demand shows quantities handed to the carrier and explains a second buyer's shortfall when a finished unit has already shipped.

- [Check a returned build made with opening and purchased stock](docs/verification/m8-5-build-projects.md#verify-a-returned-build-with-opening-materials). The migration rehearsal now follows its costs through carrier handoff, receipt, later freight and a verified transfer.

- [Receive a shipped build into quarantine](docs/verification/m5-fulfillment.md#receive-a-shipped-build). Check the original tracking and item, scan the bin and record what arrived. [Trace the returned material costs](docs/verification/m6-pricing-and-profit.md#trace-a-returned-build) separately from refunds and listing review.

- [Match a shipped build to the original parcel](docs/verification/m5-fulfillment.md#match-a-shipped-build). Pick and Pack shows the original item, contents, tracking number and pack ID. Use that ID to trace its costs in Profitability.

- [Hand finished builds to the carrier](docs/verification/m5-fulfillment.md#hand-a-finished-build-to-the-carrier) alone or alongside purchased stock. Track [purchase shares and later supplier corrections](docs/verification/m6-pricing-and-profit.md#trace-a-finished-sale) without changing the original sale.

- [Check local prices across a set](docs/verification/m8-5-set-resale.md). A component needing catalog review no longer prevents later components from contributing to the priced subtotal.

- [Suggest an alternate bin for a finished return](docs/verification/m8-5-placement.md#suggest-a-return-bin). Workbench shows fit and space, checks the selected bin and keeps the physical label scan separate.

- [Compare a reviewed storage layout](docs/verification/m8-5-placement.md#compare-a-reviewed-layout) with individual bin checks and ranked Add Part suggestions in a disposable store. The comparison reports rule, occupancy, score and explanation differences without activating imported settings.

- [Hold a damaged finished build or a set with different contents](docs/verification/m5-fulfillment.md#hold-a-returned-build-for-inspection). Workbench records its bin and opens a linked inspection. The original buyer keeps the reservation during investigation.

- [Return an inspected finished build to another bin](docs/verification/m5-fulfillment.md#return-a-finished-build-to-another-bin) when the original shelf has filled up. Both the custody history and the next pick reflect the confirmed destination.

- [Record postage for parcels containing finished builds](docs/verification/m5-fulfillment.md#record-postage-for-a-finished-build). Workbench keeps each confirmation with the packed units and their exact buyer reservations. Reuse a purchased label after rechecking a changed parcel without recording a second payment.

- [Confirm the tracking label attached to the parcel](docs/verification/m5-fulfillment.md#confirm-the-tracking-label) at carrier handoff. If two purchases are eligible, the operator chooses which one went on the parcel. A replacement document for the same purchase invalidates the older confirmation.

- [Review a packed build’s sale by purchase](docs/verification/m5-fulfillment.md#review-a-packed-sale-by-purchase). Workbench uses the accepted unit price and the material costs of the pieces in that build. An incomplete cost trail leaves the full amount unallocated.

- [Pack and unpack finished builds](docs/verification/m5-fulfillment.md#pack-and-unpack-a-finished-build) alongside purchased stock. Packing slips follow the current parcel contents. A cancellation keeps the build protected through unpacking and inspection.

- [Pick a reserved finished build](docs/verification/m5-fulfillment.md#pick-a-finished-build-and-inspect-its-return) into the order’s tote. The build keeps its cost and buyer reservation. A cancellation requires inspection before the unit can pass to another buyer.

- [Check finished items in fulfillment](docs/verification/m5-fulfillment.md#check-a-finished-build-on-an-order). Follow reserved and waiting builds from the order through Pick and pack and Shipping. Mixed pick lists flag finished builds for separate review.

- [Reserve a finished build for a buyer](docs/verification/m8-5-build-projects.md#reserve-a-finished-item-for-a-buyer) when an order matches the linked listing. Inspect the buyer, bin and outstanding quantity. A verified cancellation can pass the unit to the next eligible order.

- [Link a finished unit to a simulator listing](docs/verification/m8-5-build-projects.md#confirm-a-finished-listing-link) after confirming the bin and buyer-visible contents. Retire the link separately after a stockroom check. Competing offers and unresolved customer orders keep the unit protected.

- [Review saved orders for a simulator listing](docs/verification/m8-5-build-projects.md#review-saved-orders-for-a-listing) from a finished draft. Open the last revision containing that lot, check for later amendments and follow buyer reservations separately.

- [Compare a finished item draft with a simulator listing](docs/verification/m8-5-build-projects.md#compare-a-finished-draft-with-a-simulator-lot) in Inventory. Check the observed price, quantity, description, stockroom status and ownership history. Incomplete or outdated reads leave the listing details hidden.

- [Estimate each purchase’s share of a finished item’s draft price](docs/verification/m8-5-build-projects.md#estimate-a-finished-draft-by-purchase) using the pieces actually used and their latest allocated charges. See why an amount stays unallocated before treating it as an expected return.

- [Create a draft offer for a finished item](docs/verification/m8-5-build-projects.md#create-a-finished-item-draft) in Inventory. Check the contents and price, move the unit with its draft or withdraw the backing. A confirmed loss closes the selected draft. Recovery leaves it closed.

- [Finish one unlisted resale item from opening stock](docs/verification/m8-5-build-projects.md#finish-a-build-with-opening-stock), alone or with purchased materials. Retain the declared cost through loss and recovery. Keep the finished item selection during a bin refresh and verify the destination before confirming.

- [Review disputed reservations before exporting a wanted list](docs/verification/m8-5-build-projects.md#review-a-wanted-list). Both the project and combined lists wait for a protected opening or purchase hold to be resolved. Recheck the match after a count changes.

- [Record personal builds with opening stock](docs/verification/m8-5-build-projects.md#use-opening-pieces-in-a-personal-build) alone or alongside purchased pieces. Confirm the counts together and keep each source’s cost visible on the completed build.

- [Check out reserved opening pieces](docs/verification/m8-5-build-projects.md#check-out-and-return-opening-pieces) to a project bin and inspect returns in batches. Review the movements after a reservation closes and see where the pieces are without counting their cost twice.

- [Review larger sets](docs/verification/m8-5-set-resale.md#review-a-set-contents-list) across pages. Jump straight to the first unchecked component or unfinished output and see how many outputs are ready.

- [Find an order by number](docs/verification/m5-fulfillment.md#find-an-order-by-number) without losing your queue position. [Inspect a financial total](docs/verification/m6-pricing-and-profit.md#trace-a-total-to-its-entries) by order, purchase or batch in the selected currency and period.

- [Find a bin for each part-out output](docs/verification/m8-5-placement.md#find-a-bin-for-each-part-out-output). Recommendations include space freed by the input and space taken by other assigned pieces, including quarantine.

- [Load and count the contents of a set](docs/verification/m8-5-set-resale.md#review-a-set-contents-list). Reuse a list for the exact edition, check variants, track missing and extra pieces, save progress and post the confirmed outputs. Resale comparisons now include allocated invoice adjustments for the selected units.

- [Compare intact and part-out resale](docs/verification/m8-5-set-resale.md) for a received set. Check receipt item cost, dated quotes, local guides and unpriced pieces before confirming any physical work.

- [Reopen a finished item or personal use review](docs/verification/m8-5-build-projects.md#record-a-finished-item) while the project refreshes. Keep typing bin labels and counts. Confirm only after Workbench verifies the project and materials.

- [Reserve off-sale opening pieces](docs/verification/m8-5-build-projects.md#reserve-off-sale-opening-pieces) for one project and release a selected quantity. Check the wanted list, bin, declared basis and buyer protections. Conflicting evidence suspends coverage while the pieces remain protected.

- [Link an existing opening hold](docs/verification/m8-5-build-projects.md#link-an-existing-opening-hold) to a saved project by its original project number, reservation and bin. Inspect the last decision or correct the link. The original hold remains protected.

- [Check opening stock for a missing project part](docs/verification/m8-5-build-projects.md#check-opening-stock). See the matching bins, listing numbers, customer reservations, build holds and unresolved demand before buying more pieces.

- [Post a confirmed loss and recover a finished build](docs/verification/m8-5-build-projects.md#post-a-loss-and-recover-a-finished-item). Find lost and quarantined items in Inventory, inspect a recovery and trace the original material costs and adjustments in Financials.

- [Find finished items awaiting review](docs/verification/m8-5-build-projects.md#find-unfinished-inspections) across all inventory pages. Narrow the list by bin, type or project and keep any separate recount selections.

- [Count and inspect finished builds](docs/verification/m8-5-build-projects.md#count-and-inspect-a-finished-item). Hold transfers for missing, extra, damaged, uncertain or mismatched items. Compare observed stock with recorded units and close a review only after confirming the exact item.

- [Move a finished item](docs/verification/m8-5-build-projects.md#move-a-finished-item) between bins using both physical labels. Review each transfer while keeping the unit’s original build receipt and costs.

- [Record a finished resale item](docs/verification/m8-5-build-projects.md#record-a-finished-item) from checked-out materials. Inspect set contents, confirm the bin and trace one unlisted unit through inventory, financial valuation and the stock export. Later supplier adjustments follow the material units used.

- [Check the original purchases](docs/verification/m8-5-build-projects.md#check-the-original-purchases) on a recorded personal build. See which donor purchases contributed to repaired figures and follow later freight and discounts separately for each currency.

- [Record personal use](docs/verification/m8-5-build-projects.md#record-personal-use) after checking every bin and receipt quantity. Complete the build and retire the exact stock once. Follow later invoice charges and credits back to the pieces used.

- [Pick by bin](docs/verification/m8-5-build-projects.md#pick-by-bin) in Build projects. Separate pieces still to reserve or review from those ready to pick or already checked out.

- [Trace a project movement](docs/verification/m8-5-build-projects.md#trace-a-project-movement) from a checkout through inspected returns, quarantine and stock loss. Reopen the original lot after a rename or archive.

- [Check out reserved pieces and return inspected quantities](docs/verification/m8-5-build-projects.md#check-out-and-return-pieces) between registered bins. Keep the exact receipt and protect pieces still in use. Quarantine damaged pieces or review a witnessed loss against the named checkout.

- [Estimate a finished build’s sale by purchase](docs/verification/m8-5-build-projects.md#estimate-a-sale-by-purchase) using each purchase’s share of material cost. Check donor parts, freight and discounts. Leave the full sale unallocated when source amounts cannot be verified.

- [Review material costs](docs/verification/m8-5-build-projects.md#review-material-costs) for a personal or resale build before using held pieces. Check exact receipt costs, invoice adjustments and excluded pieces separately for each currency.

- [Pause, resume or complete a build](docs/verification/m8-5-build-projects.md#set-build-status-and-permanent-use). Keep paused holds and individual wanted lists while excluding paused demand from combined sourcing. Record the intended use for each build and review the history of changes.

- [Check deliveries before ordering missing project pieces](docs/verification/m8-5-build-projects.md#receive-missing-pieces). Follow a matching receipt from a plan or wanted list to putaway. Count each piece toward coverage after confirming its bin.

- [Substitute another color](docs/verification/m8-5-build-projects.md#substitute-a-color-on-one-plan) for a chosen quantity on one build. Keep the original holds, check the updated shortage and see the exact catalog entries and reason in project history.

- [Review the saved project from a buyer shortage](docs/verification/m8-5-build-projects.md#review-a-hold-requested-by-a-buyer). Check both names after a rename, choose which hold to release and follow the receipt back to the remaining pieces.

- [Reserve pieces for a saved project](docs/verification/m8-5-build-projects.md#reserve-pieces-for-a-saved-project) against the exact purchase, delivery and bin. Release all or part of the hold and check the remaining shortage. Existing standalone holds retain their original identity.

- [Review missing pieces](docs/verification/m8-5-build-projects.md#review-a-wanted-list) for one build or all active projects. Verify the BrickLink matches, download a local parts wanted list and import reviewed XML into a separate draft.

- Sort build projects by priority or by the share of required pieces available. New projects start at 5 on the original 1 to 10 scale, with 10 first.

- [Check shared requirements](docs/verification/m8-5-build-projects.md#compare-active-projects) to spot when plans that look feasible separately need more pieces than are available together.

- [Build projects](docs/verification/m8-5-build-projects.md) saves named plans with exact item requirements and priority. Inspect available pieces by bin, missing quantities and changed catalog entries. Each plan checks received stock independently without claiming pieces.

- [Review a blocked catalog mapping](docs/verification/m7-workstation.md#resolve-a-blocked-catalog-mapping) on the original record. Filter for entries that need only a mapping check and keep incomplete or restricted records blocked.
- [Add another color or condition](docs/verification/m7-workstation.md#add-another-color-or-condition) from a confirmed part in Add Part or Catalog. Pick an exact match or register a new variant without entering the part number again. Count and confirm its bin separately.

- [Select a page of inventory for recount](docs/verification/m3-receiving.md#queue-and-complete-a-recount), exclude individual positions and keep earlier selections while browsing. Check the exact list before queuing.
- [Recover a transfer](docs/verification/m3-receiving.md#recover-a-transfer) when a reply is lost and the retry exceeds a request limit. Workbench keeps unresolved moves pending and links confirmed transfers to the destination timeline.
- [Split a delivery across bins](docs/verification/m8-5-placement.md#split-one-delivery-across-bins) in Receiving. Resume the same receipt after a reload, check the remaining count and inspect the original cost and placements from Stock balance.

- [Check bin fit](docs/verification/m8-5-placement.md) before placing items. Configure measured item and bin dimensions, packing assumptions, cabinet order and mixing rules. Add Part and Receiving explain their rankings and compare fill before and after placement. Intake and transfers recheck the actual contents before committing a move.
- Configure bins for specific combinations of parts, minifigures and sets. Find a bin by accepted category or review one exact combination.
- In **Locations**, browse physical fill by cabinet and drawer. Review the actual parts in a bin before locking it and follow a locked part and color across recorded positions.
- Review legacy storage settings, aliases, category ratios and locks against a verified offline capture. The private report leaves the settings inactive.
- In **Add Part**, keep a counted entry when changing purchases by mistake. Choose whether to continue editing or discard the entry. Pending saves stay with the original purchase.
- Track required project management and assisted set analysis and intake separately from the manual stock workflows.

## M8 migration rehearsals

- [Compare received orders after a review](docs/verification/m8-operator-rehearsal.md#compare-received-orders-after-a-review). Two later reads can agree even when an order changed since the earlier review. The report keeps status changes, moves between filing lists and temporary differences visible for follow-up.

- [Keep the source stopped during recovery](docs/verification/m8-offline-migration.md#keep-the-source-stopped-during-recovery). Competing starts, manual marketplace actions and simulated order notifications now wait or fail while the rehearsal restores and checks the other copy. The larger restore also compares the original ledger again after checking the recovered service.

- [Rehearse a return from translated stock](docs/verification/m8-offline-migration.md#return-a-translated-opening-at-volume). Two isolated restores check that an order received during an outage reserves stock once. The larger example checks the original bins, costs and previous orders and keeps a seller quantity difference under review.

- [Review the switch and recovery together](docs/verification/m8-operator-rehearsal.md#review-a-milestone-rehearsal). Keep both measurements from one isolated run. Recheck the installed build, paired opening, simulator histories and expired decisions offline before reviewing the remaining holds.

- [Find bins by name during a count](docs/verification/m8-operator-rehearsal.md#reconcile-a-verified-pair). Private count sheets show the full location path beside each bin code. They warn about similar paths and refuse to print when the location records differ from the verified capture.

- [Retain shipment evidence during handover](docs/verification/m8-offline-migration.md#retain-recovery-measurements). Recovery checks now require both simulator histories and distinguish an unresolved shipment from an empty request queue.

- [Review a shipment after a lot number was reused](docs/verification/m8-offline-migration.md#read-a-reviewed-shipment). Private reports distinguish past picks and packing from current claims. The report shows whether the original listing matched another lot or was absent from the capture.

- [Check packing between captures](docs/verification/m8-offline-migration.md#check-packing-between-captures). The comparison now withholds a whole order line when the timing or bin evidence conflicts. Private reports show how supported deductions split across bins even when the totals balance.

- [Inspect sets during a bin count](docs/verification/m8-operator-rehearsal.md#inspect-sets-during-a-bin-count). Compare condition, completeness, box and instructions for each lot. A matching quantity can still require review when the contents differ or remain unknown.

- [Check shipment writes during handover](docs/verification/m8-offline-migration.md#check-shipment-writes-during-handover). The simulator checks that a delayed tracking update or an uncertain shipment result blocks a competing inventory writer, and that the buyer receives only one Drive Thru notice.

- [Measure the switch and recovery](docs/verification/m8-operator-rehearsal.md#measure-the-switch-and-recovery) against the approved 15-minute and four-hour limits. The installed rehearsal now times import through the final order and stock checks. A separate check evaluates a saved recovery receipt without repeating a backup.

- [Check manual corrections during an outage](docs/verification/m8-offline-migration.md#rehearse-order-catch-up-and-shipment-recovery). The installed rehearsal detects two offsetting quantity edits alongside a sale, preserves the reservation through a partial read and verifies the corrected listings twice.

- [Review related cases together](docs/verification/m8-operator-rehearsal.md#reconcile-a-verified-pair). Jump to a review group or a case number, compare related review entries from both captures and see which decisions have expired. Each case retains its original references and decision history. Compare the source values even when the same issue recurs.

- [Check both rollback outcomes](docs/verification/m8-offline-migration.md#compare-the-two-stored-rollback-outcomes) against the saved orders, allocations, shipment and publisher history. The installed exercise now returns the verified fictional records for an independent comparison after the simulators shut down.

- [Review bin discrepancies](docs/verification/m8-operator-rehearsal.md#review-a-physical-difference) independently of differences between imports. A new [restore exercise](docs/verification/m8-offline-migration.md#restore-a-larger-opening) verifies buyer reservations, exact costs and command replay on a separate cluster after a simulated outage.

- [Reconcile a verified pair](docs/verification/m8-operator-rehearsal.md#reconcile-a-verified-pair) against four disposable databases. Print blind count sheets, compare missing and extra stock by bin and retain the history of reviewed exceptions. [Recovery measurements](docs/verification/m8-offline-migration.md#retain-recovery-measurements) cover both fictional return paths and the simulated publisher handover.

- [Reserve unclaimed opening stock](docs/verification/m8-offline-migration.md#reserve-unclaimed-opening-stock) for a new paid order after two matching collection passes. Workbench shows the buyer, bin and quantity before confirmation and recovers a saved receipt if the connection drops. Competing claims and later order changes stay on hold.

- In Orders, [review competing requests](docs/verification/m8-offline-migration.md#review-sales-received-during-the-freeze) for the same opening listing. Compare each buyer’s request and reservations with the stock in each bin. Workbench shows how many pieces would still be missing if all eligible unclaimed pieces were used. No order is given priority.

- [Queue a mixed recount](docs/verification/m8-offline-migration.md#queue-a-mixed-recount) for selected positions or every match in Inventory. The receipt links each completed task to its first count. An emptied position stays closed even if pieces return.

- The [migration review sheet](docs/verification/m8-operator-rehearsal.md#review-changes-between-captures) now flags operations, lots and listing assignments found in only one capture. Review these records even when the stock totals agree.

- In Inventory, [count opening stock](docs/verification/m8-offline-migration.md#count-opening-stock) for one listing in one bin. A shortage pauses new picks from that position until an operator records an exact recount and closes the case. Existing reservations, build holds and item costs stay intact.

- The [migration review sheet](docs/verification/m8-operator-rehearsal.md#review-price-repair-and-packing-evidence) now lists flagged asking prices, figure custody checks and disputed packing allocations. Each case points to the original comparison row.

- The private [discrepancy register](docs/verification/m8-operator-rehearsal.md#review-changes-between-captures) now gives changed queue entries, fulfillment steps, acknowledgements and lot evidence a pending case when the original key appears in both captures. It also flags changed lot assignments for shared listing numbers. Check additions, removals and one-sided listings separately.

- [Inventory search](docs/verification/m8-offline-migration.md#search-mixed-inventory) now finds admitted opening parts and new receipts on the same page. Inspect a listing’s holds, bin quantity, shipped pieces and declared unit cost. Select individual receipt positions to recount them in a mixed bin.

- Workbench [bin inspection](docs/verification/m8-offline-migration.md#inspect-mixed-bins) shows new receipts alongside admitted opening stock. It separates pieces in the bin from pieces in totes, parcels and handed-off shipments. Opening reservations and build holds remain protected.

- The [offline review sheet](docs/verification/m8-operator-rehearsal.md#review-individual-discrepancies) separates bin and lot differences, exceptions, affected order lines and archive changes. Each case links to its evidence and stays pending for review.

- The [migration report](docs/verification/m8-offline-migration.md#verify-archived-records-by-original-key) now flags changes that leave table counts and projected fields unchanged. Reviewers can trace a record across two restricted captures by its original key without exporting its contents.

- Workbench [holds shipping for a new sale against migrated stock](docs/verification/m8-offline-migration.md#review-sales-received-during-the-freeze) when the order has no matching opening reservation. The hold also covers carrier handoff for parcels prepared before migration. Existing pick lists remain available as historical copies.

- Workbench [checks opening orders](docs/verification/m8-offline-migration.md#check-opening-orders-at-volume) against the latest observations without repeatedly expanding the full inventory for each reservation.
- [Profitability](docs/verification/m8-offline-migration.md#value-admitted-opening-inventory) shows admitted opening stock by bin and lot. Check remaining and shipped costs at the declared rate, then follow unmatched sales and charges to their evidence. The Bin positions CSV distinguishes receipt and opening stock and excludes units already picked.
- The [order financial CSV](docs/verification/m8-offline-migration.md#reconcile-opening-order-financials) includes handoffs from migrated inventory. It counts postage once per parcel, preserves exact item costs and leaves realized profit blank when the evidence is incomplete.

- New [opening shipments](docs/verification/m8-offline-migration.md#confirm-opening-shipments-in-the-simulator) use the existing simulator publisher. Workbench keeps a tracking receipt for each parcel and checks the status and a single Drive Thru for the order. An earlier local-only handoff keeps the entire order out of automatic dispatch.

- Workbench can [record carrier handoff for a migrated parcel](docs/verification/m8-offline-migration.md#verify-handoff-of-opening-parcels) in a fictional rehearsal. The receipt preserves the tracking number and exact item cost. Only the shipped pieces leave stock and their reservation. A lost reply can be recovered without a second deduction. This exercise keeps the publisher disabled.

- The [shipping rehearsal](docs/verification/m8-offline-migration.md#prepare-documents-for-opening-parcels) now covers migrated parcels. Workbench issues pick lists and packing slips, requires tracking for each postage record and flags earlier documents after a parcel or destination changes. Original copies remain available for reprint.

- Workbench can [pack reserved opening stock and inspect unpacked pieces](docs/verification/m8-offline-migration.md#pack-and-inspect-opening-parcels) in the isolated rehearsal. The order screen separates loose pieces from parcel contents and recovers a saved pack after a lost reply. Packing preserves exact costs and reservations. Carrier handoff for this stock remains unavailable.

- The [private movement comparison](docs/verification/m8-offline-migration.md#trace-a-quantity-difference) identifies each unexplained lot or bin change and the packing deductions used to calculate it. The operator summary links to the exact comparison without including its source identifiers.

- Workbench can [pick reserved opening parts and inspect returns](docs/verification/m8-offline-migration.md#pick-and-inspect-opening-stock) in the isolated rehearsal. The order screen shows exact movement costs and recovers a saved pick after a lost reply. Both receipt and opening picks share one tote per order. Cancellation blocks new picks and preserves the reservation.

- [Operation history](docs/verification/m8-offline-migration.md#review-operation-history) now cross-checks each fulfillment step and Workbench parent operation against its source. An unrelated completion cannot clear a pending request.

- [Reviewed opening stock](docs/verification/m8-offline-migration.md#count-reviewed-opening-stock-in-bins) now occupies space in the migration lab. Add Part, capacity checks and bin retirement count it alongside V2 receipts. Affected purchase-only views flag incomplete coverage. The backout check preserves any lab with admitted stock.

- [Fulfillment costs by order](docs/verification/m8-offline-migration.md#verify-fulfillment-costs-by-order) now distinguish customer claims within a shared bin. Receipt handoffs and returns use the same cost allocation calculation as the migration test. A split-parcel check preserves the exact cost of a partial return.

- [Opening custody by bin](docs/verification/m8-offline-migration.md#reconcile-opening-custody-by-bin) now separates build holds, customer reservations and unclaimed stock. The migration flags mismatched claims and traces a packed piece through shipment without a second deduction.

- [Stored opening costs](docs/verification/m8-offline-migration.md#verify-stored-opening-costs) now survive database restarts. The ledger checks the approved rate and every position before sealing. A shipment exercise reconciles remaining and reserved costs by bin.

- [Declared opening costs](docs/verification/m8-offline-migration.md#apply-a-declared-opening-cost) allocate an approved rate to existing listed units by bin, preserve the original values and keep future receipts separate.

- [Selling price comparison](docs/verification/m8-offline-migration.md#compare-recorded-asking-prices) shows price changes even when V1 recorded no price history. Reviews keep the original precision and distinguish missing prices from zero.

- [Awaiting Parts](docs/verification/m8-offline-migration.md#compare-awaiting-parts) tracks each bag and its receipts across snapshots. A repair and a new arrival now show up separately even when the hold count stays the same. New SQL captures reject malformed receipt payloads as evidence.

- [Historical packing review](docs/verification/m8-offline-migration.md#review-historical-packing) identifies corroborated minifigure color differences in unchanged shipments. It keeps missing listing links under review and counts a recorded deletion once when one order line was packed from multiple bins.

- The [deletion review](docs/verification/m8-offline-migration.md#trace-deletion-requests) now shows unchanged historical requests, missing dispatches and conflicting listing identities. A later lot that shares an old local number cannot supply a missing send record.

- The [operator reconciliation report](docs/verification/m8-operator-rehearsal.md) compares two fictional snapshots, separates unknown costs from paid amounts, and flags unresolved placements and work. Physical evidence and owner decisions remain separate.

- The [installed order rehearsal](docs/verification/m8-offline-migration.md#resume-a-batch-of-paid-orders) starts from a sealed opening and checks all 60 active orders after a mid-batch restart. The four-set shipment rehearsal now checks the original bins, set contents and listing terms before receiving stock.

- The [larger opening rehearsal](docs/verification/m8-offline-migration.md#check-larger-fictional-openings) checks 2,000 fictional lots and 100 orders. It detects a misplaced piece even when the overall count, bin balance and recorded cost still agree.

- [Shipment recovery](docs/verification/m8-offline-migration.md#check-custody-and-cost-before-a-recovery-deduction) checks the shipped balance against the parcel and receipt, keeps thousandth costs through rollback and rejects orders outside the recovery window.

- The [archived rate review](docs/verification/m8-offline-migration.md#compare-archived-listing-rates) compares earlier part costs with saved listing rates. It highlights empty listings, conflicting values and missing evidence while keeping unresolved costs unknown.

- The [operation comparison](docs/verification/m8-offline-migration.md#review-operation-history) flags changes to historical requests, targets and completion evidence. The opening ledger retains known targets and counters when a dispatch record is missing or invalid. No operation is replayed.

- The [snapshot comparison](docs/verification/m8-offline-migration.md#review-costs-across-an-inventory-reload) now flags a lost unit cost, changes to paid amounts and a listing that moves to a different local lot. It keeps both observations separate and checks when a lot was created before accepting a packing deduction.

- [Add Part](docs/verification/m7-workstation.md#check-exact-item-costs) carries per-piece costs to the thousandth through stock movements, shipments, returns, profit and exports. Schema 41 keeps previous receipt allocations intact. A blank cost stays unknown.

- [Reviewed shipment links](docs/verification/m8-offline-migration.md#check-historical-shipment-links) keep completed sales separate from current stock when a later reload reused an inventory number. The opening ledger preserves the original reference and any missing allocation evidence.

- The [independent schema check](docs/verification/m8-offline-migration.md#verify-an-independent-schema-reference) catches changes shared by two database copies before importing business records. Each opening ledger retains the reference and release fingerprints.

- The migration reader now checks each customer reservation and build hold against its original placement. A change to the wrong bin fails even when the lot totals still agree.

- The [paired ledger rehearsal](docs/verification/m8-offline-migration.md#follow-two-snapshots-into-v2) follows a late receipt and a shipment through two isolated V2 ledgers. Saved requests and uncertain tracking stay blocked. The shipment cannot deduct previously packed stock again.

- [Workstation journal checks](docs/verification/m8-offline-migration.md#verify-workstation-journals) now require both copies of each registered profile around the database snapshot. A pending request stays blocked even when the server has a matching receipt.

- The [purchase history review](docs/verification/m8-offline-migration.md#review-purchase-history) keeps each order amount once, shows differences at the original line precision and flags missing or conflicting references. Historical orders cannot create receipts or change inventory costs.

- [Listing comparisons](docs/verification/m8-offline-migration.md#compare-listings-with-bin-claims) flag cached quantities above the stock left after order reservations and build holds, even when the cache matches V1's order calculation. Sets keep their individual box and manual details.

- The [offline recovery checks](docs/verification/m8-offline-migration.md#check-database-and-application-coverage) now detect an outdated application directory, missing migration files and changes to restored rows even when counts stay the same. Database checks can proceed while workstation history is still missing.

- Both rollback exercises restore the same pre-outage PostgreSQL snapshot of fictional inventory. A separate [publisher handover](docs/verification/m8-offline-migration.md#test-exclusive-publishing-in-the-simulator) tests competing claims, stale connections and a lost reply across a V2 restart.

- [Rollback exercises](docs/verification/m8-offline-migration.md#rehearse-both-rollback-branches) recover a fictional missed sale and a later order after shipment in separate disposable targets. Replaying a recovery must preserve the original parcel, cost and reservation without another deduction or marketplace write.

- The [outage rehearsal](docs/verification/m8-offline-migration.md#rehearse-order-catch-up-and-shipment-recovery) follows a fictional order through a missed sale, an amendment, a parcel handoff and a lost shipment response. It checks that repeated reads preserve the reservation and that the simulator receives each shipping update once.

- Comparing two captures flags deductions in the wrong bin even when the overall stock count balances. Shipping a parcel that was already deducted at packing adds no second deduction.

- Migration review separates historical pricing recommendations from applied changes. It flags missing cached listings, unresolved notifications and disputed job evidence without replaying any requests.
- V2 records opening balances in an isolated, immutable ledger. Rehearsals verify exact location and cost splits, open orders, holds and prior deductions across two temporary databases and a retry. Operational inventory and publishing remain unchanged.

- [Offline rehearsal](docs/verification/m8-offline-migration.md) checks a source register and two fictional extracts. It keeps set contents separate, reconciles placements and reservations, flags prior packing deductions and records pending operations without dispatch. A read-only PostgreSQL probe checks keys, counts and schema changes.

## M7 workstation and Add Part

- Bag labels use the printer’s resolution to keep text at six points or larger even when margins reduce the printable area. The connector rejects text that cannot fit before submitting a print job.

- Receiving shows the number of unfinished figures and opens their purchase’s **Awaiting Parts** list. Clients that cannot show stock transformations must upgrade before reading affected histories or losses.
- The Windows connector checks the capture deadline again before sending a photo. Workbench distinguishes a local failure from an uncertain recognition request. Custom installations keep their own pairing, and a second connector cannot share an active station.

- **Verify pieces** keeps a separate inspection for each minifigure. Send incomplete figures to **Awaiting Parts**, combine shortages across bags, then use stock or untracked spares to finish the repair. Only tracked replacements reduce inventory and transfer cost.

- Add Part shows recorded offer prices and quantities for matching stock. Choosing one fills the new draft and leaves the earlier offers alone.
- **Condition notes** separates buyer-visible details from private receipt notes. Add Part offers six minifigure grades, quick flaw buttons and a buyer preview. Receiving groups matching descriptions across purchases and keeps distinct descriptions on separate offers.
- **Settings → Enforce bin locks** controls whether other parts or colors can enter an assigned bin. Add Part can lock a bin on save. Locations can assign or unlock individual bins. Pausing enforcement keeps the assignments and the usual piece limits.
- Add Part can search by a sourced color name and show a swatch beside its ID. A local reference photo follows one catalog variant and revision. Workbench sends only a small RGB preview and the source and usage rights you enter. The original image file stays on your computer.
- The selected part offers quick corrections to similar catalog colors with known swatches. Choosing a different color switches to that exact catalog variant.
- Add Part can preview the local IPEVO before station selection. A late recognition result preserves typed entry. Operators can review alternatives, register a missing color or correct the color of the same item while preserving the camera evidence on the receipt.
- Workbench confirms typed items, bins and totes. A signed-in station can inspect an interrupted shipping print and deliberately reopen the same saved document.
- Receiving can use a paired camera to suggest the part and colors. A stable scale reading and a sourced grams-per-piece measurement can propose a count for operator confirmation.
- Saved minifigures can print one bag label or hold it for deliberate release. Workbench tracks spool submission, operator inspection and reprint separately. [Add Part and workstation qualification](docs/verification/m7-workstation.md)
- Add Part keeps camera framing, editable identity, counting, pricing and bin choice on one bench. One save records receipt and placement. The operator can register a missing variant in place and retain the purchase and station for the next entry.
- Add Part remembers favorite and recently received color IDs in the current browser. Operators can reopen a saved bag label from its purchase, release a held label and reconcile its output without leaving the bench.
- The station measures scale stability over the full observation window at different report rates. Workbench explains when no reports arrived, when reports were unusable, and when readings failed to settle.

## M6 pricing and profitability

- Workbench records versioned currency rules, dated price-guide observations, manual prices and locks. An operator can preview selected lots and trace each authorized simulator price change to its publication result.
- Profitability traces merchandise, landed cost, fees, postage and refunds to dated evidence. It shows known cost coverage, purchase shares, remaining stock and estimates by currency.
- Data exports provide separate CSVs for offers, backing, receipt layers, bin positions and order financials. Each file includes control totals and missing-value counts. [Pricing, profit and exports](docs/verification/m6-pricing-and-profit.md)

## M5 order fulfillment

- The Orders workspace shows the next action, shortages, buyer terms and destination changes. Single-order picking records the confirmed bin, item, tote and receipt layer. Packing confirms the parcel contents independently.
- Operators can issue Letter or A4 pick lists and packing slips, reopen the original documents, and record purchased carrier postage and labels. Every parcel requires tracking before handoff.
- Enter every parcel’s tracking number in Workbench. The simulator workflow publishes all the numbers, confirms Shipped and then sends one standard BrickLink Drive Thru. Physical returns, inspections and external refund evidence have separate records. [Fulfillment workflow](docs/verification/m5-fulfillment.md)

## M4 BrickLink observations

- Workbench collects simulated order contents, budgets calls across workers, checks all inventory scopes or one lot, and tracks approved listing changes through readback. Operators can inspect an uncertain write and qualify a restored publisher before resuming. [Marketplace workflows](docs/verification/m4-marketplace.md)

- Operators can schedule received-order checks against the local simulator. After downtime the server checks both filing lists once, including orders filed while Workbench was offline. [Schedule order discovery](docs/verification/m4-order-discovery.md#schedule-scans-on-a-development-instance)

- Order discovery shows which orders still need their first accepted contents and which have an open review. Each order links to the retained revision and read evidence. [Order intake](docs/verification/m4-order-discovery.md)

- Workbench compares each bound simulator listing with its local offer. Operators can review the exact price and buyer-visible description, a missing lot, and quantity changes after a sale. [Set listing comparison](docs/verification/m4-set-lot-readback.md)

- Accepted simulated orders reserve eligible receipt stock. Workbench shows buyer shortfalls separately from count discrepancies and lets an operator choose a named build hold and exact release quantity. [Customer reservations](docs/verification/m4-customer-demand.md)

- Operators can confirm which local offer owns a simulated marketplace lot, retire the link, and trace a dated order line to its receipt positions. Saved order evidence survives later transfers. [Lot ownership](docs/verification/m4-lot-ownership.md)

- Select a discovered order to see its accepted header, item batches, lot quantities and original prices. Workbench keeps each amendment and shows the last accepted contents when a read needs review. [Order contents](docs/verification/m4-order-revisions.md)

- Workbench shows which received order IDs the local simulator last reported as filed or unfiled. An incomplete scan preserves earlier sightings and the most recent complete scan. [Received-order discovery](https://github.com/abrianbaker80/BrickVault-V2/issues/66)

- Workbench shows dated inventory observations from the local BrickLink simulator. Separate lot IDs preserve different buyer-visible descriptions for otherwise identical sets. Incomplete attempts retain the last complete quantities. [Simulated inventory observations](https://github.com/abrianbaker80/BrickVault-V2/issues/63)

## M3 receiving

- Receiving now records freight, fees and supplier discounts as separate purchase invoice entries. Each entry keeps its source. Workbench shows the known invoice total, the unapplied balance and any unknown amounts. [Purchase invoice entries](https://github.com/abrianbaker80/BrickVault-V2/issues/60)

- Operators can preview how much of a saved offer would go on public sale, into the BrickLink stockroom, or stay held back. The preview uses the offer’s current backing across all purchases. [Offer target preview](https://github.com/abrianbaker80/BrickVault-V2/issues/58)

- Receiving records a set’s original box and printed instructions separately. Operators can prepare distinct drafts for different contents and select matching stock from more than one purchase. Each contributing purchase keeps its own costs, currency and receipt history. [Set contents and offer backing](https://github.com/abrianbaker80/BrickVault-V2/issues/55)

- Receiving lets operators set the selling currency and manual unit price of an unpublished offer. Receipt costs keep their purchase currency. Transfer, stock-loss and withdrawal receipts show the recorded offer price. [Draft offer currency](https://github.com/abrianbaker80/BrickVault-V2/issues/52)

- The movement history keeps its source and destination buttons in place while Workbench refreshes the bin read and capacity status.

- Inventory now finds stock by a bin’s full alternate or former label, including stock on archived shelves. A recount of all matches uses the same search and filters. [Inventory label search](https://github.com/abrianbaker80/BrickVault-V2/issues/48)

- Added optional piece limits for storage bins. Locations shows the room remaining and records policy changes. Putaway, transfers and part-outs check the destination again when stock is committed. [Bin piece limits](https://github.com/abrianbaker80/BrickVault-V2/issues/45)

- Added alternate labels and archiving in Locations. Operators can look up a bin by its old or alternate label, count the stock on an archived shelf and transfer it out. Receiving, transfers and manual part-out require an active destination. [Bin labels and archiving](https://github.com/abrianbaker80/BrickVault-V2/issues/43)

- Added manual part-out in Inventory. Confirm the source and output bins, assign documented costs, and record retained, discarded or missing material. Each output links back to its purchase and source position. [Manual part-out](https://github.com/abrianbaker80/BrickVault-V2/issues/41)

- Added inspection when recording pieces found after a posted stock loss. Workbench tracks saleable and quarantined quantities against their original loss records and restores the receipt cost assigned to those pieces. [Recovery inspection](https://github.com/abrianbaker80/BrickVault-V2/issues/39)

- Added a separate confirmation for a shortage when a later count finds every piece in the same receipt position. Operators can reopen the resolution receipt from count history. [Exact recount resolution](https://github.com/abrianbaker80/BrickVault-V2/issues/37)

- Added quarantine and inspected release for pieces already in a bin. Workbench preserves their receipt cost and shows how many pieces remain available for a new offer, hold or transfer. [Quarantine and inspection](https://github.com/abrianbaker80/BrickVault-V2/issues/33)
- Added the operator's choice of which quarantined pieces were missing when posting a witnessed shortage. The loss receipt records the damaged and ordinary quantities and any selected reductions to draft offers. [Stock-loss decision](https://github.com/abrianbaker80/BrickVault-V2/issues/33#issuecomment-7155121127)
- Added voluntary withdrawal of backing from unpublished draft offers. Operators choose the receipt position, offer and quantity, and can reopen the withdrawal receipt after the offer reaches zero backing. [Draft offer backing](https://github.com/abrianbaker80/BrickVault-V2/issues/35)

- Added receipt-lot history across bins. A transfer shows the units and offer backing moved, and a delivery's cost appears once. [Inventory workflow](https://github.com/abrianbaker80/BrickVault-V2/issues/31)

- Added recount previews, a shared count queue and a receipt for each batch. Operators can freeze selected positions or every match to a filter, then see which targets were queued, changed, already queued or unavailable.

- Added a stock timeline to the Inventory position inspector. Follow transfers, witnessed counts, build holds, offer backing and posted losses to see how a position reached its current quantity. [Position timeline](https://github.com/abrianbaker80/BrickVault-V2/issues/29)

- Added stock-loss posting with operator-selected reductions per unpublished offer. A single receipt records the witnessed loss, the change in backing at that position and the receipt cost assigned to the loss. [Stock count and loss decisions](https://github.com/abrianbaker80/BrickVault-V2/issues/22)

- Added a stock adjustment review to open shortages. Operators can compare the latest count, recorded receipt cost, protected build units and each unpublished offer before posting a loss. [Stock counts and adjustments](https://github.com/abrianbaker80/BrickVault-V2/issues/22)

- Added named project holds on individual receipt positions. A witnessed shortage keeps each hold in place until an operator selects a project, quantity and reason for release. [Build holds](https://github.com/abrianbaker80/BrickVault-V2/issues/23)

- Added witnessed counts with bin confirmation, replayable receipts and a shortage case that protects the affected position. Each recount preserves the prior observation and original receipt cost. [Witnessed counts](https://github.com/abrianbaker80/BrickVault-V2/issues/22)

- Added the Inventory register for finding physical stock across bins, checking its receipt cost and following a selected position’s movement history. [Inventory register](https://github.com/abrianbaker80/BrickVault-V2/issues/19)

- Added confirmed transfers of receipt-layer stock with per-offer backing and per-bin movement history. [Transfer checkpoint](https://github.com/abrianbaker80/BrickVault-V2/issues/18)

- Added a read-only stock breakdown to the location inspector. Each bin shows its receipt layers, original delivery costs and offer backing. [Bin inspection](https://github.com/abrianbaker80/BrickVault-V2/issues/15)

- Added split purchase receiving, bin confirmation, cost coverage and manually priced unpublished offers to Workbench. The staged schema upgrade preserves the original instance. [Receiving and upgrade guide](docs/verification/m3-receiving.md)

## M2 isolated technical foundation

- Workbench verification can run the API tests and selected Firefox workflows during development. A protected merge with matching pull-request evidence gets a startup and operator sign-in check. [Workbench test cadence](docs/verification/m2-foundation.md#choose-checks-for-a-change)

- Protected private request and response fields in gateway diagnostics when a response is interrupted. The service still records the operational warning.

- Dedicated backup and restore qualification runs at major milestones. Routine releases keep product and staged rollback checks. Before a database migration, the controller verifies and retains a local encrypted point and queues it for normal nightly publication. [Hosted backup operations](docs/verification/m2-hosted-backups.md)

- The Windows backup task retries delayed OneDrive uploads within the same run and verifies the signed receipt and encrypted archive. The server continues to capture nightly. [Hosted backup operations](docs/verification/m2-hosted-backups.md)

- Restricted database cleanup to expired operator sessions. Existing instances can refresh the policy while stopped. A retained client kept its active session and original command receipts across the update and restart. [Foundation runbook](docs/verification/m2-foundation.md)

- Added the authenticated Vue Workbench, ASP.NET Core API and PostgreSQL reference register. Catalog and location commands retain their receipts across retries. Activity links recorded changes to the worker's result.
- Added a local TLS gateway, separate database roles, owner credential rotation, versioned migrations and an encrypted backup with release and data verification on restore. The runbook describes the qualification scope and outstanding production gates. [Foundation runbook](docs/verification/m2-foundation.md) · [M2 issue #6](https://github.com/abrianbaker80/BrickVault-V2/issues/6)
- Recorded the owner's authorization of M2 and direction to continue routine approved work through independent review and protected checkpoints. Major decisions return to the owner. [Decision register](docs/architecture/DECISIONS.md)

- Independent review verified workspace-bound retries, certificate trust scoped to the Workbench browser, database-aware readiness, credential rotation, and recovery into an independent cluster. The production hosting decision remains open. [Review record](https://github.com/abrianbaker80/BrickVault-V2/pull/7#issuecomment-7092744733)

- Added an off-host recovery point containing both the encrypted database and its exact release. Publication verifies a fresh provider download. Recovery restores into a new instance with its own credentials and identity for future backups.

- Added a supervised Linux guest, a private LAN gateway and a workstation-only Firefox launcher. Encrypted nightly backups use an independent controller and the existing storage provider. [Server setup](docs/verification/m2-foundation.md#run-workbench-on-the-private-server) · [Backup operations](docs/verification/m2-hosted-backups.md)

- Verified recovery from a signed cloud backup into a fresh Linux guest. After reboot, Firefox saw the original workspace, audit entries and command receipts. [Full-guest rehearsal](docs/verification/m2-foundation.md#rehearse-a-full-guest-rebuild)

## M1 design and framework comparison accepted

- Added two interactive visual directions with fictional inventory, receiving, fulfillment and recovery records. Both native inventory registers share the same task tests. [M1 review](prototypes/m1/REVIEW.md)
- The owner accepted U01–U03 and selected Workbench navigation and visual design and Vue 3 with TypeScript for the frontend. [Accepted M1 comparison](https://github.com/abrianbaker80/BrickVault-V2/commit/d5a3264dcf3650bbf91fb98a132bb31b74c9fb92) · [M1 issue #4](https://github.com/abrianbaker80/BrickVault-V2/issues/4)

## M0 engineering checkpoint accepted

- Documented the architecture plan, release-scope questions and owner decision register for BrickVault V2.
- Defined a pull-request workflow with a required repository check, checksum-pinned tooling and redacted secret scanning.
- Added project-scoped Architect, Builder and Reviewer roles, a fictional test fixture and a repeatable procedure for verifying independent review, correction and an owner-approval pause.
- Witnessed the Insiders sidebar complete five native assignments, correct the fixture after independent review and pause before the separate README edit. Witnessed revision [b731a22](https://github.com/abrianbaker80/BrickVault-V2/commit/b731a225964b7d102243960f0308c9e248a98fb8).

The owner accepted the engineering checkpoint at [2d88409](https://github.com/abrianbaker80/BrickVault-V2/commit/2d88409b5fb556316888d1282c08968ba5619c70). The checkpoint issue records G03’s post-merge synchronization check. The owner subsequently authorized M1. [M0 issue #1](https://github.com/abrianbaker80/BrickVault-V2/issues/1)
