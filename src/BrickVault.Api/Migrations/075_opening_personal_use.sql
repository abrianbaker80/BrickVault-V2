-- The original opening admission and the custody events are immutable. A
-- personal-use input retires one entire, fully checked-out opening hold.
-- Inputs are written before completion, so their deferred parent links them
-- to the same transaction's audited project use and completed revision.
CREATE TABLE brickvault.project_opening_consumption_inputs (
    command_id uuid NOT NULL REFERENCES brickvault.project_consumptions(command_id) DEFERRABLE INITIALLY DEFERRED,
    ordinal integer NOT NULL CHECK (ordinal BETWEEN 1 AND 2000),
    project_id uuid NOT NULL,
    project_revision integer NOT NULL,
    hold_id uuid NOT NULL UNIQUE REFERENCES brickvault.project_opening_reservations(command_id),
    expected_revision integer NOT NULL CHECK (expected_revision>0),
    run_id uuid NOT NULL,
    position_id uuid NOT NULL,
    location_id uuid NOT NULL REFERENCES brickvault.locations(id),
    location_revision integer NOT NULL CHECK (location_revision>0),
    location_code text NOT NULL CHECK (length(location_code) BETWEEN 1 AND 48),
    source_location_id uuid NOT NULL REFERENCES brickvault.locations(id),
    listing text NOT NULL,
    quantity integer NOT NULL CHECK (quantity BETWEEN 1 AND 1000000),
    catalog_id uuid NOT NULL REFERENCES brickvault.catalog(id),
    catalog_revision integer NOT NULL CHECK (catalog_revision>0),
    catalog jsonb NOT NULL,
    currency text NOT NULL CHECK (currency ~ '^[A-Z]{3}$'),
    unit_cost numeric NOT NULL CHECK (unit_cost>0),
    item_cost numeric NOT NULL CHECK (item_cost=unit_cost*quantity),
    count_revision integer NOT NULL CHECK (count_revision>=0),
    movement_version integer NOT NULL CHECK (movement_version>0),
    first_scan_id uuid NOT NULL REFERENCES brickvault.sim_order_scans(id),
    scan_id uuid NOT NULL REFERENCES brickvault.sim_order_scans(id),
    first_sweep_id uuid NOT NULL REFERENCES brickvault.sim_inventory_sweeps(id),
    sweep_id uuid NOT NULL REFERENCES brickvault.sim_inventory_sweeps(id),
    recorded_at timestamptz NOT NULL,
    PRIMARY KEY (command_id,ordinal),
    FOREIGN KEY (hold_id,expected_revision) REFERENCES brickvault.project_opening_reservations(hold_id,revision),
    FOREIGN KEY (project_id,project_revision) REFERENCES brickvault.build_project_revisions(project_id,revision),
    FOREIGN KEY (run_id,position_id) REFERENCES brickvault.opening_positions(run_id,position_id)
);
CREATE INDEX project_opening_consumption_position ON brickvault.project_opening_consumption_inputs(run_id,position_id);

CREATE OR REPLACE VIEW brickvault.project_opening_balances AS
WITH balances AS (
    SELECT hold_id,max(revision) AS revision,
        sum(CASE action WHEN 'hold' THEN quantity WHEN 'checkout' THEN 0 ELSE -quantity END)::integer AS remaining_quantity,
        sum(CASE action WHEN 'checkout' THEN quantity WHEN 'return' THEN -quantity ELSE 0 END)::integer AS checked_out,
        max(revision) FILTER (WHERE action='checkout') AS latest_checkout
    FROM brickvault.project_opening_reservations GROUP BY hold_id
)
SELECT b.hold_id,b.revision,(b.remaining_quantity-coalesce(used.quantity,0)) AS remaining_quantity,h.project_id,h.project_revision,h.catalog_id,h.catalog_revision,
       h.run_id,h.position_id,h.location_id,h.listing,h.sweep_id,(b.checked_out-coalesce(used.quantity,0)) AS checked_out,
       CASE WHEN b.checked_out>coalesce(used.quantity,0) THEN custody.project_location_id END AS project_location_id
FROM balances b JOIN brickvault.project_opening_reservations h ON h.command_id=b.hold_id
LEFT JOIN brickvault.project_opening_reservations custody ON custody.hold_id=b.hold_id AND custody.revision=b.latest_checkout
LEFT JOIN brickvault.project_opening_consumption_inputs used ON used.hold_id=b.hold_id
WHERE b.remaining_quantity>coalesce(used.quantity,0);

-- Checkout already recorded the movement out of the original bin. Permanently
-- using a piece in its project bin does not change that original bin count.
-- The held portion retires with its stock, leaving unclaimed stock unchanged.
CREATE OR REPLACE VIEW brickvault.opening_current_stock AS
SELECT s.run_id,s.position_id,s.location_id,s.listing,
       s.quantity-coalesce(h.units,0)-coalesce(used.units,0) AS on_hand,
       p.customer_units-coalesce(h.units,0)+coalesce(r.units,0) AS customer_units,
       p.build_units+coalesce(b.units,0)-coalesce(used.units,0) AS build_units,p.unclaimed_units-coalesce(r.units,0)-coalesce(b.units,0) AS unclaimed_units,
       p.currency,p.recorded_cost-coalesce(h.cost,0)/100-coalesce(used.cost,0) AS on_hand_cost,
       coalesce(h.units,0) AS shipped,coalesce(h.cost,0)/100 AS shipped_cost,
       coalesce(used.units,0) AS consumed_units,coalesce(used.cost,0) AS consumed_cost
FROM brickvault.opening_stock_scopes s
JOIN brickvault.opening_position_custody p USING(run_id,position_id)
LEFT JOIN (SELECT run_id,position_id,sum(quantity) AS units,sum(cost_minor) AS cost
           FROM brickvault.opening_handoff_lines GROUP BY run_id,position_id) h USING(run_id,position_id)
LEFT JOIN (SELECT run_id,position_id,sum(quantity) AS units
           FROM brickvault.opening_reservations GROUP BY run_id,position_id) r USING(run_id,position_id)
LEFT JOIN (SELECT run_id,position_id,sum(CASE action WHEN 'hold' THEN quantity WHEN 'checkout' THEN 0 ELSE -quantity END) AS units
           FROM brickvault.project_opening_reservations GROUP BY run_id,position_id) b USING(run_id,position_id)
LEFT JOIN (SELECT run_id,position_id,sum(quantity) AS units,sum(item_cost) AS cost
           FROM brickvault.project_opening_consumption_inputs GROUP BY run_id,position_id) used USING(run_id,position_id);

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
), consumed AS (
    SELECT run_id,position_id,source_location_id AS location_id,listing,catalog_id,catalog_revision,sum(quantity)::integer AS units
    FROM brickvault.project_opening_consumption_inputs
    GROUP BY run_id,position_id,source_location_id,listing,catalog_id,catalog_revision
)
SELECT a.run_id,a.position_id,a.location_id,a.catalog_id,a.catalog_revision,a.listing,a.item_number,
       a.color_id,a.condition_code,a.currency,a.quantity,a.unit_cost,a.recorded_cost,a.build_units+coalesce(b.units,0)-coalesce(u.units,0) AS build_units,
       a.unclaimed_units-coalesce(r.units,0)-coalesce(b.units,0) AS unclaimed_units,
       a.customer_units+coalesce(r.units,0) AS customer_units,
       coalesce(t.in_custody,0) AS in_custody,coalesce(t.shipped,0) AS shipped,
       coalesce(t.cost_minor,0) AS shipped_minor,coalesce(b.checked_out,0)-coalesce(u.units,0) AS project_checked_out,
       coalesce(u.units,0) AS consumed_units,coalesce(a.unit_cost*u.units,0) AS consumed_cost
FROM admitted a LEFT JOIN totals t USING(run_id,position_id)
LEFT JOIN reserved r USING(run_id,position_id,location_id,listing)
LEFT JOIN consumed u USING(run_id,position_id,location_id,listing,catalog_id,catalog_revision)
LEFT JOIN (
    SELECT run_id,position_id,location_id,listing,
           (coalesce(sum(quantity) FILTER (WHERE action='hold'),0)-coalesce(sum(quantity) FILTER (WHERE action IN ('release','return')),0))::integer AS units,
           sum(CASE action WHEN 'checkout' THEN quantity WHEN 'return' THEN -quantity ELSE 0 END)::integer AS checked_out
    FROM brickvault.project_opening_reservations GROUP BY run_id,position_id,location_id,listing
) b USING(run_id,position_id,location_id,listing);

CREATE OR REPLACE VIEW brickvault.financial_opening_inventory AS
WITH roster AS MATERIALIZED (
    SELECT a.run_id,x.* FROM brickvault.opening_stock_admissions a
    CROSS JOIN LATERAL jsonb_to_recordset(a.positions)
        AS x(position_id uuid,location_id uuid,listing text,item_number text,color_id integer,
             condition_code text,currency text,quantity integer,unit_cost numeric,recorded_cost numeric)
), current_stock AS MATERIALIZED (
    SELECT * FROM brickvault.opening_current_stock
)
SELECT x.run_id,x.position_id,x.location_id,l.code,x.listing,x.item_number,x.color_id,x.condition_code,
       x.currency,x.quantity,p.on_hand::integer,p.shipped::integer,p.build_units::integer,
       p.customer_units::integer,p.unclaimed_units::integer,x.unit_cost,x.recorded_cost,
       trim_scale(p.on_hand_cost) AS on_hand_cost,trim_scale(p.shipped_cost) AS shipped_cost,
       p.consumed_units::integer,trim_scale(p.consumed_cost) AS consumed_cost
FROM roster x
JOIN brickvault.locations l ON l.id=x.location_id
JOIN current_stock p USING(run_id,position_id,location_id,listing,currency);

CREATE OR REPLACE VIEW brickvault.physical_stock_positions AS
SELECT 'receipt'::text AS origin,id AS position_id,location_id,catalog_id,catalog_revision,quantity
FROM brickvault.current_placement_stock WHERE quantity>0
UNION ALL
SELECT 'opening',s.position_id,s.location_id,s.catalog_id,s.catalog_revision,
       (s.quantity-coalesce(t.units,0)-coalesce(project.units,0)-coalesce(used.units,0))::integer
FROM brickvault.opening_stock_scopes s LEFT JOIN (
    SELECT run_id,position_id,sum(quantity) AS units FROM brickvault.opening_pick_balances
    GROUP BY run_id,position_id
) t USING (run_id,position_id)
LEFT JOIN (
    SELECT run_id,position_id,sum(checked_out) AS units FROM brickvault.project_opening_custody
    GROUP BY run_id,position_id
) project USING (run_id,position_id)
LEFT JOIN (
    SELECT run_id,position_id,sum(quantity) AS units FROM brickvault.project_opening_consumption_inputs
    GROUP BY run_id,position_id
) used USING (run_id,position_id)
WHERE s.quantity>coalesce(t.units,0)+coalesce(project.units,0)+coalesce(used.units,0)
UNION ALL
SELECT 'project-output',o.command_id,o.location_id,o.catalog_id,o.catalog_revision,1
FROM brickvault.current_project_outputs o WHERE o.disposition_state IS DISTINCT FROM 'lost'
UNION ALL
SELECT 'opening-project',h.hold_id,h.project_location_id,h.catalog_id,h.catalog_revision,h.checked_out
FROM brickvault.project_opening_custody h;


-- Fresh reservations can use confirmed remaining stock after consumption.
-- Keep the same proof token for unchanged positions with no consumption.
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
    SELECT s.*,stock.on_hand,stock.unclaimed_units,stock.customer_units,stock.build_units,stock.consumed_units,
           (s.count_ok AND s.current_identity AND s.customer_movement_version=0
            AND s.ledger_quantity=s.quantity-control.consumed_units AND s.ledger_quantity=stock.on_hand
            AND stock.shipped=0 AND stock.on_hand=stock.unclaimed_units+stock.customer_units+stock.build_units
            AND control.consumed_units=stock.consumed_units AND control.consumed_cost=stock.consumed_cost
            AND stock.on_hand_cost+stock.consumed_cost=control.recorded_cost
            AND least(stock.build_units,stock.customer_units,stock.unclaimed_units)>=0
            AND (control.quantity,control.customer_units,control.build_units,control.unclaimed_units,control.in_custody,control.shipped,control.project_checked_out)=
                (s.quantity,stock.customer_units,stock.build_units,stock.unclaimed_units,0,0,0)
            AND coalesce(bins.quantity,0)=s.ledger_quantity
            AND (bins.position_id IS NULL OR (bins.location_id,bins.catalog_id,bins.catalog_revision)=
                (s.location_id,s.catalog_id,s.catalog_revision))
            AND stock.customer_units=coalesce((SELECT sum(p.quantity) FROM claims p
                WHERE (p.run_id,p.listing,p.position_id)=(s.run_id,s.listing,s.position_id)),0)) IS TRUE AS reconciled
    FROM scopes s
    LEFT JOIN brickvault.opening_current_stock stock USING(run_id,position_id,location_id,listing)
    LEFT JOIN brickvault.financial_opening_controls control USING(run_id,position_id,location_id,listing)
    LEFT JOIN brickvault.physical_stock_positions bins ON bins.position_id=s.position_id AND bins.origin='opening'
), listing_state AS (
    SELECT run_id,listing,bool_and(reconciled) AS reconciled,
           jsonb_agg(jsonb_build_array(position_id,catalog_id,catalog_revision,location_id,location_revision,
               count_revision,movement_version,on_hand,unclaimed_units,customer_units,build_units)
               || CASE WHEN consumed_units>0 THEN jsonb_build_array(consumed_units) ELSE '[]'::jsonb END ORDER BY position_id) AS balances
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
    -- inspected return or recorded use. Reconcile the position's remaining
    -- stock to the opening roster. Buyer movements and pending recounts still block.
    IF NOT EXISTS (
        SELECT FROM brickvault.opening_count_state c
        JOIN brickvault.opening_current_stock s USING(run_id,position_id,location_id)
        JOIN brickvault.financial_opening_controls a USING(run_id,position_id,location_id,listing)
        WHERE (c.run_id,c.position_id,c.location_id,s.listing)=(NEW.run_id,NEW.position_id,NEW.location_id,NEW.listing)
          AND c.revision=NEW.count_revision AND c.location_revision=NEW.location_revision
          AND c.movement_version=NEW.movement_version AND c.customer_movement_version=0 AND c.open_shortage_id IS NULL
          AND c.ledger_quantity=origin.quantity-a.consumed_units AND s.on_hand=c.ledger_quantity
          AND a.consumed_units=s.consumed_units AND a.consumed_cost=s.consumed_cost
          AND s.on_hand_cost+s.consumed_cost=a.recorded_cost
          AND c.ledger_quantity=coalesce((SELECT b.quantity FROM brickvault.physical_stock_positions b
              WHERE b.origin='opening' AND (b.position_id,b.location_id,b.catalog_id,b.catalog_revision)=
                  (origin.position_id,origin.location_id,origin.catalog_id,origin.catalog_revision)),0)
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

CREATE FUNCTION brickvault.guard_project_opening_consumption_input() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    plan brickvault.build_project_revisions%ROWTYPE;
    held brickvault.current_project_opening_reservations%ROWTYPE;
    origin brickvault.project_opening_local_state%ROWTYPE;
    control brickvault.financial_opening_controls%ROWTYPE;
    observations brickvault.opening_verified_passes%ROWTYPE;
    bins uuid[];
BEGIN
    IF current_setting('transaction_isolation') NOT IN ('read committed','read uncommitted') THEN
        RAISE check_violation USING CONSTRAINT='project_use_invalid';
    END IF;
    PERFORM pg_advisory_xact_lock_shared(471139,145);
    PERFORM pg_advisory_xact_lock(471139,64);
    PERFORM pg_advisory_xact_lock(471139,65);
    PERFORM pg_advisory_xact_lock(471139,66);
    PERFORM pg_advisory_xact_lock(471139,63);
    PERFORM pg_advisory_xact_lock(8503,hashtext(NEW.project_id::text));

    SELECT * INTO plan FROM brickvault.build_project_revisions WHERE project_id=NEW.project_id ORDER BY revision DESC LIMIT 1;
    IF NOT FOUND OR plan.revision IS DISTINCT FROM NEW.project_revision OR plan.archived
       OR plan.build_status IS DISTINCT FROM 'in-progress' OR plan.permanent_use IS DISTINCT FROM 'personal'
       OR EXISTS (SELECT FROM brickvault.project_consumptions p WHERE p.project_id=NEW.project_id OR p.command_id=NEW.command_id)
       OR EXISTS (SELECT FROM brickvault.current_project_opening_links WHERE project_id=NEW.project_id)
       OR NEW.ordinal<>coalesce((SELECT max(i.ordinal) FROM brickvault.project_opening_consumption_inputs i
                                 WHERE i.command_id=NEW.command_id),0)+1
    THEN RAISE check_violation USING CONSTRAINT='project_use_invalid'; END IF;

    -- Freeze every bin in the posting before the first input disappears.
    -- An existing receipt release in this transaction still needs its fence.
    IF NEW.ordinal=1 THEN
        SELECT array_agg(DISTINCT q.bin ORDER BY q.bin) INTO bins
        FROM (
            SELECT location_id AS bin FROM brickvault.project_opening_custody WHERE project_id=NEW.project_id
            UNION ALL SELECT project_location_id FROM brickvault.project_opening_custody WHERE project_id=NEW.project_id
            UNION ALL
            SELECT h.location_id FROM brickvault.stock_build_holds h
            WHERE h.project_id=NEW.project_id AND (
                EXISTS (SELECT FROM brickvault.current_build_holds c WHERE c.id=h.id)
                OR EXISTS (SELECT FROM brickvault.stock_build_hold_releases r
                           WHERE r.hold_id=h.id AND r.xmin=pg_current_xact_id()::xid))
        ) q;
        PERFORM 1 FROM brickvault.catalog
        WHERE id IN (SELECT (line#>>'{catalog,id}')::uuid FROM jsonb_array_elements(plan.lines) line)
        ORDER BY id FOR SHARE;
        PERFORM 1 FROM brickvault.locations WHERE id=ANY(bins) ORDER BY id FOR SHARE;
        PERFORM brickvault.lock_location_capacity_fences(bins);
        PERFORM 1 FROM brickvault.bin_lock_policy_fence WHERE singleton FOR SHARE;
        IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='project_use_invalid'; END IF;
    END IF;

    SELECT * INTO held FROM brickvault.current_project_opening_reservations WHERE hold_id=NEW.hold_id;
    IF NOT FOUND OR NOT held.credited OR
       (held.revision,held.project_id,held.run_id,held.position_id,held.project_location_id,held.remaining_quantity,held.checked_out)
       IS DISTINCT FROM (NEW.expected_revision,NEW.project_id,NEW.run_id,NEW.position_id,NEW.location_id,NEW.quantity,NEW.quantity)
    THEN RAISE check_violation USING CONSTRAINT='project_use_invalid'; END IF;

    PERFORM brickvault.confirm_location_label(NEW.location_id,NEW.location_code,true,'project_use_invalid');
    PERFORM 1 FROM brickvault.locations WHERE (id,revision)=(NEW.location_id,NEW.location_revision) FOR SHARE;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='project_use_invalid'; END IF;

    SELECT line->'catalog' INTO NEW.catalog FROM jsonb_array_elements(plan.lines) line
    WHERE ((line#>>'{catalog,id}')::uuid,(line#>>'{catalog,revision}')::integer)=(held.catalog_id,held.catalog_revision);
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='project_use_invalid'; END IF;

    SELECT * INTO origin FROM brickvault.project_opening_local_state s
    WHERE (s.run_id,s.position_id,s.location_id,s.listing,s.catalog_id,s.catalog_revision)=
          (held.run_id,held.position_id,held.location_id,held.listing,held.catalog_id,held.catalog_revision);
    IF NOT FOUND OR NOT origin.count_ok OR NOT origin.current_identity OR origin.customer_movement_version<>0
       OR NOT EXISTS (
           SELECT FROM brickvault.physical_stock_positions b WHERE b.origin='opening-project'
             AND (b.position_id,b.location_id,b.catalog_id,b.catalog_revision,b.quantity)=
                 (NEW.hold_id,NEW.location_id,held.catalog_id,held.catalog_revision,NEW.quantity))
    THEN RAISE check_violation USING CONSTRAINT='project_use_invalid'; END IF;

    SELECT a.* INTO control
    FROM brickvault.financial_opening_controls a
    JOIN brickvault.opening_current_stock s USING(run_id,position_id,location_id,listing)
    WHERE (a.run_id,a.position_id,a.location_id,a.listing,a.catalog_id,a.catalog_revision)=
          (origin.run_id,origin.position_id,origin.location_id,origin.listing,origin.catalog_id,origin.catalog_revision)
      AND a.quantity=origin.quantity AND a.quantity=s.on_hand+s.shipped+s.consumed_units
      AND s.on_hand=s.build_units+s.customer_units+s.unclaimed_units
      AND (a.build_units,a.customer_units-a.shipped,a.unclaimed_units,a.shipped,a.consumed_units,a.consumed_cost,a.currency)
          =(s.build_units,s.customer_units,s.unclaimed_units,s.shipped,s.consumed_units,s.consumed_cost,s.currency)
      AND a.recorded_cost=s.on_hand_cost+s.shipped_cost+s.consumed_cost AND a.shipped_minor=s.shipped_cost*100
      AND a.project_checked_out BETWEEN NEW.quantity AND s.build_units
      AND a.project_checked_out=(SELECT sum(h.checked_out) FROM brickvault.project_opening_custody h
              WHERE (h.run_id,h.position_id,h.location_id,h.listing)=(a.run_id,a.position_id,a.location_id,a.listing))
      AND a.in_custody BETWEEN 0 AND s.customer_units
      AND least(s.unclaimed_units,s.customer_units,s.build_units,s.consumed_units)>=0
      AND s.on_hand-a.in_custody-a.project_checked_out=origin.ledger_quantity
      AND a.unit_cost>0
      AND origin.ledger_quantity=coalesce((SELECT b.quantity FROM brickvault.physical_stock_positions b
              WHERE b.origin='opening' AND (b.position_id,b.location_id,b.catalog_id,b.catalog_revision)=
                    (origin.position_id,origin.location_id,origin.catalog_id,origin.catalog_revision)),0);
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='project_use_invalid'; END IF;

    -- Checkout retained protection. Revalidate the listing and buyer scope
    -- before the irreversible stock and cost posting.
    SELECT * INTO observations FROM brickvault.opening_verified_passes WHERE run_id=NEW.run_id;
    NEW.recorded_at:=clock_timestamp();
    IF NOT FOUND OR observations.sweep_start+interval '5 minutes'<=NEW.recorded_at THEN
        RAISE check_violation USING CONSTRAINT='project_use_invalid';
    END IF;
    NEW.source_location_id:=origin.location_id;
    NEW.listing:=origin.listing;
    NEW.catalog_id:=origin.catalog_id;
    NEW.catalog_revision:=origin.catalog_revision;
    NEW.currency:=control.currency;
    NEW.unit_cost:=control.unit_cost;
    NEW.item_cost:=control.unit_cost*NEW.quantity;
    NEW.count_revision:=origin.count_revision;
    NEW.movement_version:=origin.movement_version;
    NEW.first_scan_id:=observations.first_scan_id;
    NEW.scan_id:=observations.scan_id;
    NEW.first_sweep_id:=observations.first_sweep_id;
    NEW.sweep_id:=observations.sweep_id;
    RETURN NEW;
END $$;

CREATE TRIGGER guard_project_opening_consumption_input BEFORE INSERT ON brickvault.project_opening_consumption_inputs
    FOR EACH ROW EXECUTE FUNCTION brickvault.guard_project_opening_consumption_input();

-- Preserve the original receipt slot and custody checks. Opening inputs
-- contribute exact catalog quantities from their independent custody journal.
CREATE OR REPLACE FUNCTION brickvault.require_project_consumption() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    requirements jsonb;
BEGIN
    -- The final input rechecks the complete posting even if a writer forces
    -- deferred constraints early and appends another input in the same transaction.
    IF TG_TABLE_NAME='project_consumption_inputs' THEN
        IF EXISTS (SELECT FROM brickvault.project_consumption_inputs
                WHERE command_id=NEW.command_id AND ordinal>NEW.ordinal) THEN RETURN NULL; END IF;
    ELSIF TG_TABLE_NAME='project_opening_consumption_inputs' THEN
        IF EXISTS (SELECT FROM brickvault.project_opening_consumption_inputs
                WHERE command_id=NEW.command_id AND ordinal>NEW.ordinal) THEN RETURN NULL; END IF;
    END IF;
    SELECT plan.lines INTO requirements FROM brickvault.project_consumptions parent
    JOIN brickvault.build_project_revisions plan ON (plan.project_id,plan.revision)=(parent.project_id,parent.project_revision)
    WHERE parent.command_id=NEW.command_id;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='project_use_invalid'; END IF;

    IF EXISTS (
        WITH required AS (
            SELECT (value#>>'{catalog,id}')::uuid AS catalog_id,(value#>>'{catalog,revision}')::integer AS catalog_revision,
                (value->>'quantity')::integer AS quantity FROM jsonb_array_elements(requirements)
        ), inputs AS (
            SELECT p.catalog_id,p.catalog_revision,i.quantity
            FROM brickvault.project_consumption_inputs i JOIN brickvault.placement_positions p ON p.id=i.position_id
            WHERE i.command_id=NEW.command_id
            UNION ALL
            SELECT i.catalog_id,i.catalog_revision,i.quantity
            FROM brickvault.project_opening_consumption_inputs i WHERE i.command_id=NEW.command_id
        ), used AS (
            SELECT catalog_id,catalog_revision,sum(quantity) AS quantity FROM inputs GROUP BY catalog_id,catalog_revision
        )
        SELECT FROM required FULL JOIN used USING (catalog_id,catalog_revision)
        WHERE required.quantity IS DISTINCT FROM used.quantity
    ) OR EXISTS (
        SELECT FROM (
            SELECT i.ordinal,row_number() OVER (ORDER BY r.hold_id) AS expected
            FROM brickvault.project_consumption_inputs i JOIN brickvault.stock_build_hold_releases r ON r.id=i.release_id
            WHERE i.command_id=NEW.command_id
        ) seq WHERE seq.ordinal<>seq.expected
    ) OR EXISTS (
        SELECT FROM (
            SELECT i.ordinal,row_number() OVER (ORDER BY i.hold_id) AS expected,
                   i.project_id,i.project_revision,parent.project_id AS posted_project,parent.project_revision AS posted_revision,
                   i.xmin=parent.xmin AS same_post,plan.permanent_use
            FROM brickvault.project_opening_consumption_inputs i JOIN brickvault.project_consumptions parent USING(command_id)
            JOIN brickvault.build_project_revisions plan ON (plan.project_id,plan.revision)=(parent.project_id,parent.project_revision)
            WHERE i.command_id=NEW.command_id
        ) seq WHERE seq.ordinal<>seq.expected OR NOT seq.same_post OR seq.permanent_use IS DISTINCT FROM 'personal'
                 OR (seq.project_id,seq.project_revision) IS DISTINCT FROM (seq.posted_project,seq.posted_revision)
    ) OR EXISTS (
        SELECT FROM brickvault.project_consumption_inputs i WHERE i.command_id=NEW.command_id AND (
            EXISTS (SELECT FROM brickvault.project_custody WHERE release_id=i.release_id)
            OR EXISTS (SELECT FROM brickvault.project_custody_exceptions WHERE release_id=i.release_id))
    ) THEN RAISE check_violation USING CONSTRAINT='project_use_invalid'; END IF;
    RETURN NULL;
END $$;

CREATE CONSTRAINT TRIGGER require_complete_project_opening_inputs AFTER INSERT ON brickvault.project_opening_consumption_inputs
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION brickvault.require_project_consumption();

CREATE TRIGGER protect_project_opening_consumption_input BEFORE UPDATE OR DELETE ON brickvault.project_opening_consumption_inputs
    FOR EACH ROW EXECUTE FUNCTION brickvault.protect_project_consumption();
CREATE TRIGGER protect_project_opening_consumption_history BEFORE TRUNCATE ON brickvault.project_opening_consumption_inputs
    FOR EACH STATEMENT EXECUTE FUNCTION brickvault.protect_project_consumption();

REVOKE ALL ON brickvault.project_opening_consumption_inputs FROM PUBLIC,bv_api,bv_worker;
GRANT SELECT ON brickvault.project_opening_consumption_inputs,brickvault.financial_opening_inventory,
    brickvault.financial_opening_controls TO bv_api;
GRANT INSERT (command_id,ordinal,project_id,project_revision,hold_id,expected_revision,run_id,position_id,
    location_id,location_revision,location_code,quantity) ON brickvault.project_opening_consumption_inputs TO bv_api;
REVOKE ALL ON FUNCTION brickvault.guard_project_opening_consumption_input() FROM PUBLIC,bv_api,bv_worker;
