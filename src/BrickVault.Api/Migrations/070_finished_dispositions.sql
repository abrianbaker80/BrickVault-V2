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
     'storage-policy','storage-item','storage-bin','build-project','project-checkout','project-return','project-use','finished-transfer','finished-inspection','finished-disposition'));


-- These events move one finished unit between physical custody and a posted
-- loss. Material inputs remain consumed, even while the output is absent.
CREATE TABLE brickvault.project_output_dispositions (
    command_id uuid PRIMARY KEY REFERENCES brickvault.audit(command_id) DEFERRABLE INITIALLY DEFERRED,
    position_id uuid NOT NULL REFERENCES brickvault.project_outputs(command_id),
    revision integer NOT NULL,
    inspection_version integer NOT NULL,
    action text NOT NULL,
    reference_id uuid NOT NULL UNIQUE,
    source_location_id uuid NOT NULL REFERENCES brickvault.locations(id),
    source_location_code text NOT NULL,
    destination_location_id uuid NOT NULL REFERENCES brickvault.locations(id),
    destination_location_code text NOT NULL,
    assessment text NOT NULL,
    observed_contents smallint,
    reason text NOT NULL,
    recorded_at timestamptz NOT NULL,
    state text NOT NULL,
    loss_id uuid NOT NULL REFERENCES brickvault.project_output_dispositions(command_id),
    CONSTRAINT finished_disposition_position_revision UNIQUE(position_id,revision),
    CONSTRAINT finished_disposition_invalid CHECK (
        revision>=2 AND inspection_version>0
        AND length(source_location_code) BETWEEN 1 AND 48 AND length(destination_location_code) BETWEEN 1 AND 48
        AND length(reason) BETWEEN 1 AND 240 AND reason !~ '^[[:space:]]|[[:space:]]$|[[:cntrl:]]'
        AND observed_contents BETWEEN 0 AND 3
        AND (action='recover' OR (source_location_id=destination_location_id AND source_location_code=destination_location_code))
        AND ((action='loss' AND assessment='missing' AND state='lost' AND loss_id=command_id)
          OR (action='recover' AND assessment IN ('match','damaged','uncertain') AND state IN ('available','quarantined'))
          OR (action='release' AND assessment='match' AND state='available'))
    )
);

-- The most recent stock event determines the location and revision. A loss
-- retains the last confirmed location for lookup, without occupying a bin.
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
    FROM brickvault.project_output_transfers m WHERE m.position_id=o.command_id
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
FROM brickvault.current_project_outputs o WHERE o.disposition_state IS DISTINCT FROM 'lost';


-- Serialize with both pre-existing journals. Before permitting either kind of
-- write the current state must have been read under the immutable output lock.
CREATE FUNCTION brickvault.check_finished_custody() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE custody text;
BEGIN
    PERFORM 1 FROM brickvault.project_outputs WHERE command_id=NEW.position_id FOR UPDATE;
    SELECT disposition_state INTO custody FROM brickvault.current_project_outputs WHERE command_id=NEW.position_id;
    IF TG_TABLE_NAME='project_output_transfers' AND custody IN ('lost','quarantined') THEN
        RAISE check_violation USING CONSTRAINT='finished_transfer_review_required';
    ELSIF custody='lost' THEN
        RAISE check_violation USING CONSTRAINT='finished_inspection_stale';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER check_finished_custody BEFORE INSERT ON brickvault.project_output_transfers
    FOR EACH ROW EXECUTE FUNCTION brickvault.check_finished_custody();
CREATE TRIGGER check_finished_custody BEFORE INSERT ON brickvault.project_output_inspections
    FOR EACH ROW EXECUTE FUNCTION brickvault.check_finished_custody();

CREATE FUNCTION brickvault.guard_finished_disposition() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    item brickvault.current_project_outputs%ROWTYPE;
    saleable boolean;
BEGIN
    IF current_setting('transaction_isolation') NOT IN ('read committed','read uncommitted') THEN
        RAISE check_violation USING CONSTRAINT='finished_disposition_stale';
    END IF;
    PERFORM 1 FROM brickvault.project_outputs WHERE command_id=NEW.position_id FOR UPDATE;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='finished_disposition_stale'; END IF;
    SELECT * INTO STRICT item FROM brickvault.current_project_outputs WHERE command_id=NEW.position_id;
    IF NEW.revision::bigint IS DISTINCT FROM item.revision::bigint+1
       OR NEW.inspection_version IS DISTINCT FROM item.inspection_version
       OR NEW.source_location_id IS DISTINCT FROM item.location_id THEN
        RAISE check_violation USING CONSTRAINT='finished_disposition_stale';
    END IF;
    IF (NEW.observed_contents IS NOT NULL) IS DISTINCT FROM
       (item.set_contents IS NOT NULL AND NEW.assessment='match') THEN
        RAISE check_violation USING CONSTRAINT='finished_disposition_invalid';
    END IF;
    saleable:=NEW.assessment='match' AND NEW.observed_contents IS NOT DISTINCT FROM item.set_contents;
    IF NEW.action='loss' THEN
        IF item.disposition_state='lost' OR NOT item.review_required OR NOT EXISTS (
            SELECT FROM brickvault.project_output_inspections
            WHERE command_id=NEW.reference_id AND position_id=NEW.position_id AND version=item.inspection_version
              AND stock_revision=item.revision AND counted_quantity=0 AND assessment='missing' AND review_required
        ) THEN RAISE check_violation USING CONSTRAINT='finished_disposition_stale'; END IF;
        NEW.state:='lost';
        NEW.loss_id:=NEW.command_id;
    ELSIF NEW.action IN ('recover','release') THEN
        IF item.disposition_id IS DISTINCT FROM NEW.reference_id OR item.review_required
           OR item.disposition_state IS DISTINCT FROM (CASE NEW.action WHEN 'recover' THEN 'lost' ELSE 'quarantined' END) THEN
            RAISE check_violation USING CONSTRAINT='finished_disposition_stale';
        END IF;
        IF NEW.action='release' AND NOT saleable THEN
            RAISE check_violation USING CONSTRAINT='finished_disposition_invalid';
        END IF;
        NEW.state:=CASE WHEN saleable THEN 'available' ELSE 'quarantined' END;
        NEW.loss_id:=item.loss_id;
    ELSE
        RAISE check_violation USING CONSTRAINT='finished_disposition_invalid';
    END IF;

    PERFORM 1 FROM brickvault.catalog WHERE id=item.catalog_id FOR SHARE;
    PERFORM 1 FROM brickvault.locations
        WHERE id IN (NEW.source_location_id,NEW.destination_location_id) ORDER BY id FOR SHARE;
    PERFORM brickvault.confirm_location_label(NEW.source_location_id,NEW.source_location_code,false,'finished_disposition_label');
    PERFORM brickvault.confirm_location_label(NEW.destination_location_id,NEW.destination_location_code,
        NEW.action='recover','finished_disposition_label');
    PERFORM brickvault.lock_location_capacity_fences(ARRAY[NEW.source_location_id,NEW.destination_location_id]);
    -- Only recovery brings a unit into a bin. An in-place inspection
    -- must still allow a unit to leave a retired or newly locked shelf.
    IF NEW.action='recover' THEN
        PERFORM 1 FROM brickvault.bin_lock_policy_fence WHERE singleton FOR SHARE;
        IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='bin_lock_policy_stale'; END IF;
        IF NOT brickvault.bin_allows_part(NEW.destination_location_id,item.catalog_id,item.catalog_revision) THEN
            RAISE check_violation USING CONSTRAINT='bin_lock_conflict';
        END IF;
        PERFORM brickvault.check_location_capacity(NEW.destination_location_id,1,0);
        PERFORM brickvault.check_finished_transfer_storage(NEW.destination_location_id,item.catalog_id,item.catalog_revision,1);
    END IF;
    NEW.recorded_at:=clock_timestamp();
    RETURN NEW;
END $$;

CREATE TRIGGER guard_finished_disposition BEFORE INSERT ON brickvault.project_output_dispositions
    FOR EACH ROW EXECUTE FUNCTION brickvault.guard_finished_disposition();
CREATE CONSTRAINT TRIGGER check_finished_disposition_contents AFTER INSERT ON brickvault.project_output_dispositions
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.action='recover')
    EXECUTE FUNCTION brickvault.check_finished_transfer_contents();

CREATE FUNCTION brickvault.require_finished_disposition() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM brickvault.project_output_dispositions m
        JOIN brickvault.commands c USING(command_id) JOIN brickvault.audit a USING(command_id)
        JOIN brickvault.jobs j USING(command_id)
        WHERE m.command_id=NEW.command_id AND c.kind='finished-disposition' AND c.entity_id=m.position_id
          AND c.revision=m.revision AND j.kind='record-receiving' AND j.payload_version=1
    ) THEN RAISE check_violation USING CONSTRAINT='finished_disposition_receipt'; END IF;
    RETURN NULL;
END $$;

CREATE FUNCTION brickvault.protect_finished_disposition() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF TG_TABLE_NAME='audit' THEN
        IF NOT EXISTS (SELECT FROM brickvault.project_output_dispositions WHERE command_id=OLD.command_id) THEN RETURN NEW; END IF;
    END IF;
    RAISE check_violation USING CONSTRAINT='immutable_finished_disposition';
END $$;
CREATE CONSTRAINT TRIGGER require_finished_disposition AFTER INSERT ON brickvault.project_output_dispositions
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION brickvault.require_finished_disposition();
CREATE CONSTRAINT TRIGGER require_finished_disposition_event AFTER INSERT ON brickvault.commands
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.kind='finished-disposition')
    EXECUTE FUNCTION brickvault.require_finished_disposition();
CREATE TRIGGER protect_finished_disposition BEFORE UPDATE OR DELETE ON brickvault.project_output_dispositions
    FOR EACH ROW EXECUTE FUNCTION brickvault.protect_finished_disposition();
CREATE TRIGGER protect_finished_disposition_history BEFORE TRUNCATE ON brickvault.project_output_dispositions
    FOR EACH STATEMENT EXECUTE FUNCTION brickvault.protect_finished_disposition();
CREATE TRIGGER protect_finished_disposition_command BEFORE UPDATE ON brickvault.commands
    FOR EACH ROW WHEN (OLD.kind='finished-disposition' OR NEW.kind='finished-disposition')
    EXECUTE FUNCTION brickvault.protect_finished_disposition();
CREATE TRIGGER protect_finished_disposition_audit BEFORE UPDATE ON brickvault.audit
    FOR EACH ROW EXECUTE FUNCTION brickvault.protect_finished_disposition();


REVOKE ALL ON brickvault.project_output_dispositions FROM PUBLIC,bv_api,bv_worker;
GRANT SELECT,INSERT ON brickvault.project_output_dispositions TO bv_api;
REVOKE ALL ON FUNCTION brickvault.check_finished_custody(),brickvault.guard_finished_disposition(),
    brickvault.require_finished_disposition(),brickvault.protect_finished_disposition() FROM PUBLIC,bv_api,bv_worker;
