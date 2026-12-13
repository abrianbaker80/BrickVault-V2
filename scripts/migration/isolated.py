"""Restricted projection of an already verified, immutable individual-ledger restore.

No database selection, backup or credential handling. The coordinator supplies
a read-only query function scoped to a private disposable PostgreSQL database.
"""

from pathlib import Path

from probe import IndividualHistory, read_probe
from snapshot import FIELDS, RESTORED, decode, digest, encode, fingerprint, identity
from source_map import CLIENTS
from values import require

DECIMALS = {"cost_per_unit", "price_per_unit", "price_paid", "total_amount", "shipping_cost",
            "old_price", "new_price", "recommended_price", "previous_recommended_price"}
EVIDENCE = {
    "has_dispatch_attempt": "dispatch_attempt", "has_processed_at": "processed_at",
    "has_completed_at": "completed_at", "has_local_snapshot": "local_snapshot",
    "has_before_state": "before_state", "has_after_state": "after_state",
    "has_sync_result": "sync_result", "has_terminal_result": "terminal_result",
    "has_remote_snapshot": "remote_snapshot", "has_request_payload": "request_payload",
    "has_response_payload": "response_payload", "has_remote_result": "remote_result",
}


def _column(field):
    if field in DECIMALS:
        return field + "::text"
    if field == "attempt_operation":
        return "dispatch_attempt->>'operation'"
    if field == "attempt_inventory_id":
        return ("CASE WHEN dispatch_attempt->>'inventory_id' ~ '^[0-9]{1,19}$' "
                "THEN (dispatch_attempt->>'inventory_id')::numeric END")
    if field in EVIDENCE:
        column = EVIDENCE[field]
        present = column + " IS NOT NULL"
        if not column.endswith("_at") and column != "dispatch_attempt":
            present += " AND " + column + " NOT IN ('null'::jsonb,'{}'::jsonb,'[]'::jsonb)"
        return present
    return field


def _project(read, name):
    require(name in FIELDS and name not in CLIENTS)
    fields = FIELDS[name]
    columns = ",".join(_column(key) + " AS " + key for key in fields)
    query = f"SELECT row_to_json(item) FROM (SELECT {columns} FROM public.{name} ORDER BY {fields[0]}) item;"
    return [decode(line) for line in read(query).split("\n") if line]


def _controls(read):
    # Separate database-side aggregation. No amount crosses an unknown currency.
    return decode(read("""
        SELECT json_build_object(
            'money', json_build_object(
                'lot_cost_and_price', (SELECT coalesce(json_object_agg(inventory_id,
                    json_build_array(cost_per_unit::text, price_per_unit::text)), '{}') FROM public.inventory_items),
                'line_price', (SELECT coalesce(json_object_agg(order_item_id, price_per_unit::text),'{}')
                    FROM public.order_items),
                'total_and_shipping', (SELECT coalesce(json_object_agg(order_id,
                    json_build_array(total_amount::text, shipping_cost::text)), '{}') FROM public.orders)),
            'stock', json_build_object(
                'recorded_units', (SELECT coalesce(sum(quantity),0) FROM public.inventory_items),
                'placed_units', (SELECT coalesce(sum(quantity),0) FROM public.inventory_locations),
                'active_build_units', (SELECT coalesce(sum(quantity_reserved),0) FROM public.reserved_inventory
                    WHERE resolution IS NULL),
                'retained_zero_bindings', (SELECT count(*) FROM public.inventory_items
                    WHERE quantity=0 AND bl_inventory_id IS NOT NULL),
                'unknown_cost_units', (SELECT coalesce(sum(quantity),0) FROM public.inventory_items
                    WHERE cost_per_unit IS NULL),
                'legacy_cost_units', (SELECT coalesce(sum(quantity),0) FROM public.inventory_items
                    WHERE cost_per_unit IS NOT NULL),
                'paid_value_by_currency', (SELECT coalesce(json_object_agg(price_currency, amount::text),'{}')
                    FROM (SELECT price_currency, sum(quantity * price_paid) amount FROM public.inventory_items
                          WHERE price_paid IS NOT NULL GROUP BY price_currency) paid)),
            'custody', json_build_object(
                'ordered', (SELECT coalesce(sum(quantity),0) FROM public.order_items),
                'picked', (SELECT coalesce(sum(quantity_picked),0) FROM public.order_items),
                'packed', (SELECT coalesce(sum(quantity_packed),0) FROM public.order_items),
                'active_reservations', (SELECT coalesce(sum(quantity_reserved),0) FROM public.order_item_allocations
                    WHERE released_at IS NULL AND consumed_at IS NULL),
                'consumed_at_packing', (SELECT coalesce(sum(quantity_packed),0) FROM public.order_item_allocations
                    WHERE consumed_at IS NOT NULL),
                'shortages', (SELECT coalesce(sum(shortage_qty),0) FROM public.order_item_shortages),
                'awaiting_parts', (SELECT count(*) FROM public.pending_minifigures WHERE status='awaiting_parts')));
    """))


def capture(read, *, installation, archive_sha256, manifest, reviewed, journals, schema_sha256):
    """Reconcile an isolated restore to its archive, migration and client evidence."""
    fingerprint(archive_sha256)
    fingerprint(manifest["sha256"])
    require(manifest["archive_verified"] is True and manifest["format_version"] == 1)
    require(journals.keys() == CLIENTS)
    require(read("SELECT current_setting('transaction_read_only')='on' "
                 "AND current_database() LIKE 'brickvault\\_restore\\_%' "
                 "AND current_setting('TimeZone')='UTC' "
                 "AND NOT has_database_privilege(current_database(),'CREATE');") == "t")
    history = IndividualHistory(decode(read(
        "SELECT json_agg(json_build_array(migration_id,success,checksum_sha256) ORDER BY migration_id) "
        "FROM public.schema_migrations;")), reviewed)
    script = Path(__file__).with_name("probe.sql").read_text(encoding="utf-8")
    probe_data = read(script).encode()
    probe = read_probe(probe_data, history=history)
    require(probe["schema_sha256"] == schema_sha256)
    sources = probe["sources"]
    require({"public." + k: v["count"] for k, v in sources.items()} == manifest["row_counts"])
    for name, entry in sources.items():
        if name in FIELDS:
            entry["rows"] = _project(read, name)
            entry["checksum"] = digest(entry["rows"])
        elif name == "schema_migrations":
            entry["checksum"] = history.checksum
        else:
            # Reference the verified archive member. Never copy archived row content.
            entry["checksum"] = digest([manifest["sha256"], name, entry["count"], entry["definition_sha256"]])
    for name, observation in journals.items():
        require(observation.keys() == {"rows", "observed_at"})
        rows = observation["rows"]
        key = FIELDS[name][0]
        ordered = sorted(rows, key=lambda row: row[key])
        sources[name] = dict(key=[key], observed_at=observation["observed_at"], rows=ordered, checksum=digest(ordered), count=len(rows),
                             definition_sha256=digest(["client-v1", name, FIELDS[name]]))
    controls = _controls(read)
    require(read(script).encode() == probe_data)
    bundle = dict(format=RESTORED, installation=installation,
                  snapshot=identity(installation)("snapshot", manifest["backup_id"]),
                  captured_at=manifest["snapshot_started_at"], database_sha256=manifest["sha256"],
                  archive_sha256=archive_sha256, migration_sha256=history.checksum,
                  schema_sha256=digest({k: v["definition_sha256"] for k, v in sources.items()}),
                  sources=sources, controls=controls)
    return encode(bundle).encode(), dict(probe_data=probe_data, approved_schema=schema_sha256, history=history)
