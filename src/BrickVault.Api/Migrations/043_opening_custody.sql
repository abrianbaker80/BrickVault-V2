-- Sealed opening custody has no supplier or delivery identity. Never turn a
-- claim into a receipt. Resolve its actual bin separately from its stated lot.
CREATE VIEW brickvault.opening_claim_assignments AS
WITH assigned AS (
    SELECT c.run_id,c.claim_id,c.line_id,l.order_id,c.placement,c.quantity,c.picked,
           CASE WHEN c.line_id IS NULL THEN (s.fact->>'lot')::uuid ELSE l.lot END AS declared_lot,
           (b.fact->>'lot')::uuid AS placed_lot,p.position_id,
           CASE WHEN c.line_id IS NULL THEN
                    s.stream='reserved_inventory' AND s.fact->>'active'='true'
                    AND (s.fact->>'quantity')::bigint=c.quantity AND c.picked=0
                ELSE s.stream='order_item_allocations' AND (s.fact->>'line')::uuid=c.line_id
                    AND (s.fact->>'reserved')::bigint=c.quantity AND (s.fact->>'picked')::bigint=c.picked
                    AND c.picked<=c.quantity AND s.fact->>'consumed' IS NULL AND s.fact->>'released' IS NULL
                    AND l.reasons='[]' AND l.uncovered=0 AND l.bridge=0
           END AND (s.fact->>'placement')::uuid=c.placement
               AND NOT r.exceptions @> jsonb_build_array(jsonb_build_object('source',c.claim_id))
               AS consistent
    FROM brickvault.opening_claims c
    JOIN brickvault.opening_seals z USING (run_id)
    JOIN brickvault.opening_runs r USING (run_id)
    JOIN brickvault.opening_sources s ON (s.run_id,s.source)=(c.run_id,c.claim_id)
    LEFT JOIN brickvault.opening_lines l ON (l.run_id,l.line_id)=(c.run_id,c.line_id)
    LEFT JOIN brickvault.opening_sources b ON (b.run_id,b.source)=(c.run_id,c.placement)
        AND b.stream='inventory_locations'
    LEFT JOIN brickvault.opening_positions p ON (p.run_id,p.lot,p.placement)=
        (c.run_id,(b.fact->>'lot')::uuid,c.placement)
)
SELECT run_id,claim_id,line_id,order_id,placement,declared_lot,placed_lot,position_id,quantity,picked,
       CASE WHEN position_id IS NULL THEN 'unresolved'
            WHEN declared_lot IS DISTINCT FROM placed_lot THEN 'mismatch'
            WHEN consistent IS NOT TRUE THEN 'review'
            ELSE 'matched' END AS assignment
FROM assigned;

-- Count picks inside customer reservations. Packed deductions and old
-- shipments are already absent from the recorded positions. No second debit.
CREATE VIEW brickvault.opening_position_custody AS
WITH claims AS (
    SELECT * FROM brickvault.opening_claim_assignments
), holds AS (
    SELECT run_id,position_id,
           sum(quantity) FILTER (WHERE line_id IS NULL) AS build_units,
           sum(quantity) FILTER (WHERE line_id IS NOT NULL) AS customer_units,
           sum(picked) AS picked_units
    FROM claims WHERE position_id IS NOT NULL GROUP BY run_id,position_id
), issues AS (
    SELECT r.run_id,e->>'source' AS source FROM brickvault.opening_runs r
    CROSS JOIN LATERAL jsonb_array_elements(r.exceptions) e
), disputed_lines AS (
    -- Verified historical links and clean cancellations retain their
    -- line fences without implying a current physical obligation.
    SELECT l.run_id,l.line_id,l.lot,s.fact->>'remote_lot' AS listing
    FROM brickvault.opening_lines l
    JOIN brickvault.opening_sources s ON (s.run_id,s.source)=(l.run_id,l.line_id)
    WHERE NOT (s.fact ? 'shipment_link')
      AND (l.reasons NOT IN ('[]','["cancelled"]') OR l.uncovered>0 OR l.bridge>0)
), disputed AS (
    SELECT run_id,declared_lot AS lot FROM claims WHERE assignment<>'matched'
    UNION
    SELECT run_id,placed_lot FROM claims WHERE assignment<>'matched' AND placed_lot IS NOT NULL
    UNION
    SELECT run_id,lot FROM disputed_lines
    UNION
    SELECT s.run_id,s.source FROM disputed_lines l
    JOIN brickvault.opening_sources s ON s.run_id=l.run_id AND s.stream='inventory_items'
         AND s.fact->>'bl_inventory_id'=l.listing
    UNION
    -- A consumed allocation or released pick can still dispute the actual
    -- bin even though it no longer contributes any active reservation.
    SELECT b.run_id,(b.fact->>'lot')::uuid FROM disputed_lines l
    JOIN brickvault.opening_sources a ON a.run_id=l.run_id AND a.stream='order_item_allocations'
         AND (a.fact->>'line')::uuid=l.line_id
    JOIN brickvault.opening_sources b ON b.run_id=a.run_id AND b.stream='inventory_locations'
         AND b.source=(a.fact->>'placement')::uuid
    WHERE a.fact->>'consumed' IS NOT NULL OR (a.fact->>'picked')::bigint>0 OR (a.fact->>'packed')::bigint>0
), amounts AS (
    SELECT p.run_id,p.position_id,p.lot,p.placement,p.location_id,p.quantity,
           coalesce(h.build_units,0) AS build_units,coalesce(h.customer_units,0) AS customer_units,
           coalesce(h.picked_units,0) AS picked_units,k.currency,k.unit_cost,k.extended_cost AS recorded_cost,
           (p.placement IS NULL OR l.placement_state<>'balanced' OR i.source IS NOT NULL
            OR d.lot IS NOT NULL OR EXISTS (SELECT FROM disputed u WHERE u.run_id=p.run_id AND u.lot IS NULL))
           AS uncertain
    FROM brickvault.opening_positions p
    JOIN brickvault.opening_seals z USING (run_id)
    JOIN brickvault.opening_lots l USING (run_id,lot)
    LEFT JOIN holds h USING (run_id,position_id)
    LEFT JOIN brickvault.opening_cost_layers k USING (run_id,position_id)
    LEFT JOIN disputed d ON (d.run_id,d.lot)=(p.run_id,p.lot)
    LEFT JOIN LATERAL (SELECT source FROM issues f WHERE f.run_id=p.run_id
        AND f.source IN (p.lot::text,p.placement::text,p.location_id::text) LIMIT 1) i ON true
), checked AS (
    SELECT a.*,bool_or(uncertain OR build_units+customer_units>quantity OR picked_units>customer_units)
           OVER (PARTITION BY run_id,lot) AS requires_review FROM amounts a
)
SELECT run_id,position_id,lot,placement,location_id,quantity,build_units,customer_units,picked_units,
       requires_review,currency,unit_cost,recorded_cost,
       CASE WHEN NOT requires_review THEN quantity-build_units-customer_units END AS unclaimed_units,
       CASE WHEN NOT requires_review THEN build_units*unit_cost END AS build_cost,
       CASE WHEN NOT requires_review THEN customer_units*unit_cost END AS customer_cost,
       CASE WHEN NOT requires_review THEN picked_units*unit_cost END AS picked_cost,
       CASE WHEN NOT requires_review THEN (quantity-build_units-customer_units)*unit_cost END AS unclaimed_cost
FROM checked;

REVOKE ALL ON brickvault.opening_claim_assignments,brickvault.opening_position_custody FROM PUBLIC;
