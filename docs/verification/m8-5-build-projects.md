# Build projects

Track W03 under [M8.5](https://github.com/abrianbaker80/BrickVault-V2/issues/99). This checkpoint covers saved plans, receipt-level project holds, checkout and inspected return, confirmed personal use, finished items, their drafts and confirmed simulator links, feasibility against received stock and local wanted-list XML.

## Plan a build

1. In **Build projects**, choose **New project**. Name the build, set its priority and add optional notes. New projects start at 5. Priority runs from 1 to 10, with 10 first. Ties use the project name.
2. Search by number, name, variant, condition or color ID. Check the exact identity, source and condition before adding the item. Enter the total number required. Use one line per identity. Enter in the quantity field returns to search.
3. Save the project. Open it again after a reload. Compare the required, available and missing pieces by line. **Missing items only** filters the display. A bin link opens its recorded stock for inspection.
4. Use **Edit project** to revise the requirements, change priority or archive a plan. Open **Archived** to review or reactivate a saved plan. Check for the new revision and keep the old receipt.

A plan supports up to 500 distinct catalog entries, each requiring 1 to 1,000,000 units. Estimates use one consistent read of received stock. Each project is evaluated independently. Priority does not allocate pieces between plans. Only an explicit hold reserves pieces. Two projects can both depend on the same unclaimed pieces.

Choose **Most covered first** to compare the fraction of required pieces available to each project. The percentage rounds down to a whole number. With eight of nine covered the score is 88%. Even one missing piece keeps a project below 100%. Ties and shared requirements use priority order.

Earlier draft priorities above 10 appear after the regular queue with **Review priority**. Choose a priority from 1 to 10 before editing. Exact retries and archiving an unchanged plan retain the recorded value.

## Set build status and permanent use

Choose **New project** or **Edit project**. Set **Build status** to Planned, In progress, Paused or Completed. Open a saved project to see **Build history**. Check the name, status, intended use, revision, timestamp and command ID. Each save records another revision. Earlier revisions remain unchanged. Before schema 64, projects had no recorded workflow. Show these as planned with the choice still open in the current queue and keep the original history unclassified.

**Paused** keeps each existing hold and the project's own wanted list. If a catalog entry changed, pause without changing any other fields. The saved identity and holds stay intact and flagged for review. Its requirements leave the combined list and shared shortage comparison until resumed. Held pieces are still unavailable to every other plan. The Active queue includes paused projects for review. Use the Paused filter to find them directly. A completed project leaves sourcing. Release or reconcile its holds before marking it complete. You can find it under Completed, edit it again or archive it.

Under **Permanent use**, choose **Personal use** to retain consumed cost on this project, or **Finished item for resale** to assign it to one finished item. You can choose **Decide later** during planning. These are instructions for permanent use. Saving a choice, completing or resuming a plan never moves pieces, posts cost, creates inventory or publishes a listing.

**Verification.** Create two projects needing ten and seven of one item with eight pieces free. Reserve two for the first plan. The combined list needs nine. Pause the first plan. Its own list still needs two, and the combined list now needs one because the second plan can use only six. Resume to restore the combined shortage of nine. Verify the original hold and purchase balances before and after. Confirm the individual XML contains two missing units. Pause from a second session during the download check and confirm the earlier approval is cleared. Race completion with a reservation and check that only one operation commits. Verify the history across edits, exact retries, pagination and a schema 63 to 64 stopped-copy upgrade.

## Pick by bin

In an open project choose **Pick by bin**. Follow the registered labels in numeric order within each prefix. At each bin, match the item, color, condition, purchase and delivery before taking a piece. Each checkout or return uses the same receipt and label checks as the requirement view. **Show only pieces to pick** hides pieces already checked out and requirements still awaiting a reservation.

The four counts describe different work. **Checked out** counts eligible pieces already at the build. **To pick** counts verified holds still in storage. **To reserve** counts requirements without a hold, including those with enough stock available. **To review** counts protected pieces with a shortage, buyer conflict or catalog change. Resolve an issue from **Review hold** or use **Review requirement** for a reservation. **Show requirements** returns to the full plan.

Check two bins with suffixes 2 and 10. Verify the same part from two different deliveries stays separate in the project bin. Check out both receipts, return one, and confirm the other receipt stays reserved. Check at phone width with the stock of a competing plan unchanged.

## Check out and return pieces

1. Open **Build projects** and select a plan. Find a held receipt by item, bin, purchase and delivery. Use **Manage holds** first if the project has no reserved pieces.
2. Choose **Check out**. Select a different active bin registered for the build. Check the count, fit, capacity and lock. Confirm both physical labels. Confirm the checkout once. If the response is lost, use **Pending confirmations** before moving anything else.
3. Look for **Checked out** at the destination. Choose **Inspect transfer destination** to trace the movement. Checkout preserves the receipt, on-hand total, cost, offer backing and project coverage. The project still owns the reservation. Other builds cannot claim those pieces.
4. Choose **Return pieces** at the project bin. Count the pieces going back, select the receiving bin and confirm both labels. Check the item, color and condition. Confirm the return only for inspected pieces. Uncertain pieces stay protected. The returned quantity becomes free stock. No offer is created.
5. Try three reserved pieces. Check out two. Check that one remains held in the original bin and two are checked out. Return one. Check one held in each bin, one newly available and unchanged stock and offer totals. A generic release must fail on the checked-out hold. Repeat with a stale project, a competing checkout or a wrong destination label. No partial release may survive a rejected move.

If the catalog name changes during checkout, use **Review hold** from the pick list. Compare the original and current names and revisions. An inspected return can proceed when every other field still matches. Select an eligible receiving bin. The recorded lot keeps its original revision. A changed item, variant, color, condition, completeness, source or eligibility still blocks the return. Leave uncertain pieces protected and use quarantine for inspection.

Use the custody command ID to read the scoped receipt at `GET /api/v1/build-projects/{projectId}/custody/{commandId}`. It links the original hold, release, transfer and replacement hold when applicable. A checkout advances the purchase by three revisions and a return by two. The plan revision stays unchanged. Verify that repeating a lost command returns the original movement. A retry size rejection requires matching evidence before clearing the pending entry.

### Resolve damage or missing pieces

Choose **Quarantine pieces** at the checkout if an item is damaged or its catalog identity changed. Review both identities when they differ, confirm the current bin label, quantity and reason, then separate those units in the bin. Check the quarantine receipt. The named quantity leaves the project and stays unavailable in that position. A later quarantine release requires its own inspection.

Buyer demand attaches to a receipt position. While any pieces there are checked out, free units from a quarantine release can move to another bin for sale. The checkout position becomes eligible for new offer backing after the last checked-out unit leaves protection. Verify that backing fails before that point and succeeds afterward. Other positions in the same bin remain independent.

For a missing piece, record a count at the project position. Follow **Review shortage** from the project. Check the latest witness and any missing pieces from quarantine. If the checkout cannot be covered, review the project name, revision and shortfall before choosing **Release missing pieces from this checkout**. Posting records the release and stock loss together. A mistaken count still uses recount and closure. No loss follows from declining the release.

Check three checked-out pieces with one damaged and two missing. Quarantine one. Count the one present, confirm that none of the missing pieces were from quarantine, and post the other two as missing from the checkout. Confirm one physical unit, one unavailable, zero reserved, unchanged offers and the exact cost of the two lost units. Retry both commands and verify no duplicate postings.

## Trace a project movement

From **Build projects**, open the plan and choose **Project movements** below the requirements. The first page shows up to 25 movements, newest first. **Earlier movements** adds the next page. **Refresh movements** reads the latest page again. Check the read time and project revision when using an older view.

Each row shows the build name and revision at the time, original item and condition, quantity, recorded bin labels, purchase and delivery. Follow the lot even after a position empties. A return, quarantine or loss carries the same checkout ID as the original movement. For a loss, the row counts only pieces released from that checkout. **View receipt** opens the full posting, which may include other units.

Check a checkout followed by 25 partial returns and a final return after renaming the project. Read both pages, archive the plan, revise the catalog description and check the original receipts. A cursor from another project or later revision must fail. Verify the links for a quarantine and a witnessed loss at phone width and confirm the stock remains unchanged after reading.

## Review material costs

Open a build with held pieces and choose **Review material costs**. Check the intended use, the estimate for each currency and the purchase and delivery behind each amount. For a mixed receipt, match each bin and quantity to its own item, color and condition. **Refresh costs** checks the latest receipt and invoice data. If a reservation or its eligibility changed, use **Refresh projects** and reopen the preview. A routine refresh keeps the timestamped estimate open while the plan and holds match. An earlier estimate cannot confirm a later use.

A hold reserves a quantity at a bin. Its final cost depends on which receipt units are still on hand when consumed. The estimate uses the earliest open units of each delivery, once across all bins for the selected project. A shipment, a confirmed loss or a recovered piece can change that order. Separate previews can use the same cost units. Never add previews across builds.

- Compare the recorded item cost with allocated invoice charges and discounts. An explicit zero is a known cost. Missing or unverified prices stay unknown. An unresolved charge or an unknown item cost hides that currency's total while preserving known amounts.
- Check excluded quantities separately. A stale catalog identity, open shortage or customer priority review keeps the hold protected and excludes its pieces from the estimate.
- The read leaves stock, reservations, cost records and offers unchanged. It cannot complete a project, consume pieces or create sellable inventory.

**Verification.** Hold three pieces at USD 0.001 each on a paused resale build. Confirm USD 0.003 then add USD 0.10 freight and check USD 0.103. Add an unresolved fee and verify the incomplete warning. Also check split bins, a prior loss and recovery, a partial release, a changed catalog revision, independent currencies, a known zero and an unknown cost. Check that two different items from one mixed receipt retain their identities and that an unchanged background read preserves keyboard focus. Compare the protected pieces and purchase revisions before and after each preview.

## Record personal use

Choose **In progress** and **Personal use** for a saved build. Check out every required quantity from its receipt or verified opening reservation. Resolve shortages, disputed holds, stale catalog records and outstanding requirements first. A change of status alone records no use.

1. Select **Review personal use**. Compare the exact receipt quantities, known item cost and allocated supplier charges by currency. Unverified amounts and untracked repair materials stay visible as incomplete. They never acquire an assumed zero price.
2. Check the physical items, enter each project bin label once and count each receipt and opening reservation separately. A registered alternate label is valid. Changing any label or count clears the final confirmation. Cancel if the quantities differ.
3. Choose **Confirm personal use** only after the physical build is complete. This permanently removes those pieces from stock and ends their reservations in one transaction. The build becomes completed. The recorded plan can be archived. Use a separate project to make another copy.
4. In **Recorded personal use**, open a source receipt and **Source evidence**. Confirm the item, quantity, scanned bin and original cost slots even after the bin empties. **Project movements** shows one personal use entry per receipt checkout. **Recorded opening materials** lists each opening reservation and its separate declared cost. No listing, buyer sale or finished stock is created.
5. Use **Refresh recorded costs** after an invoice changes. A dated supplier adjustment follows the original consumed slots. Financial reports record the material and adjustment as transfers of cost. They do not create a second purchase expense.

The endpoint accepts 1–2,000 exact checkouts in total. Sort each input list by ascending hold ID. Keep each purchase’s revision from the review. A receipt split across bins uses disjoint earliest open units of that receipt. The purchase advances once per release. An incorrect label or changed purchase, plan, reservation or quantity rejects the entire posting. Send `X-BrickVault-Project-Use: 1` to read posted plans, history pages containing permanent use and return receipts with a reviewed catalog revision. Older readers receive HTTP 426 for these records. A movement page through an earlier revision remains readable.

### Use opening pieces in a personal build

A personal build can use just opening pieces or a mix of purchases and opening pieces. Check out the full reservation to an active project bin. If a bin was retired, inspect and return the pieces before checking them out again. Linked historical holds cannot be spent. An opening reservation requires current, complete off-sale evidence at confirmation. Resolve disputed counts, incomplete buyer reviews, or changed listings first.

In **Review personal use**, compare **Opening material costs** with the purchased materials. Confirm the project bin and the physical count from each source. The completed build keeps the opening listing and declared basis. The purchase keeps its original cost and any later allocated charges. **Opening stock valuation** separates pieces used in personal builds from shipments and stock on hand. In **Profitability** open **Evidence** for the posting date to trace the opening amount to the completed project. **View all materials used** in project movements focuses the complete record. **Inspect original opening position** shows the remaining bin count and personal-use quantity. The original bin count stays as witnessed. The used pieces leave the project bin, close their hold and cannot be returned or offered. For resale, choose **Finished item for resale** before posting instead.

Clients send `X-BrickVault-Project-Opening-Use: 1` for a mixed or opening-only posting, its evidence and positions with a consumed quantity. A prior client can still read receipt-only evidence. A stale identity, checkout, project, label or quantity rejects the entire posting.

Run `python -B scripts/migration/verify_opening_personal.py` and repeat with `--workbench` against a disposable release. Verify two opening units at a declared USD 0.001 each and one purchased piece in the same bin. Check that a rejected command leaves both quantities protected, that a lost response replays the same receipt, and that the original buyer's units stay reserved. Repeat the service test without a purchase.

**Verification.** Use two bins from one receipt of three units costing USD 0.011 in total. Use two units in a personal project. The first two units cost USD 0.007 together and the remaining stock costs USD 0.004. Add USD 0.05 freight. The posted materials receive USD 0.03 and remaining stock USD 0.02. Check separate unknown-cost and mixed-currency receipts, a duplicate confirmation and the original evidence after archiving. On a lost response, reopen **Pending confirmations** and retry the saved command. If a retry is too large, clear it only after checking every input against the original receipt. A mismatch must leave the original command pending.

### Check the original purchases

Expand **Cost by original purchase** on the recorded build. Compare each original purchase’s item cost, signed supplier adjustment and adjusted cost to the recorded total for its currency. Multiple bins from one delivery count once for the exact quantity used. The receipt read accepts `X-BrickVault-Project-Sources: 1` to include this breakdown. Reads for older clients and command recovery keep their existing shape.

- Use a fictional USD 15 figure and one of three donor parts from a USD 15 purchase. Record the personal build and check the USD 20 cost. Apply USD 15 freight to the donor purchase. Refresh and confirm USD 15 from the original bag and USD 10 from the donor purchase, including USD 5 in freight. A subsequent USD 18 donor discount gives USD 4 from that purchase and USD 19 total. Neither read changes the two remaining donor pieces.
- Repeat with a missing piece recovered from the original bag. Only the bag purchase contributes. An untracked spare, an unknown item cost, pending charges or purchase origins that cannot be reconciled prevent a breakdown for that currency. Check that verified amounts in other currencies remain separate and visible.
- Check two bins from a single receipt and compare original item and adjustment sums individually. Reject a response that increases an item cost and offsets it with an equal credit. Earlier verified amounts keep their last check time.

## Record a finished item

Use **In progress** and **Finished item for resale**. Check out the exact materials for one complete physical build. Keep unfinished work in checkout. If the finished item has no eligible catalog identity, leave the pieces protected until the correct identity is available.

1. Open **Review finished item**. Verify every project bin and the count used from each receipt and opening reservation. Compare the known item cost and supplier adjustments for each currency. Up to 2,000 checked-out positions can participate.
2. In **Find finished item**, select the exact catalog entry. Check condition, completeness, variant and color. For a set, inspect the box and printed instructions separately. Both questions require a choice.
3. Choose the **Finished item bin** and read its physical label. Confirm the one item and its consumed materials together. A stale item, invalid label, unsuitable bin or changed receipt rejects the transaction. Check the original project before retrying a lost response. The same confirmation returns the existing receipt.
4. Under **Recorded finished item**, choose **Inspect finished item**. Confirm one unlisted unit and the inspected details. Follow the link back to posted costs. Verify **Project movements**, including the source receipts. Archiving the project preserves the stock position, original identity and links.
5. Check the bin count, **Inventory** and **Financials → Inventory**. The unit is held separately from supplier receipts. It has no purchase of its own and does not back an offer. Current valuation follows the original material units. Unknown costs remain incomplete and currencies stay separate. Select individual eligible receipt or opening positions when recounting a mixed bin.

If the destination is full, close the review and reopen it to select a different bin. You can enter labels and counts while Workbench refreshes the project. Confirmation stays paused until the records agree. If the plan or materials changed, close the review and check the updated project before trying again. The same checks apply to **Review personal use**.

**Stock export.** One `project-output` row carries the physical unit in the positions CSV. For multiple currencies the unit has no single currency. Separate `project-output-cost` rows for the same position carry native amounts with zero additional units. No supplier purchase is invented. Check the totals by currency, including missing amounts and zero costs.

**Verification.** Post two pieces from a fictional USD 0.011 receipt containing three pieces. Verify USD 0.007 in the finished unit and USD 0.004 in stock. Add USD 0.05 freight and reconcile USD 0.03 and USD 0.02 respectively. Repeat with an unknown second currency. Confirm no merchandise revenue, offer or new payment. A duplicate confirmation must create one unit. Change the requested contents on a retry and verify rejection. Test bin capacity, a mismatched physical label, missing box or instruction decisions and a stale catalog revision. Verify the recorded identity after a catalog rename. The finished stock contract uses `X-BrickVault-Finished-Stock: 1`. Earlier readers must update to see a response containing a finished unit.

### Finish a build with opening stock

A project can use opening pieces alone or alongside purchases. Only fully checked-out, verified off-sale reservations can be used. A linked historical hold cannot be consumed. Resolve outstanding count, listing and buyer reviews first. Review the exact quantity and label for each source and confirm the completed item once. If a refresh is checking bin eligibility, wait for confirmation to become available. An archived bin or changed identity needs a new review.

The destination may be the project bin. Only pieces actually consumed there free space there. Choosing a different bin does not free space at the destination. Fit and content restrictions still apply. The result is one unlisted item. No sale, order or publication follows from confirmation.

Under **Profitability → Inventory** compare **Known item cost** with **Includes owner-declared opening basis**. The latter is already part of the cost. Under **Evidence**, trace the dated transfer to the project, finished unit and original opening position. Supplier adjustments apply only to receipt materials. An opening declaration has no source purchase, so the entire sale estimate remains unallocated under D28. The original position keeps the quantity used even after the finished item is lost or recovered.

For the API, send `X-BrickVault-Project-Opening-Finished: 1` alongside the opening-use and finished-stock capabilities. `openingItemMinor` is the declared portion of `knownItemMinor` in that currency. A known total that includes this basis is marked `includes-opening-declaration` in the positions export. Partial and mixed-currency costs keep their coverage labels.

Run `python -B scripts/migration/verify_opening_finished.py` and repeat with `--workbench` on a disposable release. The fictional mixed build uses two opening pieces worth USD 0.002 together plus one receipt piece worth USD 1.00. Confirm USD 1.002 in stock, add USD 0.30 freight to the three-piece receipt and confirm only USD 0.10 transfers to the finished item. Check loss, recovery into quarantine and inspected release. Reconcile unknown costs in the same and different currencies. Retry a lost posting and confirm one output and the same receipt.

## Create a finished item draft

A resale build produces one unlisted unit. Creating a draft is a separate decision. In **Inventory**, open the exact finished item and match its project, item number, variant, condition and bin. For a set, compare the box and instructions with the physical set.

1. Under **Draft offer**, choose **Create draft offer**. Confirm the bin label, enter a selling currency and unit price, and record the reason. Check the terms and choose **Confirm draft offer**. This assigns the unit to one unpublished offer. The material cost and physical quantity stay the same.
2. Open **Draft offer history**. Verify the offer ID, price, bin, contents and confirmation. After a lost response, retry the original entry in **Pending confirmations**. Verify that the receipt is unchanged and that only one draft was created.
3. Transfer the finished item. Verify the backing follows the same item to the new bin. The earlier history keeps the original label. For a linked item, [retire its simulator link](#confirm-a-finished-listing-link) first. To clear the draft, choose **Withdraw draft backing**, verify the current label and terms, and choose **Confirm withdrawal**. A replacement draft receives a new ID. Search Inventory by either offer ID to inspect the same item. For a lost item, use **Lost or quarantined finished items**.
4. Record a discrepancy. The draft stays attached during review. A linked unit stays protected during a discrepancy. For an unlinked draft, a loss requires selecting the exact offer for reduction before confirming the missing unit. Verify the resulting loss and reduction share a receipt. Recovery restores stock only. Check the unit again before creating another draft.

The positions export counts a backed unit once even with multiple cost currencies. Compare **Offers** and **Offer backing** with the same ID. The source is the finished position, with no invented purchase, delivery or marketplace lot. Closed drafts retain their original price with zero backing. Draft prices never create order revenue.

Send `X-BrickVault-Finished-Drafts: 1` for finished draft history and changes. Create and withdraw require current stock, inspection and draft revisions. Historical losses carry the selected offer and its prior version only when they reduced a draft. Use `finished-drafts.spec.ts` for the browser workflow and `FinishedDraftTests.cs` for conflicting writes. In the disposable opening scenarios verify currency precision, export totals, client compatibility and recovery.

## Estimate a finished draft by purchase

Open **Inventory**, inspect the finished item and choose **Estimate purchase shares** under its active draft. The price comes from that draft. Each purchase’s weight comes from the original material cost of the exact pieces used plus its allocated charges and discounts. The planning estimate uses reserved pieces. The finished estimate uses the permanent consumption record, even after the remaining stock moves.

- For a fictional USD 100 draft built with USD 15 and USD 5 of material from two purchases, expect USD 75 and USD 25. Add USD 10 freight attributable to the second purchase’s consumed pieces. Refresh and check for USD 50 each. The draft price stays USD 100.
- Keep the entire amount unallocated if any opening pieces contributed, a source is uncertain, a cost or charge is incomplete, currencies differ, any purchase has negative material cost or the total cost is zero. For a mixed build with a declared opening basis, verify the cost still appears in inventory valuation.
- Change the draft while an estimate is loading. Verify the earlier result cannot reappear under the new offer. A disputed count, archived bin, obsolete catalog revision or closed offer prevents a fresh estimate. Neither calculation nor refresh creates a sale, recognized profit, invoice charge or stock movement.

The read-only estimate requires the current position and offer IDs. Workbench checks the returned project, offer, draft version, stock revision, inspection version, currency and total. Verify with `FinishedDraftEstimateTests.cs`, `finished-share.spec.ts` and `python -B scripts/migration/verify_opening_finished.py --workbench` on a disposable release.

## Compare a finished draft with a simulator lot

Open **Inventory**, inspect the finished item and choose **Compare a simulator lot** under its active draft. Enter the simulator inventory ID from **BrickLink inventory** and choose **Compare stored lot**. The comparison reads saved observations. It makes no request to the simulator or the live store.

1. Check the start time of the latest attempt. Both the public and stockroom reads must have succeeded. The attempt must have started after the draft and the latest transfer, inspection or change in availability. If the attempt is incomplete or too old, collect a new observation before comparing again. A missing ID in a qualifying read is reported separately. Older reads cannot fill gaps.
2. Check the item, condition, completeness, color, bin and one-unit quantity. Compare the observed USD price, buyer-visible description and observation time with the draft. A missing price stays unknown. A different currency requires separate verification. For sets, confirm the box and printed instructions individually. Even a matching description cannot verify those contents.
3. Review current and retired ownership and any link to opening inventory. Consuming the original pieces never transfers their listing ID to the build. Change the ID while a response is pending and verify the earlier result stays hidden. Withdraw and replace the draft and check that the selection clears.
4. Check that the comparison creates no link, publication, reservation, financial entry or job. It grants no permission to sell. [Receipt-backed lot confirmation](m4-lot-ownership.md#confirm-a-lot) applies only to receipt offers.

Run `python -B scripts/foundation/verify_finished_comparison.py` against a disposable release with loopback simulators. Use `python -B scripts/migration/verify_opening_finished.py` to check original listing IDs after consumption. The focused service and Workbench tests are `FinishedDraftComparisonTests.cs` and `finished-comparison.spec.ts`.

## Review saved orders for a listing

After comparing a simulator inventory ID, choose **Review saved orders**. A listing can appear in an older order for another unit. Review the historical order line before making any decision about the finished item.

1. For each order, open the last saved revision that included this ID. Check its quantity, date, description, price and exact contents against what the buyer ordered. A new revision can change the quantity or remove the entire line. Compare the matching revision number with the latest saved revision and status.
2. Check the latest read and any outstanding review. An interrupted read can leave an older order on screen. Follow the link to buyer reservations for the current obligation. An empty page says only that no accepted revision in that range mentioned the ID. It cannot clear a buyer claim or establish the absence of new orders.
3. Review additional pages in descending order of order number. Use the link for the original lot on an amended order and verify it opens the earlier revision. Change the simulator ID mid-request and check that no earlier results appear. Returning to this view must never resolve the order or bind the finished unit.

Run `python -B scripts/foundation/verify_inventory_orders.py` on the isolated release. Check the 20-order page boundary, amendments and outstanding reviews. Verify the links and late responses in `finished-comparison.spec.ts`.

## Confirm a finished listing link

Only use this workflow with an existing simulator listing. Linking records which physical unit belongs to that listing. It cannot create or change a marketplace listing.

1. In **Inventory** open the finished item and [compare the listing ID](#compare-a-finished-draft-with-a-simulator-lot). Review the saved orders. Choose **Review listing link** only for a matching public listing of one unit with the exact USD price. Check the complete buyer-visible description. Confirm the actual bin label and inspect the physical item. For sets, enter box and printed instruction presence separately. If any detail disagrees, stop and correct the underlying record.
2. Record the reason, confirm the terms and physical check, then choose **Confirm listing link**. Check the exact ID on the finished item. In **Listing ownership history**, check the time, bin, price, description and receipt. If the reply is lost, retry the original entry in **Pending confirmations**. A retry returns the recorded decision once.
3. Check **Offers** and **Offer backing**. Both associate the simulator ID with this unit. Its material sources, cost and physical quantity stay unchanged. A different draft, receipt offer or opening position cannot take this listing ID, including after retirement. A linked item can still be counted. A discrepancy requires review and prevents ordinary withdrawal or loss of the protected unit.
4. To retire the link, first verify that the same one-unit listing has moved to stockroom A and the physical unit is present. Use a new complete read after linking. Compare again, choose **Review link retirement**, check the bin, set contents and unchanged buyer terms, then choose **Confirm link retirement**. Missing inventory, a different description, unresolved customer demand or an incomplete read cannot justify retirement. The draft stays backed until separately withdrawn. If the catalog name changed, check the original linked item and terms for retirement. Estimates and new links still require the current catalog revision. Read both inventory scopes again after retirement before comparing a different listing for this unit.

On a disposable release run `python -B scripts/foundation/verify_finished_ownership.py` for replay, competing claims, protected loss, buyer holds and export checks. Use `finished-ownership.spec.ts` for confirmation and interrupted replies. Schema 78 starts with an empty ownership history. The database serializes claims across stock origins and preserves both decisions without queuing marketplace writes.

## Reserve a finished item for a buyer

1. Link a fictional set to a simulator listing. Read an open simulator order placed after the link took effect. Match the listing ID, variant, description, USD currency and exact unit price. A line added later needs observations bracketing that change within one continuous ownership period. An earlier order, changed terms or an unverified time requires review.
2. Open the finished item in **Inventory**. Follow the reserved order to buyer demand. Check the bin, the one reserved unit and any shortfall. Follow **Inspect finished item** back to the same unit. In-bin counts remain available until pick. Ordinary transfers, withdrawal, loss and link retirement cannot remove buyer protection.
3. Read a second matching order. The first verified claim keeps the unit. The waiting order shows a shortage. Confirm cancellation of the first order while the unit is still in its bin and recheck both. The earliest eligible waiting claim receives the unit. A quantity of two still leaves one short. Canceling the waiting line alone cannot release someone else's unit.
4. Change the description on a reserved line or read an externally shipped order. Verify the review warning and that the prior reservation stays protected. A later cancellation cannot settle uncertain physical custody.
5. Check the position export. The unit remains physically in its bin at unchanged cost. Buyer coverage replaces seller backing. The draft and link stay in history. A valid cancellation with no waiting buyer restores backing. [Pick the exact build](m5-fulfillment.md#pick-a-finished-build-and-inspect-its-return) separately from receipt stock. An inspected undo protects canceled picks until the unit returns to the bin.

Run `python -B scripts/foundation/verify_finished_reservations.py` with a disposable release. Include `finished-buyers.spec.ts` for an allocation arriving during transfer. Schema 79 adds the finished binding and one-unit coverage to demand events. Existing demands retain their prior evidence. Re-read affected orders through the simulator to check eligibility against the current link. A database upgrade alone cannot assign stock.

## Move a finished item

Open **Inventory** and inspect the finished item. Compare the project and its inspected contents with the item in your hand. Confirm the current bin and read the latest transfer if a move is in doubt. The initial stock revision is 1. Each transfer advances that revision independently of the plan and its source purchases.

1. Choose **Transfer finished item**. Select an active destination. Read the physical labels of the source and destination, enter both and give the reason. Registered aliases are accepted. A bin closed to arrivals may still be a source.
2. Choose **Confirm transfer** once. If the reply is lost, retry the original command in **Pending confirmations**. Check the recorded receipt before starting another transfer. If stock changed, refresh the inspector and reconcile the actual location.
3. Check the destination, revision, labels, time, reason and command under **Transfer history**. Older pages show up to 25 moves each. To correct a recorded move, confirm another move from the current bin. The assembly receipt continues to show the original bin.

**Verification.** Move a fictional item out and back using aliases. Verify the original sales status, set inspection, donor receipts, quantities, offers and costs. Check the new location in the register, bin balances, valuation and positions CSV. A full or unsuitable destination, incorrect scan, duplicate or stale revision must never add a second unit. Race two moves of the same item and two arrivals for one remaining space. Each race must admit just one arrival. Check saved history after a reload, a lost response, a retry rejected for size and a move during pagination.

## Find unfinished inspections

In **Inventory**, select **Finished items awaiting review** in the stock register. This searches all pages. Use the project name, item, bin label or ID to narrow the list. Item type and bin filters still apply. **Clear filters** restores the full register. Recount selections remain separate while you work through these items.

Open an item to check its recorded and observed quantities. A matching recheck keeps the item on this list until you explicitly close its review. After closure the inspector retains the receipt and the filtered list drops the item. Clear the filter to find the finished item again.

**Verification.** Include receipt positions, an uninspected finished item and several open reviews. Check matching totals and pagination when the first open review is beyond the first ordinary page. Narrow by bin, type and project name. Close one review, confirm the remaining items and restore a previous recount selection. Withhold the server's filter confirmation or return a closed review and check that Workbench reports an unverifiable response. Only a complete, confirmed empty result can show that there are no matching reviews.

## Count and inspect a finished item

In **Inventory**, choose the exact finished position, then **Count and inspect finished item**. Use the position and its project receipt to distinguish identical sets. This workflow covers one unlisted build. Receiving positions and opening balances keep their own counting workflows.

1. Read the physical bin label, including a registered alias, and enter the quantity observed for this position. Zero means missing. More than one means extra units need identification. Enter one only when you can inspect a single unit.
2. For a single unit, check the item, variant, color, condition and completeness. Record damage, differences or uncertainty. For a matching set, answer the box and printed instruction questions separately. A difference in either one opens review and preserves the posted set details.
3. Enter the reason and save. A discrepancy blocks transfers. Keep the recorded unit and material costs in the ledger while investigating. An observation cannot post a loss, add another unit, change a receipt, free space or create an offer.
4. Compare **Count and inspection history** with the transfer history. A clean recount saves new evidence and leaves the review open by default. To finish the investigation, physically recheck the unit and select **Close review after this recheck** before saving. Changing the count, condition, labels, contents or reason clears that choice. The closure links to the original discrepancy and retains every intermediate count.
5. If the reply is lost, retry the original command in **Pending confirmations**. A missing or conflicting receipt cannot settle a pending inspection. After a transfer, the previous count belongs to the former stock revision. A return to the same bin still requires fresh evidence.

**Verification.** Record a missing set with its original box and no printed instructions. Compare the observed zero with the recorded one in the register, bin, [valuation and positions CSV](m6-pricing-and-profit.md). Try to move it and check that the original record and costs remain intact. Inspect a different box state, save a clean recount without closing, then close on a matching check. Transfer the item and verify both receipts after reload. Confirm older clients cannot hide an inspection. Race two observations and a move against an observation. In each race only the first writer with current revisions can commit. Test 25-row history boundaries, archived bins, an interrupted reply and the original receipt after a schema 68 to 69 upgrade.

## Post a loss and recover a finished item

**Post a loss.** In **Inventory**, choose **Finished items awaiting review**. Open the exact build, check the current bin and its latest count, then choose **Post finished item loss**. Only a current zero count with an open discrepancy qualifies. Recheck the label, explain the loss and confirm it. The receipt identifies the observation, removes one unit from the bin and closes that discrepancy. The original count, consumed material slots and project remain in history.

**Record a recovery.** Choose **Lost or quarantined finished items** and search for the project or last bin. Lost items occupy no space. Open the original position, choose **Recover finished item**, confirm its last label and the actual destination, and inspect the item. A different active bin is allowed if it meets current capacity, storage and lock requirements. Record damage or uncertainty. For a matching set, check its box and printed instructions independently. The exact match returns one unlisted unit. Damage, uncertainty or different contents puts that unit in quarantine, where it occupies space and cannot move.

**Release quarantine.** Check the item again after repair or identification. Resolve any separate count discrepancy first. Choose **Release finished item from quarantine**, confirm the label and exact contents, give the reason and confirm the inspection. The unit stays in place. Even if the bin was locked or archived after recovery, a verified unit can clear quarantine there and move to a suitable destination. No step creates an offer.

**Check the evidence.** Verify the history links the loss to its zero count, the recovery to its loss and any release to the recovery. Retry a lost reply through **Pending confirmations**. A missing or inconsistent response must leave the original command pending. A later count or stock movement invalidates a new submission based on older evidence.

**Check the amounts.** Lost units leave current valuation and the bin positions export. Recovery restores the exact original slots, preserving each purchase, currency and unknown cost. Quarantine adds one physical unit and one quarantined unit. Release adds no units. In **Financials → Evidence**, use the loss ID to match the material entries. Choose **View finished item** to open the original position. For a fictional USD 0.007 share, verify a loss of 0.007, later freight of 0.03 while absent and matching negative entries on recovery. Freight effective after recovery belongs to the current item. These entries leave merchandise revenue unchanged.

## Estimate a sale by purchase

In **Build projects**, choose an open build marked **Finished item for resale**. Open **Review material costs → Sale by purchase**. Confirm the three-letter sale currency independently of the receipts. Enter the expected merchandise amount for the finished item, excluding shipping and order-level charges. Select **Calculate shares**. The estimate is read-only. It never creates stock, a listing or a sale. Personal builds and plans with no permanent-use decision have no resale calculator.

For a USD 100 sale, USD 15 of material from one purchase and USD 5 from another give the first purchase USD 75 and the second USD 25. Add USD 5 of freight to the second purchase and choose **Refresh costs**. Its weight is now USD 10, so the shares become USD 60 and USD 40. Editing the sale amount clears the old result. A refreshed estimate leaves the original invoices and stock unchanged.

1. Match all required quantities to eligible holds. Include each receipt unit once, even when the delivery was put away in multiple bins. A repaired figure uses the bag and the documented donor pieces. Pieces found in the original bag belong to that purchase. An untracked replacement leaves the sale unallocated, even after a subsequent part-out. Charge each original purchase its own allocated freight, fees and discounts.
2. Group the exact costs by original purchase before calculating shares. Use the cumulative monetary allocation from M6 in stable purchase ID order. The amounts reconcile to the whole sale at its currency precision. A documented zero receives zero when the total is positive.
3. If the build is only partly held, a hold is disputed, a price or invoice amount is missing, or the currencies differ, show the full sale as **Unallocated sale**. The same applies to a negative purchase weight, zero total cost or an output without enough evidence to split its material cost by original purchase. No other purchase inherits an unknown share.

**Verification.** Repeat with a single cent, fractional item costs, multiple deliveries from the same supplier purchase and a repaired figure. Check a late donor charge, a build with no holds, a sale currency different from the material currency, an unresolved fee, a changed amount during a slow response, keyboard controls and phone width. Compare stock and purchase revisions on both sides of each calculation. Older clients keep their receipt format. A preview containing untracked repair parts requires an updated Workbench to explain the incomplete cost.

**Realized sales.** D28 applies to the merchandise amount once a finished build ships. The report must use the actual consumed units and their original purchases. Preserve the single order total and use the purchase shares for D17. The preview does not enter the realized report. The recorded output remains unlisted pending handoff and report integration.

## Check availability

Use fictional receipts for a part with a known color. Place six pieces in one bin and two in another. Put three more pieces from a second delivery in the first bin. Back an offer with three pieces in the first bin. For a project needing ten, expect six available in the first bin, two in the second and two missing. Place another two behind an offer. Refresh and check that six are now available across both bins.

Check a named build hold separately. An existing hold remains protected, even if its purpose matches the project name. Availability follows the receipt position's eligibility for a new hold. Exclude backing, holds, quarantine and customer reservations. Exclude positions with an unresolved shortage, customer priority, ineligible catalog record or an older catalog revision. Only credited opening reservations for this plan contribute to its coverage. Other opening positions and historical links stay separate.

Saving a plan does not modify receipts, costs, reservations, offers or holds. Inspect a changed catalog record before using its new revision. If its physical identity changes, remove the requirement and choose the correct entry again. Earlier stock retains its recorded identity. An unchanged plan can be archived with obsolete entries intact. Reactivation requires current, eligible entries.

## Check opening stock

On an open or paused plan, find a part with a current catalog entry and known color. Choose **Check opening stock**. The check reads only that saved requirement, including its exact catalog identity and revision. A changed plan or catalog requires a fresh review. No inspection starts in the background when the project opens.

- Follow a bin code to inspect the location. Each row identifies a listing at that bin. A listing can span multiple bins. A bin can contain several listings for the same part.
- Compare the physical bin count with build holds, customer reservations and the unclaimed balance. Any reserved units already picked or packed are outside the bin count. Fully emptied positions stay out of this physical lookup.
- Review a count discrepancy, retired location or unresolved customer demand before relying on a row. Unclaimed pieces may still be listed for sale. Inspecting a row changes nothing. A new reservation requires a separate confirmation.
- Each page checks the current ledger and shows up to 25 positions. Refresh from the beginning if the stock changes. A failed or incomplete check must clear the previous rows and provide a retry.

In the fictional mixed-bin exercise, require nine plates. Two received plates count toward this project and seven remain missing. The three opening positions contain another five plates. One is held for a build and one is reserved for a customer. Reopen the wanted list and confirm that it still requests seven. Check narrow screens, wrong-color rejection, customer demand and its resolution, count review, archived bins and stale references. Across 27 positions, a dropped valuation on the second page must also block the first page.

## Link an existing opening hold

Choose **Review opening holds** on a saved requirement. This control appears for parts with matched opening build claims, even when the plan has sufficient received stock. A legacy project number identifies an original project. A reservation number identifies one of its holds. The same project can have several reservations, including reservations in different bins.

1. Check the original project number and reservation against the legacy record, then confirm the V2 project, exact part, color, quantity and bin. The capture supplies a number only. Keep the reservation unlinked if you cannot establish which build it belongs to.
2. Choose **Link opening hold**. Enter the original project number, bin code and reason. Verify the entire reservation before confirming. Every linked reservation from that original project must point to the same V2 build. Review each one individually.
3. Open **Last decision** to inspect the saved evidence. After a lost response use **Pending confirmations**. The identical command returns the original receipt, even after a later correction.
4. To correct a mistake, choose **Unlink opening hold** and confirm the original project and bin again. The original reservation stays in place. If transferring the association to another project, unlink any other reservations from that same original build first.

Linked quantities limit additional receipt holds and prevent edits that would strand a hold. A plan requiring three pieces can link two existing pieces and reserve at most one more. A count discrepancy or archived bin prevents a new association. An existing link can still be corrected. Review linked pieces separately in **Pick by bin**. The association alone grants no pick, checkout, material cost or wanted-list credit. These pieces may still be represented in an active listing. No stock is moved or released and no marketplace action is queued.

Verify with the [fictional opening exercise](../../scripts/migration/verify_project_opening_links.py). Compare independent receipt holds before and after an association, simultaneous conflicting project decisions, an exact retry after restart and an unlink after archiving the bin. Check the read-only project list on earlier clients before linking and the upgrade prompt afterward. The matching Workbench exercise covers a lost reply and a mismatched confirmation, the unchanged shortage and correction at 320 pixels.

## Reserve off-sale opening pieces

In **Build projects**, open a saved requirement and choose **Check opening stock**. A row with **Verified off-sale stock** has its own reservation action. In the simulator, the latest two complete observations after opening admission must match the exact listing in stockroom A, with no competing available listing for that ID. Both rounds include filed and unfiled orders, their contents and both inventory scopes. The second sweep must be within five minutes. A missing or changed listing, an incomplete read, an outstanding buyer hint or an unresolved claim blocks a new reservation. Compare the customer obligations across every bin of that listing. Use the local unclaimed balance for the quantity.

1. Choose **Reserve opening pieces**. Verify the saved build, item, bin and listing. Enter the quantity, the bin code and a reason. Confirm only the pieces the project needs. The requirement limit includes receipt holds, verified historical associations and new opening reservations.
2. Open **Pick by bin** to see which pieces are held at each location. A new reservation keeps the pieces in their bin. Use [checkout and inspected return](#check-out-and-return-opening-pieces) when pieces physically move. The credited portion reduces this project's missing quantity and its share of the combined wanted list. Other plans cannot claim that credit.
3. In **Review material costs**, inspect the owner-declared opening basis separately from the receipt estimate. It carries no purchase reference. A sale estimate that includes those pieces remains unallocated. A reservation moves no stock, assigns no sale proceeds and posts no cost.
4. When a bin count is disputed, a buyer needs review or the listing returns to sale, the reservation remains protected. Check the review warning and missing quantity before sourcing. A new order cannot silently take protected pieces.
5. Resolve any open count discrepancy or pending recount in the affected bin before releasing pieces. A buyer or listing review alone still permits a deliberate release. To release a specific quantity, use **Release opening pieces** on that reservation. Verify the exact bin, quantity and reason. A release changes the unclaimed balance and does not allocate a customer order or publish a listing. If confirmation is interrupted, use **Pending confirmations** to retry the original action.

## Check out and return opening pieces

In **Build projects**, open the saved project and find the reservation for the opening lot.

1. Choose **Check out opening pieces**. Enter how many to take, select a registered project bin and confirm both labels. Check the capacity preview, supply a reason and save. A partial checkout leaves the rest protected at the original bin. Further pieces from the same reservation go to the same project bin while any are out.
2. Use **Pick by bin** to see the split. The register and the positions export show the pieces where they are. **Opening stock valuation** shows the declared cost once at the original position, with a link to the project bin. A count of the original bin excludes checked-out pieces. Review project pieces individually before returning them.
3. Choose **Release opening pieces** only for pieces still at the original bin. For checked-out pieces choose **Return opening pieces**, inspect the quantity being returned, confirm both labels and record a reason. Return only those pieces to the original bin. The returned quantity becomes unclaimed. The rest stay protected. An archived project bin can still be the source of a return. The destination must be active. When only the catalog name changed, compare the saved and current names before confirming inspection. A different color or other changed identity blocks the move.
4. If a sale listing changes or a customer claim needs review, further checkout stops. An inspected return remains possible when the bin, identity and counts are still valid. A return never allocates the stock to a buyer or republishes it. Imported hold associations have no checkout authority. Confirm a fresh count at the original bin after the last return before protecting a new customer order there. A new project reservation still requires the listing to qualify as off sale.
5. Open **Opening reservation history** to trace quantities, bins, reasons and receipts after a hold closes. After a lost response, retry the original action in **Pending confirmations**.

Run `python -B scripts/migration/verify_project_opening_reservations.py` and repeat with `--workbench` on the isolated release. In the fictional example, three pieces in the first bin belong to a customer and one is held for a legacy project. Reserve the two free pieces in the second bin for a plan needing three. Check that one remains missing, both wanted lists agree and a second plan cannot use those pieces. In Workbench check one piece out to P-01, release the other in A-02 and inspect the return. Recover the original receipt after a lost reply. In the service check, move both pieces, count the empty original bin and return one at a time. Check the customer and legacy holds, physical quantities and total declared cost against the initial reading. Then verify a second reservation and a later protected buyer on fresh evidence. In the name review example, confirm the locked bin accepts the reviewed rename and rejects a different color in both the preview and the saved command.

## Receive missing pieces

Check the shortage for one plan or open the combined wanted list. **Awaiting putaway** shows matching deliveries still at intake. Review those pieces before ordering more. A single receipt can help several builds. The combined view shows each delivery once. Downloaded quantities still reflect the confirmed bin shortage. Place the pieces first and review the updated list if they are suitable for the build.

1. Two fictional plans each require ten plates. Eight pieces are free in bins. Each plan needs two when considered alone. Together they need twelve. A purchase order for two pieces changes neither estimate.
2. Receive the matching plates in **Receiving**. Return to the plan. Confirm the purchase, delivery and two pieces awaiting putaway. Unidentified stock, a different color, obsolete catalog revisions and bags awaiting repair cannot supply this shortcut.
3. Follow the link to the exact delivery from the wanted list. Confirm one piece in a bin. Return to the plan and check one missing. Follow the remaining piece from the project into **Receiving** and confirm it in a second bin. Check both plans are covered individually, with ten missing across the two.
4. Use **Manage holds** on the first new position. Reserve its piece explicitly for one plan. Check that the second plan now has nine available and one missing. Check the first plan's full coverage, the two placements and the unchanged delivery cost.

Run `project-replenishment.spec.ts` with fictional purchases. The project view never records a supplier order, placement or hold by opening a link. Inspect current bin eligibility in Receiving before confirming putaway.

## Reserve pieces for a saved project

1. In **Build projects**, open an active plan. Find the exact item, condition and color, then choose **Manage holds** beside the correct bin, purchase and delivery. Check the receipt position in the dialog.
2. Choose **Create build hold**. Confirm the physical bin code, quantity and reason. The selected project supplies the name and revision. The maximum is the smaller of the free pieces at that receipt and the requirement remaining after all of this project's active holds.
3. Confirm the hold. Check the resulting hold ID. Close the dialog to review coverage. The pieces remain physically in the same bin with their original receipt cost. The reservation reduces free stock available to other builds. Only the linked project counts the protected pieces toward coverage.
4. To release stock that is still in its recorded bin, return to **Manage holds**. Check the hold ID. Choose **Release pieces**, enter the quantity and reason and review the updated balance. A release changes availability without recording a physical return or consumption.

If a count reveals a shortage, keep the hold protected and exclude it from coverage until reviewed. If a customer order has priority at the position, use the order to choose the hold to release. Neither case automatically releases pieces. A disputed hold blocks wanted-list download for the affected plan.

A plan with outstanding holds can change name or priority. The hold retains its original project revision. Release the affected holds before archiving, removing the item, changing its recorded catalog revision or reducing the required quantity below the number held. The service rechecks these rules even if a second session has changed the plan.

**Verification.** Start with ten required and eight free. Reserve two and check six free, two held and two missing. Release one and check seven free, one held and two missing. A same-name hold created separately in Locations never counts toward the project's coverage. Try two different purchases competing for the final project unit, and a plan archive racing its first reservation. In each case only one operation may commit. Retry a lost receipt and verify one hold and one purchase revision change.

## Review a hold requested by a buyer

From an order, open **Customer demand and reservations**. Match the receipt position and hold ID. **Open project** takes you to the saved plan, even after a rename. Workbench shows the name and revision when the pieces were held alongside the current plan. A **Standalone hold** stays independent. Use the browser Back button to return to the order.

Check what the buyer needs, the latest witnessed count and how many pieces must be released before any can go to the buyer. Choose one hold and give a quantity and reason. If the selected plan changes during review, reload before making another decision. The release receipt shows how many pieces went to the buyer and links back to the plan. Rename the plan again and verify that **Reviewed for release** still shows the name and revision you confirmed. Schema 62 preserves this decision for new linked releases. Earlier decisions retain their existing evidence. Check the remaining hold and coverage after reopening.

Run the [competing buyer scenario](m4-customer-demand.md#a-buyer-and-two-existing-builds). A shortage keeps the affected pieces out of project coverage and prevents wanted-list download even after the buyer has enough. Verify the competing session fails, retry the same lost receipt, and check the result after a service restart.

## Substitute a color on one plan

In **Build projects**, open an active project and choose **Substitute color** beside a part with a known color. Select an eligible catalog entry with the same source, part number, variant, condition and completeness. Only the color may differ. Enter the quantity and reason. Review the two revised quantities and choose **Confirm substitution**. No colors are selected automatically.

The original requirement must still cover every outstanding hold, including pieces that need review. Release or resolve the hold separately if the original pieces are no longer required. A substitution changes the plan only. It never moves stock, transfers a hold, edits a listing or changes cost.

- Give a plan five of a part in color 7. Hold three. Changing three to color 5 must fail. Change two and confirm three required in color 7, two required in color 5 and the original hold intact. With no stock of color 5 the wanted list needs just two in that color.
- If the replacement already has a requirement, add to it once. If the entire original requirement changes, remove its line. Check both individual and shared shortages after the edit.
- Lose the save response and retry the original command. Check for one new revision. Under **Color changes**, check the reason and expand **Recorded identities**. Those snapshots keep the names and revisions reviewed at the time even after later edits.
- Try an obsolete original, a different variant, a different condition and an unrelated edit in the same request. Verify all fail. Race a hold with a change for the same last piece. Only one decision can commit.
- Upgrade a stopped schema 62 copy. The original plans keep their quantities, holds and buyer receipts. Schema 63 leaves earlier changes unclassified. The rollback source keeps its original schema.

## Compare active projects

Give two active projects exact requirements for five and six of the same part when eight are available. Each project is covered individually. **Shared requirements** should show eleven required, eight available and three short. Follow the other project from the comparison. Search filters and the **Missing items only** display do not narrow this comparison.

Change one requirement to another color, archive a plan or make the total exactly eight. The shared warning should clear. A superseded catalog revision requires review and does not compete with the new revision. No calculation assigns pieces, releases a hold or changes a purchase.

## Review a wanted list

Open a project and choose **Review wanted list** for that plan alone. Use **All active projects · Wanted list** in the queue for a combined list. The combined list includes eligible plans hidden by search filters and excludes paused, completed and archived plans. Both views include free receipt stock plus the selected projects’ credited receipt holds and opening reservations. Unclaimed opening units and historical links remain excluded.

For each exact catalog identity, count confirmed holds toward their own requirements first, subtract the shared pool of free pieces once and keep only positive shortages. Two projects needing five and six with eight available each have no individual shortage. Together they need three more. Check the source, variant, item number, color and condition against BrickLink before confirming each match. The XML has no source or separate variant field. If the item number and color do not represent that exact part on BrickLink, leave the row unconfirmed.

**Download wanted list** rechecks the projects and availability. Change backing between review and download to check that the quantities update and confirmations clear. Stale identities, unsupported shortages or two different records that would have the same XML identity block the entire file. No partial download, order, reservation, provider request or inventory edit occurs.

### Check reservations before downloading

A hold marked **Review required** still protects the pieces. Its quantity stays outside the available count while you investigate. Resolve the disputed purchase hold or opening reservation before downloading any list that includes its project. A historical link alone never blocks a download.

1. Reserve two verified opening pieces for a project needing three. Confirm the BrickLink match. In a separate session count only one of the two pieces in the bin.
2. Try the download. Check that the confirmation clears, the disputed hold is identified and neither the individual nor the combined list can download. A new confirmation alone cannot clear the discrepancy.
3. Recount both pieces, confirm closure and refresh. Check the match again. Verify both XML files request one piece. Check one piece out and release the remaining reservation in the original bin. The combined file now requests two. Inspect and return the checked-out piece. The individual file requests three. The customer's quantity and historical hold remain unchanged.

### Round-trip a local file

1. Use a fictional plan needing ten with eight available. Confirm the part and download a file. Check for one ITEM with MINQTY 2. Only the missing quantity is exported.
2. Choose **New project** and **Import wanted list** in an empty draft. Verify each proposed catalog match including its source, variant, color and condition. A unique match still requires selection. **Add to draft** copies the file quantities into the editor for review.
3. Check that the requirement is two. Saving creates a separate project and increases combined demand. Cancel if the goal is only to check the file. The source project still requires ten.
4. Repeat with two catalog variants that share a number, color and condition. Check that no match is preselected. Verify the exact chosen record on reopening. Try a file with a duplicate row or unsupported field and verify that nothing is added.

The supported format is the V1 parts wanted list in UTF-8 XML, up to 512 KiB and 500 unique rows. Each INVENTORY/ITEM contains exactly ITEMTYPE P, ITEMID, positive COLOR, MINQTY from 1 to 1,000,000 and CONDITION N or U. Conditions are preserved per row. Parts must be eligible and complete or have no applicable completeness. Zero remains a valid recorded color in the catalog and falls outside this file format. Do not include price, notes, optional fields, document types or processing instructions.

## Verify recovery and conflicts

- Save from two browser sessions. A stale edit must fail without replacing the newer plan. Review the current revision before changing it.
- Lose a committed response, reload and retry under **Pending confirmations**. The original command returns the same project ID and revision. A new revision requires a distinct command.
- Check the migration from schema 59 in a disposable instance and retain the source as a rollback candidate. Schema 60 adds the append-only project history. Any changed revision, including an archive, requires preservation during migration.
- Upgrade a stopped fictional schema 60 copy with both a plan and a same-name standalone hold that has been partly released. Schema 61 must preserve both, leave both link fields empty and retain the original as a verified rollback source.
- Upgrade a stopped fictional schema 64 copy and verify that schema 65 creates no checkout from an existing hold. Confirm that the source retains its original project, hold and buyer records.
- Upgrade a stopped fictional schema 65 copy. Verify schema 66 creates no permanent posting from a hold and the source retains its original tables and rows.
- Upgrade a stopped fictional schema 66 copy. Verify that schema 67 invents no finished units, the original still has no output table and the recorded holds and buyer evidence are unchanged.
- Exercise the browser scenarios in `build-projects.spec.ts`, `project-holds.spec.ts`, `project-pick-list.spec.ts`, `project-use.spec.ts`, `project-finished.spec.ts`, `finished-inspection.spec.ts`, `project-checkout.spec.ts`, `project-custody-issues.spec.ts`, `project-custody-backing.spec.ts`, `project-colors.spec.ts`, `project-status.spec.ts`, `project-material-costs.spec.ts`, `project-resale-shares.spec.ts`, `project-repaired-shares.spec.ts`, `project-replenishment.spec.ts` and `wanted-list.spec.ts` and the PostgreSQL cases in `BuildProjectTests.cs`, `ProjectHoldTests.cs`, `ProjectCustodyTests.cs`, `ProjectUseTests.cs`, `FinishedBuildTests.cs`, `FinishedTransferTests.cs`, `FinishedInspectionTests.cs`, `ProjectMovementTests.cs`, `ProjectWorkflowTests.cs`, `ProjectMaterialCostTests.cs`, `ProjectResaleShareTests.cs` and `ProjectColorTests.cs`. Check both desktop and narrow layouts.

## Review a packed build

After packing, [record any purchased postage](m5-fulfillment.md#record-postage-for-a-finished-build) and [review the accepted unit price by purchase](m5-fulfillment.md#review-a-packed-sale-by-purchase) in the order’s custody view. The same material checks used for the draft apply to the accepted price. Each purchase receives one weight from the exact slots used in the build, including allocated supplier adjustments. A verified cost for opening stock still lacks an original purchase, so the entire sale stays unallocated. This review leaves the stock ledger and profit reports unchanged.

## Verify a returned build with opening materials

Run `python -B scripts/migration/verify_opening_finished.py` on a disposable release. Follow the mixed build from completion to an inspected return. Two opening pieces at USD 0.001 each and one purchased piece at USD 1 give the build a material cost of USD 1.002. Two orders compete for the same unit.

Before picking, record a missing unit and replay the inspection. Verify that the first buyer keeps the reservation and the second remains one short. The listing stays linked and picking is blocked. When the item is found, verify it in its original bin and explicitly close the review. Resume picking for the first buyer.

1. At carrier handoff, the unit leaves inventory. The order shows one shipment and USD 1.002 of cost. The opening pieces have a declared cost but no identified purchase, so the full USD 19.50 sale stays unallocated.
2. [Receive the exact build](m5-fulfillment.md#receive-a-shipped-build). The original position returns to quarantine with the same USD 1.002 of materials. Replaying the receipt leaves one returned unit. In **Buyer demand**, the first order still shows one unit handed to the carrier and no shortage. The second buyer remains one short. The inspection belongs to the returned stock.
3. Record USD 0.30 freight against the three-piece purchase after receipt. The build's share is USD 0.10 in inventory. Check that the report keeps the original sale, zero net sold cost and no new sale allocation.
4. Reject a transfer while the review is open. After an explicit matching inspection, reject the stale confirmation and accept the new transfer once. Replay the original receipt. Check the new bin, original order link, costs and absence of an active draft.

## Remaining W03 work

Keep customer claims and active listings protected. Repeat the finished loss and inspected recovery checks with opening and receipt materials in the integrated order workflow. Repeat competing and amended buyer claims with mixed-source builds through physical fulfillment. Resolve missing linked stock while preserving customer protection. Repeat [packing and unpacking](m5-fulfillment.md#pack-and-unpack-a-finished-build) through handoff and [post-shipment return with opening materials](#verify-a-returned-build-with-opening-materials) on the integrated candidate. [Check alternate return bins](m5-fulfillment.md#return-a-finished-build-to-another-bin) during reassignment. Verify [identified damaged builds and differing set contents](m5-fulfillment.md#hold-a-returned-build-for-inspection). Unidentified units stay protected in their totes for investigation. Reconcile the shipped output with D28 purchase revenue, D17 fee shares and a dated correction without rewriting earlier facts. Supplier orders and unplaced receipts stay out of coverage. Pick a Brick sourcing remains a separate X10 decision. Keep customer priority and explicit choices about existing holds throughout.
