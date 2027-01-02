# M8.5 · Placement recommendations

[Delivery issue](https://github.com/abrianbaker80/BrickVault-V2/issues/99) · [I04 and S01](../architecture/FEATURE_MATRIX.md) · [D19, D20 and D25](../architecture/DECISIONS.md)

## Use measured storage

1. In **Catalog**, open a confirmed item. Expand **Item measurements**. Enter its length, width and height in millimeters. Leave **Keep upright** checked to preserve height while rotating the footprint. Clear it for items that can safely rest on any face. Record separate estimates of packing efficiency for loose and stacked pieces. A 65% estimate means 65% of the space taken up by a group of items is occupied by their bounding boxes. The initial values are estimates. Check a sample before trusting them.
2. In **Locations**, open an active bin and expand **Storage settings**. Record its usable interior dimensions. Select the permitted item types and condition. For example, **Parts and minifigures** excludes sets. **Parts, minifigures and sets** excludes books and other catalog categories. **Any item type** permits all categories subject to the other rules. Use **Grouping only** for a room, cabinet, shelf or other parent that should never receive stock. Automatic suggestions also skip Unassigned and test labels containing SMK- or SMOKE-BIN-. Enter an optional distinct-item limit and any local mixing exceptions. For non-nesting pieces, select **Reserve separate space for each piece**. Otherwise mixed shapes need a physical check even if estimated volume permits them. The existing piece capacity and part/color lock still apply. Record cabinet, drawer, slot and sort order for wayfinding.
3. In **Settings → Placement recommendations**, choose the number of suggestions, packing method, maximum fill, consolidation and shared mixing rules. Inherited mixing choices use the current policy. The initial workspace preserves existing mixed-bin behavior. Choose **Separate items, colors and conditions** to prepare all three restrictions, then review and save the policy. Changes affect subsequent placements. They never move existing pieces.
4. Select the current catalog item, condition and count in **Add Part**. Compare current and projected fill, the score and its reasons. Choose a card to hide other suggestions. **Show alternatives** brings them back. Choose a bin or enter its code and verify the physical location. To choose a different bin, use **Choose by cabinet or drawer**. Filter by storage type or search a path such as **Drawer 2 Slot 3**. This checks the same rules as a ranked card or scan. A suggestion is not a reservation. The final transaction checks current occupancy and eligibility again.
5. In **Receiving → Put away**, review suggestions for the remaining units or enter a smaller count to see bins for that count. Select one or use the destination list. Read and enter the physical code yourself. Verify the destination in **Transfer** too. A known conflict prevents the save. Missing measurements leave the estimate unverified and require a physical check. A missing measurement cannot cancel a known conflict. Changed rules are subject to the same checks on retry. A repeated command returns the original version.

For a split transfer, enter the quantity and choose **Find next bin**. Workbench checks receipt positions before it offers a destination. The search follows drawer and slot order, then matching numbered codes across gaps. Continue if the receipt takes more than four pages or if eight candidates fail. Check the destination code yourself before committing.

Pressing **Ctrl+Enter** in Add Part while the bin check is active waits briefly for that check. Escape, an edit, leaving the tab or a failed check cancels the request. A stale or invalid selection cannot be submitted by shortcut.

## Split one delivery across bins

Open **Receiving** and choose the purchase. Use **Resume putaway** beside the delivery reference in **Stock balance**. Each link identifies one purchase and one receipt. If that receipt is finished, held for repair or unavailable, check the message and select a different receipt explicitly.

1. Check the reference, item and number left. Identify each group from a mixed delivery before choosing a bin. The initial suggestions use the entire remainder. Enter a smaller count to see which bins can take that many units.
2. Choose a suggestion or a destination. Verify the physical label, enter the count actually placed and select **Confirm putaway**. Selecting a different bin from the manual list clears both checks.
3. For five units split two and three, the first save leaves three on the same delivery even if a different box is waiting or more are due. Reload the page or follow its receipt link to continue. Only the receipt identity travels in the link. Verify the next group, bin and count again.
4. If another operator placed some of that stock, check the latest balance before continuing. For a lost reply use **Retry command**. It repeats the original command ID. Check **Inspect receipt** for the original cost, remaining units, positions and movement history before moving more pieces.

If a retry exceeds the service’s size limit, Workbench looks up the original placement and its timeline. An unconfirmed command stays pending, even when no record is visible yet. Use **Inspect putaway position** after confirmation to see the original count and subsequent activity. The [recovery scenarios](../../src/workbench/tests/putaway-recovery.spec.ts) check delayed saves and conflicting counts.

The [split scenarios](../../src/workbench/tests/putaway-splits.spec.ts) cover a lost reply, concurrent placement, preserved basis and a narrow screen. The [resumption scenarios](../../src/workbench/tests/putaway-resumption.spec.ts) cover mixed intake, receipt inspection, wrong-purchase links and closed receipts.

## How ranking works

Add Part favors measured fits, then ranks by consolidation, space, drawer sequence and front access. With consolidation enabled, an exact match adds 500 points. Another permitted color of the same part and condition adds 20. The cabinet with the most matching active bins gets preference. The next eligible slot adds 80 points. A large bin with less than 5% projected fill that could hold more than 50 pieces stays available as a last resort when no regular measured option fits. The manual code check evaluates that bin independently. Neither score nor a manual entry can override a hard restriction.

## Inspect a drawer or a locked part

Open **Locations → Browse storage capacity**. Choose a cabinet and drawer or search for part of a path. The type filter limits the displayed locations and their totals. A single category includes all bins that accept it. A combination selects that exact profile. Select a bin to inspect it. The physical count includes held and quarantined items still there. Totals count each item identity once per bin and condition, so the same part in two bins contributes two bin lots. A physical move or sale changes the balance when the pieces leave that position.

For measured bins, the drawer percentage divides the sum of occupied volumes by the sum of usable capacities. A 10 mL bin holding 5 mL and a 90 mL bin holding 9 mL give 14% across the drawer. Any unknown bin capacity or unmeasured contents leave the group percentage unknown. Check the known occupied volume and missing measurements. Green indicates below 70%, amber begins at 70% and red at 90%. The configured fill ceiling is independent of these indicators.

Under **Bin lock**, select a current holding or find a confirmed part in the catalog. Review the part number, color, variant and source. Quantity ordering combines new and used pieces of the same part and color. A change of catalog identity cannot silently change a lock or relabel old stock.

Open **Part and color history** under a saved lock to find its positions across bins, including empty positions. Follow a receipt position to its inventory timeline or an opening position to its opening bin. Check the position's current balance before handling pieces. A transferred piece appears in more than one historical position. Never add historical placements to infer receipts. A changed or removed lock invalidates further requests for the old version.

## Review inherited rules without activating them

For an approved offline review, use the [isolated capture procedure](m8-offline-migration.md) and the release that matches that capture. Call [review_storage](../../scripts/migration/storage_review.py) with the guarded restore reader, the original capture pair of bytes and proof, and the reviewed release commit. The report stays private. It contains physical paths and identifiers. Keep each version beside its original evidence.

1. Match the recorded release against the independently reviewed commit. The caller supplies this identifier. Check the opening plan digest and archive roots. The reader repeats the projection and verifies the schema and full records before and after reading. Discard mismatches. For a pair of captures, review both separately and reconcile changes by stable source identity.
2. Review every leaf, including empty bins, and distinguish it from an archived location, parent or placeholder. Resolve conflicting aliases, repeated drawer slots, stale paths and unknown addresses against physical labels. The report compares the cabinet found in the hierarchy with the second path segment used for legacy ranking. A mismatch requires review. Never resolve a conflict by guessing which label wins.
3. A local mixing override of false means separation. A missing override inherits the workspace policy. An absent shared setting uses the legacy fallback. The report maps each explicit combination of permitted types. Missing type flags, no permitted types, unsupported settings or precision and bins accepting neither condition require review. The report reads only the five shared placement settings. A workstation’s preferred suggestion count remains separate.
4. Confirm the catalog mapping before using a lock. A color preference has no lock authority. Review category estimates alongside the original dimensions and height rules. Loose packing falls back to the base efficiency, then 65%. A category estimate alone cannot establish a physical measurement.
5. This report has no apply operation. Keep the current V2 policy and records unchanged. [Compare the reviewed layout](#compare-a-reviewed-layout) with an isolated V2 copy before accepting a mapping. Keep actual measurements and operator acceptance separate from fictional results.

The [fictional verification](../../scripts/migration/verify_storage_review.py) runs in a new disposable PostgreSQL cluster through the ordinary offline migration checks. It changes only its synthetic fixture to exercise drift and ambiguous mappings.

## Suggest a return bin

In [Inspect and return finished item](m5-fulfillment.md#return-a-finished-build-to-another-bin), choose **Another registered bin** and **Suggest return bins**. Check the reasons, current use, projected fill and clearance warnings for one finished item. Selecting a suggestion refreshes the ranking and checks its registered identity, revision, capacity, occupancy and fit again. The scan field stays empty. Confirm the physical bin before saving.

The original bin remains part of the layout. The `excludeLocationId` query removes it from the available alternatives before the oversized fallback and result limit. Try a limit of one with the original bin ranked first. The next eligible bin should appear. If the registry changed between ranking and selection, request new suggestions or look up the physical label. The server checks current eligibility at confirmation. A manual lookup remains available for a display-name change that makes a historical catalog revision ineligible for automatic ranking.

## Compare a reviewed layout

Run `python -B scripts/migration/verify_placement_comparison.py` against the local test release. The script creates a disposable store with three fictional bins. It checks the ordering below, then restricts the second bin to sets. The comparison must identify its changed storage type, the refusal, the new explanation and its removal from the shortlist.

| Bin for one 10 mm cube | Current fill | Projected fill | Direct score | Suggestion score | Expected explanation |
| --- | ---: | ---: | ---: | ---: | --- |
| One identical piece in a 20 mm cube | 19.23% | 38.46% | 535 | 550 | Consolidation and proximity |
| Empty 9.75 × 20 × 20 mm bin | 0% | 39.45% | 35 | 115 | Check physical clearance at the next slot |
| Empty bin without measurements | Unknown | Unknown | 15 | 85 | Check fit by hand |

For a private rehearsal, keep the original [storage review](../../scripts/migration/storage_review.py) inactive. Prepare the comparison case independently of V2's recommendations. The [fictional case](../../scripts/migration/verify_placement_comparison.py) shows the input fields. Pin the release recorded on the source review, opening plan digest and digest of the whole review. Map the selected source part to a confirmed V2 catalog ID and revision. For every active bin include the registered location ID, revision, physical quantity and expected individual check. Record the expected shortlist and its reasons separately. Cabinet preference applies only to the ranked list. A bin missing from a limited list may still accept a direct placement.

Call [compare_placement](../../scripts/migration/placement_comparison.py) with the review, case and signed-in GET reader for the isolated copy. The reader checks both the individual bins and Add Part with fit details. Explicit lock and alias mappings use the source restriction or alias ID as key. A lock requires the reviewed catalog ID and color ID. An alias requires the reviewed spelling. A color preference cannot stand in for a lock. The comparison has no apply operation.

- **Unresolved** means a required mapping, supported rule or reliable read was missing, or the evidence changed between reads. Resolve it before relying on a result.
- **Different** names the affected field with the one-based position after sorting active bin codes in uppercase or the suggestion rank. Inspect the private records to resolve the difference.
- **Match** applies to this item, quantity, mapped locations and recorded expectations. Keep the case, evidence digests and independently verified target release together. Inspect category height, packing mode, upright orientation and separate-space settings independently. The comparison checks their effects in this case but does not certify those settings. A match cannot establish physical clearance, prove that all catalog mappings are correct or authorize publication.

## What to verify

Use a new disposable instance. Leave the operating store, workstation and any historical snapshots untouched. Use invented stable codes and the same eligible part throughout each comparison.

| Scenario | Expected result |
| --- | --- |
| 60 × 20 × 10 mm piece, 65% loose efficiency, 90% maximum fill. Bins A, B and F measure 20 × 20 × 20, 25 × 65 × 20 and 80 × 65 × 40 mm. Their piece limits are 60, 40 and 20. | One piece fits B after rotation and also fits F. Two and four qualify only for F. A fails even with spare piece capacity. Changing to an independently recorded 100% stacked efficiency admits two in B, never four. |
| Two candidate drawers, each with an available second slot. The first slot of one cabinet contains this part. | The next slot in that cabinet receives the preference. Restrict it to a different condition and it drops out. Verify the same rule on typed entry and scan. |
| Held or quarantined pieces, split positions and mixed measured and unmeasured contents | Physical pieces consume capacity once. A missing measurement cannot produce a verified fill. The known portion still enforces a lower bound. |
| Stock from two purchases competes for the last space | Only one save commits. The rejected attempt leaves no delivery, placement or Add Part receipt. Replaying the accepted command returns the same receipt. |
| Part-out consumes a source in its output bin | Validate the final contents across all outputs. Reject an excessive batch atomically. Preserve valid net reductions and exact cost allocations. |
| A color restriction is followed by a distinct-item limit | A transfer cannot bypass either one. The source stays intact until the receiving bin accepts the pieces. |
| Operator updates an old settings page, loses a response or refreshes | Reject stale versions. Retry the original command without creating another event. Separate unknown outcomes from rejected changes. |

## Find a bin for each part-out output

Open **Inventory → an input position → Record a manual part-out**. Enter the input quantity. Enter an output item and its quantity, or choose **Use counted pieces** from the [set contents review](m8-5-set-resale.md#review-a-set-contents-list).

1. Choose **Find a bin** on the line you are placing. Only one picker opens at a time. The shortlist uses the same storage profiles, size checks, locks, mixing limits and cabinet preferences as Add Part.
2. Review the proposed space. The picker subtracts the consumed units once in their original location. It includes every other output that has a bin, including pieces awaiting inspection and rows on other pages. The selected line contributes only once, even if you are changing its destination. **Current fill** describes this draft before adding the selected line. **Projected fill** includes that line. Unassigned lines still need space.
3. Select a suggestion or choose an active bin manually. Check any physical fit warnings. Scan or type the actual bin label. A new choice clears the previous scan. Use **Refresh suggestions** after another operator moves stock. An invalid assignment on any other output can prevent a recommendation. Choose **Clear destination** in that output’s bin list to remove its bin and scan while keeping its count and cost.
4. Review combined capacity and confirm all physical labels and costs. Only **Record part-out** posts the transaction. Use **Clear changed destinations and keep counts** if updated bin details block editing. Recheck those bins before assigning them again. If stock has changed, recheck the assigned bins and the source. For a counted set, **Review stock and keep counts** retains the quantities when the source is still current. Reconfirm labels before recording.

### Check the draft

- Fill a source bin to its piece limit. Consuming one unit allows one replacement. In a bin already over the limit, check a net reduction.
- With two spaces free, assign a single quarantined piece and look for room for one more. Increase the first quantity to two. The full bin disappears from the shortlist. Repeat with a forbidden color combination and a conflicting lock.
- Save a two-piece set count and its chosen bin. Put away another receipt using one of the last two spaces. Resume the count. Verify the quantities and assigned cost, the capacity warning and a blank confirmation field. Choose an eligible bin and check that it still needs a scan.
- Check suggestion requests leave the purchase unchanged. Concurrent edits can still take a suggested space. The final posting transaction checks the resulting contents before committing any line.

## Boundaries

Schema 59 expands the permitted combinations without rewriting stored settings. Schema 58 adds three append-only setting histories and a record of superseded physical catalog identities. A display-name edit preserves the storage identity. Revisions lost before this upgrade remain unknown. Item dimensions apply to the recorded catalog revision. Bin rules stay with the stable location identity. Every successful write has an audit receipt. No existing measurements are inferred from inventory history. Editing storage policy and editing bin locks are separate operations.

Physical volume is an estimate. The legacy 0.5 mm tolerance applies to each axis. Any suggestion that needs this margin requires a hand check. The separate-space rule applies to identical pieces too. Without it, a quantity beyond the disjoint grid needs a nesting check. The configured fill ceiling and piece limits still apply. Rotation rules reject a single piece that cannot fit. A uniform grid can understate how many pieces fit in mixed orientations. Such a layout needs a manual check even when the known volume is within limits. A physical comparison against the actual drawers, category-specific calibration, import of reviewed layout data and review of inherited restrictions remain separate evidence for I04. Keep the operational switch on hold.

Use the [normal verification cadence](m2-foundation.md#choose-checks-for-a-change). Check the placement scenarios and affected browser workflows while editing. Run the routine suite for shared schema changes before merging. Use the stopped-copy upgrade and rollback procedure before a persistent upgrade. Keep historical evidence and the matching application release together.
