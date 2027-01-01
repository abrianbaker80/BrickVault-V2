-- A build has one physical identity even when many receipts supplied it.
-- Use the order's existing custody version, receipt and retry journal. The
-- original placement FK is exclusively for ordinary receipt positions.
ALTER TABLE brickvault.fulfillment_events
    DROP CONSTRAINT fulfillment_events_kind_check,
    ADD COLUMN finished_position_id uuid REFERENCES brickvault.project_outputs(command_id),
    ADD COLUMN finished_demand_id uuid REFERENCES brickvault.sim_customer_demand_events(id),
    ADD COLUMN finished_pick_id uuid REFERENCES brickvault.fulfillment_events(id),
    ADD COLUMN finished_contents smallint,
    ADD CONSTRAINT fulfillment_events_kind_check CHECK(kind IN
        ('pick','short','substitution','pack','handoff','cancel','recover','return','inspect','finished-pick','finished-restore')),
    ADD CONSTRAINT finished_custody_fields CHECK (CASE WHEN kind IN ('finished-pick','finished-restore') THEN
        finished_position_id IS NOT NULL AND finished_demand_id IS NOT NULL AND inventory_id IS NOT NULL
        AND position_id IS NULL AND parcel_id IS NULL AND destination_location_id IS NULL AND basis_mode IS NULL
        AND observed_condition IS NOT NULL AND observed_condition IN ('N','U')
        AND bin_code IS NOT NULL AND tote_code IS NOT NULL AND length(tote_code) BETWEEN 1 AND 64
        AND btrim(tote_code)=tote_code AND tote_code !~ '[[:cntrl:]]'
        AND CASE WHEN kind='finished-pick' THEN finished_pick_id IS NULL
            ELSE finished_pick_id IS NOT NULL AND coalesce(btrim(reason),'')<>'' AND coalesce(btrim(evidence),'')<>'' END
        ELSE num_nonnulls(finished_position_id,finished_demand_id,finished_pick_id,finished_contents)=0 END);
CREATE UNIQUE INDEX finished_pick_return_once ON brickvault.fulfillment_events(finished_pick_id)
    WHERE finished_pick_id IS NOT NULL;
CREATE INDEX finished_pick_by_position ON brickvault.fulfillment_events(finished_position_id)
    WHERE kind='finished-pick';

CREATE VIEW brickvault.finished_totes AS
SELECT e.id AS pick_id,e.order_id,e.inventory_id,e.finished_position_id AS position_id,e.tote_code
FROM brickvault.fulfillment_events e
WHERE e.kind='finished-pick' AND NOT EXISTS (
    SELECT FROM brickvault.fulfillment_events r WHERE r.finished_pick_id=e.id);
GRANT SELECT ON brickvault.finished_totes TO bv_api;

-- The collector needs only the order and lot, never tote labels.
CREATE VIEW brickvault.picked_finished_claims AS
SELECT order_id,inventory_id FROM brickvault.finished_totes;
GRANT SELECT ON brickvault.picked_finished_claims TO bv_worker;
GRANT EXECUTE ON FUNCTION brickvault.lock_finished_order_sources(bigint[]) TO bv_api;
GRANT INSERT(finished_binding_id,finished_reserved) ON brickvault.sim_customer_demand_events TO bv_api;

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
FROM brickvault.current_project_outputs o WHERE o.disposition_state IS DISTINCT FROM 'lost'
    AND NOT EXISTS (SELECT FROM brickvault.finished_totes t WHERE t.position_id=o.command_id)
UNION ALL
SELECT 'opening-project',h.hold_id,h.project_location_id,h.catalog_id,h.catalog_revision,h.checked_out
FROM brickvault.project_opening_custody h;

CREATE OR REPLACE FUNCTION brickvault.pick_tote_conflict(customer_order bigint, tote text, opening boolean)
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT EXISTS (
        SELECT FROM (
            SELECT order_id,tote_code,false AS from_opening FROM brickvault.fulfillment_balances
            WHERE state IN ('picked','packed','recovery')
            UNION ALL
            SELECT order_id,tote_code,false FROM brickvault.finished_totes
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

CREATE OR REPLACE VIEW brickvault.fulfillment_line_obligations AS
SELECT d.order_id,d.inventory_id,d.required_quantity,
    CASE WHEN d.finished_reserved THEN 'review' ELSE d.state END AS state,
    CASE WHEN d.finished_reserved THEN coalesce(d.reason,
        CASE WHEN EXISTS (SELECT FROM brickvault.picked_finished_claims t
            WHERE t.order_id=d.order_id AND t.inventory_id=d.inventory_id)
        THEN 'finished_pack_required' ELSE 'finished_pick_required' END) ELSE d.reason END AS reason,
    (coalesce(a.allocated,0)+d.finished_reserved::integer)::integer AS allocated,
    greatest(0,d.protected_quantity-coalesce(a.allocated,0)-d.finished_reserved::integer-coalesce(p.covered_quantity,0))::integer AS shortfall
FROM brickvault.current_customer_demands d
LEFT JOIN LATERAL (SELECT sum(quantity) allocated FROM brickvault.sim_customer_demand_allocations WHERE event_id=d.id) a ON true
LEFT JOIN brickvault.fulfillment_line_progress p ON p.order_id=d.order_id AND p.inventory_id=d.inventory_id;

-- Demand and physical custody serialize in the same order as receipt picks.
-- The cancellation event can release a claim only after its physical return.
CREATE FUNCTION brickvault.protect_finished_tote() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF TG_TABLE_NAME='sim_customer_demand_events' THEN
        IF EXISTS (SELECT FROM brickvault.finished_totes WHERE order_id=NEW.order_id AND inventory_id=NEW.inventory_id) THEN
            RAISE check_violation USING CONSTRAINT='finished_tote_occupied';
        END IF;
    ELSE
        PERFORM 1 FROM brickvault.project_outputs WHERE command_id=NEW.position_id FOR UPDATE;
        IF EXISTS (SELECT FROM brickvault.finished_totes WHERE position_id=NEW.position_id) THEN
            RAISE check_violation USING CONSTRAINT='finished_tote_occupied';
        END IF;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER protect_finished_tote_claim BEFORE INSERT ON brickvault.sim_customer_demand_events
    FOR EACH ROW WHEN (NEW.state='cancelled') EXECUTE FUNCTION brickvault.protect_finished_tote();
CREATE TRIGGER protect_finished_tote_inspection BEFORE INSERT ON brickvault.project_output_inspections
    FOR EACH ROW EXECUTE FUNCTION brickvault.protect_finished_tote();
CREATE TRIGGER protect_finished_tote_disposition BEFORE INSERT ON brickvault.project_output_dispositions
    FOR EACH ROW EXECUTE FUNCTION brickvault.protect_finished_tote();

CREATE FUNCTION brickvault.guard_finished_custody() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    item brickvault.current_project_outputs%ROWTYPE;
    demand brickvault.current_customer_demands%ROWTYPE;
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

    PERFORM 1 FROM brickvault.catalog WHERE id=item.catalog_id AND revision=item.catalog_revision FOR SHARE;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='finished_custody_catalog'; END IF;
    PERFORM 1 FROM brickvault.locations WHERE id=item.location_id AND code=NEW.bin_code FOR SHARE;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='finished_custody_stale'; END IF;
    PERFORM brickvault.confirm_location_label(item.location_id,NEW.bin_code,restoring,'finished_custody_stale');
    PERFORM brickvault.lock_location_capacity_fences(ARRAY[item.location_id]);
    IF restoring THEN
        PERFORM 1 FROM brickvault.bin_lock_policy_fence WHERE singleton FOR SHARE;
        IF NOT FOUND OR NOT brickvault.bin_allows_part(item.location_id,item.catalog_id,item.catalog_revision) THEN
            RAISE check_violation USING CONSTRAINT='bin_lock_conflict';
        END IF;
        PERFORM brickvault.check_location_capacity(item.location_id,1,0);
        PERFORM brickvault.check_finished_transfer_storage(item.location_id,item.catalog_id,item.catalog_revision,1);
    END IF;
    NEW.item_name:=item.catalog->>'name';
    NEW.recorded_at:=clock_timestamp();
    RETURN NEW;
END $$;
CREATE TRIGGER guard_finished_custody BEFORE INSERT ON brickvault.fulfillment_events
    FOR EACH ROW WHEN (NEW.kind IN ('finished-pick','finished-restore')) EXECUTE FUNCTION brickvault.guard_finished_custody();

CREATE FUNCTION brickvault.require_finished_custody_receipt() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT EXISTS (SELECT FROM brickvault.commands c JOIN brickvault.audit a USING(command_id)
        WHERE c.command_id=NEW.command_id AND c.entity_id=NEW.id AND c.kind='fulfillment-custody' AND c.revision=NEW.revision)
    THEN RAISE check_violation USING CONSTRAINT='finished_custody_receipt'; END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER require_finished_custody_receipt AFTER INSERT ON brickvault.fulfillment_events
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.kind IN ('finished-pick','finished-restore'))
    EXECUTE FUNCTION brickvault.require_finished_custody_receipt();
REVOKE ALL ON FUNCTION brickvault.protect_finished_tote(),brickvault.guard_finished_custody(),
    brickvault.require_finished_custody_receipt() FROM PUBLIC;
