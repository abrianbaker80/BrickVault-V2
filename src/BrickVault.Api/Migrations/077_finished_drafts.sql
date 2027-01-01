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
     'storage-policy','storage-item','storage-bin','build-project','project-checkout','project-return','project-use','finished-transfer','finished-inspection','finished-disposition','project-opening-link','project-opening-reservation','finished-draft'));

-- Finished drafts are local decisions about one identified unit. They have
-- their own revision and do not create receipt backing or provider work.
CREATE TABLE brickvault.finished_draft_events (
    command_id uuid PRIMARY KEY REFERENCES brickvault.audit(command_id) DEFERRABLE INITIALLY DEFERRED,
    position_id uuid NOT NULL REFERENCES brickvault.project_outputs(command_id),
    version integer NOT NULL,
    action text NOT NULL,
    offer_id uuid NOT NULL REFERENCES brickvault.finished_draft_events(command_id),
    stock_revision integer NOT NULL,
    inspection_version integer NOT NULL,
    location_id uuid NOT NULL REFERENCES brickvault.locations(id),
    location_code text NOT NULL,
    catalog_id uuid NOT NULL REFERENCES brickvault.catalog(id),
    catalog_revision integer NOT NULL,
    set_contents smallint,
    currency text NOT NULL,
    unit_price_minor integer NOT NULL,
    reason text NOT NULL,
    recorded_at timestamptz NOT NULL,
    CONSTRAINT finished_draft_position_version UNIQUE(position_id,version),
    CONSTRAINT finished_draft_invalid CHECK (
        version>0 AND stock_revision>0 AND inspection_version>=0 AND catalog_revision>0
        AND length(location_code) BETWEEN 1 AND 48 AND set_contents BETWEEN 0 AND 3
        AND currency COLLATE "C" ~ '^[A-Z]{3}$' AND unit_price_minor BETWEEN 1 AND 100000000
        AND length(reason) BETWEEN 1 AND 240 AND reason !~ '^[[:space:]]|[[:space:]]$|[[:cntrl:]]'
        AND ((action='create' AND offer_id=command_id)
          OR (action IN ('withdraw','loss') AND version>1 AND offer_id<>command_id)))
);

CREATE VIEW brickvault.current_finished_drafts AS
SELECT DISTINCT ON (position_id) e.*,e.action='create' AS active
FROM brickvault.finished_draft_events e ORDER BY position_id,version DESC;

ALTER TABLE brickvault.project_output_dispositions
    ADD COLUMN reduced_offer_id uuid REFERENCES brickvault.finished_draft_events(command_id),
    ADD COLUMN reduced_draft_version integer,
    ADD CONSTRAINT finished_draft_reduction CHECK (
        (reduced_offer_id IS NULL AND reduced_draft_version IS NULL) OR
        (action='loss' AND reduced_offer_id IS NOT NULL AND reduced_draft_version BETWEEN 1 AND 2147483646
            AND reduced_draft_version IS NOT NULL));

CREATE FUNCTION brickvault.guard_finished_draft_event() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    item brickvault.current_project_outputs%ROWTYPE;
    prior brickvault.current_finished_drafts%ROWTYPE;
    reduction brickvault.project_output_dispositions%ROWTYPE;
BEGIN
    IF current_setting('transaction_isolation') NOT IN ('read committed','read uncommitted') THEN
        RAISE check_violation USING CONSTRAINT='finished_draft_stale';
    END IF;
    PERFORM 1 FROM brickvault.project_outputs WHERE command_id=NEW.position_id FOR UPDATE;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='finished_draft_stale'; END IF;
    SELECT * INTO STRICT item FROM brickvault.current_project_outputs WHERE command_id=NEW.position_id;
    SELECT * INTO prior FROM brickvault.current_finished_drafts WHERE position_id=NEW.position_id;
    IF NEW.version::bigint IS DISTINCT FROM coalesce(prior.version::bigint,0)+1
       OR (NEW.location_id,NEW.inspection_version,NEW.catalog_id,NEW.catalog_revision,NEW.set_contents)
          IS DISTINCT FROM (item.location_id,item.inspection_version,item.catalog_id,item.catalog_revision,item.set_contents) THEN
        RAISE check_violation USING CONSTRAINT='finished_draft_stale';
    END IF;

    IF NEW.action='create' THEN
        IF prior.active IS TRUE THEN RAISE check_violation USING CONSTRAINT='finished_draft_conflict'; END IF;
        IF NEW.stock_revision IS DISTINCT FROM item.revision THEN
            RAISE check_violation USING CONSTRAINT='finished_draft_stale';
        END IF;
        IF item.review_required OR item.disposition_state IN ('lost','quarantined') THEN
            RAISE check_violation USING CONSTRAINT='finished_draft_conflict';
        END IF;
        PERFORM 1 FROM brickvault.catalog c
            WHERE (c.id,c.revision)=(item.catalog_id,item.catalog_revision) AND c.integration_eligible FOR SHARE;
        IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='finished_draft_stale'; END IF;
        PERFORM brickvault.confirm_location_label(item.location_id,NEW.location_code,true,'finished_draft_label');
    ELSIF NEW.action IN ('withdraw','loss') THEN
        IF prior.active IS DISTINCT FROM true THEN RAISE check_violation USING CONSTRAINT='finished_draft_conflict'; END IF;
        IF (NEW.offer_id,NEW.currency,NEW.unit_price_minor) IS DISTINCT FROM (prior.offer_id,prior.currency,prior.unit_price_minor) THEN
            RAISE check_violation USING CONSTRAINT='finished_draft_stale';
        END IF;
        IF NEW.action='withdraw' THEN
            IF NEW.stock_revision IS DISTINCT FROM item.revision THEN
                RAISE check_violation USING CONSTRAINT='finished_draft_stale';
            END IF;
            -- Review, archive and catalog changes must not strand the draft.
            PERFORM brickvault.confirm_location_label(item.location_id,NEW.location_code,false,'finished_draft_label');
        ELSE
            SELECT * INTO reduction FROM brickvault.project_output_dispositions d
            WHERE d.command_id=NEW.command_id AND d.xmin=pg_current_xact_id()::xid
              AND d.position_id=NEW.position_id AND d.action='loss'
              AND (d.reduced_offer_id,d.reduced_draft_version)=(prior.offer_id,prior.version);
            IF NOT FOUND OR item.disposition_id IS DISTINCT FROM NEW.command_id
               OR (NEW.stock_revision,NEW.location_code,NEW.reason)
                    IS DISTINCT FROM (reduction.revision-1,reduction.source_location_code,reduction.reason) THEN
                RAISE check_violation USING CONSTRAINT='finished_draft_reduction';
            END IF;
            NEW.recorded_at:=reduction.recorded_at;
            RETURN NEW;
        END IF;
    ELSE
        RAISE check_violation USING CONSTRAINT='finished_draft_invalid';
    END IF;
    NEW.recorded_at:=clock_timestamp();
    RETURN NEW;
END $$;
CREATE TRIGGER guard_finished_draft_event BEFORE INSERT ON brickvault.finished_draft_events
    FOR EACH ROW EXECUTE FUNCTION brickvault.guard_finished_draft_event();

CREATE FUNCTION brickvault.guard_finished_draft_reduction() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    prior brickvault.current_finished_drafts%ROWTYPE;
BEGIN
    -- Drafts, loss, inspection and transfers share this same output lock.
    IF NEW.action='loss' THEN
        PERFORM 1 FROM brickvault.project_outputs WHERE command_id=NEW.position_id FOR UPDATE;
        SELECT * INTO prior FROM brickvault.current_finished_drafts WHERE position_id=NEW.position_id;
        IF prior.active IS TRUE THEN
            IF prior.version=2147483647 OR (NEW.reduced_offer_id,NEW.reduced_draft_version) IS DISTINCT FROM (prior.offer_id,prior.version)
            THEN RAISE check_violation USING CONSTRAINT='finished_draft_reduction'; END IF;
            RETURN NEW;
        END IF;
    END IF;
    IF NEW.reduced_offer_id IS NOT NULL OR NEW.reduced_draft_version IS NOT NULL THEN
        RAISE check_violation USING CONSTRAINT='finished_draft_reduction';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER guard_finished_draft_reduction BEFORE INSERT ON brickvault.project_output_dispositions
    FOR EACH ROW EXECUTE FUNCTION brickvault.guard_finished_draft_reduction();

CREATE FUNCTION brickvault.append_finished_draft_reduction() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    INSERT INTO brickvault.finished_draft_events(command_id,position_id,version,action,offer_id,stock_revision,
        inspection_version,location_id,location_code,catalog_id,catalog_revision,set_contents,currency,unit_price_minor,reason)
    SELECT NEW.command_id,NEW.position_id,d.version+1,'loss',d.offer_id,NEW.revision-1,
        NEW.inspection_version,NEW.source_location_id,NEW.source_location_code,
        d.catalog_id,d.catalog_revision,d.set_contents,d.currency,d.unit_price_minor,NEW.reason
    FROM brickvault.current_finished_drafts d WHERE d.position_id=NEW.position_id AND d.active
        AND (d.offer_id,d.version)=(NEW.reduced_offer_id,NEW.reduced_draft_version);
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='finished_draft_reduction'; END IF;
    RETURN NULL;
END $$;
CREATE TRIGGER append_finished_draft_reduction AFTER INSERT ON brickvault.project_output_dispositions
    FOR EACH ROW WHEN (NEW.reduced_offer_id IS NOT NULL) EXECUTE FUNCTION brickvault.append_finished_draft_reduction();

CREATE FUNCTION brickvault.require_finished_draft_receipt() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM brickvault.finished_draft_events e
        JOIN brickvault.commands c USING(command_id) JOIN brickvault.audit a USING(command_id)
        WHERE e.command_id=NEW.command_id AND c.entity_id=e.position_id AND (
            (e.action IN ('create','withdraw') AND c.kind='finished-draft' AND c.revision=e.version
             AND NOT EXISTS (SELECT FROM brickvault.jobs j WHERE j.command_id=e.command_id))
            OR (e.action='loss' AND c.kind='finished-disposition' AND c.revision=e.stock_revision::bigint+1
                AND EXISTS (SELECT FROM brickvault.project_output_dispositions d
                    WHERE d.command_id=e.command_id AND d.action='loss'
                      AND (d.position_id,d.revision,d.reduced_offer_id,d.reduced_draft_version)
                          =(e.position_id,c.revision,e.offer_id,e.version-1))))
    ) THEN RAISE check_violation USING CONSTRAINT='finished_draft_receipt'; END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER require_finished_draft_receipt AFTER INSERT ON brickvault.finished_draft_events
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION brickvault.require_finished_draft_receipt();
CREATE CONSTRAINT TRIGGER require_finished_draft_event AFTER INSERT ON brickvault.commands
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.kind='finished-draft') EXECUTE FUNCTION brickvault.require_finished_draft_receipt();
CREATE CONSTRAINT TRIGGER require_finished_draft_reduction AFTER INSERT ON brickvault.project_output_dispositions
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.reduced_offer_id IS NOT NULL) EXECUTE FUNCTION brickvault.require_finished_draft_receipt();

CREATE FUNCTION brickvault.protect_finished_draft_event() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF TG_TABLE_NAME='audit' THEN
        IF NOT EXISTS (SELECT FROM brickvault.finished_draft_events WHERE command_id=OLD.command_id) THEN RETURN NEW; END IF;
    END IF;
    RAISE check_violation USING CONSTRAINT='immutable_finished_draft';
END $$;
CREATE TRIGGER protect_finished_draft_event BEFORE UPDATE OR DELETE ON brickvault.finished_draft_events
    FOR EACH ROW EXECUTE FUNCTION brickvault.protect_finished_draft_event();
CREATE TRIGGER protect_finished_draft_history BEFORE TRUNCATE ON brickvault.finished_draft_events
    FOR EACH STATEMENT EXECUTE FUNCTION brickvault.protect_finished_draft_event();
CREATE TRIGGER protect_finished_draft_command BEFORE UPDATE ON brickvault.commands
    FOR EACH ROW WHEN (OLD.kind='finished-draft' OR NEW.kind='finished-draft') EXECUTE FUNCTION brickvault.protect_finished_draft_event();
CREATE TRIGGER protect_finished_draft_audit BEFORE UPDATE ON brickvault.audit
    FOR EACH ROW EXECUTE FUNCTION brickvault.protect_finished_draft_event();

CREATE FUNCTION brickvault.reject_finished_draft_job() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF EXISTS (SELECT FROM brickvault.commands WHERE command_id=NEW.command_id AND kind='finished-draft') THEN
        RAISE check_violation USING CONSTRAINT='finished_draft_receipt';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER reject_finished_draft_job BEFORE INSERT OR UPDATE OF command_id ON brickvault.jobs
    FOR EACH ROW EXECUTE FUNCTION brickvault.reject_finished_draft_job();

-- Both histories share one offer ID namespace, including retired drafts.
-- Serialize just the prospective ID and re-read under READ COMMITTED after
-- waiting so a concurrent writer cannot commit that ID in the other table.
CREATE FUNCTION brickvault.guard_finished_offer_identity() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    receipt_offer boolean:=TG_TABLE_NAME='offers';
    identity uuid;
BEGIN
    IF receipt_offer THEN
        IF TG_OP='UPDATE' AND NEW.id IS NOT DISTINCT FROM OLD.id THEN RETURN NEW; END IF;
        identity:=NEW.id;
    ELSE
        identity:=NEW.offer_id;
    END IF;

    IF current_setting('transaction_isolation') NOT IN ('read committed','read uncommitted') THEN
        RAISE check_violation USING CONSTRAINT='finished_draft_conflict';
    END IF;
    PERFORM pg_advisory_xact_lock(8504,hashtext(identity::text));
    IF (receipt_offer AND EXISTS (SELECT FROM brickvault.finished_draft_events WHERE command_id=identity AND action='create'))
       OR (NOT receipt_offer AND EXISTS (SELECT FROM brickvault.offers WHERE id=identity)) THEN
        RAISE check_violation USING CONSTRAINT='finished_draft_conflict';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER lock_receiving_offer_identity BEFORE INSERT OR UPDATE OF id ON brickvault.offers
    FOR EACH ROW EXECUTE FUNCTION brickvault.guard_finished_offer_identity();
CREATE TRIGGER lock_finished_offer_identity BEFORE INSERT ON brickvault.finished_draft_events
    FOR EACH ROW WHEN (NEW.action='create') EXECUTE FUNCTION brickvault.guard_finished_offer_identity();

REVOKE ALL ON brickvault.finished_draft_events,brickvault.current_finished_drafts FROM PUBLIC,bv_api,bv_worker;
GRANT SELECT ON brickvault.finished_draft_events,brickvault.current_finished_drafts TO bv_api;
GRANT INSERT (command_id,position_id,version,action,offer_id,stock_revision,inspection_version,
    location_id,location_code,catalog_id,catalog_revision,set_contents,currency,unit_price_minor,reason)
    ON brickvault.finished_draft_events TO bv_api;
REVOKE ALL ON FUNCTION brickvault.guard_finished_draft_event(),brickvault.guard_finished_draft_reduction(),
    brickvault.append_finished_draft_reduction(),brickvault.require_finished_draft_receipt(),brickvault.protect_finished_draft_event(),
    brickvault.reject_finished_draft_job(),brickvault.guard_finished_offer_identity() FROM PUBLIC,bv_api,bv_worker;
