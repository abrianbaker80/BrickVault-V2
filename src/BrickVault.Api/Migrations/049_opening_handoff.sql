-- A handoff consumes one whole parcel. Its frozen packs retain the original
-- claim, bin, unit slots and exact fractional-cent basis. Never synthesize a
-- receipt, sale settlement or native dispatch attempt from opening inventory.
ALTER TABLE brickvault.commands DROP CONSTRAINT commands_kind_check;
ALTER TABLE brickvault.commands ADD CONSTRAINT commands_kind_check CHECK (kind IN
    ('catalog','location','purchase','delivery','putaway','offer','transfer','count','hold','hold-release',
     'stock-loss','recount','offer-withdrawal','quarantine','quarantine-release','shortage-closure','stock-loss-recovery',
     'part-out','part-out-output','location-label','location-archive','location-capacity','set-inspection',
     'pooled-offer-unapplied','invoice-component','sim-lot-bind','sim-lot-retire','sim-order-lot-resolve',
     'fulfillment-custody','fulfillment-address','fulfillment-document','fulfillment-postage','fulfillment-dispatch',
     'fulfillment-closure','fulfillment-refund','financial-settlement','financial-invoice-allocation','financial-invoice-allocation-closed',
     'intake-unit-weight','catalog-visual-color','catalog-visual-image','bin-lock-policy','bin-lock','figure-repair','figure-input','fulfillment-opening-pick','fulfillment-opening-pack','fulfillment-opening-handoff'));

CREATE TABLE brickvault.opening_handoffs (
    id uuid PRIMARY KEY,
    command_id uuid NOT NULL UNIQUE REFERENCES brickvault.audit(command_id) DEFERRABLE INITIALLY DEFERRED,
    parcel_id uuid NOT NULL UNIQUE REFERENCES brickvault.opening_pick_events(id),
    document_id uuid NOT NULL UNIQUE REFERENCES brickvault.fulfillment_shipping_documents(id),
    run_id uuid NOT NULL,
    order_id uuid NOT NULL,
    remote_order bigint NOT NULL,
    order_revision integer NOT NULL,
    version integer NOT NULL CHECK (version>0),
    quantity integer NOT NULL CHECK (quantity>0),
    cost_minor numeric NOT NULL CHECK (cost_minor>=0),
    evidence text NOT NULL CHECK (length(evidence) BETWEEN 1 AND 500 AND evidence=btrim(evidence)
                                 AND evidence<>'' AND evidence !~ '[[:cntrl:]]'),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE(run_id,order_id,version),
    FOREIGN KEY(run_id,order_id) REFERENCES brickvault.opening_orders,
    FOREIGN KEY(remote_order,order_revision) REFERENCES brickvault.sim_order_revisions
);

CREATE VIEW brickvault.opening_custody_versions AS
SELECT run_id,order_id,remote_order,version FROM brickvault.opening_pick_events
UNION ALL
SELECT run_id,order_id,remote_order,version FROM brickvault.opening_handoffs;

-- Net packs include shipped history. No additional pack or unpack may reference
-- a handed parcel. Compute its contents from the same immutable movements used
-- at handoff, without consulting later catalog, order or address observations.
CREATE VIEW brickvault.opening_net_packs AS
SELECT p.run_id,p.order_id,p.claim_id,p.position_id,p.pick_id,p.tote_code,p.parcel_id,p.parcel_label,p.id AS pack_id,
       (p.quantity-coalesce(u.units,0))::integer AS quantity,
       p.basis_slots-coalesce(u.slots,'{}'::int4multirange) AS slots,
       p.cost_minor-coalesce(u.cost,0) AS cost_minor
FROM brickvault.opening_pick_events p LEFT JOIN LATERAL (
    SELECT sum(quantity) AS units,range_agg(basis_slots) AS slots,sum(cost_minor) AS cost
    FROM brickvault.opening_pick_events WHERE pack_id=p.id
) u ON true WHERE p.action='pack' AND p.quantity>coalesce(u.units,0);
REVOKE ALL ON brickvault.opening_net_packs FROM PUBLIC;

CREATE VIEW brickvault.opening_handoff_lines AS
SELECT h.id AS handoff_id,h.remote_order,h.order_revision,h.recorded_at,p.*
FROM brickvault.opening_handoffs h JOIN brickvault.opening_net_packs p USING(parcel_id);

CREATE OR REPLACE VIEW brickvault.opening_parcel_balances AS
SELECT p.* FROM brickvault.opening_net_packs p
WHERE NOT EXISTS (SELECT FROM brickvault.opening_handoffs h WHERE h.parcel_id=p.parcel_id);

-- Shipped pieces are still outside the bin. The original pick balance keeps
-- those slots excluded from new picks and from physical bin occupancy.
CREATE OR REPLACE VIEW brickvault.opening_loose_balances AS
SELECT b.run_id,b.order_id,b.claim_id,b.position_id,b.pick_id,b.tote_code,
       (b.quantity-coalesce(p.units,0))::integer AS quantity,
       b.slots-coalesce(p.slots,'{}'::int4multirange) AS slots
FROM brickvault.opening_pick_balances b LEFT JOIN (
    SELECT pick_id,sum(quantity) AS units,range_agg(slots) AS slots
    FROM brickvault.opening_net_packs GROUP BY pick_id
) p USING (pick_id) WHERE b.quantity>coalesce(p.units,0);
REVOKE ALL ON brickvault.opening_loose_balances FROM PUBLIC;

CREATE OR REPLACE VIEW brickvault.opening_pack_sources AS
SELECT s.run_id,s.order_id,s.remote_order,s.order_revision,s.claim_id,s.position_id,s.location_id,
       s.catalog_id,s.bin_code,s.item_number,s.condition_code,s.color_id,s.listing,
       s.reserved-coalesce(p.shipped,0)::integer AS reserved,s.unit_cost_minor,
       s.ready,o.fact->>'remote' AS order_number,s.reserved-s.in_tote AS in_bin,
       s.in_tote-coalesce(p.units,0)::integer AS loose,
       coalesce(p.packed,0)::integer AS packed,coalesce(p.shipped,0)::integer AS shipped
FROM brickvault.opening_pick_sources s
JOIN brickvault.opening_sources o ON (o.run_id,o.source)=(s.run_id,s.order_id)
LEFT JOIN (
    SELECT n.run_id,n.claim_id,sum(n.quantity) AS units,
           sum(n.quantity) FILTER (WHERE h.id IS NULL) AS packed,
           sum(n.quantity) FILTER (WHERE h.id IS NOT NULL) AS shipped
    FROM brickvault.opening_net_packs n LEFT JOIN brickvault.opening_handoffs h USING(parcel_id)
    GROUP BY n.run_id,n.claim_id
) p ON (p.run_id,p.claim_id)=(s.run_id,s.claim_id);

-- The seal describes the opening instant. On-hand and buyer-held units both
-- fall by the shipped amount. Unclaimed pieces and build holds are unchanged.
CREATE VIEW brickvault.opening_current_stock AS
SELECT s.run_id,s.position_id,s.location_id,s.listing,
       s.quantity-coalesce(h.units,0) AS on_hand,
       p.customer_units-coalesce(h.units,0) AS customer_units,
       p.build_units,p.unclaimed_units,p.currency,p.recorded_cost-coalesce(h.cost,0)/100 AS on_hand_cost,
       coalesce(h.units,0) AS shipped,coalesce(h.cost,0)/100 AS shipped_cost
FROM brickvault.opening_stock_scopes s
JOIN brickvault.opening_position_custody p USING(run_id,position_id)
LEFT JOIN (SELECT run_id,position_id,sum(quantity) AS units,sum(cost_minor) AS cost
           FROM brickvault.opening_handoff_lines GROUP BY run_id,position_id) h USING(run_id,position_id);

CREATE OR REPLACE VIEW brickvault.opening_pick_history AS
SELECT e.run_id,e.order_id,e.id,e.command_id,e.claim_id,e.position_id,e.pick_id,e.version,e.order_revision,
       e.action,e.bin_code,e.tote_code,e.observed_condition,e.quantity,coalesce(b.quantity,0) AS remaining_in_tote,
       e.cost_minor,e.recorded_at,e.remote_order,e.parcel_id,e.parcel_label,e.pack_id,
       coalesce(p.quantity,0) AS remaining_in_parcel,coalesce(sh.units,0)::integer AS shipped
FROM brickvault.opening_pick_events e LEFT JOIN brickvault.opening_loose_balances b ON b.pick_id=e.id
LEFT JOIN brickvault.opening_parcel_balances p ON p.pack_id=e.id
LEFT JOIN (SELECT pick_id,sum(quantity) AS units FROM brickvault.opening_handoff_lines GROUP BY pick_id) sh ON sh.pick_id=e.id;

CREATE OR REPLACE FUNCTION brickvault.pick_tote_conflict(customer_order bigint, tote text, opening boolean)
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT EXISTS (
        SELECT FROM (
            SELECT order_id,tote_code,false AS from_opening FROM brickvault.fulfillment_balances
            WHERE state IN ('picked','packed','recovery')
            UNION ALL
            SELECT e.remote_order,b.tote_code,true FROM (
                SELECT pick_id,tote_code FROM brickvault.opening_loose_balances
                UNION ALL
                SELECT pick_id,tote_code FROM brickvault.opening_parcel_balances
            ) b
            JOIN brickvault.opening_pick_events e ON e.id=b.pick_id
        ) active
        WHERE (active.order_id=customer_order AND (active.tote_code<>tote OR active.from_opening<>opening))
           OR (active.order_id<>customer_order AND upper(active.tote_code)=upper(tote))
    )
$$;
REVOKE ALL ON FUNCTION brickvault.pick_tote_conflict(bigint,text,boolean) FROM PUBLIC;

CREATE OR REPLACE VIEW brickvault.opening_shipping_orders AS
SELECT remote_order AS order_id,
       bool_and(ready) AND count(DISTINCT (run_id,order_id))=1 AND sum(reserved)>0 AS ready
FROM brickvault.opening_pack_sources WHERE remote_order IS NOT NULL GROUP BY remote_order;

-- A sent parcel stays in document history but has no stock eligible for a
-- new slip or postage. The shipping guard in 048 requires a positive balance.
CREATE OR REPLACE VIEW brickvault.opening_shipping_parcels AS
SELECT e.remote_order AS order_id,e.parcel_id AS id,e.parcel_label AS label,e.tote_code,
       max(e.version) AS pack_version,
       CASE WHEN h.id IS NULL THEN sum(CASE WHEN e.action='pack' THEN e.quantity ELSE -e.quantity END)::integer
            ELSE 0 END AS packed_quantity,h.id AS handoff_id,h.quantity AS shipped
FROM brickvault.opening_pick_events e LEFT JOIN brickvault.opening_handoffs h ON h.parcel_id=e.parcel_id
WHERE e.parcel_id IS NOT NULL
GROUP BY e.remote_order,e.parcel_id,e.parcel_label,e.tote_code,h.id,h.quantity;

-- Select current evidence independently of document pagination. For a prior
-- handoff always use its pinned document, even after a later address decision.
CREATE VIEW brickvault.opening_parcel_details AS
SELECT e.run_id,e.order_id,p.order_id AS remote_order,p.id,p.label,p.tote_code,p.pack_version,
       coalesce(h.quantity,p.packed_quantity) AS quantity,coalesce(h.cost_minor,c.cost_minor,0) AS cost_minor,
       d.id AS document_id,d.carrier,d.tracking_number,h.id AS handoff_id,h.version AS handoff_version,
       h.recorded_at AS handed_off_at,h.evidence,coalesce(h.order_revision,q.revision) AS order_revision,q.review_id
FROM brickvault.opening_shipping_parcels p
JOIN brickvault.opening_pick_events e ON e.id=p.id
LEFT JOIN brickvault.opening_handoffs h ON h.parcel_id=p.id
LEFT JOIN brickvault.fulfillment_order_queue q ON q.order_id=p.order_id
LEFT JOIN brickvault.opening_shipping_orders o ON o.order_id=p.order_id
LEFT JOIN (SELECT parcel_id,sum(cost_minor) AS cost_minor FROM brickvault.opening_net_packs GROUP BY parcel_id) c ON c.parcel_id=p.id
LEFT JOIN LATERAL (
    SELECT doc.id,post.carrier,post.tracking_number FROM brickvault.fulfillment_shipping_documents doc
    JOIN brickvault.fulfillment_postage post ON post.id=doc.postage_id AND post.opening_parcel_id=p.id
    WHERE doc.opening_parcel_id=p.id AND doc.order_id=p.order_id AND doc.kind='postage'
      AND (doc.id=h.document_id OR (h.id IS NULL AND p.packed_quantity>0 AND o.ready
           AND doc.revision=q.revision AND doc.pack_version=p.pack_version
           AND doc.address_review_id IS NOT DISTINCT FROM q.review_id))
    ORDER BY doc.issued_at DESC,doc.id DESC LIMIT 1
) d ON true;

-- The event sequence and parcel seal are shared with all four movements in 047.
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
    SELECT coalesce(max(version),0) INTO previous FROM brickvault.opening_custody_versions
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
        IF EXISTS (SELECT FROM brickvault.opening_handoffs WHERE parcel_id=NEW.parcel_id) THEN
            RAISE check_violation USING CONSTRAINT='opening_pack_source';
        END IF;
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

CREATE FUNCTION brickvault.protect_opening_handoff() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    RAISE check_violation USING CONSTRAINT='immutable_opening_handoff';
END $$;
CREATE TRIGGER immutable_opening_handoff BEFORE UPDATE OR DELETE ON brickvault.opening_handoffs
    FOR EACH ROW EXECUTE FUNCTION brickvault.protect_opening_handoff();
CREATE TRIGGER immutable_opening_handoff_truncate BEFORE TRUNCATE ON brickvault.opening_handoffs
    FOR EACH STATEMENT EXECUTE FUNCTION brickvault.protect_opening_handoff();

CREATE FUNCTION brickvault.require_opening_handoff_receipt() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM brickvault.opening_handoffs h JOIN brickvault.commands c USING(command_id)
        WHERE h.command_id=NEW.command_id AND c.entity_id=h.id AND c.revision=h.version
          AND c.kind='fulfillment-opening-handoff'
    ) THEN RAISE check_violation USING CONSTRAINT='opening_handoff_receipt'; END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER opening_handoff_receipt AFTER INSERT ON brickvault.opening_handoffs
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION brickvault.require_opening_handoff_receipt();
CREATE CONSTRAINT TRIGGER opening_handoff_event AFTER INSERT ON brickvault.commands
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.kind='fulfillment-opening-handoff')
    EXECUTE FUNCTION brickvault.require_opening_handoff_receipt();

CREATE FUNCTION brickvault.post_opening_handoff(event_key uuid,command_key uuid,customer_order bigint,
    witnessed_order integer,prior_version integer,pack_revision integer,address_review uuid,
    parcel uuid,document uuid,parcel_label text,tote text,tracking text,units integer,proof text,confirmed boolean)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    target brickvault.opening_parcel_details%ROWTYPE;
    previous integer;
BEGIN
    PERFORM pg_advisory_xact_lock(471139,65);
    PERFORM pg_advisory_xact_lock(471139,66);
    SELECT coalesce(max(version),0) INTO previous FROM brickvault.opening_custody_versions
        WHERE remote_order=customer_order;
    IF prior_version IS DISTINCT FROM previous THEN
        RAISE check_violation USING CONSTRAINT='opening_handoff_stale';
    END IF;
    SELECT * INTO target FROM brickvault.opening_parcel_details
    WHERE remote_order=customer_order AND id=parcel;
    IF NOT FOUND OR target.handoff_id IS NOT NULL OR target.document_id IS NULL
       OR target.document_id IS DISTINCT FROM document OR target.order_revision IS DISTINCT FROM witnessed_order
       OR target.review_id IS DISTINCT FROM address_review OR target.pack_version IS DISTINCT FROM pack_revision
       OR target.quantity<=0 THEN
        RAISE check_violation USING CONSTRAINT='opening_handoff_stale';
    END IF;
    IF confirmed IS NOT TRUE OR target.label IS DISTINCT FROM parcel_label OR target.tote_code IS DISTINCT FROM tote
       OR target.tracking_number IS DISTINCT FROM tracking OR target.quantity IS DISTINCT FROM units
       OR nullif(btrim(proof),'') IS NULL THEN
        RAISE check_violation USING CONSTRAINT='opening_handoff_identity';
    END IF;
    IF (SELECT sum(quantity) FROM brickvault.opening_parcel_balances WHERE parcel_id=parcel)
       IS DISTINCT FROM target.quantity THEN
        RAISE check_violation USING CONSTRAINT='opening_handoff_stale';
    END IF;
    INSERT INTO brickvault.opening_handoffs(id,command_id,parcel_id,document_id,run_id,order_id,
        remote_order,order_revision,version,quantity,cost_minor,evidence)
    VALUES(event_key,command_key,parcel,document,target.run_id,target.order_id,customer_order,
        witnessed_order,previous+1,units,target.cost_minor,proof);
END $$;

REVOKE ALL ON brickvault.opening_handoffs,brickvault.opening_custody_versions,brickvault.opening_net_packs,
    brickvault.opening_handoff_lines,brickvault.opening_current_stock,brickvault.opening_parcel_details FROM PUBLIC;
REVOKE ALL ON FUNCTION brickvault.protect_opening_handoff(),brickvault.require_opening_handoff_receipt(),
    brickvault.post_opening_handoff(uuid,uuid,bigint,integer,integer,integer,uuid,uuid,uuid,text,text,text,integer,text,boolean) FROM PUBLIC;
