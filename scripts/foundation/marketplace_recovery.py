"""Preserve the store's operational admission history when activating an older snapshot."""

from datetime import datetime, timedelta, timezone
import json
from uuid import UUID

from instance import write_private


LEDGER = ("sim_marketplace_policy", "sim_marketplace_calls", "sim_marketplace_call_outcomes")


def retained_state(instance):
    if instance.sql(f"SELECT EXISTS (SELECT 1 FROM pg_database WHERE datname='{instance.database}');", "postgres") != "t":
        return None
    available = instance.sql("SELECT to_regclass('brickvault.sim_marketplace_call_outcomes') IS NOT NULL;")
    if available != "t":
        return None
    return instance.sql("""
        SET TIME ZONE 'UTC';
        WITH keep AS (
            SELECT id FROM brickvault.sim_marketplace_calls
            WHERE started_at > statement_timestamp() - interval '24 hours'
            UNION
            SELECT call_id FROM (
                SELECT call_id FROM brickvault.sim_marketplace_call_outcomes
                ORDER BY finished_at DESC LIMIT 8
            ) recent
            UNION
            SELECT call_id FROM (
                SELECT call_id FROM brickvault.sim_marketplace_call_outcomes
                WHERE cooldown_until IS NOT NULL ORDER BY cooldown_until DESC LIMIT 1
            ) cooldown
            UNION
            SELECT call_id FROM (
                SELECT o.call_id FROM brickvault.sim_marketplace_call_outcomes o
                JOIN brickvault.sim_marketplace_calls c ON c.id=o.call_id
                WHERE c.is_read AND o.outcome='response' AND o.http_status=200
                ORDER BY o.finished_at DESC LIMIT 1
            ) recovered
        )
        SELECT jsonb_build_object(
            'latestUnsettled', (SELECT max(c.started_at) FROM brickvault.sim_marketplace_calls c
                                LEFT JOIN brickvault.sim_marketplace_call_outcomes o ON o.call_id=c.id
                                WHERE o.call_id IS NULL AND c.started_at > statement_timestamp() - interval '24 hours'),
            'policy', (SELECT COALESCE(jsonb_agg(to_jsonb(p)), '[]') FROM brickvault.sim_marketplace_policy p),
            'calls', (SELECT COALESCE(jsonb_agg(to_jsonb(c)), '[]') FROM brickvault.sim_marketplace_calls c JOIN keep ON c.id=keep.id),
            'outcomes', (SELECT COALESCE(jsonb_agg(to_jsonb(o)), '[]') FROM brickvault.sim_marketplace_call_outcomes o JOIN keep ON o.call_id=keep.id)
        );
    """)


def transfer(instance, target, actual, proof, plan_path):
    """Stage a crash-retryable merge of local admission facts, outside signed stock facts."""
    prior = json.loads(plan_path.read_bytes()) if plan_path.is_file() else None
    if actual != proof["facts"] and (prior is None or actual not in (prior["before"], prior["after"])):
        raise ValueError("Restore changed after verification. Select a fresh verified recovery target.")

    archive_workspace = proof["workspaceId"]
    local_workspace = str(UUID(instance.config.get("workspaceId", instance.config["id"])))
    same_origin = (archive_workspace == local_workspace and
                   proof.get("sourceInstanceId") == str(UUID(instance.config["id"])))
    source = retained_state(instance) if same_origin and all(table in actual for table in LEDGER) else None
    hold = instance.config.get("marketplaceRecoveryUntil") if archive_workspace == local_workspace else None
    archived_hold = proof.get("marketplaceRecoveryUntil")
    if archived_hold is not None:
        value = datetime.fromisoformat(archived_hold)
        if value.utcoffset() != timedelta():
            raise ValueError("A recovery cutoff must be an explicit UTC instant.")
        hold = max(filter(None, (hold, value.isoformat())))
    if source is None:
        # The old publisher could have resumed before a retry. Start the unknown-history hold at cutover.
        cutoff = (datetime.now(timezone.utc) + timedelta(hours=24)).isoformat()
        hold = max(filter(None, (hold, cutoff)))
        write_private(plan_path, json.dumps({"before": actual, "after": actual, "hold": hold}), durable=True)
        return hold

    unsettled = json.loads(source)["latestUnsettled"]
    if unsettled is not None:
        until = (datetime.fromisoformat(unsettled) + timedelta(hours=24)).isoformat()
        hold = max(filter(None, (hold, until)))

    # Typed JSON becomes SQL rows in the target; the source is itself a verified local database.
    # Use a hex literal so the JSON and any future columns never become SQL syntax.
    encoded = source.encode().hex()
    incoming = f"convert_from(decode('{encoded}', 'hex'), 'UTF8')::jsonb"
    setup = f"""
        SET LOCAL TIME ZONE 'UTC';
        CREATE TEMP TABLE carried_source ON COMMIT DROP AS SELECT {incoming} AS document;
        CREATE TEMP TABLE carried_policy ON COMMIT DROP AS
            SELECT * FROM jsonb_populate_recordset(NULL::brickvault.sim_marketplace_policy, (SELECT document->'policy' FROM carried_source));
        CREATE TEMP TABLE carried_calls ON COMMIT DROP AS
            SELECT * FROM jsonb_populate_recordset(NULL::brickvault.sim_marketplace_calls, (SELECT document->'calls' FROM carried_source));
        CREATE TEMP TABLE carried_outcomes ON COMMIT DROP AS
            SELECT * FROM jsonb_populate_recordset(NULL::brickvault.sim_marketplace_call_outcomes, (SELECT document->'outcomes' FROM carried_source));
        DO $check$
        BEGIN
            IF EXISTS (SELECT 1 FROM carried_calls c JOIN brickvault.sim_marketplace_calls original USING (id)
                       WHERE to_jsonb(c) IS DISTINCT FROM to_jsonb(original))
               OR EXISTS (SELECT 1 FROM carried_outcomes c JOIN brickvault.sim_marketplace_call_outcomes original USING (call_id)
                          WHERE to_jsonb(c) IS DISTINCT FROM to_jsonb(original))
            THEN RAISE EXCEPTION 'Conflicting marketplace call identity in retained history';
            END IF;
        END $check$;
        DELETE FROM brickvault.sim_marketplace_policy;
        INSERT INTO brickvault.sim_marketplace_policy SELECT * FROM carried_policy;
        INSERT INTO brickvault.sim_marketplace_calls SELECT * FROM carried_calls ON CONFLICT (id) DO NOTHING;
        INSERT INTO brickvault.sim_marketplace_call_outcomes SELECT * FROM carried_outcomes ON CONFLICT (call_id) DO NOTHING;
    """
    signatures = []
    for table in LEDGER:
        signatures.append(f"""
            SELECT '{table}' AS name, jsonb_build_object('rows', count(*), 'sha256', encode(sha256(COALESCE(
                string_agg(int8send(octet_length(row)::bigint) || convert_to(row, 'UTF8'), ''::bytea ORDER BY row COLLATE "C"),
                ''::bytea)), 'hex')) AS signature
            FROM (SELECT to_jsonb(t)::text AS row FROM brickvault.{table} t) rows
        """)
    projected = instance.sql(
        "BEGIN; " + setup + "SELECT jsonb_object_agg(name,signature) FROM (" +
        " UNION ALL ".join(signatures) + ") result; ROLLBACK;",
        target, role="bv_migrator"
    )
    merged = {**actual, **json.loads(projected)}
    write_private(plan_path, json.dumps({"before": actual, "after": merged, "hold": hold}), durable=True)
    instance.sql("BEGIN; " + setup + "COMMIT;", target, role="bv_migrator")
    return hold
