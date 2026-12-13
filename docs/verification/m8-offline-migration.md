# M8 offline migration rehearsals

[Issue 93](https://github.com/abrianbaker80/BrickVault-V2/issues/93) tracks [MIG01–05](../architecture/FEATURE_MATRIX.md#m8--rehearse-data-migration-shadow-comparison-and-backout). MIG01–03 have partial evidence. Public fixtures and results are fictional. Keep all source-specific findings private. V1 remains the only publisher. All reports explicitly disable promotion and publication. The ledger command writes only to newly created disposable V2 databases.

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

## Verify the V2 opening ledger

Run the normal foundation setup and build first. Then run the following in the same session as the examples above.

```powershell
python -B scripts/migration/verify_ledger.py
python -B scripts/migration/rehearse.py ledger "$base.source.json" "$base.opening.json"
python -B scripts/migration/rehearse.py ledger "$base.interrupted.json" "$base.review-opening.json"
```

Schema 40 adds eight opening tables with immutable seals and no application or worker access. A single transaction records stable keys, every projected fact, one basis per lot, location splits, build and customer claims, order amounts once per order, and one obligation per line. The product migrator installs the schema in each fresh database. A failed import leaves no partial ledger. Replaying the identical source checks the typed rows in both directions. A different input requires a new target. The command repeats the translation in a second database and verifies persisted controls before disposing of both.

The ordinary example keeps the three pieces at 1.2320 each as a possible weighted legacy cost, giving 3.6960 without assigning a currency. Both sets retain unknown costs. An unresolved placement remains unlocated. Excess placement totals quarantine the full lot. Picked amounts remain inside active claims. The interrupted example retains one previously deducted unit separately for a custody bridge. It retains the six source exceptions and references relevant issues on affected order lines. The bridge adds no inventory. Nothing creates a purchase, offer, job, publication, handoff or settlement. The verification script injects a missing seal, wrong quantities and costs, simultaneous retries and attempted changes to sealed rows.

This is a reconciliation ledger only. Applying approved openings to operational inventory and financial workflows, establishing price and cost currency, resolving packed custody and authorizing any publisher require further evidence.

## Register and fingerprints

[`source_map.py`](../../scripts/migration/source_map.py) records ordered primary keys, dispositions and reasons. Static review matched 59 baseline tables through migration 080, 27 later definitions including the optional acknowledgement extension, and two schema history tables created by the migration runner. The 90 entries include two client streams. Presence of a definition in source does not establish its installation.

- **Stage** includes one crosswalk entry per projected source row. Retain remaining columns in the restricted archive. Unknown streams, missing mandatory streams, invalid keys, unexpected projected columns and count or checksum failures stop processing.
- **Archive** retains access to audit, reference and research history by source, archive digest and original primary key. **Exclude** applies to regenerable projections. Preserve both in the source capture. These rows do not become business transactions.
- **Decision** marks incomplete mappings or sensitive settings. Every nonempty decision stream generates a review exception. Preserve the original tables privately. Validate per-row coverage before promoting any mapping.

The fictional JSON envelope uses the exact fields in [examples.py](../../scripts/migration/examples.py) and the four projection modules below. It carries the installation UUID, snapshot UUID and offset-aware capture time, hashes for the database, migration history, archive and schema, a manifest per stream, and independent control totals. Example hashes stand in for captures. An asserted hash alone cannot verify archive contents. This command-line envelope accepts fictional data only.

For projected rows, sort by typed primary key and SHA-256 hash the UTF-8 compact JSON array with sorted object keys. Decimal values are strings. Business identity is UUIDv5 under a stable installation UUID over compact JSON containing the source name and typed key. The input file hash, snapshot, capture time and importer version are evidence. They never determine the business key. Two fresh parses must produce identical canonical reports before writing. A new snapshot needs a separate file and explicit supersession before use.

[`probe.sql`](../../scripts/migration/probe.sql) runs in one read-only repeatable-read transaction. It emits the server version, exact table counts, ordered primary keys and definition hashes covering columns, defaults, constraints, indexes and triggers. It omits values and raw definitions. The reader rejects unsupported relations and incomplete coverage. The hash excludes application code, function bodies, configuration and private files. Capture those separately. Use only on a trusted isolated rehearsal source. The automated test uses minimal fictional tables and no V1 SQL. When attaching a probe with `run --probe FILE --approved-schema SHA256`, the schema digest must match a separately retained reference. The envelope must also agree on each key, count and definition. Without a probe only the example definition hashes are accepted.

## Restricted snapshot boundary

[Isolated projection](../../scripts/migration/isolated.py) is a separate library for specifically authorized, already restored archives. It has no client connection or decryption mechanism. Use a new restricted local directory, an isolated loopback cluster, a distinct non-superuser restore owner, and a separate read-only observer. Keep application services and providers disconnected. Verify the encrypted file against its receipt, the database member against the inner manifest, and every restored count before projection. Keep the source immutable until verification completes. Supply both journal streams from the authorized client scope with their own observation time. A current empty slot does not establish what was pending at the snapshot time.

For databases built with individually applied migrations, supply a complete independently reviewed filename and checksum register. Reject missing, additional, duplicate, failed or changed migrations. Accept a historical digest only where the precise file and digest pair has independent provenance. The fresh-install baseline relation can be absent only with that proof. A separate schema reference, counts, source keys and computed controls must agree. The restricted format cannot be submitted to the example CLI. The PostgreSQL probe test builds a second fictional database to verify the restricted projection against independently defined expected values. The SQL fixture includes a historical price change, a pending recommendation, three cached quantities, a workbench row, a repricing job and two notifications. Verify one cached mismatch and the unresolved review and notification independently. Check the persisted price and both notification states by original key. The reader records the observation timestamp for each journal separately, including empty journals. Its unprojected checksums identify a table in a verified immutable archive by archive digest, name, count and definition. They do not hash individual archived rows.

The offline reader omits customer details, addresses, notes, configuration values and raw payloads. An empty archived placement remains evidence without creating unavailable units. Open the temporary V2 ledger only after the coverage checks. Compare each typed receipt and line to original evidence and the independent control query. Count root exceptions once and record line impacts separately. Remove the restricted source and destination copies after verification. Record only fictional data in public checks.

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
3. Exercise timed outage catch-up, both rollback branches, no second writer and post-switch handoff recovery under MIG04. Reconcile exposures and prepare the operator runbook under MIG05. Shadow reads, hardware tests, a production window and any live write each retain their own approval boundaries.
