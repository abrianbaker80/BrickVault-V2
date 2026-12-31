ALTER TABLE brickvault.commands DROP CONSTRAINT commands_kind_check;
ALTER TABLE brickvault.commands ADD CONSTRAINT commands_kind_check CHECK (kind IN
    ('catalog','location','purchase','delivery','putaway','offer','transfer','count','hold','hold-release',
     'stock-loss','recount','offer-withdrawal','quarantine','quarantine-release','shortage-closure','stock-loss-recovery',
     'part-out','part-out-output','location-label','location-archive','location-capacity','set-inspection',
     'pooled-offer-unapplied','invoice-component','sim-lot-bind','sim-lot-retire','sim-order-lot-resolve',
     'fulfillment-custody','fulfillment-address','fulfillment-document','fulfillment-postage','fulfillment-dispatch',
     'fulfillment-closure','fulfillment-refund','financial-settlement','financial-invoice-allocation','financial-invoice-allocation-closed',
     'intake-unit-weight','catalog-visual-color','catalog-visual-image','bin-lock-policy','bin-lock','figure-repair','figure-input',
     'fulfillment-opening-pick','fulfillment-opening-pack','fulfillment-opening-handoff',
     'opening-count','opening-count-close','fulfillment-opening-reservation',
     'storage-policy','storage-item','storage-bin','build-project','project-checkout','project-return','project-use','finished-transfer','finished-inspection','finished-disposition','project-opening-link','project-opening-reservation'));

-- A voluntary hold reclassifies existing units. Releases retain the original
-- hold and use a new command for each explicit, positive quantity.
CREATE TABLE brickvault.project_opening_reservations (
    command_id uuid PRIMARY KEY REFERENCES brickvault.audit(command_id) DEFERRABLE INITIALLY DEFERRED,
    hold_id uuid NOT NULL REFERENCES brickvault.project_opening_reservations(command_id),
    revision integer NOT NULL,
    action text NOT NULL,
    project_id uuid NOT NULL,
    project_revision integer NOT NULL,
    catalog_id uuid NOT NULL REFERENCES brickvault.catalog(id),
    catalog_revision integer NOT NULL CHECK (catalog_revision>0),
    run_id uuid NOT NULL,
    position_id uuid NOT NULL,
    location_id uuid NOT NULL REFERENCES brickvault.locations(id),
    listing text NOT NULL,
    quantity integer NOT NULL CHECK (quantity>0),
    confirmed_bin_code text NOT NULL CHECK (length(confirmed_bin_code) BETWEEN 1 AND 48),
    reason text NOT NULL CHECK (length(reason) BETWEEN 1 AND 240 AND reason !~ '^[[:space:]]|[[:space:]]$|[[:cntrl:]]'),
    review_token text,
    first_scan_id uuid REFERENCES brickvault.sim_order_scans(id),
    scan_id uuid REFERENCES brickvault.sim_order_scans(id),
    first_sweep_id uuid REFERENCES brickvault.sim_inventory_sweeps(id),
    sweep_id uuid REFERENCES brickvault.sim_inventory_sweeps(id),
    count_revision integer NOT NULL,
    location_revision integer NOT NULL,
    recorded_at timestamptz NOT NULL,
    FOREIGN KEY(project_id,project_revision) REFERENCES brickvault.build_project_revisions(project_id,revision),
    FOREIGN KEY(run_id,position_id) REFERENCES brickvault.opening_positions(run_id,position_id),
    CONSTRAINT project_reservation_revision UNIQUE(hold_id,revision),
    CONSTRAINT project_reservation_invalid CHECK (
        (action='hold' AND revision=1 AND hold_id=command_id AND review_token IS NOT NULL
         AND review_token ~ '^[0-9a-f]{64}$' AND num_nonnulls(first_scan_id,scan_id,first_sweep_id,sweep_id)=4)
        OR (action='release' AND revision>1 AND hold_id<>command_id AND review_token IS NULL
            AND num_nonnulls(first_scan_id,scan_id,first_sweep_id,sweep_id)=0))
);
CREATE INDEX project_reservation_position ON brickvault.project_opening_reservations(run_id,position_id);
CREATE INDEX project_reservation_plan ON brickvault.project_opening_reservations(project_id,catalog_id,catalog_revision);

-- Count and recount state is separate from observation of a marketplace lot.
-- A witnessed exact recount may restore a valid physical witness after a move.
CREATE VIEW brickvault.project_opening_local_state AS
SELECT s.*,c.revision AS count_revision,c.location_revision,c.ledger_quantity,c.movement_version,
       (c.open_shortage_id IS NULL
        AND ((c.revision=0 AND c.movement_version=0) OR
             (w.location_revision=c.location_revision AND w.movement_version=c.movement_version
              AND w.ledger_quantity=c.ledger_quantity AND (w.action='close' OR w.counted_quantity=c.ledger_quantity)))
        AND NOT EXISTS (
            SELECT FROM brickvault.opening_recount_targets t
            JOIN brickvault.recount_results r ON (r.batch_id,r.position_id)=(t.preview_id,t.position_id)
            LEFT JOIN brickvault.opening_recount_resolutions x ON (x.batch_id,x.position_id)=(r.batch_id,r.position_id)
            WHERE (t.run_id,t.position_id)=(s.run_id,s.position_id) AND r.outcome='queued' AND x.batch_id IS NULL)
        AND NOT EXISTS (SELECT FROM brickvault.placement_positions n WHERE n.id=s.position_id)) IS TRUE AS count_ok,
       (EXISTS (SELECT FROM brickvault.catalog k WHERE (k.id,k.revision)=(s.catalog_id,s.catalog_revision) AND k.integration_eligible)
        AND NOT EXISTS (SELECT FROM brickvault.location_registry_events e WHERE e.location_id=s.location_id AND e.kind='archived')) AS current_identity
FROM brickvault.opening_stock_scopes s JOIN brickvault.opening_count_state c USING(run_id,position_id,location_id)
LEFT JOIN brickvault.opening_count_history w ON (w.run_id,w.position_id,w.revision)=(c.run_id,c.position_id,c.revision);

CREATE VIEW brickvault.project_opening_balances AS
WITH balances AS (
    SELECT hold_id,max(revision) AS revision,sum(CASE action WHEN 'hold' THEN quantity ELSE -quantity END)::integer AS remaining_quantity
    FROM brickvault.project_opening_reservations GROUP BY hold_id
)
SELECT b.hold_id,b.revision,b.remaining_quantity,h.project_id,h.project_revision,h.catalog_id,h.catalog_revision,
       h.run_id,h.position_id,h.location_id,h.listing,h.sweep_id
FROM balances b JOIN brickvault.project_opening_reservations h ON h.command_id=b.hold_id
WHERE b.remaining_quantity>0;

-- Use signed journal deltas for stock, and a separate reconciliation for the
-- frozen financial roster, keyed to the recorded location and listing.

CREATE OR REPLACE VIEW brickvault.opening_current_stock AS
SELECT s.run_id,s.position_id,s.location_id,s.listing,
       s.quantity-coalesce(h.units,0) AS on_hand,
       p.customer_units-coalesce(h.units,0)+coalesce(r.units,0) AS customer_units,
       p.build_units+coalesce(b.units,0) AS build_units,p.unclaimed_units-coalesce(r.units,0)-coalesce(b.units,0) AS unclaimed_units,
       p.currency,p.recorded_cost-coalesce(h.cost,0)/100 AS on_hand_cost,
       coalesce(h.units,0) AS shipped,coalesce(h.cost,0)/100 AS shipped_cost
FROM brickvault.opening_stock_scopes s
JOIN brickvault.opening_position_custody p USING(run_id,position_id)
LEFT JOIN (SELECT run_id,position_id,sum(quantity) AS units,sum(cost_minor) AS cost
           FROM brickvault.opening_handoff_lines GROUP BY run_id,position_id) h USING(run_id,position_id)
LEFT JOIN (SELECT run_id,position_id,sum(quantity) AS units
           FROM brickvault.opening_reservations GROUP BY run_id,position_id) r USING(run_id,position_id)
LEFT JOIN (SELECT run_id,position_id,sum(CASE action WHEN 'hold' THEN quantity ELSE -quantity END) AS units
           FROM brickvault.project_opening_reservations GROUP BY run_id,position_id) b USING(run_id,position_id);

-- Reconcile independently against the frozen roster. A reservation must
-- match the exact admitted listing and location in this projection.
CREATE OR REPLACE VIEW brickvault.financial_opening_controls AS
WITH admitted AS MATERIALIZED (
    SELECT a.run_id,x.* FROM brickvault.opening_stock_admissions a
    CROSS JOIN LATERAL jsonb_to_recordset(a.positions)
        AS x(position_id uuid,location_id uuid,catalog_id uuid,catalog_revision integer,
             listing text,item_number text,color_id integer,condition_code text,currency text,
             quantity integer,unit_cost numeric,recorded_cost numeric,build_units integer,
             unclaimed_units integer,customer_units integer)
), movements AS (
    SELECT run_id,position_id,quantity AS outside_bin,0 AS sent,0::numeric AS cost
    FROM brickvault.opening_loose_balances
    UNION ALL
    SELECT run_id,position_id,quantity,0,0 FROM brickvault.opening_parcel_balances
    UNION ALL
    SELECT run_id,position_id,0,quantity,cost_minor FROM brickvault.opening_handoff_lines
), totals AS (
    SELECT run_id,position_id,sum(outside_bin) AS in_custody,sum(sent) AS shipped,sum(cost) AS cost_minor
    FROM movements GROUP BY run_id,position_id
), reserved AS (
    SELECT run_id,position_id,location_id,listing,sum(quantity)::integer AS units
    FROM brickvault.opening_reservations GROUP BY run_id,position_id,location_id,listing
)
SELECT a.run_id,a.position_id,a.location_id,a.catalog_id,a.catalog_revision,a.listing,a.item_number,
       a.color_id,a.condition_code,a.currency,a.quantity,a.unit_cost,a.recorded_cost,a.build_units+coalesce(b.units,0) AS build_units,
       a.unclaimed_units-coalesce(r.units,0)-coalesce(b.units,0) AS unclaimed_units,
       a.customer_units+coalesce(r.units,0) AS customer_units,
       coalesce(t.in_custody,0) AS in_custody,coalesce(t.shipped,0) AS shipped,
       coalesce(t.cost_minor,0) AS shipped_minor
FROM admitted a LEFT JOIN totals t USING(run_id,position_id)
LEFT JOIN reserved r USING(run_id,position_id,location_id,listing)
LEFT JOIN (
    SELECT run_id,position_id,location_id,listing,
           (coalesce(sum(quantity) FILTER (WHERE action='hold'),0)-coalesce(sum(quantity) FILTER (WHERE action='release'),0))::integer AS units
    FROM brickvault.project_opening_reservations GROUP BY run_id,position_id,location_id,listing
) b USING(run_id,position_id,location_id,listing);

-- Use one post-admission observation boundary for both buyer and project
-- reservations. Preserve the request identities for both reads of every order.
CREATE VIEW brickvault.opening_verified_passes WITH (security_barrier=true) AS
WITH scans AS MATERIALIZED (
    SELECT * FROM brickvault.sim_order_scans ORDER BY sequence_no DESC LIMIT 2
), sweeps AS MATERIALIZED (
    SELECT * FROM brickvault.sim_inventory_sweeps ORDER BY sequence_no DESC LIMIT 2
), passes AS (
    SELECT s.id AS scan_id,s.sequence_no AS scan_no,s.started_at AS scan_start,
           f.recorded_at AS scan_end,u.order_ids AS unfiled,f.order_ids AS filed,
           w.id AS sweep_id,w.sequence_no AS sweep_no,w.started_at AS sweep_start,z.recorded_at AS sweep_end
    FROM scans s
    JOIN brickvault.sim_order_scan_scopes u ON u.scan_id=s.id AND NOT u.filed AND u.status='read'
    JOIN brickvault.sim_order_scan_scopes f ON f.scan_id=s.id AND f.filed AND f.status='read'
    CROSS JOIN sweeps w
    JOIN brickvault.sim_inventory_scopes y ON y.sweep_id=w.id AND y.scope='Y' AND y.status='read'
    JOIN brickvault.sim_inventory_scopes z ON z.sweep_id=w.id AND z.scope='S' AND z.status='read'
    WHERE s.started_at<=u.recorded_at AND u.recorded_at<=f.recorded_at AND f.recorded_at<w.started_at
      AND w.started_at<=y.recorded_at AND y.recorded_at<=z.recorded_at
), pair AS MATERIALIZED (
    SELECT a.run_id,p.scan_id AS first_scan_id,q.scan_id,p.sweep_id AS first_sweep_id,q.sweep_id,
           p.scan_start AS first_start,p.scan_end AS first_end,p.sweep_start AS first_sweep_start,
           q.scan_end,q.sweep_start,p.unfiled AS first_unfiled,p.filed AS first_filed,q.unfiled,q.filed
    FROM passes p JOIN passes q ON q.scan_no=p.scan_no+1 AND q.sweep_no=p.sweep_no+1
    JOIN brickvault.opening_stock_admissions a ON a.reservation_after<=p.scan_start
    WHERE p.sweep_end<q.scan_start AND q.sweep_start>=statement_timestamp()-interval '5 minutes'
      AND q.sweep_end<=statement_timestamp()
), sightings AS MATERIALIZED (
    -- Ordering within a scope is immaterial. Each order must occur once
    -- per scan and stay on the same side of the filing boundary.
    SELECT id::bigint AS order_id,count(*)=2 AND count(DISTINCT pass)=2
           AND bool_and(scopes.filed)=bool_or(scopes.filed) AS stable
    FROM pair p CROSS JOIN LATERAL (VALUES
        (1,false,p.first_unfiled),(1,true,p.first_filed),(2,false,p.unfiled),(2,true,p.filed)
    ) scopes(pass,filed,ids) CROSS JOIN LATERAL jsonb_array_elements_text(ids) orders(id)
    GROUP BY id
), reads AS MATERIALIZED (
    -- Retain every attempt, including missing outcomes and reads crossing
    -- a boundary. A third read cannot replace either required observation.
    SELECT r.id,r.order_id,r.sequence_no,r.started_at,a.revision,a.simulator_revision,a.status,
           count(*) OVER (PARTITION BY r.order_id) AS attempts,
           CASE WHEN r.started_at>=p.first_end AND a.finished_at<=p.first_sweep_start THEN 1
                WHEN r.started_at>=p.scan_end AND a.finished_at<=p.sweep_start THEN 2 END AS pass,
           a.status IN ('accepted','unchanged') AND h.observed_at BETWEEN r.started_at AND a.finished_at
             AND a.header_simulator_revision=a.items_simulator_revision
             AND a.header_simulator_revision=h.simulator_revision AS coherent
    FROM pair p CROSS JOIN brickvault.sim_order_read_requests r
    LEFT JOIN brickvault.sim_order_read_attempts a ON (a.request_id,a.order_id)=(r.id,r.order_id)
    LEFT JOIN brickvault.sim_order_read_headers h ON h.request_id=r.id
    WHERE r.started_at>=p.first_start OR a.finished_at>=p.first_start OR a.finished_at IS NULL
), verified AS MATERIALIZED (
    SELECT s.order_id,r.revision,r.simulator_revision,r.id AS request_id,l.id AS first_request_id
    FROM sightings s JOIN reads l ON l.order_id=s.order_id AND l.pass=1
    JOIN reads r ON r.order_id=s.order_id AND r.pass=2
    JOIN brickvault.sim_order_revisions v ON (v.order_id,v.revision)=(r.order_id,r.revision)
    WHERE s.stable AND r.attempts=2 AND l.coherent AND r.coherent AND r.status='unchanged'
      AND l.sequence_no<r.sequence_no AND l.revision=r.revision AND l.simulator_revision=r.simulator_revision
      AND NOT EXISTS (SELECT FROM brickvault.sim_order_revisions n WHERE n.order_id=r.order_id AND n.revision>r.revision)
), stable AS MATERIALIZED (
    SELECT p.* FROM pair p
    WHERE NOT EXISTS (SELECT order_id FROM sightings EXCEPT SELECT order_id FROM verified)
      AND NOT EXISTS (SELECT order_id FROM reads EXCEPT SELECT order_id FROM verified)
      AND NOT EXISTS (SELECT FROM brickvault.fulfillment_order_queue q WHERE q.revision IS NULL)
      AND NOT EXISTS (SELECT FROM brickvault.sim_order_collection_hints h
                      LEFT JOIN reads r ON r.order_id=h.order_id AND r.pass=1
                      WHERE r.id IS NULL OR h.recorded_at>=r.started_at)
      AND NOT EXISTS (
          SELECT FROM (SELECT * FROM brickvault.sim_inventory_lots WHERE sweep_id=p.first_sweep_id) l
          FULL JOIN (SELECT * FROM brickvault.sim_inventory_lots WHERE sweep_id=p.sweep_id) r USING(inventory_id)
          WHERE (l.scope,l.item_number,l.item_type,l.condition,l.completeness,l.color_id,
                 l.quantity,l.description,l.stock_room_id,l.unit_price) IS DISTINCT FROM
                (r.scope,r.item_number,r.item_type,r.condition,r.completeness,r.color_id,
                 r.quantity,r.description,r.stock_room_id,r.unit_price))
)
SELECT p.*,coalesce((SELECT jsonb_agg(to_jsonb(v) ORDER BY order_id) FROM verified v),'[]'::jsonb) AS verified
FROM stable p;

CREATE OR REPLACE VIEW brickvault.opening_reservation_evidence WITH (security_barrier=true) AS
SELECT r.order_id AS remote_order,r.revision AS order_revision,lot.inventory_id::text AS listing,
       r.total_count AS quantity,p.first_scan_id,p.scan_id,p.first_sweep_id,p.sweep_id,v.request_id
FROM brickvault.opening_verified_passes p
CROSS JOIN LATERAL jsonb_to_recordset(p.verified) v(order_id bigint,revision integer,simulator_revision integer,request_id uuid)
JOIN brickvault.sim_order_revisions r USING(order_id,revision)
JOIN brickvault.fulfillment_work_queue q USING(order_id,revision)
CROSS JOIN LATERAL jsonb_array_elements(r.evidence->'lines') line
JOIN brickvault.sim_inventory_lots lot ON lot.inventory_id::text=line->>'inventoryId'
JOIN brickvault.current_customer_demands d ON (d.order_id,d.revision,d.inventory_id)=(r.order_id,r.revision,lot.inventory_id)
WHERE lot.sweep_id=p.sweep_id AND lot.scope='Y' AND r.revision=1 AND r.status='PAID'
  AND r.simulator_revision=1 AND v.simulator_revision=1
  AND r.unique_count=1 AND r.batch_count=1 AND r.total_count BETWEEN 1 AND 1000000
  AND q.contents_trusted AND q.allocated AND NOT q.restock_review AND NOT q.pickup AND q.work_action='review-line'
  AND q.provider_status='PAID' AND lower(q.payment_status)='received'
  AND q.address_state IN ('original','approved') AND nullif(btrim(q.shipping_method),'') IS NOT NULL
  AND d.state='review' AND d.reason='no_historical_binding' AND d.binding_id IS NULL
  AND d.protected_quantity=0 AND d.required_quantity=r.total_count AND line->>'quantity'=r.total_count::text
  AND lot.item_type='PART' AND lot.completeness IS NULL AND line->>'completeness' IS NULL
  AND (line->>'itemType',line->>'itemNumber',line->>'condition',line->>'colorId',line->>'description')=
      (lot.item_type,lot.item_number,lot.condition,lot.color_id::text,lot.description)
  AND line->>'currencyCode'=q.terms->>'paymentCurrency' AND line->>'currencyCode'=r.evidence#>>'{cost,currencyCode}'
  AND (line->>'unitPrice')::numeric=lot.unit_price::numeric
  AND lot.unit_price::numeric*r.total_count=(r.evidence#>>'{cost,subtotal}')::numeric
  AND EXISTS (SELECT FROM brickvault.opening_stock_scopes s WHERE s.run_id=p.run_id
              AND (s.listing,s.item_number,s.color_id,s.condition_code)=
                  (lot.inventory_id::text,lot.item_number,lot.color_id,lot.condition))
  -- Agreement between two scans cannot erase a known buyer. Include
  -- earlier revisions too, even if the latest contents dropped this line.
  AND NOT EXISTS (SELECT FROM brickvault.sim_order_revisions known
                  WHERE known.evidence->'lines' @> jsonb_build_array(jsonb_build_object('inventoryId',lot.inventory_id::text))
                    AND NOT EXISTS (SELECT FROM jsonb_to_recordset(p.verified) seen(order_id bigint) WHERE seen.order_id=known.order_id))
  AND NOT EXISTS (SELECT FROM brickvault.sim_lot_bindings b WHERE b.inventory_id=lot.inventory_id)
  AND NOT EXISTS (SELECT FROM brickvault.opening_sources o WHERE o.run_id=p.run_id AND o.stream='orders'
                  AND o.fact->>'remote'=r.order_id::text)
  AND NOT EXISTS (SELECT FROM brickvault.opening_sources step
                  LEFT JOIN brickvault.opening_orders o ON o.run_id=step.run_id AND o.order_id::text=step.fact->>'target'
                  WHERE step.run_id=p.run_id AND step.stream='order_fulfillment_steps' AND o.order_id IS NULL)
  AND NOT EXISTS (SELECT FROM brickvault.fulfillment_events e WHERE e.order_id=r.order_id)
  AND NOT EXISTS (SELECT FROM brickvault.fulfillment_shipping_documents x WHERE x.order_id=r.order_id)
  AND NOT EXISTS (SELECT FROM brickvault.fulfillment_command_closures x WHERE x.order_id=r.order_id)
  AND NOT EXISTS (SELECT FROM brickvault.fulfillment_refund_reviews x WHERE x.order_id=r.order_id)
  AND NOT EXISTS (SELECT FROM brickvault.opening_pick_events h WHERE h.remote_order=r.order_id);

-- Every retained customer claim must match one current buyer. A removed line
-- still names the old listing in its historical revision and cannot disappear.
CREATE VIEW brickvault.project_opening_customer_claims AS
SELECT p.run_id,p.listing,p.position_id,p.remote_order,p.order_revision,p.reserved AS quantity,
           (p.ready AND proof.matched AND NOT proof.prior_attempt AND p.in_bin=p.reserved
            AND p.loose=0 AND p.packed=0 AND p.shipped=0) IS TRUE AS valid
    FROM brickvault.opening_pack_sources p
    LEFT JOIN brickvault.opening_demand_proof proof USING(run_id,claim_id,position_id,order_id)
    UNION ALL
    SELECT run_id,listing,position_id,remote_order,order_revision,quantity,true FROM brickvault.opening_reservations;

CREATE VIEW brickvault.project_opening_customers AS
WITH claims AS MATERIALIZED (
    SELECT * FROM brickvault.project_opening_customer_claims
), listings AS (
    SELECT DISTINCT run_id,listing FROM brickvault.opening_stock_scopes
), known AS MATERIALIZED (
    SELECT DISTINCT l.run_id,l.listing,h.order_id
    FROM listings l JOIN brickvault.sim_order_revisions h
        ON h.evidence->'lines' @> jsonb_build_array(jsonb_build_object('inventoryId',l.listing))
    UNION
    SELECT l.run_id,l.listing,d.order_id FROM listings l JOIN brickvault.current_customer_demands d ON d.inventory_id::text=l.listing
    UNION
    SELECT run_id,listing,remote_order FROM claims
), protected AS (
    SELECT run_id,listing,remote_order AS order_id,sum(quantity) AS units,min(order_revision) AS revision,
           bool_and(valid) AND min(order_revision)=max(order_revision) AS valid
    FROM claims GROUP BY run_id,listing,remote_order
)
SELECT k.run_id,k.listing,k.order_id,v.revision,req.id AS request_id,
           (p.valid AND a.status IN ('accepted','unchanged') AND a.revision=v.revision
            AND a.header_simulator_revision=a.items_simulator_revision AND a.simulator_revision=v.simulator_revision
            AND NOT EXISTS (SELECT FROM brickvault.sim_order_collection_hints h WHERE h.order_id=k.order_id AND h.recorded_at>=req.started_at)
            AND r.status='PAID' AND v.revision=p.revision AND r.unique_count=1 AND r.total_count=p.units
            AND r.evidence#>>'{lines,0,inventoryId}'=k.listing AND r.evidence#>>'{lines,0,quantity}'=p.units::text
            AND d.state='review' AND d.reason='no_historical_binding' AND d.binding_id IS NULL
            AND d.protected_quantity=0 AND d.required_quantity=p.units AND d.revision=v.revision
            AND q.contents_trusted AND q.allocated AND NOT q.pickup AND NOT q.restock_review AND q.work_action='review-line'
            AND q.provider_status='PAID' AND lower(q.payment_status)='received' AND q.address_state IN ('original','approved')
            AND nullif(btrim(q.shipping_method),'') IS NOT NULL AND q.terms->>'paymentCurrency'=r.evidence#>>'{cost,currencyCode}'
            AND r.evidence#>>'{lines,0,currencyCode}'=r.evidence#>>'{cost,currencyCode}'
            AND (r.evidence#>>'{lines,0,unitPrice}')::numeric*p.units=(r.evidence#>>'{cost,subtotal}')::numeric
            AND NOT EXISTS (SELECT FROM brickvault.sim_order_revisions old WHERE old.order_id=k.order_id
                            AND (old.status,old.evidence->'lines') IS DISTINCT FROM (r.status,r.evidence->'lines'))
            AND NOT EXISTS (SELECT FROM brickvault.opening_pick_events e WHERE e.remote_order=k.order_id)
            AND NOT EXISTS (SELECT FROM brickvault.fulfillment_events e WHERE e.order_id=k.order_id)
            AND NOT EXISTS (SELECT FROM brickvault.fulfillment_shipping_documents e WHERE e.order_id=k.order_id)
            AND NOT EXISTS (SELECT FROM brickvault.fulfillment_command_closures e WHERE e.order_id=k.order_id)
            AND NOT EXISTS (SELECT FROM brickvault.fulfillment_refund_reviews e WHERE e.order_id=k.order_id)) IS TRUE AS valid,
           r.evidence#>'{lines,0}' AS line
    FROM known k
    LEFT JOIN LATERAL (SELECT revision,simulator_revision FROM brickvault.sim_order_revisions
        WHERE order_id=k.order_id ORDER BY revision DESC LIMIT 1) v ON true
    LEFT JOIN LATERAL (SELECT id,started_at FROM brickvault.sim_order_read_requests
        WHERE order_id=k.order_id ORDER BY sequence_no DESC LIMIT 1) req ON true
    LEFT JOIN brickvault.sim_order_read_attempts a ON a.request_id=req.id
    LEFT JOIN protected p ON (p.run_id,p.listing,p.order_id)=(k.run_id,k.listing,k.order_id)
    LEFT JOIN brickvault.sim_order_revisions r ON (r.order_id,r.revision)=(k.order_id,v.revision)
    LEFT JOIN brickvault.fulfillment_work_queue q ON (q.order_id,q.revision)=(k.order_id,v.revision)
    LEFT JOIN brickvault.current_customer_demands d ON d.order_id=k.order_id AND d.inventory_id::text=k.listing;

CREATE VIEW brickvault.project_opening_reservation_proof WITH (security_barrier=true) AS
WITH observations AS MATERIALIZED (
    SELECT * FROM brickvault.opening_verified_passes
), scopes AS MATERIALIZED (
    SELECT * FROM brickvault.project_opening_local_state
), claims AS MATERIALIZED (
    SELECT * FROM brickvault.project_opening_customer_claims
), buyers AS MATERIALIZED (
    SELECT * FROM brickvault.project_opening_customers
), physical AS MATERIALIZED (
    SELECT s.*,stock.on_hand,stock.unclaimed_units,stock.customer_units,stock.build_units,
           (s.count_ok AND s.current_identity AND s.movement_version=0 AND s.ledger_quantity=s.quantity
            AND s.quantity=stock.on_hand AND stock.shipped=0 AND s.quantity=stock.unclaimed_units+stock.customer_units+stock.build_units
            AND least(stock.build_units,stock.customer_units,stock.unclaimed_units)>=0
            AND (control.quantity,control.customer_units,control.build_units,control.unclaimed_units,control.in_custody,control.shipped)=
                (s.quantity,stock.customer_units,stock.build_units,stock.unclaimed_units,0,0)
            AND (bins.location_id,bins.catalog_id,bins.catalog_revision,bins.quantity)=
                (s.location_id,s.catalog_id,s.catalog_revision,s.quantity)
            AND stock.customer_units=coalesce((SELECT sum(p.quantity) FROM claims p
                WHERE (p.run_id,p.listing,p.position_id)=(s.run_id,s.listing,s.position_id)),0)) IS TRUE AS reconciled
    FROM scopes s
    LEFT JOIN brickvault.opening_current_stock stock USING(run_id,position_id,location_id,listing)
    LEFT JOIN brickvault.financial_opening_controls control USING(run_id,position_id,location_id,listing)
    LEFT JOIN brickvault.physical_stock_positions bins ON bins.position_id=s.position_id AND bins.origin='opening'
), listing_state AS (
    SELECT run_id,listing,bool_and(reconciled) AS reconciled,
           jsonb_agg(jsonb_build_array(position_id,catalog_id,catalog_revision,location_id,location_revision,
               count_revision,movement_version,on_hand,unclaimed_units,customer_units,build_units) ORDER BY position_id) AS balances
    FROM physical GROUP BY run_id,listing
), history AS (
    SELECT run_id,listing,jsonb_agg(command_id ORDER BY command_id) AS events
    FROM brickvault.project_opening_reservations GROUP BY run_id,listing
)
SELECT s.run_id,s.position_id,obs.first_scan_id,obs.scan_id,obs.first_sweep_id,obs.sweep_id,
       obs.sweep_start+interval '5 minutes' AS expires_at,
       encode(sha256(convert_to(jsonb_build_array(s.run_id,s.position_id,s.listing,obs.first_scan_id,obs.scan_id,
            obs.first_sweep_id,obs.sweep_id,extract(epoch FROM obs.sweep_start),obs.verified,all_bins.balances,history.events)::text,'UTF8')),'hex') AS review_token
FROM physical s JOIN listing_state all_bins USING(run_id,listing)
JOIN observations obs USING(run_id)
JOIN brickvault.sim_inventory_lots lot ON lot.sweep_id=obs.sweep_id AND lot.inventory_id::text=s.listing
LEFT JOIN history USING(run_id,listing)
WHERE s.unclaimed_units>0 AND all_bins.reconciled AND lot.scope='S' AND lot.stock_room_id='A'
  AND lot.item_type='PART' AND lot.completeness IS NULL AND lot.unit_price IS NOT NULL
  AND NOT EXISTS (SELECT FROM scopes p WHERE (p.run_id,p.listing)=(s.run_id,s.listing)
                  AND (p.item_number,p.color_id,p.condition_code) IS DISTINCT FROM (lot.item_number,lot.color_id,lot.condition))
  AND NOT EXISTS (SELECT FROM buyers b WHERE (b.run_id,b.listing)=(s.run_id,s.listing)
      AND (b.valid AND obs.verified @> jsonb_build_array(jsonb_build_object('order_id',b.order_id,
               'revision',b.revision,'request_id',b.request_id)) AND (b.line->>'itemType',b.line->>'itemNumber',b.line->>'colorId',b.line->>'condition',b.line->>'description')=
                (lot.item_type,lot.item_number,lot.color_id::text,lot.condition,lot.description)
           AND b.line->>'completeness' IS NULL AND (b.line->>'unitPrice')::numeric=lot.unit_price::numeric) IS NOT TRUE)
  AND NOT EXISTS (SELECT FROM brickvault.sim_lot_bindings b WHERE b.inventory_id=lot.inventory_id)
  AND NOT EXISTS (SELECT FROM brickvault.opening_sources step LEFT JOIN brickvault.opening_orders o
                  ON o.run_id=step.run_id AND o.order_id::text=step.fact->>'target'
                  WHERE step.run_id=s.run_id AND step.stream='order_fulfillment_steps' AND o.order_id IS NULL);

-- A posted hold survives the observation window. For planning credit compare
-- its original lot with the latest observed lot and current protected buyers.
-- An unread hint can introduce an order on any listing until its contents arrive.
CREATE VIEW brickvault.current_project_opening_reservations AS
WITH market AS MATERIALIZED (
    SELECT w.id FROM (SELECT id FROM brickvault.sim_inventory_sweeps ORDER BY sequence_no DESC LIMIT 1) w
    JOIN brickvault.sim_inventory_scopes y ON y.sweep_id=w.id AND y.scope='Y' AND y.status='read'
    JOIN brickvault.sim_inventory_scopes z ON z.sweep_id=w.id AND z.scope='S' AND z.status='read'
), discovery AS MATERIALIZED (
    SELECT u.order_ids||f.order_ids AS orders FROM (SELECT id FROM brickvault.sim_order_scans ORDER BY sequence_no DESC LIMIT 1) s
    JOIN brickvault.sim_order_scan_scopes u ON u.scan_id=s.id AND NOT u.filed AND u.status='read'
    JOIN brickvault.sim_order_scan_scopes f ON f.scan_id=s.id AND f.filed AND f.status='read'
), uncertain AS MATERIALIZED (
    SELECT EXISTS (SELECT FROM brickvault.fulfillment_order_queue q WHERE q.revision IS NULL)
        OR EXISTS (
            SELECT FROM (SELECT order_id,max(recorded_at) AS hinted FROM brickvault.sim_order_collection_hints GROUP BY order_id) h
            LEFT JOIN LATERAL (SELECT id,started_at FROM brickvault.sim_order_read_requests
                               WHERE order_id=h.order_id ORDER BY sequence_no DESC LIMIT 1) req ON true
            LEFT JOIN brickvault.sim_order_read_attempts a ON a.request_id=req.id
            WHERE (h.hinted<req.started_at AND a.status IN ('accepted','unchanged')
                   AND a.header_simulator_revision=a.items_simulator_revision) IS NOT TRUE)
        OR EXISTS (SELECT FROM brickvault.sim_order_read_requests req
                   WHERE NOT EXISTS (SELECT FROM brickvault.sim_order_revisions r WHERE r.order_id=req.order_id)) AS pending
), buyers AS MATERIALIZED (
    SELECT * FROM brickvault.project_opening_customers
)
SELECT h.hold_id,h.revision,h.remaining_quantity,h.project_id,h.project_revision,h.catalog_id,h.catalog_revision,
       h.run_id,h.position_id,h.location_id,h.listing,
       (s.current_identity AND s.count_ok AND s.movement_version=0 AND NOT hints.pending AND discovery.orders IS NOT NULL
        AND lot.inventory_id IS NOT NULL AND lot.scope='S' AND lot.stock_room_id='A'
        AND (lot.scope,lot.item_number,lot.item_type,lot.condition,lot.completeness,lot.color_id,
             lot.quantity,lot.description,lot.stock_room_id,lot.unit_price) IS NOT DISTINCT FROM
            (original.scope,original.item_number,original.item_type,original.condition,original.completeness,original.color_id,
             original.quantity,original.description,original.stock_room_id,original.unit_price)
        AND NOT EXISTS (SELECT FROM buyers b WHERE (b.run_id,b.listing)=(h.run_id,h.listing)
            AND (b.valid AND discovery.orders ? b.order_id::text
                 AND (b.line->>'itemType',b.line->>'itemNumber',b.line->>'colorId',b.line->>'condition',b.line->>'description')=
                     (lot.item_type,lot.item_number,lot.color_id::text,lot.condition,lot.description)
                 AND b.line->>'completeness' IS NULL AND (b.line->>'unitPrice')::numeric=lot.unit_price::numeric) IS NOT TRUE)
        ) IS TRUE AS credited
FROM brickvault.project_opening_balances h
LEFT JOIN brickvault.project_opening_local_state s USING(run_id,position_id,location_id)
CROSS JOIN uncertain hints LEFT JOIN discovery ON true LEFT JOIN market ON true
LEFT JOIN brickvault.sim_inventory_lots lot ON lot.sweep_id=market.id AND lot.inventory_id::text=h.listing
LEFT JOIN brickvault.sim_inventory_lots original ON original.sweep_id=h.sweep_id AND original.inventory_id::text=h.listing;

CREATE VIEW brickvault.project_opening_eligibility WITH (security_barrier=true) AS
SELECT run_id,position_id,review_token,expires_at FROM brickvault.project_opening_reservation_proof;

CREATE OR REPLACE FUNCTION brickvault.project_opening_held(plan_id uuid,item_id uuid,item_revision integer)
RETURNS bigint LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
    SELECT (SELECT coalesce(sum(h.remaining_quantity),0)
            FROM brickvault.stock_build_holds link JOIN brickvault.current_build_holds h ON h.id=link.id
            JOIN brickvault.placement_positions p ON p.id=h.position_id
            WHERE link.project_id=plan_id AND (p.catalog_id,p.catalog_revision)=(item_id,item_revision))
         + (SELECT coalesce(sum(quantity),0) FROM brickvault.current_project_opening_links
            WHERE project_id=plan_id AND (catalog_id,catalog_revision)=(item_id,item_revision))
         + (SELECT coalesce(sum(CASE action WHEN 'hold' THEN quantity ELSE -quantity END),0)
            FROM brickvault.project_opening_reservations
            WHERE project_id=plan_id AND (catalog_id,catalog_revision)=(item_id,item_revision));
$$;

CREATE VIEW brickvault.project_opening_protected_lines AS
SELECT project_id,catalog_id,catalog_revision FROM brickvault.current_project_opening_links
UNION
SELECT project_id,catalog_id,catalog_revision FROM brickvault.project_opening_reservations
GROUP BY project_id,catalog_id,catalog_revision HAVING sum(CASE action WHEN 'hold' THEN quantity ELSE -quantity END)>0;

CREATE OR REPLACE FUNCTION brickvault.guard_receipt_opening_limit() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE item uuid; recorded integer; required_units integer;
BEGIN
    IF NEW.project_id IS NULL THEN RETURN NEW; END IF;
    IF current_setting('transaction_isolation') NOT IN ('read committed','read uncommitted') THEN
        RAISE check_violation USING CONSTRAINT='project_hold_limit';
    END IF;
    PERFORM pg_advisory_xact_lock(8503,hashtext(NEW.project_id::text));
    SELECT p.catalog_id,p.catalog_revision INTO STRICT item,recorded FROM brickvault.placement_positions p WHERE p.id=NEW.position_id;
    IF EXISTS (SELECT FROM brickvault.project_opening_protected_lines WHERE project_id=NEW.project_id
               AND (catalog_id,catalog_revision)=(item,recorded)) THEN
        SELECT (v->>'quantity')::integer INTO STRICT required_units FROM brickvault.build_project_revisions plan
        CROSS JOIN LATERAL jsonb_array_elements(plan.lines) v
        WHERE (plan.project_id,plan.revision)=(NEW.project_id,NEW.project_revision)
          AND (v#>>'{catalog,id}')::uuid=item AND (v#>>'{catalog,revision}')::integer=recorded;
        IF brickvault.project_opening_held(NEW.project_id,item,recorded)+NEW.quantity>required_units THEN
            RAISE check_violation USING CONSTRAINT='project_hold_limit';
        END IF;
    END IF;
    RETURN NEW;
END $$;

-- After the row triggers have prepared the new lines and inherited workflow,
-- no linked pieces may be orphaned by a smaller requirement or closed plan.
CREATE OR REPLACE FUNCTION brickvault.guard_opening_project_edit() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF current_setting('transaction_isolation') NOT IN ('read committed','read uncommitted') THEN
        RAISE check_violation USING CONSTRAINT='project_holds_outstanding';
    END IF;
    PERFORM pg_advisory_xact_lock(8503,hashtext(NEW.project_id::text));
    IF EXISTS (
        SELECT FROM (
            SELECT catalog_id,catalog_revision FROM brickvault.project_opening_protected_lines WHERE project_id=NEW.project_id
        ) h WHERE NEW.archived OR NEW.build_status='completed' OR NOT EXISTS (
            SELECT FROM jsonb_array_elements(NEW.lines) v
            WHERE (v#>>'{catalog,id}')::uuid=h.catalog_id AND (v#>>'{catalog,revision}')::integer=h.catalog_revision
              AND (v->>'quantity')::integer>=brickvault.project_opening_held(NEW.project_id,h.catalog_id,h.catalog_revision)
        )
    ) THEN RAISE check_violation USING CONSTRAINT='project_holds_outstanding'; END IF;
    RETURN NULL;
END $$;

-- Customer-driven hold release already holds 65 and 66 before the project lock.
CREATE OR REPLACE FUNCTION brickvault.guard_project_opening_link() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    witness brickvault.project_opening_claims%ROWTYPE;
    prior brickvault.project_opening_links%ROWTYPE;
    plan brickvault.build_project_revisions%ROWTYPE;
    required_units integer;
BEGIN
    IF current_setting('transaction_isolation') NOT IN ('read committed','read uncommitted') THEN
        RAISE check_violation USING CONSTRAINT='project_opening_stale';
    END IF;
    -- 65 serializes opening writers across distinct destination plans. Counts
    -- and recounts use 65 then 66; archives and label edits lock the bin row.
    PERFORM pg_advisory_xact_lock_shared(471139,145);
    PERFORM pg_advisory_xact_lock(471139,65);
    PERFORM pg_advisory_xact_lock(471139,66);
    PERFORM pg_advisory_xact_lock(8503,hashtext(NEW.project_id::text));
    PERFORM brickvault.confirm_location_label(NEW.location_id,NEW.confirmed_bin_code,false,'project_opening_confirmation');
    PERFORM 1 FROM brickvault.catalog WHERE id=NEW.catalog_id FOR SHARE;
    SELECT * INTO witness FROM brickvault.project_opening_claims WHERE run_id=NEW.run_id AND claim_id=NEW.claim_id;
    IF NOT FOUND OR (witness.position_id,witness.location_id,witness.catalog_id,witness.catalog_revision,
                     witness.source_project_id,witness.quantity) IS DISTINCT FROM
                    (NEW.position_id,NEW.location_id,NEW.catalog_id,NEW.catalog_revision,NEW.source_project_id,NEW.quantity) THEN
        RAISE check_violation USING CONSTRAINT='project_opening_ineligible';
    END IF;
    IF witness.project_number IS DISTINCT FROM NEW.confirmed_project_number THEN
        RAISE check_violation USING CONSTRAINT='project_opening_confirmation';
    END IF;
    SELECT * INTO prior FROM brickvault.project_opening_links WHERE run_id=NEW.run_id AND claim_id=NEW.claim_id
        ORDER BY revision DESC LIMIT 1;
    SELECT * INTO plan FROM brickvault.build_project_revisions WHERE project_id=NEW.project_id ORDER BY revision DESC LIMIT 1;
    IF NOT FOUND OR NEW.project_revision IS DISTINCT FROM plan.revision
       OR NEW.revision::bigint IS DISTINCT FROM coalesce(prior.revision,0)::bigint+1 THEN
        RAISE check_violation USING CONSTRAINT='project_opening_stale';
    END IF;
    IF NEW.action='unlink' THEN
        IF prior.action IS DISTINCT FROM 'link' OR prior.project_id IS DISTINCT FROM NEW.project_id THEN
            RAISE check_violation USING CONSTRAINT='project_opening_conflict';
        END IF;
    ELSIF NEW.action='link' THEN
        IF NOT witness.eligible OR plan.archived OR plan.build_status='completed' THEN
            RAISE check_violation USING CONSTRAINT='project_opening_ineligible';
        END IF;
        IF prior.action='link' OR EXISTS (
            SELECT FROM brickvault.current_project_opening_links
            WHERE run_id=NEW.run_id AND source_project_id=NEW.source_project_id AND project_id<>NEW.project_id
        ) THEN RAISE check_violation USING CONSTRAINT='project_opening_conflict'; END IF;
        SELECT (v->>'quantity')::integer INTO required_units FROM jsonb_array_elements(plan.lines) v
            WHERE (v#>>'{catalog,id}')::uuid=NEW.catalog_id AND (v#>>'{catalog,revision}')::integer=NEW.catalog_revision;
        IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='project_opening_ineligible'; END IF;
        IF brickvault.project_opening_held(NEW.project_id,NEW.catalog_id,NEW.catalog_revision)+NEW.quantity>required_units THEN
            RAISE check_violation USING CONSTRAINT='project_hold_limit';
        END IF;
    ELSE
        RAISE check_violation USING CONSTRAINT='project_opening_invalid';
    END IF;
    NEW.recorded_at:=clock_timestamp();
    RETURN NEW;
END $$;

CREATE FUNCTION brickvault.guard_project_opening_reservation() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    plan brickvault.build_project_revisions%ROWTYPE;
    origin brickvault.project_opening_local_state%ROWTYPE;
    active brickvault.project_opening_balances%ROWTYPE;
    proof brickvault.project_opening_reservation_proof%ROWTYPE;
    required_units integer;
    available integer;
BEGIN
    IF current_setting('transaction_isolation') NOT IN ('read committed','read uncommitted') THEN
        RAISE check_violation USING CONSTRAINT='project_reservation_stale';
    END IF;
    PERFORM pg_advisory_xact_lock_shared(471139,145);
    PERFORM pg_advisory_xact_lock(471139,64);
    PERFORM pg_advisory_xact_lock(471139,65);
    PERFORM pg_advisory_xact_lock(471139,66);
    PERFORM pg_advisory_xact_lock(471139,63);
    PERFORM pg_advisory_xact_lock(8503,hashtext(NEW.project_id::text));

    -- An archived sibling or concurrent catalog amendment matters across the
    -- whole listing. Use deterministic row order before reading the proof.
    PERFORM 1 FROM brickvault.locations l WHERE l.id IN (
        SELECT s.location_id FROM brickvault.opening_stock_scopes s WHERE (s.run_id,s.listing)=(NEW.run_id,NEW.listing))
        ORDER BY l.id FOR SHARE;
    PERFORM 1 FROM brickvault.catalog c WHERE c.id IN (
        SELECT s.catalog_id FROM brickvault.opening_stock_scopes s WHERE (s.run_id,s.listing)=(NEW.run_id,NEW.listing))
        ORDER BY c.id FOR SHARE;
    PERFORM brickvault.confirm_location_label(NEW.location_id,NEW.confirmed_bin_code,false,'project_reservation_confirmation');
    SELECT * INTO plan FROM brickvault.build_project_revisions WHERE project_id=NEW.project_id ORDER BY revision DESC LIMIT 1;
    IF NOT FOUND OR plan.revision IS DISTINCT FROM NEW.project_revision THEN
        RAISE check_violation USING CONSTRAINT='project_reservation_stale';
    END IF;
    SELECT * INTO origin FROM brickvault.project_opening_local_state s
        WHERE (s.run_id,s.position_id,s.listing,s.location_id,s.catalog_id,s.catalog_revision)=
              (NEW.run_id,NEW.position_id,NEW.listing,NEW.location_id,NEW.catalog_id,NEW.catalog_revision);
    IF NOT FOUND OR NOT origin.count_ok THEN RAISE check_violation USING CONSTRAINT='project_reservation_ineligible'; END IF;
    NEW.count_revision:=origin.count_revision;
    NEW.location_revision:=origin.location_revision;
    IF NEW.action='hold' THEN
        IF plan.archived OR plan.build_status='completed' OR NEW.hold_id<>NEW.command_id OR NEW.revision<>1 THEN
            RAISE check_violation USING CONSTRAINT='project_reservation_invalid';
        END IF;
        SELECT (v->>'quantity')::integer INTO required_units FROM jsonb_array_elements(plan.lines) v
            WHERE (v#>>'{catalog,id}')::uuid=NEW.catalog_id AND (v#>>'{catalog,revision}')::integer=NEW.catalog_revision;
        IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='project_reservation_ineligible'; END IF;
        IF brickvault.project_opening_held(NEW.project_id,NEW.catalog_id,NEW.catalog_revision)+NEW.quantity>required_units THEN
            RAISE check_violation USING CONSTRAINT='project_hold_limit';
        END IF;
        SELECT * INTO proof FROM brickvault.project_opening_reservation_proof s
            WHERE (s.run_id,s.position_id)=(NEW.run_id,NEW.position_id);
        IF NOT FOUND OR proof.review_token IS DISTINCT FROM NEW.review_token THEN
            RAISE check_violation USING CONSTRAINT='project_reservation_stale';
        END IF;
        SELECT s.unclaimed_units INTO STRICT available FROM brickvault.opening_current_stock s
            WHERE (s.run_id,s.position_id)=(NEW.run_id,NEW.position_id);
        IF NEW.quantity>available THEN RAISE check_violation USING CONSTRAINT='project_reservation_ineligible'; END IF;
        NEW.first_scan_id:=proof.first_scan_id;
        NEW.scan_id:=proof.scan_id;
        NEW.first_sweep_id:=proof.first_sweep_id;
        NEW.sweep_id:=proof.sweep_id;
    ELSIF NEW.action='release' THEN
        SELECT * INTO active FROM brickvault.project_opening_balances WHERE hold_id=NEW.hold_id;
        IF NOT FOUND OR active.revision::bigint+1<>NEW.revision OR
           (active.project_id,active.catalog_id,active.catalog_revision,active.run_id,active.position_id,active.location_id,active.listing)
            IS DISTINCT FROM (NEW.project_id,NEW.catalog_id,NEW.catalog_revision,NEW.run_id,NEW.position_id,NEW.location_id,NEW.listing)
        THEN RAISE check_violation USING CONSTRAINT='project_reservation_stale'; END IF;
        IF NEW.quantity>active.remaining_quantity OR NOT EXISTS (
            SELECT FROM brickvault.opening_current_stock s
            JOIN brickvault.financial_opening_controls a USING(run_id,position_id,location_id,listing)
            WHERE (s.run_id,s.position_id)=(NEW.run_id,NEW.position_id) AND s.build_units>=active.remaining_quantity
              AND s.on_hand-a.in_custody=origin.ledger_quantity AND s.customer_units>=a.in_custody
              AND (s.build_units,s.unclaimed_units,s.customer_units)=(a.build_units,a.unclaimed_units,a.customer_units-a.shipped)
              AND s.build_units+s.unclaimed_units+s.customer_units=s.on_hand
              AND least(s.unclaimed_units,s.customer_units,s.build_units)>=0)
        THEN RAISE check_violation USING CONSTRAINT='project_reservation_ineligible'; END IF;
    ELSE
        RAISE check_violation USING CONSTRAINT='project_reservation_invalid';
    END IF;
    NEW.recorded_at:=clock_timestamp();
    IF NEW.action='hold' AND proof.expires_at<=NEW.recorded_at THEN
        RAISE check_violation USING CONSTRAINT='project_reservation_stale';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER guard_project_opening_reservation BEFORE INSERT ON brickvault.project_opening_reservations
FOR EACH ROW EXECUTE FUNCTION brickvault.guard_project_opening_reservation();

CREATE FUNCTION brickvault.require_project_opening_reservation() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM brickvault.project_opening_reservations e JOIN brickvault.commands c USING(command_id)
        JOIN brickvault.audit a USING(command_id)
        WHERE e.command_id=NEW.command_id AND c.kind='project-opening-reservation' AND c.entity_id=e.hold_id
          AND c.revision=e.revision AND NOT EXISTS (SELECT FROM brickvault.jobs j WHERE j.command_id=e.command_id)
    ) THEN RAISE check_violation USING CONSTRAINT='project_reservation_receipt'; END IF;
    RETURN NULL;
END $$;

CREATE OR REPLACE FUNCTION brickvault.reject_project_opening_job() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF EXISTS (SELECT FROM brickvault.commands WHERE command_id=NEW.command_id AND kind='project-opening-link')
    THEN RAISE check_violation USING CONSTRAINT='project_opening_receipt'; END IF;
    IF EXISTS (SELECT FROM brickvault.commands WHERE command_id=NEW.command_id AND kind='project-opening-reservation')
    THEN RAISE check_violation USING CONSTRAINT='project_reservation_receipt'; END IF;
    RETURN NULL;
END $$;

CREATE FUNCTION brickvault.protect_project_opening_reservation() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF TG_TABLE_NAME='audit' THEN
        IF NOT EXISTS (SELECT FROM brickvault.project_opening_reservations WHERE command_id=OLD.command_id) THEN RETURN NEW; END IF;
    END IF;
    RAISE check_violation USING CONSTRAINT='immutable_project_opening_reservation';
END $$;

CREATE CONSTRAINT TRIGGER require_project_opening_reservation AFTER INSERT ON brickvault.project_opening_reservations
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION brickvault.require_project_opening_reservation();
CREATE CONSTRAINT TRIGGER require_project_opening_reservation_event AFTER INSERT ON brickvault.commands
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.kind='project-opening-reservation')
    EXECUTE FUNCTION brickvault.require_project_opening_reservation();
CREATE TRIGGER protect_project_opening_reservation BEFORE UPDATE OR DELETE ON brickvault.project_opening_reservations
    FOR EACH ROW EXECUTE FUNCTION brickvault.protect_project_opening_reservation();
CREATE TRIGGER protect_project_opening_reservation_history BEFORE TRUNCATE ON brickvault.project_opening_reservations
    FOR EACH STATEMENT EXECUTE FUNCTION brickvault.protect_project_opening_reservation();
CREATE TRIGGER protect_project_opening_reservation_command BEFORE UPDATE ON brickvault.commands
    FOR EACH ROW WHEN (OLD.kind='project-opening-reservation' OR NEW.kind='project-opening-reservation')
    EXECUTE FUNCTION brickvault.protect_project_opening_reservation();
CREATE TRIGGER protect_project_opening_reservation_audit BEFORE UPDATE ON brickvault.audit
    FOR EACH ROW EXECUTE FUNCTION brickvault.protect_project_opening_reservation();

REVOKE ALL ON brickvault.project_opening_reservations,brickvault.current_project_opening_reservations,
    brickvault.project_opening_balances,brickvault.project_opening_customer_claims,brickvault.project_opening_customers,
    brickvault.project_opening_local_state,brickvault.project_opening_protected_lines,brickvault.opening_verified_passes,
    brickvault.project_opening_reservation_proof,brickvault.project_opening_eligibility FROM PUBLIC,bv_api,bv_worker;
GRANT SELECT ON brickvault.project_opening_reservations,brickvault.current_project_opening_reservations,
    brickvault.project_opening_eligibility TO bv_api;
GRANT INSERT(command_id,hold_id,revision,action,project_id,project_revision,catalog_id,catalog_revision,
    run_id,position_id,location_id,listing,quantity,confirmed_bin_code,reason,review_token)
    ON brickvault.project_opening_reservations TO bv_api;
REVOKE ALL ON FUNCTION brickvault.guard_project_opening_reservation(),brickvault.require_project_opening_reservation(),
    brickvault.protect_project_opening_reservation() FROM PUBLIC,bv_api,bv_worker;
