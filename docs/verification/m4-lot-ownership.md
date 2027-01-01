# Trace a simulator order lot to receipt stock

A marketplace inventory ID identifies a listing. BrickVault's offer ID identifies the local sale terms and can be backed by several receipt positions. A dated binding records when an operator confirmed that these two records describe the same offer. The simulator store has one ownership history per inventory ID.

## Confirm a lot

These steps apply to receipt-backed offers. For a finished build, use [Compare a simulator lot](m8-5-build-projects.md#compare-a-finished-draft-with-a-simulator-lot) in Inventory. This read-only check leaves ownership unchanged. Use the separate [finished listing confirmation](m8-5-build-projects.md#confirm-a-finished-listing-link) after inspection.

1. Sign in and open **BrickLink inventory**. Select a lot from the latest complete observation. A newer incomplete sweep needs a complete recheck before a new binding can be confirmed.
2. Select a local offer and choose **Compare selected offer**. Compare its catalog identity, condition, color, completeness and inspected contents with the observed lot. For a set, explicitly confirm whether the listing includes its original box and printed instructions. The seller's description is visible beside the local evidence. Workbench shows the dated simulator listing price and the local offer price separately. Earlier inventory observations without price evidence remain unknown. The local price requires a verified currency scale. BrickLink's set completeness field identifies complete, incomplete or sealed sets. It does not establish whether the instructions or box are present. [BrickLink inventory representation](https://static.bricklink.com/alpha/default/api_wiki.html)
3. Check the contributing purchases, receipt positions, bin codes and quantities. Record the evidence for your selection, then choose **Confirm lot binding**. The saved record contains the lot observation, selected offer and confirmation time. An intervening change requires a fresh comparison.

In the fictional example, lot 41001 and lot 41002 share catalog number LAB-TRAIN. The boxed set with printed instructions is backed by two purchases. The loose set has a separate offer and receipt position.

## Verify an order line

Starting from a finished item, [review the saved orders for a listing](m8-5-build-projects.md#review-saved-orders-for-a-listing) to find the revision that still contained the lot.

Open **Order discovery**, choose an accepted order revision, and follow the ownership link beside the line. Workbench checks the inventory ID, the recorded line terms and the ownership interval for the order date. A ready line can be confirmed. A missing or conflicting link, unknown order date or insufficient backing appears for review. Read the individual shares shown before recording the outcome.

For an added or materially amended line, Workbench checks the ownership interval between the last observation before the change and the observation that captured it. Increasing the original line quantity also requires the same binding at the original sale. Later changes to the order status preserve that evidence. A changed catalog record requires review before a fresh resolution.

The saved resolution identifies its accepted revision, lot and binding. Its receipt positions and quantities describe the evidence at confirmation. Later bin transfers preserve that recorded evidence. Reserving units for a customer is a separate [buyer-demand workflow](https://github.com/abrianbaker80/BrickVault-V2/issues/49).

**Retire binding** closes its effective interval. An earlier order can still use the historical association. Binding a lot today cannot establish who owned it for an earlier sale. A remote ID with recorded history cannot be reassigned to a different local offer. Retirement alone also leaves previously linked offers outside operations that require proof of an unpublished internal draft.

## Exercise the fictional sales

The inventory simulator serves the two listing descriptions. The order simulator can also list orders 71011 and 71012 with a specified sale time. After establishing the relevant bindings, pass a timestamp with an explicit UTC offset using `--sale-at`, discover the orders, and read their contents with the installed worker. Keep the sale time fixed when replaying the same source evidence. [Inventory observation](m4-inventory-observations.md) · [Discovery](m4-order-discovery.md) · [Read order contents](m4-order-revisions.md)

Order 71011 includes the boxed set and an unobserved part lot. Order 71012 includes both used sets and can demonstrate which offer was in force for each line on its sale date. The binding workflow runs against these fictional records. [Dated lot ownership checkpoint](https://github.com/abrianbaker80/BrickVault-V2/issues/70) · [Live provider qualification](https://github.com/abrianbaker80/BrickVault-V2/issues/56)
