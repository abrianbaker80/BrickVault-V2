-- The carrier witness removes one original build. Its commercial and stock
-- histories retain the order line, selected label, physical pick and pack.
CREATE TABLE brickvault.finished_shipments (
    pack_id uuid PRIMARY KEY REFERENCES brickvault.fulfillment_events(id),
    pick_id uuid NOT NULL UNIQUE REFERENCES brickvault.fulfillment_events(id),
    handoff_id uuid NOT NULL,
    position_id uuid NOT NULL UNIQUE REFERENCES brickvault.project_outputs(command_id),
    order_id bigint NOT NULL,
    inventory_id bigint NOT NULL CHECK(inventory_id>0),
    parcel_id uuid NOT NULL,
    binding_id uuid NOT NULL REFERENCES brickvault.finished_ownership_events(command_id),
    event_id uuid NOT NULL UNIQUE REFERENCES brickvault.sim_customer_demand_events(id),
    FOREIGN KEY(handoff_id,order_id) REFERENCES brickvault.fulfillment_events(id,order_id)
        DEFERRABLE INITIALLY DEFERRED,
    FOREIGN KEY(parcel_id,order_id) REFERENCES brickvault.fulfillment_parcels(id,order_id)
);
CREATE UNIQUE INDEX finished_shipments_binding ON brickvault.finished_shipments(binding_id);
CREATE INDEX finished_shipments_handoff ON brickvault.finished_shipments(handoff_id);
CREATE INDEX finished_shipments_order_lot ON brickvault.finished_shipments(order_id,inventory_id);
REVOKE ALL ON brickvault.finished_shipments FROM PUBLIC,bv_api,bv_worker;
GRANT SELECT ON brickvault.finished_shipments TO bv_api;
CREATE FUNCTION brickvault.preserve_finished_shipment() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    RAISE check_violation USING CONSTRAINT='immutable_finished_shipment';
END $$;
CREATE TRIGGER preserve_finished_shipment BEFORE UPDATE OR DELETE ON brickvault.finished_shipments
    FOR EACH ROW EXECUTE FUNCTION brickvault.preserve_finished_shipment();
CREATE TRIGGER preserve_finished_shipments BEFORE TRUNCATE ON brickvault.finished_shipments
    FOR EACH STATEMENT EXECUTE FUNCTION brickvault.preserve_finished_shipment();
REVOKE ALL ON FUNCTION brickvault.preserve_finished_shipment() FROM PUBLIC;

ALTER TABLE brickvault.fulfillment_events ADD COLUMN finished_manifest boolean NOT NULL DEFAULT false
    CHECK (NOT finished_manifest OR kind='handoff');
GRANT INSERT(finished_manifest) ON brickvault.fulfillment_events TO bv_api;

-- The manifest remains printable after shipment. Active tote and pack
-- projections are independent of this historical record.
CREATE OR REPLACE VIEW brickvault.finished_manifest_units AS
SELECT e.id AS pack_id,e.finished_pick_id AS pick_id,e.order_id,e.inventory_id,e.finished_position_id AS position_id,
       e.parcel_id,p.label AS parcel_label
FROM brickvault.fulfillment_events e JOIN brickvault.fulfillment_parcels p ON p.id=e.parcel_id
WHERE e.kind='finished-pack' AND NOT EXISTS (
    SELECT FROM brickvault.fulfillment_events u WHERE u.kind='finished-unpack' AND u.finished_pack_id=e.id);

CREATE OR REPLACE VIEW brickvault.finished_packed_units AS
SELECT p.* FROM brickvault.finished_manifest_units p
WHERE NOT EXISTS (SELECT FROM brickvault.finished_shipments s WHERE s.pack_id=p.pack_id);

CREATE OR REPLACE VIEW brickvault.finished_totes AS
SELECT e.id AS pick_id,e.order_id,e.inventory_id,e.finished_position_id AS position_id,e.tote_code,
       b.pack_id,b.parcel_id,b.parcel_label
FROM brickvault.fulfillment_events e LEFT JOIN brickvault.finished_packed_units b ON b.pick_id=e.id
WHERE e.kind='finished-pick' AND NOT EXISTS (SELECT FROM brickvault.finished_shipments s WHERE s.pick_id=e.id) AND NOT EXISTS (
    SELECT FROM brickvault.fulfillment_events r WHERE r.kind='finished-restore' AND r.finished_pick_id=e.id);

CREATE OR REPLACE VIEW brickvault.fulfillment_parcel_contents AS
SELECT parcel_id,inventory_id,position_id,sum(delta)::integer AS quantity FROM (
    SELECT m.parcel_id,m.inventory_id,m.position_id,CASE WHEN m.to_state='packed' THEN m.quantity ELSE -m.quantity END AS delta
    FROM brickvault.fulfillment_movements m WHERE m.to_state='packed' OR (m.from_state='packed' AND m.to_state<>'shipped')
) entries GROUP BY parcel_id,inventory_id,position_id HAVING sum(delta)>0
UNION ALL
SELECT parcel_id,inventory_id,position_id,1 FROM brickvault.finished_manifest_units;

CREATE OR REPLACE VIEW brickvault.fulfillment_packed_lines AS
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
HAVING sum(CASE WHEN m.to_state='packed' THEN m.quantity ELSE -m.quantity END)>0
UNION ALL
SELECT b.order_id,b.parcel_id,b.inventory_id,b.position_id,e.bin_code,e.item_name,
    concat_ws(' · ',nullif(o.catalog->>'variant',''),brickvault.fulfillment_variant_details(line,e.finished_contents)),
    o.catalog->>'itemNumber',(o.catalog->>'colorId')::integer,e.observed_condition,1
FROM brickvault.finished_manifest_units b JOIN brickvault.fulfillment_events e ON e.id=b.pick_id
JOIN brickvault.project_outputs o ON o.command_id=b.position_id
JOIN brickvault.sim_order_revisions r ON r.order_id=e.order_id AND r.revision=e.order_revision
JOIN LATERAL jsonb_array_elements(r.evidence->'lines') line ON line->>'inventoryId'=e.inventory_id::text;

CREATE VIEW brickvault.onhand_project_outputs AS
SELECT o.* FROM brickvault.current_project_outputs o
WHERE NOT EXISTS (SELECT FROM brickvault.finished_shipments s WHERE s.position_id=o.command_id);
GRANT SELECT ON brickvault.onhand_project_outputs TO bv_api;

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
FROM brickvault.onhand_project_outputs o WHERE o.disposition_state IS DISTINCT FROM 'lost'
    AND NOT EXISTS (SELECT FROM brickvault.finished_totes t WHERE t.position_id=o.command_id)
UNION ALL
SELECT 'opening-project',h.hold_id,h.project_location_id,h.catalog_id,h.catalog_revision,h.checked_out
FROM brickvault.project_opening_custody h;

CREATE OR REPLACE VIEW brickvault.current_finished_drafts AS
SELECT DISTINCT ON (position_id) e.*,(e.action='create' AND NOT EXISTS (
    SELECT FROM brickvault.finished_shipments s WHERE s.position_id=e.position_id)) AS active
FROM brickvault.finished_draft_events e ORDER BY position_id,version DESC;

CREATE OR REPLACE VIEW brickvault.dispatch_shipped_lines AS
SELECT u.event_id,u.inventory_id,u.quantity,p.order_id,p.order_revision
FROM brickvault.fulfillment_movements u JOIN brickvault.fulfillment_events p ON p.id=u.pick_id
WHERE u.to_state='shipped'
UNION ALL
SELECT l.handoff_id,s.listing::bigint,l.quantity,l.remote_order,p.order_revision
FROM brickvault.opening_handoff_lines l JOIN brickvault.opening_stock_scopes s USING(run_id,position_id)
JOIN brickvault.opening_pick_events p ON p.id=l.pick_id
UNION ALL
SELECT s.handoff_id,s.inventory_id,1,s.order_id,p.order_revision
FROM brickvault.finished_shipments s JOIN brickvault.fulfillment_events p ON p.id=s.pick_id;

CREATE OR REPLACE VIEW brickvault.fulfillment_line_progress AS
WITH balances AS (
    SELECT order_id,inventory_id,sum(quantity) FILTER(WHERE state='picked') AS picked,
        sum(quantity) FILTER(WHERE state='packed') AS packed,sum(quantity) FILTER(WHERE state='recovery') AS recovery,
        sum(quantity) FILTER(WHERE state='quarantine') AS quarantine FROM brickvault.fulfillment_balances GROUP BY order_id,inventory_id
), shipments AS (
    SELECT order_id,inventory_id,sum(quantity) AS shipped FROM (
        SELECT order_id,inventory_id,quantity FROM brickvault.fulfillment_movements WHERE to_state='shipped'
        UNION ALL SELECT order_id,inventory_id,1 FROM brickvault.finished_shipments
    ) moves GROUP BY order_id,inventory_id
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

-- Preserve the original acquisition event and its binding. The shipment
-- spends that reservation; it cannot become available to another buyer.
CREATE OR REPLACE VIEW brickvault.current_customer_demands AS
SELECT d.id,d.sequence_no,d.order_id,d.revision,d.inventory_id,d.binding_id,
       CASE WHEN s.order_id<>d.order_id AND d.state='active' THEN 'review' ELSE d.state END AS state,
       CASE WHEN s.order_id<>d.order_id AND d.state='active' THEN 'finished_source_shipped' ELSE d.reason END AS reason,
       d.required_quantity,d.protected_quantity,d.command_id,d.hold_release_id,d.recorded_at,
       d.reviewed_project_revision,d.finished_binding_id,d.finished_reserved AND s.pack_id IS NULL AS finished_reserved
FROM (SELECT DISTINCT ON (order_id,inventory_id) * FROM brickvault.sim_customer_demand_events
      ORDER BY order_id,inventory_id,sequence_no DESC) d
LEFT JOIN brickvault.finished_shipments s ON s.binding_id=d.finished_binding_id;

CREATE OR REPLACE VIEW brickvault.finished_order_sources AS
SELECT b.command_id AS binding_id,b.position_id,b.offer_id,b.recorded_at,b.inventory_id,
       l.scope,l.item_number,l.item_type,l.condition,l.completeness,l.color_id,l.quantity,
       l.description,l.stock_room_id,l.unit_price,
       NOT o.review_required AND (o.disposition_state IS NULL OR o.disposition_state='available') AS usable,
       shipped.order_id AS shipped_order_id
FROM brickvault.current_finished_ownership b
JOIN brickvault.current_project_outputs o ON o.command_id=b.position_id
JOIN brickvault.sim_inventory_lots l ON l.sweep_id=b.sweep_id AND l.inventory_id=b.inventory_id
LEFT JOIN brickvault.finished_shipments shipped ON shipped.position_id=b.position_id
WHERE b.action='bind';

CREATE OR REPLACE FUNCTION brickvault.guard_finished_buyer() RETURNS trigger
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
       (NEW.finished_reserved AND source.shipped_order_id IS NOT NULL) OR
       (NEW.state='review' AND earlier.finished_binding_id IS DISTINCT FROM NEW.finished_binding_id) OR
       (NEW.state='active' AND NOT source.usable) OR
       (NEW.finished_reserved AND NEW.state='review' AND earlier.finished_reserved IS DISTINCT FROM true) OR
       (NEW.finished_reserved AND EXISTS (SELECT FROM brickvault.current_finished_buyers
           WHERE position_id=source.position_id AND (order_id,inventory_id)<>(NEW.order_id,NEW.inventory_id))) THEN
        RAISE check_violation USING CONSTRAINT='finished_buyer_invalid';
    END IF;
    RETURN NEW;
END $$;

-- Check every packed unit. A missing/unusable decision must poison the
-- entire manifest rather than disappear from the aggregate.
CREATE VIEW brickvault.finished_shipment_proofs AS
SELECT p.order_id,p.parcel_id,
       jsonb_agg(jsonb_build_object('packId',p.pack_id,'positionId',p.position_id,
           'bindingId',d.finished_binding_id,'eventId',d.id) ORDER BY p.pack_id) AS packs,
       bool_and(coalesce(d.state='active' AND d.finished_reserved AND d.revision=q.revision
           AND s.usable AND s.shipped_order_id IS NULL AND ident.position_id IS NOT NULL
           AND d.required_quantity>coalesce(progress.covered_quantity,0)
           AND accepted.evidence->'cost'->>'currencyCode'='USD'
           AND EXISTS (SELECT FROM jsonb_array_elements(accepted.evidence->'lines') line
               WHERE line->>'inventoryId'=p.inventory_id::text AND line->>'currencyCode'='USD'
                 AND (line->>'quantity')::integer=d.required_quantity
                 AND (line->>'unitPrice')::numeric=s.unit_price::numeric),false)) AS eligible
FROM brickvault.finished_packed_units p
LEFT JOIN brickvault.current_customer_demands d ON d.order_id=p.order_id AND d.inventory_id=p.inventory_id
LEFT JOIN brickvault.finished_order_sources s ON s.binding_id=d.finished_binding_id
    AND s.position_id=p.position_id AND s.inventory_id=p.inventory_id
LEFT JOIN brickvault.finished_return_identities ident ON ident.position_id=p.position_id
JOIN brickvault.fulfillment_order_queue q ON q.order_id=p.order_id
JOIN brickvault.sim_order_revisions accepted ON accepted.order_id=q.order_id AND accepted.revision=q.revision
LEFT JOIN brickvault.fulfillment_line_progress progress ON progress.order_id=p.order_id AND progress.inventory_id=p.inventory_id
GROUP BY p.order_id,p.parcel_id;

CREATE OR REPLACE VIEW brickvault.finished_handoff_labels AS
SELECT DISTINCT ON (d.order_id,d.parcel_id,d.postage_id)
    d.order_id,d.parcel_id,d.revision,d.pack_version,d.id AS document_id,
    a.carrier,a.service,a.tracking_number,a.purchase_reference
FROM brickvault.fulfillment_order_queue q
JOIN brickvault.fulfillment_parcel_status p ON p.order_id=q.order_id
JOIN brickvault.fulfillment_shipping_documents d ON d.parcel_id=p.parcel_id AND d.order_id=q.order_id
JOIN brickvault.fulfillment_postage a ON a.id=d.postage_id AND a.parcel_id=d.parcel_id
WHERE p.packed_quantity>0 AND p.handoff_event_id IS NULL AND d.kind='postage' AND d.pack_version=p.pack_version
  AND d.revision=q.revision AND q.review_id IS NOT DISTINCT FROM d.address_review_id
  AND q.contents_trusted AND q.address_state IN ('original','approved') AND NOT q.pickup
  AND NULLIF(trim(q.shipping_method),'') IS NOT NULL
  AND NOT EXISTS (SELECT FROM brickvault.fulfillment_balances b WHERE b.parcel_id=p.parcel_id AND b.state='recovery')
  AND q.provider_status IN ('PENDING','UPDATED','PROCESSING','READY','PAID')
  AND EXISTS (SELECT FROM brickvault.finished_shipment_proofs f
      WHERE f.order_id=p.order_id AND f.parcel_id=p.parcel_id AND f.eligible AND f.packs=d.finished_packs)
ORDER BY d.order_id,d.parcel_id,d.postage_id,d.issued_at DESC,d.id DESC;
GRANT SELECT ON brickvault.finished_handoff_labels TO bv_api;

-- This BEFORE trigger validates the selected document before consuming any
-- rows. The existing shipment-evidence trigger owns label linkage and enqueue.
DROP TRIGGER protect_finished_parcel ON brickvault.fulfillment_events;
CREATE OR REPLACE FUNCTION brickvault.record_shipment_evidence() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE has_finished boolean;
BEGIN
    IF NEW.kind<>'handoff' THEN RETURN NEW; END IF;
    -- The statement following the lock must see any postage confirmation
    -- committed while this writer was waiting.
    IF current_setting('transaction_isolation') NOT IN ('read committed','read uncommitted') THEN
        RAISE check_violation USING CONSTRAINT='current_postage_required';
    END IF;
    PERFORM pg_advisory_xact_lock(471139,65);
    SELECT EXISTS (SELECT FROM brickvault.finished_packed_units WHERE parcel_id=NEW.parcel_id)
      INTO has_finished;
    IF has_finished IS DISTINCT FROM NEW.finished_manifest THEN
        RAISE check_violation USING CONSTRAINT='finished_handoff_pending';
    END IF;
    IF has_finished THEN
        PERFORM pg_advisory_xact_lock(471139,66);
        PERFORM 1 FROM brickvault.project_outputs o JOIN brickvault.finished_packed_units p ON p.position_id=o.command_id
            WHERE p.parcel_id=NEW.parcel_id ORDER BY o.command_id FOR UPDATE OF o;
        PERFORM 1 FROM brickvault.catalog c WHERE c.id IN (
            SELECT o.catalog_id FROM brickvault.project_outputs o JOIN brickvault.finished_packed_units p ON p.position_id=o.command_id
            WHERE p.parcel_id=NEW.parcel_id) ORDER BY c.id FOR SHARE;
        IF NOT EXISTS (
            SELECT FROM brickvault.finished_handoff_labels d
            JOIN brickvault.fulfillment_parcels p ON p.id=d.parcel_id
            WHERE d.order_id=NEW.order_id AND d.revision=NEW.order_revision AND d.parcel_id=NEW.parcel_id
              AND p.tote_code=NEW.tote_code AND d.document_id=NEW.handoff_document_id AND d.pack_version=NEW.handoff_pack_version
        ) OR NEW.revision<>1+(SELECT max(revision) FROM brickvault.fulfillment_events WHERE order_id=NEW.order_id)
          OR nullif(btrim(NEW.reason),'') IS NULL OR nullif(btrim(NEW.evidence),'') IS NULL THEN
            RAISE check_violation USING CONSTRAINT='current_postage_required';
        END IF;
        INSERT INTO brickvault.finished_shipments(pack_id,pick_id,handoff_id,position_id,order_id,inventory_id,parcel_id,binding_id,event_id)
        SELECT p.pack_id,p.pick_id,NEW.id,p.position_id,p.order_id,p.inventory_id,p.parcel_id,d.finished_binding_id,d.id
        FROM brickvault.finished_packed_units p JOIN brickvault.current_customer_demands d
            ON d.order_id=p.order_id AND d.inventory_id=p.inventory_id
        WHERE p.parcel_id=NEW.parcel_id;
    ELSIF NOT EXISTS (
        SELECT FROM brickvault.current_handoff_labels d
        WHERE d.order_id=NEW.order_id AND d.revision=NEW.order_revision AND d.parcel_id=NEW.parcel_id
          AND d.document_id=NEW.handoff_document_id AND d.pack_version=NEW.handoff_pack_version
    ) THEN
        RAISE check_violation USING CONSTRAINT='current_postage_required',
            MESSAGE='Confirm the exact current postage document and parcel contents before handoff.';
    END IF;
    INSERT INTO brickvault.fulfillment_handoff_shipping(handoff_id,parcel_id,document_id,order_id)
        VALUES(NEW.id,NEW.parcel_id,NEW.handoff_document_id,NEW.order_id);
    PERFORM brickvault.enqueue_shipment(NEW.id,NEW.order_id);
    RETURN NEW;
END $$;

-- A mixed parcel must spend its receipt balances in the very same command;
-- no partial shipment or partial journal may survive transaction commit.
CREATE FUNCTION brickvault.require_finished_handoff() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT EXISTS (SELECT FROM brickvault.commands c JOIN brickvault.audit a USING(command_id)
        WHERE c.command_id=NEW.command_id AND c.entity_id=NEW.id AND c.kind='fulfillment-custody' AND c.revision=NEW.revision)
       OR EXISTS (SELECT FROM brickvault.fulfillment_balances b
           WHERE b.parcel_id=NEW.parcel_id AND b.state IN ('packed','recovery'))
       OR EXISTS (
           WITH handed AS (
               SELECT inventory_id,position_id,sum(quantity) AS quantity
               FROM brickvault.fulfillment_movements WHERE event_id=NEW.id AND to_state='shipped'
               GROUP BY inventory_id,position_id
               UNION ALL SELECT inventory_id,position_id,1 FROM brickvault.finished_shipments WHERE handoff_id=NEW.id
           ), expected AS (
               SELECT inventory_id,position_id,quantity FROM brickvault.fulfillment_parcel_contents WHERE parcel_id=NEW.parcel_id
           )
           SELECT FROM expected FULL JOIN handed USING(inventory_id,position_id)
           WHERE expected.quantity IS DISTINCT FROM handed.quantity
       ) OR NOT EXISTS (SELECT FROM brickvault.finished_shipments s WHERE s.handoff_id=NEW.id) THEN
        RAISE check_violation USING CONSTRAINT='finished_handoff_incomplete';
    END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER require_finished_handoff AFTER INSERT ON brickvault.fulfillment_events
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.finished_manifest)
    EXECUTE FUNCTION brickvault.require_finished_handoff();

CREATE FUNCTION brickvault.protect_shipped_output() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    PERFORM 1 FROM brickvault.project_outputs WHERE command_id=NEW.position_id FOR UPDATE;
    IF EXISTS (SELECT FROM brickvault.finished_shipments WHERE position_id=NEW.position_id) THEN
        RAISE check_violation USING CONSTRAINT=TG_ARGV[0], MESSAGE='This finished item has been handed to the carrier.';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER z_protect_shipped_output BEFORE INSERT ON brickvault.project_output_transfers
    FOR EACH ROW EXECUTE FUNCTION brickvault.protect_shipped_output('finished_transfer_stale');
CREATE TRIGGER z_protect_shipped_output BEFORE INSERT ON brickvault.project_output_inspections
    FOR EACH ROW EXECUTE FUNCTION brickvault.protect_shipped_output('finished_inspection_stale');
CREATE TRIGGER z_protect_shipped_output BEFORE INSERT ON brickvault.project_output_dispositions
    FOR EACH ROW EXECUTE FUNCTION brickvault.protect_shipped_output('finished_disposition_stale');
CREATE TRIGGER z_protect_shipped_output BEFORE INSERT ON brickvault.finished_draft_events
    FOR EACH ROW EXECUTE FUNCTION brickvault.protect_shipped_output('finished_draft_conflict');
CREATE TRIGGER z_protect_shipped_output BEFORE INSERT ON brickvault.finished_ownership_events
    FOR EACH ROW EXECUTE FUNCTION brickvault.protect_shipped_output('finished_ownership_conflict');
REVOKE ALL ON FUNCTION brickvault.protect_shipped_output(),brickvault.require_finished_handoff() FROM PUBLIC;
