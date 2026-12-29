"""Run each query under the same isolation checks on a trusted disposable restore.

Require a fresh private psql -XqAtw session per call. These checks detect
mistakes. The caller must authenticate the server and exclude other writers.
"""

from snapshot import fingerprint
from values import require


# Guard the query in the SAME session that will execute it. Check membership
# even for grants that require SET ROLE and for column-only write grants.
_GUARD = r"""
\set ON_ERROR_STOP on
SET search_path = pg_catalog;
SET row_security = off;
WITH reachable AS (
    SELECT * FROM pg_roles WHERE pg_has_role(oid, 'MEMBER')
), target AS (
    SELECT oid, datdba, encode(sha256(convert_to(json_build_array(current_database(), oid, current_user,
        inet_server_addr(), inet_server_port(), pg_postmaster_start_time())::text, 'UTF8')), 'hex') AS lineage
    FROM pg_database WHERE datname = current_database()
)
SELECT current_user = session_user
    AND (:'bv_expected' = '' OR d.lineage = :'bv_expected')
    AND current_setting('default_transaction_read_only') = 'on'
    AND current_setting('transaction_read_only') = 'on'
    AND current_setting('TimeZone') = 'UTC'
    AND current_database() ~ '^brickvault_{purpose}_.+'
    AND (inet_server_addr() IS NULL OR inet_server_addr() IN ('127.0.0.1'::inet, '::1'::inet))
    AND NOT EXISTS (
        SELECT FROM reachable r
        WHERE r.rolsuper OR r.rolcreatedb OR r.rolcreaterole OR r.rolreplication OR r.rolbypassrls
           OR r.rolname ~ '^pg_'
           OR r.oid = d.datdba OR has_database_privilege(r.oid, d.oid, 'CREATE')
           OR has_schema_privilege(r.oid, 'public', 'CREATE')
           OR r.oid = (SELECT nspowner FROM pg_namespace WHERE nspname = 'public')
    )
    AND NOT EXISTS (
        SELECT FROM reachable r CROSS JOIN pg_class c
        WHERE c.relnamespace = 'public'::regnamespace
          AND (c.relowner = r.oid OR CASE
            WHEN c.relkind = 'S' THEN has_sequence_privilege(r.oid, c.oid, 'UPDATE,USAGE')
            WHEN c.relkind IN ('r','p','v','m','f') THEN
                has_table_privilege(r.oid, c.oid, 'INSERT,UPDATE,DELETE,TRUNCATE,TRIGGER,REFERENCES')
                OR has_any_column_privilege(r.oid, c.oid, 'INSERT,UPDATE,REFERENCES')
                OR CASE WHEN current_setting('server_version_num')::integer >= 170000
                        THEN has_table_privilege(r.oid, c.oid, 'MAINTAIN') ELSE false END
            ELSE false END)
    ) AS permitted, d.lineage
FROM target d
\gset bv_audit_
\if :bv_audit_permitted
\echo :bv_audit_lineage
"""
_END = "\n\\echo bv_audit_complete\n\\endif\n"


def guarded(read, *, reference=False):
    require(type(reference) is bool)
    guard = _GUARD.format(purpose="reference" if reference else "restore")
    lineage = ""

    def query(statement):
        nonlocal lineage
        sql = f"\\set bv_expected '{lineage}'\n" + guard + statement + _END
        observed, _, body = read(sql).replace("\r\n", "\n").rstrip("\n").partition("\n")
        fingerprint(observed)
        require(not lineage or lineage == observed)
        lineage = observed
        data, _, trailer = body.rpartition("\n")
        require(trailer == "bv_audit_complete")
        return data

    return query
