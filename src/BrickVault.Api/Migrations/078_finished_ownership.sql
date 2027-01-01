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
     'storage-policy','storage-item','storage-bin','build-project','project-checkout','project-return','project-use','finished-transfer','finished-inspection','finished-disposition','project-opening-link','project-opening-reservation','finished-draft','finished-ownership'));

-- A finished unit retains its real project origin. The receipt-backed ledger
-- and this ledger share inventory IDs, offer IDs and an ownership lock.
CREATE TABLE brickvault.finished_ownership_events (
    command_id uuid PRIMARY KEY REFERENCES brickvault.audit(command_id) DEFERRABLE INITIALLY DEFERRED,
    position_id uuid NOT NULL REFERENCES brickvault.project_outputs(command_id),
    version integer NOT NULL CHECK(version>0),
    action text NOT NULL CHECK(action IN ('bind','retire')),
    offer_id uuid NOT NULL REFERENCES brickvault.finished_draft_events(command_id),
    draft_version integer NOT NULL,
    stock_revision integer NOT NULL,
    inspection_version integer NOT NULL,
    location_id uuid NOT NULL REFERENCES brickvault.locations(id),
    location_code text NOT NULL CHECK(length(location_code) BETWEEN 1 AND 48),
    sweep_id uuid NOT NULL,
    inventory_id bigint NOT NULL,
    description text NOT NULL,
    set_contents smallint CHECK(set_contents BETWEEN 0 AND 3),
    reason text NOT NULL CHECK(length(reason) BETWEEN 1 AND 240 AND reason !~ '^[[:space:]]|[[:space:]]$|[[:cntrl:]]'),
    recorded_at timestamptz NOT NULL,
    UNIQUE(position_id,version),
    FOREIGN KEY(position_id,draft_version) REFERENCES brickvault.finished_draft_events(position_id,version),
    FOREIGN KEY(sweep_id,inventory_id) REFERENCES brickvault.sim_inventory_lots(sweep_id,inventory_id)
);
CREATE INDEX finished_ownership_inventory ON brickvault.finished_ownership_events(inventory_id,offer_id);

CREATE VIEW brickvault.current_finished_ownership AS
SELECT DISTINCT ON (position_id) * FROM brickvault.finished_ownership_events ORDER BY position_id,version DESC;

CREATE VIEW brickvault.sim_listing_ownership AS
SELECT b.id,b.inventory_id,b.offer_id,b.effective_at,r.retired_at,NULL::uuid AS position_id
FROM brickvault.sim_lot_bindings b LEFT JOIN brickvault.sim_lot_binding_retirements r ON r.binding_id=b.id
UNION ALL
SELECT b.command_id,b.inventory_id,b.offer_id,b.recorded_at,r.recorded_at,b.position_id
FROM brickvault.finished_ownership_events b LEFT JOIN brickvault.finished_ownership_events r
    ON r.position_id=b.position_id AND r.version=b.version::bigint+1 AND r.action='retire'
WHERE b.action='bind';

-- The receipt publisher also checks candidates after a simulator create.
-- Expose one conflict flag without granting the worker either stock ledger.
CREATE FUNCTION brickvault.non_receipt_listing(lot bigint) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT EXISTS (SELECT FROM brickvault.finished_ownership_events WHERE inventory_id=lot)
        OR EXISTS (SELECT FROM brickvault.opening_stock_scopes WHERE listing=lot::text)
$$;
REVOKE ALL ON FUNCTION brickvault.non_receipt_listing(bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION brickvault.non_receipt_listing(bigint) TO bv_api,bv_worker;

-- An accepted order may name the listing even before demand processing
-- catches up. An uncertain refresh cannot turn a known obligation into a release.
CREATE FUNCTION brickvault.finished_buyer_review(lot bigint) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT EXISTS (
        SELECT FROM brickvault.current_customer_demands d WHERE d.inventory_id=lot AND d.state<>'cancelled'
    ) OR EXISTS (
        SELECT FROM (
            SELECT DISTINCT order_id FROM brickvault.sim_order_revisions
            WHERE evidence->'lines' @> jsonb_build_array(jsonb_build_object('inventoryId',lot::text))
        ) seen
        LEFT JOIN brickvault.current_customer_demands d ON d.order_id=seen.order_id AND d.inventory_id=lot
        LEFT JOIN LATERAL (
            SELECT a.status FROM brickvault.sim_order_read_requests r
            LEFT JOIN brickvault.sim_order_read_attempts a ON a.request_id=r.id
            WHERE r.order_id=seen.order_id ORDER BY r.sequence_no DESC LIMIT 1
        ) last_read ON true
        WHERE d.state IS DISTINCT FROM 'cancelled' OR
            (last_read.status IN ('accepted','unchanged')) IS NOT TRUE
            OR EXISTS (SELECT FROM brickvault.sim_order_revisions v WHERE v.order_id=seen.order_id
                AND v.revision>d.revision AND v.evidence->'lines' @> jsonb_build_array(jsonb_build_object('inventoryId',lot::text)))
    )
$$;

CREATE FUNCTION brickvault.guard_finished_ownership() RETURNS trigger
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
        (SELECT recorded_at FROM brickvault.project_output_transfers WHERE position_id=NEW.position_id AND revision=item.revision),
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
CREATE TRIGGER guard_finished_ownership BEFORE INSERT ON brickvault.finished_ownership_events
    FOR EACH ROW EXECUTE FUNCTION brickvault.guard_finished_ownership();

-- Preserve exclusion in both directions, including a retired ID and an
-- emptied opening bin. A withdrawal or loss must never discard a live link.
CREATE FUNCTION brickvault.check_finished_owner() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF current_setting('transaction_isolation') NOT IN ('read committed','read uncommitted') THEN
        RAISE check_violation USING CONSTRAINT='sim_lot_interval';
    END IF;
    IF TG_TABLE_NAME='finished_draft_events' THEN
        PERFORM 1 FROM brickvault.project_outputs WHERE command_id=NEW.position_id FOR UPDATE;
        IF EXISTS (SELECT FROM brickvault.current_finished_ownership
                   WHERE position_id=NEW.position_id AND action='bind') THEN
            RAISE check_violation USING CONSTRAINT='finished_ownership_conflict';
        END IF;
    ELSE
        PERFORM pg_advisory_xact_lock(471139,66);
        IF TG_TABLE_NAME='sim_lot_bindings' THEN
            IF EXISTS (SELECT FROM brickvault.finished_ownership_events WHERE inventory_id=NEW.inventory_id) THEN
                RAISE check_violation USING CONSTRAINT='sim_lot_interval';
            END IF;
        ELSIF EXISTS (SELECT FROM jsonb_to_recordset(NEW.positions) AS s(listing text)
                      JOIN brickvault.finished_ownership_events b ON b.inventory_id::text=s.listing) THEN
            RAISE check_violation USING CONSTRAINT='opening_listing_already_bound';
        END IF;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER check_finished_owner BEFORE INSERT ON brickvault.sim_lot_bindings
    FOR EACH ROW EXECUTE FUNCTION brickvault.check_finished_owner();
CREATE TRIGGER check_finished_owner BEFORE INSERT ON brickvault.opening_stock_admissions
    FOR EACH ROW EXECUTE FUNCTION brickvault.check_finished_owner();
CREATE TRIGGER check_finished_owner BEFORE INSERT ON brickvault.finished_draft_events
    FOR EACH ROW WHEN (NEW.action IN ('withdraw','loss')) EXECUTE FUNCTION brickvault.check_finished_owner();

CREATE FUNCTION brickvault.require_finished_ownership_receipt() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM brickvault.finished_ownership_events e JOIN brickvault.commands c USING(command_id)
        JOIN brickvault.audit a USING(command_id)
        WHERE e.command_id=NEW.command_id AND c.kind='finished-ownership'
          AND (c.entity_id,c.revision)=(e.position_id,e.version)
          AND NOT EXISTS (SELECT FROM brickvault.jobs j WHERE j.command_id=e.command_id)
    ) THEN RAISE check_violation USING CONSTRAINT='finished_ownership_receipt'; END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER require_finished_ownership_receipt AFTER INSERT ON brickvault.finished_ownership_events
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION brickvault.require_finished_ownership_receipt();
CREATE CONSTRAINT TRIGGER require_finished_ownership_event AFTER INSERT ON brickvault.commands
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.kind='finished-ownership')
    EXECUTE FUNCTION brickvault.require_finished_ownership_receipt();

CREATE FUNCTION brickvault.protect_finished_ownership() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF TG_TABLE_NAME='audit' THEN
        IF NOT EXISTS (SELECT FROM brickvault.finished_ownership_events WHERE command_id=OLD.command_id) THEN RETURN NEW; END IF;
    ELSIF TG_TABLE_NAME='jobs' THEN
        IF NOT EXISTS (SELECT FROM brickvault.commands WHERE command_id=NEW.command_id AND kind='finished-ownership') THEN RETURN NEW; END IF;
    END IF;
    RAISE check_violation USING CONSTRAINT='immutable_finished_ownership';
END $$;
CREATE TRIGGER protect_finished_ownership BEFORE UPDATE OR DELETE ON brickvault.finished_ownership_events
    FOR EACH ROW EXECUTE FUNCTION brickvault.protect_finished_ownership();
CREATE TRIGGER protect_finished_ownership_history BEFORE TRUNCATE ON brickvault.finished_ownership_events
    FOR EACH STATEMENT EXECUTE FUNCTION brickvault.protect_finished_ownership();
CREATE TRIGGER protect_finished_ownership_command BEFORE UPDATE ON brickvault.commands
    FOR EACH ROW WHEN (OLD.kind='finished-ownership' OR NEW.kind='finished-ownership')
    EXECUTE FUNCTION brickvault.protect_finished_ownership();
CREATE TRIGGER protect_finished_ownership_audit BEFORE UPDATE ON brickvault.audit
    FOR EACH ROW EXECUTE FUNCTION brickvault.protect_finished_ownership();
CREATE TRIGGER reject_finished_ownership_job BEFORE INSERT OR UPDATE OF command_id ON brickvault.jobs
    FOR EACH ROW EXECUTE FUNCTION brickvault.protect_finished_ownership();

REVOKE ALL ON brickvault.finished_ownership_events,brickvault.current_finished_ownership,brickvault.sim_listing_ownership
    FROM PUBLIC,bv_api,bv_worker;
GRANT SELECT ON brickvault.finished_ownership_events,brickvault.current_finished_ownership,brickvault.sim_listing_ownership TO bv_api;
GRANT SELECT (id,inventory_id,offer_id,retired_at) ON brickvault.sim_listing_ownership TO bv_worker;
GRANT INSERT (command_id,position_id,version,action,offer_id,draft_version,stock_revision,inspection_version,
    location_id,location_code,sweep_id,inventory_id,description,set_contents,reason)
    ON brickvault.finished_ownership_events TO bv_api;
REVOKE ALL ON FUNCTION brickvault.guard_finished_ownership(),brickvault.check_finished_owner(),
    brickvault.require_finished_ownership_receipt(),brickvault.protect_finished_ownership(),brickvault.finished_buyer_review(bigint)
    FROM PUBLIC,bv_api,bv_worker;
GRANT EXECUTE ON FUNCTION brickvault.finished_buyer_review(bigint) TO bv_api;
