# Compare set resale

[W04 under M8.5](https://github.com/abrianbaker80/BrickVault-V2/issues/99) · D22 and D25

## Review a set contents list

Choose **Inventory → a received set → Record a manual part-out → Set contents**. The displayed set number and variant identify the edition. Use one set by default or enter a larger available quantity under **Input units consumed**. A list describes **one** set. Workbench multiplies it by the selected number of sets.

1. Choose a UTF-8 **Contents XML** file you own or have permission to use. Enter the list source, version and date. Check the edition against the file before confirming. The file itself does not identify the parent set. This workflow never requests a live catalog or transmits the XML.
2. Choose **Load contents**. Workbench fills expected quantities and matches confirmed catalog identities. For an ambiguous item or a variant, select the exact catalog record. Check the condition and part color. An unmatched part can be counted absent. A positive count needs an exact match.
3. Choose **Remember contents for this set** to reuse the expected list on this browser for the current workspace, operator and catalog revision. The next receipt of the same set offers **Use saved contents**. Only the one-set list and catalog choices carry forward. Counts, extras, quarantine, prices, bins and costs start fresh.
4. Compare resale before dismantling. Blank counts use expected quantities. Once counting starts, actual quantities replace the estimates. A blank count can never become a posted output.
5. Check each physical line. Enter a count, including **0** for a missing item, or use the expected quantity after counting it. Record extra matching pieces in the same count. Use **Add extra item** for a different catalog entry. Quarantine a line when the pieces need inspection. The missing and extra totals remain separate even when the same number of pieces is missing and extra. On a long list or during a search, choose **Go to line** to clear the filter and focus the first unchecked component.
6. Choose **Use counted pieces**. Only positive reviewed quantities enter the output form. Check all output pages. For more than eight outputs, the ready count includes every page. Use **Go to output** to focus the first missing bin, scan or cost. A bin over capacity also needs attention. The final checks still cover the input, remaining material and total cost. Choose [Find a bin](m8-5-placement.md#find-a-bin-for-each-part-out-output) to see suggestions and confirm each label. Use **Edit counts** to change identities or quantities. This clears the physical confirmations. Complete the cost and any discarded or lost material checks before **Record part-out**.
7. After a rejected post or changed destination, choose **Review stock and keep counts**. Recheck the quantities and labels. If the input receipt changed, the old count stays visible for inspection. Choose **Discard unsaved count and start over** only when ready to start a fresh count.

### Save and resume

**Save progress** saves a snapshot in the current browser under the current operator and workspace. Reopen the same position and choose **Resume count**. Check the set before reusing the count. Check each changed catalog match and recount it. The saved bin and assigned amount can be reused when the output item, revision, quantity and disposition still match. A revised bin needs a new selection. Scan the labels again and recheck the reason, losses, residual cost and final confirmation. Prices remain page-only.

An earlier receipt or bin revision cannot resume. A second tab saving a newer count stops the first tab from overwriting it. Closing a count leaves the last explicit save in place. A verified posting clears its own saved count. If the reply is lost, retry the pending command before doing more work. Inspect the resulting receipt for the original units, assigned costs, quarantine and remainder.

### Supported contents XML

Use plain INVENTORY XML up to 512 KiB with 1 to 2,000 distinct lines. Each ITEM has ITEMTYPE (P part or M minifigure), ITEMID, CONDITION (N new or U used) and exactly one positive QTY or MINQTY. Parts need a positive COLOR. For a minifigure, omit COLOR or use 0. The selected count cannot exceed 1,000,000 pieces. Duplicate identities, unrecognized fields and ambiguous quantities require correction at the source.

```xml
<INVENTORY>
  <ITEM><ITEMTYPE>P</ITEMTYPE><ITEMID>TRAIN-WHEEL</ITEMID><COLOR>7</COLOR><QTY>3</QTY><CONDITION>N</CONDITION></ITEM>
  <ITEM><ITEMTYPE>M</ITEMTYPE><ITEMID>TRAIN-DRIVER</ITEMID><MINQTY>1</MINQTY><CONDITION>N</CONDITION></ITEM>
</INVENTORY>
```

## Compare an intact sale with parts

1. Open a received set in **Inventory**. Check the exact edition, condition, box and instructions. If packaging details are missing, inspect the set before entering an intact quote. Keep a factory seal intact.
2. Follow **Record a manual part-out** and expand **Compare intact and part-out resale**. Enter the number of sets in **Input units consumed**. This selects the cost of the exact available units. Buyer claims, quarantine and build holds still limit availability.
3. Use the loaded components or enter an expected output item, total quantity across the selected sets and disposition for each component. Use **Accepted stock** for parts and minifigures you plan to sell. The comparison excludes retained components and groups matching catalog revisions across bins. Leave the physical confirmations empty during planning.
4. Record the source and observation date for the prices you enter, in the receipt currency. Match the exact edition and buyer-visible details. Use a sealed quote only after checking every selected set is new, complete, boxed, includes the instructions and still has its factory seal. Changing the seal choice clears the intact quote.
5. Choose **Check recorded guides** for local part and minifigure suggestions. No provider request is made. If a catalog entry has changed, Workbench flags that component and continues checking the others. A typed quote stays visible for reference but cannot price an outdated component. Review its catalog identity before including it. The subtotal covers priced pieces only. Verify the dates and fill gaps with unit quotes from the stated source. A variant needs its own quote. For a current item, a manual quote takes priority, including when incomplete. Clear it to use an eligible guide again.
6. Check the number of priced pieces, the retained count and every expected output. Choose **Compare reviewed quantities**. The result assumes every accepted piece sells at the estimated price. Adjusted cost combines the selected units’ receipt item cost with the exact invoice amounts attributed to them. A pending entry, unallocated remainder or unknown item cost withholds the adjusted total. Allow separately for selling fees, outbound shipping and labor. This comparison does not establish profit or record revenue.

This estimate lasts for the current page. It never reserves, consumes or lists stock. If you decide to disassemble the set, verify the physical pieces separately before confirming bins, cost allocations and any remainder in the [part-out workflow](m3-receiving.md). Only **Record part-out** submits those changes. Balance the original item cost across outputs and monetary remainder. Invoice adjustments follow the original materials separately. Adding them to the assigned costs would count them twice.

## Check the comparison

- Use two fictional sets with a combined item cost of USD 10.001. Enter USD 10.001 per intact set. Split three wheels across two lines at USD 7.001 each, add one variant at USD 1.111 and retain two other pieces. Expect USD 20.002 intact, USD 22.114 in components and USD 2.112 more in gross component sales.
- A missing price permits only a priced subtotal. Verify that a changed component or quantity invalidates the result, retention excludes those units and changing a variant never transfers a manual quote. Unknown cost stays unknown. An unverified accessory record prevents an intact comparison.
- Verify keyboard entry, narrow layout, accessible controls, unchanged purchase and zero stock commands. Check the existing minifigure repair workflow with matching and missing cached guide evidence.
- Check one set from a two-set receipt with USD 10.002 in original item cost and USD 0.11 in freight. The first set carries USD 5.001 in item cost and USD 0.05 in freight. Verify USD 5.051 adjusted cost. Assign USD 5.001 across the outputs. Count one wheel missing, one extra quarantined tile and one driver. Drop the posting reply, reload and retry. Expect one remaining set, three accepted pieces and one quarantined piece. Verify no publication and a fresh expected list on the next count.
- Save a count and an assigned bin for the first purchase. Receive the same set on a new purchase without its box and instructions. Reuse the list. Check that the new receipt supplies its own cost and contents, that the bin, scan and assigned cost start empty, and that counting one wheel short changes the better estimate from part-out to intact.
- Check three changed catalog entries followed by two units of a fourth part with a valid guide at USD 1.01. Verify a partial USD 2.02, three unpriced rows and no complete comparison. A workspace change must discard any late prices and stop queued reads.
- With 13 component lines, leave the first count blank and use the last page to return to it. Check that an assigned bin on the first output page affects space on the second. Leave a scan blank, return to it using the keyboard and confirm that the ready count updates across pages. No preview should post stock.
- Check a stale bin, changed catalog entry, unresolved invoice, competing browser tab and invalid file. Confirm an unverified review cannot issue a stock command.

This is an operator-supplied list workflow. It does not download provider inventories or synchronize drafts across devices. Integrated qualification and comparison with the operator’s representative set remain open.
