-- A damaged unit or a confirmed set with differing contents can leave the
-- tote only with a new, linked inspection of that same unit in the return bin.
-- The return event carries the observed contents, including for damaged sets.
ALTER TABLE brickvault.fulfillment_events
    ADD COLUMN finished_review_id uuid UNIQUE REFERENCES brickvault.project_output_inspections(command_id)
        DEFERRABLE INITIALLY DEFERRED,
    ADD CONSTRAINT finished_return_review_kind CHECK (finished_review_id IS NULL OR kind='finished-restore'),
    DROP CONSTRAINT finished_custody_fields,
    ADD CONSTRAINT finished_custody_fields CHECK (CASE WHEN kind IN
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
       OR (NEW.finished_contents IS NULL)<>(item.set_contents IS NULL)
       OR NEW.finished_contents NOT BETWEEN 0 AND 3
       OR (NEW.observed_condition IS DISTINCT FROM (CASE item.catalog->>'condition' WHEN 'used' THEN 'U' WHEN 'new' THEN 'N' END)
           AND NEW.observed_condition IS DISTINCT FROM 'damaged')
       OR (NEW.finished_review_id IS NOT NULL) IS DISTINCT FROM
           (NEW.observed_condition='damaged' OR NEW.finished_contents IS DISTINCT FROM item.set_contents)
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

CREATE FUNCTION brickvault.require_finished_return_review() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM brickvault.project_output_inspections i
        JOIN brickvault.current_project_outputs o ON o.command_id=i.position_id
        WHERE i.command_id=NEW.finished_review_id AND i.position_id=NEW.finished_position_id
          AND i.recorded_at>=NEW.recorded_at AND i.discrepancy_id=i.command_id
          AND i.version=o.inspection_version AND i.stock_revision=o.revision
          AND i.location_id=o.location_id AND i.location_code=NEW.bin_code
          AND i.counted_quantity=1 AND i.review_required AND o.review_required
          AND CASE WHEN NEW.observed_condition='damaged' THEN i.assessment='damaged'
              ELSE i.assessment='match' AND i.observed_contents=NEW.finished_contents END
    ) THEN RAISE check_violation USING CONSTRAINT='finished_return_review_required'; END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER require_finished_return_review AFTER INSERT ON brickvault.fulfillment_events
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.finished_review_id IS NOT NULL)
    EXECUTE FUNCTION brickvault.require_finished_return_review();

-- Retain the affected buyer through follow-up counts. The collector only
-- needs order and lot, never the physical bin or inspection evidence.
CREATE VIEW brickvault.open_finished_return_reviews AS
SELECT e.order_id,e.inventory_id
FROM brickvault.fulfillment_events e
JOIN brickvault.current_project_outputs o ON o.command_id=e.finished_position_id
JOIN brickvault.project_output_inspections i ON i.position_id=o.command_id AND i.version=o.inspection_version
WHERE e.finished_review_id=i.discrepancy_id AND o.review_required;
REVOKE ALL ON brickvault.open_finished_return_reviews FROM PUBLIC;
GRANT SELECT ON brickvault.open_finished_return_reviews TO bv_worker,bv_api;

CREATE FUNCTION brickvault.protect_finished_return_review() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF EXISTS (SELECT FROM brickvault.open_finished_return_reviews
               WHERE order_id=NEW.order_id AND inventory_id=NEW.inventory_id) THEN
        RAISE check_violation USING CONSTRAINT='finished_return_review_required';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER protect_finished_return_review BEFORE INSERT ON brickvault.sim_customer_demand_events
    FOR EACH ROW WHEN (NEW.state='cancelled') EXECUTE FUNCTION brickvault.protect_finished_return_review();
REVOKE ALL ON FUNCTION brickvault.protect_finished_return_review(),brickvault.require_finished_return_review()
    FROM PUBLIC,bv_api,bv_worker;

CREATE OR REPLACE VIEW brickvault.fulfillment_line_obligations AS
SELECT d.order_id,d.inventory_id,d.required_quantity,
    CASE WHEN d.finished_reserved THEN 'review' ELSE d.state END AS state,
    CASE WHEN d.finished_reserved AND EXISTS (
        SELECT FROM brickvault.open_finished_return_reviews r WHERE r.order_id=d.order_id AND r.inventory_id=d.inventory_id)
        THEN 'finished_inspection_required'
        WHEN d.finished_reserved AND d.reason='finished_restore_required' AND NOT EXISTS (
            SELECT FROM brickvault.picked_finished_claims t WHERE t.order_id=d.order_id AND t.inventory_id=d.inventory_id)
        THEN 'finished_order_recheck_required'
        WHEN d.finished_reserved THEN coalesce(d.reason,
        CASE WHEN EXISTS (SELECT FROM brickvault.finished_packed_units p
            WHERE p.order_id=d.order_id AND p.inventory_id=d.inventory_id) THEN 'finished_handoff_required'
        WHEN EXISTS (SELECT FROM brickvault.picked_finished_claims t
            WHERE t.order_id=d.order_id AND t.inventory_id=d.inventory_id)
        THEN 'finished_pack_required' ELSE 'finished_pick_required' END) ELSE d.reason END AS reason,
    (coalesce(a.allocated,0)+d.finished_reserved::integer)::integer AS allocated,
    greatest(0,d.protected_quantity-coalesce(a.allocated,0)-d.finished_reserved::integer-coalesce(p.covered_quantity,0))::integer AS shortfall
FROM brickvault.current_customer_demands d
LEFT JOIN LATERAL (SELECT sum(quantity) allocated FROM brickvault.sim_customer_demand_allocations WHERE event_id=d.id) a ON true
LEFT JOIN brickvault.fulfillment_line_progress p ON p.order_id=d.order_id AND p.inventory_id=d.inventory_id;
