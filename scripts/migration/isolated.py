"""Restricted projection of an already verified, immutable individual-ledger restore.

No database selection, backup or credential handling. The coordinator supplies
a read-only query function scoped to a private disposable PostgreSQL database.
"""

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import re

from archive_evidence import scan
from client_evidence import ClientEvidence
from controls import source_controls
from observer import guarded
from probe import IndividualHistory, read_probe, reviewed_digest
from schema_reference import SchemaReference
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


def _column(name, field):
    if field in DECIMALS:
        return field + "::text"
    if field == "attempt_operation":
        return "dispatch_attempt->>'operation'"
    if field == "attempt_inventory_id":
        return ("CASE WHEN dispatch_attempt->>'inventory_id' ~ '^[0-9]{1,19}$' "
                "THEN (dispatch_attempt->>'inventory_id')::numeric END")
    if field in EVIDENCE:
        column = EVIDENCE[field]
        # A scalar false, JSON string or array cannot support a recorded
        # completion. V1 also used the literal true for inventory deletions.
        if field in ("has_remote_result", "has_local_snapshot", "has_remote_snapshot",
                     "has_request_payload", "has_response_payload"):
            valid = f"jsonb_typeof({column}) = 'object' AND {column} <> '{{}}'::jsonb"
            if name == "sync_queue" and field == "has_remote_result":
                valid += " OR (operation = 'DELETE' AND remote_result = 'true'::jsonb)"
            return f"({valid}) IS TRUE"
        present = column + " IS NOT NULL"
        if not column.endswith("_at") and column != "dispatch_attempt":
            present += " AND " + column + " NOT IN ('null'::jsonb,'{}'::jsonb,'[]'::jsonb)"
        return present
    return field


def _project(read, name):
    require(name in FIELDS and name not in CLIENTS)
    fields = FIELDS[name]
    columns = ",".join(_column(name, key) + " AS " + key for key in fields)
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
    archive_roots: dict


def observe(read, *, manifest, reviewed, reference=None):
    """Read private rows only after validating the ledger, schema and counts."""
    fingerprint(manifest["sha256"])
    require(manifest["archive_verified"] is True and type(manifest["format_version"]) is int
            and manifest["format_version"] == 1)
    stamp(manifest["snapshot_started_at"], aware=True)
    policy = reviewed_digest(reviewed)
    if reference is not None:
        require(isinstance(reference, SchemaReference) and policy == reference.reviewed_sha256)

    query = guarded(read)
    history = IndividualHistory(decode(query(_HISTORY)), reviewed)
    script = Path(__file__).with_name("probe.sql").read_text(encoding="utf-8")
    probe_data = query(script).encode()
    probe = read_probe(probe_data, history=history)
    if reference is not None:
        reference.check(probe, history)
    counts = {name: source["count"] for name, source in probe["sources"].items()}
    require(encode({"public." + name: n for name, n in counts.items()}) == encode(manifest["row_counts"]))

    # Include retained audit records, omitted columns and unprojected tables
    # on both sides of the field-level projection and independent controls.
    roots, _ = scan(query, probe["sources"])
    tables = {name: _projection(query, name, counts[name]) for name in FIELDS if name in counts}
    projected = {name: digest(rows) for name, rows in tables.items()}
    controls = _controls(query)
    require(encode(controls) == encode(source_controls(tables)))
    require(all(re.fullmatch("[A-Z]{3}", code) for code in controls["stock"]["paid_value_by_currency"]))

    # Counts alone cannot detect a same-size edit between projection and controls.
    for name, checksum in projected.items():
        require(digest(_projection(query, name, counts[name])) == checksum)
    require(IndividualHistory(decode(query(_HISTORY)), reviewed) == history)
    require(scan(query, probe["sources"])[0] == roots)
    require(query(script).encode() == probe_data)

    sources = probe["sources"]
    for name, entry in sources.items():
        if name in FIELDS:
            entry["rows"] = tables[name]
            entry["checksum"] = projected[name]
        elif name == "schema_migrations":
            entry["checksum"] = history.checksum
        else:
            entry["checksum"] = digest(["archive-member-v1", manifest["sha256"], roots[name]])
    return Observation(probe_data, history, probe["schema_sha256"], sources, controls, roots)


def capture(read, *, installation, archive_sha256, manifest, reviewed, clients, reference):
    """Reconcile an isolated restore to its archive, migration and client evidence."""
    fingerprint(archive_sha256)
    require(isinstance(clients, ClientEvidence) and isinstance(reference, SchemaReference))
    header = dict(installation=installation, snapshot=identity(installation)("snapshot", manifest["backup_id"]),
                  captured_at=manifest["snapshot_started_at"], database_sha256=manifest["sha256"],
                  archive_sha256=archive_sha256)
    coverage, journals = clients.projection(header)
    db = observe(read, manifest=manifest, reviewed=reviewed, reference=reference)
    sources = db.sources | journals
    bundle = dict(format=RESTORED, **header, archive_roots=db.archive_roots,
                  client_sha256=digest(coverage), migration_sha256=db.history.checksum,
                  reference_sha256=reference.checksum, probe_sha256=sha256(db.probe_data).hexdigest(),
                  schema_sha256=digest({k: v["definition_sha256"] for k, v in sources.items()}),
                  sources=sources, controls=db.controls)
    data = encode(bundle).encode()
    return data, dict(probe_data=db.probe_data, reference=reference, history=db.history,
                      clients=clients, capture_sha256=sha256(data).hexdigest())
