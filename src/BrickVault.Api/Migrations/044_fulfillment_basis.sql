-- One allocation range per existing customer claim. Build holds occupy a
-- separate prefix. Ordinals within a position identify equal-cost pieces,
-- never the acquisition order of independently purchased stock.
CREATE VIEW brickvault.opening_fulfillment_sources AS
WITH ranked AS (
    SELECT a.run_id,a.order_id,a.line_id,a.claim_id,a.declared_lot,a.placed_lot,
           a.position_id,a.placement,p.location_id,a.quantity,a.picked,p.unit_cost,p.currency,
           p.quantity AS recorded_units,
           p.build_units + sum(a.quantity) OVER (
               PARTITION BY a.run_id,a.position_id ORDER BY a.claim_id
               ROWS UNBOUNDED PRECEDING) AS upper_slot,
           CASE WHEN a.assignment<>'matched' OR p.requires_review IS NOT FALSE OR o.disposition IS DISTINCT FROM 'open'
                     OR p.customer_units<a.quantity OR l.reserved<a.quantity THEN 'review'
                WHEN p.quantity>2147483647 OR a.quantity>1000000 THEN 'outside_limit'
                WHEN p.unit_cost IS NULL THEN 'undeclared'
                ELSE 'declared' END AS coverage
    FROM brickvault.opening_claim_assignments a
    JOIN brickvault.opening_lines l ON (l.run_id,l.line_id)=(a.run_id,a.line_id)
    LEFT JOIN brickvault.opening_orders o ON (o.run_id,o.order_id)=(l.run_id,l.order_id)
    LEFT JOIN brickvault.opening_position_custody p ON (p.run_id,p.position_id)=(a.run_id,a.position_id)
    WHERE a.line_id IS NOT NULL
)
SELECT run_id,order_id,line_id,claim_id,declared_lot,placed_lot,position_id,placement,location_id,
       quantity,picked,coverage,
       CASE WHEN coverage='declared' THEN currency END AS currency,
       CASE WHEN coverage='declared' THEN unit_cost*100 END AS unit_cost_minor,
       CASE WHEN coverage IN ('undeclared','declared') AND upper_slot<=recorded_units THEN
           int4multirange(int4range((upper_slot-quantity)::integer,upper_slot::integer,'[)'))
       END AS claim_slots
FROM ranked;
REVOKE ALL ON brickvault.opening_fulfillment_sources FROM PUBLIC;

-- Resolve all cost and precision evidence inside the database. A receipt
-- uses its original delivery ID. An opening uses run + position + claim.
-- The caller supplies only available slots (outbound) or the remaining
-- slots from a particular parcel and pick (return). No writes here.
CREATE FUNCTION brickvault.fulfillment_basis_slice(
    source_run uuid, source_id uuid, source_claim uuid, available int4multirange, units integer)
RETURNS TABLE(basis_slots int4multirange,item_cost_minor numeric)
LANGUAGE plpgsql STABLE SET search_path=pg_catalog AS $$
DECLARE
    allowed int4multirange;
    layer brickvault.deliveries%ROWTYPE;
    rate numeric;
BEGIN
    IF source_id IS NULL OR (source_run IS NULL)<>(source_claim IS NULL) THEN
        RAISE check_violation USING CONSTRAINT='fulfillment_cost_origin';
    END IF;
    IF source_run IS NULL THEN
        SELECT * INTO layer FROM brickvault.deliveries WHERE id=source_id;
        IF FOUND THEN
            allowed:=int4multirange(int4range(0,layer.quantity,'[)'));
        END IF;
    ELSE
        SELECT s.claim_slots,s.unit_cost_minor INTO allowed,rate
        FROM brickvault.opening_fulfillment_sources s
        WHERE s.run_id=source_run AND s.position_id=source_id AND s.claim_id=source_claim;
    END IF;
    IF allowed IS NULL OR available IS NULL OR NOT (available <@ allowed) THEN
        RAISE check_violation USING CONSTRAINT='fulfillment_cost_origin';
    END IF;
    IF units IS NULL OR units NOT BETWEEN 1 AND 1000000 THEN
        RAISE check_violation USING CONSTRAINT='fulfillment_cost_quantity';
    END IF;
    basis_slots:=brickvault.slice_basis_slots(available,0,units);
    IF (SELECT coalesce(sum(upper(r)-lower(r)),0) FROM unnest(basis_slots) r)<>units THEN
        RAISE check_violation USING CONSTRAINT='fulfillment_cost_quantity';
    END IF;
    IF source_run IS NULL THEN
        item_cost_minor:=brickvault.basis_slot_amount(basis_slots,layer.quantity,
                                                      layer.item_cost_minor,layer.item_cost_extra_digits);
    ELSE
        -- Preserve fractional cents and leave undeclared cost unknown.
        item_cost_minor:=rate*units;
    END IF;
    RETURN NEXT;
END;
$$;
REVOKE ALL ON FUNCTION brickvault.fulfillment_basis_slice(uuid,uuid,uuid,int4multirange,integer) FROM PUBLIC;

-- Only operational receipts reach this trigger. A staged opening never
-- satisfies a placement or offer FK and cannot initiate a shipment.
CREATE OR REPLACE FUNCTION brickvault.fulfillment_cost_slots() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    delivery uuid;
    available int4multirange;
    used int4multirange;
BEGIN
    IF NEW.from_state<>'shipped' AND NEW.to_state<>'shipped' THEN RETURN NEW; END IF;
    SELECT p.delivery_id INTO STRICT delivery FROM brickvault.current_placement_stock p WHERE p.id=NEW.position_id;
    IF NEW.to_state='shipped' THEN
        available:=brickvault.open_stock_basis_slots(delivery);
    ELSE
        SELECT range_agg(m.basis_slots) FILTER(WHERE m.to_state='shipped'),
               range_agg(m.basis_slots) FILTER(WHERE m.from_state='shipped') INTO available,used
        FROM brickvault.fulfillment_movements m
        WHERE m.pick_id=NEW.pick_id AND m.parcel_id=NEW.parcel_id AND m.order_id=NEW.order_id
          AND m.position_id=NEW.position_id AND m.inventory_id=NEW.inventory_id AND m.offer_id=NEW.offer_id;
        available:=available-coalesce(used,'{}'::int4multirange);
    END IF;
    SELECT b.basis_slots,b.item_cost_minor INTO STRICT NEW.basis_slots,NEW.item_cost_minor
    FROM brickvault.fulfillment_basis_slice(NULL,delivery,NULL,available,NEW.quantity) b;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION brickvault.fulfillment_cost_slots() FROM PUBLIC;

-- Read all claims in one pass. Quoting a disputed claim must show the
-- exception without requesting any allocation. No handoff or recognition.
CREATE VIEW brickvault.opening_fulfillment_basis AS
SELECT s.*,s.quantity*s.unit_cost_minor AS item_cost_minor,
       s.picked*s.unit_cost_minor AS picked_cost_minor
FROM brickvault.opening_fulfillment_sources s;
REVOKE ALL ON brickvault.opening_fulfillment_basis FROM PUBLIC;
