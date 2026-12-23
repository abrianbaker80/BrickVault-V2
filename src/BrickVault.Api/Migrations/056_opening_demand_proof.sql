-- The opening ledger and the admission are immutable. Expose only the
-- sealed part of the order comparison, before any current provider reads.
-- A split allocation contributes once per claim to the original line.
CREATE VIEW brickvault.opening_demand_proof WITH (security_barrier=true) AS
WITH claims AS MATERIALIZED (
    SELECT f.run_id,f.claim_id,f.position_id,f.order_id,f.line_id,f.declared_lot,
           s.listing,s.item_number,s.condition_code,
           sum(f.quantity) OVER (PARTITION BY f.run_id,f.line_id) AS covered
    FROM brickvault.opening_fulfillment_sources f
    JOIN brickvault.opening_stock_scopes s USING (run_id,position_id)
    WHERE f.coverage='declared' AND f.picked=0 AND f.claim_slots IS NOT NULL
), orders AS (
    SELECT run_id,source AS order_id,fact,disposition,
           count(*) OVER (PARTITION BY run_id,fact->>'remote') AS remote_count
    FROM brickvault.opening_sources WHERE stream='orders'
), lines AS (
    SELECT l.*,count(*) OVER (PARTITION BY run_id,order_id) AS line_count
    FROM brickvault.opening_lines l
), attempts AS MATERIALIZED (
    -- An orphaned step cannot be ruled out for any order in the run.
    -- Collapse repeated attempts before joining them to the claims.
    SELECT DISTINCT step.run_id,target.order_id
    FROM brickvault.opening_sources step
    LEFT JOIN brickvault.opening_orders target
        ON target.run_id=step.run_id AND target.order_id::text=step.fact->>'target'
    WHERE step.stream='order_fulfillment_steps'
), evidence AS (
    SELECT f.run_id,f.claim_id,f.position_id,f.order_id,l.unit_price,l.ordered,
           seen.order_id IS NOT NULL OR orphan.run_id IS NOT NULL
             OR (o.fact->>'drive_thru_sent'='true') IS TRUE
             OR o.fact->>'packed_at' IS NOT NULL OR o.fact->>'shipped_at' IS NOT NULL
             OR (item.fact->>'packed'<>'0' OR item.fact->>'picked'<>'0') IS TRUE AS prior_attempt,
           (o.disposition='recorded' AND o.fact->>'disposition'='open' AND o.remote_count=1
            AND (o.fact->>'remote') COLLATE "C" ~ '^[1-9][0-9]{0,18}$'
            AND (length(o.fact->>'remote')<19 OR (o.fact->>'remote') COLLATE "C"<='9223372036854775807')
            AND o.fact->>'direction'='in' AND o.fact->>'status'='paid' AND o.fact->>'drive_thru_sent'='false'
            AND o.fact ?& ARRAY['packed_at','shipped_at']
            AND l.line_count=1 AND l.ordered BETWEEN 1 AND 2147483647
            AND l.ordered=l.reserved AND l.ordered=f.covered AND l.picked=0 AND l.reasons='[]'::jsonb
            AND item.stream='order_items' AND item.disposition='recorded'
            AND item.fact->>'packed'='0' AND item.fact->>'picked'='0' AND item.fact->>'reserved'=l.reserved::text
            AND item.fact->>'remote_lot'=f.listing AND item.fact->>'item_type'='PART'
            AND item.fact->>'item_no'=f.item_number AND item.fact->>'condition'=f.condition_code
            AND item.fact->>'color'=lot.fact->>'color'
            AND lot.stream='inventory_items' AND lot.disposition='recorded' AND l.lot=f.declared_lot
            AND lot.fact->>'bl_inventory_id'=f.listing AND lot.fact->>'item_type'='PART'
            AND lot.fact->>'item_no'=f.item_number AND lot.fact->>'condition'=f.condition_code) IS TRUE AS valid
    FROM claims f
    LEFT JOIN orders o ON (o.run_id,o.order_id)=(f.run_id,f.order_id)
    LEFT JOIN lines l ON (l.run_id,l.order_id,l.line_id)=(f.run_id,f.order_id,f.line_id)
    LEFT JOIN brickvault.opening_sources item ON (item.run_id,item.source)=(f.run_id,f.line_id)
    LEFT JOIN brickvault.opening_sources lot ON (lot.run_id,lot.source)=(f.run_id,l.lot)
    LEFT JOIN attempts seen ON (seen.run_id,seen.order_id)=(f.run_id,f.order_id)
    LEFT JOIN attempts orphan ON orphan.run_id=f.run_id AND orphan.order_id IS NULL
)
SELECT run_id,claim_id,position_id,order_id,prior_attempt,
       bool_and(valid AND NOT prior_attempt) OVER (PARTITION BY run_id,order_id) AS matched,
       unit_price,CASE WHEN ordered<=2147483647 THEN ordered::integer END AS ordered
FROM evidence;
REVOKE ALL ON brickvault.opening_demand_proof FROM PUBLIC;
