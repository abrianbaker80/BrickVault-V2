ALTER TABLE brickvault.commands DROP CONSTRAINT commands_kind_check;
ALTER TABLE brickvault.commands ADD CONSTRAINT commands_kind_check CHECK (kind IN
    ('catalog','location','purchase','delivery','putaway','offer','transfer','count','hold','hold-release',
     'stock-loss','recount','offer-withdrawal','quarantine','quarantine-release','shortage-closure','stock-loss-recovery',
     'part-out','part-out-output','location-label','location-archive','location-capacity','set-inspection',
     'pooled-offer-unapplied','invoice-component','sim-lot-bind','sim-lot-retire','sim-order-lot-resolve',
     'fulfillment-custody','fulfillment-address','fulfillment-document','fulfillment-postage','fulfillment-dispatch',
     'fulfillment-closure','fulfillment-refund','financial-settlement','financial-invoice-allocation','financial-invoice-allocation-closed',
     'intake-unit-weight','catalog-visual-color','catalog-visual-image','bin-lock-policy','bin-lock','figure-repair','figure-input','fulfillment-opening-pick'));

-- A sealed allocation, the admitted physical origin and a current simulator
-- observation are distinct evidence. Never manufacture a purchase or offer.
CREATE TABLE brickvault.opening_pick_events (
    id uuid PRIMARY KEY,
    command_id uuid UNIQUE NOT NULL REFERENCES brickvault.audit(command_id) DEFERRABLE INITIALLY DEFERRED,
    run_id uuid NOT NULL,
    order_id uuid NOT NULL,
    claim_id uuid NOT NULL,
    position_id uuid NOT NULL,
    remote_order bigint NOT NULL,
    order_revision integer NOT NULL,
    version integer NOT NULL CHECK (version>0),
    action text NOT NULL CHECK (action IN ('pick','inspect-return')),
    bin_code text NOT NULL CHECK (length(bin_code) BETWEEN 1 AND 48),
    tote_code text NOT NULL CHECK (length(tote_code) BETWEEN 1 AND 64 AND btrim(tote_code)=tote_code
                                  AND tote_code !~ '[[:cntrl:]]'),
    observed_item text NOT NULL,
    observed_color integer NOT NULL,
    observed_condition text NOT NULL CHECK (observed_condition IN ('N','U')),
    quantity integer NOT NULL CHECK (quantity BETWEEN 1 AND 1000000),
    pick_id uuid REFERENCES brickvault.opening_pick_events(id),
    basis_slots int4multirange NOT NULL CHECK (NOT isempty(basis_slots)),
    cost_minor numeric NOT NULL CHECK (cost_minor>=0),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (run_id,order_id,version),
    FOREIGN KEY (run_id,order_id) REFERENCES brickvault.opening_orders,
    FOREIGN KEY (run_id,claim_id) REFERENCES brickvault.opening_claims,
    FOREIGN KEY (run_id,position_id) REFERENCES brickvault.opening_positions,
    FOREIGN KEY (remote_order,order_revision) REFERENCES brickvault.sim_order_revisions,
    CHECK ((action='pick')=(pick_id IS NULL))
);
CREATE INDEX opening_pick_origin ON brickvault.opening_pick_events(run_id,position_id,claim_id);
CREATE INDEX opening_pick_return ON brickvault.opening_pick_events(pick_id) WHERE pick_id IS NOT NULL;
REVOKE ALL ON brickvault.opening_pick_events FROM PUBLIC;

-- Admission survives an empty bin. Purchase-only readers must still detect
-- the opening origin while every piece is in tote custody.
CREATE VIEW brickvault.opening_stock_scopes AS
SELECT a.run_id,x.* FROM brickvault.opening_stock_admissions a
CROSS JOIN LATERAL jsonb_to_recordset(a.positions)
    AS x(position_id uuid,location_id uuid,catalog_id uuid,catalog_revision integer,quantity integer,
         item_number text,color_id integer,condition_code text,listing text);
REVOKE ALL ON brickvault.opening_stock_scopes FROM PUBLIC;

-- Serialize either direction of the ownership check with normal lot binding.
CREATE FUNCTION brickvault.guard_opening_binding() RETURNS trigger LANGUAGE plpgsql
SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    PERFORM pg_advisory_xact_lock(471139,66);
    IF TG_TABLE_NAME='opening_stock_admissions' THEN
        IF EXISTS (SELECT FROM jsonb_to_recordset(NEW.positions) AS s(listing text)
                   JOIN brickvault.sim_lot_bindings b ON b.inventory_id::text=s.listing) THEN
            RAISE check_violation USING CONSTRAINT='opening_listing_already_bound';
        END IF;
    ELSIF EXISTS (SELECT FROM brickvault.opening_stock_scopes WHERE listing=NEW.inventory_id::text) THEN
        RAISE check_violation USING CONSTRAINT='sim_lot_interval';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION brickvault.guard_opening_binding() FROM PUBLIC;
CREATE TRIGGER check_opening_binding BEFORE INSERT ON brickvault.opening_stock_admissions
    FOR EACH ROW EXECUTE FUNCTION brickvault.guard_opening_binding();
CREATE TRIGGER check_opening_binding BEFORE INSERT ON brickvault.sim_lot_bindings
    FOR EACH ROW EXECUTE FUNCTION brickvault.guard_opening_binding();

-- A return spends slots from its own pick. The same slot may later be
-- picked again. Subtract returns per pick before combining outstanding slots.
CREATE VIEW brickvault.opening_pick_balances AS
SELECT e.run_id,e.order_id,e.claim_id,e.position_id,e.id AS pick_id,e.tote_code,
       (e.quantity-coalesce(r.units,0))::integer AS quantity,
       e.basis_slots-coalesce(r.slots,'{}'::int4multirange) AS slots,
       e.cost_minor-coalesce(r.cost,0) AS cost_minor
FROM brickvault.opening_pick_events e LEFT JOIN LATERAL (
    SELECT sum(quantity) AS units,range_agg(basis_slots) AS slots,sum(cost_minor) AS cost
    FROM brickvault.opening_pick_events WHERE pick_id=e.id
) r ON true WHERE e.action='pick' AND e.quantity>coalesce(r.units,0);
REVOKE ALL ON brickvault.opening_pick_balances FROM PUBLIC;

-- A tote has one active order across both origins. Codes for different
-- orders compete without regard to case. Subsequent scans use the exact
-- original code. Mixed-origin picking stays outside this rehearsal.
CREATE FUNCTION brickvault.pick_tote_conflict(customer_order bigint, tote text, opening boolean)
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT EXISTS (
        SELECT FROM (
            SELECT order_id,tote_code,false AS from_opening FROM brickvault.fulfillment_balances
            WHERE state IN ('picked','packed','recovery')
            UNION ALL
            SELECT e.remote_order,b.tote_code,true FROM brickvault.opening_pick_balances b
            JOIN brickvault.opening_pick_events e ON e.id=b.pick_id
        ) active
        WHERE (active.order_id=customer_order AND (active.tote_code<>tote OR active.from_opening<>opening))
           OR (active.order_id<>customer_order AND upper(active.tote_code)=upper(tote))
    )
$$;
REVOKE ALL ON FUNCTION brickvault.pick_tote_conflict(bigint,text,boolean) FROM PUBLIC;

CREATE FUNCTION brickvault.guard_receipt_pick_tote() RETURNS trigger LANGUAGE plpgsql
SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    PERFORM pg_advisory_xact_lock(471139,65);
    IF brickvault.pick_tote_conflict(NEW.order_id,NEW.tote_code,false) THEN
        RAISE check_violation USING CONSTRAINT='fulfillment_movement_source';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION brickvault.guard_receipt_pick_tote() FROM PUBLIC;
CREATE TRIGGER check_receipt_pick_tote BEFORE INSERT ON brickvault.fulfillment_movements
    FOR EACH ROW WHEN (NEW.from_state='bin') EXECUTE FUNCTION brickvault.guard_receipt_pick_tote();

CREATE OR REPLACE VIEW brickvault.physical_stock_positions AS
SELECT 'receipt'::text AS origin,id AS position_id,location_id,catalog_id,catalog_revision,quantity
FROM brickvault.current_placement_stock WHERE quantity>0
UNION ALL
SELECT 'opening',s.position_id,s.location_id,s.catalog_id,s.catalog_revision,
       (s.quantity-coalesce(t.units,0))::integer
FROM brickvault.opening_stock_scopes s LEFT JOIN (
    SELECT run_id,position_id,sum(quantity) AS units FROM brickvault.opening_pick_balances
    GROUP BY run_id,position_id
) t USING (run_id,position_id)
WHERE s.quantity>coalesce(t.units,0);

-- Only a current paid simulator order with a complete, unambiguous match can
-- authorize new picks. Its unbound demand is a warning, never a second hold.
CREATE VIEW brickvault.opening_pick_sources AS
WITH lines AS (
    SELECT l.*,f.fact,count(*) OVER (PARTITION BY l.run_id,l.order_id) AS line_count,
           count(*) OVER (PARTITION BY l.run_id,l.order_id,f.fact->>'remote_lot') AS listing_count
    FROM brickvault.opening_lines l JOIN brickvault.opening_sources f
        ON (f.run_id,f.source)=(l.run_id,l.line_id)
), sources AS (
    SELECT o.run_id,o.order_id,f.line_id,f.claim_id,f.position_id,s.location_id,s.catalog_id,s.catalog_revision,
           loc.code AS bin_code,s.condition_code,s.color_id,s.item_number,s.listing,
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
            AND l.fact->>'remote_lot'=s.listing AND l.fact->>'item_no'=s.item_number
            AND l.fact->>'item_type'='PART' AND l.fact->>'condition'=s.condition_code
            AND l.fact->>'color'=lot.fact->>'color'
            AND d.reason='no_historical_binding' AND d.state='review' AND d.binding_id IS NULL
            AND d.protected_quantity=0 AND d.required_quantity=l.ordered AND d.revision=q.revision
            AND NOT EXISTS (SELECT FROM brickvault.sim_lot_bindings b WHERE b.inventory_id=d.inventory_id)
            AND NOT EXISTS (SELECT FROM brickvault.fulfillment_events e WHERE e.order_id=q.order_id)
            AND EXISTS (SELECT FROM jsonb_array_elements(r.evidence->'lines') line
                        WHERE line->>'inventoryId'=s.listing AND line->>'itemType'='PART'
                          AND line->>'itemNumber'=s.item_number AND line->>'colorId'=s.color_id::text
                          AND line->>'condition'=s.condition_code AND line->>'quantity'=l.ordered::text
                          AND line->>'currencyCode'=r.evidence#>>'{cost,currencyCode}'
                          AND (line->>'unitPrice')::numeric=l.unit_price)
            AND c.revision=s.catalog_revision AND c.integration_eligible
            AND NOT EXISTS (SELECT FROM brickvault.location_registry_events e
                            WHERE e.location_id=loc.id AND e.kind='archived')) IS TRUE AS matched
    FROM brickvault.opening_fulfillment_sources f
    JOIN brickvault.opening_stock_scopes s USING (run_id,position_id)
    JOIN lines l ON (l.run_id,l.line_id,l.order_id)=(f.run_id,f.line_id,f.order_id)
    JOIN brickvault.opening_sources lot ON (lot.run_id,lot.source)=(l.run_id,l.lot)
    JOIN (SELECT run_id,source AS order_id,fact FROM brickvault.opening_sources WHERE stream='orders') o
        ON (o.run_id,o.order_id)=(f.run_id,f.order_id)
    JOIN brickvault.locations loc ON loc.id=s.location_id
    JOIN brickvault.catalog c ON c.id=s.catalog_id
    LEFT JOIN brickvault.fulfillment_work_queue q ON q.order_id::text=o.fact->>'remote'
    LEFT JOIN brickvault.sim_order_revisions r ON (r.order_id,r.revision)=(q.order_id,q.revision)
    LEFT JOIN brickvault.current_customer_demands d ON d.order_id=q.order_id AND d.inventory_id::text=s.listing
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
    WHERE f.coverage='declared' AND f.picked=0 AND f.claim_slots IS NOT NULL
)
SELECT s.*,coalesce(bool_and(matched AND ordered=line_covered AND covered=total_count)
    OVER (PARTITION BY run_id,order_id),false) AS ready
FROM sources s;
REVOKE ALL ON brickvault.opening_pick_sources FROM PUBLIC;

CREATE FUNCTION brickvault.guard_opening_pick() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
DECLARE
    src brickvault.opening_pick_sources%ROWTYPE;
    origin brickvault.opening_stock_scopes%ROWTYPE;
    available_slots int4multirange;
    previous integer;
BEGIN
    IF TG_OP<>'INSERT' THEN
        RAISE check_violation USING CONSTRAINT='immutable_opening_pick';
    END IF;
    -- The collector, binding journal and normal picking commands take these
    -- locks in this order. Re-read the version after waiting for other writers.
    PERFORM pg_advisory_xact_lock(471139,65);
    PERFORM pg_advisory_xact_lock(471139,66);
    SELECT coalesce(max(version),0) INTO previous FROM brickvault.opening_pick_events
    WHERE run_id=NEW.run_id AND order_id=NEW.order_id;
    IF NEW.version IS DISTINCT FROM previous+1 THEN
        RAISE check_violation USING CONSTRAINT='opening_pick_stale';
    END IF;
    SELECT * INTO origin FROM brickvault.opening_stock_scopes
    WHERE run_id=NEW.run_id AND position_id=NEW.position_id;
    IF NOT FOUND OR origin.condition_code IS DISTINCT FROM NEW.observed_condition
       OR origin.item_number IS DISTINCT FROM NEW.observed_item OR origin.color_id IS DISTINCT FROM NEW.observed_color THEN
        RAISE check_violation USING CONSTRAINT='opening_pick_identity';
    END IF;
    NEW.bin_code:=brickvault.confirm_location_label(origin.location_id,NEW.bin_code,true,'opening_pick_bin');
    PERFORM brickvault.lock_location_capacity_fences(ARRAY[origin.location_id]);
    PERFORM 1 FROM brickvault.bin_lock_policy_fence WHERE singleton FOR SHARE;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='opening_pick_bin'; END IF;
    PERFORM 1 FROM brickvault.catalog WHERE id=origin.catalog_id
        AND revision=origin.catalog_revision AND integration_eligible FOR SHARE;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='opening_pick_identity'; END IF;
    SELECT * INTO src FROM brickvault.opening_pick_sources
    WHERE (run_id,order_id,claim_id,position_id)=(NEW.run_id,NEW.order_id,NEW.claim_id,NEW.position_id);
    IF NOT FOUND OR src.remote_order IS NULL OR src.order_revision IS DISTINCT FROM NEW.order_revision THEN
        RAISE check_violation USING CONSTRAINT='opening_pick_stale';
    END IF;
    NEW.remote_order:=src.remote_order;
    IF NEW.action='pick' THEN
        IF NOT src.ready OR NEW.pick_id IS NOT NULL THEN
            RAISE check_violation USING CONSTRAINT='opening_pick_review';
        END IF;
        IF brickvault.pick_tote_conflict(NEW.remote_order,NEW.tote_code,true) THEN
            RAISE check_violation USING CONSTRAINT='opening_pick_tote';
        END IF;
        available_slots:=src.available;
    ELSE
        -- Even if an order is now cancelled, inspection may put its pieces
        -- back into the original bin. Their reservation remains protected.
        SELECT b.slots INTO available_slots FROM brickvault.opening_pick_balances b
        WHERE (b.run_id,b.order_id,b.claim_id,b.position_id,b.pick_id,b.tote_code)=
              (NEW.run_id,NEW.order_id,NEW.claim_id,NEW.position_id,NEW.pick_id,NEW.tote_code);
        IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='opening_pick_tote'; END IF;
        IF NOT brickvault.bin_allows_part(origin.location_id,origin.catalog_id,origin.catalog_revision) THEN
            RAISE check_violation USING CONSTRAINT='opening_pick_bin';
        END IF;
        PERFORM brickvault.check_location_capacity(origin.location_id,NEW.quantity,0);
    END IF;
    SELECT basis_slots,item_cost_minor INTO STRICT NEW.basis_slots,NEW.cost_minor
    FROM brickvault.fulfillment_basis_slice(NEW.run_id,NEW.position_id,NEW.claim_id,available_slots,NEW.quantity);
    NEW.recorded_at:=clock_timestamp();
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION brickvault.guard_opening_pick() FROM PUBLIC;
CREATE TRIGGER guard_opening_pick BEFORE INSERT OR UPDATE OR DELETE ON brickvault.opening_pick_events
    FOR EACH ROW EXECUTE FUNCTION brickvault.guard_opening_pick();
CREATE TRIGGER guard_opening_pick_truncate BEFORE TRUNCATE ON brickvault.opening_pick_events
    FOR EACH STATEMENT EXECUTE FUNCTION brickvault.guard_opening_pick();

CREATE FUNCTION brickvault.require_opening_pick_receipt() RETURNS trigger LANGUAGE plpgsql
SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM brickvault.opening_pick_events e JOIN brickvault.commands c USING (command_id)
        WHERE e.command_id=NEW.command_id AND c.kind='fulfillment-opening-pick' AND c.entity_id=e.id AND c.revision=e.version
    ) THEN RAISE check_violation USING CONSTRAINT='opening_pick_receipt'; END IF;
    RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION brickvault.require_opening_pick_receipt() FROM PUBLIC;
CREATE CONSTRAINT TRIGGER require_opening_pick_receipt AFTER INSERT ON brickvault.opening_pick_events
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION brickvault.require_opening_pick_receipt();
CREATE CONSTRAINT TRIGGER require_opening_pick_event AFTER INSERT ON brickvault.commands
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.kind='fulfillment-opening-pick')
    EXECUTE FUNCTION brickvault.require_opening_pick_receipt();

-- The API cannot write the table, choose a cost or supply its own slot range.
CREATE FUNCTION brickvault.post_opening_pick(
    event_key uuid,command_key uuid,opening uuid,customer_order uuid,claim uuid,position_key uuid,
    witnessed_order integer,prior_version integer,operation text,bin text,tote text,condition_code text,
    units integer,original_pick uuid,confirmed_item text,confirmed_color integer)
RETURNS void LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog AS $$
    INSERT INTO brickvault.opening_pick_events(id,command_id,run_id,order_id,claim_id,position_id,
        order_revision,version,action,bin_code,tote_code,observed_condition,quantity,pick_id,observed_item,observed_color)
    VALUES (event_key,command_key,opening,customer_order,claim,position_key,
        witnessed_order,prior_version+1,operation,bin,tote,condition_code,units,original_pick,confirmed_item,confirmed_color)
$$;
REVOKE ALL ON FUNCTION brickvault.post_opening_pick(uuid,uuid,uuid,uuid,uuid,uuid,integer,integer,text,text,text,text,integer,uuid,text,integer)
    FROM PUBLIC;

CREATE VIEW brickvault.opening_pick_history AS
SELECT e.run_id,e.order_id,e.id,e.command_id,e.claim_id,e.position_id,e.pick_id,e.version,e.order_revision,
       e.action,e.bin_code,e.tote_code,e.observed_condition,e.quantity,coalesce(b.quantity,0) AS remaining_in_tote,
       e.cost_minor,e.recorded_at,e.remote_order
FROM brickvault.opening_pick_events e LEFT JOIN brickvault.opening_pick_balances b ON b.pick_id=e.id;
REVOKE ALL ON brickvault.opening_pick_history FROM PUBLIC;
