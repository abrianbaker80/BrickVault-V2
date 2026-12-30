# Add Part and workstation qualification

## Qualification record

This checkpoint covers the reviewed software through `c21ce2c`. The focused runs used disposable workspaces and fictional stock. A release requires the protected checks for the integrated revision and the outstanding physical observations below.

| Requirement | Evidence collected | Remaining evidence |
| --- | --- | --- |
| H01 · Workstation | The operator identified both printed shipping samples and confirmed legibility. The keyboard test rejected the wrong item, bin and tote. It recovered a committed pick after losing the reply and restarting Firefox, with one write. | Confirm the actual distance between the printed calibration marks on the 4 × 6 sample. Retain the device and driver record privately. |
| H02 · Windows connector | A temporary installed client paired with the private gateway. A second runner was blocked. Killing the first runner during a simulated capture left one uncertain job. Manual intake succeeded while offline. The client restarted, drained and accepted a replacement binding only after revocation. Workbench read a pending capture without requesting a second image. | Verify the selected devices on the paired workstation after reconnecting. |
| H03 · Physical reader | Typed entry is covered. | Optional. No reader was selected. |
| H04 · Camera | The operator reported a successful recognition after framing a real part. The camera-only browser workflow exercised ten simulated requests, variant and color selection, an unrecognized part, manual entry, disconnects, interrupted replies, and a minifigure bag. | Witness physical disconnect and recovery on Add Part, then verify the selected identity, quantity and bin on one saved test receipt. |
| H05 · Counting scale | The earlier physical attempt did not establish a stable tare. | Verify empty tare, repeated known weight, piece count, stale reading rejection and a fresh tare after reconnecting. |
| H06 · Minifigure bag labels | In-memory rendering on Windows checked wrapping, margins and a six-point minimum at 203 and 300 dpi. The shipping samples used different stock. | Verify a saved minifigure on 2¼ × 1¼ inch media, immediate and queued release, legibility, reconnect and deliberate reprint without another delivery. |
| I02 and X15 · Intake and repairs | The focused API and browser runs covered a direct receipt, separate pending bags, combined shortages, interrupted saves, protected donors, mixed replacements, exact cost transfer, later losses and the purchase-specific queue. | The first component list uses the local catalog. External lists need source approval and mapping evidence. Preserve incomplete stock in migration rehearsals. |

## Add Part workflow acceptance

Use the signed-in Add Part workspace to process several different parts against one purchase. Choose an intake station once. Frame and capture the first part, review the suggested identity and color, confirm the count and destination bin, and save. The purchase and station stay selected. The next entry starts where the operator can type or capture without reopening the intake controls. Keep the camera and form together on a desktop and check the same actions at a narrower viewport.

With an entry counted and a destination selected, choose another purchase. **Keep editing** and Escape must preserve the count, item, cost, price, notes and bin on the original purchase. **Discard entry and switch** starts a clean entry on the selected purchase without saving stock. A stored figure checklist remains with its original purchase. After a successful save, a retained part number and bin alone should allow a direct switch. Finish pending saves and station readings on the original purchase before switching. An unreviewed camera match or unfinished unit cost also triggers the prompt. Discarding restores the remembered cost for the new currency and condition.

Repeat with the same part in another color. Verify which fields carry over and which require the next physical observation. Check typed identity, another recognition match, an unknown item, both quantity methods, an existing matching bin and a full bin. Verify that a changed or missing reading leaves manual entry available, and that a repeated or interrupted Save creates one delivery and placement. Price suggestions use the recorded guide and currency context. A draft price stays attached to the exact stock and awaits normal offer review.

Check the minifigure and set paths independently. Reopen a minifigure label from the saved receipt after a lost response and a reload. Release the held job only after verifying the media. Reconcile output before issuing another copy of the same label. Check that a catalog edit leaves the original receipt and label available. Record actual box and instructions with each set.

### Add another color or condition

Select a confirmed part in **Add Part** or inspect an eligible part with a known color in **Catalog**. Choose **Add another color or condition**. Pick a named color from the same catalog source or enter its ID, including zero. Check the condition against the physical piece.

- If the exact entry exists, **Use existing variant** selects it without writing anything. The source, type, number, variant and completeness must all match. An entry with a blocked mapping or license cannot be duplicated.
- For a new entry, verify source rights and mapping for this specific color and condition before **Save and select variant**. The server checks the original ID and revision in the same transaction. A concurrent edit requires a fresh review. Catalog registration records no receipt or placement.
- In Add Part, verify that **Cancel** keeps the count and bin. After switching, check that the purchase and station remain selected. Enter the new count, review cost and offer details and confirm the destination before saving stock.
- If a reply is lost, close the dialog and resolve the original request under **Pending confirmations**. Confirm that only one catalog record exists and explicitly select it before changing the intake draft.

Exercise these cases with fictional parts in the Workbench browser tests in `variant-entry.spec.ts`.

### Resolve a blocked catalog mapping

Open **Catalog** after another session registers a new part. Verify that the item appears on entry and that writes remain disabled until the register refreshes. Check the reverse direction with a new bin in **Locations**.

In **Catalog**, filter by **Needs mapping only**. Use **Blocked** for the wider list, including records with incomplete identification or missing rights. Search by number, condition, source or color. The catalog keeps entries from different sources separate, including colors with the same ID.

Inspect a record and choose **Review catalog mapping**. This action also appears in **Add another color or condition** when an exact entry only needs its mapping confirmed. Check the source record, number, variant, color, condition and completeness. Leave the entry blocked if any detail remains uncertain. Confirm only after verifying the exact match. A restricted or unknown license cannot be changed here.

Check that the existing ID advances by one revision, that only the mapping changes and that no stock moves. Measurements need review at the new revision. In Add Part, select the confirmed entry separately. If another session changes the record, close the stale review, inspect the latest revision and verify it again. Exercise these cases with `catalog-mapping.spec.ts` and `variant-entry.spec.ts`.

### Check exact item costs

Enter up to three decimal places in Cost per piece. Leave it blank when unknown. An explicit zero records a known cost. Review the extended amount before saving. Three pieces at USD 0.001 cost USD 0.003 in total. The selling price has its own currency rules.

Run the focused `add-part` workflow against fictional stock. Verify that a fourth decimal is rejected, fractional totals survive a lost response and retry, and the database distinguishes zero from a blank. [The signed-in cost test](../../scripts/foundation/verify_unit_costs.py) follows one piece through shipment and return and checks loss recovery, the invoice, realized cost and CSV. For an additional check, receive ten pieces at USD 0.001. Although the receipt totals one cent, a single piece still carries USD 0.001.

Schema 41 stores the exact total in currency minor units and records the allocation precision on each receipt. A known per-piece entry uses amount scale version 2. The server checks that dividing an Add Part total by the quantity yields an exact multiple of one thousandth in the purchase currency. Receive Delivery accepts a documented batch total to the same precision or the currency scale if finer. When the total does not divide evenly, each piece receives the change in cumulative allocated cost measured in the smallest recorded unit. The shares always add back to the batch total. Historical amounts whose currency precision is unknown retain whole raw units through repeated part-outs. Receipts using the previous whole-minor-unit convention keep their original allocation boundaries, including open quantities. D22 applies rounding only to settlement. Existing whole-currency-minor charges and selling prices keep their separate rules.

### Compare a piece with its catalog reference

Select a confirmed catalog variant. Check the catalog source and completeness when two results share a number and color. **Name color** saves the catalog's color name and an optional hex swatch for all eligible parts that share the exact catalog source and color ID, including ID zero. Enter the source and your rights to use the reference. Search by name or combine the part number and color name. Colors without a reference retain their numeric ID. A camera suggestion still needs physical review.

Use **Add image** on a part, set or minifigure. Choose a local PNG or JPEG up to 8 MiB, 24 megapixels and 8,192 pixels per side. Check the preview, record the source and confirm the usage rights before saving. Only the 160 × 160 RGB preview is stored with the reference. It belongs to that catalog record and revision. A new revision needs its own image.

Use **Edit color** or **View or edit image** to correct a reference or confirm removal. A removal keeps the earlier versions in the audit history. A lost save reply triggers a check against the current version. If another edit won, review it before trying again. Reference changes leave stock, offers and publication untouched. Manual entry stays available when the reference service is unavailable.

**Similar colors** offers up to eight close swatches for the same part, source, variant, condition and completeness. A color needs a name and swatch to participate. The comparison uses CIEDE2000 distance up to 15, favoring the same finish when the names describe one. Color.js converts the supplied sRGB swatches and calculates the distance locally. Check the physical piece before choosing a different color. This comparison cannot establish a material finish or identify a color from the camera.

### Bin locks

Open **Settings → Enforce bin locks**. This workspace setting starts on. New and upgraded workspaces start with no assigned bins. Turning it off pauses enforcement on every workstation and preserves the assignments. Turning it back on applies them to future placements. Capacity, archived bins and label confirmation rules always apply.

In **Add Part**, select a confirmed part with a known color and choose a destination. Select **Lock this bin to this part and color on save** to record the assignment with the receipt and placement. A failed save leaves all three unchanged. Changing the part or bin clears the checkbox. In **Locations**, inspect a bin and choose **Set bin lock** to assign it separately. To change its assignment, choose **Unlock bin** and **Confirm unlock** first.

A lock matches the catalog source, part number, variant and exact color ID, including zero. Both new and used pieces qualify. It leaves existing contents in place and permits outgoing moves. When enforcement is on, recommendations omit incompatible bins. The server checks manual placements, transfers, part-out placements and physical returns at save time. For a transfer with a superseded catalog revision, use an unlocked bin if the original identity cannot be verified. Refresh Workbench after another operator changes a lock.

If another workstation changes the setting or assignment while **Lock this bin** is checked, the request stays checked and Save pauses. Review the current lock, then uncheck the request or choose a different bin. Recheck it to request a lock under the new setting if available.

After building, run `python scripts/foundation/manage.py verify --profile focused --project bin-locks --port 25440`. Use disposable stock for the two-session checks. Verify blocked and allowed scans, transfer rollback, retained settings, capacity, atomic Add Part saves and explicit unlock.

### Condition notes and grades

In **Add Part**, choose the item and condition. For a minifigure, choose **Never Assembled** or **Assembled** when new, or **Excellent**, **Good**, **Fair** or **Poor** when used. A grade is optional. Select the same grade again to clear it. Workbench never assigns a grade from a camera match.

Open **Condition notes** for any item. The buyer-visible note describes every unit in this receipt. For a used figure, choose common flaws to add them to that text. Edit the text and check **Buyer preview** before saving. Keep internal information in **Private note**. A private note stays with the receipt and its stock positions. It does not fill either field on the marketplace listing.

Enter separate receipts for pieces that need different descriptions. Changing items or saving clears the notes and grade. A transfer keeps both notes on the original receipt. In **Receiving**, choose a buyer description when the same item and set configuration have multiple descriptions. Only positions with matching public text can contribute, including across purchases. A blank description differs from a recorded one. Private notes can differ.

For an eligible offer, **Manage simulator listing** shows the recorded buyer description. A recorded description must match on creation, binding and later changes to listing terms. An offer with no recorded public text follows the existing manual description workflow. Saving a receipt or a draft offer does not publish or reprice a listing.

After building, run `python scripts/foundation/manage.py verify --profile focused --project stock-notes --port 25440`. The disposable workspace verifies condition and grade compatibility, retries, transfer lineage, matching and incompatible contributions, the listing preview and a simulated listing readback. The simulator uses loopback only.

### Reuse a recorded offer price

**Recorded prices for matching stock** lists earlier offer prices for the same catalog revision, currency, set contents and buyer description. A pooled offer contributes its total units once. Choosing a price creates an editable proposal for this entry. Changing the description or set configuration clears a copied price. Review any change to an existing listing separately in **Pricing**.

### Verify pieces and save to Awaiting Parts

Choose a purchase in **Add Part**. Confirm the camera match for a minifigure or select one manually and choose **Verify pieces**. Use the catalog entry for the finished figure. Enter one physical figure at a time. The reference picture appears when that exact revision has an image.

Build the required list from the local catalog. After the first saved inspection for a figure, **Use list** brings back its required quantities and alternatives with all checks cleared. Workbench does not fetch an external bill of materials. **Edit list** changes quantities or selects an alternate for the whole row. Check each piece as **Present**, **Missing**, **Damaged** or **Wrong**. Leave anything still to check unmarked. A new figure requires new parts. Recheck changed catalog entries before saving.

**Component reference values** checks the recorded simulator guides on request. A total requires a current price for every required piece using one rule and currency. A missing price remains unknown. These suggestions leave stock costs and offers unchanged.

Collapse the inspection to keep it open for later. The same browser remembers the piece checks and holding location for this operator, workspace, purchase and figure. Select the same item to resume after a reload, then review the physical figure, grade, cost and notes again. **Clear part** discards that inspection. Once every piece is present, confirm the list and save to the chosen bin in one step.

For a shortage or an unchecked piece, confirm the required list and select **Save to Awaiting Parts**. Leave the Never Assembled grade clear on figures that may need repairs. Write the displayed MF code on the bag and keep it in the recorded holding location. Receiving counts one unit toward the purchase. It stays unavailable to offers and ordinary putaway.

### Complete a repair

Open **Add Part → Awaiting Parts**. Select several bags to see combined shortages with reference pictures where available. Unchecked pieces have a separate count. Choose **Repair** and account for each gap.

- **Found during recheck** covers previously unchecked pieces already in the bag.
- **Untracked spares** records loose replacements without taking anything out of stock or transferring cost.
- **Add tracked stock** selects a matching part from a specific receipt and bin in the same currency. Use more than one source if needed. Confirm each source code. Held, reserved, quarantined or offer-backed units remain protected. Resolve outstanding discrepancies before using the affected position.

In **Receiving**, a purchase with every unit received and only unfinished figures shows **Awaiting Parts**. **Review Awaiting Parts** opens just that purchase’s bags. The repair can still draw from eligible pieces on other purchases. Mixed purchases keep ordinary putaway for loose pieces and offer preparation for available stock. Use **Back to purchase** to check the original balances.

Progress before completion stays in this browser. It reserves no stock. Recheck the bin codes after reloading. Choose the destination, confirm its code and verify the finished figure and notes before **Complete repair**. If a reply is lost, use **Retry command** to recover the same receipt. Look up the bag under **History** to see the original inspection and final choices.

The finished figure is one new stock layer. The original supplier delivery remains in the purchase history. The finished layer carries the bag cost plus the assigned receipt costs of tracked replacements. Any unknown tracked basis keeps the combined basis unknown. Later invoice adjustments follow the exact units consumed. An unallocated charge on a donor purchase keeps landed cost coverage incomplete. Normal offer review still applies.

After building, run `python scripts/foundation/manage.py verify --profile focused --project figure-repairs --project add-part-camera --port 25440` against disposable workspaces. Check the direct and pending paths, mixed replacements, competing saves, interrupted replies, catalog revisions, source protection, cost allocation, narrow layout and keyboard access. Physical qualification and any external source for required lists remain separate.

## Scope

The owner selected camera-assisted part and color identification, counting identical pieces by weight, and immediate or queued labels for saved minifigures. Intake uses the purchase, delivery and putaway workflow. The shipping bench uses a Letter packing slip and the original 4 × 6 inch carrier label. A minifigure bag label uses separate 2¼ × 1¼ inch stock. [Owner decision and paper observations](https://github.com/abrianbaker80/BrickVault-V2/issues/91#issuecomment-7606448795)

## Windows connector

The connector runs under the signed-in Windows user and makes outbound HTTPS requests to the private Workbench. The local installation binds an exact camera, serial scale and label queue to a station. The connector never receives a shell command, file path or network target from a job. Pair the station using the private Workbench origin and its public TLS root certificate obtained from the administrator. A short-lived code links the station to the workspace. Windows protects the resulting credential under the current user account.

1. Install with `pwsh -File scripts/station/Install-Station.ps1`. Include `-Camera` for a camera workstation. Use the commands printed by the installer. Each includes the selected station’s state directory. A manual launch from an installed release also defaults to that station. A second runner exits with code 4 while the station is in use.
2. Run the reported inventory command. Match the camera name and hardware identity to the external camera, the serial identity to the counting scale, and the queue to the minifigure bag printer. Leave an unused device unconfigured. If the camera or scale is unplugged, reconnect it before pairing.
3. Create the named station in Workbench. Run the installed client with `pair --origin <private-https-origin> --ca <public-root-certificate> --camera <camera-identity> --send-captures-to-brickognize --scale <serial-identity> --printer <queue>` and enter the single-use code at the prompt. Only enable `--unitless-grams` on an instrument verified to send grams without a unit suffix. The camera action sends one operator-requested image to Brickognize. The connector keeps no camera image on disk. [Recognition API](https://api.brickognize.com/docs)
4. Run the installer again with `-StartAtLogon`. The Windows task runs with ordinary user privileges and opens no desktop window. After maintenance or reconnecting a scale, tare it again before counting. Use the Windows scheduled task to stop or start this instance. Revoke its credential in Workbench before moving it to a different station. After a server restore or upgrade fences the old credential, stop the connector, create a replacement station and run the installed client with `repair`. Enter the new code and restart the scheduled task. The existing device bindings and prior job records remain available for inspection.

## Use Add Part

Open **Add Part** and choose **Preview IPEVO camera** under **Capture and count**. You can frame a part before selecting a purchase or workstation. The live view uses this computer’s IPEVO. If the browser hides the camera list, allow camera access for this Workbench site, select IPEVO V4K in browser settings and try again. The preview releases the camera when the page is hidden. **Close camera preview** turns off automatic reopening.

Choose the purchase or batch and this laptop’s paired workstation. **Capture item** sends one image from that station to Brickognize. Review the suggested number and color against the piece. When there are several possibilities, choose **Review** for the right item and select its exact catalog variant. Use **Register catalog variant** to add a missing color even if the catalog has only one match. Verify the new variant before saving. You can correct the color of the same part and keep the result with the receipt. **Use manual identification** removes the camera link.

If recognition is slow, start typing in **Search catalog**. A late suggestion leaves the typed entry in place. If the camera disconnects during local capture or the request expires before upload, Workbench reports that no image was sent. If the station cannot confirm an upload already attempted, an image may have reached the service. You can finish manually without sending another image. If a reply is lost, **Check pending station reading** looks up the original camera job even if the station is now offline. This check cannot submit another photo. Choosing **Capture item** again requests a new image.

For identical pieces, use a documented reference weight for the selected catalog revision. Tare the empty pan or container, add the pieces, then read the net grams. Confirm the proposed count after inspection. Tare again after reconnecting, restarting or changing the empty container. Choose an active bin from the ranked suggestions, or type or scan its code. **Save Part** records the delivery and confirmed placement together. The bench keeps your purchase and station selected for the next entry. When processing another color of the same part, enable **Keep current part after save**.

If a reading fails, Workbench distinguishes a scale sending no complete reports, reports without a usable steady weight, and a weight that did not stay steady long enough. Check the connection or allow the weight to settle as prompted. The operator can retry a fresh tare or use the manual count. Station logs include report counts for diagnosis.

Favorite a color from the catalog matches to put it first among variants of the same part. Recently received colors follow favorites. Use a search such as `3001 color ID 7` to narrow to an exact color, or choose **Show more matches** to browse the remaining variants. The preferences are kept in this browser.

For a minifigure, choose **No label**, **Print when saved** or **Hold when saved**. Direct printing asks you to verify 2¼ × 1¼ inch bag stock. Open **Saved minifigure labels** for the selected purchase to reopen a receipt or release its held label. For several held labels, open the station queue in **Intake stations**. When a job is submitted, check the paper and queue before confirming output or requesting another copy. The delivery retains the original label history.

## Catalog reference software checks

After building, run `python scripts/foundation/manage.py verify --profile focused --project catalog-visuals --port 25440`. Use the fictional palette and synthetic images to verify source isolation, exact revisions, rights, concurrent editing, missing replies and clearing. Check that selecting another color cannot carry a photo forward and that manual entry records the selected variant in the chosen bin. This project requires no device or external catalog.

## Camera-only software checks

Run `python scripts/foundation/manage.py verify --profile focused --project add-part-camera --port 25440` after building. This uses an isolated camera-only station and synthetic video in signed-in Firefox. Verify preview opt-in, device selection, release, loss of permission, disconnect, alternate catalog matches and manual entry. Read back the receipts and placements to check which camera job and confirmed color each one retained. This check needs no connected device or provider account.

## Installed Windows connector check

After the foundation build, run `python scripts/foundation/verify_installed_station.py --port 34510` on Windows. It installs a private, temporary copy of the station and creates a disposable HTTPS workspace. No installed user station, scheduled task, external recognition service or physical device is needed.

The check pairs the installed connector, verifies that a second runner cannot share its state and stops the first process after it has recorded a dispatch. The camera driver in that process is a test double. After the broker reports the station offline, a manual intake and retry must yield one receipt. The installed background client then starts with no devices, reconciles the interrupted job as uncertain and acknowledges it once. The check drains the station, rejects a revoked credential and pairs a replacement with a separate journal. The final revocation must stop the running replacement.

## Physical checks

Use a fictional saved order. Open its issued packing slip and saved carrier PDF. Select the intended printer, load the matching paper and print one copy at actual size. Record the printed identifier, media size, legibility and a measured length where the sample provides one. If output is uncertain, inspect the printer, its queue and its output tray before deliberately reopening the same saved document. Preserve the original document, postage and stock records.

For intake, use a known part and color, a known reference weight and counted identical pieces. Check the camera suggestion, alternatives, an unknown image and manual entry. Confirm tare, repeated readings, units, the accepted count and the resulting delivery. Unplug and reconnect the selected device. Verify that stale readings cannot become a delivery. Load the small bag stock before printing one saved minifigure label. Confirm the item and condition on paper and reconcile a pending or uncertain label before requesting another copy.

Keep identifying device paths, driver inventories, private service locations and diagnostic files in private station evidence. [M7 issue and verification status](https://github.com/abrianbaker80/BrickVault-V2/issues/91)

The operator framed a part in the signed-in Windows test workspace and reported recognition. The saved camera job included one item candidate and three color suggestions. The counting-scale attempt produced no stable tare. Scale accuracy, reconnection and physical bag label output still need qualification on the dedicated Add Part workflow.
