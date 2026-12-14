"""Restricted projection of an already verified, immutable individual-ledger restore.

No database selection, backup or credential handling. The coordinator supplies
a read-only query function scoped to a private disposable PostgreSQL database.
"""

from dataclasses import dataclass
from pathlib import Path
import re

from controls import source_controls
from observer import guarded
from probe import IndividualHistory, read_probe
from snapshot import FIELDS, RESTORED, decode, digest, encode, fingerprint, identity
from source_map import CLIENTS
from values import require, stamp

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


_HISTORY = ("SELECT json_agg(json_build_array(migration_id,success,checksum_sha256) ORDER BY migration_id) "
            "FROM public.schema_migrations;")


def _projection(read, name, count):
    rows = _project(read, name)
    require(len(rows) == count)
    fields = FIELDS[name]
    require(all(isinstance(row, dict) and row.keys() == set(fields) for row in rows))
    keys = [row[fields[0]] for row in rows]
    require(all(type(key) in (int, str) for key in keys) and len(set(keys)) == count)
    return rows


@dataclass(frozen=True)
class Observation:
    probe_data: bytes
    history: IndividualHistory
    schema_sha256: str
    sources: dict
    controls: dict


def observe(read, *, manifest, reviewed, expected_schema=None):
    """Read private rows only after validating the ledger, schema and counts."""
    fingerprint(manifest["sha256"])
    require(manifest["archive_verified"] is True and type(manifest["format_version"]) is int
            and manifest["format_version"] == 1)
    stamp(manifest["snapshot_started_at"], aware=True)
    for choices in reviewed.values():
        require(isinstance(choices, (list, tuple, set, frozenset)) and choices)
        for checksum in choices:
            fingerprint(checksum)

    query = guarded(read)
    history = IndividualHistory(decode(query(_HISTORY)), reviewed)
    script = Path(__file__).with_name("probe.sql").read_text(encoding="utf-8")
    probe_data = query(script).encode()
    probe = read_probe(probe_data, history=history)
    if expected_schema is not None:
        require(probe["schema_sha256"] == expected_schema)
    counts = {name: source["count"] for name, source in probe["sources"].items()}
    require(encode({"public." + name: n for name, n in counts.items()}) == encode(manifest["row_counts"]))

    tables = {name: _projection(query, name, counts[name]) for name in FIELDS if name in counts}
    projected = {name: digest(rows) for name, rows in tables.items()}
    controls = _controls(query)
    require(encode(controls) == encode(source_controls(tables)))
    require(all(re.fullmatch("[A-Z]{3}", code) for code in controls["stock"]["paid_value_by_currency"]))

    # Counts alone cannot detect a same-size edit between projection and controls.
    for name, checksum in projected.items():
        require(digest(_projection(query, name, counts[name])) == checksum)
    require(IndividualHistory(decode(query(_HISTORY)), reviewed) == history)
    require(query(script).encode() == probe_data)

    sources = probe["sources"]
    for name, entry in sources.items():
        if name in FIELDS:
            entry["rows"] = tables[name]
            entry["checksum"] = projected[name]
        elif name == "schema_migrations":
            entry["checksum"] = history.checksum
        else:
            # Reference the verified archive member. Never copy archived row content.
            entry["checksum"] = digest([manifest["sha256"], name, entry["count"], entry["definition_sha256"]])
    return Observation(probe_data, history, probe["schema_sha256"], sources, controls)


def capture(read, *, installation, archive_sha256, manifest, reviewed, journals, schema_sha256):
    """Reconcile an isolated restore to its archive, migration and client evidence."""
    fingerprint(archive_sha256)
    fingerprint(schema_sha256)
    require(journals.keys() == CLIENTS)
    db = observe(read, manifest=manifest, reviewed=reviewed, expected_schema=schema_sha256)
    sources = db.sources
    for name, observation in journals.items():
        require(observation.keys() == {"rows", "observed_at"})
        rows = observation["rows"]
        key = FIELDS[name][0]
        ordered = sorted(rows, key=lambda row: row[key])
        sources[name] = dict(key=[key], observed_at=observation["observed_at"], rows=ordered, checksum=digest(ordered), count=len(rows),
                             definition_sha256=digest(["client-v1", name, FIELDS[name]]))
    bundle = dict(format=RESTORED, installation=installation,
                  snapshot=identity(installation)("snapshot", manifest["backup_id"]),
                  captured_at=manifest["snapshot_started_at"], database_sha256=manifest["sha256"],
                  archive_sha256=archive_sha256, migration_sha256=db.history.checksum,
                  schema_sha256=digest({k: v["definition_sha256"] for k, v in sources.items()}),
                  sources=sources, controls=db.controls)
    return encode(bundle).encode(), dict(probe_data=db.probe_data, approved_schema=schema_sha256, history=db.history)
