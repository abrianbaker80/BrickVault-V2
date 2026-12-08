-- Scan sequence orders observations independently of provider IDs and wall-clock changes.
CREATE TABLE brickvault.sim_order_scans (
    id uuid PRIMARY KEY CHECK (id <> '00000000-0000-0000-0000-000000000000'),
    sequence_no bigint NOT NULL UNIQUE CHECK (sequence_no > 0),
    started_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE FUNCTION brickvault.valid_sim_order_ids(ids jsonb)
RETURNS boolean LANGUAGE sql IMMUTABLE SET search_path=pg_catalog,pg_temp AS $$
    SELECT CASE
        WHEN jsonb_typeof(ids) IS DISTINCT FROM 'array' THEN false
        WHEN jsonb_array_length(ids) > 10000 THEN false
        ELSE (
            SELECT count(*) = count(DISTINCT entry) AND COALESCE(bool_and(
                jsonb_typeof(entry) = 'string' AND order_id COLLATE "C" ~ '^[1-9][0-9]{0,18}$'
                    AND (length(order_id) < 19 OR order_id COLLATE "C" <= '9223372036854775807')
            ), true)
            FROM (SELECT entry, entry #>> '{}' AS order_id FROM jsonb_array_elements(ids) AS incoming(entry)) orders
        ) END;
$$;

-- The insert-only worker commits each scope's entire coverage with its receipt.
CREATE TABLE brickvault.sim_order_scan_scopes (
    scan_id uuid NOT NULL REFERENCES brickvault.sim_order_scans(id),
    filed boolean NOT NULL,
    status text NOT NULL CHECK (status IN ('read','failed','unread','interrupted')),
    reason text,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    order_ids jsonb,
    PRIMARY KEY (scan_id,filed),
    CHECK (CASE status
        WHEN 'failed' THEN reason IS NOT NULL AND reason IN ('http-error','invalid-response','unavailable')
        WHEN 'interrupted' THEN reason IS NOT DISTINCT FROM 'interrupted'
        ELSE reason IS NULL END),
    CHECK (CASE WHEN status = 'read' THEN brickvault.valid_sim_order_ids(order_ids) ELSE order_ids IS NULL END)
);
