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
     'storage-policy','storage-item','storage-bin','build-project','project-checkout','project-return','project-use','finished-transfer','finished-inspection'));

-- Inspection versions describe observations of one finished position. They do
-- not advance its movement revision, free bin space or spend its material basis.
CREATE TABLE brickvault.project_output_inspections (
    command_id uuid PRIMARY KEY REFERENCES brickvault.audit(command_id) DEFERRABLE INITIALLY DEFERRED,
    position_id uuid NOT NULL REFERENCES brickvault.project_outputs(command_id),
    version integer NOT NULL,
    stock_revision integer NOT NULL,
    location_id uuid NOT NULL REFERENCES brickvault.locations(id),
    location_code text NOT NULL,
    location_revision integer NOT NULL,
    counted_quantity integer NOT NULL,
    assessment text NOT NULL,
    observed_contents smallint,
    reason text NOT NULL,
    closed_review boolean NOT NULL,
    review_required boolean NOT NULL,
    discrepancy_id uuid REFERENCES brickvault.project_output_inspections(command_id),
    recorded_at timestamptz NOT NULL,
    CONSTRAINT finished_inspection_position_version UNIQUE(position_id,version),
    CONSTRAINT finished_inspection_invalid CHECK (
        version>0 AND stock_revision>0 AND location_revision>0 AND length(location_code) BETWEEN 1 AND 48
        AND length(reason) BETWEEN 1 AND 240 AND reason !~ '^[[:space:]]|[[:space:]]$|[[:cntrl:]]'
        AND counted_quantity BETWEEN 0 AND 1000000 AND observed_contents BETWEEN 0 AND 3
        AND CASE counted_quantity WHEN 0 THEN assessment='missing'
            WHEN 1 THEN assessment IN ('match','damaged','mismatch','uncertain')
            ELSE assessment='extra' END
    ),
    CONSTRAINT finished_inspection_review_link CHECK (
        (NOT closed_review OR NOT review_required)
        AND (closed_review OR review_required)=(discrepancy_id IS NOT NULL)
    )
);

ALTER TABLE brickvault.project_output_transfers ADD COLUMN inspection_version integer NOT NULL DEFAULT 0
    CONSTRAINT finished_transfer_inspection_version CHECK (inspection_version>=0);

CREATE OR REPLACE VIEW brickvault.current_project_outputs AS
SELECT o.command_id,o.catalog_id,o.catalog_revision,o.catalog,
       coalesce(t.destination_location_id,o.location_id) AS location_id,
       coalesce(t.destination_location_code,o.location_code) AS location_code,
       o.set_contents,coalesce(t.revision,1) AS revision,
       coalesce(i.version,0) AS inspection_version,coalesce(i.review_required,false) AS review_required,
       i.counted_quantity,i.stock_revision AS inspection_stock_revision,
       CASE WHEN i.assessment='match' AND i.observed_contents IS DISTINCT FROM o.set_contents
            THEN 'contents-differ' ELSE i.assessment END AS assessment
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
) i ON true;

CREATE FUNCTION brickvault.guard_finished_inspection() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    item brickvault.current_project_outputs%ROWTYPE;
    open_discrepancy uuid;
    clean boolean;
BEGIN
    -- The movement and inspection journals share an immutable origin row.
    -- Read committed sees the other writer's event after waiting for its lock.
    IF current_setting('transaction_isolation') NOT IN ('read committed','read uncommitted') THEN
        RAISE check_violation USING CONSTRAINT='finished_inspection_stale';
    END IF;
    PERFORM 1 FROM brickvault.project_outputs WHERE command_id=NEW.position_id FOR UPDATE;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='finished_inspection_stale'; END IF;
    SELECT * INTO STRICT item FROM brickvault.current_project_outputs WHERE command_id=NEW.position_id;
    IF NEW.version::bigint IS DISTINCT FROM item.inspection_version::bigint+1
       OR NEW.stock_revision IS DISTINCT FROM item.revision OR NEW.location_id IS DISTINCT FROM item.location_id THEN
        RAISE check_violation USING CONSTRAINT='finished_inspection_stale';
    END IF;

    -- An archived bin may still contain this unit. Retain the actual scan,
    -- and read its location revision while the label's bin lock is held.
    PERFORM brickvault.confirm_location_label(NEW.location_id,NEW.location_code,false,'finished_inspection_label');
    SELECT revision INTO STRICT NEW.location_revision FROM brickvault.locations WHERE id=NEW.location_id;
    NEW.recorded_at:=clock_timestamp();
    IF (NEW.observed_contents IS NOT NULL) IS DISTINCT FROM
        (item.set_contents IS NOT NULL AND NEW.counted_quantity=1 AND NEW.assessment='match') THEN
        RAISE check_violation USING CONSTRAINT='finished_inspection_invalid';
    END IF;
    clean:=NEW.counted_quantity=1 AND NEW.assessment='match' AND NEW.observed_contents IS NOT DISTINCT FROM item.set_contents;
    IF NEW.closed_review AND (NOT clean OR NOT item.review_required) THEN
        RAISE check_violation USING CONSTRAINT='finished_inspection_close';
    END IF;

    IF item.review_required THEN
        SELECT discrepancy_id INTO STRICT open_discrepancy FROM brickvault.project_output_inspections
        WHERE position_id=NEW.position_id AND version=item.inspection_version;
    END IF;
    NEW.review_required:=(item.review_required OR NOT clean) AND NOT NEW.closed_review;
    NEW.discrepancy_id:=CASE WHEN item.review_required THEN open_discrepancy WHEN NOT clean THEN NEW.command_id END;
    RETURN NEW;
END $$;

CREATE FUNCTION brickvault.check_finished_transfer_inspection() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    current_version integer;
    needs_review boolean;
BEGIN
    IF current_setting('transaction_isolation') NOT IN ('read committed','read uncommitted') THEN
        RAISE check_violation USING CONSTRAINT='finished_transfer_inspection_stale';
    END IF;
    PERFORM 1 FROM brickvault.project_outputs WHERE command_id=NEW.position_id FOR UPDATE;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='finished_transfer_stale'; END IF;
    SELECT inspection_version,review_required INTO STRICT current_version,needs_review
    FROM brickvault.current_project_outputs WHERE command_id=NEW.position_id;
    IF needs_review THEN RAISE check_violation USING CONSTRAINT='finished_transfer_review_required'; END IF;
    IF NEW.inspection_version IS DISTINCT FROM current_version THEN
        RAISE check_violation USING CONSTRAINT='finished_transfer_inspection_stale';
    END IF;
    RETURN NEW;
END $$;

CREATE FUNCTION brickvault.require_finished_inspection() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM brickvault.project_output_inspections i
        JOIN brickvault.commands c USING(command_id) JOIN brickvault.audit a USING(command_id)
        JOIN brickvault.jobs j USING(command_id)
        WHERE i.command_id=NEW.command_id AND c.kind='finished-inspection' AND c.entity_id=i.position_id
          AND c.revision=i.version AND j.kind='record-receiving' AND j.payload_version=1
    ) THEN RAISE check_violation USING CONSTRAINT='finished_inspection_receipt'; END IF;
    RETURN NULL;
END $$;

CREATE FUNCTION brickvault.protect_finished_inspection() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF TG_TABLE_NAME='audit' THEN
        IF NOT EXISTS (SELECT FROM brickvault.project_output_inspections WHERE command_id=OLD.command_id) THEN RETURN NEW; END IF;
    END IF;
    RAISE check_violation USING CONSTRAINT='immutable_finished_inspection';
END $$;

CREATE TRIGGER guard_finished_inspection BEFORE INSERT ON brickvault.project_output_inspections
    FOR EACH ROW EXECUTE FUNCTION brickvault.guard_finished_inspection();
CREATE TRIGGER check_finished_transfer_inspection BEFORE INSERT ON brickvault.project_output_transfers
    FOR EACH ROW EXECUTE FUNCTION brickvault.check_finished_transfer_inspection();
CREATE CONSTRAINT TRIGGER require_finished_inspection AFTER INSERT ON brickvault.project_output_inspections
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION brickvault.require_finished_inspection();
CREATE CONSTRAINT TRIGGER require_finished_inspection_event AFTER INSERT ON brickvault.commands
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.kind='finished-inspection')
    EXECUTE FUNCTION brickvault.require_finished_inspection();
CREATE TRIGGER protect_finished_inspection BEFORE UPDATE OR DELETE ON brickvault.project_output_inspections
    FOR EACH ROW EXECUTE FUNCTION brickvault.protect_finished_inspection();
CREATE TRIGGER protect_finished_inspection_history BEFORE TRUNCATE ON brickvault.project_output_inspections
    FOR EACH STATEMENT EXECUTE FUNCTION brickvault.protect_finished_inspection();
CREATE TRIGGER protect_finished_inspection_command BEFORE UPDATE ON brickvault.commands
    FOR EACH ROW WHEN (OLD.kind='finished-inspection' OR NEW.kind='finished-inspection')
    EXECUTE FUNCTION brickvault.protect_finished_inspection();
CREATE TRIGGER protect_finished_inspection_audit BEFORE UPDATE ON brickvault.audit
    FOR EACH ROW EXECUTE FUNCTION brickvault.protect_finished_inspection();

REVOKE ALL ON brickvault.project_output_inspections FROM PUBLIC,bv_api,bv_worker;
GRANT SELECT,INSERT ON brickvault.project_output_inspections TO bv_api;
REVOKE ALL ON FUNCTION brickvault.guard_finished_inspection(),brickvault.check_finished_transfer_inspection(),
    brickvault.require_finished_inspection(),brickvault.protect_finished_inspection() FROM PUBLIC,bv_api,bv_worker;
