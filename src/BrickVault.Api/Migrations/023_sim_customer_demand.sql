CREATE TABLE brickvault.sim_customer_demand_frontiers (
    order_id bigint NOT NULL,
    revision integer NOT NULL,
    PRIMARY KEY (order_id,revision),
    FOREIGN KEY (order_id,revision) REFERENCES brickvault.sim_order_revisions(order_id,revision)
);

CREATE TABLE brickvault.sim_customer_demand_events (
    id uuid PRIMARY KEY,
    sequence_no bigint NOT NULL UNIQUE CHECK (sequence_no>0),
    order_id bigint NOT NULL,
    revision integer NOT NULL,
    inventory_id bigint NOT NULL CHECK (inventory_id>0),
    binding_id uuid,
    state text NOT NULL CHECK (state IN ('active','review','cancelled')),
    reason text,
    required_quantity integer NOT NULL CHECK (required_quantity>=0),
    protected_quantity integer NOT NULL CHECK (protected_quantity>=0),
    command_id uuid UNIQUE REFERENCES brickvault.commands(command_id) DEFERRABLE INITIALLY DEFERRED,
    hold_release_id uuid UNIQUE REFERENCES brickvault.stock_build_hold_releases(id),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY (order_id,revision) REFERENCES brickvault.sim_order_revisions(order_id,revision),
    FOREIGN KEY (binding_id,inventory_id) REFERENCES brickvault.sim_lot_bindings(id,inventory_id),
    CHECK ((command_id IS NULL)=(hold_release_id IS NULL)),
    CHECK (CASE state WHEN 'active' THEN binding_id IS NOT NULL AND required_quantity>0 AND reason IS NULL AND protected_quantity=required_quantity
        WHEN 'cancelled' THEN required_quantity=0 AND protected_quantity=0 AND reason IS NULL ELSE reason IS NOT NULL END)
);
CREATE INDEX sim_customer_demand_history ON brickvault.sim_customer_demand_events (order_id,inventory_id,sequence_no DESC);

CREATE TABLE brickvault.sim_customer_demand_allocations (
    event_id uuid NOT NULL REFERENCES brickvault.sim_customer_demand_events(id),
    position_id uuid NOT NULL REFERENCES brickvault.placement_positions(id),
    quantity integer NOT NULL CHECK (quantity>0),
    from_offer_quantity integer NOT NULL CHECK (from_offer_quantity BETWEEN 0 AND quantity),
    PRIMARY KEY (event_id,position_id)
);

CREATE VIEW brickvault.current_customer_demands AS
SELECT DISTINCT ON (order_id,inventory_id) * FROM brickvault.sim_customer_demand_events
ORDER BY order_id,inventory_id,sequence_no DESC;

CREATE VIEW brickvault.current_buyer_reservations AS
SELECT d.order_id,d.inventory_id,b.offer_id,a.position_id,a.quantity,a.from_offer_quantity
FROM brickvault.current_customer_demands d JOIN brickvault.sim_customer_demand_allocations a ON a.event_id=d.id
JOIN brickvault.sim_lot_bindings b ON b.id=d.binding_id;

-- Consuming a seller offer share moves it into buyer reservation coverage. Physical stock and its cost are unaffected.
CREATE OR REPLACE VIEW brickvault.current_offer_backing AS
SELECT offer_id,placement_id,sum(backing_delta)::integer AS quantity FROM (
    SELECT offer_id,placement_id,backing_delta FROM brickvault.offer_backing_ledger
    UNION ALL
    SELECT offer_id,position_id,-from_offer_quantity FROM brickvault.current_buyer_reservations WHERE from_offer_quantity>0
) backing GROUP BY offer_id,placement_id HAVING sum(backing_delta)<>0;

CREATE VIEW brickvault.current_buyer_reservation_totals AS
SELECT position_id,sum(quantity)::integer AS quantity FROM brickvault.current_buyer_reservations GROUP BY position_id;

CREATE FUNCTION brickvault.require_customer_demand_evidence() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE selected_offer uuid;
BEGIN
    SELECT offer_id INTO selected_offer FROM brickvault.sim_lot_bindings WHERE id=NEW.binding_id;
    IF COALESCE((SELECT sum(quantity) FROM brickvault.sim_customer_demand_allocations WHERE event_id=NEW.id),0)>NEW.protected_quantity THEN
        RAISE check_violation USING CONSTRAINT='customer_demand_allocation_invalid';
    END IF;
    IF EXISTS (
        SELECT 1 FROM brickvault.sim_customer_demand_allocations a JOIN brickvault.placement_positions p ON p.id=a.position_id
        LEFT JOIN brickvault.offers o ON o.id=selected_offer
        WHERE a.event_id=NEW.id AND (o.id IS NULL OR p.catalog_id<>o.catalog_id OR p.catalog_revision<>o.catalog_revision
            OR (p.purchase_id<>o.purchase_id AND NOT EXISTS (SELECT 1 FROM brickvault.offer_backing b
                WHERE b.offer_id=selected_offer AND b.purchase_id=p.purchase_id))
            OR EXISTS (SELECT 1 FROM brickvault.current_offer_backing b
                WHERE b.offer_id=selected_offer AND b.placement_id=p.id AND b.quantity<0))
    ) THEN RAISE check_violation USING CONSTRAINT='customer_demand_allocation_invalid'; END IF;
    RETURN NULL;
END;
$$;
CREATE CONSTRAINT TRIGGER require_customer_demand_evidence AFTER INSERT ON brickvault.sim_customer_demand_events
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION brickvault.require_customer_demand_evidence();
REVOKE ALL ON FUNCTION brickvault.require_customer_demand_evidence() FROM PUBLIC;

-- Keep all valid source positions for an unresolved buyer shortfall, including snapshots with zero offer backing remaining.
CREATE VIEW brickvault.customer_priority_positions AS
WITH latest AS (
    SELECT DISTINCT ON (order_id) order_id,revision,status,evidence,observed_at
        FROM brickvault.sim_order_revisions ORDER BY order_id,revision DESC
), waiting AS (
    SELECT b.id binding_id,b.offer_id FROM brickvault.current_customer_demands d
        JOIN brickvault.sim_lot_bindings b ON b.id=d.binding_id
    WHERE d.state<>'cancelled' AND d.protected_quantity>COALESCE((SELECT sum(r.quantity) FROM brickvault.current_buyer_reservations r
        WHERE r.order_id=d.order_id AND r.inventory_id=d.inventory_id),0)
    UNION
    SELECT b.id,b.offer_id FROM latest l JOIN LATERAL (
        SELECT a.status FROM brickvault.sim_order_read_requests r LEFT JOIN brickvault.sim_order_read_attempts a ON a.request_id=r.id
        WHERE r.order_id=l.order_id AND a.status IS DISTINCT FROM 'stale' ORDER BY r.sequence_no DESC LIMIT 1
    ) trust ON trust.status IN ('accepted','unchanged')
        CROSS JOIN LATERAL jsonb_array_elements(l.evidence->'lines') AS items(line)
        JOIN brickvault.sim_lot_bindings b ON b.inventory_id=(line->>'inventoryId')::bigint
        JOIN brickvault.sim_inventory_lots lot ON lot.sweep_id=b.sweep_id AND lot.inventory_id=b.inventory_id
        JOIN brickvault.offers o ON o.id=b.offer_id JOIN brickvault.catalog c ON c.id=o.catalog_id
        LEFT JOIN brickvault.sim_lot_binding_retirements retirement ON retirement.binding_id=b.id
    WHERE l.status IN ('PENDING','UPDATED','PROCESSING','READY','PAID')
        AND c.integration_eligible AND c.revision=o.catalog_revision
        AND lot.item_number=line->>'itemNumber' AND lot.item_type=line->>'itemType' AND lot.condition=line->>'condition'
        AND lot.color_id=(line->>'colorId')::integer AND lot.completeness IS NOT DISTINCT FROM (line->>'completeness')
        AND lot.description IS NOT DISTINCT FROM (line->>'description')
        AND b.effective_at<=(l.evidence->>'dateOrdered')::timestamptz
        AND (retirement.retired_at IS NULL OR (l.evidence->>'dateOrdered')::timestamptz<retirement.retired_at)
        AND NOT EXISTS (SELECT 1 FROM brickvault.sim_order_revisions prev WHERE prev.order_id=l.order_id AND prev.revision<l.revision AND (
            prev.status NOT IN ('PENDING','UPDATED','PROCESSING','READY','PAID','CANCELLED') OR
            prev.observed_at<(l.evidence->>'dateOrdered')::timestamptz OR NOT EXISTS (
                SELECT 1 FROM jsonb_array_elements(prev.evidence->'lines') AS prior(item)
                WHERE (item - ARRAY['batch','line','quantity'])=(line - ARRAY['batch','line','quantity'])
                  AND (item->>'quantity')::integer>=(line->>'quantity')::integer)))
        AND (l.evidence->>'dateOrdered')::timestamptz<=l.observed_at AND NOT EXISTS (
        SELECT 1 FROM brickvault.sim_customer_demand_frontiers f WHERE f.order_id=l.order_id AND f.revision=l.revision)
)
SELECT (position->>'positionId')::uuid AS position_id FROM waiting w
    JOIN brickvault.sim_lot_bindings b ON b.id=w.binding_id
    CROSS JOIN LATERAL jsonb_array_elements(b.offer_evidence->'backing') AS positions(position)
UNION
SELECT source.placement_id FROM waiting w JOIN brickvault.current_offer_backing source ON source.offer_id=w.offer_id
UNION
SELECT r.position_id FROM waiting w JOIN brickvault.current_buyer_reservations r ON r.offer_id=w.offer_id;

CREATE FUNCTION brickvault.lock_sim_customer_demand_sources(p_order bigint,p_revision integer) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE sources uuid[];
BEGIN
    SELECT ARRAY(
        SELECT DISTINCT b.offer_id FROM brickvault.sim_lot_bindings b
        WHERE b.inventory_id IN (
            SELECT (line->>'inventoryId')::bigint FROM brickvault.sim_order_revisions r
                CROSS JOIN LATERAL jsonb_array_elements(r.evidence->'lines') AS items(line)
                WHERE r.order_id=p_order AND r.revision=p_revision
            UNION SELECT inventory_id FROM brickvault.current_customer_demands WHERE order_id=p_order)) INTO sources;
    PERFORM p.id FROM brickvault.purchases p WHERE p.id IN (
        SELECT purchase_id FROM brickvault.offer_backing WHERE offer_id=ANY(sources)
        UNION SELECT purchase_id FROM brickvault.offers WHERE id=ANY(sources)) ORDER BY p.id FOR UPDATE;
    PERFORM c.id FROM brickvault.catalog c WHERE c.id IN (
        SELECT catalog_id FROM brickvault.offers WHERE id=ANY(sources)) ORDER BY c.id FOR SHARE;
END;
$$;
REVOKE ALL ON FUNCTION brickvault.lock_sim_customer_demand_sources(bigint,integer) FROM PUBLIC;

CREATE FUNCTION brickvault.guard_customer_priority() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE source_position uuid;
BEGIN
    IF TG_TABLE_NAME='stock_build_holds' THEN
        source_position:=NEW.position_id;
    ELSE
        SELECT position_id INTO source_position FROM brickvault.stock_build_holds WHERE id=NEW.hold_id;
        IF EXISTS (SELECT 1 FROM brickvault.sim_customer_demand_events WHERE hold_release_id=NEW.id) THEN RETURN NULL; END IF;
    END IF;
    IF EXISTS (SELECT 1 FROM brickvault.customer_priority_positions WHERE position_id=source_position) THEN
        RAISE check_violation USING CONSTRAINT='customer_demand_priority';
    END IF;
    RETURN NULL;
END;
$$;
CREATE CONSTRAINT TRIGGER guard_customer_priority AFTER INSERT ON brickvault.stock_build_holds
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION brickvault.guard_customer_priority();
CREATE CONSTRAINT TRIGGER guard_customer_priority AFTER INSERT ON brickvault.stock_build_hold_releases
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION brickvault.guard_customer_priority();
REVOKE ALL ON FUNCTION brickvault.guard_customer_priority() FROM PUBLIC;

-- Existing stock commands keep their historical checks. Independently protect already-reserved buyer units.
CREATE FUNCTION brickvault.guard_buyer_capacity() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE source_position uuid;
BEGIN
    IF TG_TABLE_NAME='offer_backing' THEN source_position:=NEW.placement_id;
    ELSIF TG_TABLE_NAME IN ('placement_transfers','stock_part_outs','set_position_inspections') THEN source_position:=NEW.source_position_id;
    ELSE source_position:=NEW.position_id; END IF;
    IF EXISTS (
        SELECT 1 FROM brickvault.current_buyer_reservation_totals b
        JOIN brickvault.current_placement_stock p ON p.id=b.position_id
        WHERE p.id=source_position AND p.quantity<b.quantity
            + COALESCE((SELECT sum(remaining_quantity) FROM brickvault.current_build_holds WHERE position_id=p.id),0)
            + COALESCE((SELECT sum(quantity) FROM brickvault.current_offer_backing WHERE placement_id=p.id),0)
            + COALESCE((SELECT quantity FROM brickvault.current_position_quarantine WHERE position_id=p.id),0)
    ) THEN RAISE check_violation USING CONSTRAINT='buyer_reserved_stock_unavailable'; END IF;
    RETURN NULL;
END;
$$;
CREATE CONSTRAINT TRIGGER guard_buyer_capacity AFTER INSERT ON brickvault.stock_build_holds
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION brickvault.guard_buyer_capacity();
CREATE CONSTRAINT TRIGGER guard_buyer_capacity AFTER INSERT ON brickvault.offer_backing
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION brickvault.guard_buyer_capacity();
CREATE CONSTRAINT TRIGGER guard_buyer_capacity AFTER INSERT ON brickvault.placement_transfers
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION brickvault.guard_buyer_capacity();
CREATE CONSTRAINT TRIGGER zz_guard_buyer_capacity AFTER INSERT ON brickvault.stock_loss_postings
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION brickvault.guard_buyer_capacity();
CREATE CONSTRAINT TRIGGER guard_buyer_capacity AFTER INSERT ON brickvault.stock_quarantines
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION brickvault.guard_buyer_capacity();
CREATE CONSTRAINT TRIGGER guard_buyer_capacity AFTER INSERT ON brickvault.stock_part_outs
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION brickvault.guard_buyer_capacity();
CREATE CONSTRAINT TRIGGER guard_buyer_capacity AFTER INSERT ON brickvault.set_position_inspections
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION brickvault.guard_buyer_capacity();
CREATE CONSTRAINT TRIGGER guard_buyer_capacity AFTER INSERT ON brickvault.sim_customer_demand_allocations
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION brickvault.guard_buyer_capacity();
REVOKE ALL ON FUNCTION brickvault.guard_buyer_capacity() FROM PUBLIC;
