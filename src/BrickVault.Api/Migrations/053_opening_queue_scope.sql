-- Expand the frozen admission document once per roster reference. Joining
-- many claims or shipment lines can then reuse those positions.
CREATE OR REPLACE VIEW brickvault.opening_stock_scopes AS
WITH roster AS MATERIALIZED (
    SELECT a.run_id,x.* FROM brickvault.opening_stock_admissions a
    CROSS JOIN LATERAL jsonb_to_recordset(a.positions)
        AS x(position_id uuid,location_id uuid,catalog_id uuid,catalog_revision integer,quantity integer,
             item_number text,color_id integer,condition_code text,listing text)
)
SELECT * FROM roster;

-- Resolve eligible claim-to-position pairs before joining provider history.
-- Project the current work queue once for the orders in those pairs. Keep
-- every claim, including orders with missing or contradictory observations,
-- in the readiness checks. Nothing is cached across statements.
CREATE OR REPLACE VIEW brickvault.opening_pick_sources AS
WITH claims AS MATERIALIZED (
    SELECT f.run_id,f.line_id,f.order_id,f.claim_id,f.position_id,f.quantity,f.claim_slots,f.unit_cost_minor,
           s.location_id,s.catalog_id,s.catalog_revision,s.condition_code,s.color_id,s.item_number,s.listing
    FROM brickvault.opening_fulfillment_sources f
    JOIN brickvault.opening_stock_scopes s USING (run_id,position_id)
    WHERE f.coverage='declared' AND f.picked=0 AND f.claim_slots IS NOT NULL
), queue AS MATERIALIZED (
    SELECT order_id,revision,provider_status,payment_status,work_action,contents_trusted,allocated,pickup,
           restock_review,terms,shipping_method,address_state,total_count
    FROM brickvault.fulfillment_work_queue w
    WHERE w.order_id::text IN (
        SELECT o.fact->>'remote' FROM claims f JOIN brickvault.opening_sources o
            ON (o.run_id,o.source)=(f.run_id,f.order_id) WHERE o.stream='orders'
    )
), lines AS (
    SELECT l.*,f.fact,count(*) OVER (PARTITION BY l.run_id,l.order_id) AS line_count,
           count(*) OVER (PARTITION BY l.run_id,l.order_id,f.fact->>'remote_lot') AS listing_count
    FROM brickvault.opening_lines l JOIN brickvault.opening_sources f
        ON (f.run_id,f.source)=(l.run_id,l.line_id)
), sources AS (
    SELECT o.run_id,o.order_id,f.line_id,f.claim_id,f.position_id,f.location_id,f.catalog_id,f.catalog_revision,
           loc.code AS bin_code,f.condition_code,f.color_id,f.item_number,f.listing,
           f.quantity::integer AS reserved,f.claim_slots,f.unit_cost_minor,
           coalesce(t.units,0)::integer AS in_tote,
           f.claim_slots-coalesce(t.slots,'{}'::int4multirange) AS available,
           q.order_id AS remote_order,coalesce(q.revision,0) AS order_revision,
           sum(f.quantity) OVER (PARTITION BY o.run_id,o.order_id) AS covered,
           sum(f.quantity) OVER (PARTITION BY o.run_id,f.line_id) AS line_covered,
           l.ordered,q.total_count,
           (o.fact->>'direction'='in' AND o.fact->>'status'='paid' AND o.fact->>'drive_thru_sent'='false'
            AND (SELECT count(*) FROM brickvault.opening_sources other WHERE other.run_id=o.run_id
                 AND other.stream='orders' AND other.fact->>'remote'=o.fact->>'remote')=1
            -- A prior attempt may already have progressed fulfillment.
            -- A missing or orphan order link cannot clear the ambiguity.
            AND NOT EXISTS (
                SELECT FROM brickvault.opening_sources step
                LEFT JOIN brickvault.opening_orders target ON target.run_id=step.run_id
                     AND target.order_id=(step.fact->>'target')::uuid
                WHERE step.run_id=o.run_id AND step.stream='order_fulfillment_steps'
                  AND (target.order_id IS NULL OR target.order_id=o.order_id))
            AND q.provider_status='PAID' AND lower(q.payment_status)='received' AND q.work_action='review-line'
            AND q.contents_trusted AND q.allocated AND NOT q.pickup AND NOT q.restock_review
            -- The older snapshot has no trustworthy order currency. Require
            -- the current header, payment and lines to agree with one another.
            AND r.evidence#>>'{cost,currencyCode}'=q.terms->>'paymentCurrency'
            AND (r.evidence#>>'{cost,subtotal}')::numeric=(
                SELECT sum(price.unit_price*price.ordered) FROM brickvault.opening_lines price
                WHERE (price.run_id,price.order_id)=(o.run_id,o.order_id))
            AND nullif(btrim(q.shipping_method),'') IS NOT NULL AND q.address_state IN ('original','approved')
            AND recent.status IN ('accepted','unchanged') AND recent.revision=q.revision
            AND NOT EXISTS (SELECT FROM brickvault.sim_order_revisions earlier WHERE earlier.order_id=q.order_id
                            AND earlier.revision<q.revision AND (earlier.status<>'PAID'
                              OR earlier.evidence->'lines' IS DISTINCT FROM r.evidence->'lines'))
            AND l.line_count=r.unique_count AND l.listing_count=1 AND l.ordered=l.reserved
            AND l.fact->>'remote_lot'=f.listing AND l.fact->>'item_no'=f.item_number
            AND l.fact->>'item_type'='PART' AND l.fact->>'condition'=f.condition_code
            AND l.fact->>'color'=lot.fact->>'color'
            AND d.reason='no_historical_binding' AND d.state='review' AND d.binding_id IS NULL
            AND d.protected_quantity=0 AND d.required_quantity=l.ordered AND d.revision=q.revision
            AND NOT EXISTS (SELECT FROM brickvault.sim_lot_bindings b WHERE b.inventory_id=d.inventory_id)
            AND NOT EXISTS (SELECT FROM brickvault.fulfillment_events e WHERE e.order_id=q.order_id)
            AND EXISTS (SELECT FROM jsonb_array_elements(r.evidence->'lines') line
                        WHERE line->>'inventoryId'=f.listing AND line->>'itemType'='PART'
                          AND line->>'itemNumber'=f.item_number AND line->>'colorId'=f.color_id::text
                          AND line->>'condition'=f.condition_code AND line->>'quantity'=l.ordered::text
                          AND line->>'currencyCode'=r.evidence#>>'{cost,currencyCode}'
                          AND (line->>'unitPrice')::numeric=l.unit_price)
            AND c.revision=f.catalog_revision AND c.integration_eligible
            AND NOT EXISTS (SELECT FROM brickvault.location_registry_events e
                            WHERE e.location_id=loc.id AND e.kind='archived')) IS TRUE AS matched
    FROM claims f
    JOIN lines l ON (l.run_id,l.line_id,l.order_id)=(f.run_id,f.line_id,f.order_id)
    JOIN brickvault.opening_sources lot ON (lot.run_id,lot.source)=(l.run_id,l.lot)
    JOIN (SELECT run_id,source AS order_id,fact FROM brickvault.opening_sources WHERE stream='orders') o
        ON (o.run_id,o.order_id)=(f.run_id,f.order_id)
    JOIN brickvault.locations loc ON loc.id=f.location_id
    JOIN brickvault.catalog c ON c.id=f.catalog_id
    LEFT JOIN queue q ON q.order_id::text=o.fact->>'remote'
    LEFT JOIN brickvault.sim_order_revisions r ON (r.order_id,r.revision)=(q.order_id,q.revision)
    LEFT JOIN brickvault.current_customer_demands d ON d.order_id=q.order_id AND d.inventory_id::text=f.listing
    LEFT JOIN LATERAL (
        SELECT a.status,a.revision FROM brickvault.sim_order_read_requests req
        LEFT JOIN brickvault.sim_order_read_attempts a ON a.request_id=req.id
        WHERE req.order_id=q.order_id AND a.status IS DISTINCT FROM 'stale'
        ORDER BY req.sequence_no DESC LIMIT 1
    ) recent ON true
    LEFT JOIN LATERAL (
        SELECT sum(b.quantity) AS units,range_agg(b.slots) AS slots
        FROM brickvault.opening_pick_balances b WHERE b.run_id=f.run_id AND b.claim_id=f.claim_id
    ) t ON true
)
SELECT s.*,coalesce(bool_and(matched AND ordered=line_covered AND covered=total_count)
    OVER (PARTITION BY run_id,order_id),false) AS ready
FROM sources s;
