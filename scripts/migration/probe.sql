\set ON_ERROR_STOP on
\set QUIET on
\pset tuples_only on
\pset format unaligned
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL search_path = pg_catalog;
SET LOCAL row_security = off;
-- Only on an isolated, trusted restore. Never print data, SQL definitions or
-- database names. A consumer must see the final count before accepting output.
SELECT json_build_object('server_version', current_setting('server_version_num')::integer,
                         'read_only', current_setting('transaction_read_only') = 'on',
                         'isolation', current_setting('transaction_isolation'));

WITH relations AS (
    SELECT c.oid, c.relname, c.relkind, c.relpersistence,
           n.nspname, c.relispartition, c.relrowsecurity
    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE c.relkind IN ('r', 'p', 'm', 'f')
      AND n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
), descriptors AS (
    SELECT r.*,
        (SELECT jsonb_agg(a.attname ORDER BY k.pos)
           FROM pg_constraint p
           CROSS JOIN LATERAL unnest(p.conkey) WITH ORDINALITY k(num, pos)
           JOIN pg_attribute a ON a.attrelid = p.conrelid AND a.attnum = k.num
           WHERE p.conrelid = r.oid AND p.contype = 'p') AS keys,
        jsonb_build_array(
            r.nspname, r.relname, r.relkind, r.relpersistence, r.relispartition, r.relrowsecurity,
            (SELECT jsonb_agg(jsonb_build_array(a.attname, format_type(a.atttypid, a.atttypmod),
                        a.attnotnull, a.attidentity, a.attgenerated, a.attcollation::regcollation::text,
                        pg_get_expr(d.adbin, d.adrelid)) ORDER BY a.attnum)
                FROM pg_attribute a LEFT JOIN pg_attrdef d
                ON a.attrelid = d.adrelid AND a.attnum = d.adnum
                WHERE a.attrelid = r.oid AND a.attnum > 0 AND NOT a.attisdropped),
            (SELECT jsonb_agg(jsonb_build_array(c.conname, c.convalidated, pg_get_constraintdef(c.oid))
                              ORDER BY c.conname)
                FROM pg_constraint c WHERE c.conrelid = r.oid),
            (SELECT jsonb_agg(jsonb_build_array(i.indisvalid, pg_get_indexdef(i.indexrelid))
                              ORDER BY pg_get_indexdef(i.indexrelid) COLLATE "C")
                FROM pg_index i WHERE i.indrelid = r.oid),
            (SELECT jsonb_agg(jsonb_build_array(t.tgenabled, pg_get_triggerdef(t.oid)) ORDER BY t.tgname)
                FROM pg_trigger t WHERE t.tgrelid = r.oid AND NOT t.tgisinternal)
        ) AS descriptor
    FROM relations r
)
-- Quote identifiers independently from values. Unsupported relations emit
-- a stop marker without querying a foreign server or counting inherited rows.
SELECT CASE WHEN relkind = 'r' AND nspname = 'public' AND NOT relispartition THEN
    format('SELECT json_build_object(''source'', %L, ''key'', %L::jsonb,
            ''definition_sha256'', %L, ''count'', count(*)) FROM ONLY %I.%I',
           relname, keys, encode(sha256(convert_to(descriptor::text, 'UTF8')), 'hex'), nspname, relname)
    ELSE 'SELECT json_build_object(''unsupported_relation'', true)' END
FROM descriptors ORDER BY nspname, relname
\gexec

SELECT json_build_object('relations', count(*))
    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE c.relkind IN ('r', 'p', 'm', 'f')
      AND n.nspname !~ '^pg_' AND n.nspname <> 'information_schema';
ROLLBACK;
