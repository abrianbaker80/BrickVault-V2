-- Existing admissions have no provable observation boundary. Give them a
-- fresh one at upgrade, without altering their original roster or digest.
ALTER TABLE brickvault.opening_stock_admissions
    ADD COLUMN reservation_after timestamptz NOT NULL DEFAULT clock_timestamp();

-- Trigger names determine execution order. Exclude discovery before
-- check_opening_binding takes lock 66, and keep it out through commit.
-- Never accept a caller-supplied boundary or the pre-wait default.
CREATE FUNCTION brickvault.opening_admission_boundary() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    PERFORM pg_advisory_xact_lock(471139,145);
    PERFORM pg_advisory_xact_lock(471139,64);
    NEW.reservation_after:=clock_timestamp();
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION brickvault.opening_admission_boundary() FROM PUBLIC;
CREATE TRIGGER begin_opening_admission BEFORE INSERT ON brickvault.opening_stock_admissions
    FOR EACH ROW EXECUTE FUNCTION brickvault.opening_admission_boundary();

-- A notification arriving during confirmation must sort before or after
-- that reservation, even if its insert waits for an in-flight collector.
CREATE FUNCTION brickvault.order_hint_boundary() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    PERFORM pg_advisory_xact_lock(471139,65);
    NEW.recorded_at:=clock_timestamp();
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION brickvault.order_hint_boundary() FROM PUBLIC;
CREATE TRIGGER order_hint_boundary BEFORE INSERT ON brickvault.sim_order_collection_hints
    FOR EACH ROW EXECUTE FUNCTION brickvault.order_hint_boundary();

-- Read evidence only. Physical capacity comes from reconciled positions,
-- never from the quantity on a simulator listing. Select by sequence BEFORE
-- checking completeness so a recent failure cannot expose an older success.
CREATE VIEW brickvault.opening_reservation_evidence WITH (security_barrier=true) AS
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
    SELECT s.order_id,r.revision,r.simulator_revision,r.id AS request_id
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
SELECT r.order_id AS remote_order,r.revision AS order_revision,lot.inventory_id::text AS listing,
       r.total_count AS quantity,p.first_scan_id,p.scan_id,p.first_sweep_id,p.sweep_id,v.request_id
FROM stable p
CROSS JOIN verified v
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
                    AND NOT EXISTS (SELECT FROM verified seen WHERE seen.order_id=known.order_id))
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
REVOKE ALL ON brickvault.opening_reservation_evidence FROM PUBLIC;

ALTER TABLE brickvault.commands DROP CONSTRAINT commands_kind_check;
ALTER TABLE brickvault.commands ADD CONSTRAINT commands_kind_check CHECK (kind IN
    ('catalog','location','purchase','delivery','putaway','offer','transfer','count','hold','hold-release',
     'stock-loss','recount','offer-withdrawal','quarantine','quarantine-release','shortage-closure','stock-loss-recovery',
     'part-out','part-out-output','location-label','location-archive','location-capacity','set-inspection',
     'pooled-offer-unapplied','invoice-component','sim-lot-bind','sim-lot-retire','sim-order-lot-resolve',
     'fulfillment-custody','fulfillment-address','fulfillment-document','fulfillment-postage','fulfillment-dispatch',
     'fulfillment-closure','fulfillment-refund','financial-settlement','financial-invoice-allocation','financial-invoice-allocation-closed',
     'intake-unit-weight','catalog-visual-color','catalog-visual-image','bin-lock-policy','bin-lock','figure-repair','figure-input','fulfillment-opening-pick','fulfillment-opening-pack','fulfillment-opening-handoff',
     'opening-count','opening-count-close','fulfillment-opening-reservation'));

-- One immutable supplemental commitment per new order. The original
-- admission and its claim ranges remain untouched. No pick slots, parcels
-- or dispatch instructions can be created by this journal.
CREATE TABLE brickvault.opening_reservations (
    id uuid PRIMARY KEY,
    command_id uuid NOT NULL UNIQUE REFERENCES brickvault.audit(command_id) DEFERRABLE INITIALLY DEFERRED,
    run_id uuid NOT NULL,
    position_id uuid NOT NULL,
    location_id uuid NOT NULL REFERENCES brickvault.locations(id),
    listing text NOT NULL,
    remote_order bigint NOT NULL UNIQUE,
    order_revision integer NOT NULL,
    quantity integer NOT NULL,
    location_revision integer NOT NULL,
    count_revision integer NOT NULL,
    movement_version integer NOT NULL,
    prior_unclaimed integer NOT NULL,
    first_scan_id uuid NOT NULL REFERENCES brickvault.sim_order_scans(id),
    scan_id uuid NOT NULL REFERENCES brickvault.sim_order_scans(id),
    first_sweep_id uuid NOT NULL REFERENCES brickvault.sim_inventory_sweeps(id),
    sweep_id uuid NOT NULL REFERENCES brickvault.sim_inventory_sweeps(id),
    request_id uuid NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY (run_id,position_id) REFERENCES brickvault.opening_positions,
    FOREIGN KEY (remote_order,order_revision) REFERENCES brickvault.sim_order_revisions,
    FOREIGN KEY (request_id,remote_order) REFERENCES brickvault.sim_order_read_requests(id,order_id),
    CONSTRAINT opening_reservation_invalid CHECK (
        id=command_id AND id<>'00000000-0000-0000-0000-000000000000'
        AND remote_order>0 AND order_revision=1 AND quantity>0 AND prior_unclaimed>=quantity
        AND location_revision>0 AND count_revision>=0 AND movement_version=0
        AND first_scan_id<>scan_id AND first_sweep_id<>sweep_id)
);
CREATE INDEX opening_reservation_position ON brickvault.opening_reservations(run_id,position_id);
REVOKE ALL ON brickvault.opening_reservations,brickvault.opening_reservation_evidence FROM PUBLIC;

-- Only the classification changes. Derive customer and unclaimed balances
-- from actual opening custody and preserve the handoff and cost projections.
CREATE OR REPLACE VIEW brickvault.opening_current_stock AS
SELECT s.run_id,s.position_id,s.location_id,s.listing,
       s.quantity-coalesce(h.units,0) AS on_hand,
       p.customer_units-coalesce(h.units,0)+coalesce(r.units,0) AS customer_units,
       p.build_units,p.unclaimed_units-coalesce(r.units,0) AS unclaimed_units,
       p.currency,p.recorded_cost-coalesce(h.cost,0)/100 AS on_hand_cost,
       coalesce(h.units,0) AS shipped,coalesce(h.cost,0)/100 AS shipped_cost
FROM brickvault.opening_stock_scopes s
JOIN brickvault.opening_position_custody p USING(run_id,position_id)
LEFT JOIN (SELECT run_id,position_id,sum(quantity) AS units,sum(cost_minor) AS cost
           FROM brickvault.opening_handoff_lines GROUP BY run_id,position_id) h USING(run_id,position_id)
LEFT JOIN (SELECT run_id,position_id,sum(quantity) AS units
           FROM brickvault.opening_reservations GROUP BY run_id,position_id) r USING(run_id,position_id);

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
       a.color_id,a.condition_code,a.currency,a.quantity,a.unit_cost,a.recorded_cost,a.build_units,
       a.unclaimed_units-coalesce(r.units,0) AS unclaimed_units,
       a.customer_units+coalesce(r.units,0) AS customer_units,
       coalesce(t.in_custody,0) AS in_custody,coalesce(t.shipped,0) AS shipped,
       coalesce(t.cost_minor,0) AS shipped_minor
FROM admitted a LEFT JOIN totals t USING(run_id,position_id)
LEFT JOIN reserved r USING(run_id,position_id,location_id,listing);

CREATE FUNCTION brickvault.guard_opening_reservation() RETURNS trigger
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

    -- An exact count followed by an explicit shortage closure is valid.
    -- An open discrepancy, pending recount or any custody history is not.
    IF NOT EXISTS (
        SELECT FROM brickvault.opening_count_state c
        JOIN brickvault.opening_current_stock s USING(run_id,position_id,location_id)
        JOIN brickvault.financial_opening_controls a USING(run_id,position_id,location_id,listing)
        WHERE (c.run_id,c.position_id,c.location_id,s.listing)=(NEW.run_id,NEW.position_id,NEW.location_id,NEW.listing)
          AND c.revision=NEW.count_revision AND c.location_revision=NEW.location_revision
          AND c.movement_version=NEW.movement_version AND c.open_shortage_id IS NULL
          AND c.ledger_quantity=origin.quantity AND s.on_hand=c.ledger_quantity
          AND s.unclaimed_units=NEW.prior_unclaimed AND s.unclaimed_units>=NEW.quantity
          AND (a.quantity,a.build_units,a.customer_units,a.unclaimed_units,a.in_custody,a.shipped)=
              (origin.quantity,s.build_units,s.customer_units,s.unclaimed_units,0,0)
          AND s.build_units+s.customer_units+s.unclaimed_units=s.on_hand)
       OR EXISTS (
           SELECT FROM brickvault.opening_count_history e
           WHERE (e.run_id,e.position_id,e.revision)=(NEW.run_id,NEW.position_id,NEW.count_revision)
             AND (e.location_revision<>NEW.location_revision OR e.ledger_quantity<>origin.quantity
                  OR (e.action='observe' AND e.counted_quantity<>e.ledger_quantity)))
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
CREATE TRIGGER guard_opening_reservation BEFORE INSERT OR UPDATE OR DELETE ON brickvault.opening_reservations
    FOR EACH ROW EXECUTE FUNCTION brickvault.guard_opening_reservation();
CREATE TRIGGER guard_opening_reservation_truncate BEFORE TRUNCATE ON brickvault.opening_reservations
    FOR EACH STATEMENT EXECUTE FUNCTION brickvault.guard_opening_reservation();
CREATE TRIGGER guard_opening_reservation_command BEFORE UPDATE ON brickvault.commands
    FOR EACH ROW WHEN (OLD.kind='fulfillment-opening-reservation' OR NEW.kind='fulfillment-opening-reservation')
    EXECUTE FUNCTION brickvault.guard_opening_reservation();
CREATE TRIGGER guard_opening_reservation_audit BEFORE UPDATE ON brickvault.audit
    FOR EACH ROW EXECUTE FUNCTION brickvault.guard_opening_reservation();

-- Require a one-to-one audited receipt, including when the application
-- appends the command before its reservation in the same transaction.
CREATE FUNCTION brickvault.require_opening_reservation_receipt() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM brickvault.opening_reservations r JOIN brickvault.commands c USING(command_id)
        JOIN brickvault.audit a USING(command_id)
        WHERE r.command_id=NEW.command_id AND c.entity_id=r.id AND c.revision=1
          AND c.kind='fulfillment-opening-reservation'
    ) THEN RAISE check_violation USING CONSTRAINT='opening_reservation_receipt'; END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER opening_reservation_receipt AFTER INSERT ON brickvault.opening_reservations
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION brickvault.require_opening_reservation_receipt();
CREATE CONSTRAINT TRIGGER opening_reservation_event AFTER INSERT ON brickvault.commands
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.kind='fulfillment-opening-reservation')
    EXECUTE FUNCTION brickvault.require_opening_reservation_receipt();

-- Persist the fence by remote order, even if a later revision removes the
-- original listing. Review and cancellation observations remain recordable.
CREATE FUNCTION brickvault.protect_reserved_order() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    customer_order bigint;
BEGIN
    -- A writer waiting behind a reservation must see its committed row
    -- before inserting a receipt allocation, parcel or shipping record.
    IF current_setting('transaction_isolation') NOT IN ('read committed','read uncommitted') THEN
        RAISE check_violation USING CONSTRAINT='opening_reservation_stale';
    END IF;
    IF TG_TABLE_NAME='sim_customer_demand_allocations' THEN
        PERFORM pg_advisory_xact_lock(471139,66);
        SELECT order_id INTO STRICT customer_order FROM brickvault.sim_customer_demand_events WHERE id=NEW.event_id;
    ELSE
        PERFORM pg_advisory_xact_lock(471139,65);
        customer_order:=NEW.order_id;
    END IF;
    IF EXISTS (SELECT FROM brickvault.opening_reservations WHERE remote_order=customer_order) THEN
        RAISE check_violation USING CONSTRAINT='opening_reservation_protected';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER protect_reserved_allocation BEFORE INSERT ON brickvault.sim_customer_demand_allocations
    FOR EACH ROW EXECUTE FUNCTION brickvault.protect_reserved_order();
CREATE TRIGGER protect_reserved_fulfillment BEFORE INSERT ON brickvault.fulfillment_events
    FOR EACH ROW WHEN (NEW.kind IN ('pick','short','substitution','pack','handoff'))
    EXECUTE FUNCTION brickvault.protect_reserved_order();
CREATE TRIGGER protect_reserved_parcel BEFORE INSERT ON brickvault.fulfillment_parcels
    FOR EACH ROW EXECUTE FUNCTION brickvault.protect_reserved_order();
CREATE TRIGGER protect_reserved_documents BEFORE INSERT ON brickvault.fulfillment_shipping_documents
    FOR EACH ROW EXECUTE FUNCTION brickvault.protect_reserved_order();
CREATE TRIGGER protect_reserved_handoff BEFORE INSERT ON brickvault.fulfillment_handoff_shipping
    FOR EACH ROW EXECUTE FUNCTION brickvault.protect_reserved_order();

CREATE FUNCTION brickvault.post_opening_reservation(
    command_id uuid,run_id uuid,position_id uuid,location_id uuid,listing text,remote_order bigint,
    order_revision integer,quantity integer,location_revision integer,count_revision integer,
    movement_version integer,prior_unclaimed integer,first_scan_id uuid,scan_id uuid,
    first_sweep_id uuid,sweep_id uuid,request_id uuid)
RETURNS void LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog AS $$
    INSERT INTO brickvault.opening_reservations(id,command_id,run_id,position_id,location_id,listing,remote_order,
        order_revision,quantity,location_revision,count_revision,movement_version,prior_unclaimed,
        first_scan_id,scan_id,first_sweep_id,sweep_id,request_id)
    VALUES ($1,$1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17)
$$;
REVOKE ALL ON FUNCTION brickvault.guard_opening_reservation(),brickvault.require_opening_reservation_receipt(),
    brickvault.protect_reserved_order(),
    brickvault.post_opening_reservation(uuid,uuid,uuid,uuid,text,bigint,integer,integer,integer,integer,integer,integer,uuid,uuid,uuid,uuid,uuid)
    FROM PUBLIC;
