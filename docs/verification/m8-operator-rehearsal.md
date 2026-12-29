# M8 operator rehearsal and reconciliation record

**Current outcome — hold the cutover.** V1 remains the only live publisher. This procedure creates an offline report. It cannot open inventory, dispatch a request, transfer authority or approve a production window. The [master plan](../architecture/MASTER_PLAN.md) governs any later transition.

## Practice with fictional data

Use PowerShell with Python 3.13 from the V2 repository root. These commands create separate files in a new temporary directory. The examples need no database, credentials or provider access.

```powershell
$folder = New-Item -ItemType Directory -Path (Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString()))
$tool = 'scripts/migration/rehearse.py'
$first = Join-Path $folder.FullName 'before.json'
python -B $tool example $first
if ($LASTEXITCODE -ne 0) { throw 'Could not create the first example' }
foreach ($case in 'shipped', 'wrong-bin') {
    $later = Join-Path $folder.FullName "$case.json"
    $report = Join-Path $folder.FullName "$case.report.json"
    $comparison = Join-Path $folder.FullName "$case.comparison.json"
    python -B $tool example "--$case" $later
    if ($LASTEXITCODE -ne 0) { throw 'Could not create the later example' }
    python -B $tool compare $first $later $comparison
    $expected = if ($case -eq 'shipped') { 0 } else { 2 }
    if ($LASTEXITCODE -ne $expected) { throw 'Unexpected movement comparison' }
    python -B $tool reconcile $first $later $report --comparison $comparison
    if ($LASTEXITCODE -ne 2) { throw 'Expected an offline report requiring review' }
    $register = Join-Path $folder.FullName "$case.register.json"
    $sheet = Join-Path $folder.FullName "$case.review.html"
    python -B $tool review-register $first $later $register --comparison $comparison --report $report
    if ($LASTEXITCODE -ne 2) { throw 'Expected a pending register' }
    python -B $tool review-register $first $later $sheet --comparison $comparison --report $report --html
    if ($LASTEXITCODE -ne 2) { throw 'Expected a private review sheet' }
    $record = Get-Content -Raw -LiteralPath $report | ConvertFrom-Json
    $record.changes.placements
    $record.changes.movement_trace
    (Get-Content -Raw -LiteralPath $comparison | ConvertFrom-Json).movement_trace.placements
}
$folder.FullName
```

The [report command](../../scripts/migration/rehearse.py) accepts two original fictional snapshots in time order and a new output path outside Git. Exit 1 rejects the request. Exit 2 means a report was written and review is required. Preserve both inputs, the detailed comparison and the report together. For each [quantity difference](m8-offline-migration.md#trace-a-quantity-difference), record the comparison digest, level, source reference, signed quantity and linked packing evidence in the private decision record. Keep the decision pending until the physical review and owner disposition are recorded. A new run needs a new destination. The report contains private inventory and purchasing information when produced through the restricted library. Never publish it.

Under **Packing deductions**, expand each order line to check the bin quantities and source references. An order can first appear in the later capture even if the buyer placed it earlier. Check the [packing evidence](m8-offline-migration.md#check-packing-between-captures) before assigning a stock difference to that order. A deduction can coexist with a wrong-bin case. Count it once. If there are no supported new deductions, the section is absent.

| What to check | First capture | Shipped example | Wrong-bin example |
| --- | --- | --- | --- |
| Recorded units and total placements | 5 each | 4 each | 4 each |
| Build holds and buyer reservations | 1 each | 1 each | 1 each |
| Units with unknown cost | 2 | 2 | 2 |
| Recorded paid amounts by currency | CAD 3.69 and USD 4.00 | CAD 2.46 and USD 4.00 | CAD 2.46 and USD 4.00 |
| Change by placement | Baseline | One explained deduction | One short and one excess across two placements |
| Operator response | Retain the baseline | Check physical custody and listing evidence | Stop and inspect both positions before any correction |

Each capture has three local listing bindings and no comparable cache rows. A zero count of observed overages cannot establish current availability. In the disputed case the lot balance still matches. The disputed bin cannot cover both the buyer reservation and the build hold. Use the [detailed comparison](m8-offline-migration.md#compare-movement-between-captures) and original placement records to trace the difference. A paid amount with a currency does not establish receipt cost.

## Review individual discrepancies

Open `wrong-bin.review.html` locally or print it. Bin A-01 had two pieces and now has one with no matching packing record. A-02 still has one despite one newly packed piece. Inspect each location separately. The hold exception and affected order line describe consequences of the same discrepancy. These four cases do not imply four lost pieces. The shipped example has no individual cases and still requires the checks below.

Keep both captures, the exact comparison and report, and the private register together. Each run of `review-register` rebuilds both saved results and rejects mismatches, including a different opening cost decision. If the report used a declaration, supply the same `--opening-decision` and `--decision-sha256` to both commands. Use new destinations. The printable view is generated from the same inputs and never imports an edited register. Both formats return 2 on successful creation and 1 on rejected input.

Use the full case ID under **References** in the [decision record](#record-a-decision). Match the capture and plan fingerprints first. The evidence index starts at zero within the relevant list.

| Case | Evidence to inspect |
| --- | --- |
| Exception | Earlier or later plan's run exceptions and the indicated source or decision stream |
| Affected order line | Check custody and the original amount in that plan. Verify the currency independently. For a [reviewed shipment](m8-offline-migration.md#read-a-reviewed-shipment), compare the original listing with the replacement and distinguish V1 packing from active claims. |
| Lot or bin difference | Comparison movement trace for lots or placements. Later units plus newly packed units minus earlier units gives the signed difference. Preserve an absent observation separately from a recorded zero |
| Changed operation | Comparison `operation_evidence_changes`. Compare the planned action, dispatch attempt, destination and result separately. A missing result does not establish that nothing happened |
| Changed lot evidence | Comparison `lot_evidence_changes`. Check identity, original cost, paid amount, currency and source separately from the physical count |
| Changed listing assignment | Comparison `listing_binding_changes`. Check every earlier and later lot linked to that listing, including duplicate assignments. A matching listing number alone cannot establish cost or custody continuity |
| Record in one capture | Comparison `presence.rows`. Use the stream and protected source key to check which operation, lot or group of listing assignments was observed on just one side |
| Asking price review | Comparison `asking_prices.rows`. Check the recorded asking price and any linked history. Neither establishes a currency or the current marketplace price |
| Figure custody review | Comparison `figure_custody.rows`. Follow the individual figure through intake, repair and completion. Check its current physical location independently |
| Packing dispute | Comparison `packing_history.rows`. Inspect each disputed allocation, the original order line and any recorded deletion references before accounting for a physical movement |
| Archive change | Report's changed table list. Distinguish excluded content from business records and [inspect the original keys](m8-offline-migration.md#verify-archived-records-by-original-key) privately |

### Review changes between captures

For keys present in both captures, the register opens a case when the recorded evidence changes for a queue entry, fulfillment step, acknowledgement or lot. It also compares the lots assigned to each listing number present in both captures. Find the case ID and use its index in the corresponding comparison list. The register keeps the observations from both captures. The sheet identifies changed fields and keeps missing amounts distinct from zero.

Use **Records in one capture** to check keys that appear or disappear. **Earlier only** means the later capture lacks that key. **Later only** means the earlier capture lacks it. The sheet shows **Absent** for a missing observation and **Unknown** for missing information in a record that exists. For a listing, check all local lots linked to it on the observed side. A missing link alone cannot tell you whether the listing sold, moved or was deleted.

If a reload replaces a lot key, follow both keys and the listing back to the original inventory and bin events. Preserve any missing costs or disputed quantities until the evidence identifies the pieces. For a queue entry, check dispatch and acknowledgement evidence before drawing a conclusion. The review sheet cannot resubmit the operation.

For example, a completed update may appear as a deletion in the later capture under the same queue key. Compare both the queued action and the recorded attempt. The queue’s retry count can be zero even after dispatch. Use the separate dispatch and result evidence to check what happened. Check the original result and independently establish the listing state before making a decision. Never resend either request from the register. A single reload can also cause several cases, including a missing unit cost and a listing reassignment. Keep the cases linked in the decision record without counting the affected units twice.

### Review price, repair and packing evidence

These three groups include observations flagged for review. Use the original comparison index under **References**. For example, a valid allocation between two disputed allocations can leave cases at indices 0 and 2. Review earlier and later quantities separately. A packing record seen twice describes a single allocation, and the review sheet cannot authorize a second deduction. Zero linked historical deletion requests means no request met the evidence criteria. An attempt without a result may still exist in the queue.

A price change without supporting history still needs review. Keep an absent lot, an unknown price and a recorded zero distinct. For figures sharing an intake, use each figure’s own reference and completion evidence. A completed repair does not release another figure from its hold.

To practice, use the same compare, reconcile and review commands above with fictional captures from `example` and `example --changed-asks`, then `example --figures` and `example --figures-later`, and finally `example --packing` and `example --packing-later`. Each comparison returns 2 for review. Expect two asking price cases, three figure cases and two packing disputes respectively. Other case groups can refer to the same stock.

Only paired restricted version 4 captures establish archive coverage. The fictional command examples show this check as unavailable. Inspect the comparison flags and remaining evidence even when the list is empty. Keep every case pending until the owner and reviewer document its impact, containment, evidence and follow-up separately. A changed report produces new case IDs. Preserve the previous record.

## Reconcile a verified pair

The [qualification library](../../scripts/migration/qualification.py) takes both original `(data, options)` results from the [isolated reader](m8-offline-migration.md#restricted-snapshot-boundary). The coordinator obtains the specific archive authorization and verifies the release, capture pins, workstation copies, archive and access restrictions first. Keep every output in the private evidence directory. Never include the packet, count sheets, evidence links or real totals in a GitHub issue.

The following calls run in the restricted coordinator process with the migration modules on its import path. `release` is the verified full V2 commit and `as_of` is an independently checked timestamp with a UTC offset. Supply the approved `OpeningDecision` for the later capture. Keep it bound to its original input and plan. Omitting it leaves the cost decision open.

```python
from qualification import qualify_pair
from count_sheet import located_count_sheet
from qualification_sheet import qualification_sheet

packet = qualify_pair(earlier, later, release=release, as_of=as_of,
                      observations=[], decisions=[], opening_cost=declaration)
pin = packet["evidence_sha256"]
review = qualification_sheet(packet, expected_sha256=pin)
counts = located_count_sheet(read_later, later, packet["worksheet"],
                             release=release,
                             plan_sha256=packet["summary"]["scope"]["plans"][1])
```

Use the same restricted reader `read_later` and immutable version 4 restore that produced `later`. The reader must still be available when printing. The [count sheet](../../scripts/migration/count_sheet.py) verifies the schema and full location records, then follows each original location's parents and sorts the sheet by the full path. Only the private printout gains names. A focused check can use an unchanged subset of blank rows from the same worksheet. Preserve the full worksheet.

Follow the names from the room to the drawer or bin. Check the code when two paths look alike. If you cannot distinguish the bins, leave the count blank and record the ambiguity. If verification fails, stop and check the restore, location records and worksheet before printing. The code-only `count_sheet` function is for reproducing historical sheets and fictional examples.

1. Independently retain the returned pin and a fingerprint of the full original packet, including run times. Protect the packet and both HTML files as private evidence. Check the retained pin again when reopening the review. The stable evidence pin covers every component except elapsed times. Verify the full packet fingerprint for time comparisons. A matching fingerprint alone cannot verify a person's identity.
2. Check the two readbacks and retry for each snapshot. Review the exact operation index for each side, including fenced requests, against the retained source keys and dispositions. One request may appear in both observations. Never add these totals together. Earlier version 3 projections can reproduce the recorded opening. Only version 4 captures can establish the comparison of archived records. An unavailable comparison stays open.
3. Give the operator the blank bin sheet during an independently verified stationary stock window. Record the local date, time, UTC offset and initials beside each count. Enter zero only after checking an empty bin. Preserve the original sheet. Return only completed worksheet rows as `observations`, with nonnegative `counted_units`, the offset timestamp `observed_at`, a unique UUID `evidence_id` and the verified operator's UUID `witness_id`. Use `physical_found` from [physical evidence](../../scripts/migration/physical_evidence.py) for a known lot found in another known bin. Record unidentified stock separately and keep it out of availability. If a piece moved between capture and count, reconcile the movement and obtain a consistent new observation first.
4. Inspect count differences by position. A shortage never cancels a surplus elsewhere. Picked, unplaced and disputed quantities retain separate uncertainty. The packet cannot establish that a bin stayed still, that a witness actually checked it or that a listing is no longer exposed.
5. Use [decision_template](../../scripts/migration/case_decisions.py) with the regenerated `packet["register"]`, exact `case_id` and release to prepare one entry. Complete the fields below, independently verify every evidence reference and keep the original signed record. Supply the full history as `decisions` on the next run. Use the last saved `record_sha256` for that case as `prior_sha256` on the next template. Check the retained history before adding a revision. Keep superseded packets and evidence. A changed capture, register or release requires fresh review.
6. An absent entry stays pending. A recorded decision requires an explicit owner acknowledgement, a reviewer independent of the operator, a rationale, evidence, a containment check and a dated follow-up. Unknown or unsafe exposure stays pending. A resolved or restricted decision needs measured unit and money impact, currency and verified exposure. Use `accepted_restricted` only for explicit acceptance within a verified restriction. When a recheck or follow-up becomes due the decision expires. Regenerate the review at the decision time. A recorded status cannot activate a listing or release stock.

Use the **Review cases** index to jump to an exception reason or another group. The index counts records in each capture. A dash marks a group of comparison or physical records. Open includes pending and expired cases. Check expired decisions first. Each group puts those cases first and keeps matching records together.

**Matching review entries** share every register field except the capture side, evidence index and case ID. Repeated copies match one to one in register order. A repeated exception identifies the same source and reason. The underlying values can differ. For example, a cached quantity can change from 17 to 55 while both values disagree with the inventory record. Check both source records independently.

Each side retains its own number, evidence, current status and follow-up. A shared description cannot transfer a decision to another case. A local link ending in `#case-7` selects the seventh record in this exact register. Verify the evidence fingerprint and full case ID before using a link after a new capture.

All outcomes retain the cutover hold, even if every count and disposition is present. The reviewer must separately confirm the private evidence and the [operating checks](#review-the-private-evidence). The owner retains the release decision.

### Review a physical difference

Use the **Bin count** group in the paired review. A checked shortage, excess or unexpected placement gets an individual case even when both imports agree. Check the item, bin, observed time and count against the retained sheet. Expand the references to check the witness, evidence ID, lot, listing and position. For unexpected pieces the reference points into the found items. A blank row leaves the position unverified. A matching quantity can still require a [set inspection](#inspect-sets-during-a-bin-count) or a custody review.

For example, if a piece is missing from A-01 and an extra piece appears in A-02, keep two cases. Follow the [decision procedure](#record-a-decision) for each. A checked position with disputed or picked stock requires a custody review even if the count is zero. Confirm the buyer, build and any pieces already in a tote before assessing the difference. Keep every claim intact.

The containment check for a count case must occur at or after the observation. A changed witness, time, quantity, set inspection or observation reference changes the evidence for that case. Retain the old packet and review the regenerated register before recording new decisions. A prior register's approvals cannot be copied forward. A decision never changes a bin balance or satisfies the physical checks by itself.

### Inspect sets during a bin count

Check each set against its own bin and lot. Two copies of the same set can have different contents. **Recorded** identifies the details from the opening. Write the actual condition, completeness, box and instructions on the sheet. Mark anything you cannot check with a question mark. If the lot contains different copies, record the count for each combination on a separate line with the same bin and lot. Keep the signed original.

Preserve the worksheet identity when transcribing. For a positive set count, add `inspected_sets` to that observation. The same rule applies to a set found in an unexpected bin. Use one group per distinct combination. Here the operator counted two used sets, both complete. Only one had a box. The instructions for the second could not be checked.

```json
{
  "counted_units": 2,
  "inspected_sets": [
    {"units": 1, "condition": "U", "set_subcondition": "C", "has_box": true, "has_instructions": true},
    {"units": 1, "condition": "U", "set_subcondition": "C", "has_box": false, "has_instructions": null}
  ]
}
```

- Use `N` for new, `U` for used and `null` for unknown. Use `C` for complete, `B` for incomplete or the recorded code `S` only when verified. Use `null` for uncertain completeness. Record each accessory as present (`true`), absent (`false`) or unchecked (`null`).
- Each group needs a positive whole count. The sum cannot exceed the count for the lot in that bin. Any uninspected remainder stays unknown. Omit inspections for a zero count or any other item type.
- Check **Contents of counted sets** in the review. A known difference takes precedence over an unknown detail within a group. The case shows both fields. Every counted set contributes once to the contents totals, independently of any shortage, excess or custody review. A matching count cannot clear a missing box or an unverified manual.
- Open **Bin count** for each discrepancy. Check the observation, listing and witness references. Keep both lots distinct if their contents appear reversed. A count cannot move a set between lots, confirm what the buyer sees or authorize publication.

The [paired rehearsal](../../scripts/migration/verify_pair.py) counts two fictional lots in one bin. Both counts equal the recorded quantities. Reversing the box and instruction details flags both cases. Unresolved purchase lines keep the opening under custody review, including the separate part count.

## Review the private evidence

The coordinator prepares the evidence. The operator confirms physical facts. The independent reviewer checks both captures and the resulting decisions. The owner decides exceptions and any change of authority. Keep names, source keys, amounts, receipts and evidence links in the restricted record.

1. **Match the captures.** Record the release commit, both capture times and input hashes. Match the installation, approved schema, migration history, archive and workstation scope. Require the [restricted capture checks](m8-offline-migration.md#restricted-snapshot-boundary) for actual archives. Resolve missing profiles and unavailable evidence before claiming coverage. The fictional command cannot validate a private restore.
   Review [changes to archived records](m8-offline-migration.md#verify-archived-records-by-original-key) even when row counts agree. Investigate changed audit or settings tables and changes outside the business projection. Record the private verification receipt for each disputed key. A vanished request must remain historical until its effect is independently reconciled.
2. **Compare stock and custody.** Compare both reports with independently counted source rows, sealed V2 results and physical counts by bin and lot. Record counted units, uncounted units and discrepancies separately. Check unlocated pieces, excess placements, holds, reservations, picked units, open shortages, incomplete figures and excluded stock. A pick remains part of a reservation. [Compare Awaiting Parts](m8-offline-migration.md#compare-awaiting-parts) by intake and unit. Match each held bag to its physical location and missing pieces. Keep unverified bags on hold even when the total agrees or a similar lot exists. [Review historical packing](m8-offline-migration.md#review-historical-packing) by order line, placement and listing. Count split draws separately from orders and deletion requests. Check V1 packing deductions against parcels and handoff evidence before allowing any further deduction. The operator chooses which existing hold releases pieces.
3. **Check cost and money.** Compare paid totals separately by currency. Check the [declared opening cost](m8-offline-migration.md#apply-a-declared-opening-cost) against the exact approved positions. [Read back each stored opening position](m8-offline-migration.md#verify-stored-opening-costs) and match both digests after restart. [Check each bin’s claims](m8-offline-migration.md#reconcile-opening-custody-by-bin) and resolve disputed quantities. Keep picked pieces within customer reservations. [Match the reserved cost to each order](m8-offline-migration.md#verify-fulfillment-costs-by-order) and check any partial return against its original parcel. Count each opening unit once and confirm that later receipts keep their own costs. In the separate [bin occupancy rehearsal](m8-offline-migration.md#count-reviewed-opening-stock-in-bins), check excluded quantities, held pieces, remaining capacity and the archive receipt. Preserve the ledger after admitting stock. For [reserved opening stock](m8-offline-migration.md#pick-and-inspect-opening-stock), compare the original bin, tote, exact cost and protected quantity after a lost pick reply and a partial inspected return. For [opening parcels](m8-offline-migration.md#pack-and-inspect-opening-parcels), verify loose and packed quantities separately, recover a saved pack and inspect each unpack against the original tote. For [shipping records](m8-offline-migration.md#prepare-documents-for-opening-parcels), compare the tracking on each parcel, test a changed destination and check that old documents remain readable. For [carrier handoff](m8-offline-migration.md#verify-handoff-of-opening-parcels), verify the receipt for each parcel and reconcile shipped quantities and item costs to the original picks. For [simulated shipment confirmation](m8-offline-migration.md#confirm-opening-shipments-in-the-simulator), compare the tracking list, shipment status and one sent flag after restart. Hold unfamiliar tracking for review. Pause new picks, packing, document issuance and handoff on cancellation. Retain all movements even when the original bin balance is restored. Compare the [order financial export](m8-offline-migration.md#reconcile-opening-order-financials) to each parcel and charge postage once per carrier receipt. Compare [remaining and shipped costs](m8-offline-migration.md#value-admitted-opening-inventory) with the declared opening amount and trace unmatched sales separately. Keep unsupported profit blank. Preserve the legacy amount, source and precision. Keep missing costs unknown. Require independent receipt evidence for a new cost basis. Match historical orders and charges to their source records. Keep per-piece thousandths through inventory and profit and round only at settlement.
4. **Check listings and unfinished work.** [Compare recorded asking prices](m8-offline-migration.md#compare-recorded-asking-prices) against the original lots. Check changes with and without history separately from purchase costs and pricing recommendations. Trace each listing to its condition, color, box, instructions, bin and quantity. Inspect zero-quantity listings and unmatched commitments. Compare original queue actions with the attempts actually sent, pending workstation requests and fulfillment receipts. Read each capture's deletion counts even if no operations changed. [Trace unresolved requests](m8-offline-migration.md#trace-deletion-requests) by queue key before drawing conclusions from a current listing. An absent stream has no observed count. A historical result cannot prove remote success. Keep uncertain operations blocked and never replay a V1 journal.
5. **Check the operating workflows.** Attach witnessed results for intake, counting, printing, reservations, pick, pack, carrier handoff, tracking, Drive Thru, adjustments and profit. Record missing device checks explicitly. Compare [batch recovery](m8-offline-migration.md#resume-a-batch-of-paid-orders) and [both return paths](m8-offline-migration.md#rehearse-both-rollback-branches) with separately measured representative downtime and agreed recovery objectives.

## Measure the switch and recovery

Check the [two handover histories](m8-offline-migration.md#retain-recovery-measurements) separately. In the shipment exercise, the store received one buyer notice. The second order shows shipped after a lost reply, but its send remains unresolved. Verify that both writers remain blocked and that the second notice was denied. An empty HTTP queue alone cannot establish who changed the order. Keep the cutover on hold if either history is missing or an action remains uncertain.

[D24](../architecture/DECISIONS.md) sets two rehearsal limits. Record one uninterrupted elapsed time for each attempt with a monotonic clock. Retain the release, environment, workload, start and end events, checkpoints, original receipt and its independently recorded fingerprint. Keep failed attempts and retries. Do not reset the clock when restarting a service.

| Test | Start | Finish | Maximum elapsed time |
| --- | --- | --- | --- |
| Planned switch | The first restriction on normal operations for the switch | The new installation is usable and the operator has verified the reconciled inventory, orders and safe writer state | 15 minutes |
| Recovery after a failed switch | The switch fails and recovery begins | The selected recovery path has restored usable service with reconciled business effects, verified access and a safe writer state | 4 hours |

During a failure, record the original interruption, the failure and the return to service. Include diagnosis, waiting and retries after failure in the recovery clock. Report total unavailability separately. A successful recovery never erases a missed switch target. At a limit, record whether every required check has finished. If the switch is still incomplete, stop the handover, keep publication disabled and assess the recovery path. Preserve every confirmed sale and stock change, and reconcile uncertain sends before any replay.

Compare original durations before rounding. Record missing or incomplete evidence separately from a measured overrun. Never add timings from different attempts or substitute one branch for another. Use the [installed simulation](m8-offline-migration.md#time-the-installed-switch) to test the software at volume. It excludes the live freeze, external provider and operator actions. Even a timely simulation leaves production readiness open.

### Review a milestone rehearsal

Use the [volume record](m8-offline-migration.md#restore-a-larger-opening) and the [two simulator histories](m8-offline-migration.md#retain-recovery-measurements) with the private packet from **Reconcile a verified pair**. Retain each original byte sequence and store its SHA-256 separately. Keep the full packet fingerprint as well as its stable evidence pin. Use the two final JSON lines without their line endings. The simulator exercises run separately from the volume test. Never combine their elapsed times.

After verifying the installed build, use the same release and tree for both fictional runs. Check the release against the checkout and the DLL fingerprint against the installed payload independently. The caller supplies these values and the evidence fingerprints from the verified records. The program cannot authenticate the operator or identify the build from a Git reference alone.

```python
from qualification_review import review_rehearsals

review = review_rehearsals(
    packet_bytes, volume_bytes, simulator_bytes,
    packet_sha256=packet_pin, evidence_sha256=evidence_pin,
    timed_sha256=volume_pin, recovery_sha256=simulator_pin,
    release=release, tree=tree, build_sha256=installed_dll_pin, as_of=review_time,
)
```

The [offline review](../../scripts/migration/qualification_review.py) opens no services. Use an offset timestamp at or after the packet date. Check the following before referring a result to the owner.

1. Compare the original opening release and capture times with the candidate. When `same_release` is false, keep the imported balances, counts and decisions with the historical release. Review any change to the translation before relying on it for another release.
2. Read the two operation counts separately. Review outstanding physical coverage, fences and expired case IDs. A later review can identify a missed deadline without changing the original decision.
3. Compare each simulated duration with its own limit. Inspect both return paths, the unresolved send and the blocked follow-up. Preserve incomplete attempts separately. A missing record leaves the review incomplete.
4. Keep the remaining evidence list open for independent checks. The result always holds publication. It cannot establish live exclusion, operational downtime, physical custody or owner acceptance.

### Compare received orders after a review

Keep a private index from the earlier observation and one from each of two later reads. Retain the original observation records and record the SHA-256 of each index with its source evidence when preparing it. Verify those records independently before using the [offline comparison](../../scripts/migration/received_review.py). No store connection is needed for the comparison.

Each UTF-8 JSON index has a start and end with UTC offsets and both filing lists. Use an empty list only when that scope was checked and returned no orders. A failed or skipped read leaves the review incomplete. Keep each order ID once per index and omit buyer details. A fictional index looks like this.

```json
{"start":"2026-01-12T10:00:00Z","end":"2026-01-12T10:00:03Z","unfiled":[{"order_id":80102,"status":"SHIPPED"}],"filed":[]}
```

With `scripts/migration` on the Python import path, supply the retained bytes and their separately recorded digests in time order. Leave a gap between reads so that each starts after the previous one ended.

```python
from received_review import review_received

result = review_received(
    baseline_bytes, first_bytes, second_bytes, baseline_sha256=baseline_pin,
    first_sha256=first_pin, second_sha256=second_pin, as_of=review_time,
)
```

1. Check `recent_reads_agree` and read all three comparisons. If the recent reads disagree, preserve both and investigate the changing observation. A difference that disappears still appears in `review_order_ids`.
2. Inspect each changed order once. A single order can move to the filed list and change status together. A missing ID requires investigation even when the total count is unchanged.
3. Compare the original line, reservation, handoff, inventory movement and notice evidence for each affected order. For example, a later Received status on an already shipped order can confirm progress without another deduction or buyer notice. An order index alone cannot establish what was shipped.
4. Attach the findings to a dated private review. Keep the original decisions and their recheck deadlines intact. Even an unchanged index cannot clear a restriction or authorize replay, publication or cutover.

## Record a decision

Use a new private record for each pair of captures. Retain superseded decisions. Link each discrepancy to its own disposition.

| Field | Required entry |
| --- | --- |
| Scope | Release, both capture and plan digests, time range, operator and reviewer |
| Coverage | Source totals, V2 totals, physically witnessed subset, differences, unknowns and links to all supporting checks |
| Exception | Reference, affected order or lot and bin, quantity, money and currency, customer impact and sale exposure |
| Containment | Current restriction, verified marketplace visibility, evidence time, who checked it and when to recheck |
| Decision | Pending, resolved or explicitly accepted within a verified restriction. Include owner, date, rationale and evidence |
| Follow-up | Responsible person, next action, deadline or reopening condition and superseding record |
| Outcome | Hold, or submit the reviewed record for a separate owner decision. Record the precise missing checks |

**Worked decision.** The wrong-bin example has one piece missing from one position and an extra piece in another. The physical location and sale exposure are unknown. Record it as pending, hold both positions for investigation and obtain a witnessed recount. The reviewer compares the corrected evidence with the original two positions. No automatic transfer, release or stock adjustment follows from this report.

## Keep the live transition separate

For [M9](../architecture/FEATURE_MATRIX.md), require the approved window, release, restore evidence, stop thresholds, qualified devices and independent sign-off. The following are evidence requirements for a future authorized window. No action here authorizes a live read or write.

- Establish the freeze time and last confirmed order and inventory observations. Record every client, worker, scheduled job and manual write path, the evidence that each stopped, and each in-flight request. Keep V2 publication off. Require one consistent final capture with journals and a verified recovery point.
- Account for orders before and after the freeze, both filing states, changed open orders, manual edits and all listing scopes. Record two consistent passes or equivalent proof of a stable boundary. Resolve or isolate every conflict. A local restriction cannot remove an exposed listing. Unsafe exposure requires verified withdrawal or closure under separate authority, or postponement.
- Stop for a second writer, missing or stale evidence, unexplained units, unconfirmed critical actions, data loss or a failed required workflow. If no new V2 business effect exists, verify fresh observations and account for missed orders before considering V1 restart. If any receipt, reservation, pick, shipment, financial entry or possible send exists, preserve the V2 ledger, reconcile every effect and prefer forward recovery. Verify reconstruction before any return to V1.
- Keep both publishers disabled during an unresolved handover. Only a separate owner decision may release one writer. Verify the first authorized operation by fresh readback, again after restart and through the first reporting cycle. Retirement of V1 remains a separate decision.
