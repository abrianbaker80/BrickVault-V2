-- A linked finished output is a single indivisible source. The original
-- demand event remains the immutable record of both obligation and coverage.
ALTER TABLE brickvault.sim_customer_demand_events
    ADD COLUMN finished_binding_id uuid REFERENCES brickvault.finished_ownership_events(command_id),
    ADD COLUMN finished_reserved boolean NOT NULL DEFAULT false,
    DROP CONSTRAINT sim_customer_demand_events_check1,
    ADD CONSTRAINT demand_source_kind CHECK (
        (finished_binding_id IS NULL OR (binding_id IS NULL AND command_id IS NULL AND state<>'cancelled'))
        AND (NOT finished_reserved OR (finished_binding_id IS NOT NULL AND protected_quantity>=1))
        AND CASE state WHEN 'active' THEN num_nonnulls(binding_id,finished_binding_id)=1
            AND required_quantity>0 AND reason IS NULL AND protected_quantity=required_quantity
            WHEN 'cancelled' THEN required_quantity=0 AND protected_quantity=0 AND reason IS NULL
            ELSE reason IS NOT NULL END);
CREATE OR REPLACE VIEW brickvault.current_customer_demands AS
SELECT DISTINCT ON (order_id,inventory_id) * FROM brickvault.sim_customer_demand_events
ORDER BY order_id,inventory_id,sequence_no DESC;

CREATE VIEW brickvault.current_finished_buyers AS
SELECT b.position_id,b.offer_id,d.order_id,d.inventory_id,d.revision,d.finished_binding_id,d.state
FROM brickvault.current_customer_demands d
JOIN brickvault.finished_ownership_events b ON b.command_id=d.finished_binding_id
WHERE d.finished_reserved;

-- Only expose the active ownership interval, its frozen lot and current
-- suitability to the collector. No project notes, costs or customer details.
CREATE VIEW brickvault.finished_order_sources AS
SELECT b.command_id AS binding_id,b.position_id,b.offer_id,b.recorded_at,b.inventory_id,
       l.scope,l.item_number,l.item_type,l.condition,l.completeness,l.color_id,l.quantity,
       l.description,l.stock_room_id,l.unit_price,
       NOT o.review_required AND (o.disposition_state IS NULL OR o.disposition_state='available') AS usable
FROM brickvault.current_finished_ownership b
JOIN brickvault.current_project_outputs o ON o.command_id=b.position_id
JOIN brickvault.sim_inventory_lots l ON l.sweep_id=b.sweep_id AND l.inventory_id=b.inventory_id
WHERE b.action='bind';

CREATE FUNCTION brickvault.lock_finished_order_sources(lots bigint[]) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    PERFORM 1 FROM brickvault.project_outputs p JOIN brickvault.current_finished_ownership b ON b.position_id=p.command_id
        WHERE b.action='bind' AND b.inventory_id=ANY(lots) ORDER BY p.command_id FOR UPDATE OF p;
END $$;

CREATE FUNCTION brickvault.guard_finished_buyer() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    earlier brickvault.current_customer_demands%ROWTYPE;
    source brickvault.finished_order_sources%ROWTYPE;
BEGIN
    SELECT * INTO earlier FROM brickvault.current_customer_demands
        WHERE order_id=NEW.order_id AND inventory_id=NEW.inventory_id;
    IF NEW.finished_binding_id IS NULL AND earlier.finished_binding_id IS NULL THEN RETURN NEW; END IF;
    IF current_setting('transaction_isolation') NOT IN ('read committed','read uncommitted') THEN
        RAISE check_violation USING CONSTRAINT='finished_buyer_invalid';
    END IF;
    PERFORM pg_advisory_xact_lock(471139,65);
    PERFORM pg_advisory_xact_lock(471139,66);
    SELECT * INTO earlier FROM brickvault.current_customer_demands
        WHERE order_id=NEW.order_id AND inventory_id=NEW.inventory_id;
    IF NEW.sequence_no<=earlier.sequence_no OR NEW.revision<earlier.revision
       OR (earlier.finished_reserved AND NEW.state<>'cancelled' AND
           (NOT NEW.finished_reserved OR NEW.finished_binding_id IS DISTINCT FROM earlier.finished_binding_id)) THEN
        RAISE check_violation USING CONSTRAINT='finished_buyer_invalid';
    END IF;
    IF NEW.finished_binding_id IS NULL THEN
        IF NEW.state<>'cancelled' THEN RAISE check_violation USING CONSTRAINT='finished_buyer_invalid'; END IF;
        RETURN NEW;
    END IF;
    PERFORM brickvault.lock_finished_order_sources(ARRAY[NEW.inventory_id]);
    SELECT * INTO source FROM brickvault.finished_order_sources WHERE binding_id=NEW.finished_binding_id;
    IF NOT FOUND OR source.inventory_id<>NEW.inventory_id OR
       (NEW.state='review' AND earlier.finished_binding_id IS DISTINCT FROM NEW.finished_binding_id) OR
       (NEW.state='active' AND NOT source.usable) OR
       (NEW.finished_reserved AND NEW.state='review' AND earlier.finished_reserved IS DISTINCT FROM true) OR
       (NEW.finished_reserved AND EXISTS (SELECT FROM brickvault.current_finished_buyers
           WHERE position_id=source.position_id AND (order_id,inventory_id)<>(NEW.order_id,NEW.inventory_id))) THEN
        RAISE check_violation USING CONSTRAINT='finished_buyer_invalid';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER guard_finished_buyer BEFORE INSERT ON brickvault.sim_customer_demand_events
    FOR EACH ROW EXECUTE FUNCTION brickvault.guard_finished_buyer();

CREATE FUNCTION brickvault.guard_finished_buyer_transfer() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    PERFORM 1 FROM brickvault.project_outputs WHERE command_id=NEW.position_id FOR UPDATE;
    IF current_setting('transaction_isolation') NOT IN ('read committed','read uncommitted')
       OR EXISTS (SELECT FROM brickvault.current_finished_buyers WHERE position_id=NEW.position_id) THEN
        RAISE check_violation USING CONSTRAINT='finished_buyer_transfer';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER guard_finished_buyer_transfer BEFORE INSERT ON brickvault.project_output_transfers
    FOR EACH ROW EXECUTE FUNCTION brickvault.guard_finished_buyer_transfer();

CREATE OR REPLACE FUNCTION brickvault.observe_fulfillment_restock() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE request uuid:=gen_random_uuid(); previous_qty integer; previous_finished uuid; binding uuid;
BEGIN
    IF TG_TABLE_NAME='sim_customer_demand_events' THEN
        SELECT protected_quantity,finished_binding_id INTO previous_qty,previous_finished FROM brickvault.sim_customer_demand_events
          WHERE order_id=NEW.order_id AND inventory_id=NEW.inventory_id AND sequence_no<NEW.sequence_no
          ORDER BY sequence_no DESC LIMIT 1;
        -- Reducing an in-bin finished claim cannot require a receipt restock.
        -- The latest cancellation no longer carries a binding, so inspect both events.
        IF NEW.finished_binding_id IS NOT NULL OR previous_finished IS NOT NULL THEN RETURN NEW; END IF;
        IF NEW.state NOT IN ('cancelled','active') OR previous_qty IS NULL OR NEW.protected_quantity>=previous_qty THEN RETURN NEW; END IF;
        INSERT INTO brickvault.sim_inventory_reconciliation_requests(id,inventory_id) VALUES(request,NEW.inventory_id);
        INSERT INTO brickvault.fulfillment_restock_reviews(request_id,order_id,revision,inventory_id,binding_id,cause,demand_event_id)
          VALUES(request,NEW.order_id,NEW.revision,NEW.inventory_id,NEW.binding_id,'order-reduction',NEW.id);
    ELSE
        SELECT binding_id INTO binding FROM brickvault.current_customer_demands WHERE order_id=NEW.order_id AND inventory_id=NEW.inventory_id;
        INSERT INTO brickvault.sim_inventory_reconciliation_requests(id,inventory_id) VALUES(request,NEW.inventory_id);
        INSERT INTO brickvault.fulfillment_restock_reviews(request_id,order_id,revision,inventory_id,binding_id,cause,custody_event_id)
          VALUES(request,NEW.order_id,NEW.order_revision,NEW.inventory_id,binding,'physical-return',NEW.id);
    END IF;
    RETURN NEW;
END;
$$;

-- Keep finished custody out of the placement picker. Its coverage counts
-- toward the order, while the separate physical pick still needs attention.
CREATE OR REPLACE VIEW brickvault.fulfillment_line_obligations AS
SELECT d.order_id,d.inventory_id,d.required_quantity,
    CASE WHEN d.finished_reserved THEN 'review' ELSE d.state END AS state,
    CASE WHEN d.finished_reserved THEN coalesce(d.reason,'finished_pick_required') ELSE d.reason END AS reason,
    (coalesce(a.allocated,0)+d.finished_reserved::integer)::integer AS allocated,
    greatest(0,d.protected_quantity-coalesce(a.allocated,0)-d.finished_reserved::integer-coalesce(p.covered_quantity,0))::integer AS shortfall
FROM brickvault.current_customer_demands d
LEFT JOIN LATERAL (SELECT sum(quantity) allocated FROM brickvault.sim_customer_demand_allocations WHERE event_id=d.id) a ON true
LEFT JOIN brickvault.fulfillment_line_progress p ON p.order_id=d.order_id AND p.inventory_id=d.inventory_id;

REVOKE ALL ON FUNCTION brickvault.guard_finished_buyer(),brickvault.guard_finished_buyer_transfer(),
    brickvault.lock_finished_order_sources(bigint[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION brickvault.lock_finished_order_sources(bigint[]) TO bv_worker;
GRANT SELECT ON brickvault.finished_order_sources,brickvault.current_finished_buyers TO bv_api,bv_worker;
GRANT INSERT(finished_binding_id,finished_reserved) ON brickvault.sim_customer_demand_events TO bv_worker;
