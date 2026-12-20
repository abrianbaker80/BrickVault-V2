"""Choose the conservative backout rehearsal branch for a disposable schema-57 lab.

The caller must quiesce the fixture and independently account for the simulator,
physical custody and outstanding V1 work. Two snapshots cannot detect unrecorded
effects, writes reverted between samples or activity after the second sample.
Even an unchanged ledger only permits rehearsing catch-up, never publication.
"""

from pathlib import Path
import re
import sys
from uuid import UUID

from snapshot import decode, digest
from values import require

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "foundation"))
try:
    from instance import Instance
    from publication_worker import publication_status
    from recovery import SCHEMA_FACTS
finally:
    sys.path.pop(0)


# Qualify each schema explicitly before admitting its recovery ledger.
SCHEMA = 57
TABLES = SCHEMA_FACTS[SCHEMA]
TRANSIENT = ("sessions", "worker_health")

# The post-handoff exercise covers exactly one order with two packing slips,
# one postage label and three custody commands. All other business streams
# (including invoice adjustments, refunds and stock edits) must stay frozen.
SHIPMENT_DELTAS = {
    "purchases": 0, "fulfillment_bin_revisions": 3,
    "commands": 6, "audit": 6, "sim_order_revisions": 3, "fulfillment_parcels": 1,
    "fulfillment_events": 3, "fulfillment_movements": 3, "fulfillment_postage": 1,
    "fulfillment_shipping_documents": 3, "fulfillment_handoff_shipping": 1, "fulfillment_dispatch_steps": 3,
}
SHIPMENT_STREAMS = set(SHIPMENT_DELTAS) | {
    "sim_inventory_sweeps", "sim_inventory_scopes", "sim_inventory_lots", "sim_order_scans",
    "sim_order_scan_scopes", "sim_order_read_requests", "sim_order_read_headers", "sim_order_read_attempts",
    "sim_customer_demand_events", "sim_customer_demand_allocations", "sim_customer_demand_frontiers",
    "sim_marketplace_calls", "sim_marketplace_call_outcomes", "sim_order_collection_hints",
    "sim_inventory_reconciliation_requests", "sim_inventory_reconciliation_starts",
    "sim_inventory_reconciliation_outcomes", "fulfillment_order_terms",
    "fulfillment_dispatch_events", "fulfillment_shipped_revisions",
}

# A fixture with any prior send history is outside the clean branch, even
# after confirmation. Count missing outcomes and pending dispatch separately
# so that settling a request cannot erase the evidence that it was issued.
GATES = {
    # Even a closed shortage or an exact count leaves a business record.
    "opening_stock_admissions": "opening_stock_admissions",
    "opening_pick_events": "opening_pick_events",
    "opening_handoffs": "opening_handoffs",
    "opening_count_events": "opening_count_events",
    "opening_recount_targets": "opening_recount_targets",
    "opening_recount_resolutions": "opening_recount_resolutions",
    "opening_reservations": "opening_reservations",
    "write_calls": "sim_marketplace_calls WHERE is_read IS NOT TRUE",
    "pending_calls": """sim_marketplace_calls c LEFT JOIN brickvault.sim_marketplace_call_outcomes o
                        ON o.call_id=c.id WHERE o.call_id IS NULL""",
    "pending_writes": """sim_marketplace_calls c LEFT JOIN brickvault.sim_marketplace_call_outcomes o
                         ON o.call_id=c.id WHERE o.call_id IS NULL AND c.is_read IS NOT TRUE""",
    "publications": "sim_publication_intents",
    "dispatches": "fulfillment_dispatch_steps",
    "pending_dispatches": "fulfillment_dispatch_steps WHERE state IS DISTINCT FROM 'confirmed'",
    "pricing_sends": "pricing_batch_sends",
    "active_jobs": "jobs WHERE status IS DISTINCT FROM 'done'",
    "station_jobs": "intake_station_jobs",
    "pending_orders": """sim_order_read_requests r LEFT JOIN brickvault.sim_order_read_attempts a
                         ON a.request_id=r.id WHERE a.request_id IS NULL""",
    "pending_inventory": """sim_inventory_reconciliation_requests r
                            LEFT JOIN brickvault.sim_inventory_reconciliation_outcomes o
                            ON o.request_id=r.id WHERE o.request_id IS NULL""",
}


def _query():
    # Identifiers come exclusively from the recovery register. Hash binary
    # records to retain SQL NULL versus JSON null, column types and boundaries.
    # Sorting these fixed-width hashes preserves duplicates without exporting rows.
    names = ",".join(f"'{table}'" for table in sorted(TABLES + TRANSIENT))
    signatures = " UNION ALL ".join(f"""
        SELECT '{table}' AS name, count(*) AS n,
               encode(sha256(coalesce(string_agg(h,''::bytea ORDER BY h),''::bytea)),'hex') AS signature
        FROM (SELECT sha256(record_send(t)) AS h FROM brickvault.{table} t) hashes
    """ for table in TABLES)
    gates = ",".join(f"'{key}',(SELECT count(*) FROM brickvault.{source})" for key, source in GATES.items())
    return f"""
        BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
        SET LOCAL search_path=pg_catalog;
        SET LOCAL TIME ZONE 'UTC';
        SET LOCAL row_security=off;
        WITH relations AS (
            SELECT relname::text COLLATE "C" AS name, oid, relkind
            FROM pg_class WHERE relnamespace='brickvault'::regnamespace
            AND relkind IN ('r','p','f','m')
        )
        SELECT json_build_object(
            'captured_us',(extract(epoch FROM transaction_timestamp())*1000000)::bigint,
            'database',current_database(),
            'database_oid',(SELECT oid::bigint FROM pg_database WHERE datname=current_database()),
            'relation_oids',(SELECT json_agg(oid::bigint ORDER BY name) FROM relations),
            'schema_ok',(SELECT array_agg(name ORDER BY name)=ARRAY[{names}]
                                AND bool_and(relkind='r') FROM relations)
                        AND (SELECT array_agg(version::int ORDER BY version)=ARRAY(SELECT generate_series(1,{SCHEMA}))
                             FROM brickvault.schema_version),
            'facts',(SELECT json_object_agg(name,json_build_array(n,signature)) FROM ({signatures}) facts),
            'purchases',coalesce((SELECT json_object_agg(p.id,json_build_array(p.revision,
                encode(sha256(convert_to((to_jsonb(p)-'revision')::text,'UTF8')),'hex')))
                FROM brickvault.purchases p),'{{}}'::json),
            'bin_revisions',coalesce((SELECT json_agg(json_build_array(purchase_id,event_id,revision)
                ORDER BY purchase_id,revision) FROM brickvault.fulfillment_bin_revisions),'[]'::json),
            'gates',json_build_object({gates})
        );
        COMMIT;
    """


def capture(instance):
    """One read-only SQL round trip. A failed capture stops the rehearsal."""
    local = Instance(instance.path)
    require(local.gateway_bind == instance.gateway_bind == "127.0.0.1")
    require(local.port == instance.port and local.database == instance.database)
    require(local.config["id"] == instance.config["id"])
    data = decode(instance.sql(_query(), role="bv_migrator"))
    require(data.pop("database") == local.database)
    identity = UUID(local.config["id"])
    workspace = UUID(local.config.get("workspaceId", local.config["id"]))
    require(identity.int and workspace.int)
    database_oid, relations = data.pop("database_oid"), data.pop("relation_oids")
    require(type(database_oid) is int and database_oid > 0)
    require(isinstance(relations, list) and relations and all(type(oid) is int and oid > 0 for oid in relations))
    data["lineage"] = digest([identity.hex, workspace.hex, local.database, database_oid, relations])
    data["gates"]["publisher"] = int(publication_status(local)["status"] != "disabled")
    return data


def _hash(value):
    return isinstance(value, str) and re.fullmatch("[a-f0-9]{64}", value)


def _valid(data):
    fields = {"captured_us", "schema_ok", "lineage", "facts", "gates", "purchases", "bin_revisions"}
    if not isinstance(data, dict) or set(data) != fields:
        return False
    facts, gates = data["facts"], data["gates"]
    if not isinstance(facts, dict) or set(facts) != set(TABLES):
        return False
    if not isinstance(gates, dict) or set(gates) != set(GATES) | {"publisher"}:
        return False
    for row in facts.values():
        if not isinstance(row, list) or len(row) != 2 or type(row[0]) is not int or row[0] < 0 or not _hash(row[1]):
            return False
    purchases = data["purchases"]
    return (isinstance(purchases, dict) and len(purchases) == facts["purchases"][0]
            and all(isinstance(p, list) and len(p) == 2 and type(p[0]) is int and p[0] > 0
                    and _hash(p[1]) for p in purchases.values())
            and isinstance(data["bin_revisions"], list)
            and len(data["bin_revisions"]) == facts["fulfillment_bin_revisions"][0]
            and type(data["captured_us"]) is int and data["captured_us"] > 0 and _hash(data["lineage"])
            and data["schema_ok"] is True and facts["schema_version"][0] == SCHEMA
            and facts["opening_stock_admissions"][0] == gates["opening_stock_admissions"]
            and facts["opening_pick_events"][0] == gates["opening_pick_events"]
            and facts["opening_handoffs"][0] == gates["opening_handoffs"]
            and facts["opening_count_events"][0] == gates["opening_count_events"]
            and facts["opening_recount_targets"][0] == gates["opening_recount_targets"]
            and facts["opening_recount_resolutions"][0] == gates["opening_recount_resolutions"]
            and facts["opening_reservations"][0] == gates["opening_reservations"]
            and all(type(count) is int and count >= 0 for count in gates.values()))


def assess(baseline, current):
    """Compare trusted in-process captures. Any uncertainty keeps the ledger."""
    reasons, changed = [], []
    before, after = {}, {}
    if not (_valid(baseline) and _valid(current)):
        reasons.append("incomplete_or_unsupported_evidence")
    else:
        if baseline["lineage"] != current["lineage"]:
            reasons.append("different_database_or_workspace")
        if baseline["captured_us"] >= current["captured_us"]:
            reasons.append("unordered_captures")
        changed = sorted(name for name in TABLES if baseline["facts"][name] != current["facts"][name])
        if changed:
            reasons.append("ledger_changed")
        before, after = baseline["gates"].copy(), current["gates"].copy()
        if any(before.values()):
            reasons.append("baseline_not_clear")
        if any(after.values()):
            reasons.append("current_not_clear")
    return {"branch": "preserve" if reasons else "catch_up", "publish_allowed": False,
            "changed": changed, "reasons": reasons, "before": before, "after": after}


def check_shipment(baseline, current, proof):
    """Reject additional or unresolved work outside this one fictional shipment."""
    decision = assess(baseline, current)
    require(decision["branch"] == "preserve" and decision["reasons"] == ["ledger_changed", "current_not_clear"])
    require(decision["after"] == dict(decision["before"], dispatches=3, write_calls=3))
    unexpected = set(decision["changed"]) - SHIPMENT_STREAMS
    if unexpected:
        raise ValueError(f"Unaccounted recovery streams {sorted(unexpected)}")
    require("fulfillment_dispatch_events" in decision["changed"])
    for name, count in SHIPMENT_DELTAS.items():
        if current["facts"][name][0] - baseline["facts"][name][0] != count:
            raise ValueError(f"Unexpected recovery count for {name}")
    # Migration 028 stamps the source purchase once for each physical event.
    # Reconcile the exact three stamps. No other field or purchase can change.
    purchase = proof["source"]["purchaseId"]
    require(not baseline["bin_revisions"] and purchase in baseline["purchases"])
    revision, signature = baseline["purchases"][purchase]
    expected = [[purchase, event["id"], revision + n]
                for n, event in enumerate(reversed(proof["custody"]["events"]), 1)]
    require(current["bin_revisions"] == expected)
    require(current["purchases"] == {**baseline["purchases"], purchase: [revision + 3, signature]})
    require(proof["basis"]["purchaseRevision"] == revision + 3)
    return decision
