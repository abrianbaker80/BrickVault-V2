# M8 offline migration rehearsals

[Issue 93](https://github.com/abrianbaker80/BrickVault-V2/issues/93) tracks [MIG01–05](../architecture/FEATURE_MATRIX.md#m8--rehearse-data-migration-shadow-comparison-and-backout). MIG01–05 have partial evidence. The [operator procedure](m8-operator-rehearsal.md) combines two fictional snapshots in one reconciliation report. Public fixtures and results are fictional. Keep all source-specific findings private. V1 remains the only live publisher. All reports explicitly disable promotion and publication. The ledger command writes only to newly created disposable V2 databases.

## Reproduce the fictional checks

Use Python 3.13 from the repository root. The PostgreSQL check also needs a local PostgreSQL installation with server and client binaries. It creates and removes its own temporary password-protected cluster on loopback. It ignores inherited PostgreSQL connection settings.

```powershell
python -B -m unittest discover -s scripts/migration -v
python -B scripts/migration/verify_postgres.py --bin .tools/foundation/pgsql/bin

$base = Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString())
python -B scripts/migration/rehearse.py example "$base.source.json"
python -B scripts/migration/rehearse.py run "$base.source.json" "$base.stage.json"
python -B scripts/migration/rehearse.py example --interrupted "$base.interrupted.json"
python -B scripts/migration/rehearse.py run "$base.interrupted.json" "$base.review.json"
```

Use a private temporary directory outside Git. Every output requires a new filename. A rejected run exits 1. A review report exits 2. Exit 0 means the offline checks passed. Neither report authorizes import. Treat reports as restricted even when fields are projected.

| Fictional case | Independent expected result |
| --- | --- |
| Ordinary | 22 source identities. Three used pieces split between bins with one build hold and one order reservation. Two otherwise matching sets differ in box and manual. Five units recorded and placed, two with unknown cost. Paid values CAD 3.69 and USD 4.00. No exceptions. |
| Interrupted | 30 source identities. Same stock balances. One additional unit already deducted at packing, one incomplete figure, one uncertain tracking step, two pending client requests and an acknowledgement. Six exceptions include separate order and allocation checks on the packed unit. |
| Schema probe | 88 minimal PostgreSQL tables with fictional keys. Repeated capture matches. Row drift changes counts. Constraint drift changes the schema digest. Truncation, an unexpected table and a missing primary key stop the run. This tests catalog inspection independently from business data projection. |

## Compare listings with bin claims

Run the [listing comparison](../../scripts/migration/exposure.py) on a fictional snapshot using the private temporary directory above. The example exits 2 because it needs review. The restricted library accepts original capture bytes with the same independent evidence as a full rehearsal.

```powershell
python -B scripts/migration/rehearse.py example --listings "$base.listings.json"
python -B scripts/migration/rehearse.py exposure "$base.listings.json" "$base.exposure.json"
```

The example has three used pieces, two in one bin and one in another. A customer and an internal build each have a claim on one piece in the first bin.

| Evidence for this lot | Units | How to interpret it |
| --- | ---: | --- |
| Recorded | 3 | Total quantity on the lot. Resolve differences with its bin records before relying on a balance. |
| V1 expected | 2 | The V1 comparison subtracts the unfilled customer commitment by remote listing ID. It does not subtract the build hold. |
| Cached | 2 | An earlier observation agrees with V1's calculation. The cache contains no stockroom, retention or buyer-visible contents evidence. |
| Unclaimed | 1 | The first bin has no unclaimed units. The second has one. A cache excess of one needs review. |

Check `cached_minus_expected` and `cached_minus_unclaimed` separately. A positive difference means the cache was higher. A null difference means the comparison lacks reliable inputs. Always inspect uncovered orders, uncertain writes, unassigned claims and missing observations. The report cannot establish current visibility, physical quantity or how many pieces to list. It never changes a hold or submits a correction.

- Reproduce the V1 order calculation for customer lines linked to the remote listing, with no packing or shipping timestamp and status pending, updated, processing, ready, paid or packed. Subtract the quantity already packed on each line and clamp each commitment and the resulting expected quantity at zero. Purchases do not create customer demand.
- [Bin claims](../../scripts/migration/placement_claims.py) count each active hold or allocation once at its actual placement. Picked units remain part of the reservation. V1 can already have deducted packed units. Report disputed custody, missing bins and overloaded placements even when another bin has enough pieces. Keep uncovered demand separate from the arithmetic balance.
- Preserve one row per local lot, including zero quantities and distinct sets with the same number. Box, manual, condition and completeness stay attached to the individual lot. A duplicate remote ID leaves its observation and commitments in one unmatched record. A missing cache entry stays unknown. Even a matching quantity requires fresh independent evidence before a publishing decision.

If a cancelled pick loses its local link, check the original line and every candidate lot for the recorded remote listing. A disputed pick or pack keeps those lot balances unknown until custody is verified. Reported line quantities remain separate from placement claims.

The PostgreSQL exercise checks each fictional lot against [independent SQL](../../scripts/migration/verify_exposure.py), including a packed deduction and separate boxed and loose sets. The comparison reads the verified capture twice and leaves the opening ledger unchanged.

## Check historical shipment links

An inventory reload can reuse a local number that an older shipment still carries. Start with the unchanged capture. Keep a disputed line blocked unless an independent comparison establishes all of the following.

1. An earlier inventory archive from the same installation associates the old local number with the shipped listing, part, color and condition. The shipment itself must have an unambiguous order and line, a packing time, a handoff time and complete quantities. An archive may predate the sale. It cannot establish handoff.
2. The inventory event history shows that a later reload put a different item and listing at that number. Verify the insertion time and both sides of the reuse against the current capture. Account for all competing bindings and inspect any missing allocation evidence separately.
3. The original listing either survives at one exact, catalog-resolved lot from that reload or is absent. A similar part alone cannot identify a listing. An absent listing has no current lot reference and gives no evidence of a sellout.

Record only reviewed lines in a restricted [shipment register](../../scripts/migration/shipment_links.py). The [fictional example](../../scripts/migration/examples.py) shows the canonical fields. Retain the prior archive, the independent audit and the register separately. Check their SHA-256 values and retain the approved register digest outside the candidate input. The register records conclusions from those checks. The reader cannot authenticate an earlier archive from a digest alone.

Pass `ShipmentReview(data=register_bytes, expected_sha256=approved_digest)` as `shipment_review` alongside the existing capture evidence. Use the same register on both sides of a comparison. Every entry must still match the full source order and line digests, both identities, the reload time and the expected destination or absence. A changed binding, duplicate, allocation, shortage, partial pick or missing handoff rejects the reviewed run. Unreviewed rows retain normal custody checks.

The reader checks original source controls first. Each reviewed line keeps the reported local reference, remote ID, evidence fingerprints and missing-deduction warnings. Its historical link claims no current stock. No reservation, cost layer or additional deduction follows from the link. Rehearse in fresh disposable databases and preserve earlier seals.

In the fictional ledger exercise, line 62 retains reported key 12 and references lot 11. Line 63 retains reported key 13 and has no current listing. Both historical deductions need review. Lot 11 still has three pieces, one customer reservation, one build hold and one unclaimed piece. The two sets at keys 12 and 13 each retain one piece. Check the original and resolved keys after commit and reject a retry that omits the review.

### Read a reviewed shipment

Open the affected order line in the private review or qualification sheet. A **Historical shipment** entry requires a verified shipment register. The **Reported lot** identifies the local number in the original order. The reload assigned that number to a different item. Under **References**, compare the original and replacement listing references and the fingerprints of the archive, audit, review and entry.

| Result | How to read it |
| --- | --- |
| Matched lot | The original listing and item details match a different lot in this capture. Follow that reference to check the match. The shipment makes no claim on this lot. |
| Original listing absent | The capture has no matching listing. The sale remains in the history. Absence alone cannot prove that the lot sold out. |

In the fictional example above, each line shows one picked and one packed in V1, with zero active picks and reservations. Keep the missing allocation warnings open for investigation. Do not deduct the shipment again. The line cannot establish physical handoff or current availability.

A newly generated case binds the added evidence to its case ID. Retain earlier reports and their decisions with their original inputs. Do not transfer a decision to a changed case. A line without a verified link keeps its ordinary review fields.

## Review purchase history

The [purchase report](../../scripts/migration/purchases.py) groups historical orders marked `out` after validating the original snapshot and its opening plan. V1 assigned that direction to pre-existing orders during a migration. Check the original evidence before accepting any purchase. The local order line can refer to a lot through a listing match. That reference alone cannot identify a receipt, its cost or the units that remain.

```powershell
python -B scripts/migration/rehearse.py example --purchases "$base.purchase-source.json"
python -B scripts/migration/rehearse.py purchases "$base.purchase-source.json" "$base.purchase-review.json"
```

The example exits 2. Check the two orders separately. The customer order stays outside the purchase report.

| Fictional status | Line extensions | Recorded total | Shipping | Difference |
| --- | --- | ---: | ---: | ---: |
| Received | 3 × 1.2345 plus 1 × 5.1250 | 11.33 | 2.50 | +0.0015 |
| Cancelled | 2 × 0.7500 | 1.50 | 0.00 | 0.0000 |

Count the order total and shipping once per order. Compare their difference with the sum of the extended lines at four decimal places. A second calculation uses integer ten-thousandths from the original rows. Missing shipping or missing lines leave the difference unknown. Verify any recorded zero against the original documents. Never assign a difference to tax, fees, freight or discounts automatically.

Keep missing and duplicate identifiers, unclassified lines and cancelled records visible. Check cancelled orders for packing and shipping dates even when no lines remain. Inspect disputed allocations alongside line quantities, including a reported zero that disagrees with an active bin claim. A missing line identifier stays empty. The report gives no currency to an order based on a lot's paid price, combines no monetary amounts across orders and creates no accounting entries. Verify independent purchase documents, payments, actual receipt quantities and currency before applying any cost.

## Compare movement between captures

Use the ordinary example above as the first snapshot.

```powershell
python -B scripts/migration/rehearse.py example --shipped "$base.shipped.json"
python -B scripts/migration/rehearse.py example --wrong-bin "$base.wrong-bin.json"
python -B scripts/migration/rehearse.py compare "$base.source.json" "$base.shipped.json" "$base.delta.json"
python -B scripts/migration/rehearse.py compare "$base.source.json" "$base.wrong-bin.json" "$base.review-delta.json"
```

[The comparison](../../scripts/migration/delta.py) verifies both source inputs again. They must be distinct snapshots of the same installation, format, schema and migration history in chronological order. Only the separate restricted library path can supply verified archive options. Use the individual opening reports for row-level investigation. The comparison returns input digests and aggregate changes per stream. It flags dropped identities, changed bindings, disputed consumption and outstanding exceptions on either side.

Both examples show one new shipment and a decrease from five units to four. A newly observed packing deduction must reconcile at both the lot and the placement. Compare the local packing and consumption timestamps to each other and to local order and shipment dates. A later reconciliation may preserve an earlier packing date and requires review. Do not assign a time zone to these fields. Check retained build holds for changed project, bin, lot, part and color. The first comparison exits 0. The second exits 2 with one unit short in one bin and one extra in another. A later handoff of a previously deducted unit has no further stock effect here. Keep new allocations against previously packed or closed orders under review as possible historical corrections. Net agreement cannot establish the event sequence, physical handoff or the cause of offsetting activity within one bin. Review other movements against their original evidence. Neither case authorizes a correction or a transition.

### Check packing between captures

A buyer can place an order before V1 imports it. For example, a later capture might contain a shipment for two pieces, one from each of two bins. Check the order, line, listing, lot and each consumed allocation. The order date may precede both captures. The deduction belongs to packing. A later change from packed to shipped cannot explain a second deduction.

V1 stores local packing and shipping times without a UTC offset. The comparison checks whether any single offset from UTC−12 through UTC+14 allows packing after the first capture and packing and shipment by the second. If the gap between packing and shipment is at least as long as the capture interval, the line needs review. Check clock changes and source records independently. A plausible time cannot establish the actual time zone or prove the event.

Check the whole line before accepting any draw. Ordered, picked, packed and consumed units must agree, with no remaining reservation. Both captures must support the identities of the affected lot, position and bin. Duplicate bin codes or positions, ambiguous items, a previously closed order, shortages and conflicting claims require review. A disputed draw keeps the other draws on that line out of the movement calculation. In the two-bin example, an unsupported shipment leaves two pieces short at the lot level and one in each bin. Both views describe the same two pieces.

When a deduction qualifies, the private comparison keeps one entry per allocation in `packing_deductions` even if the movement differences are zero. The summary counts pieces, orders, lines, split lines and allocations. Expand the order line in the private report to see the lot, bin positions and allocation references. Several draws at the same position count once toward the number of positions. References point into the later opening. Check any remaining bin differences independently. The trace cannot identify the cause of a marketplace change, verify handoff or authorize a write.

### Trace a quantity difference

Open the private comparison and check `movement_trace.lots` and `movement_trace.placements` separately. [The operator report](m8-operator-rehearsal.md) carries the row counts and SHA-256 of the entire comparison. Both input and plan hashes are part of the comparison. To verify an existing file against a fresh computation, add `--comparison` to the reconciliation command. A different capture, altered row, reordered file or other byte change stops the command before it creates a report.

For each nonzero difference, start with the later quantity, subtract the earlier quantity, then add only newly supported packing deductions. A missing observation is `null`. It contributes zero to the arithmetic and remains distinguishable from an observed zero. Each qualifying deduction identifies the allocation, order, line, placement and number of pieces. The source references match the restricted opening ledgers. Resolve the references against the correct capture. A reused key, changed bin or uncertain listing needs separate identity review. Never add lot differences to placement differences. They measure the same stock at different levels.

In the wrong-bin example, the first placement falls from two to one with no supported packing deduction. Its difference is −1. The second stays at one despite a one-piece deduction. Its difference is +1. The lot difference is zero. Inspect both bins before proposing any correction. An empty list means no net quantity discrepancy at that level. It says nothing about offsetting errors within the same position or other unresolved evidence.

### Review operation history

Use `operation_evidence_changes` to inspect each retained queue entry, fulfillment step and acknowledgement whose recorded facts changed. The report gives the stream, stable source, changed fields and both observations. Follow an attempted listing through the store cache identity. New and removed records appear in the stream counts. A second request against the same lot changes its repeat count without rewriting the earlier request.

- Compare queued and attempted actions, local and remote targets, status, counter and the presence of dispatch, result and processing records. A queued create can dispatch as an update once a binding exists. A queue counter is the stored V1 `retry_count`. Older workers only incremented it on failure. Never infer the number of provider calls from it.
- Retain a completed request without dispatch evidence as fenced history. Check the original payload, time, inventory events and listing. A deleted lot's old local number can refer to a later insert. Keep it separate even when both products look the same. A missing listing today cannot establish which request removed it.
- Compare fulfillment actions and operation references separately from stock movement. Check each acknowledgement's queue, local key, origin and two snapshot flags. A V1 completion or matching revision cannot authorize replay. The comparison detects changes to projected facts only. Inspect the restricted records for the actual payload, response, operator decision or a change inside a retained object.
- In a restricted review of listing costs, match an archived response by listing, item type, number, color and condition. Check the quantity at each observation and whether an outbound update supplied the cost. A matching acknowledgement may reuse that response. Preserve the original decimals, including a fourth digit, and keep missing, zero and conflicting amounts separate. Listing evidence alone cannot supply a receipt, currency or cost layer.

Importer `m8-offline-3` retains valid endpoints and counters even on a malformed attempt. [Independent controls](../../scripts/migration/evidence_controls.py) compare queue entries, acknowledgements, fulfillment steps, Workbench operations, mutation receipts and client journals with the source projection. Check each step against its target order, action, repeat count and completion evidence. Reconcile selected, processed, successful and failed counts on each Workbench operation. Balanced totals alone cannot detect a swapped target. Fresh SQL projections require a nonempty object for a result or snapshot and also accept a literal true result for a queued deletion. Presence alone cannot establish provider success. Keep earlier sealed outputs intact. Rebuild both observations from the original evidence into separate empty destinations when comparing importer revisions. Check older projected flags against the original archive before relying on them.

Run `python -B -m unittest discover -s scripts/migration -p test_delta.py` and the SQL and ledger checks below. The fictional reload changes a completed update into a deletion under the same queue key. Verify the review even though there is no net stock change and both records carry completion evidence. The ledger check reads back the action, targets, counter, result and acknowledgement flags.

### Apply a declared opening cost

D23 allows a reviewed cost for existing listed units at one opening. Keep the decision private. The [cost schedule](../../scripts/migration/opening_costs.py) supplies a separate declared amount alongside the historical ledger, which must continue to match V1. It supplies the declared rate and amount for each covered position. Keep those amounts separate from historical rates, paid amounts, selling prices and purchase reports. A declared cost is not a purchase or proof of a payment.

The example below uses a fictional USD 0.003 per unit. Run each command from the repository root. The proposal, schedule and operator report return 2 for review. Use an independently retained decision digest for an actual rehearsal. Computing the digest below illustrates the file format only.

```powershell
$p = Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString())
python -B scripts/migration/rehearse.py example "$p.before.json"
python -B scripts/migration/rehearse.py example --changed-asks "$p.open.json"
python -B scripts/migration/rehearse.py cost-proposal "$p.open.json" "$p.terms.json" --scope all_listed --unit-cost 0.003
$pin = (Get-FileHash -LiteralPath "$p.terms.json" -Algorithm SHA256).Hash.ToLowerInvariant()
$terms = @('--opening-decision', "$p.terms.json", '--decision-sha256', $pin)
python -B scripts/migration/rehearse.py cost-schedule "$p.open.json" "$p.positions.json" @terms
python -B scripts/migration/rehearse.py reconcile "$p.before.json" "$p.open.json" "$p.report.json" @terms
python -B scripts/migration/rehearse.py ledger "$p.open.json" "$p.ledger.json" @terms
```

1. **Establish the boundary.** Review the installation, capture, input and plan digests, item scope and exact listing, lot and quantity register. Record the owner's rate, scope and reviewed digest separately. The decision is valid only for that opening. A new capture, reloaded listing, moved quantity or changed plan needs a new comparison. Never copy this rate to later receipts.
2. **Count current units once.** `all_listed` selects positive on-hand quantities with a unique local listing binding. Each set or figure counts as one sale unit. `parts` restricts the declaration to loose parts. A duplicate binding, even to a zero row, is ambiguous. Missing or disputed cache observations stay visible. An observation after the snapshot cannot corroborate a quantity, even when the counts agree. Never add cached quantities, claims, historical packing, pending bags or future deliveries. A local binding alone cannot verify live visibility.
3. **Check valuation.** For this fixture, five units in four positions total USD 0.015. In parts-only scope, three units in two positions total USD 0.009. The other two units retain their source evidence only. Compare `later.opening_cost` with the schedule and inspect excluded units, unknown costs, cache differences and unlocated quantities separately. A declaration can cover a missing or conflicting historical cost. Never add the historical value again.
4. **Verify the source ledger.** The [SQL check](../../scripts/migration/opening_cost_sql.py) independently reads the sealed sources and positions and checks every split and amount. [Read the stored balances](#verify-stored-opening-costs) after restart. The fictional batch verifies the opening before separate Add Part receipts with unknown costs. No approval to post, publish or promote follows from these tests. Operational use requires durable provenance through sales, returns and profit reports.

### Compare recorded asking prices

```powershell
$asks = Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString())
python -B scripts/migration/rehearse.py example "$asks.first.json"
python -B scripts/migration/rehearse.py example --changed-asks "$asks.second.json"
python -B scripts/migration/rehearse.py compare "$asks.first.json" "$asks.second.json" "$asks.diff.json"
python -B scripts/migration/rehearse.py reconcile "$asks.first.json" "$asks.second.json" "$asks.report.json"
```

Both reports exit 2. The part moves from 4.0000 to 4.0001 with no price history. The set with its box and instructions moves from 9.0000 to 9.5000 with one history entry. The other set stays at 9.0000. The two revised prices need review. Stock, paid amounts and costs stay the same.

Check `asking_prices.rows` in the comparison and `changes.asking_prices` in the operator report. The [price comparison](../../scripts/migration/asking_prices.py) counts all lots and keeps the details for changes and history. It compares decimal amounts and preserves the original strings. A missing ask differs from zero. The paid currency describes the purchase amount only. The selling currency remains unknown.

1. Compare the recorded `price_per_unit` for each continuing lot. Keep both sides of a reused key separate. Inspect changed listing bindings before associating an old price with a new lot.
2. Check the local `price_history` records by their own identifiers. A record reassigned to a different lot affects both lots but counts once in the history totals. Review missing targets, timestamps before lot creation, ambiguous ordering, gaps and discrepancies with the last recorded price. Entries outside the possible lifetime of the lot stay visible but cannot supply a previous or latest price. Equal local timestamps cannot establish sequence. Recorded times carry no offset.
3. V1 can change the selling price without writing a price history row. Deleting a lot can remove its history. A missing record alone cannot establish a failed update. A recommendation or matching history cannot establish what a buyer saw. Verify marketplace prices separately before relying on them.

### Compare Awaiting Parts

```powershell
$bags = Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString())
python -B scripts/migration/rehearse.py example --figures "$bags.first.json"
python -B scripts/migration/rehearse.py example --figures-later "$bags.second.json"
python -B scripts/migration/rehearse.py compare "$bags.first.json" "$bags.second.json" "$bags.delta.json"
python -B scripts/migration/rehearse.py reconcile "$bags.first.json" "$bags.second.json" "$bags.report.json"
```

Both reports exit 2 for review. The fictional intake starts with two bags of the same used figure. Unit 1 stays on hold. Unit 2 has a completion receipt and a destination lot in the later capture. Another intake adds a new bag. The count stays at two held bags, but three individual records require review. The extra stock unit and its placement remain unexplained until checked independently. A matching lot cannot release a bag or justify a posting.

Read `figure_custody.rows` in the comparison and `changes.figure_custody` in the operator report. The [comparison](../../scripts/migration/figure_custody.py) follows the pending record across captures. Check the intake and unit index together. Several siblings can share one intake receipt. An intake unit or a completion receipt associated with multiple records needs investigation, even if the association moved between captures. Each record counts once in `review_figures` and may have several reasons. Inspect changed fields even when a hold persists.

Check the exact catalog number and condition, both receipt payload flags, completion time and original and current destination references. A missing lot creation date or one that postdates completion even at UTC+14 needs review. Keep a deleted link unlinked. A reused lot number, a similar listing or a historical response cannot prove present custody. The [database exercise](../../scripts/migration/verify_figures.py) reads back the individual references after retrying both isolated openings. It also checks the order, line and quantities of an unresolved shortage. It grants no right to replay a request, release a hold or sell stock.

New SQL captures require a nonempty JSON object for each mutation request and response. A scalar, array or empty object leaves the receipt under review. Older archived flags retain the meaning of the reader that produced them. Rechecking a flag cannot validate the original payload.

### Review historical packing

Use the paired comparison to distinguish a legacy minifigure color convention from a missing or changed listing. Both fictional captures follow the same shipment. Choose a new temporary prefix outside Git.

```powershell
$prefix = Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString())
$tool = 'scripts/migration/rehearse.py'
python -B $tool example --packing "$prefix.first.json"
python -B $tool example --packing-later "$prefix.second.json"
python -B $tool compare "$prefix.first.json" "$prefix.second.json" "$prefix.detail.json"
if ($LASTEXITCODE -ne 2) { throw 'Expected unresolved packing evidence' }
python -B $tool reconcile "$prefix.first.json" "$prefix.second.json" "$prefix.report.json"
if ($LASTEXITCODE -ne 2) { throw 'Expected an operator review' }
(Get-Content -LiteralPath "$prefix.report.json" -Raw | ConvertFrom-Json).changes.packing_history
```

| Observation | Expected result | Interpretation |
| --- | --- | --- |
| One figure with order color zero and no inventory color | One corroborated allocation, one piece | Keep the original values. The same earlier shipment appears twice. |
| Five parts packed from two bins | Two disputed allocations on one order line in each capture | Neither allocation has a current listing binding. Keep both under review. |
| A completed deletion recorded for that lot and listing | One request associated with both draws in each capture | The keys agree. Sequence and remote completion remain unknown. |
| Net movement | Zero new deductions, no unexplained stock difference | The earlier packing history cannot justify any new movement. |

The [packing comparison](../../scripts/migration/packing_history.py) applies only after checking movement independently. V1 can transmit zero for a minifigure with no local color. Zero can also be a real color key. Require the order's zero key, absent lot color and no zero catalog entry or mapping target in either capture. A case difference in an item number, even with only one similar catalog entry, remains disputed.

- Require unchanged allocation and related identities in both captures, a shipped incoming order, exact quantity and timing evidence, a matching active location, matching condition and item number, a single unambiguous catalog record and one identifiable listing and line. No related holds, shortages, competing claims or disputed sibling draws may pass this check. Follow unresolved queue attempts and held order lines by their listing ID even when the local lot reference is absent or points elsewhere.
- Never apply the convention to parts, sets, open orders, newly observed deductions or unshipped packing. Check dates in V1 local time. No local offset is inferred. A shipment impossible even at the earliest valid instant relative to capture stays disputed.
- `compare` keeps opaque references in `packing_history.rows` for restricted review. Use the corresponding `changes.packing_history` totals in `reconcile`. Each allocation appears once across the pair, with per-capture quantities. Reason counts can overlap. The same deletion can appear on several allocations. Count distinct request keys within each capture and never sum the two snapshots.
- A deletion association requires a completed historical request, a recorded dispatch attempt and a result marker for the exact lot and attempted listing. The lot must be unbound and the listing must have no current owner. Keep every matching request separate. A match never resolves the dispute, proves a deletion, supplies a missing deduction or permits a retry. Check the [deletion evidence](#trace-deletion-requests) before deciding how to handle it.

### Trace deletion requests

V1 can record a DELETE attempt before calling the store. If the listing is already missing, V1 can record that outcome and clear the matching local link without sending a DELETE. The projected result marker establishes only that a result was recorded. Inspect the original response and any independent store evidence before drawing conclusions about the request. Keep the attempt, local completion and remote outcome separate.

Unchanged requests can still lack evidence of a send. The [deletion trace](../../scripts/migration/deletion_trace.py) keeps one row per queue key when the requested action or the recorded dispatch attempt is a deletion. If an input denies a dispatch attempt but names a deletion as its attempted action, retain that contradiction for review. The attempted action remains unconfirmed. Run the fictional example with a new temporary prefix outside Git.

```powershell
$prefix = Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString())
python -B scripts/migration/rehearse.py example --deletions "$prefix.source.json"
python -B scripts/migration/rehearse.py deletions "$prefix.source.json" "$prefix.deletions.json"
```

A saved report with deletions returns 2 for review. A report with none returns 0. Failure returns 1. The [operator report](m8-operator-rehearsal.md) includes counts per capture, even when the operation change count is zero. Only the separate detail report includes opaque references. Keep both private.

| Example | Evidence to retain | Action |
| --- | --- | --- |
| Completed with no dispatch record | The queued action is DELETE. The attempted action and attempted listing remain unknown. | Keep the request blocked. Never send it to the current occupant of the local key. |
| Completed with a different historical binding | The attempted listing and current listing disagree. The local completion remains historical. | Inspect the binding change. Never infer remote success from the local completion or a missing listing. |

The [restricted reader](../../scripts/migration/deletion_review.py) can also compare a separately reviewed archive register with the original capture. Check the source payload, local deletion event, listing identity and timestamps against the retained archive first. Retain an independent SHA-256 pin of the exact register bytes for each capture. The reader does not authenticate the underlying audit event.

- Use format `archived-deletions-1` with `installation`, `input_sha256`, `archive_sha256`, `evidence_sha256` and `requests`. The last digest identifies the separately retained evidence. Each request contains positive integer `queue`, `local` and `listing` keys, V1 local `created_at` in ISO format, and a boolean `matching_event` recording whether the reviewer matched a local deletion event.
- Call `deletion_report` with original bytes, the usual capture evidence, `register` bytes and `expected_sha256`. It requires exactly the completed deletions classed as `missing_wire_intent`. A duplicate or omitted queue key, an inconsistent known target or a different capture fails the comparison.
- A different listing created on a later local date at the same key suggests reuse. Keep that occupant separate from the archived request. Check the old listing against independent store observations within their recorded scope and time. Neither the archived request nor an acknowledgement supplies a missing dispatch. Replay, posting, promotion and publication stay disabled.

### Review costs across an inventory reload

A listing can survive a reload under a different local number. A local number can also be reused. Treat either change as a reason to inspect the underlying records. An unchanged store total can hide a lost cost or opposing adjustments on different lots.

- `lot_evidence_changes` lists retained local keys with altered financial evidence, creation time or identity. Check `identity_changed` before comparing the two observations. Review counts are per field, so one lot can affect several counts. Decimal comparisons preserve a fourth digit from V1, distinguish zero from unknown and ignore trailing zeros. The paid price has its own currency. The legacy unit cost has no confirmed currency.
- `listing_binding_changes` groups each shared listing whose local keys changed. The two lists retain every associated lot separately. Use the installation's store cache key to find the listing in the restricted crosswalk. Unbound rows and listings seen on only one side do not establish a match. Both reports use the same source keys as the opening plans.
- When a queue request, fulfillment step, acknowledgement, local lot or listing assignment appears in just one capture, `presence.rows` lists the protected keys and observed evidence. The `listing_bindings` stream groups local owners by listing number. The [review sheet](m8-operator-rehearsal.md#review-changes-between-captures) keeps these cases separate from changed records. Compare their counts with `changes.presence` in the reconciliation report. Both sections are omitted when no such records exist. The comparison command returns 2 for these cases even if quantities reconcile.
- Check the original inventory and bin events for insertions, deletions and changes in identity, cost or quantity. Match consumption to the correct order, placement, time and quantity. Count a matching bin movement and parent quantity change once. A new packing deduction needs a credible lot creation date, stable references and an unambiguous binding. Cost changes alone preserve an independently evidenced deduction and still require review.
- Compare the original receipts, currency and intervening movements before attributing any cost to remaining stock. A new row with an empty cost proves what that insert recorded. A matching listing, quantity or earlier amount cannot identify the units that remain. Keep unresolved costs unknown.

Run `python -B -m unittest discover -s scripts/migration -p test_delta.py` and the ledger check below. In a separate fictional database the [reload test](../../scripts/migration/verify_pair.py) removes a cost of 1.2320 from one lot and moves a second listing from key 12 to 14 without its former paid price. The quantity stays at five. Verify both warnings, zero new packing deductions and no approval to publish or promote either observation. The comparison command exits 2 when review is needed.

### Compare archived listing rates

Run the [listing cost review](../../scripts/migration/listing_costs.py) inside the restricted evidence boundary. It uses a separate reviewed register when an inventory response survives in an archive. Leave the response cache excluded from migration. Never copy a cache, request or response into the opening ledger.

1. Verify the earlier archive, the current archive and the original inventory response against their source records. Retain the response digest and fetch time. Two backups can contain the same cached response. Count that as one observation. Check the scope of the original request and capture any omissions separately.
2. Project the earlier inventory and the archived response to separate lists. For each bound record retain only `listing`, `item_type`, `item_no`, `color_id`, `condition`, `quantity` and `unit_cost`. Use the listing number, never the old local number. Take the earlier rate from `cost_per_unit` and the response rate from `my_cost`. Preserve decimal strings through four places and explicit nulls. Keep zero quantities. Reconcile keys and counts to each original source before approving the register. A duplicate listing on either side rejects the register.
3. Encode the two lists as `prior` and `observed` in canonical `listing-costs-1` JSON using `snapshot.encode`. Include `installation`, `input_sha256`, `archive_sha256`, `prior_archive_sha256`, `response_sha256`, `prior_at` and `observed_at`. Use timestamps with offsets. If a dump header only establishes a local date, use that date alone for `prior_at`. Even the latest possible end of that day must precede the observation. The observation must precede or coincide with the current capture.
4. Independently verify and pin the canonical bytes. Call `listing_cost_report(data, register=raw, expected_sha256=pin, **options)` with the same snapshot and evidence options as the opening rehearsal. The function verifies the register digest and snapshot binding. The source review establishes the origin and completeness of its observations. Keep the register and report private.

The report covers positive part lots with unknown unit costs. The remaining unknown units appear in a separate control for other item types. Known costs, including explicit zero, stay untouched. Check outcomes for missing rates, zero, disagreements, changed identity and duplicate or absent bindings. An unresolved local part or color blocks both rates. A changed quantity or an earlier empty listing remains visible even when rates agree. Agreement cannot establish the purchase, currency or continuity of the pieces on hand.

Run `python -B -m unittest discover -s scripts/migration -p test_listing_costs.py` and the ledger check below. The SQL reload exercise verifies that an earlier rate can agree with a listing while the current cost stays unknown. Applying the same register to the wrong capture must fail.

## Verify the V2 opening ledger

Run the normal foundation setup and build first. Then run the following in the same session as the examples above.

```powershell
python -B scripts/migration/verify_ledger.py
python -B scripts/migration/rehearse.py ledger "$base.source.json" "$base.opening.json"
python -B scripts/migration/rehearse.py ledger "$base.interrupted.json" "$base.review-opening.json"
```

[Schema 41](../../src/BrickVault.Api/Migrations/041_exact_item_costs.sql) preserves historical receipt allocations and adds fractional precision for new item costs under [D22](m7-workstation.md#check-exact-item-costs). Keep any original fourth decimal in migration evidence. Never substitute an older listing cost for a missing current cost without proof that the same receipt supplied the pieces. A reused key or matching catalog identity alone cannot establish that link.

Schema 40 adds eight opening tables with immutable seals and no application or worker access. A single transaction records stable keys, every projected fact, one basis per lot, location splits, build and customer claims, order amounts once per order, and one obligation per line. The product migrator installs the schema in each fresh database. A failed import leaves no partial ledger. Replaying the identical source checks the typed rows in both directions. A different input requires a new target. The command repeats the translation in a second database and verifies persisted controls before disposing of both.

The ordinary example keeps the three pieces at 1.2320 each as a possible weighted legacy cost, giving 3.6960 without assigning a currency. Both sets retain unknown costs. An unresolved placement remains unlocated. Excess placement totals quarantine the full lot. Picked amounts remain inside active claims. The interrupted example retains one previously deducted unit separately for a custody bridge. It retains the six source exceptions and references relevant issues on affected order lines. The bridge adds no inventory. Nothing creates a purchase, offer, job, publication, handoff or settlement. The verification script injects a missing seal, wrong quantities and costs, simultaneous retries and attempted changes to sealed rows.

This is a reconciliation ledger only. Applying approved openings to operational inventory and financial workflows, establishing price and cost currency, resolving packed custody and authorizing any publisher require further evidence.

### Verify stored opening costs

[Schema 42](../../src/BrickVault.Api/Migrations/042_opening_cost_declarations.sql) stores an optional declaration in the same transaction as a new opening. Use the [ledger command with reviewed terms](#apply-a-declared-opening-cost). A declaration cannot be added to an already sealed opening. For a different declaration, preserve the existing evidence and use a fresh disposable target.

- Verify the scope, exact USD rate and decision and position digests in `opening_cost_declarations`. The transaction checks the incoming declaration count and contents against the request before insertion. The seal recomputes both digests from the recorded installation, source, plan, uniquely bound lots, quantities and position splits. Missing, repeated and conflicting retries must leave the existing ledger intact.
- Read `opening_cost_layers` by run and position. Each positive opening position occurs once. A declared rate supplies a separate exact amount. A source-only position has no declared amount. The original unit cost and paid amounts remain in the historical evidence. A location gap still requires a physical check.
- Compare `opening_cost_balances` with the approved schedule, including declared and source-only units, units with no cost evidence and declared units without a resolved bin. Both views are derived from immutable evidence. Only the migrator reads these rehearsal records. Neither application role can issue stock, create a purchase or publish from this opening.
- The [database check](../../scripts/migration/verify_opening_cost.py) races two identical imports, restarts PostgreSQL, checks every position again and rejects different terms. Missing or substituted first-import declarations must roll back. Bulk truncation of the declaration or any sealed ledger table must fail. An interrupted migration must roll back without altering version 41. The recovery register includes the declaration table. A changed declaration requires preserving the ledger during backout.

The [fictional batch](../../scripts/migration/batch_opening.py) starts with 32,000 units worth USD 96.000. It checks 2,000 matching positions across a closed interval with no new receipts, transfers or returns in the snapshots. The 80 shipped units account for USD 0.240. The remaining 31,920 units carry USD 95.760, including USD 0.360 reserved for 60 orders. The 120 reserved units stay in stock. These checks use the stored opening rate and independent shipment and reservation records. They do not post costs or establish operational profit. The installed Add Part exercise uses separate purchases and must preserve their own receipt costs.

### Reconcile opening custody by bin

Run the [ledger command](#apply-a-declared-opening-cost) with the reviewed snapshot. The `position_custody` summary compares every claim and every recorded position on retry and in two independent databases. The [schema 43 views](../../src/BrickVault.Api/Migrations/043_opening_custody.sql) also cover openings without a cost declaration. Only the migration role reads them. Neither view grants permission to offer, reserve, move or ship a piece.

1. **Match the claim.** In `opening_claim_assignments`, follow the original claim, customer order and line or build hold to the recorded lot and actual placement. A missing position leaves a visible unresolved claim. A mismatch requires review of both lots. Include disputed listing bindings and bins tied to a consumed allocation or a released pick. Keep reviewed historical references and clean cancellations on their order lines without blocking current stock. Resolve the evidence before cutover. A claim count does not add to stock.
2. **Balance the bin.** In `opening_position_custody`, picked pieces are part of the customer reservation. For a clear position, recorded quantity equals build holds plus customer reservations plus unclaimed pieces. Unclaimed stock still needs the separate listing, condition and marketplace checks. If a bin is overcommitted, spare pieces in another bin cannot cover it. The entire affected lot goes to review. A disputed line or claim without a declared lot can require review across the opening.
3. **Compare totals.** The summary adds `review_units` to the three clear quantities above to recover all recorded stock. Keep gross demand in the original custody controls. `unassigned_claim_units` and `disputed_claims` describe claims outside the normal split. Do not add them to the quantity. In `declared_usd`, customer, build, unclaimed and review amounts sum to the declared value. Picked value is included in customer value. `undeclared_units` counts pieces outside this declaration regardless of prior cost evidence. Without a declaration, the USD summary is absent.
4. **Trace packed orders.** The [four-capture exercise](../../scripts/migration/verify_opening_custody.py) follows the same order, line, allocation and bin. Reserving and picking leave two pieces recorded in the bin. V1 packing reduces it to one, with the second piece in the parcel awaiting handoff. The later shipment resolves that difference without a second deduction. An unrelated build hold stays in the bin throughout.

The [independent comparison](../../scripts/migration/opening_custody.py) rejects different assignments even when totals agree. The views derive custody from sealed evidence and do not create supplier deliveries. Operational allocation, return inspection and profit reporting for opening stock still need separate verification.

### Verify fulfillment costs by order

The [ledger command](#apply-a-declared-opening-cost) reports `position_custody.fulfillment_basis`. Compare `reserved_units` against the original customer demand. The sum of declared, undeclared, review and outside-limit quantities must equal all active reservations. Picked value is already included in declared value. No current order cost comes from a previous shipment or packed deduction.

The [schema 44 calculation](../../src/BrickVault.Api/Migrations/044_fulfillment_basis.sql) distinguishes each customer allocation by run, position and claim. It sets aside the build hold, then assigns disjoint ranges of equal-cost pieces to active customer claims in ID order. Those ranges identify shares of a position, without implying physical pick order. A position with more than 2,147,483,647 units or an allocation with more than 1,000,000 pieces falls outside the supported range. The ledger returns review status 2 for unsupported quantities and unresolved custody, even when the source totals agree. A disputed claim has no usable range. An undeclared cost stays unknown even when V1 recorded a rate.

The [independent comparison](../../scripts/migration/fulfillment_basis.py) verifies each order, line, placement, quantity, range and exact amount. The [fictional check](../../scripts/migration/verify_fulfillment_basis.py) reserves five pieces across two orders, including one pick, for USD 0.005. A three-piece order splits into two parcels. Returning one piece from the first parcel leaves USD 0.002 assigned to the order. A restart must reproduce the same calculation.

The receipt-backed handoff and return trigger uses the same range selection. A receipt uses its delivery basis and precision. An opening uses the declared per-piece rate and remains separate from supplier costs. An opening calculation creates no movement, expense or revenue. The following exercise checks physical occupancy separately.

### Count reviewed opening stock in bins

Use a fresh loopback lab. Run `python -B scripts/migration/verify_opening_stock.py` after building the API release. This [fictional exercise](../../scripts/migration/verify_opening_stock.py) creates two disposable databases. It never selects an installed database. The ordinary ledger rehearsal leaves all openings outside operational stock.

1. Load the sealed ledger and cost decision. Register the confirmed V2 catalog identities and canonical bin codes. Use the private [preview](../../scripts/migration/opening_stock.py) to compare every included position to the recorded lot, item, condition, color, bin, quantity, hold, customer claim, rate and value. Compare excluded units to the rest of the opening. An incomplete match leaves the whole lot out.
2. [Schema 45](../../src/BrickVault.Api/Migrations/045_opening_stock.sql) accepts only unambiguous, placed parts with declared cost and resolved custody. The local color must resolve to a recorded color key matching the confirmed catalog color. Check the actual mapping during review. An external drawing-system code, a variant, a picked piece or an archived destination cannot establish a match. Sets, minifigures, disputes and unpriced stock stay outside this rehearsal.
3. Submit the reviewed digest for the same run. The database rechecks identities, revisions, capacity and bin restrictions before committing the entire roster. Only one roster can be admitted per lab. Repeating the same decision reads its receipt even after a later archive. A changed roster requires a fresh rehearsal. Keep the private receipt with the original snapshot.
4. Compare the bin registry, Add Part suggestions and actual save. Two opening lots occupying four spaces leave room for two pieces in a six-piece bin. The build hold and customer claim already occupy two of those four spaces. A third incoming piece must be refused. Retire the bin only after verifying the combined occupancy. In a separate race for limited space, exactly one of the opening or the new delivery can succeed.

Admission counts physical occupancy. It creates no supplier delivery, sellable quantity, offer or shipping authority. The separate pick rehearsal below requires an existing reservation and a matching simulator order. Clients requesting receipt-only bin details, stock searches and matching recounts still reject an affected scope with `opening_stock_in_scope` so a partial result cannot look complete. A receipt-specific lookup or unaffected bin remains available. Before operational acceptance, verify recounts, stock movements, all excluded sources, order assignment, handoff, returns, inspection and profit against the original cost layers.

### Inspect mixed bins

In Workbench, open **Locations** and inspect the bin. Check the receipt layers and admitted opening positions separately. In the fictional A-01 example, two opening positions hold four pieces. One is held for a build and one is reserved for a buyer. The other two have no claim. A later delivery adds two pieces with unknown cost. The bin has six pieces. Only the receipt contributes to the quantity available for new offer backing. The opening unit cost remains USD 0.001. Do not treat an unclaimed opening unit as sellable.

The bin and movement endpoints accept `opening=true` with the signed-in workspace ID. The server reads both origins in one repeatable-read transaction. Physical quantity includes only pieces in the bin. Picked or packed pieces remain in custody outside the bin. A handed parcel reduces on-hand quantity once. An emptied position retains its history. Backing, availability and transfer history describe the receipt layers only. Opening positions cannot be transferred or counted as receipts. Keep whole-bin counts and transfers closed in Workbench for a mixed bin.

After building the release, run `python -B scripts/migration/verify_opening_stock.py --workbench`. Inspect the mixed bin and a bin with only opening stock, compare the desktop and narrow layouts and reject a response missing one position. The [API check](../../scripts/migration/verify_opening_stock.py) also compares the reported balances with independent bin occupancy and the opening valuation, including after archival. The pick and handoff exercises check emptied bins, custody and shipment history.

### Search mixed inventory

In **Inventory**, search by part number, listing number or bin label. An alternate label must match in full. Catalog names for opening parts require a permitted catalog record at the admitted revision. The totals span all matching pages. The opening subtotal includes pieces on hold and reserved pieces still in the bin. Picks in totes or parcels and handed-off pieces contribute zero to that bin. Use **Opening details** to see those quantities, the declared unit cost and the position identifier. Search by the exact position identifier to inspect a fully emptied opening position.

Choose **Preview recount** to [queue selected positions or all matches](#queue-a-mixed-recount) across both sources. Receipt actions remain specific to receipt positions.

The signed-in register requests `GET /inventory/positions?opening=true` with `X-Workspace-Id`. The response retains receipt `rows` and provides `opening.rows` when the part, bin and position scope includes an admission, even if no opening row matches the text. Both arrays share one ascending position ID cursor and page limit. Each read checks the admitted roster, physical balances, reservations and exact cost in a single database snapshot. Later pages can reflect later transactions. Refresh before making a decision.

Run `python -B scripts/migration/verify_opening_stock.py` and repeat with `--workbench` after building. The [register checks](../../scripts/migration/verify_opening_register.py) compare pages of different sizes with the receipt and opening records, test alternate labels and exercise both recount scopes. The [browser checks](../../src/workbench/tests/opening-inventory.spec.ts) cover inspection, selection and rejection of missing rows or incorrect amounts. The pick and handoff exercises also verify the remaining units in search.

### Queue a mixed recount

1. In **Inventory**, check the positions to count. You can keep selecting across pages and searches. In **Preview recount**, choose **Selected positions** to keep those checks or **All matching positions** to use the current filter across every page. With no filter, the matching scope covers the entire active inventory.
2. Review the frozen list. Opening rows identify a listing, condition, color, bin and position. Receipt rows identify a purchase and delivery. The preview shows the bin balance for each position when the list was frozen. Keep physically indistinguishable pieces separate for investigation.
3. **Queue recount** creates at most one pending task per position. Check the receipt for positions that changed, were already queued or became unavailable. A pick and return can change a position even when its final quantity is the same. After a lost response, use **Retry command** to retrieve the original receipt.
4. Open **Recount queue** and choose **Record witnessed count** on the intended row. Only the first count after that task was queued finishes it. Read the original observation through **View witnessed count**, even after a later recount. An opening shortage still needs [explicit closure](#count-opening-stock). If the position emptied before anyone counted it, the receipt keeps that outcome after a return.

The Workbench preview request sends `includeOpening: true` and the signed-in workspace. Older receipt-only matching requests still stop when their scope includes admitted stock. A frozen target never changes source. [Schema 55](../../src/BrickVault.Api/Migrations/055_opening_recounts.sql) keeps each opening reference and its first resolution separate from purchase history. Previewing and confirming a batch leave stock, orders, holds and costs unchanged.

After building, run `python -B scripts/migration/verify_opening_recounts.py` and repeat with `--workbench`. The [API exercise](../../scripts/migration/verify_opening_recounts.py) checks paging, stale previews, simultaneous confirmations and counts, restart and permanent depletion. The [browser exercise](../../src/workbench/tests/opening-recounts.spec.ts) checks both scopes, wrong listing evidence, recovery after a lost reply and links from the queue to the exact count.

### Count opening stock

1. In **Inventory**, locate the listing and bin, check the condition and color and choose **Count opening stock** on that row. Include held and reserved units still in the bin. Exclude pieces already picked and any other listing or receipt. Leave an indistinguishable mixture for investigation.
2. Confirm the physical bin code or registered label. Enter the number you witnessed, including zero, and the reason. Review the difference and choose **Record observation**. If a reply is lost, use **Retry command** and **View opening count receipt** to check the original entry.
3. A lower count pauses new picks from that position. Check **Count shortage** in Inventory, the bin or the order. Already picked pieces can proceed to packing and handoff or be inspected for return. A surplus stays unassigned. Neither result changes quantities, commitments or cost.
4. Recount once you have located the pieces. When the latest observation matches the bin balance, choose **Review closure**, reconfirm the bin, give a reason and choose **Close shortage**. A change to the location or a pick or return invalidates the earlier observation for closure. The history retains both counts and the closure. Closing clears only the count restriction.

The [count journal](../../src/BrickVault.Api/Migrations/054_opening_counts.sql) binds each event to its admission, position, revisions and command receipt. A signed-in request for `GET /inventory/opening-positions/{positionId}/counts` with the original workspace ID returns up to 25 events, newest first. Use `before` for older entries or `commandId` for one saved event. A count can document an archived bin. It cannot reactivate the bin, release a hold, post a loss or assign a surplus to a receipt.

Run `python -B scripts/migration/verify_opening_counts.py` after building and repeat with `--workbench`. The [isolated exercise](../../scripts/migration/verify_opening_counts.py) covers a mixed bin, overlapping requests, custody changes, immutable history and recovery after restart. The [browser exercise](../../src/workbench/tests/opening-counts.spec.ts) covers the form, a lost reply and explicit closure on a narrow screen.

### Pick and inspect opening stock

Build the release with `python -B scripts/foundation/manage.py build`. Run the [fictional pick exercise](../../scripts/migration/verify_opening_picks.py) with `python -B scripts/migration/verify_opening_picks.py`. The optional `--workbench` flag runs the operator workflow in a separate disposable database with Playwright Firefox. The focused `fulfillment-custody` project also includes that workflow.

1. Compare the admitted roster with the paid order collected from the local simulator. [Schema 46](../../src/BrickVault.Api/Migrations/046_opening_picks.sql) checks the entire order, including each listing, part number, color, condition, unit price and quantity. The payment, lines and subtotal must agree within the simulator. The historical order currency remains unknown. A previous fulfillment attempt on this order or an untraceable attempt requires review before picking. Existing allocations supply the only reservation. The unbound simulator demand cannot create a second claim. An existing binding on the same listing blocks admission and admission blocks a later binding.
2. In **Orders → Ready to work**, open the sample order and choose **Picking, packing and recovery**. Find **Opening stock**. Check the bin, tote, part, color, condition and quantity. Pick two of the three reserved pieces. The original bin loses two occupied spaces. Both pieces remain on hand and reserved. Check their exact cost and the new balance in **Movement history**. The build hold is unchanged. For a split reservation, follow bin order and keep all pieces in one tote. A second order cannot reuse that tote, even with a different letter case, until its last piece leaves. The same rule applies to V2 receipt stock.
3. Interrupt the response after saving. Reload and choose **Check saved command**. Verify a single receipt and one movement. An identical retry after restart must return that receipt. Two different scans for the same version can move stock only once.
4. Inspect one piece and confirm its return against the original pick and tote. The original bin must still accept it. Refuse the return if the bin is full, locked to another part or archived. Pick the piece again and compare the outstanding quantity, cost and individual cost slots. Cancel the order in the simulator. Further picks must stop. Return the inspected pieces and verify the original bin balance. They remain reserved pending a separate release decision.
5. Preserve the ledger and receipts for backout even after every tote is empty. Check that there is no supplier receipt, offer, posting, dispatch or job from these movements. A fully picked bin still belongs to the opening for coverage checks.

### Pack and inspect opening parcels

Run `python -B scripts/migration/verify_opening_parcels.py` after the build. Each scenario starts with a fresh fictional opening and a paid simulator order. The [parcel migration](../../src/BrickVault.Api/Migrations/047_opening_parcels.sql) keeps the original pick, reservation and cost slots throughout. The Workbench exercise above covers both pick and pack recovery.

1. Choose **Pack units** for a pick with loose pieces. Check the order number, tote, part number, color, condition and quantity against the physical items. Create a parcel or select one from this order and confirm its label. Labels remain unique across opening and receipt parcels, including empty ones.
2. Split one pick across two parcels. Try two scans for the last loose piece. Only one can succeed. Interrupt a saved pack reply, reload and choose **Check saved command**. Compare the restored parcel with the saved receipt and verify one movement. Separately, close a missing command after inspection and check that a delayed submission is refused.
3. Choose **Inspect and unpack** for one piece. Check the original parcel and tote. Repack the piece into the second parcel. Compare the remaining quantities and exact costs by pick and parcel. A packed piece cannot return directly to a bin.
4. In a second order rehearsal, pack picks from two bins into one parcel. Retire an emptied bin. Unpacking to the tote remains possible, but the retired bin refuses the return. After cancellation, stop packing, inspect each parcel back into the same tote and check the bin separately before returning anything. Keep all pieces reserved. Check **Opening reservations** on the order after cancellation, unpacking and the inspected return. An amended line cannot inherit the original reservation by lot number alone.
5. Verify that packing creates no carrier handoff, settlement, postage or publication. A fully packed order stays in review. Keep the original snapshot, decisions and custody events together even after reversing every movement.

These exercises cover admitted parts and current simulator orders. Check handoff separately after preparing the shipping records.

### Prepare documents for opening parcels

Run `python -B scripts/migration/verify_opening_shipping.py` after building Workbench. Run `python -B scripts/migration/verify_opening_shipping_workbench.py` for the focused Firefox exercise. The `fulfillment-shipping` qualification includes it. Use only the fictional training purchase and destination in a disposable lab.

1. In **Orders → Documents and shipping**, issue a pick list and compare the remaining quantities by bin. Both the saved row and printed list identify it as a snapshot. Review the current plan before moving pieces. Pick a piece and try to reuse the earlier plan. The changed list must be rejected. The customer packing slip omits bin locations, purchase costs and private tracking information.
2. Split an order across two parcels. Check the selected parcel and confirm the destination before recording each fictional purchase. Require a tracking number for each parcel. Reject a repeated purchase reference for the same carrier or reuse against a different parcel. Interrupt a saved reply, reload and check the saved command. Confirm one record per purchase and no dispatch.
3. Download the saved packing slips and carrier labels. Empty and refill one parcel. Its version changes even when the final count is identical. Reject the old version. Reuse an existing purchase only after verifying the same parcel, service, label and current destination. Correct the address and check the historical copy warning. The original documents must still reprint byte for byte after restarting.
4. Cancel the simulator order. Refuse new documents and postage. Verify unchanged reservations, costs, settlements and stock. [Schema 48](../../src/BrickVault.Api/Migrations/048_opening_shipping.sql) preserves references to the original parcel journal for every document and postage purchase. The receipt handoff path cannot accept a migrated parcel.

A postage record alone leaves stock and reservations unchanged. This exercise buys no postage, operates no printer and sends no tracking, status or buyer notification.

### Verify handoff of opening parcels

Run `python -B scripts/migration/verify_opening_handoff.py` against the local build. The [schema 49 journal](../../src/BrickVault.Api/Migrations/049_opening_handoff.sql) links each carrier receipt to one parcel and its current postage document. The event shares an order version with picking and packing. Inspect the same workflow in the fictional Firefox exercise above.

1. In **Shipping**, choose a parcel with tracked postage. Correct the destination. **Review carrier handoff** must disappear until the postage has been checked against the new address. A document from another parcel or an earlier packing version cannot stand in for the current one.
2. Review the order, tote, parcel label, tracking and total pieces. Enter the fictional carrier receipt and confirm collection. Reject a mismatched scan, an unchecked confirmation or a partial count. Race two requests at the same version. Exactly one handoff may succeed. After a lost reply, reload, check the saved command and compare its receipt with the timeline. A previously closed command must stay closed.
3. In the three-piece example, ship two pieces at $0.001 each. Check **Opening reservations**. One order unit stays reserved. The separate build hold remains intact. In `opening_current_stock`, on-hand quantity and customer claims each fall by two. Compare the $0.002 shipped cost to the original pack slots in `opening_handoff_lines`. Bin occupancy already fell at pick time and must stay unchanged at handoff.
4. Complete the second parcel. Reopen the order after a restart. Verify both tracking numbers, original documents, carrier receipts and the combined $0.003 item cost. An identical retry must return the original receipt. Reject unpacking, repacking, a new document or a second handoff against a shipped parcel. Cancel the fully shipped order. Both the order and custody screens must request reconciliation and show zero reservations. Retain both carrier receipts.
5. Repeat with one parcel drawn from two bins. Cancel the order after that parcel ships. Refuse handoff of the second parcel, inspect the remaining piece back into its tote and return it to its bin. Keep it reserved for review. Preserve both source positions of the first shipment and the entire journal for recovery.

With publication disabled, the [schema 50 dispatch journal](../../src/BrickVault.Api/Migrations/050_opening_dispatch.sql) records pending steps. No outbound request occurs. A prior local-only receipt stays local after upgrade. If one parcel was already handed over without dispatch evidence, keep the entire order out of automatic dispatch, including later parcels.

### Confirm opening shipments in the simulator

After building Workbench, run `python -B scripts/migration/verify_opening_dispatch.py`. It constructs temporary instances and a loopback store. Do not supply a real account or an existing workspace. Check the steps under **Marketplace dispatch** in the fictional shipping screen.

1. Pack two pieces into one parcel and one into a second. Confirm tracking and postage for each. Before handoff there must be no dispatch steps. Hand over the first parcel and start the simulator publisher. Verify its tracking number by reading the store. The order must still be paid with one reserved piece and no buyer notice.
2. Confirm the other handoff. Check one tracking receipt per parcel and the combined list in handoff order. Repeat with a shared number. Both parcels keep their own receipts and the simulator receives the shared value only once.
3. Drop the shipment-status reply after the simulator accepts the request. Keep Drive Thru pending. Restart, compare the stored evidence and read the same order again before continuing. Confirm **Shipped** and verify the simulator's sent flag after a single standard Drive Thru. Refresh order discovery. The newly imported shipment must reopen the status check. Close only after reading the same store again, with no repeat writes. Also import Shipped before the first Drive Thru attempt. The order must stay in dispatch while the notice is waiting for status confirmation.
4. In a separate instance, put an unfamiliar tracking value on the store readback. Require review and zero writes. If a second parcel is still packed, leave its pieces reserved while reviewing the first tracking number. If two tracking numbers match, check the parcel labels beside them. A later Shipped observation without the local status request cannot close the order.
5. Reconcile original positions, claims, pack slots, carrier receipts, postage and current cost after publication. The two shipments cost $0.003 together. One build piece stays in its bin. There must be no second stock deduction, synthetic purchase or sale settlement.

The simulator checks the approved [parcel and tracking rules](../architecture/DECISIONS.md). Actual provider tracking format and length, purchase attribution, mixed origins, pre-existing picks, cancellation release and live transition remain open.

### Reconcile opening order financials

Build Workbench, then run `python -B scripts/migration/verify_opening_financials.py` in the isolated rehearsal. Use **Data exports** and choose **Order financials** for the same inclusive UTC dates. Compare the detail rows, known totals and missing counts independently by currency. The [order projections](../../src/BrickVault.Api/Migrations/051_opening_order_financials.sql) include earlier local-only handoffs and newly dispatched ones. Only the carrier receipt establishes the shipment date.

1. Pack two pieces from different bins in one parcel and the last piece in a second. Enter tracking and postage for each parcel. Before handoff there is no sale or postage expense in the export.
2. Hand over the first parcel. At $4 per piece with a declared cost of $0.001, expect $8 merchandise, $0.002 cost of goods and a single $4.875 postage expense. The export shows costs as negative amounts. The unshipped piece is still reserved. Order-level terms remain incomplete.
3. Hand over the last parcel. Verify $12 merchandise, $0.003 cost of goods, $9.750 postage and $2.247 known contribution. Record $1.03 marketplace fees, $0.25 payment fees and a no-refund decision. With verified zero shipping and coupon and a $12 gross amount, expect $0.967 profit before settlement rounding. Repeat with an incomplete header. The known amounts still reconcile and realized profit stays blank.
4. Restart, retry the saved commands, then cancel the order. Keep each original cost and sale on its own date. A cancellation is neither a physical return nor a refund receipt. Check that an adjacent date range with no activity has no detail rows.

Keep the opening position and its unit slots separate from supplier receipts. Merchandise without a purchase link cannot be attributed to a purchase. The order CSV does not establish a historical purchase price or a complete workspace valuation.

### Value admitted opening inventory

Open **Profitability → Inventory**. The [opening valuation](../../src/BrickVault.Api/Migrations/052_opening_financial_inventory.sql) covers every position admitted under the reviewed declaration. For each position check the bin, lot, part, color, condition and unit cost. Verify that on-hand units equal build holds plus customer reservations plus unclaimed units. Pieces picked or packed for a customer remain reserved until handoff. A fully shipped position stays visible at zero on hand. Check that both remaining and shipped quantities multiplied by the declared unit cost reconcile to the original amount. An incomplete projection blocks the report.

1. Run `python -B scripts/migration/verify_opening_financials_workbench.py` after building. In the two-parcel example, four original pieces cost $0.004. The three shipped pieces cost $0.003. The last piece stays on a build hold at $0.001.
2. Change the UTC period to exclude the handoffs. The order results follow the chosen dates. Inventory always shows current custody at the report time.
3. In the shipment period compare **Orders** against the CSV. Under **Purchases** and **Batches**, inspect **Unattributed amounts**. Follow the link to the individual opening sale and cost lines and each unallocated charge. Their known net amount is $0.967 in the settled example. No supplier purchase or batch receives that amount.
4. Run `python -B scripts/migration/verify_opening_valuation_volume.py` for the larger fictional check. Compare 2,000 positions, the 118 remaining customer reservations and $31.918 on hand. Use the last page, search for a bin, then find lot 90041. Filtering the list leaves the totals for all admitted positions unchanged.

In **Data exports**, choose **Bin positions** and compare the rows with physical occupancy in **Locations**. A bin can have both receipt and opening positions. Each occupied position has its own row and origin. Check the [position export fields](m6-pricing-and-profit.md#reconcile-a-csv) and the file’s known totals and missing counts by currency.

- Pick two pieces from a four-piece bin. The bin export now shows two pieces. All four remain on hand in Profitability. Packing keeps the count in the bin unchanged. At handoff, only the on-hand amount falls. An inspected return from the tote restores physical bin stock.
- A fully emptied position has no bin detail. It stays in the opening valuation. Unclaimed units have no implied sale authority. Reconcile per-bin customer reservations separately from build holds, and retain incomplete purchase or freight evidence as empty cells.
- Run `python -B scripts/migration/verify_opening_stock.py` and `python -B scripts/migration/verify_opening_picks.py` for the mixed-bin and custody checks. A missing valuation row or a mismatch as small as $0.001 must block both the report and the position file. The independent check also rejects a balanced report that puts already shipped units back in a tote.

V2 receipt costs and backed asking values remain separate. Unadmitted lots, unknown costs, historic sales and unverified asking prices still require source reconciliation. The opening report makes no claim about sellable quantity, physical verification or the live store.

### Check larger fictional openings

The [volume exercise](../../scripts/migration/verify_volume.py) runs inside `verify_ledger.py`. It creates 2,000 fictional part lots spread across 200 bins, one historical update per lot and a starting balance of 32,000 pieces. Every fifth lot has unknown cost. The other lots have a recorded unit cost of 0.0010 with no confirmed cost currency.

1. Compare the opening with a later capture containing 100 two-piece orders. Forty shipments account for 80 units already deducted at packing. The other 60 orders reserve 120 pieces that remain on hand. Both the lot and placement totals must be 31,920. Of these, 6,384 pieces have unknown cost.
2. Seal the earlier opening. Reject an attempt to replace it with the later observation. Translate the later capture twice and require identical plans. Apply each to an independent database, retry each import and compare the stored rows to the [independent SQL expectations](../../scripts/migration/volume_controls.py). Check each source key, lot, placement, listing, purchase amount, order line, allocation and claim. A missing purchase price stays null.
3. In a separate example, take one piece from lot 1401 and add one to lot 1601 in the same bin. Update both placement records as well. The quantity, cost and bin totals still balance. Require a shortage and an excess on distinct lot and placement keys. The opening faithfully preserves the disputed records. The independent database check must reject them against the expected per-lot counts.

Use the recorded timings to compare the same fictional workload. Translation and comparison exclude database setup. The database timings include application, replay and checks. The exercise measures offline ledger work only. It cannot establish the duration of a production freeze or qualify a live cutover.

### Review sales received during the freeze

After building the release, run `python -B scripts/migration/verify_opening_freeze.py` in the disposable environment. Add `--workbench` for the desktop and narrow-screen order and shipping checks. The [rehearsal](../../scripts/migration/verify_opening_freeze.py) uses fictional orders and loopback simulators with publishing disabled.

1. Admit five pieces at $0.001 each. Three are reserved for one buyer, one is held for a build and one is unclaimed. Stop the service. Increase the order from three to four pieces, file a second sale for one and reduce the observed listing from three to one.
2. Restart, read both filed and unfiled orders, collect their contents and observe the listing again. Repeat after another restart. Replay the saved collection receipts before the second fresh read. Both orders must need review. The first keeps its three reservations. The second has no claim on the opening stock.
3. Open **Shipping** on each order. Check that the new sale explains the missing reservation and the revised order permits only saved copies. Neither page supplies a destination or a new pick list. Requests for new documents and postage must fail. Check the bin CSV and Profitability still account for five pieces and $0.005. Keep the build hold intact.
4. Preserve the changed ledger. Leave publication disabled. Reconcile both buyers against actual quantities and review the shortage with the operator before releasing any hold. The observation alone cannot assign a piece or authorize shipment.
5. As a separate control, issue a pick list for an ordinary receipt in the same workspace. Add an opening lot on the next revision. The old receipt and exact printed copy must remain available. New shipping work must be blocked even when the opening lot is the second line.
6. Prepare a mixed order before admitting the opening lot. Pack the receipt item and record tracked postage. Admit the opening lot, then attempt to hand the parcel to a carrier. The command must fail without reducing stock or queuing dispatch. Verify replay of the earlier receipts, then cancel and inspect the return to its original bin.

#### Compare buyers and bins

Open **Orders** and select either affected order. In **Opening stock demand**, follow the other order’s link. Both views should show the same listing, including after a restart.

| Order | Requested | Protected | Additional pieces needed |
| --- | ---: | ---: | ---: |
| 501 | 4 | 3 | 1 |
| 502 | 1 | 0 | 1 |

A-01 has four pieces. Three are reserved and one belongs to a build. A-02 has one unclaimed piece. Even if it is used, the listing is one piece short. The observed marketplace quantity never supplies stock. No buyer receives the piece by being collected first.

Before the amendment, the one extra request would fit. After the amendment, flag a shortage in A-02. Its recorded piece must remain visible and excluded from eligible supply until an exact recount and explicit closure. Recheck that both orders agree. A missing or conflicting observation, changed item or mixed receipt order requires review. An unknown shortfall must never appear as zero.

[Schema 56](../../src/BrickVault.Api/Migrations/056_opening_demand_proof.sql) checks the original order, listing, price and quantity behind each protected claim. A recorded fulfillment attempt, even a completed one, requires reconciliation. A new order read and listing which agree on a different price cannot override the original. Buyers awaiting their first order read stay visible without a link to an unavailable page.

The hosted [migration workflow](../../.github/workflows/m8-migration.yml) runs the ledger and fulfillment checks on separate disposable runners. Both must pass for the offline check to succeed.

This checks detection, shared demand, preservation and the shipping restriction. Choosing between competing buyers, resolving the shortage and proving exclusive control of the live store remain separate steps.

### Reserve unclaimed opening stock

Run `python -B scripts/migration/verify_opening_reservations.py` in the disposable lab. Add `--workbench` for the browser exercise. [Schema 57](../../src/BrickVault.Api/Migrations/057_opening_reservations.sql) requires fresh evidence after both stock admission and the upgrade. Each of two consecutive matching passes must cover filed and unfiled orders, read the orders individually and finish both inventory scopes. The latest inventory sweep must have started within five minutes. A new order hint, changed review or expired evidence invalidates confirmation.

In **Orders**, open order 502 for listing 999. Check the other buyer and both bins. Order 501 already has three pieces in A-01. One piece is held for a build. Only A-02 has a free piece. Choose **Review reservation from A-02**, check the quantity and select **Reserve 1 for order 502**. Verify the receipt and timeline after refreshing. The five physical pieces still cost $0.005 in total. The new claim changes only the split between reserved and unclaimed units. The original buyer and build keep their pieces.

The action requires a new paid order with one unchanged line, one buyer with additional demand, and one eligible position covering the whole request. A partial fill or competing buyer leaves the review open. The exercise checks a lost response, retry after restart, concurrent order hints, a changed count and independent quantity and cost controls. Later changes to the line or cancellation preserve the reservation for review. Picking, packing, shipping and automatic release remain blocked for this claim.

Use the [timed rehearsal](#time-the-installed-switch) to measure the switch on its own. Simulate a new filed sale while the installation is stopped. Collect 60 existing orders and the new one, restart, then detect a manual change to another listing. Only the next matching pair of passes may offer the new reservation. Check that the three new units raise buyer reservations from 120 to 123 while all 2,000 bin positions still reconcile to 31,920 pieces and $31.920. The remote quantity edit must never change a bin count. Measure the full simulated switch from before import through the final receipt replay, export and database checks. These local timings do not establish a production recovery window.

### Time the installed switch

Build the foundation first. From the V2 root, run the isolated [reservation rehearsal](../../scripts/migration/verify_opening_reservation_volume.py) with assertions enabled.

```powershell
python -B scripts/migration/verify_opening_reservation_volume.py --switch-only
```

Keep the final JSON line with the release, tree and installed binary fingerprint. The [timing check](../../scripts/migration/rehearsal_timing.py) uses a continuous monotonic clock from before the fictional import. It covers opening admission, the outage and sale, three collection passes with a manual edit, reservation and replay across restarts. Finish only after rechecking orders, the bin export, valuation, the original receipt, a single reservation and zero dispatch or marketplace writes. The phases must cover the entire measured interval. Compare nanoseconds against the inclusive 15-minute limit.

The isolated installation is provisioned before the timer starts. The run excludes acquiring a real source snapshot, stopping real writers, external service latency, human review and transferring publication authority. A successful local result covers only the measured rehearsal. The switch-only command skips encrypted backup and restore. Keep the full recovery exercise for milestone checkpoints.

### Restore a larger opening

The [61-order exercise](../../scripts/migration/verify_opening_reservation_volume.py) continues with a [timed recovery](../../scripts/migration/volume_restore.py). Use the installed foundation with assertions enabled. Running without flags checks the lab without saving a record. Keep the two clusters local and disconnected from real stores. All records, accounts and recovery keys belong to the disposable lab.

1. After checking the new reservation and replaying the receipt on the source, stop the instance. Measure shutdown, the frozen ledger checks and encrypted capture separately from recovery.
2. Initialize an independent PostgreSQL cluster and restore the verified archive. Activate the restored database in that lab only. Require a distinct cluster and instance, the same workspace and matching business records. Keep publication in `restore-review` with no endpoint. The original remains stopped.
3. Verify all 2,000 positions, 60 original claims, the additional reservation and the 61 orders. Check the bin export and valuation again. The units and exact cost remain 31,920 and USD 31.920, with 123 pieces reserved. Retry the new command with its original ID. Check the exact receipt, a single protection event and unchanged inventory observations.
4. Stop the restored services and compare the business records again. Expect no dispatch, shipment or marketplace write. Record elapsed time from target initialization through the final ledger comparison. Temporary file cleanup is outside the interval.

The admitted opening and the new reservation require preservation even if every comparison matches. This measures an isolated V2 recovery on fictional stock. Verify the V1 application recovery and exclusion of actual writers independently. Use the [D24 measurement rules](m8-operator-rehearsal.md#measure-the-switch-and-recovery) for the full operational rehearsal.

At a milestone, retain the switch and recovery from **one** attempt. Verify a clean checkout, build the candidate, and record the installed `BrickVault.Api.dll` SHA-256 independently. Supply the original release and Git tree. Never give the lab a production path or connection.

```powershell
$release = git rev-parse HEAD
$tree = git rev-parse 'HEAD^{tree}'
python -B scripts/migration/verify_opening_reservation_volume.py --record $release $tree
```

Check the exit code before keeping the final JSON line without its line ending. Save it privately with a separate fingerprint. The record covers the installed DLL before and after the switch, the restored replay and both D24 results. Use the [milestone review](m8-operator-rehearsal.md#review-a-milestone-rehearsal) to reopen it. A changed build, failed replay or missing result leaves that attempt incomplete. Preserve its log and start a new attempt.

The older recovery-only procedure below remains available for a standalone exercise. Do not run it a second time for the same checkpoint. It cannot recover the switch measurement from a different attempt. Set `receipt_path` to a new file in the restricted evidence directory. Keep the printed fingerprint independently.

```python
from hashlib import sha256
from pathlib import Path
from subprocess import check_output
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, "scripts/migration")
import verify_opening_reservation_volume as exercise
from snapshot import encode

release, tree = check_output(["git", "rev-parse", "HEAD", "HEAD^{tree}"], text=True).splitlines()
with TemporaryDirectory(prefix="bv-m8-rehearsal-") as root:
    port = exercise.local_port(exercise.probe_listener)
    with exercise.isolated_instance(Path(root), "volume", port) as instance:
        receipt = exercise.verify(instance)
data = (encode(dict(receipt, release=release, tree=tree)) + "\n").encode()
with Path(receipt_path).open("xb") as saved:
    saved.write(data)
print(sha256(data).hexdigest())
```

To assess a retained receipt, supply its original `receipt_path` and the independently stored `retained_sha256`. This check reads local evidence without starting a service or creating a backup.

```python
from pathlib import Path
import sys

sys.path.insert(0, "scripts/migration")
from rehearsal_timing import assess_recovery

result = assess_recovery(Path(receipt_path).read_bytes(), expected_sha256=retained_sha256)
print(result)
```

For this exercise, the recovery clock starts before source shutdown and capture. It ends after restoring a separate cluster, replaying the receipt and verifying the frozen business records again. Both intervals belong to the same run. The older receipt truncates each interval to whole microseconds. Account for up to 999 additional nanoseconds per interval when comparing with four hours. A result that spans the threshold cannot establish a pass. Retain each run separately and leave production cutover on hold.

### Check opening orders at volume

After building the release, run `python -B scripts/migration/verify_opening_queue_volume.py` for the [larger order check](../../scripts/migration/verify_opening_queue_volume.py). Use the same 2,000 admitted positions and 60 paid orders as the valuation exercise. Ship the first parcel with tracking and keep the simulator publisher disabled. Check 118 customer reservations still on hand, one order awaiting dispatch and 59 still requiring picks.

[Schema 53](../../src/BrickVault.Api/Migrations/053_opening_queue_scope.sql) expands the reviewed positions once per reference to the roster. It matches the existing claims to their positions before reading order history. Every new request still checks the latest payment, listing, observations and custody. A missing order or changed evidence must continue to block the pick.

Compare both views against the original schema 46 queries in one read-only snapshot. Check both directions, including duplicate rows. Compare queue, custody and shipping reads on the installed API. Record elapsed times as measurements of the fictional workload. Repeat the mismatch, cancellation and prior-attempt checks in the [pick exercise](#pick-and-inspect-opening-stock).

For the [full handoff exercise](../../scripts/migration/verify_opening_shipment_batch.py), run `python -B scripts/migration/verify_opening_shipment_batch.py`. Check the results after 10, 30 and 60 carrier handoffs. Restart after 30, then replay the last handoff and verify that the receipt is unchanged. Each check matches every lot and remaining reservation against the bin CSV and compares order results with the financial CSV. The 40 previous deductions stay in history. After the last two-piece shipment, expect 31,800 pieces worth $31.800 at the declared rate, no remaining customer reservations and $0.120 in newly shipped item cost. The 180 dispatch steps stay pending. The publisher must remain disabled.

### Resume a batch of paid orders

After building the foundation, run the [batch exercise](../../scripts/migration/verify_batch.py) with assertions enabled.

```powershell
python -B scripts/migration/verify_batch.py
```

This command takes no arguments. It installs a fresh local V2 instance and starts two loopback simulators. The two [opening ledgers](../../scripts/migration/batch_opening.py) use separate disposable databases. The application uses a third database.

1. Seal the earlier 2,000-lot example and verify the stored rows. Select lots 41 through 100 in advance. Check their item numbers, quantities and bins against the training list and compare all 60 offers against a fresh observation. Use signed-in Add Part to receive the 960 pieces from a fictional bulk purchase. Replay every save, then bind each offer to the exact simulated listing. The fictional seller supplies USD selling terms. Leave all purchase costs unknown because a legacy rate alone cannot establish a receipt cost.
2. Stop V2. Record 60 paid two-piece orders in the simulator. Split them evenly between filed and unfiled orders. Use the simulated sale time after binding so the installed application can establish which offer owned each sale. Discover all orders across pages of 17 and collect the first 30 through the installed worker.
3. Restart V2 and read both lists again. Retry the last completed request with its original ID. Require the same receipt without another provider request or any stock change. Read the 30 outstanding orders and confirm a fresh scan has no outstanding work.
4. Compare the signed-in demand and listing results with every active claim from the independently sealed later snapshot. Require the correct order, part, listing, bin and reservation for each position. Account for 960 pieces still present, 120 reserved and 840 offered. No fulfillment movements or publication requests are allowed.

The measured interval starts before V2 restarts after the simulated sales and ends after checking the operational balances. It includes the second restart. The independent later import is outside that interval. Only the 60 open orders enter the operational exercise. The other 40 orders remain shipment history in the later ledger. This does not establish production downtime, historical ownership at the real order dates or permission to promote a source snapshot.

## Follow two snapshots into V2

The [integrated qualification](m8-operator-rehearsal.md#reconcile-a-verified-pair) also compares each capture with two fresh V2 databases and an exact retry. It checks the source, plan, order obligations, per-position custody, request classifications, exception counts and the later cost declaration. The fictional exercise records one witnessed zero, keeps the other positions unverified and rejects a different packet fingerprint or changed evidence file.

The ledger check above also runs the [paired rehearsal](../../scripts/migration/verify_pair.py). Two fictional PostgreSQL databases share a schema and an installation. Capture both through isolated read-only sessions with independent manifests, matching workstation evidence and the same two pending commands. Reject swapped workstation evidence. Compare the inputs, then open each in a separate V2 database. Check the sealed rows after commit and retry both imports. Attempting to replace the first ledger with the second must fail and leave the first intact.

| Evidence | Earlier snapshot | Later snapshot |
| --- | --- | --- |
| Projected sources | 43 | 44 after the inventory receipt appears |
| Inventory request | No matching server receipt | Candidate receipt on the original request ID |
| Workbench request | Candidate receipt | Same receipt and command |
| Incomplete minifigure | Missing intake receipt and held for repair | Intake receipt present and still held for repair |
| Order line 62 | One unit already deducted at packing | Same unit in shipment history |
| Tracking | In progress with no result | Still unresolved on the shipped order |

Both ledgers must keep the two requests blocked, flag tracking on the affected line, and retain one customer reservation and one build hold. Compare each placement, bin, lot, line and claim with its original key. Both hold 41 and allocation 71 belong to placement 31. Moving either one to placement 32 must fail even if the totals stay the same. Check each position's cost and paid amount, five recorded pieces, 3.6960 in legacy cost with no assumed currency and two pieces of unknown cost. The shipment must produce zero new deductions. Verify zero operational postings. These small databases come from a common fictional template. Their generated fingerprints do not establish archive provenance, production scale, physical custody or provider outcomes.

## Keep the source stopped during recovery

The [recovery guard](../../scripts/migration/recovery_exclusion.py) applies to order catch-up, the translated opening and the larger V2 restore. It checks the selected local instance and database, takes the lifecycle lock before shutdown and verifies the running service. It holds the supervisor lock once shutdown finishes. The app cannot restart through the management commands while the recovery target is being restored or checked. The same lock covers manual marketplace actions, including simulated order notifications.

Only the guard starts the original database for the source checks. An unexpected running database, a changed selection or a busy lock stops the exercise. Investigate the conflicting operation before trying again. Leave its locks and database files alone.

Run `python -B -m unittest discover -s scripts/migration -p test_recovery_exclusion.py` to check competing processes and cleanup after an error. Run the three installed exercises when changing how the guard works. The final source check must still agree after reading the target. These locks cover the local V2 rehearsal. A live handover requires separate proof for V1, scheduled jobs, other clients and the marketplace.

## Rehearse order catch-up and shipment recovery

After building the foundation, run the [installed rehearsal](../../scripts/migration/verify_catchup.py) with Python assertions enabled.

```powershell
python -B scripts/migration/verify_catchup.py
```

The command creates its own temporary PostgreSQL cluster, API, worker, HTTPS gateway and loopback simulators. It accepts no source archive, existing instance or provider address. The [opening check](../../scripts/migration/set_opening.py) seals the same fictional source rows used to create the rollback archive and verifies the archive digest. It compares the original keys, quantities, bins, box and manual flags with the four expected lots. Check all four listings against a fresh simulator observation before the first receiving command. Receive 14 used sets through the signed-in API using the verified lot details and separate fictional supplier costs. Bind each box and manual combination separately. After shipment, verify the original ledger still records 14 pieces with unknown cost in its separate database.

| Interruption | Evidence required |
| --- | --- |
| A buyer orders one box-only set while V2 is stopped. The unfiled list fails on restart. | Preserve the last complete scan and show a one-unit mismatch. After a fresh discovery, the installed automatic collector reserves one of four in the correct bin. |
| The order moves to filed during a second outage. Someone edits its listing description, raises one other listing by one and lowers a third by one. | A failed filed read leaves an older unfiled sighting visible. Reusing the request returns the original receipt without another read. On two fresh passes, require both quantity mismatches and the separate description mismatch even though the available total remains 13. Keep the original reservation, physical stock and offer backing unchanged. |
| The simulator restores the quantities first, then the description. One scope is missing from the next inventory index. | Confirm that the description alone still fails after the quantity corrections. A partial index must leave all six totals unknown and preserve the last complete result, including its edited listings. Require two new matching passes after coverage returns. Verify zero publication attempts throughout catch-up. |
| The buyer increases the order to two. The header changes before the items. | Keep the prior reservation and block picking during review. Accept the coherent amendment once, then reject the older pair. Verify two reserved, two left for sale and four on hand. |
| The workstation loses its copy of the handoff receipt. | Keep all four on hand through packing. After restart, recover the committed receipt by command ID. Check one parcel, one USD 0.002 cost posting and USD 0.002 remaining. The same command returns its receipt and a second handoff is refused. |
| The simulator applies the shipped update and drops the reply. | A competing V2 worker must yield while the tracking write is in flight. Disable the publisher, restart and inspect the unresolved status and unsent drive-through. Read back the shipment before completing the notice. Import the shipped revision and recheck its status before closing the order. Verify exactly one tracking update, one status update and one drive-through, with no additional stock or cost movement. |

Both the first sale and the amendment require two distinct matching passes. Each checks the latest filed and unfiled receipts, sighting times, order contents, lot bindings, available and stockroom observations, [six-scope reconciliation](../../scripts/migration/verify_market.py) and persisted stock and demand. Verify the simulator received each expected read. The historical sighting list can retain older rows after a failed read. A previous complete result alone cannot qualify a new pass. Compare the stock backing every offer after picking, packing, handoff and dispatch to the same rows recorded immediately after the amended reservation.

The paired snapshot tests also combine a packed shipment, offsetting edits to two other lots and a transfer between bins. Check one packing deduction even though a transfer replenished the source bin. Keep both lot differences and all four placement differences pending in the [review register](m8-operator-rehearsal.md#review-individual-discrepancies). The placement records describe the same stock as the lot records. Never add the two sets of quantities together.

Catch-up and [local handoff recovery](../../scripts/migration/verify_handoff.py) allow only simulator GET requests. The separate [shipment exercise](../../scripts/migration/verify_dispatch.py) commissions the temporary simulator after checking the same filed order on that connection. A shared database lease coordinates the two V2 workers. Cross-system V1 fencing, network isolation in production and transfer of authority remain unverified.

Timings include the injected failures and verification work in this small fixture. Record them separately from representative-volume downtime, recovery objectives and restore tests. A restart reuses the current database. An older copy would omit the new reservation, shipment and external effects.

## Rehearse both rollback branches

The same command runs [two return exercises](../../scripts/migration/verify_backout.py). Before the outage, [capture the fictional set records](../../scripts/migration/fixture_archive.py) with the pinned PostgreSQL tools. Keep the custom-format archive, its SHA-256 digest, the expected rows and schema fingerprints in memory for this run. Each branch stops the application, inspects the frozen V2 database, reads the simulator and restores that same archive into a separate fresh PostgreSQL cluster. Neither branch releases a publisher.

Reject an altered archive, a changed starting balance, the source cluster or an occupied target. Restore in one transaction. Compare the complete schema definition, including functions, constraints and triggers, before running the restored comparison function. Verify every row, the original snapshot and the absence of any prior recovery receipt. Keep the archive digest with the new receipt. Report restore and verification time separately within each branch. The command accepts no existing dump or database address.

| What happened after the baseline | Required result after recovery and replay |
| --- | --- |
| A buyer ordered one set while V2 was offline. The V2 ledger remained unchanged. | Catch up the missing order in the target. Keep 14 on hand, one reserved and 13 sellable. |
| V2 reserved two sets after an amendment, shipped the parcel and lost the status reply. A new buyer ordered another set after V2 stopped. | Preserve V2 as soon as the first reservation exists. Keep the uncertain send blocked until confirmed. Reject stale filed status. Preserve the original two-unit shipment and reserve the new buyer's unit in the same bin. Keep 12 on hand, one reserved and 11 sellable. |

The [boundary check](../../scripts/migration/effect_boundary.py) compares schema 78 recovery tables in read-only transactions. Preserve the [finished draft journal](m8-5-build-projects.md#create-a-finished-item-draft), including closed drafts and explicit reductions linked to a witnessed loss. On a disposable schema 76 upgrade, verify that older dispositions acquire no offer ID or version. Confirm the draft history starts empty. Create one draft and verify the untouched earlier copy still shows the original movements.

Schema 76 binds each [opening input for resale](m8-5-build-projects.md#finish-a-build-with-opening-stock) to the confirmed output bin. Preserve that original bin through transfers, loss and recovery. Verify two schema 75 upgrades on disposable copies. With a completed personal build, compare its posting and receipt before and after upgrade and confirm its output bin remains null. Compare the earlier row shape only during the upgrade. Normal schema 76 signatures include the new field. With an active checkout, confirm the upgrade creates no finished stock, then complete one resale item and verify the untouched older copy still shows the checkout. Schema 75 records [opening materials used in personal builds](m8-5-build-projects.md#use-opening-pieces-in-a-personal-build) against their original positions. Schema 74 extends the opening reservation journal with [project checkout and inspected return](m8-5-build-projects.md#check-out-and-return-opening-pieces). Schema 73 adds [part-out recommendations](m8-5-placement.md#find-a-bin-for-each-part-out-output) without adding stored business events. Choosing a suggested bin leaves the ledger unchanged until the operator posts the part-out. Preserve each [opening project reservation and release](m8-5-build-projects.md#reserve-off-sale-opening-pieces), including a fully released hold. An upgrade from schema 71 infers no reservations. Preserve each [link or correction to an existing opening build hold](m8-5-build-projects.md#link-an-existing-opening-hold), even when stock totals are unchanged. An upgrade creates no associations from names or matching parts. Preserve each finished loss, its original observation, any recovery and the inspection that released quarantine. An upgrade from schema 69 keeps every open count and creates no disposition. Keep each finished output with its catalog snapshot, original bin, inspected set contents and every subsequent transfer in stock revision order. Preserve finished inspections, their observed quantities and set details, the original discrepancies and closure links. Historical transfers before schema 69 have inspection version zero. A schema upgrade cannot infer an inspection or clear an unresolved review. Keep permanent build postings with their completion revisions, checked-out receipts, releases and consumed cost slots. Preserve each checkout and inspected return with its receipt, release, transfer and any replacement hold. Preserve each exception with the linked quarantine or witnessed loss. Preserve hold links and releases with the original project revisions. For a customer-demand release, preserve the reviewed project revision when recorded. Earlier releases retain an unknown review revision even when their hold is linked to a project. A name match alone cannot link a historical hold. Every build project revision, including an archived plan, counts as a business record alongside storage policies, measurements, bin rules and prior catalog identities. Retain earlier evidence with its matching schema and release. Both captures must have zero opening stock admissions, reservations, recount targets and resolutions, count events, movement events and handoffs. An unchanged admission or a fully reversed pick or pack still requires preservation. Only sessions and worker health are transient. An unexpected table, incomplete evidence, a different database lineage, changed rows, possible sends or outstanding work rules out the clean path. Even a new recorded read conservatively selects preservation. Matching samples cannot exclude intervening activity or physical work outside the ledger.

The shipment case covers only the recorded scans, order revisions, demand and fulfillment of this one parcel. Stop if another business stream changes, a required count differs or a send is unresolved. Check each custody command against its receipt and recheck the frozen database against the evidence collected before stopping. Keep the full V2 ledger intact even after a successful comparison.

The [fictional target](../../scripts/migration/backout_target.py) keeps the set, bin, placement, order and allocation records. The larger parts exercise also retains its parts, colors and queue history. It preserves the original rows and a separate receipt with the observed orders, listing state and available V2 evidence. The [projection](../../scripts/migration/backout_projection.py) uses UTC wall time only for this fixture. It records a legacy packing deduction only after verifying handoff. Keep the exact USD 0.002 cost posting, USD 0.002 remaining and USD 4.875 postage separate from the buyer's zero shipping charge and the unknown legacy unit basis. A conflicting replay must fail without altering the receipt or rows.

Re-import the stored rows through the opening and movement checks. Compare every allocation and placement, box and manual combination, price and available quantity. Match the original cost fields, packing and handoff times independently of the mapping. Read both order lists, coherent order details and items, the six-scope inventory index, available lots and stockroom again. Require identical observations, an unchanged frozen ledger and no additional simulator writes. Time this alternate branch separately from the original outage. This exercise uses a small synthetic projection. A restored V1 application, full historical coverage, physical verification, representative volume and a real writer transition remain open.

### Return a translated opening at volume

Run `python -B scripts/migration/verify_opening_return.py` after installing the foundation tools and building the API. Run this focused rehearsal when the opening translation or return path changes and at the migration checkpoint. It accepts no database address, archive, seller account or live order. The [runner](../../scripts/migration/verify_opening_return.py) creates one fictional PostgreSQL archive, an isolated installed V2 instance and a fresh disposable target per branch.

Both scenarios start from 2,000 positions with 31,920 pieces. Forty old orders have consumed 80 pieces already. Sixty paid orders hold 120 more. During each simulated interruption, a new filed order reserves three pieces. The [seller read](../../scripts/migration/opening_return_market.py) checks both order lists, each header and line, the full simulator inventory index, available listings, stockroom and pending writes. The seller fixture covers the sixty active order listings. Compare the full opening separately.

| When the application stops | What to check |
| --- | --- |
| Before stock admission | Require an unchanged, clear ledger. Reconstruct the missed order in the restored copy using its one unambiguous bin. |
| After admission and reservation | Keep V2 and the command receipt. Compare each V2 position with the translated source and restored allocation, including the three new units in B-0041. Require USD 31.920 of remaining declared cost. Keep the one-unit seller edit on listing 90042 visible for review. It cannot reduce physical stock. |

The [return projection](../../scripts/migration/opening_return.py) adds only an order, a line and a bin allocation. The resulting 101 orders must leave 31,920 pieces on hand, 123 reserved and 31,797 unclaimed. Verify that applying the same receipt twice has one effect, a conflicting receipt fails, and the original catalog, queue history and receipt costs remain unchanged. Re-import the stored image and check the source rows, opening balances, orders and allocations. Read the seller and the stopped ledger again. Any difference stops the exercise.

Retain the last JSON line with the reviewed release and tree. The two branch durations cover the stopped ledger check through restore, replay and reconciliation. The installed switch duration comes from the separate volume exercise. These measurements exclude service commissioning and operator actions. Both branches keep publication and cutover disabled. The disposable target models selected V1 relations. Qualification against an actual isolated V1 restore, operational timings and cross-system writer exclusion remain open.

### Compare the two stored rollback outcomes

Run `python -B scripts/migration/verify_catchup.py` against the installed fictional lab. Its existing summary now requires both [stored outcomes](../../scripts/migration/backout_readback.py) to pass. The last read of each disposable database must match the rows and receipt verified during replay. Compare each order line with the exact inventory lot, bin allocation, quantities and terms. Check the original time window and the frozen ledger again. A repeated shipment send, an unresolved status or a mismatched handoff blocks the result.

For a separate offline comparison, call `summary, cases = verify_catchup.verify_readback()` from Python with `scripts/migration` on the import path. Use `snapshot.decode(cases[name])` to read the canonical UTF-8 bytes for each case after both local simulators have closed. Check the stored row digest against `summary[name]["projection_sha256"]`. The pair must share one baseline and one source archive.

| Case | Independent comparison |
| --- | --- |
| `catch_up` | Confirm one paid order, one reserved set, no tracking, no pick and an empty action list. |
| `preserve` | Confirm a shipped pair and a separate paid order for one set. Match the recorded pick time, parcel tracking, shipped status and Drive Thru. The status reply was lost. A later read confirmed shipment before the final action. |

Both cases keep publication disabled. The comparison contains the fictional rows and confirmed facts only. It supplies no provider requests or credentials. Keep original V2 custody, dispatch, postage and cost records separately. Reconcile the receiving application's own order, tracking, stock and queue reads before and after restart. Reject a conflicting retry and prove a matching retry leaves every business record unchanged. Qualifying a real recovery target, its clock conventions and its writer controls remains a separate exercise.

### Check custody and cost before a recovery deduction

The [shipment check](../../scripts/migration/backout_shipment.py) requires one shipped balance for this single-parcel example. Match the order, inventory number, set contents, bin, position, purchase and delivery. Follow the same pick through its tote, parcel, postage and handoff. Reject a missing balance, a second balance, a return or recovery state, a changed quantity or a charge against a different shipment. Check these links before reconstructing the deduction and again from the stored receipt after each application.

Use the receipt precision protocol for four units at USD 0.001 each. The API reports 0.4 minor units for the entire delivery. At handoff, 0.2 minor units follow the shipped pair and 0.2 stay with the two remaining units. Read the monetary numbers as decimals and store exact strings in the evidence. Compare both sides independently and require their sum to equal the original cost. Replaying a receipt with the remaining amount rounded down to zero must fail. Leave the historical lot cost unknown.

Compare timestamps by instant using their offsets. Both branches require the original order between the baseline and the frozen database capture. In the shipment branch the pick, pack and handoff must be in order by the freeze. The later buyer must appear after the freeze and by the recorded recovery time. Reuse this cutoff on replay. Reject a missing offset and a future order even if the order list arrives in a different sequence.

Run `python -B -m unittest discover -s scripts/migration -p "test_backout*.py"` for the conflicting evidence and time windows. Run `python -B scripts/migration/verify_catchup.py` for the installed sequence including both restore targets.

## Test exclusive publishing in the simulator

After building the foundation, run the [issuer handover](../../scripts/migration/verify_fence.py) with assertions enabled.

```powershell
python -B scripts/migration/verify_fence.py
```

The inventory handover uses a fictional store that accepts requests only through six loopback listeners. A separate PostgreSQL [journal](../../scripts/migration/issuer.py) records the store, issuer, generation and digest of each permitted request. Each listener holds one permission for one exact write. The coordinator freezes each permission before the next grant. Reads remain available for reconciliation.

| Test | Required evidence |
| --- | --- |
| Two connections race for a grant, then race to use it. | Exactly one succeeds each time. Leave a committed send without an outcome and confirm a new connection still refuses a grant. |
| The installed V2 worker starts on a revoked listener while a legacy client holds the grant. | V2 records a refusal. The store receives no write. Reject a different store or a changed request. |
| Delay the legacy quantity change and freeze its listener. | Block V2 while the change is in flight and after the reply until two complete reads agree. An unused old listener stays frozen even when the same issuer returns. |
| Create a listing through V2, then drop the reply to a second V2 quantity change. | Keep the send unresolved across a V2 restart even when the marketplace reports zero pending writes. Inspect and close the V2 review without claiming who changed the listing. Require fresh order, inventory and request-count comparisons before the journal can release the next grant. |
| Return to the legacy client. | Reject every old listener. Confirm one final change and refuse a duplicate. Verify exactly four writes at the store, with all six permissions frozen at the end. |

### Check shipment writes during handover

The same command also exercises a second fictional store with its own disposable journal. Inventory and order changes to that store share a single sequence of permissions. Each order request must match the authorized method, order path, body and exact order version. A Drive Thru request has no body.

1. Hold a tracking request in flight and freeze its permission. Verify that a competing inventory write cannot obtain permission, including through a fresh connection to the journal.
2. Check the tracking number and shipped status against the intended order before sending a buyer notice. Verify that the simulator recorded one notice. An empty response or a successful status code alone cannot establish a changed order.
3. Drop a shipment reply. Check the unresolved send after reopening the journal. Block another grant to either issuer, even when the simulator has no pending HTTP work. Do not resend the shipment or notify the buyer from an unresolved state.

This exercise checks the shared journal with simulated order requests. The [installed shipment exercise](#rehearse-order-catch-up-and-shipment-recovery) separately checks the application dispatch records, status readback and buyer notice.

The legacy client sends fictional HTTP requests. It does not run the V1 application or its scheduled publishers. A listener represents an issuer in this test. A port does not authenticate a real process. The exercise cannot prove network isolation, credential control, an exhaustive inventory of actual writers or a production handover. Keep those checks open and leave V1 as the sole live publisher.

### Retain recovery measurements

After building the foundation, run the following from the V2 root with assertions enabled. Replace the commit only when the installed build corresponds to another verified release.

```powershell
$release = git rev-parse HEAD
python -B -c "import sys; sys.path.insert(0,'scripts/migration'); from recovery_rehearsal import rehearse_recovery; from snapshot import encode; print(encode(rehearse_recovery(release=sys.argv[1])))" $release
```

The final line contains the [fictional recovery record](../../scripts/migration/recovery_rehearsal.py). Compare restart, reservation, filing, database restore and full return times separately. Times use microseconds. For each branch check the same baseline and archive, unchanged frozen ledger and request history, the distinct reconstructed target and zero pending writes. The hosted catch-up and handover steps check the same evidence individually.

Keep the two simulator stores separate when reviewing `handover`. Each has six frozen permissions.

| Evidence | Inventory exercise | Order and inventory exercise (`order_handover`) |
| --- | --- | --- |
| Writes received | Four, with a single winning issuer in the separate race | Five, in order — tracking, shipped status, Drive Thru, quantity and a second order’s shipped status |
| Lost reply | An operator closed the inventory review without attributing the change to that attempt | A later read shows shipped. The last permission remains frozen with an unknown result and no review proof |
| Pending HTTP requests | Zero | Zero, with one unresolved send and the second notice blocked |

Compare the journal’s versioned order requests with the expected order snapshots. The store records only method, path and body, so compare those fingerprints separately. Check that the denied notice references the later version of the second order. Older inventory-only receipts lack this evidence. Keep them with their original release and require a complete record for this check.

These measurements cannot prove recovery of an actual V1 installation, satisfaction of the owner's downtime objective or exclusion of a real publisher.

## Register and fingerprints

[`source_map.py`](../../scripts/migration/source_map.py) records ordered primary keys, dispositions and reasons. Static review matched 59 baseline tables through migration 080, 27 later definitions including the optional acknowledgement extension, and two schema history tables created by the migration runner. The 90 entries include two client streams. Presence of a definition in source does not establish its installation.

- **Stage** includes one crosswalk entry per projected source row. Retain remaining columns in the restricted archive. Unknown streams, missing mandatory streams, invalid keys, unexpected projected columns and count or checksum failures stop processing.
- **Archive** retains access to audit, reference and research history by source, archive digest and original primary key. **Exclude** applies to regenerable projections. Preserve both in the source capture. These rows do not become business transactions.
- **Decision** marks incomplete mappings or sensitive settings. Every nonempty decision stream generates a review exception. Preserve the original tables privately. Validate per-row coverage before promoting any mapping.

The fictional JSON envelope uses the exact fields in [examples.py](../../scripts/migration/examples.py) and the four projection modules below. It carries the installation UUID, snapshot UUID and offset-aware capture time, hashes for the database, migration history, archive and schema, a manifest per stream, and independent control totals. Example hashes stand in for captures. An asserted hash alone cannot verify archive contents. This command-line envelope accepts fictional data only.

For projected rows, sort by typed primary key and SHA-256 hash the UTF-8 compact JSON array with sorted object keys. Decimal values are strings. Business identity is UUIDv5 under a stable installation UUID over compact JSON containing the source name and typed key. The input file hash, snapshot, capture time and importer version are evidence. They never determine the business key. Two fresh parses must produce identical canonical reports before writing. A new snapshot needs a separate file and explicit supersession before use.

[`probe.sql`](../../scripts/migration/probe.sql) runs in one read-only repeatable-read transaction. It emits the server version, exact table counts, ordered primary keys and definition hashes covering columns, defaults, constraints, indexes and triggers. It omits values and raw definitions. The reader rejects unsupported relations and incomplete coverage. The hash excludes application code, function bodies, configuration and private files. Capture those separately. Use only on a trusted isolated rehearsal source. The automated test uses minimal fictional tables and no V1 SQL. When attaching a probe with `run --probe FILE --approved-schema SHA256`, the schema digest must match a separately retained reference. The envelope must also agree on each key, count and definition. Without a probe only the example definition hashes are accepted.

## Restricted snapshot boundary

[Isolated projection](../../scripts/migration/isolated.py) is a separate library for specifically authorized, already restored archives. It has no client connection or decryption mechanism. Use a new restricted local directory, an isolated loopback cluster, a distinct non-superuser restore owner, and a separate read-only observer. Keep application services and providers disconnected. Verify the encrypted file against its receipt, the database member against the inner manifest, and every restored count before projection. Keep the source immutable until verification completes. Supply [verified workstation copies](#verify-workstation-journals) for both journal streams. A current empty slot does not establish what was pending at the snapshot time.

For databases built with individually applied migrations, supply a complete independently reviewed filename and checksum register. Reject missing, additional, duplicate, failed or changed migrations. Accept a historical digest only where the precise file and digest pair has independent provenance. The fresh-install baseline relation can be absent only with that proof. A separate schema reference, counts, source keys and computed controls must agree. The restricted format cannot be submitted to the example CLI. The PostgreSQL probe test builds a second fictional database to verify the restricted projection against independently defined expected values. The SQL fixture includes a historical price change, a pending recommendation, three cached quantities, a workbench row, a repricing job and two notifications. Verify one cached mismatch and the unresolved review and notification independently. Check the persisted price and both notification states by original key. The reader records the observation timestamp for each journal separately, including empty journals. The [archive checks](#verify-archived-records-by-original-key) also cover columns outside the business projection.

The offline reader omits customer details, addresses, notes, configuration values and raw payloads. An empty archived placement remains evidence without creating unavailable units. Open the temporary V2 ledger only after the coverage checks. Compare each typed receipt and line to original evidence and the independent control query. Count root exceptions once and record line impacts separately. Remove the restricted source and destination copies after verification. Record only fictional data in public checks.

## Verify archived records by original key

Use [archive evidence](../../scripts/migration/archive_evidence.py) with a separately authorized, immutable restore. The [isolated reader](../../scripts/migration/isolated.py) now creates version 4 captures. PostgreSQL fingerprints each complete row twice, before and after the business projection. Each pass uses one read-only, repeatable-read transaction. It orders rows by the registered primary key and hashes groups of 1,024 fixed-width digests. The result covers all observed database tables, including omitted columns, audit trails, settings and regenerable data. The two workstation journal streams keep their separate file checks.

Retain the exact capture bytes, evidence objects and independently recorded capture digest in restricted storage. Keep the two restores and their proof sets distinct. The original encrypted archive, database member digest, schema reference and writer exclusion must be verified separately. The result describes PostgreSQL's logical row values on the verified restore. It cannot authenticate a backup, detect a transient change reversed between reads, or establish that no other writer exists.

1. Run `python -B scripts/migration/verify_postgres.py --bin .tools/foundation/pgsql/bin` from the V2 root on Windows. The fictional [record exercise](../../scripts/migration/verify_archive_evidence.py) crosses a block boundary, changes a hidden request body, and swaps two composite keys without changing either table count. Both changes must fail verification against the original capture.
2. For approved private evidence, call `verify_record(read, data, source=table, key=components, **proof)`. Supply the same guarded observer interface used by `capture`, its returned bytes and verification options. Match `proof["capture_sha256"]` to the independently retained digest first. Use an ordered tuple of exact PostgreSQL text values, including a trailing comma for one key. For example, use `("16",)` for a fictional order or `("sample", "en")` for a watch and locale. Do not include raw keys in logs.
3. The lookup checks the entire restored inventory twice and requires one match. It returns a private receipt bound to the source, key, capture and archive. The receipt omits the key and record content. Verify a pair with `compare_record(earlier, later, earlier_options=first, later_options=second, read_earlier=read_first, read_later=read_second, source=table, key=components)`. This checks capture order and installation before classifying the key as added, removed, changed or unchanged. A key missing on both sides fails. Direct receipt hashes from two captures differ even for unchanged records.
4. Inspect `changes.archive_inventory` in the [operator report](m8-operator-rehearsal.md#review-the-private-evidence). It lists changed tables with both counts. `outside_projection` means a table changed while its projected fields stayed identical. A projected change may coexist with other changes. Review retained history and decision tables separately from regenerable data. Identical keys and contents do not prove continuous ownership, physical custody or a successful external write.

Earlier version 3 captures remain readable for historical reports. They cannot support record verification or a mixed-version comparison. Keep previous evidence intact. A fresh version 4 capture is required for each side of this check. No record receipt authorizes replay, stock correction, accounting entries or publication.

## Verify an independent schema reference

A restore can match another copy of the same incorrect database. The restricted reader requires a reference built independently from the reviewed release definitions. This check applies to installations with individual migration records. Fresh installations with a baseline ledger have a different history and require separate qualification.

1. Verify the release outside the restore. Retain each exact SQL filename and its UTF-8/LF digest in `release`. Supply the same filenames in `reviewed` with each current checksum and only individually verified historical variants. Duplicate or unrecognized entries fail. A history containing migration 107 requires the acknowledgement table.
2. Provision a separate disposable reference database on the same PostgreSQL major version. Use reviewed table definitions and the migration runner's ledger definition. Leave the ledger empty. Never seed customer, workstation or inventory records. The reference permits at most one default scoring configuration row created by the release SQL. No other rows are allowed.
3. Use a dedicated read-only observer in a database named `brickvault_reference_…`. Supply a fresh restricted session per query under the same role and connection controls as the restore. [Build the reference](../../scripts/migration/schema_reference.py) with `build_reference(read, release=release, reviewed=reviewed)`. Both catalog observations must agree. The resulting bytes retain the PostgreSQL major version, table keys and definition hashes, and the hashes of both registers.
4. Review the construction and pin the SHA-256 of the reference separately. Verify a clean second build against the original pin. Construct `SchemaReference(data, expected_sha256=pin, release=release, reviewed=reviewed)` with that independently retained value. A digest calculated from an unreviewed input cannot establish provenance.
5. Supply the object as `reference` to `isolated.capture`. The restore observer accepts only `brickvault_restore_…` databases. The reader checks the server major, ledger policy and table definitions before projecting any business rows. Snapshot counts must match the archive manifest. Pin the exact catalog observation in the capture. A different patch version can qualify in its own capture, but substituting its observation into another capture must fail. Both translations recheck the reference and the original observation. The ledger retains its fingerprint, release and review policy. Two captures under different references require separate review.
6. If the comparison fails, preserve the original evidence. Reconcile differences against the released definitions, exact migration history and actual PostgreSQL version. Keep the full import blocked. Do not replace the approved reference with the observed restore. [Database-only checks](#check-database-and-application-coverage) remain available without an opening.

Run the unit tests and PostgreSQL checks above. The [fictional reference](../../scripts/migration/reference_example.sql) uses fixed definitions in a separate database. Its source checksum is pinned in the test. The [projection exercise](../../scripts/migration/verify_projection.py) adds the same unexpected column to two fictional restores. Both must fail before row projection even though they agree with each other. The paired ledger check verifies the retained fingerprints after commit. These checks cover the table descriptors in the probe. They cannot certify function bodies, application files, settings, release provenance or writer exclusion.

## Check database and application coverage

Use these checks on a verified, isolated copy during an authorized migration rehearsal. Keep paths, hashes, counts and exceptions private. The fictional tests above exercise both checks without opening a real archive.

1. Compare the application manifest, exporter configuration and effective service working directory with [assess_package](../../scripts/migration/package_audit.py). For the supported layout, both roots must be identical and the service must run in the root's `backend` directory. Resolve overrides and verify paths independently before calling the check. Leave coverage open if either is ambiguous.
2. Supply every verified migration member as a filename and UTF-8/LF SHA-256 pair before deduplication. Compare against the independently reviewed release files. Report missing, additional and changed files separately. Historical ledger allowances apply only to the database history. A package mismatch blocks recovery qualification. Correct the exporter or release discrepancy at its source, preserve existing archives and verify a fresh encrypted package before clearing it. Check runtime dependencies and application files separately.
3. If historical workstation journals or an independent schema reference are unavailable, use [audit](../../scripts/migration/database_audit.py) for database evidence alone. The caller verifies provenance and excludes writers throughout. Supply a fresh private `psql -XqAtw` session for each call. Use a dedicated observer with read-only transactions in UTC. The [session checks](../../scripts/migration/observer.py) run before each query and reject changed restore identity, elevated roles and public table or column write access.
4. Compare all manifest counts and migration records. Check money by source key and compare stock and order custody with independent SQL calculations. Repeat each projected stream, migration history and schema probe to detect changes. Examine missing and excess placements per lot even when total units agree. These checks cannot establish physical quantities or explain activity between archives.

The database report contains aggregate controls and fingerprints. It records both missing journals and grants no schema approval, opening or publishing authority. Matching schemas across two copies do not establish an approved reference or a common installation. The full reader still requires both observed journals and the independent schema reference, and uses the same session and consistency checks.

## Verify workstation journals

Run the fictional checks with `python -B -m unittest discover -s scripts/migration -p "test_client*.py"` and the PostgreSQL probe above. The [example](../../scripts/migration/client_example.py) covers two Windows preference files and three backend slots. Two saved requests have candidate server receipts. Both must remain blocked. The other four journal positions must be explicitly empty. The comparison test changes a request body under the same request ID and drops an empty backend. Check for a replacement command, a retained Workbench command and a change in scope.

For an authorized private rehearsal, keep the original files and all capture records in restricted storage. Verify the provenance of the register and receipts independently. The [evidence reader](../../scripts/migration/client_evidence.py) accepts bytes in memory and cannot discover workstations, verify the clock or enforce a freeze.

1. Inventory each workstation, Windows user and preferences file. Give each combination its own stable, opaque profile UUID. List every exact backend string, including alternate spellings that belong to this installation. Verify those associations independently. Retain `roster_digest(installation, roster)` with the reviewed register before collecting the files. Each roster entry contains `profile` and a nonempty list of `backends`.
2. Exclude writers throughout the capture. Obtain one copy per profile before the database snapshot starts and another after it finishes. Record the times with UTC offsets. Require both copies to match the independently recorded SHA-256 for that profile. Investigate any difference and obtain a coherent new capture. An identical pair alone cannot prove that writers were excluded.
3. Link the receipt to the installation, opaque snapshot identifier derived from the backup ID, archive and database fingerprints, manifest start and verified finish. Supply the roster fingerprint, writer exclusion confirmation and per-profile times and hashes. Use the field names in the fictional example. Never derive a missing profile from another profile or pair an old archive with today's settings.
4. Construct `ClientEvidence(roster=roster, receipt=receipt, copies=copies)` with each copy pair identified by `profile`, `before` and `after`. Pass it as `clients` to `isolated.capture`. Keep the returned verification options separately from the projection. The original `capture_sha256` pins every byte before `rehearse` translates it. Never recalculate that value from a later copy. An independent control verifies each translated request, server link, protocol flag and review reason against the source rows. The restricted format now requires version 3 and an independently verified schema reference. Earlier row lists cannot establish workstation coverage. Rebuild from original evidence or use the database-only audit.
5. Inspect `evidence.workstations` for every profile, opaque backend slot, journal ID or empty position, and both observation times. Each stream's `observed_at` marks the final check across profiles. The input fingerprint covers the register and receipt through `client_sha256`. Both translation passes recheck the client rows against the original evidence. Compare register fingerprints between rehearsals and investigate any change, even if all affected slots were empty.

The [Windows reader](../../scripts/migration/client_preferences.py) recognizes Flutter-prefixed and logical keys for the two supported V1 families. Unknown backends, ambiguous aliases, unreadable files and duplicate container keys block coverage. A readable slot with an invalid command stays in the projection under its own opaque ID with no usable request ID. The inventory identity follows V1's method, path, body and request ID independently of its receipt marker. Workbench identity includes the complete saved command. Duplicate request IDs across profiles or streams remain separate. No request, including one with a matching receipt, can be dispatched by the reader.

## Projection and unresolved decisions

| Module | Projected fields and meaning | Safety checks and remaining work |
| --- | --- | --- |
| [Catalog](../../scripts/migration/catalog.py) | Local part numbers and BrickLink alternatives, colors and external mappings, set and figure numbers, build IDs. | Unmatched identities require review. Color zero is a valid key. Validate aliases, categories, project details and all other item types before use. |
| [Stock](../../scripts/migration/stock.py) | Typed lots, N/U or ambiguous condition, set completeness, box and instructions, remote lot ID, primary location, every placement, archived bins, build resolutions and dates. | Reconcile positive and retained zero bindings, unlocated quantities, holds and totals independently. Preserve possible weighted values. Only paid price has a specified currency. Never infer a purchase, listing price currency, public description or available-to-sell quantity. Private remarks and buyer-visible descriptions need separate review. |
| [Orders](../../scripts/migration/orders.py) | Direction, status, dates, amounts, remote IDs when present, lines, allocations, shortages and pending figure lifecycle. | Active order and build reservations share bin and lot limits. Count picked and packed states separately. V1 may deduct at packing. Verify actual custody, parcel and handoff before any bridging entry. Shipments stay historical. Unfinished bags stay separate from sellable stock. Review purchase direction, cancellations, unmapped statuses, tracking evidence, missing currency and cost coverage. |
| [Effects](../../scripts/migration/effects.py) | Queue, local workbench operations, mutation receipts, fulfillment steps, optional acknowledgements and both pending journals. | Preserve queued action separately from the actual dispatch attempt and remote target. Record evidence presence without payloads. Historical completion only describes a local record. Never reissue a command, clear a fence on an acknowledgement alone or interpret an ID match as proof of identical requests. |
| [Price and cache history](../../scripts/migration/history.py) | Changed prices and times, scoped recommendations, review state and cached remote quantities. | Compare cache observations by binding. Keep differences, missing positive listings and retained zero bindings separate. Recommendations do not establish actual prices. A live comparison requires its own authorization. |
| [Pending work](../../scripts/migration/pending.py) | Individual workbench actions, repricing totals, terminal evidence and notification processing status. | Reconcile row counts, successes and targets to their parent. Preserve pending, disputed and failed operations for review. Exclude requester details and payloads. |
| [Controls](../../scripts/migration/controls.py) | Independently recompute coverage by stream and source key, recorded and placed units, active holds, zero bindings, known and unknown legacy costs, paid values, line and allocation quantities, shortages and awaiting-parts counts. | Source totals, independently supplied controls and staged rows must agree. Compare untagged unit costs, asking prices, line prices, order totals and shipping by individual key without combining unknown currencies. [Evidence controls](../../scripts/migration/evidence_controls.py) also check all price and processing fields, target links, review reasons and disposition counts against their original keys. Recheck input hashes after translation. Resolve every exception. Aggregate agreement cannot establish physical custody. |

For the two Flutter preference streams, inventory every workstation, user profile and backend scope privately. Inspect the `inventory-mutation.pending.v1.` and `workbench.pending.v1.` families. Assign a stable opaque journal ID to each persisted command in its own slot. Reuse it across snapshots of that command. A new command gets a new ID. Keep unreadable records fenced. Preserve the original preferences, settings, request bodies, signed wire attempts, results, before/after snapshots, customer and financial evidence only in the restricted archive. Exclude credentials and request bodies from all projections and logs.

## Remaining evidence

1. Verify all required workstation and archive coverage, including related configuration, dictionaries, retrieval by key and consistency across database and files. Keep each private rehearsal and its authorization separate from public test evidence.
2. Complete purchase and price history, offer visibility, operational openings, monetary controls, individual effect evidence and exception ownership. Compare two full snapshot translations against independent source and V2 controls. Neither fictional example qualifies as a restored V1 snapshot.
3. Repeat timed catch-up at representative volume with translated openings, prove V1 and V2 writer exclusion, and repeat both branches on an isolated V1 restore with fresh orders, physical evidence and uncertain sends under MIG04. Complete the [operator record](m8-operator-rehearsal.md#record-a-decision) with verified exposure, device results, independent review and owner decisions under MIG05. Shadow reads, hardware tests, a production window and any live write each retain their own approval boundaries.
