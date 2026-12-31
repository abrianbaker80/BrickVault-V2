-- Checkout preserves the recorded hold and basis. Inspected return restores the
-- exact units to the admitted bin and releases that quantity from the hold.
ALTER TABLE brickvault.project_opening_reservations
    ADD COLUMN project_location_id uuid REFERENCES brickvault.locations(id),
    ADD COLUMN project_location_revision integer,
    ADD COLUMN confirmed_project_bin_code text,
    ADD COLUMN inspected boolean,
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


CREATE OR REPLACE FUNCTION brickvault.guard_project_opening_reservation() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    plan brickvault.build_project_revisions%ROWTYPE;
    origin brickvault.project_opening_local_state%ROWTYPE;
    active brickvault.project_opening_balances%ROWTYPE;
    proof brickvault.project_opening_reservation_proof%ROWTYPE;
    observations brickvault.opening_verified_passes%ROWTYPE;
    project_bin_revision integer;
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
               OR NOT origin.current_identity
            THEN RAISE check_violation USING CONSTRAINT='project_reservation_ineligible'; END IF;
            destination:=NEW.location_id;
        END IF;

        IF destination IS NOT NULL THEN
            IF NOT brickvault.bin_allows_part(destination,NEW.catalog_id,NEW.catalog_revision) THEN
                RAISE check_violation USING CONSTRAINT='bin_lock_conflict';
            END IF;
            PERFORM brickvault.check_location_capacity(destination,NEW.quantity,0);
            PERFORM brickvault.check_finished_transfer_storage(destination,NEW.catalog_id,NEW.catalog_revision,NEW.quantity);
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
        PERFORM brickvault.check_finished_transfer_storage(
            CASE NEW.action WHEN 'checkout' THEN NEW.project_location_id ELSE NEW.location_id END,
            NEW.catalog_id,NEW.catalog_revision,0);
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
          AND (coalesce(filter,'')='' OR lower(filter) IN (h.hold_id::text,replace(h.hold_id::text,'-',''),
              '{'||h.hold_id::text||'}','('||h.hold_id::text||')') OR strpos(lower(s.item_number),lower(filter))>0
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
GRANT INSERT (location_revision,project_location_id,project_location_revision,confirmed_project_bin_code,inspected)
    ON brickvault.project_opening_reservations TO bv_api;
REVOKE ALL ON FUNCTION brickvault.check_project_opening_custody_storage(),
    brickvault.guard_opening_project_recount(),brickvault.opening_project_stock_matches(uuid,text,text) FROM PUBLIC,bv_api,bv_worker;
GRANT EXECUTE ON FUNCTION brickvault.opening_project_stock_matches(uuid,text,text) TO bv_api;
