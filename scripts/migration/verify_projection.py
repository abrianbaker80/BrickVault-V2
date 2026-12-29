"""Exercise the restricted reader against a fictional SQL projection."""

from hashlib import sha256
from pathlib import Path

from client_evidence import ClientEvidence
from client_example import client_example
from database_audit import audit
from examples import history_and_pending, uid
from exposure import exposure_report
from isolated import DECIMALS, EVIDENCE, _column, capture
from schema_reference import SchemaReference, build_reference
from purchase_example import purchase_example
from purchases import purchase_report
from snapshot import FIELDS, decode, digest, encode, identity, rehearse
from source_map import CLIENTS, SOURCES
from values import require
from verify_archive_evidence import verify_archive_evidence
from verify_exposure import verify_exposure

EXPECTED_JOURNALS = {
    "client_inventory": "058666af-bacd-5e8e-85e1-8df27012c807",
    "client_workbench": "ebf8897e-d8bc-5aef-8e77-567962bcfd17",
}


def _source(rows):
    result = []
    for row in rows:
        item = dict(row)
        for field, column in EVIDENCE.items():
            if field in item:
                present = item.pop(field)
                item[column] = {"evidence": True} if present else None
        if "attempt_operation" in item:
            item["dispatch_attempt"] = dict(operation=item.pop("attempt_operation"),
                                            inventory_id=item.pop("attempt_inventory_id"))
        result.append(item)
    return result


def _type(name, rows, field):
    # Empty relations and nullable parent IDs still need matching key types.
    if name in ("category_packing_ratios", "category_height_rules") and field == "category_id":
        return "integer"
    if name in ("location_color_preferences", "location_part_color_locks", "location_code_aliases",
                "locations") and field.endswith("_id"):
        return "bigint"
    # The base example contains only a held figure. Its nullable completion
    # columns still have types, and completed_at is an instant, not a flag.
    if name == "pending_minifigures":
        if field in ("inventory_id", "original_inventory_id"):
            return "bigint"
        if field == "completed_at":
            return "timestamptz"
    if name == "order_item_shortages" and field in ("shortage_id", "order_id", "order_item_id"):
        return "bigint"
    if field.endswith('_qty') or field.startswith('quantity'):
        return 'bigint'
    if field in DECIMALS:
        return "numeric"
    if field in EVIDENCE.values():
        return "jsonb"
    value = next((r[field] for r in rows if r[field] is not None), None)
    return {bool: "boolean", int: "bigint"}.get(type(value), "text")


def _verify_history_and_pending(logical):
    # Specify outcomes independently of the example and SQL translation paths.
    ids = {(r["stream"], r["key"]): r["source"] for r in logical["crosswalk"]}
    lots = {key: ids["inventory_items", key] for key in (11, 12, 13)}
    pricing, work = logical["pricing"], logical["prior_work"]
    rows = {r["source"]: r for r in pricing["rows"] + work["rows"]}

    def check(stream, key, disposition, **fields):
        row = rows[ids[stream, key]]
        require(row["stream"] == stream and row["disposition"] == disposition)
        require(encode({k: row[k] for k in fields}) == encode(fields))

    check("price_history", 81, "historical", lot=lots[11], old_price="3.7500", new_price="4.0000", currency=None)
    check("smart_pricing_history", 82, "fenced", matching_lots=1, recommended_price="4.2500",
          previous_recommended_price="4.1250", review_status="pending")
    check("bricklink_store_inventory_cache", 999, "fenced", lot=lots[11], quantity=2, recorded_quantity=3)
    for key in (12, 13):
        check("bricklink_store_inventory_cache", 1000 + key, "historical", lot=lots[key], quantity=1,
              recorded_quantity=1)
    check("inventory_workbench_operation_rows", 83, "historical", target=lots[11],
          operation=ids["inventory_workbench_operations", uid(4)], success=True, has_sync_result=False)
    check("inventory_repricing_jobs", uid(8), "historical", status="completed", processed_items=3,
          succeeded_items=2, skipped_items=1, has_terminal_result=True, has_completed_at=True)
    check("bricklink_notification_events", 84, "fenced", processing_status="received")
    check("bricklink_notification_events", 85, "historical", processing_status="processed")
    require(pricing["controls"]["fenced_rows"] == 2)
    require(work["controls"]["fenced"] == 1 and work["controls"]["historical"] == 3)


def _verify_purchases(logical, report):
    ids = {(r["stream"], r["key"]): r["source"] for r in logical["crosswalk"]}
    require(encode(report["controls"]) == encode(dict(orders=2, lines=3, ordered_units=6,
                                                      lot_references=1, without_remote_line=1,
                                                      unclassified_lines=0)))
    require(report["review"] and not report["unclassified_lines"])
    require(not any(report[k] for k in ("promotion_allowed", "publish_allowed", "posting_allowed", "opening_allowed")))
    orders = {r["order"]: r for r in report["orders"]}
    require(len(orders) == len(report["orders"]) == 2)
    received, cancelled = (orders[ids["orders", key]] for key in (18, 19))
    fields = ("remote_order", "status", "recorded_total", "shipping", "merchandise", "difference", "currency")
    require(tuple(received[k] for k in fields) == ("504", "received", "11.33", "2.50", "8.8285", "0.0015", None))
    require(tuple(cancelled[k] for k in fields) == ("505", "cancelled", "1.50", "0.00", "1.5000", "0.0000", None))
    require("unexplained_amount" in received["reasons"] and "unexplained_amount" not in cancelled["reasons"])

    def check_lines(order, expected):
        fields = ("remote_line", "remote_lot", "lot_reference", "quantity", "unit_price", "extended", "receipt")
        observed = {line["line"]: [line[k] for k in fields] for line in order["lines"]}
        require(len(observed) == len(order["lines"]))
        require(encode(observed) == encode({ids["order_items", k]: v for k, v in expected.items()}))

    check_lines(received, {
        64: ("601", "999", ids["inventory_items", 11], 3, "1.2345", "3.7035", None),
        65: (None, "1021", None, 1, "5.1250", "5.1250", None),
    })
    check_lines(cancelled, {66: ("602", "1022", None, 2, "0.7500", "1.5000", None)})
    print("Fictional purchase projection preserved line references, exact differences and cancelled history.")


def _verify_audit(sql, db, read, manifest, reviewed, captured, schema):
    report = audit(read, manifest=manifest, reviewed=reviewed)
    require(report["schema_sha256"] == schema)
    require(report["migration_sha256"] == captured["migration_sha256"])
    require(report["counts"] == {k: v["count"] for k, v in captured["sources"].items() if k not in CLIENTS})
    require(report["projected_sha256"] == {k: v["checksum"] for k, v in captured["sources"].items()
                                          if k in FIELDS and k not in CLIENTS})
    require(report["money_sha256"] == digest(captured["controls"]["money"]))
    for group in ("stock", "custody"):
        require(report[group] == captured["controls"][group])
    require(report["missing_journals"] == sorted(CLIENTS))
    require(not any(report[key] for key in ("schema_approved", "opening_allowed", "promotion_allowed", "publish_allowed")))

    def rejected(reader):
        try:
            audit(reader, manifest=manifest, reviewed=reviewed)
        except ValueError:
            return
        raise AssertionError("unexpected database audit acceptance")

    # The old price already passed the independent SQL control. A row count
    # and a second schema probe alone would miss this edit.
    changed = False

    def drifting(query):
        nonlocal changed
        answer = read(query)
        if "lot_cost_and_price" in query and not changed:
            updated = sql(f"\\connect {db}\nUPDATE inventory_items SET price_per_unit=9.5 "
                          "WHERE inventory_id=11 AND price_per_unit<>9.5 RETURNING 1;")
            if updated.strip() != b"1":
                raise AssertionError("expected a single fictional price change")
            changed = True
        return answer

    rejected(drifting)
    require(changed)

    def denied(query):
        answer = read(query)
        if answer:
            raise AssertionError("query executed under an elevated reader")
        return answer

    sql("GRANT pg_read_server_files TO exercise_reader;")
    rejected(denied)
    sql("REVOKE pg_read_server_files FROM exercise_reader;")
    # A role available via SET ROLE is dangerous even without inheritance.
    sql(f"\\connect {db}\nCREATE ROLE price_editor; GRANT UPDATE(price_per_unit) ON inventory_items TO price_editor;"
        "GRANT price_editor TO exercise_reader WITH INHERIT FALSE;")
    rejected(denied)
    print("Database-only audit matched the fictional capture and rejected drift, server roles and column writes.")


def observer(sql, db):
    def read(query):
        return sql(f"\\connect {db}\nSET SESSION AUTHORIZATION exercise_reader; SET TIME ZONE 'UTC'; "
                   "SET default_transaction_read_only=on;\n" + query).decode("utf-8").strip()

    return read


def _reference(sql, release, reviewed):
    # A separate, fixed schema. Do not derive these columns from the fixture
    # rows, the observation, or another copy of the database being verified.
    ddl = Path(__file__).with_name("reference_example.sql").read_text(encoding="utf-8")
    require(sha256(ddl.encode()).hexdigest() == release["setup.sql"])
    sql("CREATE DATABASE brickvault_reference_example;")
    sql("\\connect brickvault_reference_example\n" + ddl +
        "\nGRANT USAGE ON SCHEMA public TO exercise_reader;"
        "GRANT SELECT ON ALL TABLES IN SCHEMA public TO exercise_reader;")
    data = build_reference(observer(sql, "brickvault_reference_example"), release=release, reviewed=reviewed)
    return SchemaReference(data, expected_sha256=sha256(data).hexdigest(), release=release, reviewed=reviewed)


def restored_example(sql):
    """Create a fictional source in a fresh disposable cluster with its own reader."""
    fixture = purchase_example(interrupted=True)
    # Fixed expected keys for the two persisted commands. All other facts
    # including request IDs and protocol are specified by the original example.
    for stream, journal_id in EXPECTED_JOURNALS.items():
        source = fixture["sources"][stream]
        source["rows"][0]["journal_id"] = journal_id
        source["checksum"] = digest(source["rows"])
    for name, rows in history_and_pending().items():
        fixture["sources"][name].update(rows=rows, count=len(rows), checksum=digest(rows))
    checksum = "523ffffef426287b924c34b636c8019e63cc66e5479d7f299da4fce098d37034"
    reviewed = {"setup.sql": [checksum]}
    db = "brickvault_restore_example"
    sql(f"CREATE DATABASE {db}; CREATE ROLE exercise_reader;")
    reference = _reference(sql, {"setup.sql": checksum}, reviewed)
    statements = [f"\\connect {db}"]
    counts = {}
    for name, spec in SOURCES.items():
        if name in CLIENTS or name == "schema_baselines":
            continue
        if name == "schema_migrations":
            statements.append("CREATE TABLE schema_migrations (migration_id text PRIMARY KEY, "
                              "success boolean, checksum_sha256 text);"
                              f"INSERT INTO schema_migrations VALUES ('setup.sql',true,'{checksum}');")
            counts["public." + name] = 1
            continue
        typed = _source(fixture["sources"][name].get("rows", []))
        if name == "locations":
            for row in typed:
                row["location_name"] = "Shelf & " + row["location_code"]
        counts["public." + name] = len(typed)
        if typed:
            keys = typed[0].keys()
        else:
            keys = dict.fromkeys(EVIDENCE.get(k, k) for k in FIELDS.get(name, spec.key)
                                 if k not in ("attempt_operation", "attempt_inventory_id"))
        columns = ", ".join(f"{field} {_type(name, typed, field)}" for field in keys)
        statements.append(f"CREATE TABLE {name} ({columns}, PRIMARY KEY ({', '.join(spec.key)}));")
        if typed:
            # Only code-owned examples are used to construct this fixture.
            statements.append(f"INSERT INTO {name} SELECT * FROM jsonb_populate_recordset("
                              f"NULL::{name}, $fixture$" + encode(typed) + "$fixture$);")
    # Extra fictional storage fields belong to the full-record archive.
    # The independently pinned reference describes the expected result.
    statements.append("""
        ALTER TABLE parts ADD category_id integer, ADD dimensions_length_mm real,
            ADD dimensions_width_mm real, ADD dimensions_height_mm real;
        ALTER TABLE locations ADD location_type text, ADD full_path text, ADD notes text,
            ADD sort_order integer, ADD dimensions_length_mm real, ADD dimensions_width_mm real,
            ADD dimensions_height_mm real, ADD capacity_quantity integer, ADD max_skus integer,
            ADD accepts_parts boolean, ADD accepts_minifigs boolean, ADD accepts_sets boolean,
            ADD allow_new boolean, ADD allow_used boolean, ADD allow_color_mixing_override boolean,
            ADD allow_part_mixing_override boolean;
        ALTER TABLE category_packing_ratios ADD packing_efficiency real, ADD packing_efficiency_loose real;
        ALTER TABLE category_height_rules ADD height_type text;
        ALTER TABLE location_code_aliases ADD location_id bigint, ADD alias_code text,
            ADD retired_at timestamptz, ADD expires_at timestamptz;
        ALTER TABLE location_color_preferences ADD preference_type text;
        ALTER TABLE location_part_color_locks ADD part_num text, ADD color_id bigint;
        ALTER TABLE app_settings ADD setting_value text;
        UPDATE locations SET location_type='bin', full_path=location_name, sort_order=10, accepts_parts=true,
            accepts_minifigs=false, accepts_sets=false, allow_new=true, allow_used=true, max_skus=3,
            allow_part_mixing_override=false, notes='private-example-notes';
    """)
    statements.append("GRANT USAGE ON SCHEMA public TO exercise_reader;"
                      "GRANT SELECT ON ALL TABLES IN SCHEMA public TO exercise_reader;")
    sql("\n".join(statements))

    manifest = dict(format_version=1, backup_id="example", archive_verified=True, sha256=digest("database"),
                    row_counts=counts, snapshot_started_at=fixture["captured_at"])
    return fixture, db, manifest, reviewed, reference


def _reject_shared_drift(sql, db, options):
    # Give both copies the same extra column. Identical snapshots and intact
    # source counts must not be allowed to validate each other's definitions.
    from verify_postgres import expect_rejection

    observed = []
    for name in ("brickvault_restore_drift_a", "brickvault_restore_drift_b"):
        sql(f"CREATE DATABASE {name} TEMPLATE {db};")
        sql(f"\\connect {name}\nALTER TABLE orders ADD COLUMN unwanted text;")
        read = observer(sql, name)

        def checked(query):
            if "row_to_json(item)" in query or "lot_cost_and_price" in query:
                raise AssertionError("projected business data before verifying schema")
            result = read(query)
            if "REPEATABLE READ" in query:
                # The first line identifies the session's database, which
                # must differ even when the probe bodies are identical.
                observed.append(result.partition("\n")[::2])
            return result

        expect_rejection(lambda: capture(checked, **options))
    require(len(observed) == 2)
    (left, body), (right, other) = observed
    require(left != right and "definition_sha256" in body and body == other)
    print("Independent schema reference rejected identical drift on both copies before row projection.")


def _verify_result_shapes(read):
    # Test the projection against PostgreSQL JSON semantics, including SQL
    # NULL and a JSON string containing the word true.
    for name, field in (("sync_queue", "has_remote_result"), ("order_fulfillment_steps", "has_remote_result"),
                        ("inventory_mutation_requests", "has_request_payload"),
                        ("inventory_mutation_requests", "has_response_payload"),
                        ("inventory_sync_acknowledgements", "has_local_snapshot"),
                        ("inventory_sync_acknowledgements", "has_remote_snapshot")):
        flags = read(f"""
            SELECT json_agg({_column(name, field)} ORDER BY idx)
            FROM (VALUES (1,'DELETE',NULL::jsonb), (2,'DELETE','null'), (3,'DELETE','false'),
                         (4,'DELETE','"true"'), (5,'DELETE','[true]'), (6,'DELETE','{{}}'),
                         (7,'UPDATE','true'), (8,'DELETE','true'), (9,'DELETE','{{"already_missing":true}}'))
              AS samples(idx, operation, {EVIDENCE[field]});
        """)
        require(encode(decode(flags.encode())) == encode([False] * 7 + [name == "sync_queue", True]))


def _verify_named_counts(sql, db, read, data, options):
    from count_sheet import located_count_sheet
    from opening import opening_plan
    from physical_evidence import physical_worksheet
    from verify_postgres import expect_rejection

    plan = opening_plan(data, **options)
    release = "a" * 40
    worksheet = physical_worksheet(plan, release=release)

    def render():
        return located_count_sheet(read, (data, options), worksheet, release=release,
                                   plan_sha256=plan["runs"][0]["plan_sha256"])

    page = render()
    require(worksheet and b"Shelf &" not in data)
    for row in worksheet:
        require(f"Shelf &amp; {row['bin_code']}<small>Code {row['bin_code']}</small>" in page)

    # Only the non-projected name changes. The sealed rows still match.
    sql(f"\\connect {db}\nUPDATE locations SET location_name = 'Moved';")
    expect_rejection(render)
    sql(f"\\connect {db}\nUPDATE locations SET location_name = 'Shelf & ' || location_code;")
    require(render() == page)
    print("Blind sheets matched the original locations and rejected name-only drift.")


def _verify_storage_capture(sql, template, inputs):
    from storage_review import review_storage
    from verify_postgres import expect_rejection

    db = "brickvault_restore_storage"
    sql(f"CREATE DATABASE {db} TEMPLATE {template};")
    sql(f"""\\connect {db}
        UPDATE parts SET category_id=301 WHERE part_id=1;
        INSERT INTO category_packing_ratios VALUES (301,0.84,0.76);
        INSERT INTO category_height_rules VALUES (301,'plate');
        INSERT INTO location_part_color_locks VALUES (21,'Fiction-1',2);
        INSERT INTO location_color_preferences VALUES (22,2,'same_part_ok');
        INSERT INTO location_code_aliases VALUES (41,21,'OLD-A01',NULL,NULL);
        INSERT INTO app_settings VALUES ('location_max_bin_fill_percent','87');
    """)
    counts = inputs["manifest"]["row_counts"].copy()
    for stream in ("category_packing_ratios", "category_height_rules", "location_part_color_locks",
                   "location_color_preferences", "location_code_aliases", "app_settings"):
        counts["public." + stream] += 1
    read = observer(sql, db)
    data, options = capture(read, **dict(inputs, manifest=dict(inputs["manifest"], row_counts=counts)))

    def report():
        return review_storage(read, (data, options), release="a" * 40)

    initial = report()
    require(initial["locations"] and "private-example-notes" not in encode(initial))
    require(all(row["sku_limit"] == 3 and row["mixing"]["part"]["override"] is False
                for row in initial["locations"]))
    key = identity(inputs["installation"])
    part, = initial["parts"]
    require(part["source"] == key("parts", 1) and part["loose_percent"] == 76 and part["stacked_percent"] == 84)
    require(initial["height_rules"] == [dict(category_id=301, height_type="plate")])
    require(initial["settings"]["location_max_bin_fill_percent"] == dict(value=87, source="stored"))
    lock, preference = initial["restrictions"]
    require(lock["part"] == part["source"] and lock["location"] == key("locations", 21))
    require(preference["location"] == key("locations", 22) and preference["preference"] == "same_part_ok")
    require(lock["color"] == preference["color"] == key("colors", 2) and not lock["issues"] + preference["issues"])
    require(initial["aliases"][0]["location"] == lock["location"])
    # A non-projected rule can drift without changing the inventory or keys.
    sql(f"\\connect {db}\nUPDATE locations SET max_skus=4;")
    expect_rejection(report)
    sql(f"\\connect {db}\nUPDATE locations SET max_skus=3;")
    require(report() == initial)
    print("Guarded storage review matched the fictional capture and rejected changed bin rules.")


def verify_projection(sql):
    fixture, db, manifest, reviewed, schema = restored_example(sql)
    read = observer(sql, db)
    _verify_result_shapes(read)
    reference = rehearse(encode(fixture).encode())["logical"]
    installation = fixture["installation"]
    header = dict(installation=installation, snapshot=identity(installation)("snapshot", manifest["backup_id"]),
                  captured_at=manifest["snapshot_started_at"], database_sha256=manifest["sha256"],
                  archive_sha256=digest("example archive"))
    clients = ClientEvidence(**client_example(header, interrupted=True))
    inputs = dict(installation=installation, manifest=manifest, reviewed=reviewed,
                  archive_sha256=header["archive_sha256"], reference=schema, clients=clients)
    data, options = capture(read, **inputs)
    verify_archive_evidence(sql, db, inputs, observer=observer)
    _reject_shared_drift(sql, db, inputs)
    captured = decode(data)
    require(captured["controls"] == fixture["controls"])
    for name, rows in history_and_pending().items():
        require(encode(captured["sources"][name]["rows"]) == encode(rows))
    report = rehearse(data, **options)
    logical = report["logical"]
    require(logical == reference)
    coverage = report["evidence"]["workstations"]
    require(len(coverage["profiles"]) == 2 and sum(len(r["slots"]) for r in coverage["profiles"]) == 3)
    require(coverage["counts"] == {k: 1 for k in CLIENTS} and coverage["replay_allowed"] is False)
    pending = [r for r in logical["effects"]["rows"] if r["stream"] in CLIENTS]
    require(len(pending) == 2 and all(r["disposition"] == "fenced" for r in pending))
    require({r["candidate_receipt"] for r in pending} ==
            {identity(installation)("inventory_mutation_requests", uid(1)),
             identity(installation)("inventory_workbench_operations", uid(4))})
    require(not any(value in data or value in encode(report).encode()
                    for value in (b"private-example", b"example.invalid", b"fictional-operator", b".pending.v1.")))
    print("Workstation journals matched both candidate receipts and kept both commands fenced.")
    _verify_history_and_pending(logical)
    print("Restricted SQL projection matched the independent fictional extract.")
    verify_exposure(read, exposure_report(data, **options))
    _verify_purchases(logical, purchase_report(data, **options))
    _verify_storage_capture(sql, db, inputs)
    _verify_named_counts(sql, db, read, data, options)
    # Last, because this test deliberately leaves the reader with a write grant.
    _verify_audit(sql, db, read, manifest, reviewed, captured, schema.schema_sha256)
