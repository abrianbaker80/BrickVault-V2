-- A physical return is a new custody event. The original handoff, printable
-- manifest, ownership history, dispatch and buyer coverage remain spent.
ALTER TABLE brickvault.fulfillment_events
    DROP CONSTRAINT fulfillment_events_kind_check,
    ADD CONSTRAINT fulfillment_events_kind_check CHECK(kind IN
        ('pick','short','substitution','pack','handoff','cancel','recover','return','inspect',
         'finished-pick','finished-restore','finished-pack','finished-unpack','finished-return')),
    DROP CONSTRAINT finished_custody_fields,
    ADD CONSTRAINT finished_custody_fields CHECK (CASE WHEN kind='finished-return' THEN
        num_nonnulls(finished_position_id,inventory_id,parcel_id,finished_pack_id,destination_location_id,
            observed_condition,bin_code,reason,evidence)=9
        AND num_nonnulls(position_id,tote_code,finished_pick_id,finished_demand_id,basis_mode)=0
        AND length(btrim(reason)) BETWEEN 1 AND 240 AND length(btrim(evidence))>0
        AND (finished_contents IS NULL OR finished_contents BETWEEN 0 AND 3)
    WHEN kind IN
        ('finished-pick','finished-restore','finished-pack','finished-unpack') THEN
        finished_position_id IS NOT NULL AND finished_demand_id IS NOT NULL AND inventory_id IS NOT NULL
        AND position_id IS NULL AND (kind='finished-restore' OR destination_location_id IS NULL) AND basis_mode IS NULL
        AND observed_condition IS NOT NULL AND (observed_condition IN ('N','U')
            OR (observed_condition='damaged' AND finished_review_id IS NOT NULL))
        AND bin_code IS NOT NULL AND tote_code IS NOT NULL AND length(tote_code) BETWEEN 1 AND 64
        AND btrim(tote_code)=tote_code AND tote_code !~ '[[:cntrl:]]'
        AND (parcel_id IS NOT NULL)=(kind IN ('finished-pack','finished-unpack'))
        AND (finished_pack_id IS NOT NULL)=(kind='finished-unpack')
        AND (finished_pick_id IS NULL)=(kind='finished-pick')
        AND (kind NOT IN ('finished-restore','finished-unpack') OR coalesce(btrim(reason),'')<>'')
        AND (kind<>'finished-restore' OR coalesce(btrim(evidence),'')<>'')
        ELSE num_nonnulls(finished_position_id,finished_demand_id,finished_pick_id,finished_contents,finished_pack_id)=0 END);

CREATE TABLE brickvault.finished_returns (
    id uuid PRIMARY KEY REFERENCES brickvault.fulfillment_events(id) DEFERRABLE INITIALLY DEFERRED,
    pack_id uuid NOT NULL UNIQUE REFERENCES brickvault.finished_shipments,
    position_id uuid NOT NULL UNIQUE REFERENCES brickvault.project_outputs(command_id),
    order_id bigint NOT NULL,
    location_id uuid NOT NULL REFERENCES brickvault.locations,
    source_location_id uuid NOT NULL REFERENCES brickvault.locations,
    revision integer NOT NULL CHECK(revision>=2),
    inspection_version integer NOT NULL CHECK(inspection_version>=0),
    review_id uuid NOT NULL UNIQUE REFERENCES brickvault.project_output_inspections(command_id) DEFERRABLE INITIALLY DEFERRED,
    request_id uuid NOT NULL UNIQUE REFERENCES brickvault.sim_inventory_reconciliation_requests,
    received_at timestamptz NOT NULL
);
CREATE INDEX finished_returns_received ON brickvault.finished_returns(received_at,order_id);
REVOKE ALL ON brickvault.finished_returns FROM PUBLIC,bv_api,bv_worker;
GRANT SELECT ON brickvault.finished_returns TO bv_api;
CREATE TRIGGER preserve_finished_return BEFORE UPDATE OR DELETE ON brickvault.finished_returns
    FOR EACH ROW EXECUTE FUNCTION brickvault.preserve_finished_shipment();
CREATE TRIGGER preserve_finished_returns BEFORE TRUNCATE ON brickvault.finished_returns
    FOR EACH STATEMENT EXECUTE FUNCTION brickvault.preserve_finished_shipment();

-- A new movement revision fences stale pre-shipment counts even on a return
-- to the original bin. The original pick is the last witnessed source.
CREATE OR REPLACE VIEW brickvault.finished_stock_moves AS
SELECT command_id,position_id,revision,source_location_id,source_location_code,
       destination_location_id,destination_location_code,reason,recorded_at,inspection_version
FROM brickvault.project_output_transfers
UNION ALL
SELECT r.command_id,r.finished_position_id,r.finished_return_revision,r.finished_return_source_id,p.bin_code,
       r.destination_location_id,r.bin_code,'Inspected return from an order tote',r.recorded_at,r.finished_return_inspection
FROM brickvault.fulfillment_events r JOIN brickvault.fulfillment_events p ON p.id=r.finished_pick_id
WHERE r.finished_return_revision IS NOT NULL
UNION ALL
SELECT e.command_id,r.position_id,r.revision,r.source_location_id,p.bin_code,
       r.location_id,e.bin_code,'Received shipped build into quarantine',r.received_at,r.inspection_version
FROM brickvault.finished_returns r JOIN brickvault.fulfillment_events e ON e.id=r.id
JOIN brickvault.finished_shipments s ON s.pack_id=r.pack_id
JOIN brickvault.fulfillment_events p ON p.id=s.pick_id;

CREATE OR REPLACE VIEW brickvault.onhand_project_outputs AS
SELECT o.* FROM brickvault.current_project_outputs o
WHERE NOT EXISTS (SELECT FROM brickvault.finished_shipments s WHERE s.position_id=o.command_id)
   OR EXISTS (SELECT FROM brickvault.finished_returns r WHERE r.position_id=o.command_id);

-- Receipt authorizes inspection. The existing inspection guard prevents
-- transfers until the operator closes a matching single-unit review.
-- No authority to recreate a draft or publish under the old binding.
CREATE OR REPLACE FUNCTION brickvault.protect_shipped_output() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    PERFORM 1 FROM brickvault.project_outputs WHERE command_id=NEW.position_id FOR UPDATE;
    IF EXISTS (SELECT FROM brickvault.finished_shipments WHERE position_id=NEW.position_id)
       AND NOT (TG_TABLE_NAME IN ('project_output_inspections','project_output_transfers')
            AND EXISTS (SELECT FROM brickvault.finished_returns WHERE position_id=NEW.position_id)) THEN
        RAISE check_violation USING CONSTRAINT=TG_ARGV[0], MESSAGE='This build was shipped. Verify its return history.';
    END IF;
    RETURN NEW;
END $$;

CREATE FUNCTION brickvault.receive_finished_shipment() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    item brickvault.current_project_outputs%ROWTYPE;
    stock_revision integer;
    request uuid:=gen_random_uuid();
BEGIN
    IF current_setting('transaction_isolation') NOT IN ('read committed','read uncommitted') THEN
        RAISE check_violation USING CONSTRAINT='finished_custody_stale';
    END IF;
    PERFORM pg_advisory_xact_lock(471139,65);
    PERFORM pg_advisory_xact_lock(471139,66);
    PERFORM 1 FROM brickvault.project_outputs WHERE command_id=NEW.finished_position_id FOR UPDATE;
    SELECT * INTO item FROM brickvault.current_project_outputs WHERE command_id=NEW.finished_position_id;
    IF NOT FOUND OR NOT EXISTS (
          SELECT FROM brickvault.finished_shipments s
          WHERE s.pack_id=NEW.finished_pack_id AND s.position_id=item.command_id AND s.order_id=NEW.order_id
            AND s.parcel_id=NEW.parcel_id AND s.inventory_id=NEW.inventory_id)
       OR EXISTS (SELECT FROM brickvault.finished_returns WHERE position_id=item.command_id)
       OR (NEW.finished_contents IS NULL)<>(item.set_contents IS NULL)
       OR NEW.order_revision<>(SELECT max(revision) FROM brickvault.sim_order_revisions WHERE order_id=NEW.order_id)
       OR NEW.revision<>1+(SELECT max(revision) FROM brickvault.fulfillment_events WHERE order_id=NEW.order_id)
       OR greatest(item.inspection_version,item.revision)=2147483647
    THEN RAISE check_violation USING CONSTRAINT='finished_custody_stale'; END IF;

    SELECT revision INTO stock_revision FROM brickvault.catalog WHERE id=item.catalog_id FOR SHARE;
    IF NOT FOUND OR NOT EXISTS (SELECT FROM brickvault.finished_return_identities
          WHERE position_id=item.command_id AND current_revision=stock_revision)
    THEN RAISE check_violation USING CONSTRAINT='finished_custody_catalog'; END IF;
    NEW.bin_code:=brickvault.confirm_location_label(NEW.destination_location_id,NEW.bin_code,true,'finished_return_destination');
    PERFORM brickvault.lock_location_capacity_fences(ARRAY[NEW.destination_location_id]);
    PERFORM 1 FROM brickvault.bin_lock_policy_fence WHERE singleton FOR SHARE;
    IF NOT FOUND OR NOT brickvault.bin_allows_part(NEW.destination_location_id,item.catalog_id,stock_revision) THEN
        RAISE check_violation USING CONSTRAINT='bin_lock_conflict';
    END IF;
    PERFORM brickvault.check_location_capacity(NEW.destination_location_id,1,0);
    PERFORM brickvault.check_opening_project_transfer_storage(NEW.destination_location_id,item.catalog_id,item.catalog_revision,1,stock_revision);
    NEW.item_name:=item.catalog->>'name';
    NEW.recorded_at:=clock_timestamp();
    INSERT INTO brickvault.sim_inventory_reconciliation_requests(id,inventory_id) VALUES(request,NEW.inventory_id);
    INSERT INTO brickvault.finished_returns(id,pack_id,position_id,order_id,location_id,source_location_id,revision,
        inspection_version,review_id,request_id,received_at)
    VALUES(NEW.id,NEW.finished_pack_id,item.command_id,NEW.order_id,NEW.destination_location_id,item.location_id,item.revision+1,
        item.inspection_version,gen_random_uuid(),request,NEW.recorded_at);
    RETURN NEW;
END $$;
CREATE TRIGGER receive_finished_shipment BEFORE INSERT ON brickvault.fulfillment_events
    FOR EACH ROW WHEN (NEW.kind='finished-return') EXECUTE FUNCTION brickvault.receive_finished_shipment();

CREATE FUNCTION brickvault.require_finished_receipt() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM brickvault.finished_returns r
        JOIN brickvault.project_output_inspections i ON i.command_id=r.review_id
        JOIN brickvault.commands c ON c.command_id=NEW.command_id
        JOIN brickvault.audit a ON a.command_id=c.command_id
        WHERE r.id=NEW.id AND c.entity_id=NEW.id AND c.kind='fulfillment-custody' AND c.revision=NEW.revision
          AND i.position_id=r.position_id AND i.stock_revision=r.revision AND i.location_id=r.location_id
          AND i.location_code=NEW.bin_code AND i.version=r.inspection_version+1
          AND i.discrepancy_id=i.command_id AND i.review_required AND i.counted_quantity=1
          AND i.recorded_at>=r.received_at AND i.assessment=CASE WHEN NEW.observed_condition='damaged'
               THEN 'damaged' ELSE 'uncertain' END
    ) THEN RAISE check_violation USING CONSTRAINT='finished_return_review_required'; END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER require_finished_receipt AFTER INSERT ON brickvault.fulfillment_events
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.kind='finished-return')
    EXECUTE FUNCTION brickvault.require_finished_receipt();
REVOKE ALL ON FUNCTION brickvault.receive_finished_shipment(),brickvault.require_finished_receipt() FROM PUBLIC;

-- The target lot belonged to the finished binding, never to an ordinary
-- receipt. Observation is separate from inspection, publication and refund.
CREATE VIEW brickvault.finished_return_observations AS
SELECT f.id,CASE WHEN last_read.status IS NULL THEN 'awaiting-read'
    WHEN last_read.status<>'complete' THEN 'read-unverified'
    WHEN last_read.target_status='missing' THEN 'missing'
    WHEN last_read.target_status<>'observed' OR last_read.target_status IS NULL THEN 'read-unverified'
    WHEN last_read.lot->>'quantity'='0' THEN 'observed-zero'
    ELSE 'review-listing' END AS state
FROM brickvault.finished_returns f
JOIN brickvault.sim_inventory_reconciliation_requests original ON original.id=f.request_id
LEFT JOIN LATERAL (
    SELECT o.status,o.target_status,o.lots->0 AS lot
    FROM brickvault.sim_inventory_reconciliation_requests r
    LEFT JOIN brickvault.sim_inventory_reconciliation_outcomes o ON o.request_id=r.id
    WHERE r.inventory_id=original.inventory_id AND r.sequence_no>=original.sequence_no
    ORDER BY r.sequence_no DESC LIMIT 1
) last_read ON true;
REVOKE ALL ON brickvault.finished_return_observations FROM PUBLIC,bv_worker;
GRANT SELECT ON brickvault.finished_return_observations TO bv_api;
