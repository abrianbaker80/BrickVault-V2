# Single-order fulfillment

Open **Orders** in Workbench. Select a queue, then open an order to see its accepted lines, quantities, original destination, payment and shipping terms, and audit history. A changed or incomplete address requires an operator decision before shipping. Record the verified destination and the reason. Pickup orders appear in their own queue for review.

## Find an order by number

Enter an exact number in **Orders → Order number** and choose **Find order** or press Enter. This reads a single recorded order across queues and pages. It does not import an order from the store. A missing record and a failed read have different messages. Retry a failed read before making a fulfillment decision.

Open **Pick and pack** to review confirmed movements and the remaining pick, or check **Shipping** for existing parcels. Follow **All fulfillment orders** to return to the same filter and page. Workbench refreshes those rows. Leaving Orders, reloading the application or signing out clears the queue navigation. Confirmed work remains on the order.

To verify, open a filtered queue, move to another page and look up a number outside the page. Return after a split-bin partial pick and verify the same queue and remaining pieces. Compare an unknown number with an interrupted read. Check that neither leaves another order's address or controls on the screen.

## Check a finished build on an order

Open a simulator order with a [finished item reservation](m8-5-build-projects.md#reserve-a-finished-item-for-a-buyer). Compare its listing ID, bin and reservation on the order, **Pick and pack**, and **Shipping**. Check a competing buyer separately. A waiting line has no unit to pick. A missing-item inspection requires review while the previous buyer's reservation stays protected.

On an order with a purchased item and a finished build, follow each source separately. Only the purchased item has a receipt position. The pick document identifies the separate finished items and lists the receipt bins. Use the finished reservation itself to pick the build.

Run `python -B scripts/foundation/verify_finished_reservations.py` on an isolated release. Verify that a mixed pick document labels the exclusion, shows the receipt bin and omits the finished bin. Check the document through the signed-in read route. No printing or provider access is needed.

## Pick a finished build and inspect its return

1. In **Pick and pack**, find **Finished item reservations**. Confirm the order and listing. Choose **Pick finished item**. Check the position against the original build, scan the source bin and enter the order's tote. Confirm the item number, variant, color, condition and completeness. For a set, check the original box and printed instructions separately.
2. Choose **Confirm finished pick** once. A mixed order must use the same tote for receipt stock and the build. Another order cannot use that tote, including with different capitalization. If the response is interrupted, resolve the pending confirmation before repeating a physical action.
3. Verify that the source bin gained one space. **Inventory**, buyer demand and **Financials** still show the same unit in custody. In the positions CSV the physical row contributes one to `finished_custody_units`, zero to `bin_units` and zero to `buyer_reserved_in_bins`. The original material costs remain unchanged. No sale has occurred. [Pack the build](#pack-and-unpack-a-finished-build) or return it after inspection.
4. Choose **Inspect and return finished item** to undo a pick. Confirm the exact tote and identity again. Leave **Original bin** selected to return it there, or [confirm another registered bin](#return-a-finished-build-to-another-bin). Record the reason and inspection evidence. Choose **Confirm inspected return** only if the condition and contents match and the unit is sellable. For damage or differing set contents, [return the identified build under review](#hold-a-returned-build-for-inspection). Keep an unidentified item protected in its tote. An archived source blocks picking. An outstanding pick keeps its return bin open and prevents changes to the catalog identity. A display name change is allowed. A full or incompatible bin blocks the return.
5. On an active order, verify the buyer keeps the unit in its bin. Repeat after a verified cancellation or line removal. A waiting buyer can receive this reservation only after the inspected return. An unresolved order change keeps buyer protection in place.

Run `python -B scripts/foundation/verify_finished_picks.py` on a disposable release. Repeat stale, wrong-tote, wrong-bin and mismatched set checks. Check the Firefox workflow in `fulfillment-orders.spec.ts`, including an interrupted response. Schema 80 adds finished custody evidence to existing order events. Older clients must upgrade to view a picked unit.

## Return a finished build to another bin

1. Unpack the build to its tote first if necessary. During the inspected return, choose **Another registered bin**. Choose **Suggest return bins** or find an active bin by its code or registered label. Compare the [ranked options](m8-5-placement.md#suggest-a-return-bin), name and remaining space. Scan the matched label or the canonical code on the physical bin. Changing the lookup clears the scan.
2. Confirm the inspection. A wrong label, the original bin selected as an alternate, an archived bin, insufficient capacity or incompatible storage rules must leave the item in its tote. Resolve the conflict and confirm the correct destination before shelving the unit.
3. Check **Custody history** for the recorded label and follow its link. Confirm one unit there, none in the old bin and one movement in the build history. The order and movement share a command ID. Check that a retry produces the same receipt. On cancellation, the next eligible buyer must pick from the new bin. On an active order, the existing buyer keeps the reservation.
4. Run `verify_finished_picks.py` and `verify_finished_parcels.py` in the isolated release. Confirm a packed build cannot move directly to a bin and an ordinary transfer cannot move a reserved unit. Schema 84 projects the inspected return into the movement history. It retains the original pick and earlier receipts. Read custody with `X-BrickVault-Finished-Return-Bins: 1` for the recorded label and alternate bin ID. Earlier clients keep the original history structure.

## Hold a returned build for inspection

1. Unpack any parcel first. Confirm one physical build against the position, item, color, variant and tote. Keep any unidentifiable item in the tote. Do not assign it to a different buyer or substitute it for the expected unit.
2. In **Inspect and return finished item**, select **Hold an identified item for inspection**. Confirm the return bin. Choose **Damaged** for damage. For a set, record the box and instructions you actually see, including when either differs from the listing. Enter the reason and evidence. Check the hold confirmation and choose **Confirm held return**.
3. Verify a single item occupies the destination. Follow **Open finished item inspections** from the order history. Check the linked inspection receipt. The original build, recorded contents, material costs and buyer reservation remain intact. Picking, packing and assignment to another customer stay blocked.
4. After resolving the discrepancy, [inspect the build again](m8-5-build-projects.md#count-and-inspect-a-finished-item). A matching count alone keeps the investigation open. Use **Close review after this recheck** only after a physical match. Check the order again with a fresh authoritative read. A verified cancellation can then release the unit to the next eligible buyer. An old response cannot release it.

Use `X-BrickVault-Finished-Return-Review: 1` to request the additional evidence and confirm a held return. Without confirmation of support, Workbench only offers the exact sellable path. In the isolated finished pick lab, check damage before cancellation and a missing box after cancellation. Compare inspection IDs across retries, then test an incorrect closure, a matching count without closure and a final confirmed recheck. Schema 85 requires the order return and linked inspection to commit together.

## Pack and unpack a finished build

1. In **Pick and pack**, find the picked build. Check its position and the tote. Verify the item and set contents again. Choose an existing parcel from this order and tote, or enter a new parcel label. Confirm one build. Verify that it now appears in the parcel, with the same remaining quantity and material cost on hand.
2. In **Shipping**, prepare a packing slip. Use a fictional order containing both a purchased item and a finished set. Verify each lot, condition, box, printed instructions and quantity. A set with no applicable color has a dash in the color column. Check the exact parcel label and version. Keep the parcel on hand. You can [record purchased postage](#record-postage-for-a-finished-build). After verifying the exact label, follow [carrier handoff for a finished build](#hand-a-finished-build-to-the-carrier).
3. Unpack the finished unit by confirming the original tote and parcel, checking the physical identity and recording the reason. Verify that the unit is back in its tote under the same buyer. Check the parcel quantity and version. Repack the same unit. The old slip remains in history. Generate a fresh slip for the current contents even if the total returned to the same number.
4. Repeat with a cancellation while packed. The build stays in its parcel until unpacked. Unpack it and complete the [inspected return](#pick-a-finished-build-and-inspect-its-return). Verify the waiting buyer receives the unit only after the inspection. Handle any purchased pieces in recovery separately.

Run `python -B scripts/foundation/verify_finished_parcels.py` against the isolated release. Compare finished-only and mixed parcels. Check stale commands, stale slips, duplicate submissions, interrupted confirmations and the server-side handoff and postage checks. Schema 81 records each unpack against the exact packing event. The order custody revision of the last change to a parcel is its manifest version.

## Record postage for a finished build

1. In **Shipping**, select an active parcel. Review the destination, parcel contents and buyer reservation. Record postage already purchased outside Workbench. Enter the carrier, service, reference, currency, actual cost and tracking number. Attach the original PDF if available. Confirm the destination. Recording postage leaves the whole parcel in custody.
2. Check the issued postage record and label. Reopening the document must show the same contents, tracking number and price. A second submission with the same command returns the original receipt.
3. Unpack and repack the build. Review the historical document and compare it with the current packing slip. If the same paid label still applies, select it and confirm the destination again. Verify two distinct confirmations, one purchase and the same saved PDF. A stale pack or changed buyer reservation requires fresh evidence.
4. Repeat with a cancellation or a unit under review. Do not confirm postage. Keep the label and prior confirmation as history. Recover the unit through the inspected return workflow. Verify that recording a label alone neither dispatches tracking nor recognizes revenue or postage in order profit.

Schema 83 ties each confirmation to its order revision, destination review and pack version. Each finished entry records the pack, output position, buyer event and listing assignment. The shipping read uses `X-BrickVault-Finished-Postage: 1` to request these details. Workbench must understand the new evidence to read an order with finished postage history.

## Review a packed sale by purchase

1. Open an active order in **Custody** after packing its reserved finished item. Select **Review sale by purchase**. Check the accepted price for one unit, each purchase reference, the adjusted cost of its consumed materials and its estimated share. Follow a purchase link to check the source receipt.
2. For a training build made from USD 2.00 and USD 1.00 of materials, check shares of USD 13.00 and USD 6.50 on a USD 19.50 sale. A separate purchased item in the parcel contributes nothing to this split. A second requested unit without backing contributes nothing either.
3. Reopen the same packed build after posting USD 1.00 in freight to the USD 1.00 purchase. The two costs are now equal. Verify USD 9.75 per purchase, the same accepted unit price, and the same buyer and packing event. Replaying the invoice must not add the freight again.
4. Check a build with USD 2.00 of known material and one component of unknown cost. The inventory report keeps the known USD 2.00 and flags the incomplete basis. All USD 19.50 of the sale stays unallocated. An opening component without a purchase or an incomplete invoice also prevents allocation.
5. Unpack the build and repack it in the same parcel. The first pack’s estimate must be unavailable. Cancel the order and verify that the operator can inspect and return the unit but cannot use either pack to review a sale.

Run `python -B scripts/foundation/verify_finished_parcels.py` to check the exact shares, repeat reads and rejected old packs on the isolated release. Compare the command, financial, custody and marketplace records before and after each read. The estimate uses D28 material weights and preserves the accepted amount. Revenue, cost of goods sold, D17 order fees and settlement are outside this preview. Only a confirmed shipment recognizes this sale.

## Pick and pack

1. Open **Pick and pack** or issue a pick list from **Shipping**. The list orders reserved positions by bin and identifies the required item, color, condition and buyer-visible set details.
2. Confirm the bin, physical item and tote as pieces leave a position. An interrupted pick shows its exact remainder. Record missing pieces and any proposed substitution against the original line. An accepted amendment and a compatible source are required to use a different variant.
3. Verify the tote, item and quantity again while packing. Name each parcel. A partial parcel leaves the other lines and pieces visible. Picking and packing preserve physical on-hand stock.
4. In **Shipping**, select the parcel and paper size to issue its packing slip. Record the carrier, service, purchase reference, actual postage, currency and tracking number. Attach the original carrier PDF when available. Check the actual label against the approved destination. Opening a saved document retrieves its original bytes. Reconfirm an existing purchase after a change to the packing or destination.
5. Record carrier handoff in **Pick and pack** after the carrier takes the parcel. This consumes its physical quantity, buyer reservation and attributable receipt cost once. The operator can inspect the immutable parcel manifest after shipment.

## Confirm the tracking label

For a parcel of purchased stock, open **Record carrier handoff** in custody. Match the order, tote and parcel. Select the postage label attached to that parcel. Compare the carrier, service, tracking number and purchase reference. If there is no choice, review the current destination, packing slip and postage in **Shipping**. Confirm the handoff only after the carrier has taken the parcel.

For verification, record two fictional postage purchases on the same parcel. Reconfirm the second purchase. Check that only its current document and the first purchase are available. Choose the first, confirm handoff and verify its tracking number in dispatch. Check that a changed selection cannot replay an earlier command. A different parcel, superseded confirmation, old packing version or changed destination must not remove stock or queue dispatch.

Schema 82 preserves prior handoffs and their original dispatch evidence. New receipt handoffs require the selected document and exact pack version. Clients can request the current choices with `X-BrickVault-Handoff-Labels: 1` on the custody read. Opening parcels retain their existing confirmation workflow. A parcel containing a finished build requires the corresponding buyer and pack evidence.

## Match a shipped build

In **Pick and Pack → Parcels**, find the parcel by tracking number. Check the lot, item number, condition and contents recorded when it shipped. Expand **Shipment details** to see the order revision, handoff date in UTC, finished position and pack ID. The details describe the original parcel even when the order has since changed. A pre-handoff unpack and repack replaces the pack ID.

In **Item cost movements**, use **Profitability**. Apply the handoff date, open the order and match the pack ID in its [financial evidence](m6-pricing-and-profit.md#trace-a-finished-sale). A mixed parcel also lists ordinary receipt movements in Pick and Pack. A customer return still requires physical receipt and inspection. Reading the manifest cannot release inventory or issue a refund.

## Hand a finished build to the carrier

Use **Pick and pack → Parcels** for a finished build alone or packed with purchased units. Check that the attached tracking label belongs to the current contents and buyer. After the carrier takes the parcel, choose **Record carrier handoff**, scan the tote and parcel, select the attached postage label and record the evidence. If the label or reservation changed, reopen custody and verify the contents and postage again. If the response is lost, use **Check saved command** before retrying.

The parcel keeps its original manifest and printable slip. Confirm the finished item has left on-hand inventory, the original buyer no longer reserves it and another buyer cannot claim it. Check that dispatch has exactly one tracking task and that completion and Drive Thru follow the normal order rules. In the simulator, read the shipped revision twice. Confirm the original dispatch steps, one Drive Thru, a closed order and unchanged stock and financial totals. Review the [dated sale and supplier adjustments](m6-pricing-and-profit.md#trace-a-finished-sale).

Run `python -B scripts/foundation/verify_finished_shipments.py` on a disposable release. Check the legacy hold, stale label, pack version and buyer, exact retry and conflicting command. Schema 86 records one immutable row per finished pack alongside the same parcel event and purchased stock movements. Both custody reads and writes require `X-BrickVault-Finished-Fulfillment: 3`, `X-BrickVault-Handoff-Labels: 1` and `X-BrickVault-Finished-Handoff: 1` for this workflow. A post-shipment physical return requires its own receipt and inspection. Never unpack a shipped parcel to model a return.

## Receive a shipped build

1. With the returned unit in hand, [match the original shipment](#match-a-shipped-build) in **Pick and Pack → Parcels**. Choose **Receive finished return** on that unit. Confirm the order, original outbound tracking number, item number and color ID when applicable.
2. Record the observed condition. For a set, check the box and printed instructions separately. Scan an active bin label and choose **Check bin**. Verify the resolved bin, record the reason and evidence, then confirm **Receive into quarantine**. If the response is lost, check the saved command before repeating the receipt.
3. Reload the order. Compare the original shipment with what actually arrived. Check the scanned label and follow **Open finished item inspections**. One unit now occupies the bin. The other items on the parcel stay shipped. The returned unit has no active buyer or draft. In **Inventory**, check **Lost or quarantined finished items**. The register and positions CSV each count one quarantined unit until the review closes.
4. [Inspect the build](m8-5-build-projects.md#count-and-inspect-a-finished-item) before moving it. A discrepancy stays open until one complete unit matches the original contents and you explicitly close the review. Inventory links back to the order. The build remains unlisted after inspection.
5. Check **Marketplace restock review** separately. A fresh targeted simulator read can show a positive quantity needing review, zero, a missing listing or an unverified result. None authorizes publication. Check [the dated cost reversal](m6-pricing-and-profit.md#trace-a-returned-build). Receiving the build never issues a refund or resends tracking or Drive Thru.

Schema 87 links one receipt to the exact shipped pack, a mandatory inspection and a fresh listing check. Use the handoff headers above plus `X-BrickVault-Finished-Manifest: 1` and `X-BrickVault-Finished-Returns: 1` for custody. Include `X-BV-Location-Contract: 2` when receiving. An older client must update before reviewing an affected order, stock position or finished inventory valuation.

Run `python -B scripts/foundation/verify_finished_shipments.py` against a disposable release. Try competing receipts, an exact retry, conflicting evidence, wrong tracking and a mismatched bin. Verify both an original-bin return and an alternate label, one stock movement, the preserved shipment and the independent inspection. Receive one build between the status send and the next shipped-order read. Confirm dispatch closes with the same evidence and no extra simulator writes.

## Dispatch and recovery

Enter each parcel’s tracking number in **Shipping**. After handoff, Workbench publishes its number and reads the order back. For a split shipment, the next update includes the earlier numbers. If two parcels have the same carrier tracking number, each parcel keeps its own postage record and the order lists that number once. Workbench holds dispatch for inspection if BrickLink returns unfamiliar tracking, omits a number or has changed the order. The simulator uses a comma and a space between parcel numbers. The BrickLink API describes one text field for tracking numbers. Its live formatting and length limits must be qualified before enabling production writes. [BrickLink order resource](https://static.bricklink.com/alpha/default/api_wiki.html#order-resource-representations) · [Update order](https://www.bricklink.com/v3/api.page?page=update-order)

After all required pieces have been handed off and tracking matches, Workbench updates the order status to Shipped and reads it back. It then requests one standard **Drive Thru** email and checks the order’s `sent_drive_thru` flag. The Shipping screen shows tracking, status and Drive Thru separately. If an amended order adds another parcel, Workbench verifies the new tracking and status and keeps the original Drive Thru receipt. A request receipt records acceptance. BrickLink’s sent flag records that the marketplace marked the email sent. The store’s Drive Thru template controls what the buyer sees, including the tracking macro. [Update order status](https://www.bricklink.com/v3/api.page?page=update-order-status) · [Send Drive Thru](https://www.bricklink.com/v3/api.page?page=send-drive-thru) · [Order sent flag](https://www.bricklink.com/v2/api/welcome.page) · [Email template macros](https://www.bricklink.com/help.asp?helpID=661)

If an update or notification is interrupted, use **Read current store evidence** to check what happened. A read showing that Drive Thru was already sent resolves that step without sending another message. If the order changes, review the revised order and parcel contents. Each approval records the operator, order revision, parcel manifest and command receipt.

When an order is reduced or canceled, inspect any pieces already in a tote or parcel before returning them to sellable stock. When several physical pieces could satisfy a reduction, choose the pieces to recover. Receive a returned shipment into quarantine, check the actual bin and condition, and record the inspection. Review the separate marketplace inventory observation for possible remote restocking. Record a refund decision or an observed external refund with its reference in **Shipping**.

A pending request displays its original ID. **Check saved command** looks for the receipt in the same workspace. If it is missing after recovery, inspect the order, stock and any external evidence. Record the inspection to close that ID before starting a new action. Only the command identity and a digest are retained in the browser journal.

## Qualification

Use `python scripts/foundation/manage.py verify --profile focused --project fulfillment-orders`, `--project fulfillment-custody` or `--project fulfillment-shipping` for the affected workflow. The shipping project uses Playwright Chromium to generate PDFs and Poppler’s `pdfinfo` and `pdftotext` to verify their paper dimensions and legible text. The signed-in station tests use Firefox. Fictional orders exercise split-bin picks, short picks, a lost confirmation, separate tracked parcels, return inspection, and cancellation after packing. The print test reads the text and page dimensions of both paper sizes and checks that reusing a postage purchase leaves one expense. Run the full product suite before merging a shared migration and the recovery profile at a major milestone.

The protected M5 release [ea1d147](https://github.com/abrianbaker80/BrickVault-V2/commit/ea1d14716e92b9c6fc938c7b4173081948802458) passed the [full product suite](https://github.com/abrianbaker80/BrickVault-V2/actions/runs/48503297185) and [post-merge startup and sign-in](https://github.com/abrianbaker80/BrickVault-V2/actions/runs/48507672307). The private development server passed authenticated checks on schema 30. The [milestone recovery drill](https://github.com/abrianbaker80/BrickVault-V2/actions/runs/48500085359) restored the fulfillment records, including documents, dispatch and refund evidence. The recovery drill ran on [1c1ef32](https://github.com/abrianbaker80/BrickVault-V2/commit/1c1ef3257b07b7eaf34dcc88d5fd165a63ad5495). The final change updated custody labels and their browser test. The [M5 issue](https://github.com/abrianbaker80/BrickVault-V2/issues/85) tracks the Google Drive and OneDrive readbacks for the installed release. [M5 checkpoint](https://github.com/abrianbaker80/BrickVault-V2/issues/85#issuecomment-7580722042)

M5 uses fictional orders, a disposable PostgreSQL database and an isolated simulator. Physical output on the intended printer is H01 at M7. Live marketplace publishing and production cutover have separate owner gates. [M5 issue](https://github.com/abrianbaker80/BrickVault-V2/issues/85) · [Implementation and hosted checks](https://github.com/abrianbaker80/BrickVault-V2/pull/86) · [Feature matrix](../architecture/FEATURE_MATRIX.md)
