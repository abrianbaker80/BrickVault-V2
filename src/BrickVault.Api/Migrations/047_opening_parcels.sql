-- Packaging changes the physical container only. Keep one order version and
-- one command receipt stream across bin, tote and parcel movements.
ALTER TABLE brickvault.commands DROP CONSTRAINT commands_kind_check;
ALTER TABLE brickvault.commands ADD CONSTRAINT commands_kind_check CHECK (kind IN
    ('catalog','location','purchase','delivery','putaway','offer','transfer','count','hold','hold-release',
     'stock-loss','recount','offer-withdrawal','quarantine','quarantine-release','shortage-closure','stock-loss-recovery',
     'part-out','part-out-output','location-label','location-archive','location-capacity','set-inspection',
     'pooled-offer-unapplied','invoice-component','sim-lot-bind','sim-lot-retire','sim-order-lot-resolve',
     'fulfillment-custody','fulfillment-address','fulfillment-document','fulfillment-postage','fulfillment-dispatch',
     'fulfillment-closure','fulfillment-refund','financial-settlement','financial-invoice-allocation','financial-invoice-allocation-closed',
     'intake-unit-weight','catalog-visual-color','catalog-visual-image','bin-lock-policy','bin-lock','figure-repair','figure-input','fulfillment-opening-pick','fulfillment-opening-pack'));

ALTER TABLE brickvault.opening_pick_events
    DROP CONSTRAINT opening_pick_events_action_check,
    ADD COLUMN parcel_id uuid REFERENCES brickvault.opening_pick_events(id),
    ADD COLUMN parcel_label text,
    ADD COLUMN pack_id uuid REFERENCES brickvault.opening_pick_events(id),
    ADD CONSTRAINT opening_container_check CHECK (
        action IN ('pick','inspect-return','pack','unpack')
        AND (action IN ('pack','unpack'))=(parcel_id IS NOT NULL)
        AND (parcel_id IS NULL)=(parcel_label IS NULL)
        AND (action='unpack')=(pack_id IS NOT NULL)
        AND (parcel_label IS NULL OR (length(parcel_label) BETWEEN 1 AND 64
            AND parcel_label=btrim(parcel_label) AND parcel_label !~ '[[:cntrl:]]')));
CREATE UNIQUE INDEX opening_parcel_labels ON brickvault.opening_pick_events(upper(parcel_label))
    WHERE id=parcel_id;
CREATE INDEX opening_unpacks ON brickvault.opening_pick_events(pack_id) WHERE pack_id IS NOT NULL;

-- All pieces outside a bin retain their original pick, tote and reservation.
-- Only an inspected bin return reduces this balance.
CREATE OR REPLACE VIEW brickvault.opening_pick_balances AS
SELECT e.run_id,e.order_id,e.claim_id,e.position_id,e.id AS pick_id,e.tote_code,
       (e.quantity-coalesce(r.units,0))::integer AS quantity,
       e.basis_slots-coalesce(r.slots,'{}'::int4multirange) AS slots,
       e.cost_minor-coalesce(r.cost,0) AS cost_minor
FROM brickvault.opening_pick_events e LEFT JOIN LATERAL (
    SELECT sum(quantity) AS units,range_agg(basis_slots) AS slots,sum(cost_minor) AS cost
    FROM brickvault.opening_pick_events WHERE pick_id=e.id AND action='inspect-return'
) r ON true WHERE e.action='pick' AND e.quantity>coalesce(r.units,0);
REVOKE ALL ON brickvault.opening_pick_balances FROM PUBLIC;

-- Subtract named unpacks before combining outstanding packs. A slot can be
-- packed, unpacked and packed again into a different parcel.
CREATE VIEW brickvault.opening_parcel_balances AS
SELECT p.run_id,p.order_id,p.claim_id,p.position_id,p.pick_id,p.tote_code,p.parcel_id,p.parcel_label,p.id AS pack_id,
       (p.quantity-coalesce(u.units,0))::integer AS quantity,
       p.basis_slots-coalesce(u.slots,'{}'::int4multirange) AS slots,
       p.cost_minor-coalesce(u.cost,0) AS cost_minor
FROM brickvault.opening_pick_events p LEFT JOIN LATERAL (
    SELECT sum(quantity) AS units,range_agg(basis_slots) AS slots,sum(cost_minor) AS cost
    FROM brickvault.opening_pick_events WHERE pack_id=p.id
) u ON true WHERE p.action='pack' AND p.quantity>coalesce(u.units,0);
REVOKE ALL ON brickvault.opening_parcel_balances FROM PUBLIC;

CREATE VIEW brickvault.opening_loose_balances AS
SELECT b.run_id,b.order_id,b.claim_id,b.position_id,b.pick_id,b.tote_code,
       (b.quantity-coalesce(p.units,0))::integer AS quantity,
       b.slots-coalesce(p.slots,'{}'::int4multirange) AS slots
FROM brickvault.opening_pick_balances b LEFT JOIN (
    SELECT pick_id,sum(quantity) AS units,range_agg(slots) AS slots
    FROM brickvault.opening_parcel_balances GROUP BY pick_id
) p USING (pick_id) WHERE b.quantity>coalesce(p.units,0);
REVOKE ALL ON brickvault.opening_loose_balances FROM PUBLIC;

-- Only this summary and the movement history are needed by Workbench.
-- The original source view counts every piece assigned to a tote, including
-- packed pieces. Continue using that total to prevent duplicate picking.
CREATE VIEW brickvault.opening_pack_sources AS
SELECT s.run_id,s.order_id,s.remote_order,s.order_revision,s.claim_id,s.position_id,s.location_id,
       s.catalog_id,s.bin_code,s.item_number,s.condition_code,s.color_id,s.listing,s.reserved,s.unit_cost_minor,
       s.ready,o.fact->>'remote' AS order_number,s.reserved-s.in_tote AS in_bin,
       s.in_tote-coalesce(p.units,0)::integer AS loose,coalesce(p.units,0)::integer AS packed
FROM brickvault.opening_pick_sources s
JOIN brickvault.opening_sources o ON (o.run_id,o.source)=(s.run_id,s.order_id)
LEFT JOIN (
    SELECT run_id,claim_id,sum(quantity) AS units FROM brickvault.opening_parcel_balances GROUP BY run_id,claim_id
) p ON (p.run_id,p.claim_id)=(s.run_id,s.claim_id);
REVOKE ALL ON brickvault.opening_pack_sources FROM PUBLIC;

CREATE OR REPLACE VIEW brickvault.opening_pick_history AS
SELECT e.run_id,e.order_id,e.id,e.command_id,e.claim_id,e.position_id,e.pick_id,e.version,e.order_revision,
       e.action,e.bin_code,e.tote_code,e.observed_condition,e.quantity,coalesce(b.quantity,0) AS remaining_in_tote,
       e.cost_minor,e.recorded_at,e.remote_order,e.parcel_id,e.parcel_label,e.pack_id,
       coalesce(p.quantity,0) AS remaining_in_parcel
FROM brickvault.opening_pick_events e LEFT JOIN brickvault.opening_loose_balances b ON b.pick_id=e.id
LEFT JOIN brickvault.opening_parcel_balances p ON p.pack_id=e.id;

-- Opening parcels carry no shipping authority. A native parcel cannot take
-- an opening label, including while an emptied parcel is being repacked.
CREATE FUNCTION brickvault.guard_receipt_parcel_label() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    PERFORM pg_advisory_xact_lock(471139,65);
    IF EXISTS (SELECT FROM brickvault.opening_pick_events
               WHERE id=parcel_id AND (id=NEW.id OR upper(parcel_label)=upper(NEW.label))) THEN
        RAISE check_violation USING CONSTRAINT='opening_parcel_conflict';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION brickvault.guard_receipt_parcel_label() FROM PUBLIC;
CREATE TRIGGER check_receipt_parcel_label BEFORE INSERT ON brickvault.fulfillment_parcels
    FOR EACH ROW EXECUTE FUNCTION brickvault.guard_receipt_parcel_label();

CREATE OR REPLACE FUNCTION brickvault.guard_opening_pick() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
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
    IF NEW.action IN ('pick','inspect-return') THEN
        NEW.bin_code:=brickvault.confirm_location_label(origin.location_id,NEW.bin_code,true,'opening_pick_bin');
        PERFORM brickvault.lock_location_capacity_fences(ARRAY[origin.location_id]);
        PERFORM 1 FROM brickvault.bin_lock_policy_fence WHERE singleton FOR SHARE;
        IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='opening_pick_bin'; END IF;
    END IF;
    IF NEW.action<>'unpack' THEN
        PERFORM 1 FROM brickvault.catalog WHERE id=origin.catalog_id
            AND revision=origin.catalog_revision AND integration_eligible FOR SHARE;
        IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='opening_pick_identity'; END IF;
    END IF;
    SELECT * INTO src FROM brickvault.opening_pick_sources
    WHERE (run_id,order_id,claim_id,position_id)=(NEW.run_id,NEW.order_id,NEW.claim_id,NEW.position_id);
    IF NOT FOUND OR src.remote_order IS NULL OR src.order_revision IS DISTINCT FROM NEW.order_revision THEN
        RAISE check_violation USING CONSTRAINT='opening_pick_stale';
    END IF;
    IF NEW.action IN ('pack','unpack') THEN
        IF NEW.remote_order IS DISTINCT FROM src.remote_order THEN
            RAISE check_violation USING CONSTRAINT='opening_pack_order';
        END IF;
        -- The bin identifies the pick's origin. No bin was scanned or moved.
        SELECT bin_code INTO NEW.bin_code FROM brickvault.opening_pick_events
        WHERE id=NEW.pick_id AND action='pick';
        IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='opening_pick_tote'; END IF;
    END IF;
    NEW.remote_order:=src.remote_order;
    IF NEW.action IN ('pick','pack') AND NOT src.ready THEN
        RAISE check_violation USING CONSTRAINT='opening_pick_review';
    END IF;
    IF NEW.action='pick' THEN
        IF brickvault.pick_tote_conflict(NEW.remote_order,NEW.tote_code,true) THEN
            RAISE check_violation USING CONSTRAINT='opening_pick_tote';
        END IF;
        available_slots:=src.available;
    ELSIF NEW.action='unpack' THEN
        -- A cancelled or amended order still owns these pieces. Reinspect
        -- the exact pack and return its remaining slots to its original tote.
        SELECT p.slots INTO available_slots FROM brickvault.opening_parcel_balances p
        WHERE (p.run_id,p.order_id,p.claim_id,p.position_id,p.pick_id,p.tote_code,p.parcel_id,p.parcel_label,p.pack_id)=
              (NEW.run_id,NEW.order_id,NEW.claim_id,NEW.position_id,NEW.pick_id,NEW.tote_code,NEW.parcel_id,NEW.parcel_label,NEW.pack_id);
        IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='opening_pack_source'; END IF;
    ELSE
        SELECT b.slots INTO available_slots FROM brickvault.opening_loose_balances b
        WHERE (b.run_id,b.order_id,b.claim_id,b.position_id,b.pick_id,b.tote_code)=
              (NEW.run_id,NEW.order_id,NEW.claim_id,NEW.position_id,NEW.pick_id,NEW.tote_code);
        IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='opening_pick_tote'; END IF;
        IF NEW.action='pack' THEN
            IF NEW.parcel_id IS NULL THEN
                -- The immutable first pack is the parcel identity. Empty
                -- parcels keep the same label, order and tote across reuse.
                IF EXISTS (SELECT FROM brickvault.fulfillment_parcels WHERE id=NEW.id OR upper(label)=upper(NEW.parcel_label))
                   OR EXISTS (SELECT FROM brickvault.opening_pick_events
                              WHERE id=parcel_id AND upper(parcel_label)=upper(NEW.parcel_label)) THEN
                    RAISE check_violation USING CONSTRAINT='opening_parcel_conflict';
                END IF;
                NEW.parcel_id:=NEW.id;
            ELSIF NOT EXISTS (
                SELECT FROM brickvault.opening_pick_events e
                WHERE e.id=NEW.parcel_id AND e.parcel_id=e.id AND e.run_id=NEW.run_id AND e.order_id=NEW.order_id
                  AND e.tote_code=NEW.tote_code AND e.parcel_label=NEW.parcel_label
            ) THEN
                RAISE check_violation USING CONSTRAINT='opening_pack_source';
            END IF;
        ELSIF NEW.action='inspect-return' THEN
            IF NOT brickvault.bin_allows_part(origin.location_id,origin.catalog_id,origin.catalog_revision) THEN
                RAISE check_violation USING CONSTRAINT='opening_pick_bin';
            END IF;
            PERFORM brickvault.check_location_capacity(origin.location_id,NEW.quantity,0);
        ELSE
            RAISE check_violation USING CONSTRAINT='opening_pick_review';
        END IF;
    END IF;
    SELECT basis_slots,item_cost_minor INTO STRICT NEW.basis_slots,NEW.cost_minor
    FROM brickvault.fulfillment_basis_slice(NEW.run_id,NEW.position_id,NEW.claim_id,available_slots,NEW.quantity);
    NEW.recorded_at:=clock_timestamp();
    RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION brickvault.require_opening_pick_receipt() RETURNS trigger LANGUAGE plpgsql
SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM brickvault.opening_pick_events e JOIN brickvault.commands c USING (command_id)
        WHERE e.command_id=NEW.command_id AND c.entity_id=e.id AND c.revision=e.version
          AND c.kind=CASE WHEN e.action IN ('pack','unpack') THEN 'fulfillment-opening-pack'
                          ELSE 'fulfillment-opening-pick' END
    ) THEN RAISE check_violation USING CONSTRAINT='opening_pick_receipt'; END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER require_opening_pack_event AFTER INSERT ON brickvault.commands
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.kind='fulfillment-opening-pack')
    EXECUTE FUNCTION brickvault.require_opening_pick_receipt();

CREATE FUNCTION brickvault.post_opening_pack(
    event_key uuid,command_key uuid,opening uuid,customer_order uuid,claim uuid,position_key uuid,
    witnessed_order integer,prior_version integer,operation text,confirmed_order bigint,tote text,
    confirmed_item text,confirmed_color integer,condition_code text,units integer,original_pick uuid,
    original_pack uuid,parcel uuid,label text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF operation IS NULL OR operation NOT IN ('pack','unpack') THEN
        RAISE check_violation USING CONSTRAINT='opening_pack_source';
    END IF;
    INSERT INTO brickvault.opening_pick_events(id,command_id,run_id,order_id,claim_id,position_id,
        order_revision,version,action,remote_order,tote_code,observed_item,observed_color,
        observed_condition,quantity,pick_id,pack_id,parcel_id,parcel_label)
    VALUES (event_key,command_key,opening,customer_order,claim,position_key,
        witnessed_order,prior_version+1,operation,confirmed_order,tote,confirmed_item,confirmed_color,
        condition_code,units,original_pick,original_pack,parcel,label);
END $$;
REVOKE ALL ON FUNCTION brickvault.post_opening_pack(uuid,uuid,uuid,uuid,uuid,uuid,integer,integer,text,bigint,text,text,integer,text,integer,uuid,uuid,uuid,text) FROM PUBLIC;
