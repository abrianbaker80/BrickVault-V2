"""Follow two fictional SQL captures through the restricted reader into separate V2 ledgers."""

from pathlib import Path

from archive_evidence import compare_record
from client_evidence import ClientEvidence
from client_example import client_example
from delta import compare_snapshots
from examples import uid
from history import CACHE
from isolated import capture
from ledger import _apply
from listing_costs import listing_cost_report
from opening import opening_plan
from snapshot import decode, digest, encode, identity
from reconciliation import reconciliation_report
from review_register import review_register
from values import require
from verify_figures import prepare_figures, verify_figures
from verify_postgres import disposable, expect_rejection
from verify_projection import EXPECTED_JOURNALS, observer, restored_example


def _captures():
    # Only the fictional database template and generated command files are
    # copied. Neither source is changed once the observer starts reading it.
    binaries = Path(__file__).resolve().parents[2] / ".tools/foundation/pgsql/bin"
    with disposable(binaries.resolve(strict=True)) as sql:
        fixture, template, base, reviewed, schema = restored_example(sql)
        installation = fixture["installation"]
        sql(f"CREATE DATABASE brickvault_restore_earlier TEMPLATE {template}; "
            f"CREATE DATABASE brickvault_restore_later TEMPLATE {template};")
        require(sql(f"\\connect brickvault_restore_earlier\nDELETE FROM inventory_mutation_requests "
                    f"WHERE request_id='{uid(1)}' RETURNING 1;").strip() == b"1")
        require(sql("\\connect brickvault_restore_later\nUPDATE orders SET order_status='shipped', shipped_at='2026-01-03T09:00:00' "
                    "WHERE order_id=16 AND order_status='packed' RETURNING 1;").strip() == b"1")
        # Keep the original two databases intact. In a separate copy, lose a
        # unit cost and move another listing to a new key without changing stock.
        sql("CREATE DATABASE brickvault_restore_reloaded TEMPLATE brickvault_restore_later;")
        require(sql("\\connect brickvault_restore_reloaded\n"
                    "UPDATE inventory_items SET cost_per_unit=NULL,price_per_unit=4.0001 WHERE inventory_id=11 RETURNING 11;"
                    "UPDATE price_history SET old_price=3.7499 WHERE price_history_id=81 RETURNING 81;"
                    "UPDATE inventory_items SET inventory_id=14, price_paid=NULL WHERE inventory_id=12 RETURNING 14;"
                    "UPDATE inventory_locations SET inventory_id=14 WHERE inventory_id=12 RETURNING 33;"
                    "UPDATE sync_queue SET operation='DELETE', "
                    "dispatch_attempt=dispatch_attempt || '{\"operation\":\"DELETE\"}'::jsonb "
                    "WHERE queue_id=10 RETURNING 10;"
                    ).split() == [b"11", b"81", b"14", b"33", b"10"])
        captures = []
        counts = base["row_counts"]
        bags, repair = prepare_figures(sql, template, counts)
        for db, when, expected_counts in (
            ("earlier", "2026-01-02T10:00:00Z", counts | {"public.inventory_mutation_requests": 0}),
            ("later", "2026-01-03T10:00:00Z", counts),
            ("reloaded", "2026-01-04T10:00:00Z", counts),
            ("bags", "2026-01-05T12:00:00Z", bags),
            ("repair", "2026-01-06T12:00:00Z", repair),
        ):
            # These are fixture identifiers, not verified archive files.
            manifest = dict(base, backup_id=db, sha256=digest(["fictional database", db]),
                            row_counts=expected_counts, snapshot_started_at=when)
            header = dict(installation=installation, snapshot=identity(installation)("snapshot", db),
                          captured_at=when, database_sha256=manifest["sha256"],
                          archive_sha256=digest(["fictional archive", db]))
            clients = ClientEvidence(**client_example(header, interrupted=True))
            read = observer(sql, "brickvault_restore_" + db)
            captures.append(capture(read, installation=installation, manifest=manifest,
                                    archive_sha256=header["archive_sha256"], reviewed=reviewed,
                                    reference=schema, clients=clients))
        _verify_record_changes(sql, captures)
    return captures


def _verify_record_changes(sql, captures):
    names = ("earlier", "later", "reloaded")

    def compare(index, source, key):
        before, first = captures[index]
        after, second = captures[index+1]
        result = compare_record(before, after, earlier_options=first, later_options=second,
                                read_earlier=observer(sql, "brickvault_restore_" + names[index]),
                                read_later=observer(sql, "brickvault_restore_" + names[index+1]),
                                source=source, key=(key,))
        require(result["source"] == source and result["inputs"] == [first["capture_sha256"], second["capture_sha256"]])
        require(not any(result[k] for k in ("replay_allowed", "publish_allowed", "promotion_allowed", "opening_allowed")))
        return result["status"]

    require(compare(0, "inventory_mutation_requests", uid(1)) == "added")
    require(compare(0, "orders", "16") == "changed")
    require(compare(0, "orders", "15") == "unchanged")
    require(compare(1, "inventory_items", "12") == "removed")
    expect_rejection(lambda: compare(0, "orders", "98765"))
    print("Private record comparison verified addition, change, retention and removal by original key.")


def _compare(earlier, later):
    before, first = earlier
    after, second = later
    expect_rejection(lambda: opening_plan(before, **(first | dict(clients=second["clients"]))))
    expect_rejection(lambda: opening_plan(after, **(second | dict(clients=first["clients"]))))
    report = compare_snapshots(before, after, earlier_options=first, later_options=second)
    require(report["inputs"] == [first["capture_sha256"], second["capture_sha256"]])
    require(not report["promotion_allowed"] and not report["publish_allowed"])
    require(report["lots"] == report["placements"] == dict(before=5, after=5, new_packed_units=0,
                                                            excess=0, short=0, unresolved_keys=0))
    require(not report["lot_evidence_changes"] and not report["listing_binding_changes"])
    require(not report["operation_evidence_changes"])
    changes = {k: v for k, v in report["streams"].items() if v["added"] or v["removed"] or v["changed"]}
    require(changes == {
        "client_inventory": dict(added=0, removed=0, changed=1, retained=1),
        "inventory_mutation_requests": dict(added=1, removed=0, changed=0, retained=0),
        "orders": dict(added=0, removed=0, changed=1, retained=4),
    })
    archive = report["archive_inventory"]
    require(archive["tables"] == len(decode(before)["archive_roots"]))
    require(archive["changed"] == [dict(stream="inventory_mutation_requests", kind="projected", before=0, after=1),
                                   dict(stream="orders", kind="projected", before=4, after=4)])
    options = dict(earlier_options=first, later_options=second)
    comparison = (encode(report) + "\n").encode()
    summary = reconciliation_report(before, after, comparison=comparison, **options)
    register = review_register(before, after, comparison=comparison, report=(encode(summary) + "\n").encode(), **options)
    require(register["outcome"] == "hold" and register["counts"]["archive"] == 2)
    require(register["counts"]["exception"] == sum(sum(summary[s]["exception_counts"].values())
                                                   for s in ("earlier", "later")))
    require([c["side"] for c in register["cases"] if c.get("reason") == "pending_client_request"] ==
            ["earlier", "earlier", "later", "later"])
    require(all(c["status"] == "pending" and c["owner"] is None for c in register["cases"]))
    require(report["streams"]["client_workbench"]["retained"] == 1)
    require(set(report["review"]) == {"earlier_exceptions", "later_exceptions",
                                      "earlier_fenced_lines", "later_fenced_lines", "figure_custody"})
    require(report["asking_prices"]["controls"]["review_lots"] == 0)
    require(report["asking_prices"]["controls"]["history_transitions"] == {"unchanged": 1})
    require(report["review"]["figure_custody"] == 1)
    figures = report["figure_custody"]["controls"]
    require(figures["transitions"] == {"unchanged_hold": 1})
    require(figures["changed_fields"]["intake_receipt"] == 1)
    figure, = [r for r in register["cases"] if r["kind"] == "figure"]
    require(figure["transition"] == "unchanged_hold" and "intake_receipt" in figure["changed_fields"])
    require(figure["before"]["intake_receipt"] != figure["after"]["intake_receipt"])
    require(register["counts"]["ask"] == 0)
    return register


def _check_reload(later, reloaded):
    before, first = later
    after, second = reloaded
    report = compare_snapshots(before, after, earlier_options=first, later_options=second)
    identify = identity(decode(before)["installation"])
    require(report["lots"]["before"] == report["lots"]["after"] == 5)
    require(report["lots"]["new_packed_units"] == report["placements"]["new_packed_units"] == 0)
    require(report["review"]["changed_cost_per_unit"] == report["review"]["changed_listing_bindings"] == 1)
    asks = report["asking_prices"]
    require(report["review"]["asking_prices"] == 1 and asks["currency"] is None)
    require(asks["controls"]["transitions"] == {"changed": 1, "unchanged": 1, "added": 1, "removed": 1})
    require(asks["controls"]["history_transitions"] == {"changed": 1})
    row, = (r for r in asks["rows"] if r["lot"] == identify("inventory_items", 11))
    require(row["earlier"]["price_per_unit"] == "4.0000" and row["later"]["price_per_unit"] == "4.0001")
    history, = row["later"]["history"]
    require(history["source"] == identify("price_history", 81) and history["changed_fields"] == ["old_price"])
    require(history["old_price"] == "3.7499" and history["new_price"] == "4.0000")
    require(not asks["publish_allowed"] and not asks["posting_allowed"])
    operation, = report["operation_evidence_changes"]
    require(report["review"]["changed_sync_queue"] == 1 and operation["source"] == identify("sync_queue", 10))
    require(operation["changed_fields"] == ["queued_action", "action"])
    require(operation["before"]["action"] == "UPDATE" and operation["after"]["action"] == "DELETE")
    change, = report["lot_evidence_changes"]
    require(change["lot"] == identify("inventory_items", 11) and not change["identity_changed"])
    require(change["before"]["cost_per_unit"] == "1.2320" and change["after"]["cost_per_unit"] is None)
    binding, = report["listing_binding_changes"]
    require(binding["listing"] == identify(CACHE, 1012))
    old, = binding["before"]
    new, = binding["after"]
    require(old["lot"] == identify("inventory_items", 12) and old["price_paid"] == "2.00")
    require(new["lot"] == identify("inventory_items", 14) and new["price_paid"] is None)
    require(not report["promotion_allowed"] and not report["publish_allowed"])

    comparison = (encode(report) + "\n").encode()
    options = dict(earlier_options=first, later_options=second, comparison=comparison)
    summary = reconciliation_report(before, after, **options)
    reviewed = review_register(before, after, report=(encode(summary) + "\n").encode(), **options)
    require(reviewed["outcome"] == "hold" and not reviewed["replay_allowed"])
    for kind, key, evidence in (("operation", "source", operation), ("lot_evidence", "lot", change),
                                ("binding", "listing", binding)):
        case, = [r for r in reviewed["cases"] if r["kind"] == kind]
        require(case["side"] == "pair" and case["index"] == 0 and case["source"] == evidence[key])
        require(case["status"] == "pending" and case["before"] == evidence["before"] and
                case["after"] == evidence["after"])
    one_side = [r for r in reviewed["cases"] if r["kind"] == "presence"]
    require(len(one_side) == summary["changes"]["presence"]["total"] == 2)
    require({(r["source"], r["transition"]) for r in one_side} == {(old["lot"], "removed"), (new["lot"], "added")})
    for case in one_side:
        original = report["presence"]["rows"][case["index"]]
        require(case["status"] == "pending" and all(case[key] == value for key, value in original.items()))
    print("Both one-sided lot records matched the reload without transferring cost.")
    ask, = [r for r in reviewed["cases"] if r["kind"] == "ask"]
    require(ask["source"] == row["lot"] and ask["after"]["history"] == [history])
    require(ask["before"]["price_per_unit"] == "4.0000" and ask["after"]["price_per_unit"] == "4.0001")
    require(ask["currency"] is None)
    print("Pending cases matched the changed operation, lost cost and reassigned listing.")
    print("The register matched changed asking price history and the separate figure receipt check.")

    # An external observation can corroborate the old rate without changing
    # the missing opening cost or identifying the receipt for these units.
    original, current = decode(before), decode(after)
    item = dict(listing=999, item_type="PART", item_no="Fiction-1", color_id=2, condition="U", quantity=3)
    proof = dict(format="listing-costs-1", installation=current["installation"], input_sha256=second["capture_sha256"],
                 archive_sha256=current["archive_sha256"], prior_archive_sha256=original["archive_sha256"],
                 response_sha256=digest("fictional reply"), prior_at=original["captured_at"],
                 observed_at="2026-01-04T08:00:00Z", prior=[dict(item, unit_cost=change["before"]["cost_per_unit"])],
                 observed=[dict(item, unit_cost="1.2320")])
    register = dict(register=encode(proof).encode(), expected_sha256=digest(proof))
    expect_rejection(lambda: listing_cost_report(before, **register, **first))
    result = listing_cost_report(after, **register, **second)
    row, = result["rows"]
    require(row["lot"] == change["lot"] and row["outcome"] == "agree" and not row["reasons"])
    require(not result["posting_allowed"] and not result["receipt_continuity_verified"])
    require(result["controls"] == dict(unknown_units=5, excluded_nonpart_units=2, outcomes={"agree": 1}))


def _check_register(query, index, register):
    side = ("earlier", "later")[index]
    scope = register["scope"]
    cases = [r for r in register["cases"] if r["side"] == side]
    require(decode(query("""
        SELECT json_build_array(input_sha256, plan_sha256) FROM brickvault.opening_runs
    """)) == [scope["inputs"][index], scope["plans"][index]])
    require(decode(query("""
        SELECT json_agg(json_build_array(n - 1, item->>'source', coalesce(s.stream, item->>'stream'),
                                         item->>'reason') ORDER BY n)
        FROM brickvault.opening_runs r
        CROSS JOIN LATERAL jsonb_array_elements(r.exceptions) WITH ORDINALITY e(item, n)
        LEFT JOIN brickvault.opening_sources s ON s.run_id=r.run_id AND s.source::text=item->>'source'
    """)) == [[r["index"], r["source"], r["stream"], r["reason"]] for r in cases if r["kind"] == "exception"])
    # Read the amounts as text so four-place values survive the JSON round trip.
    require(decode(query("""
        SELECT json_agg(json_build_array(line_id, order_id, lot, reasons, ordered, reserved, picked, uncovered,
                                         bridge, historical, line_total::text) ORDER BY line_id)
        FROM brickvault.opening_lines WHERE jsonb_array_length(reasons)>0
    """)) == sorted([r["source"], r["order"], r["lot"], r["reasons"], r["ordered"], r["reserved"], r["picked"],
                     r["uncovered"], r["bridge"], r["historical"], r["line_total"]]
                    for r in cases if r["kind"] == "line"))


def _check_persisted(lab, db, index, options, data, register):
    def query(statement):
        return lab.sql(statement, db, "bv_migrator")

    _check_register(query, index, register)

    # Match each candidate to the right historical source and each command
    # to the slot on the retained workstation receipt, using persisted keys.
    rows = decode(query("""
        SELECT json_agg(json_build_array(c.stream, c.original_key, c.source, c.disposition, c.fact->>'reason',
                          s.stream, s.original_key, c.fact->>'request', c.fact->>'candidate_receipt',
                          s.disposition) ORDER BY c.stream)
        FROM brickvault.opening_sources c
        LEFT JOIN brickvault.opening_sources s ON s.run_id=c.run_id AND s.source::text=c.fact->>'candidate_receipt'
        WHERE c.stream IN ('client_inventory','client_workbench')
    """))
    require(len(rows) == 2)
    identify = identity(uid(100))
    for row, name, request, server in (
        (rows[0], "client_inventory", uid(1), "inventory_mutation_requests"),
        (rows[1], "client_workbench", uid(4), "inventory_workbench_operations"),
    ):
        journal = EXPECTED_JOURNALS[name]
        linked = index == 1 or name == "client_workbench"
        require(row == [name, journal, identify(name, journal), "fenced", "pending_client_request",
                        server if linked else None, request if linked else None, identify("client_request", request),
                        identify(server, request) if linked else None, "historical" if linked else None])
    header = decode(query("""
        SELECT json_build_object('fingerprint',input_sha256,'coverage',evidence->'workstations',
                                 'reference',evidence->>'reference_sha256','schema',evidence->'schema_reference',
                                 'digest',evidence->>'client_sha256','snapshot',snapshot)
        FROM brickvault.opening_runs WHERE NOT publish_allowed
    """))
    stored = query("""
        SELECT evidence->>'archive_inventory_sha256' FROM brickvault.opening_runs
        WHERE NOT publish_allowed AND NOT evidence ? 'archive_roots'
    """)
    require(stored == digest(decode(data)["archive_roots"]))
    coverage = header["coverage"]
    reference = options["reference"]
    require(header["reference"] == reference.checksum)
    require(header["schema"] == dict(server_major=reference.server_major, release_sha256=reference.release_sha256,
                                     reviewed_sha256=reference.reviewed_sha256))
    require(header["fingerprint"] == options["capture_sha256"] and header["digest"] == digest(coverage))
    require(query("""
        SELECT (evidence->>'probe_sha256') = (evidence->'probe'->>'sha256')
        FROM brickvault.opening_runs
    """) == "t")
    require(header["snapshot"] == coverage["snapshot"] == identify("snapshot", ("earlier", "later")[index]))
    require(coverage["replay_allowed"] is False)
    require(decode(query("""
        SELECT json_build_array(q.fact->'action', q.fact->'queued_action', q.fact->'target',
                                q.fact->'attempt_remote_lot', q.fact->'attempts', q.fact->'has_remote_result',
                                a.fact->'has_local_snapshot', a.fact->'has_remote_snapshot')
        FROM brickvault.opening_sources q
        JOIN brickvault.opening_sources a ON a.run_id=q.run_id AND a.fact->>'queue'=q.source::text
        WHERE q.stream='sync_queue' AND a.stream='inventory_sync_acknowledgements'
    """)) == ["UPDATE", "UPDATE", identify("inventory_items", 11), "999", 1, True, True, True])
    slots = [s for p in coverage["profiles"] for s in p["slots"].values()]
    require(len(slots) == 3 and EXPECTED_JOURNALS in slots)
    require(slots.count(dict.fromkeys(EXPECTED_JOURNALS)) == 2)
    require(query("""
        SELECT f.fact->>'disposition', coalesce(r.fact->>'reason','missing')
        FROM brickvault.opening_sources f
        LEFT JOIN brickvault.opening_sources r ON r.run_id=f.run_id AND r.source::text=f.fact->>'intake'
        WHERE f.stream='pending_minifigures'
    """) == "held_for_repair|" + ("missing", "local_mutation_receipt")[index])
    require(query("""
        SELECT l.bridge,l.historical,o.disposition,tracking.disposition,tracking.fact->>'reason',
               l.reasons ? 'unresolved_dispatch'
        FROM brickvault.opening_lines l
        JOIN brickvault.opening_orders o USING (run_id,order_id)
        JOIN brickvault.opening_sources line ON line.run_id=l.run_id AND line.source=l.line_id
        JOIN brickvault.opening_sources tracking ON tracking.run_id=l.run_id
            AND tracking.fact->>'target'=o.order_id::text
        WHERE line.stream='order_items' AND line.original_key='62'
          AND tracking.stream='order_fulfillment_steps' AND tracking.fact->>'action'='TRACKING'
          AND tracking.fact->>'state'='IN_PROGRESS' AND tracking.fact->>'has_remote_result'='false'
          AND tracking.fact->>'has_completion_time'='false'
    """) == ("1|0|packed_bridge", "0|1|shipment_history")[index] + "|fenced|unresolved_dispatch|t")
    # Read every typed position and claim back through its original source
    # keys. Equal totals can hide a hold moved between two bins on both dates.
    require(decode(query("""
        SELECT json_agg(json_build_array(s.original_key, lot.original_key, bin.original_key, bin.fact->>'code',
                         p.quantity, p.extended_cost::text, p.paid_value::text) ORDER BY s.original_key)
        FROM brickvault.opening_positions p
        LEFT JOIN brickvault.opening_sources s
          ON s.run_id=p.run_id AND s.source=p.placement AND s.stream='inventory_locations'
        LEFT JOIN brickvault.opening_sources lot
          ON lot.run_id=p.run_id AND lot.source=p.lot AND lot.stream='inventory_items'
        LEFT JOIN brickvault.opening_sources bin
          ON bin.run_id=p.run_id AND bin.source=p.location_id AND bin.stream='locations'
    """)) == [
        ["31", "11", "21", "A-01", 2, "2.4640", "2.46"],
        ["32", "11", "22", "A-02", 1, "1.2320", "1.23"],
        ["33", "12", "22", "A-02", 1, None, "2.00"],
        ["34", "13", "22", "A-02", 1, None, "2.00"],
    ])
    require(decode(query("""
        SELECT json_agg(json_build_array(s.stream, s.original_key, line.original_key, place.original_key,
                         c.quantity, c.picked) ORDER BY s.original_key)
        FROM brickvault.opening_claims c
        LEFT JOIN brickvault.opening_sources s ON s.run_id=c.run_id AND s.source=c.claim_id
        LEFT JOIN brickvault.opening_sources line
          ON line.run_id=c.run_id AND line.source=c.line_id AND line.stream='order_items'
        LEFT JOIN brickvault.opening_sources place
          ON place.run_id=c.run_id AND place.source=c.placement AND place.stream='inventory_locations'
    """)) == [
        ["reserved_inventory", "41", None, "31", 1, 0],
        ["order_item_allocations", "71", "61", "31", 1, 0],
    ])


def _qualify(earlier, later):
    from case_decisions import decision_template
    from count_sheet import count_sheet
    from hashlib import sha256
    from opening_costs import OpeningDecision, proposed_decision
    from physical_evidence import physical_worksheet
    from qualification import qualify_pair
    from qualification_sheet import qualification_sheet

    # These values belong only to the two generated database fixtures.
    release = "a" * 40
    plan = opening_plan(later[0], **later[1])
    terms = proposed_decision(plan, scope="all_listed", unit_cost="0.001")
    cost = OpeningDecision(data=terms, expected_sha256=sha256(terms).hexdigest())
    sheet = physical_worksheet(plan, release=release)
    at = "2026-01-03T11:00:00Z"
    observations = [dict(sheet[0], witness_id=uid(450), evidence_id=uid(451), observed_at=at, counted_units=0)]
    # Two copies of the same set occupy one bin. Swap the observed contents:
    # both quantities still match and neither lot should silently clear.
    sets = {r["identity"]["inventory_key"]: r for r in sheet if r["identity"]["item_type"] == "SET"}
    require(sets.keys() == {"12", "13"} and sets["12"]["location_id"] == sets["13"]["location_id"])
    for key, actual, identifier in (("12", False, 452), ("13", True, 453)):
        item = sets[key]["identity"]
        require(item["item_no"] == "Sample-2" and item["has_box"] is not actual
                and item["has_instructions"] is not actual)
        group = dict(units=1, condition="U", set_subcondition="C", has_box=actual, has_instructions=actual)
        observations.append(dict(sets[key], witness_id=uid(450), evidence_id=uid(identifier), observed_at=at,
                                 counted_units=1, inspected_sets=[group]))
    options = dict(release=release, opening_cost=cost, observations=observations, decisions=[], as_of=at)
    expect_rejection(lambda: qualify_pair(later, earlier, **options))
    expect_rejection(lambda: qualify_pair(earlier, earlier, **options))
    result = qualify_pair(earlier, later, **options)
    summary, book = result["summary"], result["register"]
    require(summary["outcome"] == "hold" and summary["cutover_allowed"] is False)
    require(summary["archive_tables_checked"] == len(decode(later[0])["archive_roots"]))
    require(summary["case_count"] == summary["decision_counts"]["pending"] == len(book["cases"]) > 0)
    require(decision_template(book, book["cases"][0]["case_id"], release=release)["register_sha256"]
            == result["decisions"]["register_sha256"])
    require("opening_cost" not in result["ledgers"]["earlier"])
    require(result["ledgers"]["later"]["opening_cost"]["decision_sha256"] == cost.expected_sha256)
    controls = summary["physical_controls"]
    require(controls["counted_positions"] == 3 and controls["unknown_units"] > 0)
    require(controls["set_units_different"] == 2 and controls["set_units_matched"] == controls["set_units_unknown"] == 0)
    # Unbound purchase lines keep the whole opening under custody review.
    # We can inspect the copies without clearing a single unit for custody.
    require(any(r["lot"] is None and "purchase_review" in r["reasons"] for r in plan["lines"]))
    require(controls["counted_units"] == controls["uncompared_units"] == 2)
    require(controls["unknown_units"] == controls["recorded_units"] == 5)
    require(controls["witnessed_units"] == controls["mismatched_positions"] == controls["excess_units"] == 0)
    issues = {r["source"]: r for r in book["cases"] if r["kind"] == "bin_count"}
    require(issues.keys() == {uid(451), uid(452), uid(453)})
    for observation in observations[1:]:
        case = issues[observation["evidence_id"]]
        require(case["observation"] == observation and case["reasons"] == ["custody_review", "set_contents_differ"])
        require(case["position"]["counted_units"] == case["position"]["recorded_units"] == 1)
    discrepancy = issues[uid(451)]
    # This lot already has disputed custody. A witnessed zero is a review,
    # never proof that the build hold and the buyer's piece are both lost.
    require(discrepancy["observation"] == observations[0] and discrepancy["reasons"] == ["custody_review"])
    position = discrepancy["position"]
    require((position["counted_units"], position["unknown_units"], position["customer_units"],
             position["build_units"], position["shortage_units"]) == (0, 2, 1, 1, 0))
    require(summary["physical_controls"]["shortage_units"] == 0)
    require(result["worksheet"] == sheet and digest(summary) == result["evidence_sha256"])
    html = count_sheet(sheet, release=release, plan_sha256=summary["scope"]["plans"][1])
    require(all(html.count(row["position_id"]) == 1 for row in sheet))
    review = qualification_sheet(result, expected_sha256=result["evidence_sha256"])
    require("Cutover on hold" in review and "3 of 4 positions" in review and
            "USD 0.005" in review and "example.invalid" not in review)
    require(all(review.count(row["case_id"]) == 1 for row in book["cases"]))
    require(review.count("Different (box, instructions)") == 2 and "2 differed · 0 unverified" in review)
    require("Bin count · 3" in review and "Check custody first" in review and observations[0]["evidence_id"] in review)
    expect_rejection(lambda: qualification_sheet(result, expected_sha256="0" * 64))
    for key in summary["artifact_sha256"]:
        expect_rejection(lambda: qualification_sheet(result | {key: None}, expected_sha256=result["evidence_sha256"]))
    for side in ("earlier", "later"):
        require(result["ledgers"][side]["independent_databases"] == 2)
        for stream in ("client_inventory", "client_workbench"):
            item, = [r for r in result["operations"][side] if r["stream"] == stream]
            require(item["disposition"] == "fenced")
    print("Paired qualification reconciled four ledgers, disputed custody and two sets with swapped contents.")
    return result


def verify_pair(lab, reject_write):
    earlier, later, reloaded, bags, repair = _captures()
    verify_figures(lab, bags, repair)
    register = _compare(earlier, later)
    _check_reload(later, reloaded)
    _qualify(earlier, later)
    pair = (earlier, later)
    for index, (data, options) in enumerate(pair):
        db = ("bv_m2_opening_earlier", "bv_m2_opening_later")[index]
        lab.create_db(db)
        lab.migrate(db)
        lab.grants(db)
        result = _apply(lab, db, opening_plan(data, **options))
        require(result == _apply(lab, db, opening_plan(data, **options)))
        require(result["rows"]["sources"] == 43 + index)
        require(result["exception_counts"].get("missing_figure_receipt", 0) == 1 - index)
        require(result["exception_counts"]["verify_awaiting_parts_custody"] == 1)
        require(result["exception_counts"]["pending_client_request"] == 2)
        require(result["controls"]["active_build_units"] == result["custody"]["reserved"] == 1)
        if index == 0:
            later, evidence = pair[1]
            replacement = opening_plan(later, **evidence)
            reject_write(lambda: _apply(lab, db, replacement))
            require(result == _apply(lab, db, opening_plan(data, **options)))
        _check_persisted(lab, db, index, options, data, register)
    print("Review register matched both ledgers with separate pending client requests and archive changes.")
    print("Paired SQL captures verified in separate V2 ledgers. Both commands and uncertain tracking remained "
          "fenced. The later receipt and shipment caused no second debit. A separate reload exposed lost costs, changed listing keys and an edited asking price history.")
