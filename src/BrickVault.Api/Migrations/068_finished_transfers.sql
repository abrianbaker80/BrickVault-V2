ALTER TABLE brickvault.commands DROP CONSTRAINT commands_kind_check;
ALTER TABLE brickvault.commands ADD CONSTRAINT commands_kind_check CHECK (kind IN
    ('catalog','location','purchase','delivery','putaway','offer','transfer','count','hold','hold-release',
     'stock-loss','recount','offer-withdrawal','quarantine','quarantine-release','shortage-closure','stock-loss-recovery',
     'part-out','part-out-output','location-label','location-archive','location-capacity','set-inspection',
     'pooled-offer-unapplied','invoice-component','sim-lot-bind','sim-lot-retire','sim-order-lot-resolve',
     'fulfillment-custody','fulfillment-address','fulfillment-document','fulfillment-postage','fulfillment-dispatch',
     'fulfillment-closure','fulfillment-refund','financial-settlement','financial-invoice-allocation','financial-invoice-allocation-closed',
     'intake-unit-weight','catalog-visual-color','catalog-visual-image','bin-lock-policy','bin-lock','figure-repair','figure-input',
     'fulfillment-opening-pick','fulfillment-opening-pack','fulfillment-opening-handoff',
     'opening-count','opening-count-close','fulfillment-opening-reservation',
     'storage-policy','storage-item','storage-bin','build-project','project-checkout','project-return','project-use','finished-transfer'));

-- A move changes the bin of one finished unit. Its durable stock identity,
-- posted catalog and material slots still belong to the original build.
CREATE TABLE brickvault.project_output_transfers (
    command_id uuid PRIMARY KEY REFERENCES brickvault.audit(command_id) DEFERRABLE INITIALLY DEFERRED,
    position_id uuid NOT NULL REFERENCES brickvault.project_outputs(command_id),
    revision integer NOT NULL,
    source_location_id uuid NOT NULL REFERENCES brickvault.locations(id),
    source_location_code text NOT NULL,
    destination_location_id uuid NOT NULL REFERENCES brickvault.locations(id),
    destination_location_code text NOT NULL,
    reason text NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT finished_transfer_invalid CHECK (revision>=2 AND source_location_id<>destination_location_id
        AND length(source_location_code) BETWEEN 1 AND 48 AND length(destination_location_code) BETWEEN 1 AND 48
        AND length(reason) BETWEEN 1 AND 240 AND btrim(reason)<>'' AND reason !~ '[[:cntrl:]]'),
    CONSTRAINT finished_transfer_position_revision UNIQUE (position_id,revision)
);

-- The latest event supplies the current witnessed label. The original output
-- retains the label and bin inspected at assembly, including after a move back.
CREATE VIEW brickvault.current_project_outputs AS
SELECT o.command_id,o.catalog_id,o.catalog_revision,o.catalog,
       coalesce(t.destination_location_id,o.location_id) AS location_id,
       coalesce(t.destination_location_code,o.location_code) AS location_code,
       o.set_contents,coalesce(t.revision,1) AS revision
FROM brickvault.project_outputs o
LEFT JOIN LATERAL (
    SELECT m.destination_location_id,m.destination_location_code,m.revision
    FROM brickvault.project_output_transfers m WHERE m.position_id=o.command_id
    ORDER BY m.revision DESC LIMIT 1
) t ON true;

CREATE OR REPLACE VIEW brickvault.physical_stock_positions AS
SELECT 'receipt'::text AS origin,id AS position_id,location_id,catalog_id,catalog_revision,quantity
FROM brickvault.current_placement_stock WHERE quantity>0
UNION ALL
SELECT 'opening',s.position_id,s.location_id,s.catalog_id,s.catalog_revision,
       (s.quantity-coalesce(t.units,0))::integer
FROM brickvault.opening_stock_scopes s LEFT JOIN (
    SELECT run_id,position_id,sum(quantity) AS units FROM brickvault.opening_pick_balances
    GROUP BY run_id,position_id
) t USING (run_id,position_id)
WHERE s.quantity>coalesce(t.units,0)
UNION ALL
SELECT 'project-output',o.command_id,o.location_id,o.catalog_id,o.catalog_revision,1
FROM brickvault.current_project_outputs o;

CREATE FUNCTION brickvault.check_finished_transfer_storage(bin uuid,item uuid,recorded integer,incoming integer) RETURNS void
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    IF (EXISTS (SELECT FROM brickvault.storage_bins) OR EXISTS (SELECT FROM brickvault.storage_policies))
       AND NOT EXISTS (SELECT FROM brickvault.storage_candidates(item,recorded,incoming,bin) c WHERE c.allowed) THEN
        RAISE check_violation USING CONSTRAINT='storage_fit_conflict';
    END IF;
END $$;

CREATE FUNCTION brickvault.guard_finished_transfer() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    item brickvault.current_project_outputs%ROWTYPE;
BEGIN
    -- The output row is immutable; this lock serializes all writers for a
    -- single unit. The unique stock revision also protects older snapshots.
    PERFORM 1 FROM brickvault.project_outputs WHERE command_id=NEW.position_id FOR UPDATE;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='finished_transfer_stale'; END IF;
    SELECT * INTO STRICT item FROM brickvault.current_project_outputs WHERE command_id=NEW.position_id;
    IF item.location_id IS DISTINCT FROM NEW.source_location_id OR NEW.revision::bigint IS DISTINCT FROM item.revision::bigint+1 THEN
        RAISE check_violation USING CONSTRAINT='finished_transfer_stale';
    END IF;
    IF NEW.source_location_id=NEW.destination_location_id THEN
        RAISE check_violation USING CONSTRAINT='finished_transfer_invalid';
    END IF;

    PERFORM 1 FROM brickvault.catalog WHERE id=item.catalog_id FOR SHARE;
    -- As for other incoming stock, take both location locks before checking
    -- labels and capacity. An archived source may still contain physical stock.
    PERFORM 1 FROM brickvault.locations
        WHERE id IN (NEW.source_location_id,NEW.destination_location_id) ORDER BY id FOR SHARE;
    PERFORM brickvault.confirm_location_label(NEW.source_location_id,NEW.source_location_code,false,'finished_transfer_label');
    PERFORM brickvault.confirm_location_label(NEW.destination_location_id,NEW.destination_location_code,true,'finished_transfer_label');
    PERFORM brickvault.lock_location_capacity_fences(ARRAY[NEW.source_location_id,NEW.destination_location_id]);
    PERFORM 1 FROM brickvault.bin_lock_policy_fence WHERE singleton FOR SHARE;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='bin_lock_policy_stale'; END IF;
    IF NOT brickvault.bin_allows_part(NEW.destination_location_id,item.catalog_id,item.catalog_revision) THEN
        RAISE check_violation USING CONSTRAINT='bin_lock_conflict';
    END IF;
    PERFORM brickvault.check_location_capacity(NEW.destination_location_id,1,0);
    -- Check the actual arrival under the fences, even when the same transaction
    -- records more than one move. The new item is not in the destination yet.
    PERFORM brickvault.check_finished_transfer_storage(NEW.destination_location_id,item.catalog_id,item.catalog_revision,1);
    NEW.recorded_at:=clock_timestamp();
    RETURN NEW;
END $$;

-- Match the storage checks on placements and assembly outputs: the current
-- destination must also permit the committed mix and measured contents.
CREATE FUNCTION brickvault.check_finished_transfer_contents() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    item brickvault.current_project_outputs%ROWTYPE;
BEGIN
    SELECT * INTO item FROM brickvault.current_project_outputs WHERE command_id=NEW.position_id;
    IF item.revision=NEW.revision THEN
        PERFORM brickvault.check_finished_transfer_storage(item.location_id,item.catalog_id,item.catalog_revision,0);
    END IF;
    RETURN NULL;
END $$;

CREATE FUNCTION brickvault.require_finished_transfer() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM brickvault.project_output_transfers m
        JOIN brickvault.commands c USING(command_id) JOIN brickvault.audit a USING(command_id)
        JOIN brickvault.jobs j USING(command_id)
        WHERE m.command_id=NEW.command_id AND c.kind='finished-transfer' AND c.entity_id=m.position_id
          AND c.revision=m.revision AND j.kind='record-receiving' AND j.payload_version=1
    ) THEN RAISE check_violation USING CONSTRAINT='finished_transfer_receipt'; END IF;
    RETURN NULL;
END $$;

CREATE FUNCTION brickvault.protect_finished_transfer() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF TG_TABLE_NAME='audit' THEN
        IF NOT EXISTS (SELECT FROM brickvault.project_output_transfers WHERE command_id=OLD.command_id) THEN RETURN NEW; END IF;
    END IF;
    RAISE check_violation USING CONSTRAINT='immutable_finished_transfer';
END $$;
CREATE TRIGGER guard_finished_transfer BEFORE INSERT ON brickvault.project_output_transfers
    FOR EACH ROW EXECUTE FUNCTION brickvault.guard_finished_transfer();
CREATE CONSTRAINT TRIGGER check_finished_transfer_contents AFTER INSERT ON brickvault.project_output_transfers
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION brickvault.check_finished_transfer_contents();
CREATE CONSTRAINT TRIGGER require_finished_transfer AFTER INSERT ON brickvault.project_output_transfers
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION brickvault.require_finished_transfer();
CREATE CONSTRAINT TRIGGER require_finished_transfer_event AFTER INSERT ON brickvault.commands
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.kind='finished-transfer')
    EXECUTE FUNCTION brickvault.require_finished_transfer();
CREATE TRIGGER protect_finished_transfer BEFORE UPDATE OR DELETE ON brickvault.project_output_transfers
    FOR EACH ROW EXECUTE FUNCTION brickvault.protect_finished_transfer();
CREATE TRIGGER protect_finished_transfer_history BEFORE TRUNCATE ON brickvault.project_output_transfers
    FOR EACH STATEMENT EXECUTE FUNCTION brickvault.protect_finished_transfer();
CREATE TRIGGER protect_finished_transfer_command BEFORE UPDATE ON brickvault.commands
    FOR EACH ROW WHEN (OLD.kind='finished-transfer' OR NEW.kind='finished-transfer')
    EXECUTE FUNCTION brickvault.protect_finished_transfer();
CREATE TRIGGER protect_finished_transfer_audit BEFORE UPDATE ON brickvault.audit
    FOR EACH ROW EXECUTE FUNCTION brickvault.protect_finished_transfer();

REVOKE ALL ON brickvault.project_output_transfers,brickvault.current_project_outputs FROM PUBLIC,bv_api,bv_worker;
GRANT SELECT,INSERT ON brickvault.project_output_transfers TO bv_api;
GRANT SELECT ON brickvault.current_project_outputs TO bv_api;
REVOKE ALL ON FUNCTION brickvault.check_finished_transfer_storage(uuid,uuid,integer,integer),
    brickvault.check_finished_transfer_contents(),brickvault.guard_finished_transfer(),brickvault.require_finished_transfer(),
    brickvault.protect_finished_transfer() FROM PUBLIC,bv_api,bv_worker;
