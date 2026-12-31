-- Checkout preserves the recorded hold and basis. Inspected return restores the
-- exact units to the admitted bin and releases that quantity from the hold.
ALTER TABLE brickvault.project_opening_reservations
    ADD COLUMN project_location_id uuid REFERENCES brickvault.locations(id),
    ADD COLUMN project_location_revision integer,
    ADD COLUMN confirmed_project_bin_code text,
    ADD COLUMN inspected boolean,
    ADD COLUMN reviewed_catalog_revision integer,
    ADD CONSTRAINT project_reservation_review_identity CHECK (
        reviewed_catalog_revision IS NULL OR (action='return' AND inspected IS TRUE AND reviewed_catalog_revision>catalog_revision)),
    DROP CONSTRAINT project_reservation_invalid;

ALTER TABLE brickvault.project_opening_reservations
    ADD CONSTRAINT project_reservation_invalid CHECK (
        ((action='hold' AND revision=1 AND hold_id=command_id AND review_token IS NOT NULL
          AND review_token ~ '^[0-9a-f]{64}$' AND num_nonnulls(first_scan_id,scan_id,first_sweep_id,sweep_id)=4)
         OR (action IN ('release','checkout','return') AND revision>1 AND hold_id<>command_id AND review_token IS NULL
          AND num_nonnulls(first_scan_id,scan_id,first_sweep_id,sweep_id)=CASE WHEN action='checkout' THEN 4 ELSE 0 END))
        AND ((action IN ('hold','release') AND num_nonnulls(project_location_id,project_location_revision,confirmed_project_bin_code,inspected)=0)
         OR (action IN ('checkout','return') AND num_nonnulls(project_location_id,project_location_revision,confirmed_project_bin_code,inspected)=4
          AND project_location_id<>location_id AND project_location_revision>0
          AND length(confirmed_project_bin_code) BETWEEN 1 AND 48 AND inspected=(action='return'))));

CREATE INDEX project_opening_custody_history ON brickvault.project_opening_reservations(run_id,position_id,count_revision)
    WHERE action IN ('checkout','return');

CREATE OR REPLACE VIEW brickvault.project_opening_balances AS
WITH balances AS (
    SELECT hold_id,max(revision) AS revision,
        sum(CASE action WHEN 'hold' THEN quantity WHEN 'checkout' THEN 0 ELSE -quantity END)::integer AS remaining_quantity,
        sum(CASE action WHEN 'checkout' THEN quantity WHEN 'return' THEN -quantity ELSE 0 END)::integer AS checked_out,
        max(revision) FILTER (WHERE action='checkout') AS latest_checkout
    FROM brickvault.project_opening_reservations GROUP BY hold_id
)
SELECT b.hold_id,b.revision,b.remaining_quantity,h.project_id,h.project_revision,h.catalog_id,h.catalog_revision,
       h.run_id,h.position_id,h.location_id,h.listing,h.sweep_id,b.checked_out,
       CASE WHEN b.checked_out>0 THEN custody.project_location_id END AS project_location_id
FROM balances b JOIN brickvault.project_opening_reservations h ON h.command_id=b.hold_id
LEFT JOIN brickvault.project_opening_reservations custody ON custody.hold_id=b.hold_id AND custody.revision=b.latest_checkout
WHERE b.remaining_quantity>0;

-- Original position and bin remain the stable financial identity. Synthetic
-- physical custody positions are keyed to the original hold's command ID.
CREATE VIEW brickvault.project_opening_custody AS
SELECT hold_id,revision,project_id,catalog_id,catalog_revision,run_id,position_id,location_id,listing,project_location_id,checked_out
FROM brickvault.project_opening_balances WHERE checked_out>0;

CREATE OR REPLACE VIEW brickvault.opening_count_state AS
WITH movements AS (
    SELECT run_id,position_id,count(*)::integer AS events,
           sum(CASE WHEN action='pick' THEN quantity ELSE -quantity END) AS outside_bin
    FROM brickvault.opening_pick_events WHERE action IN ('pick','inspect-return') GROUP BY run_id,position_id
), project_moves AS (
    SELECT run_id,position_id,count(*)::integer AS events,
           sum(CASE WHEN action='checkout' THEN quantity ELSE -quantity END) AS outside_bin
    FROM brickvault.project_opening_reservations WHERE action IN ('checkout','return') GROUP BY run_id,position_id
)
SELECT s.run_id,s.position_id,s.location_id,coalesce(e.revision,0) AS revision,
       coalesce(m.events,0)+coalesce(p.events,0) AS movement_version,l.revision AS location_revision,
       (s.quantity-coalesce(m.outside_bin,0)-coalesce(p.outside_bin,0))::integer AS ledger_quantity,e.open_shortage_id,
       coalesce(m.events,0) AS customer_movement_version
FROM brickvault.opening_stock_scopes s JOIN brickvault.locations l ON l.id=s.location_id
LEFT JOIN movements m USING(run_id,position_id) LEFT JOIN project_moves p USING(run_id,position_id)
LEFT JOIN LATERAL (
    SELECT revision,open_shortage_id FROM brickvault.opening_count_events
    WHERE run_id=s.run_id AND position_id=s.position_id ORDER BY revision DESC LIMIT 1
) e ON true;

-- The recorded scans and inspected returns bridge only their own witnessed
-- deltas. A buyer movement, new shortage, changed bin revision or pending
-- recount still invalidates an earlier count.
CREATE OR REPLACE VIEW brickvault.project_opening_local_state AS
SELECT s.*,c.revision AS count_revision,c.location_revision,c.ledger_quantity,c.movement_version,
       (c.open_shortage_id IS NULL
        AND ((c.revision=0 AND c.movement_version=movement.events) OR
             (w.location_revision=c.location_revision AND w.movement_version+movement.events=c.movement_version
              AND w.ledger_quantity-movement.outside_bin=c.ledger_quantity AND (w.action='close' OR w.counted_quantity=w.ledger_quantity)))
        AND NOT EXISTS (
            SELECT FROM brickvault.opening_recount_targets t
            JOIN brickvault.recount_results r ON (r.batch_id,r.position_id)=(t.preview_id,t.position_id)
            LEFT JOIN brickvault.opening_recount_resolutions x ON (x.batch_id,x.position_id)=(r.batch_id,r.position_id)
            WHERE (t.run_id,t.position_id)=(s.run_id,s.position_id) AND r.outcome='queued' AND x.batch_id IS NULL)
        AND NOT EXISTS (SELECT FROM brickvault.placement_positions n WHERE n.id=s.position_id)) IS TRUE AS count_ok,
       (EXISTS (SELECT FROM brickvault.catalog k WHERE (k.id,k.revision)=(s.catalog_id,s.catalog_revision) AND k.integration_eligible)
        AND NOT EXISTS (SELECT FROM brickvault.location_registry_events e WHERE e.location_id=s.location_id AND e.kind='archived')) AS current_identity,
       c.customer_movement_version
FROM brickvault.opening_stock_scopes s JOIN brickvault.opening_count_state c USING(run_id,position_id,location_id)
LEFT JOIN brickvault.opening_count_history w ON (w.run_id,w.position_id,w.revision)=(c.run_id,c.position_id,c.revision)
CROSS JOIN LATERAL (
    SELECT count(*) AS events,coalesce(sum(CASE e.action WHEN 'checkout' THEN e.quantity ELSE -e.quantity END),0) AS outside_bin
    FROM brickvault.project_opening_reservations e
    WHERE (e.run_id,e.position_id,e.count_revision)=(c.run_id,c.position_id,c.revision)
      AND e.action IN ('checkout','return')
) movement;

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
LEFT JOIN (SELECT run_id,position_id,sum(CASE action WHEN 'hold' THEN quantity WHEN 'checkout' THEN 0 ELSE -quantity END) AS units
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
       coalesce(t.cost_minor,0) AS shipped_minor,coalesce(b.checked_out,0) AS project_checked_out
FROM admitted a LEFT JOIN totals t USING(run_id,position_id)
LEFT JOIN reserved r USING(run_id,position_id,location_id,listing)
LEFT JOIN (
    SELECT run_id,position_id,location_id,listing,
           (coalesce(sum(quantity) FILTER (WHERE action='hold'),0)-coalesce(sum(quantity) FILTER (WHERE action IN ('release','return')),0))::integer AS units,
           sum(CASE action WHEN 'checkout' THEN quantity WHEN 'return' THEN -quantity ELSE 0 END)::integer AS checked_out
    FROM brickvault.project_opening_reservations GROUP BY run_id,position_id,location_id,listing
) b USING(run_id,position_id,location_id,listing);

-- An inspected return restores the listing to its admitted bins. Preserve
-- every part of the existing proof and hash the actual movement versions.
CREATE OR REPLACE VIEW brickvault.project_opening_reservation_proof WITH (security_barrier=true) AS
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
           (s.count_ok AND s.current_identity AND s.customer_movement_version=0 AND s.ledger_quantity=s.quantity
            AND s.quantity=stock.on_hand AND stock.shipped=0 AND s.quantity=stock.unclaimed_units+stock.customer_units+stock.build_units
            AND least(stock.build_units,stock.customer_units,stock.unclaimed_units)>=0
            AND (control.quantity,control.customer_units,control.build_units,control.unclaimed_units,control.in_custody,control.shipped,control.project_checked_out)=
                (s.quantity,stock.customer_units,stock.build_units,stock.unclaimed_units,0,0,0)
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
  AND NOT EXISTS (SELECT FROM brickvault.project_opening_custody h WHERE (h.run_id,h.listing)=(s.run_id,s.listing))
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
CREATE OR REPLACE VIEW brickvault.current_project_opening_reservations AS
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
       (s.current_identity AND s.count_ok AND s.customer_movement_version=0 AND NOT hints.pending AND discovery.orders IS NOT NULL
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
        ) IS TRUE AS credited,
       h.checked_out,h.project_location_id
FROM brickvault.project_opening_balances h
LEFT JOIN brickvault.project_opening_local_state s USING(run_id,position_id,location_id)
CROSS JOIN uncertain hints LEFT JOIN discovery ON true LEFT JOIN market ON true
LEFT JOIN brickvault.sim_inventory_lots lot ON lot.sweep_id=market.id AND lot.inventory_id::text=h.listing
LEFT JOIN brickvault.sim_inventory_lots original ON original.sweep_id=h.sweep_id AND original.inventory_id::text=h.listing;

CREATE OR REPLACE FUNCTION brickvault.project_opening_held(plan_id uuid,item_id uuid,item_revision integer)
RETURNS bigint LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
    SELECT (SELECT coalesce(sum(h.remaining_quantity),0)
            FROM brickvault.stock_build_holds link JOIN brickvault.current_build_holds h ON h.id=link.id
            JOIN brickvault.placement_positions p ON p.id=h.position_id
            WHERE link.project_id=plan_id AND (p.catalog_id,p.catalog_revision)=(item_id,item_revision))
         + (SELECT coalesce(sum(quantity),0) FROM brickvault.current_project_opening_links
            WHERE project_id=plan_id AND (catalog_id,catalog_revision)=(item_id,item_revision))
         + (SELECT coalesce(sum(remaining_quantity),0)
            FROM brickvault.project_opening_balances
            WHERE project_id=plan_id AND (catalog_id,catalog_revision)=(item_id,item_revision));
$$;

CREATE OR REPLACE VIEW brickvault.project_opening_protected_lines AS
SELECT project_id,catalog_id,catalog_revision FROM brickvault.current_project_opening_links
UNION
SELECT project_id,catalog_id,catalog_revision FROM brickvault.project_opening_balances;

CREATE OR REPLACE VIEW brickvault.physical_stock_positions AS
SELECT 'receipt'::text AS origin,id AS position_id,location_id,catalog_id,catalog_revision,quantity
FROM brickvault.current_placement_stock WHERE quantity>0
UNION ALL
SELECT 'opening',s.position_id,s.location_id,s.catalog_id,s.catalog_revision,
       (s.quantity-coalesce(t.units,0)-coalesce(project.units,0))::integer
FROM brickvault.opening_stock_scopes s LEFT JOIN (
    SELECT run_id,position_id,sum(quantity) AS units FROM brickvault.opening_pick_balances
    GROUP BY run_id,position_id
) t USING (run_id,position_id)
LEFT JOIN (
    SELECT run_id,position_id,sum(checked_out) AS units FROM brickvault.project_opening_custody
    GROUP BY run_id,position_id
) project USING (run_id,position_id)
WHERE s.quantity>coalesce(t.units,0)+coalesce(project.units,0)
UNION ALL
SELECT 'project-output',o.command_id,o.location_id,o.catalog_id,o.catalog_revision,1
FROM brickvault.current_project_outputs o WHERE o.disposition_state IS DISTINCT FROM 'lost'
UNION ALL
SELECT 'opening-project',h.hold_id,h.project_location_id,h.catalog_id,h.catalog_revision,h.checked_out
FROM brickvault.project_opening_custody h;


-- Keep the buyer journal immutable while recording the real movement witness
-- after a fully inspected return to its admitted bin.
ALTER TABLE brickvault.opening_reservations DROP CONSTRAINT opening_reservation_invalid;
ALTER TABLE brickvault.opening_reservations ADD CONSTRAINT opening_reservation_invalid CHECK (
        id=command_id AND id<>'00000000-0000-0000-0000-000000000000'
        AND remote_order>0 AND order_revision=1 AND quantity>0 AND prior_unclaimed>=quantity
        AND location_revision>0 AND count_revision>=0 AND movement_version>=0
        AND first_scan_id<>scan_id AND first_sweep_id<>sweep_id);

CREATE OR REPLACE FUNCTION brickvault.guard_opening_reservation() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    origin brickvault.opening_stock_scopes%ROWTYPE;
BEGIN
    IF TG_TABLE_NAME='audit' THEN
        IF EXISTS (SELECT FROM brickvault.opening_reservations WHERE command_id=OLD.command_id) THEN
            RAISE check_violation USING CONSTRAINT='immutable_opening_reservation';
        END IF;
        RETURN NEW;
    END IF;
    IF TG_OP<>'INSERT' THEN
        RAISE check_violation USING CONSTRAINT='immutable_opening_reservation';
    END IF;
    -- A collector can complete while the caller waits. A transaction-wide
    -- historical snapshot cannot validate the latest evidence after waiting.
    IF current_setting('transaction_isolation') NOT IN ('read committed','read uncommitted') THEN
        RAISE check_violation USING CONSTRAINT='opening_reservation_stale';
    END IF;
    PERFORM pg_advisory_xact_lock_shared(471139,145);
    PERFORM pg_advisory_xact_lock(471139,64);
    PERFORM pg_advisory_xact_lock(471139,65);
    PERFORM pg_advisory_xact_lock(471139,66);
    PERFORM pg_advisory_xact_lock(471139,63);
    SELECT * INTO origin FROM brickvault.opening_stock_scopes
    WHERE (run_id,position_id,location_id,listing)=(NEW.run_id,NEW.position_id,NEW.location_id,NEW.listing);
    IF NOT FOUND OR EXISTS (SELECT FROM brickvault.placement_positions WHERE id=NEW.position_id) THEN
        RAISE check_violation USING CONSTRAINT='opening_reservation_stale';
    END IF;
    PERFORM 1 FROM brickvault.locations WHERE id=origin.location_id AND revision=NEW.location_revision FOR SHARE;
    IF NOT FOUND OR EXISTS (SELECT FROM brickvault.location_registry_events
                            WHERE location_id=origin.location_id AND kind='archived') THEN
        RAISE check_violation USING CONSTRAINT='opening_reservation_stale';
    END IF;
    PERFORM brickvault.lock_location_capacity_fences(ARRAY[origin.location_id]);
    PERFORM 1 FROM brickvault.catalog WHERE id=origin.catalog_id
        AND revision=origin.catalog_revision AND integration_eligible FOR SHARE;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='opening_reservation_stale'; END IF;

    -- Accept only the complete new obligation. An order or an unresolvable
    -- legacy step in the sealed run can never be replaced by this command.
    IF EXISTS (SELECT FROM brickvault.opening_sources WHERE run_id=NEW.run_id
               AND stream='orders' AND fact->>'remote'=NEW.remote_order::text)
       OR EXISTS (
           SELECT FROM brickvault.opening_sources step LEFT JOIN brickvault.opening_orders target
             ON target.run_id=step.run_id AND target.order_id::text=step.fact->>'target'
           WHERE step.run_id=NEW.run_id AND step.stream='order_fulfillment_steps' AND target.order_id IS NULL)
       OR EXISTS (SELECT FROM brickvault.opening_reservations WHERE remote_order=NEW.remote_order)
       OR EXISTS (SELECT FROM brickvault.fulfillment_events WHERE order_id=NEW.remote_order)
       OR EXISTS (SELECT FROM brickvault.fulfillment_parcels WHERE order_id=NEW.remote_order)
       OR EXISTS (SELECT FROM brickvault.fulfillment_shipping_documents WHERE order_id=NEW.remote_order)
       OR EXISTS (SELECT FROM brickvault.fulfillment_handoff_shipping WHERE order_id=NEW.remote_order)
       OR EXISTS (SELECT FROM brickvault.opening_pick_events WHERE remote_order=NEW.remote_order)
       OR EXISTS (SELECT FROM brickvault.sim_customer_demand_allocations a
                  JOIN brickvault.sim_customer_demand_events d ON d.id=a.event_id WHERE d.order_id=NEW.remote_order)
       OR EXISTS (SELECT FROM brickvault.sim_order_revisions WHERE order_id=NEW.remote_order AND revision<>1)
       OR NOT EXISTS (
           SELECT FROM brickvault.opening_reservation_evidence e
           JOIN brickvault.sim_order_revisions r ON r.order_id=e.remote_order AND r.revision=e.order_revision
           JOIN brickvault.current_customer_demands d ON d.order_id=r.order_id AND d.inventory_id::text=e.listing
           WHERE (e.remote_order,e.order_revision,e.listing,e.quantity,e.first_scan_id,e.scan_id,
                  e.first_sweep_id,e.sweep_id,e.request_id)=
                 (NEW.remote_order,NEW.order_revision,NEW.listing,NEW.quantity,NEW.first_scan_id,NEW.scan_id,
                  NEW.first_sweep_id,NEW.sweep_id,NEW.request_id)
             AND r.status='PAID' AND r.unique_count=1 AND r.total_count=NEW.quantity
             AND r.evidence#>>'{lines,0,inventoryId}'=origin.listing
             AND r.evidence#>>'{lines,0,itemType}'='PART'
             AND r.evidence#>>'{lines,0,itemNumber}'=origin.item_number
             AND r.evidence#>>'{lines,0,colorId}'=origin.color_id::text
             AND r.evidence#>>'{lines,0,condition}'=origin.condition_code
             AND r.evidence#>>'{lines,0,quantity}'=NEW.quantity::text
             AND d.revision=r.revision AND d.reason='no_historical_binding' AND d.state='review'
             AND d.binding_id IS NULL AND d.required_quantity=NEW.quantity AND d.protected_quantity=0)
    THEN RAISE check_violation USING CONSTRAINT='opening_reservation_stale'; END IF;

    -- Compare one total per other buyer, independently of the candidate's
    -- evidence. A dropped listing must fail just like an uncovered new line.
    -- Count a split original reservation only after checking every claim.
    IF EXISTS (
        WITH protected AS MATERIALIZED (
            SELECT p.remote_order,p.order_revision,sum(p.reserved) AS units,
                   bool_and(p.ready IS TRUE AND proof.matched IS TRUE AND p.in_bin=p.reserved
                            AND p.loose=0 AND p.packed=0 AND p.shipped=0) AS valid
            FROM brickvault.opening_pack_sources p
            LEFT JOIN brickvault.opening_demand_proof proof USING(run_id,claim_id,position_id,order_id)
            WHERE p.run_id=NEW.run_id AND p.listing=NEW.listing
            GROUP BY p.remote_order,p.order_revision
            UNION ALL
            SELECT r.remote_order,r.order_revision,r.quantity,true
            FROM brickvault.opening_reservations r WHERE r.run_id=NEW.run_id AND r.listing=NEW.listing
        ), latest AS (
            SELECT DISTINCT ON (order_id) order_id,revision,status,evidence
            FROM brickvault.sim_order_revisions WHERE order_id<>NEW.remote_order
            ORDER BY order_id,revision DESC
        ), buyers AS (
            SELECT v.order_id,v.revision,v.status,line->>'quantity' AS units
            FROM latest v CROSS JOIN LATERAL jsonb_array_elements(v.evidence->'lines') line
            WHERE line->>'inventoryId'=NEW.listing
        )
        SELECT FROM protected p FULL JOIN buyers b ON p.remote_order=b.order_id
        LEFT JOIN LATERAL (
            SELECT a.status,a.revision,req.started_at
            FROM brickvault.sim_order_read_requests req
            LEFT JOIN brickvault.sim_order_read_attempts a ON a.request_id=req.id
            WHERE req.order_id=b.order_id ORDER BY req.sequence_no DESC LIMIT 1
        ) recent ON true
        WHERE (p.valid AND b.status='PAID' AND b.revision=p.order_revision AND b.units=p.units::text
               AND recent.status IN ('accepted','unchanged') AND recent.revision=b.revision) IS NOT TRUE
           OR EXISTS (SELECT FROM brickvault.sim_order_collection_hints h
                      WHERE h.order_id=b.order_id AND h.recorded_at>recent.started_at)
           OR EXISTS (SELECT FROM brickvault.opening_pick_events WHERE remote_order=b.order_id)
           OR EXISTS (SELECT FROM brickvault.fulfillment_events WHERE order_id=b.order_id)
    ) THEN RAISE check_violation USING CONSTRAINT='opening_reservation_stale'; END IF;

    -- If project pieces have moved, require a fresh exact count after the
    -- inspected return. The original position must be intact and free of
    -- customer movements. A pending recount still blocks buyer allocation.
    IF NOT EXISTS (
        SELECT FROM brickvault.opening_count_state c
        JOIN brickvault.opening_current_stock s USING(run_id,position_id,location_id)
        JOIN brickvault.financial_opening_controls a USING(run_id,position_id,location_id,listing)
        WHERE (c.run_id,c.position_id,c.location_id,s.listing)=(NEW.run_id,NEW.position_id,NEW.location_id,NEW.listing)
          AND c.revision=NEW.count_revision AND c.location_revision=NEW.location_revision
          AND c.movement_version=NEW.movement_version AND c.customer_movement_version=0 AND c.open_shortage_id IS NULL
          AND c.ledger_quantity=origin.quantity AND s.on_hand=c.ledger_quantity
          AND s.unclaimed_units=NEW.prior_unclaimed AND s.unclaimed_units>=NEW.quantity
          AND (a.quantity,a.build_units,a.customer_units,a.unclaimed_units,a.in_custody,a.shipped)=
              (origin.quantity,s.build_units,s.customer_units,s.unclaimed_units,0,0)
          AND a.project_checked_out=0 AND s.build_units+s.customer_units+s.unclaimed_units=s.on_hand
          AND ((c.movement_version=0 AND c.revision=0) OR EXISTS (
              SELECT FROM brickvault.opening_count_history e
              WHERE (e.run_id,e.position_id,e.revision)=(c.run_id,c.position_id,c.revision)
                AND e.location_revision=c.location_revision AND e.movement_version=c.movement_version
                AND e.ledger_quantity=c.ledger_quantity
                AND (e.action='close' OR e.counted_quantity=e.ledger_quantity))))
       OR EXISTS (SELECT FROM brickvault.project_opening_custody h WHERE (h.run_id,h.listing)=(NEW.run_id,NEW.listing))
       OR EXISTS (
           SELECT FROM brickvault.opening_recount_targets t
           JOIN brickvault.recount_results r ON (r.batch_id,r.position_id)=(t.preview_id,t.position_id)
           LEFT JOIN brickvault.opening_recount_resolutions x ON (x.batch_id,x.position_id)=(r.batch_id,r.position_id)
           WHERE (t.run_id,t.position_id)=(NEW.run_id,NEW.position_id) AND r.outcome='queued' AND x.batch_id IS NULL)
    THEN RAISE check_violation USING CONSTRAINT='opening_reservation_stale'; END IF;
    NEW.recorded_at:=clock_timestamp();
    IF NOT EXISTS (SELECT FROM brickvault.sim_inventory_sweeps s
                   WHERE s.id=NEW.sweep_id AND s.started_at>=NEW.recorded_at-interval '5 minutes') THEN
        RAISE check_violation USING CONSTRAINT='opening_reservation_stale';
    END IF;
    RETURN NEW;
END $$;

-- The fit preview and the return command must agree on the current
-- physical identity. Keep a historical witness after the last piece has
-- returned so the deferred storage check can verify the same revision.
CREATE VIEW brickvault.opening_return_identities AS
SELECT e.hold_id,e.location_id,e.catalog_id,e.catalog_revision,c.revision AS current_revision
FROM brickvault.project_opening_reservations e
JOIN brickvault.catalog c ON c.id=e.catalog_id AND c.integration_eligible
JOIN brickvault.build_project_revisions h ON (h.project_id,h.revision)=(e.project_id,e.project_revision)
CROSS JOIN LATERAL jsonb_array_elements(h.lines) line
WHERE e.action='hold' AND (line#>>'{catalog,id}')::uuid=e.catalog_id
    AND (line#>>'{catalog,revision}')::integer=e.catalog_revision
    AND (brickvault.part_out_catalog_snapshot(c) - ARRAY['name','revision']) =
        ((line->'catalog') - ARRAY['name','revision']);
REVOKE ALL ON brickvault.opening_return_identities FROM PUBLIC,bv_api,bv_worker;
GRANT SELECT ON brickvault.opening_return_identities TO bv_api;
-- Keep the established storage solver and its public signatures. An inspected
-- name-only return uses the current verified identity for bin locks and its
-- recorded catalog revision for dimensions, condition and historic stock.
CREATE FUNCTION brickvault.storage_candidates_for_draft(wanted uuid, recorded integer, incoming integer, target uuid,
    source_position uuid, consumed integer, assigned jsonb, lock_revision integer)
RETURNS TABLE(bin_id uuid, bin_revision integer, code text, name text, matching bigint, occupied bigint,
    piece_limit bigint, remaining bigint, allowed boolean, verified boolean, projected_fill numeric,
    score integer, reasons text[], result_count integer, current_fill numeric, oversized boolean,
    same_part boolean, cabinet_match boolean, sort_rank integer)
LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
WITH policy AS (
    SELECT coalesce(p.result_count,5) AS page_size,coalesce(p.consolidate,true) AS consolidate,
        coalesce(p.mix_parts,true) AS mix_parts,coalesce(p.mix_colors,true) AS mix_colors,
        coalesce(p.mix_conditions,true) AS mix_conditions,coalesce(p.max_fill_percent,90) AS fill_limit,
        coalesce(p.packing_mode,'loose') AS mode
    FROM (VALUES (1)) seed(k) LEFT JOIN (SELECT * FROM brickvault.storage_policies ORDER BY version DESC LIMIT 1) p ON true
), measures AS NOT MATERIALIZED (
    SELECT DISTINCT ON (i.catalog_id,i.catalog_revision) i.catalog_id,i.catalog_revision,
        i.length_mm AS a,i.width_mm AS b,i.height_mm AS c,i.keep_upright,i.length_mm*i.width_mm*i.height_mm*100 /
        CASE WHEN p.mode='loose' THEN i.loose_percent ELSE i.stacked_percent END AS volume
    FROM brickvault.storage_items i CROSS JOIN policy p ORDER BY i.catalog_id,i.catalog_revision,i.version DESC
), item AS (
    SELECT parent.id,c.id IS NOT NULL AS known_identity,c.source,c.item_type,c.item_number,c.variant,
        c.color_id,c.color_state,c.condition,m.a,m.b,m.c,m.volume,m.keep_upright
    FROM brickvault.catalog parent
    LEFT JOIN brickvault.storage_identities c ON c.id=parent.id AND c.revision=recorded
    LEFT JOIN measures m ON m.catalog_id=c.id AND m.catalog_revision=recorded
    WHERE parent.id=wanted AND (lock_revision=recorded OR (lock_revision>recorded AND EXISTS (
        SELECT FROM brickvault.opening_return_identities identity_match
        WHERE (identity_match.catalog_id,identity_match.catalog_revision,identity_match.current_revision,identity_match.location_id)
            =(wanted,recorded,lock_revision,target))))
), profile AS MATERIALIZED (
    SELECT DISTINCT ON (b.location_id) b.* FROM brickvault.storage_bins b
    WHERE target IS NULL OR b.location_id=target ORDER BY b.location_id,b.version DESC
), live AS NOT MATERIALIZED (
    SELECT s.* FROM brickvault.physical_stock_positions s
    WHERE s.quantity>0 AND (target IS NULL OR s.location_id=target)
), draft AS (
    SELECT s.location_id,s.catalog_id,s.catalog_revision,
        s.quantity-CASE WHEN s.origin='receipt' AND s.position_id=source_position THEN consumed ELSE 0 END AS quantity
    FROM live s
    UNION ALL
    SELECT a."locationId",a."catalogId",a."catalogRevision",a.quantity
    FROM jsonb_to_recordset(assigned) AS a("locationId" uuid,"catalogId" uuid,"catalogRevision" integer,quantity integer)
    WHERE target IS NULL OR a."locationId"=target
), live_totals AS MATERIALIZED (
    SELECT s.location_id,sum(s.quantity)::bigint AS units
    FROM live s WHERE source_position IS NOT NULL GROUP BY s.location_id
), stock AS (
    SELECT s.location_id,s.catalog_id,s.catalog_revision,s.quantity,m.volume,
        (m.a,m.b,m.c,m.keep_upright) IS NOT DISTINCT FROM (i.a,i.b,i.c,i.keep_upright) AS same_shape,
        least(m.a,m.b,m.c) AS inner_side,
        (s.catalog_id=wanted AND s.catalog_revision=recorded) OR (c.id IS NOT NULL AND i.known_identity AND
            (c.source,c.item_type,c.item_number,c.variant,c.color_state,c.color_id,c.condition) IS NOT DISTINCT FROM
            (i.source,i.item_type,i.item_number,i.variant,i.color_state,i.color_id,i.condition)) AS exact,
        CASE WHEN c.id IS NULL THEN jsonb_build_array(s.catalog_id,s.catalog_revision)
            ELSE jsonb_build_array(c.source,c.item_type,c.item_number,c.variant,c.color_state,c.color_id,c.condition) END AS sku,
        CASE WHEN c.id IS NULL OR NOT i.known_identity THEN NULL ELSE
            (c.source,c.item_type,c.item_number,c.variant) IS NOT DISTINCT FROM
            (i.source,i.item_type,i.item_number,i.variant) END AS same_part,
        CASE WHEN c.id IS NULL OR NOT i.known_identity THEN NULL ELSE
            (c.color_state,c.color_id) IS NOT DISTINCT FROM (i.color_state,i.color_id) END AS same_color,
        CASE WHEN c.id IS NULL OR NOT i.known_identity THEN NULL ELSE c.condition=i.condition END AS same_condition
    FROM draft s CROSS JOIN item i
    LEFT JOIN brickvault.storage_identities c ON c.id=s.catalog_id AND c.revision=s.catalog_revision
    LEFT JOIN measures m ON m.catalog_id=s.catalog_id AND m.catalog_revision=s.catalog_revision
    WHERE s.quantity>0
), totals AS MATERIALIZED (
    SELECT s.location_id,sum(s.quantity)::bigint AS units,
        sum(s.quantity) FILTER (WHERE s.exact)::bigint AS identical,
        sum(s.quantity) FILTER (WHERE s.same_shape)::bigint AS like_units,
        max(s.inner_side) FILTER (WHERE NOT s.same_shape) AS other_side,
        bool_or(s.same_part AND s.same_condition) AS neighbor,
        bool_or(NOT s.exact AND s.same_part IS NOT TRUE) AS other_part,
        bool_or(NOT s.exact AND s.same_part IS NOT FALSE AND s.same_color IS NOT TRUE) AS other_color,
        bool_or(NOT s.exact AND s.same_condition IS NOT TRUE) AS other_condition,
        count(DISTINCT s.sku) AS kinds,
        bool_or(s.same_part IS NULL) AS unknown_identity,
        sum(s.volume*s.quantity) AS used_volume,bool_or(s.volume IS NULL) AS missing_volume
    FROM stock s GROUP BY s.location_id
), places AS (
    -- Placeholder and test labels are never automatic destinations. A
    -- historical label can still be inspected explicitly by its identifier.
    SELECT l.* FROM brickvault.locations l
    LEFT JOIN profile b ON b.location_id=l.id
    WHERE l.id=target OR (target IS NULL
        AND lower(btrim(l.name))<>'unassigned' AND lower(btrim(l.code))<>'unassigned'
        AND lower(coalesce(b.cabinet,''))<>'unassigned'
        AND concat_ws(' ',l.code,l.name,b.cabinet) !~* '(smoke-bin-|smk-)')
), preferred AS (
    SELECT upper(b.cabinet) AS cabinet,max(b.drawer::bigint*1000000+b.slot) AS last_slot
    FROM totals t JOIN profile b ON b.location_id=t.location_id
    JOIN places l ON l.id=t.location_id
    WHERE target IS NULL AND t.neighbor AND b.cabinet IS NOT NULL AND b.storage_type<>'container' AND NOT EXISTS (
        SELECT FROM brickvault.location_registry_events e WHERE e.location_id=b.location_id AND e.kind='archived')
    GROUP BY upper(b.cabinet) ORDER BY count(*) DESC,upper(b.cabinet) LIMIT 1
), inputs AS (
    SELECT l.id,l.revision,l.code::text,l.name::text,
        coalesce(t.identical,0) AS matched,coalesce(t.units,0) AS units,cap.piece_limit AS lim,
        coalesce(actual.units,0) AS live_units,
        t.other_side IS NOT NULL AND i.volume IS NOT NULL AS mixed_shapes,
        b.separate_space,coalesce(t.neighbor,false) AS same_part,
        CASE WHEN NOT coalesce(t.missing_volume,false) THEN coalesce(t.used_volume,0) END AS current_volume,
        b.separate_space AND t.other_side+least(i.a,i.b,i.c)>greatest(b.length_mm,b.width_mm,b.height_mm)+0.5 AS overlap,
        coalesce(t.kinds,0) AS kinds,coalesce(t.like_units,0) AS like_units,
        p.page_size,p.consolidate,p.fill_limit,b.sort_order,b.sku_limit,b.cabinet,b.drawer,b.slot,
        upper(b.cabinet)=pref.cabinet AS nearby,
        CASE WHEN upper(b.cabinet)=pref.cabinet AND b.drawer::bigint*1000000+b.slot>pref.last_slot
            THEN b.drawer::bigint*1000000+b.slot END AS next_slot,
        brickvault.storage_grid(b.length_mm,b.width_mm,b.height_mm,i.a,i.b,i.c,i.keep_upright) AS grid_limit,
        b.length_mm*b.width_mm*b.height_mm AS capacity,
        coalesce(t.used_volume,0)+coalesce(i.volume,0)*incoming AS projected,
        coalesce(t.missing_volume,false) OR i.volume IS NULL AS incomplete,
        EXISTS (SELECT FROM brickvault.location_registry_events e WHERE e.location_id=l.id AND e.kind='archived') AS archived,
        NOT brickvault.bin_allows_part(l.id,wanted,lock_revision) AS locked,
        NOT i.known_identity OR coalesce(t.unknown_identity,false) AS unknown_identity,
        b.storage_type='container' AS container,
        b.storage_type NOT IN ('any','container') AND
            (NOT i.known_identity OR NOT (i.item_type = ANY(string_to_array(b.storage_type,'+')))) AS wrong_type,
        b.condition<>'any' AND (NOT i.known_identity OR b.condition<>i.condition) AS wrong_condition,
        t.other_part AND NOT coalesce(b.mix_parts,p.mix_parts) AS part_conflict,
        t.other_color AND NOT coalesce(b.mix_colors,p.mix_colors) AS color_conflict,
        t.other_condition AND NOT coalesce(b.mix_conditions,p.mix_conditions) AS condition_conflict
    FROM places l CROSS JOIN item i CROSS JOIN policy p
    LEFT JOIN totals t ON t.location_id=l.id LEFT JOIN profile b ON b.location_id=l.id
    LEFT JOIN live_totals actual ON actual.location_id=l.id
    LEFT JOIN preferred pref ON true
    LEFT JOIN LATERAL (SELECT e.piece_limit FROM brickvault.location_capacity_events e
        WHERE e.location_id=l.id ORDER BY e.revision DESC LIMIT 1) cap ON true
    WHERE target IS NULL OR l.id=target
), assessed AS (
    -- One uniform grid is a sufficient arrangement, not an impossibility
    -- proof for mixed orientations. Preserve a hard single-piece rejection.
    SELECT v.*,v.capacity IS NOT NULL AND NOT v.incomplete AND NOT v.unknown_identity AND NOT v.mixed_shapes
                AND v.like_units+incoming<=v.grid_limit[3] AS measured,
        CASE WHEN v.capacity IS NOT NULL THEN v.current_volume*100/v.capacity END AS current_pct,
        CASE WHEN NOT v.incomplete THEN v.projected*100/v.capacity END AS fill,
        array_remove(ARRAY[
            CASE WHEN v.archived THEN 'This bin is archived.' END,
            CASE WHEN v.container THEN 'Choose a storage bin inside this location.' END,
            CASE WHEN v.locked THEN 'The bin lock excludes this part or color.' END,
            -- Existing piece-capacity guards check the net change before posting.
            -- A transformation that reduces an already overfull bin remains valid.
            CASE WHEN v.units+incoming>v.lim AND
                (CASE WHEN source_position IS NULL THEN incoming>0 ELSE v.units+incoming>v.live_units END)
                THEN 'The piece limit would be exceeded.' END,
            CASE WHEN v.unknown_identity AND (v.wrong_type OR v.wrong_condition OR v.part_conflict OR
                    v.color_conflict OR v.condition_conflict OR v.sku_limit IS NOT NULL AND v.kinds>=v.sku_limit AND v.matched=0)
                THEN 'An older item identity cannot be confirmed for this restriction. Inspect the stock or choose another bin.' END,
            CASE WHEN v.wrong_type AND NOT v.unknown_identity THEN 'The storage type excludes this item.' END,
            CASE WHEN v.wrong_condition AND NOT v.unknown_identity THEN 'The bin excludes this condition.' END,
            CASE WHEN v.part_conflict AND NOT v.unknown_identity THEN 'This bin keeps different parts separate.' END,
            CASE WHEN v.color_conflict AND NOT v.unknown_identity THEN 'This bin keeps colors of the same part separate.' END,
            CASE WHEN v.condition_conflict AND NOT v.unknown_identity THEN 'This bin keeps different conditions separate.' END,
            CASE WHEN v.kinds+CASE WHEN v.matched=0 AND incoming>0 THEN 1 ELSE 0 END>v.sku_limit
                THEN 'The distinct item limit would be exceeded.' END,
            CASE WHEN v.overlap THEN 'This bin requires separate space. The two item envelopes cannot fit side by side.'
                WHEN v.grid_limit[1]=0 THEN 'The item cannot fit in any permitted orientation.'
                WHEN v.separate_space AND v.like_units+incoming>v.grid_limit[2] THEN 'The combined quantity exceeds the available dimensions.'
            END,
            CASE WHEN v.projected*100>v.capacity*v.fill_limit THEN
                'Known contents require '||round(v.projected/1000,2)||' ml. The '||v.fill_limit||
                '% fill limit allows '||round(v.capacity*v.fill_limit/100000,2)||' ml.' END
        ],NULL) AS failures
    FROM inputs v
), ranked AS (
    SELECT v.*,coalesce(v.fill<5 AND v.capacity>300000 AND v.grid_limit[1]>50,false) AS too_large,
        CASE WHEN v.next_slot IS NOT NULL AND cardinality(v.failures)=0 THEN
        row_number() OVER (ORDER BY (cardinality(v.failures)=0) DESC,v.next_slot NULLS LAST,v.code,v.id) END AS sequence
    FROM assessed v
), scored AS (
    SELECT v.*,
        CASE WHEN v.matched>0 AND v.consolidate THEN 500
            WHEN v.same_part AND v.consolidate THEN 20 ELSE 0 END +
        CASE WHEN v.lim IS NULL THEN 0 WHEN v.units*2<=v.lim THEN 10 WHEN v.units*4<=v.lim*3 THEN 7
            WHEN v.units*10<=v.lim*9 THEN 4 ELSE 1 END +
        CASE WHEN v.fill IS NULL THEN 0 WHEN v.fill BETWEEN 30 AND 70 THEN 20
            WHEN v.fill BETWEEN 20 AND 85 THEN 12 WHEN v.fill BETWEEN 10 AND 105 THEN 5
            WHEN v.too_large THEN -1000 WHEN v.fill>105 THEN -20 ELSE -10 END +
        CASE WHEN v.kinds<=1 THEN 5 ELSE 0 END +
        CASE WHEN v.sort_order<=10 THEN 10 WHEN v.sort_order<=50 THEN 5 ELSE 2 END +
        CASE WHEN v.sequence IS NOT NULL THEN greatest(25,80-(v.sequence-1)*10)
            WHEN v.nearby THEN 15 ELSE 0 END AS points
    FROM ranked v
)
SELECT v.id,v.revision,v.code,v.name,v.matched,v.units,v.lim,
    CASE WHEN source_position IS NOT NULL AND v.lim IS NOT NULL THEN greatest(v.lim-v.units,0) ELSE v.lim-v.units END,
    cardinality(v.failures)=0,v.measured AND cardinality(v.failures)=0,
    -- Apply exact limits above. Avoid serializing unrepresentable decimal
    -- percentages for extreme measurements on a rejected destination.
    CASE WHEN v.fill<1e26 THEN round(v.fill,2) END,greatest(0,v.points)::integer,
    v.failures||array_remove(ARRAY[
        CASE WHEN v.mixed_shapes AND NOT coalesce(v.overlap,false) THEN 'Verify how the different shapes fit together.'
            WHEN v.like_units+incoming>v.grid_limit[3] AND v.like_units+incoming<=v.grid_limit[1] THEN
                'Fit depends on the 0.5 mm tolerance. Check the actual clearance.'
            WHEN v.grid_limit[1]>0 AND v.like_units+incoming>v.grid_limit[2] AND NOT coalesce(v.separate_space,false) THEN
                'Check by hand that these pieces nest inside the bin.'
            WHEN v.grid_limit[1]>0 AND v.like_units+incoming>v.grid_limit[1] AND v.like_units+incoming<=v.grid_limit[2] THEN
                'One orientation holds up to '||v.grid_limit[1]||'. Verify mixed orientations by hand.'
            WHEN NOT v.measured THEN 'Fit unverified. Check the item, bin and existing contents.'
            ELSE 'Measured dimensions and estimated packing.' END,
        CASE WHEN v.cabinet IS NOT NULL THEN 'Cabinet '||v.cabinet||
            coalesce(' · drawer '||v.drawer||' · slot '||v.slot,'') END,
        CASE WHEN v.matched>0 AND v.consolidate THEN
                CASE WHEN source_position IS NULL THEN 'Already stores this item.'
                    ELSE 'The bin contains or is assigned this item in the draft.' END
            WHEN v.same_part AND v.consolidate THEN
                CASE WHEN source_position IS NULL THEN 'Already stores this part in another color.'
                    ELSE 'The bin contains or is assigned this part in another color.' END END,
        CASE WHEN v.too_large THEN 'Oversized for this quantity. Use only if smaller bins are unsuitable.' END,
        CASE WHEN v.sequence=1 THEN 'Next slot in the active cabinet.'
            WHEN v.nearby THEN 'Near the same part in its cabinet.' END,
        CASE WHEN v.fill BETWEEN 30 AND 70 THEN 'Good projected use of space.' END,
        CASE WHEN v.sort_order<=10 THEN 'Near the front.' END
    ],NULL),v.page_size,CASE WHEN v.current_pct<1e26 THEN round(v.current_pct,2) END,
    v.too_large,v.same_part,coalesce(v.nearby,false),v.sort_order
FROM scored v
$$;

CREATE OR REPLACE FUNCTION brickvault.storage_candidates_for_draft(wanted uuid, recorded integer, incoming integer, target uuid,
    source_position uuid, consumed integer, assigned jsonb)
RETURNS TABLE(bin_id uuid, bin_revision integer, code text, name text, matching bigint, occupied bigint,
    piece_limit bigint, remaining bigint, allowed boolean, verified boolean, projected_fill numeric,
    score integer, reasons text[], result_count integer, current_fill numeric, oversized boolean,
    same_part boolean, cabinet_match boolean, sort_rank integer)
LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
SELECT * FROM brickvault.storage_candidates_for_draft(wanted,recorded,incoming,target,source_position,consumed,assigned,recorded)
$$;

CREATE FUNCTION brickvault.check_opening_project_transfer_storage(bin uuid,item uuid,recorded integer,incoming integer,lock_revision integer)
RETURNS void LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    IF (EXISTS (SELECT FROM brickvault.storage_bins) OR EXISTS (SELECT FROM brickvault.storage_policies))
       AND NOT EXISTS (SELECT FROM brickvault.storage_candidates_for_draft(item,recorded,incoming,bin,NULL,0,'[]',lock_revision) c
                       WHERE c.allowed) THEN
        RAISE check_violation USING CONSTRAINT='storage_fit_conflict';
    END IF;
END $$;

REVOKE ALL ON FUNCTION brickvault.storage_candidates_for_draft(uuid,integer,integer,uuid,uuid,integer,jsonb,integer),
    brickvault.check_opening_project_transfer_storage(uuid,uuid,integer,integer,integer) FROM PUBLIC,bv_api,bv_worker;
GRANT EXECUTE ON FUNCTION brickvault.storage_candidates_for_draft(uuid,integer,integer,uuid,uuid,integer,jsonb,integer) TO bv_api;

CREATE OR REPLACE FUNCTION brickvault.guard_project_opening_reservation() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    plan brickvault.build_project_revisions%ROWTYPE;
    origin brickvault.project_opening_local_state%ROWTYPE;
    active brickvault.project_opening_balances%ROWTYPE;
    proof brickvault.project_opening_reservation_proof%ROWTYPE;
    observations brickvault.opening_verified_passes%ROWTYPE;
    project_bin_revision integer;
    lock_revision integer;
    required_units integer;
    available integer;
    destination uuid;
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
        SELECT s.location_id FROM brickvault.opening_stock_scopes s WHERE (s.run_id,s.listing)=(NEW.run_id,NEW.listing)
        UNION SELECT NEW.project_location_id)
        ORDER BY l.id FOR SHARE;
    PERFORM 1 FROM brickvault.catalog c WHERE c.id IN (
        SELECT s.catalog_id FROM brickvault.opening_stock_scopes s WHERE (s.run_id,s.listing)=(NEW.run_id,NEW.listing))
        ORDER BY c.id FOR SHARE;
    PERFORM brickvault.confirm_location_label(NEW.location_id,NEW.confirmed_bin_code,
        NEW.action IN ('checkout','return'),'project_reservation_confirmation');
    IF NEW.action IN ('checkout','return') THEN
        IF NEW.project_location_id IS NULL OR NEW.project_location_id=NEW.location_id OR
           NEW.inspected IS DISTINCT FROM (NEW.action='return') THEN
            RAISE check_violation USING CONSTRAINT='project_reservation_invalid';
        END IF;
        PERFORM brickvault.confirm_location_label(NEW.project_location_id,NEW.confirmed_project_bin_code,
            NEW.action='checkout','project_reservation_confirmation');
        SELECT revision INTO project_bin_revision FROM brickvault.locations WHERE id=NEW.project_location_id;
        IF NEW.project_location_revision IS DISTINCT FROM project_bin_revision THEN
            RAISE check_violation USING CONSTRAINT='project_reservation_stale';
        END IF;
        PERFORM brickvault.lock_location_capacity_fences(ARRAY[NEW.location_id,NEW.project_location_id]);
        PERFORM 1 FROM brickvault.bin_lock_policy_fence WHERE singleton FOR SHARE;
        IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='bin_lock_policy_stale'; END IF;
    END IF;
    SELECT * INTO plan FROM brickvault.build_project_revisions WHERE project_id=NEW.project_id ORDER BY revision DESC LIMIT 1;
    IF NOT FOUND OR plan.revision IS DISTINCT FROM NEW.project_revision THEN
        RAISE check_violation USING CONSTRAINT='project_reservation_stale';
    END IF;
    SELECT * INTO origin FROM brickvault.project_opening_local_state s
        WHERE (s.run_id,s.position_id,s.listing,s.location_id,s.catalog_id,s.catalog_revision)=
              (NEW.run_id,NEW.position_id,NEW.listing,NEW.location_id,NEW.catalog_id,NEW.catalog_revision);
    IF NOT FOUND OR NOT origin.count_ok THEN RAISE check_violation USING CONSTRAINT='project_reservation_ineligible'; END IF;
    IF NEW.action IN ('checkout','return') AND NEW.location_revision IS DISTINCT FROM origin.location_revision THEN
        RAISE check_violation USING CONSTRAINT='project_reservation_stale';
    END IF;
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
    ELSIF NEW.action IN ('release','checkout','return') THEN
        SELECT * INTO active FROM brickvault.project_opening_balances WHERE hold_id=NEW.hold_id;
        IF NOT FOUND OR active.revision::bigint+1<>NEW.revision OR
           (active.project_id,active.catalog_id,active.catalog_revision,active.run_id,active.position_id,active.location_id,active.listing)
            IS DISTINCT FROM (NEW.project_id,NEW.catalog_id,NEW.catalog_revision,NEW.run_id,NEW.position_id,NEW.location_id,NEW.listing)
        THEN RAISE check_violation USING CONSTRAINT='project_reservation_stale'; END IF;
        IF NOT EXISTS (
            SELECT FROM brickvault.opening_current_stock s
            JOIN brickvault.financial_opening_controls a USING(run_id,position_id,location_id,listing)
            WHERE (s.run_id,s.position_id)=(NEW.run_id,NEW.position_id) AND s.build_units>=active.remaining_quantity
              AND s.on_hand-a.in_custody-a.project_checked_out=origin.ledger_quantity AND s.customer_units>=a.in_custody
              AND a.project_checked_out BETWEEN 0 AND s.build_units
              AND a.project_checked_out=coalesce((SELECT sum(h.checked_out) FROM brickvault.project_opening_custody h
                  WHERE (h.run_id,h.position_id,h.location_id,h.listing)=(a.run_id,a.position_id,a.location_id,a.listing)),0)
              AND (s.build_units,s.unclaimed_units,s.customer_units)=(a.build_units,a.unclaimed_units,a.customer_units-a.shipped)
              AND s.build_units+s.unclaimed_units+s.customer_units=s.on_hand
              AND least(s.unclaimed_units,s.customer_units,s.build_units)>=0)
        THEN RAISE check_violation USING CONSTRAINT='project_reservation_ineligible'; END IF;

        IF NEW.action IN ('release','checkout') AND NEW.quantity>active.remaining_quantity-active.checked_out THEN
            RAISE check_violation USING CONSTRAINT='project_reservation_ineligible';
        END IF;
        IF NEW.action='checkout' THEN
            IF plan.archived OR plan.build_status IN ('paused','completed') OR NOT origin.current_identity
               OR (active.checked_out>0 AND active.project_location_id IS DISTINCT FROM NEW.project_location_id)
               OR EXISTS (SELECT FROM brickvault.placement_positions WHERE id=NEW.hold_id)
               OR EXISTS (SELECT FROM brickvault.opening_positions WHERE position_id=NEW.hold_id)
               OR EXISTS (SELECT FROM brickvault.project_outputs WHERE command_id=NEW.hold_id)
               OR NOT EXISTS (SELECT FROM brickvault.current_project_opening_reservations h WHERE h.hold_id=NEW.hold_id AND h.credited)
            THEN RAISE check_violation USING CONSTRAINT='project_reservation_ineligible'; END IF;

            -- Only checkout carries fresh market evidence. It does not obtain
            -- another hold or move any customer obligation to the project bin.
            SELECT * INTO observations FROM brickvault.opening_verified_passes WHERE run_id=NEW.run_id;
            IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='project_reservation_stale'; END IF;
            NEW.first_scan_id:=observations.first_scan_id;
            NEW.scan_id:=observations.scan_id;
            NEW.first_sweep_id:=observations.first_sweep_id;
            NEW.sweep_id:=observations.sweep_id;
            destination:=NEW.project_location_id;
        ELSIF NEW.action='return' THEN
            IF NEW.quantity>active.checked_out OR active.project_location_id IS DISTINCT FROM NEW.project_location_id
               OR NOT EXISTS (
                   SELECT FROM brickvault.opening_return_identities identity_match
                   WHERE (identity_match.hold_id,identity_match.location_id,identity_match.catalog_id,identity_match.catalog_revision,identity_match.current_revision)
                       =(NEW.hold_id,NEW.location_id,NEW.catalog_id,NEW.catalog_revision,
                         coalesce(NEW.reviewed_catalog_revision,NEW.catalog_revision)))
            THEN RAISE check_violation USING CONSTRAINT='project_reservation_ineligible'; END IF;
            destination:=NEW.location_id;
        END IF;

        IF destination IS NOT NULL THEN
            lock_revision:=coalesce(NEW.reviewed_catalog_revision,NEW.catalog_revision);
            IF NOT brickvault.bin_allows_part(destination,NEW.catalog_id,lock_revision) THEN
                RAISE check_violation USING CONSTRAINT='bin_lock_conflict';
            END IF;
            PERFORM brickvault.check_location_capacity(destination,NEW.quantity,0);
            PERFORM brickvault.check_opening_project_transfer_storage(destination,NEW.catalog_id,NEW.catalog_revision,NEW.quantity,lock_revision);
        END IF;
    ELSE
        RAISE check_violation USING CONSTRAINT='project_reservation_invalid';
    END IF;
    NEW.recorded_at:=clock_timestamp();
    IF (NEW.action='hold' AND proof.expires_at<=NEW.recorded_at)
       OR (NEW.action='checkout' AND observations.sweep_start+interval '5 minutes'<=NEW.recorded_at) THEN
        RAISE check_violation USING CONSTRAINT='project_reservation_stale';
    END IF;
    RETURN NEW;
END $$;

-- Check committed contents under the same fences as receipt and finished
-- stock relocations. A subsequent move of the hold has its own validation.
CREATE FUNCTION brickvault.check_project_opening_custody_storage() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT EXISTS (SELECT FROM brickvault.project_opening_reservations e
                   WHERE e.hold_id=NEW.hold_id AND e.revision>NEW.revision AND e.action IN ('checkout','return')) THEN
        PERFORM brickvault.check_opening_project_transfer_storage(
            CASE NEW.action WHEN 'checkout' THEN NEW.project_location_id ELSE NEW.location_id END,
            NEW.catalog_id,NEW.catalog_revision,0,coalesce(NEW.reviewed_catalog_revision,NEW.catalog_revision));
    END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER check_project_opening_custody_storage AFTER INSERT ON brickvault.project_opening_reservations
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.action IN ('checkout','return'))
    EXECUTE FUNCTION brickvault.check_project_opening_custody_storage();

-- Exact original-position tasks remain valid. The existing matching recount
-- cannot freeze the distinct project-custody positions, so refuse that scope.
CREATE FUNCTION brickvault.opening_project_stock_matches(bin uuid,item_kind text,filter text) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT (item_kind IS NULL OR item_kind='part') AND EXISTS (
        SELECT FROM brickvault.project_opening_custody h
        JOIN brickvault.opening_stock_scopes s USING(run_id,position_id,location_id,listing)
        JOIN brickvault.locations l ON l.id=h.project_location_id
        LEFT JOIN brickvault.catalog c ON (c.id,c.revision)=(h.catalog_id,h.catalog_revision)
              AND c.license IN ('operator-owned','permitted')
        WHERE (bin IS NULL OR h.project_location_id=bin)
          AND (coalesce(filter,'')='' OR EXISTS (
              SELECT FROM (VALUES (h.hold_id::text),(h.catalog_id::text)) ids(id)
              WHERE lower(filter) IN (id,replace(id,'-',''), '{'||id||'}','('||id||')'))
              OR strpos(lower(s.item_number),lower(filter))>0
              OR strpos(lower(c.name),lower(filter))>0 OR strpos('part',lower(filter))>0
              OR strpos(lower(l.code),lower(filter))>0 OR strpos(s.listing,filter)>0
              OR l.id=(SELECT location_id FROM brickvault.location_labels WHERE label_key=upper(filter COLLATE "C") COLLATE "default")))
$$;

CREATE FUNCTION brickvault.guard_opening_project_recount() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    scope brickvault.recount_previews%ROWTYPE;
BEGIN
    IF TG_TABLE_NAME='recount_previews' THEN scope:=NEW;
    ELSE SELECT * INTO STRICT scope FROM brickvault.recount_previews WHERE id=NEW.id;
    END IF;
    IF scope.mode<>'matching' OR (scope.item_type IS NOT NULL AND scope.item_type<>'part') THEN RETURN NEW; END IF;
    PERFORM pg_advisory_xact_lock_shared(471139,145);
    PERFORM pg_advisory_xact_lock(471139,65);
    PERFORM pg_advisory_xact_lock(471139,66);
    IF brickvault.opening_project_stock_matches(scope.location_id,scope.item_type,scope.query) THEN
        RAISE check_violation USING CONSTRAINT='opening_project_stock_in_scope';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER guard_opening_project_recount BEFORE INSERT ON brickvault.recount_previews
    FOR EACH ROW EXECUTE FUNCTION brickvault.guard_opening_project_recount();
CREATE TRIGGER guard_opening_project_recount BEFORE INSERT ON brickvault.recount_batches
    FOR EACH ROW EXECUTE FUNCTION brickvault.guard_opening_project_recount();

REVOKE ALL ON brickvault.project_opening_custody FROM PUBLIC,bv_api,bv_worker;
GRANT SELECT ON brickvault.project_opening_custody,brickvault.financial_opening_controls TO bv_api;
GRANT INSERT (location_revision,project_location_id,project_location_revision,confirmed_project_bin_code,inspected,reviewed_catalog_revision)
    ON brickvault.project_opening_reservations TO bv_api;
REVOKE ALL ON FUNCTION brickvault.check_project_opening_custody_storage(),
    brickvault.guard_opening_project_recount(),brickvault.opening_project_stock_matches(uuid,text,text) FROM PUBLIC,bv_api,bv_worker;
GRANT EXECUTE ON FUNCTION brickvault.opening_project_stock_matches(uuid,text,text) TO bv_api;
