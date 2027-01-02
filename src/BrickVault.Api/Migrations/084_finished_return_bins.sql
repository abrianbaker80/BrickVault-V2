-- Returning a loose, inspected unit to a different registered bin is one
-- custody event. Under the same unit lock it is also the next stock revision.
-- Ordinary returns to the original bin retain their existing stock revision.
ALTER TABLE brickvault.fulfillment_events
    ADD COLUMN finished_return_revision integer,
    ADD COLUMN finished_return_source_id uuid REFERENCES brickvault.locations(id),
    ADD COLUMN finished_return_inspection integer,
    ADD CONSTRAINT finished_return_fields CHECK (CASE
        WHEN kind='finished-restore' AND destination_location_id IS NOT NULL THEN
            finished_return_revision IS NOT NULL AND finished_return_revision>=2
            AND finished_return_inspection IS NOT NULL AND finished_return_inspection>=0
            AND finished_return_source_id IS NOT NULL AND finished_return_source_id<>destination_location_id
        ELSE num_nonnulls(finished_return_source_id,finished_return_revision,finished_return_inspection)=0 END),
    DROP CONSTRAINT finished_custody_fields,
    ADD CONSTRAINT finished_custody_fields CHECK (CASE WHEN kind IN
        ('finished-pick','finished-restore','finished-pack','finished-unpack') THEN
        finished_position_id IS NOT NULL AND finished_demand_id IS NOT NULL AND inventory_id IS NOT NULL
        AND position_id IS NULL AND (kind='finished-restore' OR destination_location_id IS NULL) AND basis_mode IS NULL
        AND observed_condition IS NOT NULL AND observed_condition IN ('N','U')
        AND bin_code IS NOT NULL AND tote_code IS NOT NULL AND length(tote_code) BETWEEN 1 AND 64
        AND btrim(tote_code)=tote_code AND tote_code !~ '[[:cntrl:]]'
        AND (parcel_id IS NOT NULL)=(kind IN ('finished-pack','finished-unpack'))
        AND (finished_pack_id IS NOT NULL)=(kind='finished-unpack')
        AND (finished_pick_id IS NULL)=(kind='finished-pick')
        AND (kind NOT IN ('finished-restore','finished-unpack') OR coalesce(btrim(reason),'')<>'')
        AND (kind<>'finished-restore' OR coalesce(btrim(evidence),'')<>'')
        ELSE num_nonnulls(finished_position_id,finished_demand_id,finished_pick_id,finished_contents,finished_pack_id)=0 END);
CREATE UNIQUE INDEX finished_return_stock_revision ON brickvault.fulfillment_events
    (finished_position_id,finished_return_revision) WHERE finished_return_revision IS NOT NULL;

-- The verified pick holds the source label. Keep tote, buyer and inspection
-- notes private to the order. Stock readers use the same movement projection
-- for both the current bin and the full history, including recency of proof.
CREATE VIEW brickvault.finished_stock_moves AS
SELECT command_id,position_id,revision,source_location_id,source_location_code,
       destination_location_id,destination_location_code,reason,recorded_at,inspection_version
FROM brickvault.project_output_transfers
UNION ALL
SELECT r.command_id,r.finished_position_id,r.finished_return_revision,r.finished_return_source_id,p.bin_code,
       r.destination_location_id,r.bin_code,'Inspected return from an order tote',r.recorded_at,r.finished_return_inspection
FROM brickvault.fulfillment_events r JOIN brickvault.fulfillment_events p ON p.id=r.finished_pick_id
WHERE r.finished_return_revision IS NOT NULL;
REVOKE ALL ON brickvault.finished_stock_moves FROM PUBLIC,bv_worker;
GRANT SELECT ON brickvault.finished_stock_moves TO bv_api;

CREATE OR REPLACE VIEW brickvault.current_project_outputs AS
SELECT o.command_id,o.catalog_id,o.catalog_revision,o.catalog,
       CASE WHEN d.revision>coalesce(t.revision,1) THEN d.destination_location_id
            ELSE coalesce(t.destination_location_id,o.location_id) END AS location_id,
       CASE WHEN d.revision>coalesce(t.revision,1) THEN d.destination_location_code
            ELSE coalesce(t.destination_location_code,o.location_code) END AS location_code,
       o.set_contents,greatest(1,t.revision,d.revision) AS revision,
       coalesce(i.version,0) AS inspection_version,
       coalesce(i.review_required AND i.stock_revision=greatest(1,t.revision,d.revision),false) AS review_required,
       i.counted_quantity,i.stock_revision AS inspection_stock_revision,
       CASE WHEN i.assessment='match' AND i.observed_contents IS DISTINCT FROM o.set_contents
            THEN 'contents-differ' ELSE i.assessment END AS assessment,
       d.state AS disposition_state,d.revision AS disposition_revision,d.command_id AS disposition_id,d.loss_id
FROM brickvault.project_outputs o
LEFT JOIN LATERAL (
    SELECT m.destination_location_id,m.destination_location_code,m.revision
    FROM brickvault.finished_stock_moves m WHERE m.position_id=o.command_id
    ORDER BY m.revision DESC LIMIT 1
) t ON true
LEFT JOIN LATERAL (
    SELECT n.version,n.review_required,n.counted_quantity,n.stock_revision,n.assessment,n.observed_contents
    FROM brickvault.project_output_inspections n WHERE n.position_id=o.command_id
    ORDER BY n.version DESC LIMIT 1
) i ON true
LEFT JOIN LATERAL (
    SELECT e.state,e.revision,e.command_id,e.loss_id,e.destination_location_id,e.destination_location_code
    FROM brickvault.project_output_dispositions e WHERE e.position_id=o.command_id
    ORDER BY e.revision DESC LIMIT 1
) d ON true;

-- A sweep from before a return to a new bin cannot certify the new location.
CREATE OR REPLACE FUNCTION brickvault.guard_finished_ownership() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    item brickvault.current_project_outputs%ROWTYPE;
    draft brickvault.current_finished_drafts%ROWTYPE;
    prior brickvault.current_finished_ownership%ROWTYPE;
    seen brickvault.sim_inventory_lots%ROWTYPE;
    observed timestamptz;
BEGIN
    IF current_setting('transaction_isolation') NOT IN ('read committed','read uncommitted') THEN
        RAISE check_violation USING CONSTRAINT='finished_ownership_conflict';
    END IF;
    PERFORM pg_advisory_xact_lock(471139,65);
    PERFORM pg_advisory_xact_lock(471139,66);
    PERFORM pg_advisory_xact_lock(471139,63);
    PERFORM 1 FROM brickvault.project_outputs WHERE command_id=NEW.position_id FOR UPDATE;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='finished_ownership_conflict'; END IF;
    SELECT * INTO STRICT item FROM brickvault.current_project_outputs WHERE command_id=NEW.position_id;
    SELECT * INTO draft FROM brickvault.current_finished_drafts WHERE position_id=NEW.position_id;
    SELECT * INTO prior FROM brickvault.current_finished_ownership WHERE position_id=NEW.position_id;
    IF NEW.version::bigint<>coalesce(prior.version::bigint,0)+1 OR draft.active IS DISTINCT FROM true
       OR (NEW.offer_id,NEW.draft_version,NEW.stock_revision,NEW.inspection_version,NEW.location_id,NEW.set_contents)
          IS DISTINCT FROM (draft.offer_id,draft.version,item.revision,item.inspection_version,item.location_id,item.set_contents)
       OR item.review_required OR item.disposition_state IN ('lost','quarantined') OR draft.currency<>'USD'
       OR brickvault.finished_buyer_review(NEW.inventory_id)
       OR EXISTS (SELECT FROM brickvault.opening_stock_scopes WHERE listing=NEW.inventory_id::text)
       OR EXISTS (SELECT FROM brickvault.sim_lot_bindings WHERE inventory_id=NEW.inventory_id)
       OR EXISTS (SELECT FROM brickvault.finished_ownership_events
                  WHERE inventory_id=NEW.inventory_id AND offer_id<>NEW.offer_id) THEN
        RAISE check_violation USING CONSTRAINT='finished_ownership_conflict';
    END IF;
    IF (NEW.action='bind' AND prior.action='bind')
       OR (NEW.action='retire' AND (prior.action,prior.offer_id,prior.inventory_id,prior.description)
            IS DISTINCT FROM ('bind'::text,NEW.offer_id,NEW.inventory_id,NEW.description)) THEN
        RAISE check_violation USING CONSTRAINT='finished_ownership_conflict';
    END IF;
    PERFORM 1 FROM brickvault.catalog c
        WHERE c.id=item.catalog_id AND (NEW.action='retire' OR
              (c.revision=item.catalog_revision AND c.integration_eligible)) FOR SHARE;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='finished_ownership_conflict'; END IF;
    PERFORM brickvault.confirm_location_label(item.location_id,NEW.location_code,true,'finished_ownership_label');

    SELECT started_at INTO observed FROM brickvault.sim_inventory_sweeps
        WHERE id=NEW.sweep_id AND id=(SELECT id FROM brickvault.sim_inventory_sweeps ORDER BY sequence_no DESC LIMIT 1);
    IF observed IS NULL OR observed<=greatest(draft.recorded_at,prior.recorded_at,
        (SELECT recorded_at FROM brickvault.finished_stock_moves WHERE position_id=NEW.position_id AND revision=item.revision),
        (SELECT recorded_at FROM brickvault.project_output_inspections WHERE position_id=NEW.position_id AND version=item.inspection_version),
        (SELECT recorded_at FROM brickvault.project_output_dispositions WHERE command_id=item.disposition_id))
        OR 2<>(SELECT count(*) FROM brickvault.sim_inventory_scopes WHERE sweep_id=NEW.sweep_id AND status='read') THEN
        RAISE check_violation USING CONSTRAINT='finished_ownership_conflict';
    END IF;
    SELECT * INTO seen FROM brickvault.sim_inventory_lots WHERE sweep_id=NEW.sweep_id AND inventory_id=NEW.inventory_id;
    IF NOT FOUND OR seen.quantity<>1 OR seen.scope<>(CASE WHEN NEW.action='bind' THEN 'Y' ELSE 'S' END)
       OR NEW.description<>seen.description OR seen.unit_price::numeric*100 IS DISTINCT FROM draft.unit_price_minor::numeric
       OR item.catalog->>'variant' IS NOT NULL
       OR (seen.item_number,seen.item_type,seen.condition,seen.completeness,seen.color_id)
          IS DISTINCT FROM (item.catalog->>'itemNumber',upper(replace(replace(item.catalog->>'itemType','minifigure','minifig'),'-','_')),
              CASE item.catalog->>'condition' WHEN 'used' THEN 'U' WHEN 'new' THEN 'N' END,
              CASE item.catalog->>'completeness' WHEN 'complete' THEN 'C' WHEN 'incomplete' THEN 'B' END,
              CASE WHEN item.catalog->>'colorState'='known' THEN (item.catalog->>'colorId')::integer
                   WHEN item.catalog->>'itemType'='set' AND item.catalog->>'colorState'='not-applicable' THEN 0 END) THEN
        RAISE check_violation USING CONSTRAINT='finished_ownership_conflict';
    END IF;
    NEW.recorded_at:=clock_timestamp();
    IF NEW.recorded_at<=observed THEN RAISE check_violation USING CONSTRAINT='finished_ownership_conflict'; END IF;
    RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION brickvault.guard_finished_custody() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    item brickvault.current_project_outputs%ROWTYPE;
    demand brickvault.current_customer_demands%ROWTYPE;
    lock_revision integer;
    target uuid;
    restoring boolean := NEW.kind='finished-restore';
BEGIN
    IF current_setting('transaction_isolation') NOT IN ('read committed','read uncommitted') THEN
        RAISE check_violation USING CONSTRAINT='finished_custody_stale';
    END IF;
    PERFORM pg_advisory_xact_lock(471139,65);
    PERFORM pg_advisory_xact_lock(471139,66);
    PERFORM 1 FROM brickvault.project_outputs WHERE command_id=NEW.finished_position_id FOR UPDATE;
    SELECT * INTO STRICT item FROM brickvault.current_project_outputs WHERE command_id=NEW.finished_position_id;
    SELECT * INTO demand FROM brickvault.current_customer_demands
        WHERE order_id=NEW.order_id AND inventory_id=NEW.inventory_id;
    IF NOT FOUND OR demand.id<>NEW.finished_demand_id OR NOT demand.finished_reserved
       OR NOT EXISTS (SELECT FROM brickvault.finished_order_sources WHERE binding_id=demand.finished_binding_id
            AND position_id=item.command_id AND usable)
       OR NEW.order_revision<>(SELECT max(revision) FROM brickvault.sim_order_revisions WHERE order_id=NEW.order_id)
       OR NEW.revision<>1+coalesce((SELECT max(revision) FROM brickvault.fulfillment_events WHERE order_id=NEW.order_id),0)
       OR NEW.finished_contents IS DISTINCT FROM item.set_contents
       OR NEW.observed_condition IS DISTINCT FROM (CASE item.catalog->>'condition' WHEN 'used' THEN 'U' WHEN 'new' THEN 'N' END)
    THEN RAISE check_violation USING CONSTRAINT='finished_custody_stale'; END IF;
    IF restoring THEN
        IF NOT EXISTS (SELECT FROM brickvault.finished_totes WHERE pick_id=NEW.finished_pick_id
            AND order_id=NEW.order_id AND inventory_id=NEW.inventory_id AND position_id=item.command_id AND tote_code=NEW.tote_code)
        THEN RAISE check_violation USING CONSTRAINT='finished_custody_stale'; END IF;
    ELSIF demand.state<>'active' OR demand.revision<>NEW.order_revision
        OR EXISTS (SELECT FROM brickvault.finished_totes WHERE position_id=item.command_id)
        OR brickvault.pick_tote_conflict(NEW.order_id,NEW.tote_code,false)
    THEN RAISE check_violation USING CONSTRAINT='finished_tote_occupied'; END IF;

    SELECT revision INTO lock_revision FROM brickvault.catalog WHERE id=item.catalog_id FOR SHARE;
    IF NOT FOUND OR NOT EXISTS (SELECT FROM brickvault.finished_return_identities
        WHERE position_id=item.command_id AND current_revision=lock_revision)
    THEN RAISE check_violation USING CONSTRAINT='finished_custody_catalog'; END IF;
    target:=coalesce(NEW.destination_location_id,item.location_id);
    IF NEW.destination_location_id IS NOT NULL THEN
        IF NOT restoring OR target=item.location_id OR item.revision=2147483647 THEN
            RAISE check_violation USING CONSTRAINT='finished_return_destination';
        END IF;
        NEW.finished_return_source_id:=item.location_id;
        NEW.finished_return_revision:=item.revision+1;
        NEW.finished_return_inspection:=item.inspection_version;
        NEW.bin_code:=brickvault.confirm_location_label(target,NEW.bin_code,true,'finished_return_destination');
    ELSE
        PERFORM 1 FROM brickvault.locations WHERE id=target AND code=NEW.bin_code FOR SHARE;
        IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='finished_custody_stale'; END IF;
        PERFORM brickvault.confirm_location_label(target,NEW.bin_code,true,'finished_custody_stale');
    END IF;
    -- A picked unit is absent from all bins. Only the destination gains stock.
    PERFORM brickvault.lock_location_capacity_fences(ARRAY[target]);
    IF restoring THEN
        PERFORM 1 FROM brickvault.bin_lock_policy_fence WHERE singleton FOR SHARE;
        IF NOT FOUND OR NOT brickvault.bin_allows_part(target,item.catalog_id,lock_revision) THEN
            RAISE check_violation USING CONSTRAINT='bin_lock_conflict';
        END IF;
        PERFORM brickvault.check_location_capacity(target,1,0);
        PERFORM brickvault.check_opening_project_transfer_storage(target,item.catalog_id,item.catalog_revision,1,lock_revision);
    END IF;
    NEW.item_name:=item.catalog->>'name';
    NEW.recorded_at:=clock_timestamp();
    RETURN NEW;
END $$;
