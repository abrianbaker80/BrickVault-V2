-- The order revision is commercial evidence. Tote and parcel custody are independent, append-only physical facts.
ALTER TABLE brickvault.commands DROP CONSTRAINT commands_kind_check;
ALTER TABLE brickvault.commands ADD CONSTRAINT commands_kind_check CHECK (kind IN
    ('catalog','location','purchase','delivery','putaway','offer','transfer','count','hold','hold-release',
     'stock-loss','recount','offer-withdrawal','quarantine','quarantine-release','shortage-closure','stock-loss-recovery',
     'part-out','part-out-output','location-label','location-archive','location-capacity','set-inspection',
     'pooled-offer-unapplied','invoice-component','sim-lot-bind','sim-lot-retire','sim-order-lot-resolve',
     'fulfillment-custody','fulfillment-address','fulfillment-document','fulfillment-postage','fulfillment-dispatch','fulfillment-closure','fulfillment-refund'));

CREATE TABLE brickvault.fulfillment_parcels (
    id uuid PRIMARY KEY, order_id bigint NOT NULL, tote_code text NOT NULL CHECK(length(tote_code) BETWEEN 1 AND 64),
    label text NOT NULL CHECK(length(label) BETWEEN 1 AND 64), UNIQUE(order_id,label), UNIQUE(id,order_id)
);
CREATE TABLE brickvault.fulfillment_events (
    id uuid PRIMARY KEY, command_id uuid UNIQUE REFERENCES brickvault.commands DEFERRABLE INITIALLY DEFERRED,
    order_id bigint NOT NULL, order_revision integer NOT NULL, revision integer NOT NULL CHECK(revision>0),
    kind text NOT NULL CHECK(kind IN ('pick','short','substitution','pack','handoff','cancel','recover','return','inspect')),
    parcel_id uuid, tote_code text, inventory_id bigint, position_id uuid REFERENCES brickvault.placement_positions,
    destination_location_id uuid REFERENCES brickvault.locations, bin_code text, item_name text, observed_condition text CHECK (observed_condition IN ('N','U','damaged','unverified')), reason text, evidence text, short_delta integer NOT NULL DEFAULT 0, recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY(order_id,order_revision) REFERENCES brickvault.sim_order_revisions(order_id,revision),
    FOREIGN KEY(parcel_id,order_id) REFERENCES brickvault.fulfillment_parcels(id,order_id),
    UNIQUE(order_id,revision), UNIQUE(id,order_id), CHECK ((kind='cancel')=(command_id IS NULL)),
    CHECK (length(reason)<=500 AND length(evidence)<=500),
    CHECK (short_delta=0 OR (inventory_id IS NOT NULL AND position_id IS NOT NULL AND
        ((kind='short' AND short_delta>0) OR (kind='pick' AND short_delta<0))))
);
CREATE UNIQUE INDEX fulfillment_single_handoff ON brickvault.fulfillment_events(parcel_id) WHERE kind='handoff';
CREATE TABLE brickvault.fulfillment_movements (
    id uuid PRIMARY KEY, order_id bigint NOT NULL, event_id uuid NOT NULL, pick_id uuid NOT NULL,
    inventory_id bigint NOT NULL CHECK(inventory_id>0), position_id uuid NOT NULL REFERENCES brickvault.placement_positions,
    offer_id uuid NOT NULL REFERENCES brickvault.offers, tote_code text NOT NULL CHECK(length(tote_code) BETWEEN 1 AND 64),
    parcel_id uuid, from_state text NOT NULL, to_state text NOT NULL, quantity integer NOT NULL CHECK(quantity BETWEEN 1 AND 1000000),
    returned_position_id uuid UNIQUE REFERENCES brickvault.placement_positions,
    from_offer integer NOT NULL DEFAULT 0 CHECK(from_offer BETWEEN 0 AND quantity),
    basis_slots int4multirange, item_cost_minor integer CHECK(item_cost_minor>=0),
    FOREIGN KEY(event_id,order_id) REFERENCES brickvault.fulfillment_events(id,order_id),
    FOREIGN KEY(pick_id,order_id) REFERENCES brickvault.fulfillment_events(id,order_id),
    FOREIGN KEY(parcel_id,order_id) REFERENCES brickvault.fulfillment_parcels(id,order_id),
    CHECK((from_state,to_state) IN (('bin','picked'),('picked','packed'),('packed','shipped'),
        ('picked','recovery'),('packed','recovery'),('recovery','bin'),('recovery','quarantine'),
        ('picked','bin'),('packed','bin'),('picked','quarantine'),('packed','quarantine'),
        ('shipped','quarantine'),('quarantine','bin'))),
    CHECK(from_offer=0 OR from_state='bin'),
    CHECK((basis_slots IS NOT NULL)=(to_state='shipped' OR from_state='shipped')),
    CHECK(item_cost_minor IS NULL OR basis_slots IS NOT NULL)
);
CREATE INDEX fulfillment_moves_pick ON brickvault.fulfillment_movements(pick_id,parcel_id);
CREATE INDEX fulfillment_moves_position ON brickvault.fulfillment_movements(position_id);
CREATE INDEX fulfillment_moves_parcel ON brickvault.fulfillment_movements(parcel_id);
CREATE INDEX fulfillment_moves_order ON brickvault.fulfillment_movements(order_id,inventory_id);

-- The transfer keeps its original parcel for post-pack recovery, shipment and return. Packing moves out of the loose tote bucket.
CREATE VIEW brickvault.fulfillment_balances AS
SELECT order_id,pick_id,inventory_id,position_id,offer_id,tote_code,parcel_id,state,sum(delta)::integer AS quantity FROM (
    SELECT m.order_id,m.pick_id,m.inventory_id,m.position_id,m.offer_id,m.tote_code,
        CASE WHEN from_state='picked' THEN NULL::uuid ELSE parcel_id END AS parcel_id,from_state AS state,-quantity AS delta
    FROM brickvault.fulfillment_movements m WHERE from_state<>'bin'
    UNION ALL
    SELECT m.order_id,m.pick_id,m.inventory_id,coalesce(m.returned_position_id,m.position_id),m.offer_id,m.tote_code,parcel_id,to_state,quantity
    FROM brickvault.fulfillment_movements m WHERE to_state<>'bin'
) moves GROUP BY order_id,pick_id,inventory_id,position_id,offer_id,tote_code,parcel_id,state HAVING sum(delta)<>0;

-- A movement spends only the named order's actual custody. These checks also apply
-- to revisions reconciled by the worker, and protect the journal on direct role access.
CREATE FUNCTION brickvault.require_fulfillment_source() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE event brickvault.fulfillment_events%ROWTYPE; remaining integer; expected_offer integer;
    source brickvault.placement_positions%ROWTYPE; destination uuid; scanned text;
BEGIN
    PERFORM pg_advisory_xact_lock(471139,65);
    SELECT * INTO STRICT event FROM brickvault.fulfillment_events WHERE id=NEW.event_id AND order_id=NEW.order_id;
    IF (event.kind,NEW.from_state,NEW.to_state) NOT IN (
      ('pick','bin','picked'),('pack','picked','packed'),('handoff','packed','shipped'),('cancel','picked','recovery'),('cancel','packed','recovery'),
      ('recover','picked','bin'),('recover','packed','bin'),('recover','recovery','bin'),
      ('recover','picked','quarantine'),('recover','packed','quarantine'),('recover','recovery','quarantine'),
      ('return','shipped','quarantine'),('inspect','quarantine','bin')) OR
      (event.kind<>'cancel' AND (event.tote_code IS DISTINCT FROM NEW.tote_code OR event.parcel_id IS DISTINCT FROM NEW.parcel_id)) OR
      (event.kind NOT IN ('cancel','handoff') AND (event.inventory_id IS DISTINCT FROM NEW.inventory_id OR event.position_id IS DISTINCT FROM NEW.position_id))
    THEN RAISE check_violation USING CONSTRAINT='fulfillment_movement_source'; END IF;
    IF NEW.parcel_id IS NOT NULL AND NOT EXISTS (SELECT FROM brickvault.fulfillment_parcels
        WHERE id=NEW.parcel_id AND order_id=NEW.order_id AND tote_code=NEW.tote_code) THEN
      RAISE check_violation USING CONSTRAINT='fulfillment_movement_source';
    END IF;
    IF NEW.from_state='bin' THEN
       SELECT quantity,least(from_offer_quantity,NEW.quantity) INTO remaining,expected_offer FROM brickvault.current_buyer_reservations
         WHERE order_id=NEW.order_id AND inventory_id=NEW.inventory_id AND position_id=NEW.position_id AND offer_id=NEW.offer_id;
       IF NEW.pick_id<>NEW.event_id OR NEW.parcel_id IS NOT NULL OR NEW.from_offer IS DISTINCT FROM expected_offer OR
           EXISTS(SELECT FROM brickvault.fulfillment_movements WHERE event_id=NEW.event_id) THEN
          RAISE check_violation USING CONSTRAINT='fulfillment_movement_source';
       END IF;
    ELSE
       SELECT quantity INTO remaining FROM brickvault.fulfillment_balances b WHERE b.pick_id=NEW.pick_id AND b.order_id=NEW.order_id
         AND b.inventory_id=NEW.inventory_id AND b.position_id=NEW.position_id AND b.offer_id=NEW.offer_id AND b.tote_code=NEW.tote_code
         AND b.state=NEW.from_state AND b.parcel_id IS NOT DISTINCT FROM (CASE WHEN NEW.from_state='picked' THEN NULL::uuid ELSE NEW.parcel_id END);
    END IF;
    IF coalesce(remaining,0)<NEW.quantity OR NEW.returned_position_id IS NOT NULL THEN
        RAISE check_violation USING CONSTRAINT='fulfillment_movement_source';
    END IF;
    IF NEW.from_state='bin' OR NEW.to_state IN ('bin','quarantine') THEN
        SELECT * INTO STRICT source FROM brickvault.placement_positions WHERE id=NEW.position_id;
        destination:=coalesce(event.destination_location_id,source.location_id);
        scanned:=brickvault.confirm_location_label(destination,event.bin_code,
            NEW.from_state<>'bin','fulfillment_bin');
        PERFORM brickvault.lock_location_capacity_fences(ARRAY[destination]);
        IF NEW.from_state NOT IN ('bin','quarantine') THEN
            PERFORM brickvault.check_location_capacity(destination,NEW.quantity,0);
            IF destination<>source.location_id THEN
                NEW.returned_position_id:=gen_random_uuid();
                INSERT INTO brickvault.placement_positions
                    (id,origin_placement_id,purchase_id,catalog_id,catalog_revision,location_id,location_code,introduced_quantity)
                VALUES(NEW.returned_position_id,source.origin_placement_id,source.purchase_id,source.catalog_id,
                    source.catalog_revision,destination,scanned,NEW.quantity);
                INSERT INTO brickvault.position_set_contents(position_id,set_contents)
                    SELECT NEW.returned_position_id,set_contents FROM brickvault.position_set_contents WHERE position_id=source.id;
            END IF;
        ELSIF destination<>source.location_id THEN RAISE check_violation USING CONSTRAINT='fulfillment_bin'; END IF;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER check_fulfillment_source BEFORE INSERT ON brickvault.fulfillment_movements FOR EACH ROW EXECUTE FUNCTION brickvault.require_fulfillment_source();
REVOKE ALL ON FUNCTION brickvault.require_fulfillment_source() FROM PUBLIC;

CREATE VIEW brickvault.fulfillment_line_progress AS
WITH balances AS (
    SELECT order_id,inventory_id,sum(quantity) FILTER(WHERE state='picked') AS picked,
        sum(quantity) FILTER(WHERE state='packed') AS packed,sum(quantity) FILTER(WHERE state='recovery') AS recovery,
        sum(quantity) FILTER(WHERE state='quarantine') AS quarantine FROM brickvault.fulfillment_balances GROUP BY order_id,inventory_id
), shipments AS (
    SELECT order_id,inventory_id,sum(quantity) AS shipped FROM brickvault.fulfillment_movements WHERE to_state='shipped' GROUP BY order_id,inventory_id
), shorts AS (
    SELECT e.order_id,e.inventory_id, sum(least(e.qty,coalesce(a.quantity,0))) AS short_qty FROM (
        SELECT order_id,inventory_id,position_id,sum(short_delta) AS qty FROM brickvault.fulfillment_events
        WHERE short_delta<>0 GROUP BY order_id,inventory_id,position_id
    ) e LEFT JOIN brickvault.current_buyer_reservations a USING(order_id,inventory_id,position_id) GROUP BY e.order_id,e.inventory_id
)
SELECT order_id,inventory_id,coalesce(picked,0)::integer AS picked_quantity,coalesce(packed,0)::integer AS packed_quantity,
    coalesce(shipped,0)::integer AS shipped_quantity,coalesce(recovery,0)::integer AS recovery_quantity,
    coalesce(quarantine,0)::integer AS quarantine_quantity,coalesce(short_qty,0)::integer AS short_quantity,
    (coalesce(picked,0)+coalesce(packed,0)+coalesce(shipped,0))::integer AS covered_quantity
FROM balances FULL JOIN shipments USING(order_id,inventory_id) FULL JOIN shorts USING(order_id,inventory_id);

-- A reduction can leave several possible pieces to recover. Preserve their recorded
-- positions until the operator selects and inspects the excess.
CREATE VIEW brickvault.fulfillment_amendment_excess AS
SELECT f.order_id,f.inventory_id,least(f.picked_quantity+f.packed_quantity,f.covered_quantity-d.required_quantity) AS excess_quantity
FROM brickvault.fulfillment_line_progress f JOIN brickvault.current_customer_demands d USING(order_id,inventory_id)
WHERE d.state='active' AND f.covered_quantity>d.required_quantity AND f.picked_quantity+f.packed_quantity>0;
CREATE VIEW brickvault.fulfillment_order_progress AS
SELECT order_id,sum(picked_quantity)::integer AS picked_quantity,sum(packed_quantity)::integer AS packed_quantity,
    sum(shipped_quantity)::integer AS shipped_quantity,(sum(recovery_quantity)+coalesce((SELECT sum(a.excess_quantity) FROM brickvault.fulfillment_amendment_excess a WHERE a.order_id=progress.order_id),0))::integer AS recovery_quantity,
    sum(quarantine_quantity)::integer AS quarantine_quantity,sum(short_quantity)::integer AS short_quantity
FROM brickvault.fulfillment_line_progress progress GROUP BY order_id;

CREATE VIEW brickvault.fulfillment_parcel_contents AS
SELECT parcel_id,inventory_id,position_id,sum(delta)::integer AS quantity FROM (
    SELECT m.parcel_id,m.inventory_id,m.position_id,CASE WHEN m.to_state='packed' THEN m.quantity ELSE -m.quantity END AS delta
    FROM brickvault.fulfillment_movements m WHERE m.to_state='packed' OR (m.from_state='packed' AND m.to_state<>'shipped')
) entries GROUP BY parcel_id,inventory_id,position_id HAVING sum(delta)>0;

CREATE FUNCTION brickvault.fulfillment_variant_details(line jsonb,contents smallint) RETURNS text
LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
    SELECT concat_ws(' · ',CASE line->>'completeness' WHEN 'C' THEN 'Complete' WHEN 'B' THEN 'Incomplete' ELSE line->>'completeness' END,
        CASE WHEN contents IS NOT NULL THEN CASE WHEN (contents&1)=1 THEN 'Box included' ELSE 'No box' END END,
        CASE WHEN contents IS NOT NULL THEN CASE WHEN (contents&2)=2 THEN 'Instructions included' ELSE 'No instructions' END END,
        nullif(line->>'description',''));
$$;
CREATE FUNCTION brickvault.snapshot_fulfillment_name() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    SELECT c.name INTO STRICT NEW.item_name FROM brickvault.placement_positions p JOIN brickvault.catalog c
      ON c.id=p.catalog_id AND c.revision=p.catalog_revision WHERE p.id=NEW.position_id;
    RETURN NEW;
END;
$$;
CREATE TRIGGER snapshot_fulfillment_name BEFORE INSERT ON brickvault.fulfillment_events FOR EACH ROW WHEN (NEW.kind='pick')
 EXECUTE FUNCTION brickvault.snapshot_fulfillment_name();
REVOKE ALL ON FUNCTION brickvault.snapshot_fulfillment_name() FROM PUBLIC;
CREATE VIEW brickvault.fulfillment_packed_lines AS
SELECT m.order_id,m.parcel_id,m.inventory_id,m.position_id,picked.bin_code,picked.item_name,brickvault.fulfillment_variant_details(line,o.set_contents) AS variant_details,line->>'itemNumber' AS item_number,
    (line->>'colorId')::integer AS color_id,line->>'condition' AS condition,
    sum(CASE WHEN m.to_state='packed' THEN m.quantity ELSE -m.quantity END)::integer AS quantity
FROM brickvault.fulfillment_movements m JOIN brickvault.fulfillment_events picked ON picked.id=m.pick_id
JOIN brickvault.offers o ON o.id=m.offer_id
JOIN brickvault.sim_order_revisions r ON r.order_id=picked.order_id AND r.revision=picked.order_revision
JOIN LATERAL jsonb_array_elements(r.evidence->'lines') line ON line->>'inventoryId'=m.inventory_id::text
WHERE m.to_state='packed' OR (m.from_state='packed' AND m.to_state<>'shipped')
GROUP BY m.order_id,m.parcel_id,m.inventory_id,m.position_id,picked.bin_code,picked.item_name,
    line->>'itemNumber',line->>'colorId',line->>'condition',brickvault.fulfillment_variant_details(line,o.set_contents)
HAVING sum(CASE WHEN m.to_state='packed' THEN m.quantity ELSE -m.quantity END)>0;

CREATE VIEW brickvault.fulfillment_parcel_status AS
SELECT p.id AS parcel_id,p.order_id,coalesce(v.version,0)::integer AS pack_version,coalesce(contents.quantity,0)::integer AS packed_quantity,
    h.id AS handoff_event_id
FROM brickvault.fulfillment_parcels p LEFT JOIN brickvault.fulfillment_events h ON h.parcel_id=p.id AND h.kind='handoff'
LEFT JOIN LATERAL (SELECT sum(quantity) AS quantity FROM brickvault.fulfillment_parcel_contents c WHERE c.parcel_id=p.id) contents ON true
LEFT JOIN LATERAL (SELECT max(e.revision) AS version FROM brickvault.fulfillment_movements m JOIN brickvault.fulfillment_events e ON e.id=m.event_id
    WHERE m.parcel_id=p.id AND (m.to_state='packed' OR (m.from_state='packed' AND m.to_state<>'shipped'))) v ON true;

-- Only stock physically in its bin belongs in the placement directory. Goods in exclusive tote or parcel custody are visible in fulfillment_balances.
CREATE VIEW brickvault.fulfillment_bin_deltas AS
SELECT event_id,position_id,sum(CASE WHEN from_state='bin' THEN -quantity WHEN to_state IN ('bin','quarantine')
    AND from_state<>'quarantine' AND returned_position_id IS NULL THEN quantity ELSE 0 END)::integer AS delta
FROM brickvault.fulfillment_movements GROUP BY event_id,position_id;
CREATE TABLE brickvault.fulfillment_bin_revisions(
    event_id uuid NOT NULL REFERENCES brickvault.fulfillment_events, purchase_id uuid NOT NULL REFERENCES brickvault.purchases,
    revision integer NOT NULL, PRIMARY KEY(event_id,purchase_id)
);
CREATE FUNCTION brickvault.stamp_fulfillment_bin() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE buy uuid; current_revision integer;
BEGIN
    SELECT purchase_id INTO STRICT buy FROM brickvault.placement_positions WHERE id=NEW.position_id;
    PERFORM id FROM brickvault.purchases WHERE id=buy FOR UPDATE;
    IF NOT EXISTS(SELECT FROM brickvault.fulfillment_bin_revisions WHERE event_id=NEW.event_id AND purchase_id=buy) THEN
        UPDATE brickvault.purchases SET revision=revision+1 WHERE id=buy RETURNING revision INTO current_revision;
        INSERT INTO brickvault.fulfillment_bin_revisions VALUES(NEW.event_id,buy,current_revision);
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER stamp_fulfillment_bin BEFORE INSERT ON brickvault.fulfillment_movements FOR EACH ROW EXECUTE FUNCTION brickvault.stamp_fulfillment_bin();
REVOKE ALL ON FUNCTION brickvault.stamp_fulfillment_bin() FROM PUBLIC;

CREATE OR REPLACE VIEW brickvault.current_offer_backing AS
SELECT offer_id,placement_id,sum(backing_delta)::integer AS quantity FROM (
    SELECT offer_id,placement_id,backing_delta FROM brickvault.offer_backing_ledger
    UNION ALL SELECT offer_id,position_id,-from_offer_quantity FROM brickvault.current_buyer_reservations WHERE from_offer_quantity>0
    UNION ALL SELECT offer_id,position_id,-from_offer FROM brickvault.fulfillment_movements WHERE from_offer>0
) backing GROUP BY offer_id,placement_id HAVING sum(backing_delta)<>0;

CREATE OR REPLACE VIEW brickvault.current_position_quarantine AS
SELECT position_id,sum(q)::integer AS quantity FROM (
    SELECT position_id,remaining_quantity AS q FROM brickvault.current_stock_quarantines
    UNION ALL SELECT position_id,quantity FROM brickvault.fulfillment_balances WHERE state='quarantine'
) all_quarantine GROUP BY position_id HAVING sum(q)>0;

CREATE VIEW brickvault.fulfillment_pick_plan AS
SELECT a.order_id,a.inventory_id,p.id AS position_id,p.location_id,l.code AS bin_code,line->>'itemNumber' AS item_number,
    (line->>'colorId')::integer AS color_id,line->>'condition' AS condition,a.quantity,p.delivery_id,p.purchase_id,p.catalog_id,p.catalog_revision,c.name AS item_name,brickvault.fulfillment_variant_details(line,o.set_contents) AS variant_details
FROM brickvault.current_buyer_reservations a JOIN brickvault.current_customer_demands d USING(order_id,inventory_id)
JOIN brickvault.current_placement_stock p ON p.id=a.position_id JOIN brickvault.locations l ON l.id=p.location_id
JOIN brickvault.catalog c ON c.id=p.catalog_id AND c.revision=p.catalog_revision
JOIN LATERAL (SELECT revision,status,evidence FROM brickvault.sim_order_revisions r WHERE r.order_id=d.order_id ORDER BY revision DESC LIMIT 1) latest
 ON latest.revision=d.revision AND latest.status IN ('PENDING','UPDATED','PROCESSING','READY','PAID')
JOIN LATERAL jsonb_array_elements(latest.evidence->'lines') line ON line->>'inventoryId'=a.inventory_id::text
JOIN brickvault.offers o ON o.id=a.offer_id AND o.catalog_id=p.catalog_id AND o.catalog_revision=p.catalog_revision
LEFT JOIN brickvault.position_set_contents sc ON sc.position_id=p.id
JOIN LATERAL (SELECT attempt.status FROM brickvault.sim_order_read_requests rq LEFT JOIN brickvault.sim_order_read_attempts attempt
    ON attempt.request_id=rq.id WHERE rq.order_id=d.order_id AND attempt.status IS DISTINCT FROM 'stale' ORDER BY rq.sequence_no DESC LIMIT 1) trust
 ON trust.status IN ('accepted','unchanged')
WHERE d.state='active' AND p.quantity>=a.quantity AND a.quantity>0 AND c.integration_eligible AND sc.set_contents IS NOT DISTINCT FROM o.set_contents
 AND NOT EXISTS(SELECT FROM brickvault.stock_shortage_cases sc WHERE sc.position_id=p.id AND sc.resolved_by_command_id IS NULL);

CREATE VIEW brickvault.fulfillment_shipped_basis AS
SELECT position_id,range_agg(basis_slots) FILTER(WHERE to_state='shipped') -
    coalesce(range_agg(basis_slots) FILTER(WHERE from_state='shipped'),'{}'::int4multirange) AS slots,
    sum(CASE WHEN to_state='shipped' THEN quantity ELSE -quantity END)::integer AS net_quantity,
    sum(CASE WHEN to_state='shipped' THEN item_cost_minor ELSE -item_cost_minor END)::integer AS net_item_cost_minor
FROM brickvault.fulfillment_movements WHERE basis_slots IS NOT NULL GROUP BY position_id,pick_id,parcel_id;
CREATE OR REPLACE FUNCTION brickvault.open_stock_basis_slots(layer uuid)
RETURNS int4multirange LANGUAGE sql STABLE STRICT SET search_path=pg_catalog AS $$
    SELECT int4multirange(int4range(0,d.quantity,'[)'))
        - COALESCE((SELECT range_agg(b.basis_slots) FROM brickvault.active_stock_loss_basis b WHERE b.delivery_id=d.id),'{}'::int4multirange)
        - COALESCE((SELECT range_agg(p.basis_slots) FROM brickvault.stock_part_outs p WHERE p.source_delivery_id=d.id),'{}'::int4multirange)
        - COALESCE((SELECT range_agg(b.slots) FROM brickvault.fulfillment_shipped_basis b JOIN brickvault.current_placement_stock p
                ON p.id=b.position_id WHERE p.delivery_id=d.id),'{}'::int4multirange)
    FROM brickvault.deliveries d WHERE d.id=layer;
$$;

-- Bound cost slots to each shipment. Returning a physical piece releases the exact original slot before another sale can consume it.
CREATE FUNCTION brickvault.fulfillment_cost_slots() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE layer brickvault.deliveries%ROWTYPE; available int4multirange; used int4multirange;
BEGIN
    IF NEW.from_state<>'shipped' AND NEW.to_state<>'shipped' THEN RETURN NEW; END IF;
    SELECT d.* INTO STRICT layer FROM brickvault.current_placement_stock p JOIN brickvault.deliveries d ON d.id=p.delivery_id WHERE p.id=NEW.position_id;
    IF NEW.to_state='shipped' THEN available:=brickvault.open_stock_basis_slots(layer.id);
    ELSE
        SELECT range_agg(basis_slots) FILTER(WHERE to_state='shipped'),
            range_agg(basis_slots) FILTER(WHERE from_state='shipped') INTO available,used
        FROM brickvault.fulfillment_movements WHERE pick_id=NEW.pick_id AND parcel_id=NEW.parcel_id;
        available:=available-coalesce(used,'{}'::int4multirange);
    END IF;
    NEW.basis_slots:=brickvault.slice_basis_slots(available,0,NEW.quantity);
    IF (SELECT coalesce(sum(upper(r)-lower(r)),0) FROM unnest(NEW.basis_slots) r)<>NEW.quantity THEN
        RAISE check_violation USING CONSTRAINT='fulfillment_cost_quantity';
    END IF;
    NEW.item_cost_minor:=brickvault.basis_slot_amount(NEW.basis_slots,layer.quantity,layer.item_cost_minor);
    RETURN NEW;
END;
$$;
CREATE TRIGGER fulfillment_cost_slots BEFORE INSERT ON brickvault.fulfillment_movements FOR EACH ROW EXECUTE FUNCTION brickvault.fulfillment_cost_slots();
REVOKE ALL ON FUNCTION brickvault.fulfillment_cost_slots() FROM PUBLIC;

CREATE FUNCTION brickvault.reconcile_fulfillment_custody(target_order bigint,target_revision integer) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE next_id uuid:=gen_random_uuid(); lot record; inserted boolean:=false;
BEGIN
    -- A confirmed cancellation, removed line, or changed identity cannot send physically picked units back to free stock.
    FOR lot IN SELECT b.* FROM brickvault.fulfillment_balances b JOIN brickvault.fulfillment_events original ON original.id=b.pick_id
        JOIN brickvault.sim_order_revisions orig ON orig.order_id=b.order_id AND orig.revision=original.order_revision
        JOIN brickvault.sim_order_revisions latest ON latest.order_id=b.order_id AND latest.revision=target_revision
        WHERE b.order_id=target_order AND b.state IN ('picked','packed') AND latest.status IN ('PENDING','UPDATED','PROCESSING','READY','PAID','CANCELLED') AND
         (latest.status='CANCELLED' OR NOT EXISTS(SELECT FROM jsonb_array_elements(latest.evidence->'lines') fresh,
            jsonb_array_elements(orig.evidence->'lines') old WHERE fresh->>'inventoryId'=b.inventory_id::text
              AND old->>'inventoryId'=fresh->>'inventoryId'
              AND (fresh-ARRAY['batch','line','quantity','unitPrice','currencyCode'])=(old-ARRAY['batch','line','quantity','unitPrice','currencyCode'])))
        ORDER BY b.pick_id,b.parcel_id
    LOOP
        IF NOT inserted THEN
            INSERT INTO brickvault.fulfillment_events(id,order_id,order_revision,revision,kind,reason)
                SELECT next_id,target_order,target_revision,coalesce(max(revision),0)+1,'cancel','Accepted order revision requires physical recovery'
                FROM brickvault.fulfillment_events WHERE order_id=target_order;
            inserted:=true;
        END IF;
        INSERT INTO brickvault.fulfillment_movements(id,event_id,order_id,pick_id,inventory_id,position_id,offer_id,tote_code,parcel_id,from_state,to_state,quantity)
          VALUES(gen_random_uuid(),next_id,target_order,lot.pick_id,lot.inventory_id,lot.position_id,lot.offer_id,lot.tote_code,lot.parcel_id,lot.state,'recovery',lot.quantity);
    END LOOP;
END;
$$;
REVOKE ALL ON FUNCTION brickvault.reconcile_fulfillment_custody(bigint,integer) FROM PUBLIC;

CREATE OR REPLACE VIEW brickvault.current_placement_stock AS
SELECT p.*,o.delivery_id,
    (p.introduced_quantity + COALESCE((SELECT sum(delta) FROM brickvault.fulfillment_bin_deltas fd WHERE fd.position_id=p.id),0)
        - COALESCE((SELECT sum(t.quantity) FROM brickvault.placement_transfers t WHERE t.source_position_id=p.id),0)
        - COALESCE((SELECT sum(l.lost_quantity) FROM brickvault.stock_loss_postings l WHERE l.position_id=p.id),0)
        + COALESCE((SELECT sum(r.saleable_quantity+r.quarantine_quantity)
                    FROM brickvault.stock_loss_recoveries r WHERE r.position_id=p.id AND r.result_position_id=p.id),0)
        - COALESCE((SELECT sum(x.quantity) FROM brickvault.stock_part_outs x WHERE x.source_position_id=p.id),0)
        - COALESCE((SELECT sum(s.quantity) FROM brickvault.set_position_inspections s
                    WHERE s.source_position_id=p.id AND s.result_position_id<>s.source_position_id),0))::integer AS quantity
FROM brickvault.placement_positions p JOIN brickvault.placements o ON o.id=p.origin_placement_id;

CREATE OR REPLACE VIEW brickvault.stock_position_physical_deltas AS
SELECT t.source_position_id AS position_id,c.revision,-t.quantity AS delta
FROM brickvault.placement_transfers t JOIN brickvault.commands c ON c.command_id=t.command_id
UNION ALL
SELECT l.position_id,c.revision,-l.lost_quantity
FROM brickvault.stock_loss_postings l JOIN brickvault.commands c ON c.command_id=l.command_id
UNION ALL
SELECT r.position_id,c.revision,r.saleable_quantity+r.quarantine_quantity
FROM brickvault.stock_loss_recoveries r JOIN brickvault.commands c ON c.command_id=r.command_id WHERE r.result_position_id=r.position_id
UNION ALL
SELECT p.source_position_id,c.revision,-p.quantity
FROM brickvault.stock_part_outs p JOIN brickvault.commands c ON c.command_id=p.command_id
UNION ALL
SELECT s.source_position_id,c.revision,-s.quantity FROM brickvault.set_position_inspections s
JOIN brickvault.commands c ON c.command_id=s.command_id WHERE s.result_position_id<>s.source_position_id
UNION ALL SELECT fd.position_id,rev.revision,fd.delta FROM brickvault.fulfillment_bin_deltas fd
JOIN brickvault.placement_positions p ON p.id=fd.position_id JOIN brickvault.fulfillment_bin_revisions rev
 ON rev.event_id=fd.event_id AND rev.purchase_id=p.purchase_id WHERE fd.delta<>0;

CREATE OR REPLACE VIEW brickvault.customer_priority_positions AS
WITH latest AS (
    SELECT DISTINCT ON (order_id) order_id,revision,status,evidence,observed_at
        FROM brickvault.sim_order_revisions ORDER BY order_id,revision DESC
), waiting AS (
    SELECT b.id binding_id,b.offer_id FROM brickvault.current_customer_demands d
        JOIN brickvault.sim_lot_bindings b ON b.id=d.binding_id
    WHERE d.state<>'cancelled' AND d.protected_quantity-coalesce((SELECT f.covered_quantity FROM brickvault.fulfillment_line_progress f WHERE f.order_id=d.order_id AND f.inventory_id=d.inventory_id),0)>COALESCE((SELECT sum(r.quantity) FROM brickvault.current_buyer_reservations r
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

-- A provider may independently relist a canceled or returned lot. Queue a read in the same
-- transaction, retain the expectation, and compare only independent later observations.
CREATE TABLE brickvault.fulfillment_restock_reviews (
    request_id uuid PRIMARY KEY REFERENCES brickvault.sim_inventory_reconciliation_requests,
    order_id bigint NOT NULL, revision integer NOT NULL, inventory_id bigint NOT NULL,
    binding_id uuid, cause text NOT NULL CHECK(cause IN ('order-reduction','physical-return')),
    demand_event_id uuid UNIQUE REFERENCES brickvault.sim_customer_demand_events,
    custody_event_id uuid UNIQUE REFERENCES brickvault.fulfillment_events,
    FOREIGN KEY(order_id,revision) REFERENCES brickvault.sim_order_revisions,
    FOREIGN KEY(binding_id,inventory_id) REFERENCES brickvault.sim_lot_bindings(id,inventory_id),
    CHECK((cause='physical-return')=(custody_event_id IS NOT NULL)),
    CHECK((cause='order-reduction')=(demand_event_id IS NOT NULL))
);
CREATE INDEX fulfillment_restock_order ON brickvault.fulfillment_restock_reviews(order_id,revision);
CREATE INDEX sim_reconciliation_recent_target ON brickvault.sim_inventory_reconciliation_requests(inventory_id,sequence_no DESC);
CREATE FUNCTION brickvault.observe_fulfillment_restock() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE request uuid:=gen_random_uuid(); previous_qty integer; binding uuid;
BEGIN
    IF TG_TABLE_NAME='sim_customer_demand_events' THEN
        SELECT protected_quantity INTO previous_qty FROM brickvault.sim_customer_demand_events
          WHERE order_id=NEW.order_id AND inventory_id=NEW.inventory_id AND sequence_no<NEW.sequence_no
          ORDER BY sequence_no DESC LIMIT 1;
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
REVOKE ALL ON FUNCTION brickvault.observe_fulfillment_restock() FROM PUBLIC;
CREATE TRIGGER review_reduced_order_stock AFTER INSERT ON brickvault.sim_customer_demand_events FOR EACH ROW
  EXECUTE FUNCTION brickvault.observe_fulfillment_restock();
CREATE TRIGGER review_returned_order_stock AFTER INSERT ON brickvault.fulfillment_events FOR EACH ROW WHEN (NEW.kind='return')
  EXECUTE FUNCTION brickvault.observe_fulfillment_restock();

CREATE VIEW brickvault.fulfillment_restock_status AS
SELECT review.order_id,review.revision,review.inventory_id,review.cause,original.id AS request_id,latest.id AS observation_id,
    CASE WHEN latest.status IS NULL THEN 'awaiting-read' WHEN latest.status<>'complete' THEN 'read-unverified'
        WHEN latest.target_status='missing' THEN 'missing'
        WHEN active.id IS NULL OR latest.lot->>'bindingId' IS DISTINCT FROM active.id::text
          OR (latest.lot->>'itemNumber',latest.lot->>'itemType',latest.lot->>'condition',latest.lot->>'completeness',
             (latest.lot->>'colorId')::integer,latest.lot->>'description') IS DISTINCT FROM
             (original_lot.item_number::text,original_lot.item_type::text,original_lot.condition,original_lot.completeness::text,
              original_lot.color_id,original_lot.description::text)
          OR (binding.set_contents IS NOT NULL AND ((latest.lot#>>'{setContents,includesBox}')::boolean IS DISTINCT FROM ((binding.set_contents&1)=1)
             OR (latest.lot#>>'{setContents,includesInstructions}')::boolean IS DISTINCT FROM ((binding.set_contents&2)=2)))
          THEN 'identity-review'
        WHEN latest.lot->>'scope'='Y' AND (latest.lot->>'quantity')::integer>local.backed THEN 'excess'
        ELSE 'observed' END AS state, latest.finished_at,latest.lot->>'scope' AS remote_scope,
    (latest.lot->>'quantity')::integer AS observed_quantity,local.backed AS backed_quantity
FROM brickvault.fulfillment_restock_reviews review
JOIN brickvault.sim_inventory_reconciliation_requests original ON original.id=review.request_id
LEFT JOIN brickvault.current_sim_lot_bindings active ON active.id=review.binding_id AND active.inventory_id=review.inventory_id
LEFT JOIN brickvault.sim_lot_bindings binding ON binding.id=active.id
LEFT JOIN brickvault.sim_inventory_lots original_lot ON original_lot.sweep_id=binding.sweep_id AND original_lot.inventory_id=binding.inventory_id
LEFT JOIN LATERAL (SELECT coalesce(sum(quantity),0)::integer backed FROM brickvault.current_offer_backing b
    WHERE b.offer_id=active.offer_id) local ON true
LEFT JOIN LATERAL (
    SELECT r.id,o.status,o.target_status,o.finished_at,o.lots->0 AS lot FROM brickvault.sim_inventory_reconciliation_requests r
    LEFT JOIN brickvault.sim_inventory_reconciliation_outcomes o ON o.request_id=r.id
    WHERE r.inventory_id=review.inventory_id AND r.sequence_no>=original.sequence_no ORDER BY r.sequence_no DESC LIMIT 1
) latest ON true;

CREATE VIEW brickvault.fulfillment_delivery_totals AS
WITH custody AS (
 SELECT p.delivery_id,coalesce(sum(b.quantity) FILTER(WHERE b.state IN ('picked','packed','recovery')),0)::integer AS outside_bin,
    coalesce(sum(b.quantity) FILTER(WHERE b.state IN ('picked','packed')),0)::integer AS buyer_custody,
    coalesce(sum(b.quantity) FILTER(WHERE b.state='recovery'),0)::integer AS recovery
 FROM brickvault.fulfillment_balances b JOIN brickvault.current_placement_stock p ON p.id=b.position_id GROUP BY p.delivery_id
), shipped AS (
 SELECT p.delivery_id,sum(b.net_quantity)::integer AS dispatched,sum(b.net_item_cost_minor)::integer AS cogs
 FROM brickvault.fulfillment_shipped_basis b JOIN brickvault.current_placement_stock p ON p.id=b.position_id GROUP BY p.delivery_id
)
SELECT delivery_id,coalesce(outside_bin,0) AS outside_bin,coalesce(buyer_custody,0) AS buyer_custody,
    coalesce(recovery,0) AS recovery,coalesce(dispatched,0) AS dispatched,cogs
FROM custody FULL JOIN shipped USING(delivery_id);

CREATE FUNCTION brickvault.account_shipped_loss_basis() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
 NEW.remaining_delivery_item_cost_minor:=NEW.remaining_delivery_item_cost_minor-coalesce((SELECT cogs FROM brickvault.fulfillment_delivery_totals
    WHERE delivery_id=NEW.delivery_id),0);
 RETURN NEW;
END;
$$;
CREATE TRIGGER zz_fulfillment_loss_basis BEFORE INSERT ON brickvault.stock_loss_postings FOR EACH ROW EXECUTE FUNCTION brickvault.account_shipped_loss_basis();
REVOKE ALL ON FUNCTION brickvault.account_shipped_loss_basis() FROM PUBLIC;
