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
     'storage-policy','storage-item','storage-bin','build-project','project-checkout','project-return','project-use','finished-transfer','finished-inspection','finished-disposition','project-opening-link'));

-- Only expose the two original numbers needed to confirm an already protected
-- build claim. The opening, its customer claims and its declared cost stay sealed.
CREATE VIEW brickvault.project_opening_claims WITH (security_barrier=true) AS
SELECT a.run_id,a.claim_id,a.position_id,s.location_id,s.catalog_id,s.catalog_revision,
       project.source AS source_project_id,project.original_key AS project_number,h.original_key AS claim_number,
       a.quantity::integer AS quantity,l.code AS bin_code,
       (c.id IS NOT NULL AND c.integration_eligible
        AND NOT EXISTS (SELECT FROM brickvault.location_registry_events e WHERE e.location_id=l.id AND e.kind='archived')
        AND NOT EXISTS (SELECT FROM brickvault.opening_count_shortages e WHERE (e.run_id,e.position_id)=(a.run_id,a.position_id))
        AND NOT EXISTS (
            SELECT FROM brickvault.opening_recount_targets t
            JOIN brickvault.recount_results r ON (r.batch_id,r.position_id)=(t.preview_id,t.position_id)
            LEFT JOIN brickvault.opening_recount_resolutions x ON (x.batch_id,x.position_id)=(r.batch_id,r.position_id)
            WHERE (t.run_id,t.position_id)=(a.run_id,a.position_id) AND r.outcome='queued' AND x.batch_id IS NULL
        )) AS eligible
FROM brickvault.opening_claim_assignments a
JOIN brickvault.opening_stock_scopes s USING(run_id,position_id)
JOIN brickvault.opening_sources h ON (h.run_id,h.source)=(a.run_id,a.claim_id) AND h.stream='reserved_inventory'
JOIN brickvault.opening_sources lot ON (lot.run_id,lot.source)=(a.run_id,a.declared_lot) AND lot.stream='inventory_items'
JOIN brickvault.opening_sources project ON project.run_id=h.run_id AND project.source::text=h.fact->>'project'
    AND project.stream='build_projects'
JOIN brickvault.locations l ON l.id=s.location_id
LEFT JOIN brickvault.catalog c ON (c.id,c.revision)=(s.catalog_id,s.catalog_revision)
WHERE a.line_id IS NULL AND a.assignment='matched' AND a.picked=0 AND a.quantity BETWEEN 1 AND s.quantity
  AND h.disposition='recorded' AND lot.disposition='recorded' AND project.disposition='recorded'
  AND project.original_key ~ '^[1-9][0-9]{0,18}$' AND h.original_key ~ '^[1-9][0-9]{0,18}$'
  AND h.fact->>'reservation_type'='BORROWED' AND h.fact->>'active'='true'
  AND h.fact->>'resolution' IS NULL AND h.fact->>'resolved_at' IS NULL AND h.fact->>'returned_at' IS NULL
  AND h.fact->>'part'=lot.fact->>'part' AND h.fact->>'color'=lot.fact->>'color';

CREATE TABLE brickvault.project_opening_links (
    command_id uuid PRIMARY KEY REFERENCES brickvault.audit(command_id) DEFERRABLE INITIALLY DEFERRED,
    run_id uuid NOT NULL,
    claim_id uuid NOT NULL,
    revision integer NOT NULL,
    action text NOT NULL,
    position_id uuid NOT NULL,
    location_id uuid NOT NULL REFERENCES brickvault.locations(id),
    project_id uuid NOT NULL,
    project_revision integer NOT NULL,
    catalog_id uuid NOT NULL REFERENCES brickvault.catalog(id),
    catalog_revision integer NOT NULL,
    source_project_id uuid NOT NULL,
    quantity integer NOT NULL,
    confirmed_bin_code text NOT NULL,
    confirmed_project_number text NOT NULL,
    reason text NOT NULL,
    recorded_at timestamptz NOT NULL,
    FOREIGN KEY(run_id,claim_id) REFERENCES brickvault.opening_claims(run_id,claim_id),
    FOREIGN KEY(run_id,position_id) REFERENCES brickvault.opening_positions(run_id,position_id),
    FOREIGN KEY(run_id,source_project_id) REFERENCES brickvault.opening_sources(run_id,source),
    FOREIGN KEY(project_id,project_revision) REFERENCES brickvault.build_project_revisions(project_id,revision),
    CONSTRAINT project_opening_claim_revision UNIQUE(run_id,claim_id,revision),
    CONSTRAINT project_opening_invalid CHECK (revision>0 AND project_revision>0 AND catalog_revision>0 AND quantity>0
        AND action IN ('link','unlink') AND length(confirmed_bin_code) BETWEEN 1 AND 48
        AND length(confirmed_project_number) BETWEEN 1 AND 19 AND length(reason) BETWEEN 1 AND 240
        AND reason !~ '^[[:space:]]|[[:space:]]$|[[:cntrl:]]')
);

CREATE VIEW brickvault.current_project_opening_links AS
SELECT latest.* FROM (
    SELECT DISTINCT ON (run_id,claim_id) * FROM brickvault.project_opening_links ORDER BY run_id DESC,claim_id DESC,revision DESC
) latest WHERE action='link';

-- Both stock origins count towards the authorization ceiling for an exact line.
-- This internal guard does not add opening units to project availability.
CREATE FUNCTION brickvault.project_opening_held(plan_id uuid,item_id uuid,item_revision integer)
RETURNS bigint LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
    SELECT (SELECT coalesce(sum(h.remaining_quantity),0)
            FROM brickvault.stock_build_holds link JOIN brickvault.current_build_holds h ON h.id=link.id
            JOIN brickvault.placement_positions p ON p.id=h.position_id
            WHERE link.project_id=plan_id AND (p.catalog_id,p.catalog_revision)=(item_id,item_revision))
         + (SELECT coalesce(sum(quantity),0) FROM brickvault.current_project_opening_links
            WHERE project_id=plan_id AND (catalog_id,catalog_revision)=(item_id,item_revision));
$$;

CREATE FUNCTION brickvault.guard_project_opening_link() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    witness brickvault.project_opening_claims%ROWTYPE;
    prior brickvault.project_opening_links%ROWTYPE;
    plan brickvault.build_project_revisions%ROWTYPE;
    required_units integer;
BEGIN
    IF current_setting('transaction_isolation') NOT IN ('read committed','read uncommitted') THEN
        RAISE check_violation USING CONSTRAINT='project_opening_stale';
    END IF;
    PERFORM pg_advisory_xact_lock(8503,hashtext(NEW.project_id::text));
    -- 65 serializes opening writers across distinct destination plans. Counts
    -- and recounts use 65 then 66; archives and label edits lock the bin row.
    PERFORM pg_advisory_xact_lock_shared(471139,145);
    PERFORM pg_advisory_xact_lock(471139,65);
    PERFORM pg_advisory_xact_lock(471139,66);
    PERFORM brickvault.confirm_location_label(NEW.location_id,NEW.confirmed_bin_code,false,'project_opening_confirmation');
    PERFORM 1 FROM brickvault.catalog WHERE id=NEW.catalog_id FOR SHARE;
    SELECT * INTO witness FROM brickvault.project_opening_claims WHERE run_id=NEW.run_id AND claim_id=NEW.claim_id;
    IF NOT FOUND OR (witness.position_id,witness.location_id,witness.catalog_id,witness.catalog_revision,
                     witness.source_project_id,witness.quantity) IS DISTINCT FROM
                    (NEW.position_id,NEW.location_id,NEW.catalog_id,NEW.catalog_revision,NEW.source_project_id,NEW.quantity) THEN
        RAISE check_violation USING CONSTRAINT='project_opening_ineligible';
    END IF;
    IF witness.project_number IS DISTINCT FROM NEW.confirmed_project_number THEN
        RAISE check_violation USING CONSTRAINT='project_opening_confirmation';
    END IF;
    SELECT * INTO prior FROM brickvault.project_opening_links WHERE run_id=NEW.run_id AND claim_id=NEW.claim_id
        ORDER BY revision DESC LIMIT 1;
    SELECT * INTO plan FROM brickvault.build_project_revisions WHERE project_id=NEW.project_id ORDER BY revision DESC LIMIT 1;
    IF NOT FOUND OR NEW.project_revision IS DISTINCT FROM plan.revision
       OR NEW.revision::bigint IS DISTINCT FROM coalesce(prior.revision,0)::bigint+1 THEN
        RAISE check_violation USING CONSTRAINT='project_opening_stale';
    END IF;
    IF NEW.action='unlink' THEN
        IF prior.action IS DISTINCT FROM 'link' OR prior.project_id IS DISTINCT FROM NEW.project_id THEN
            RAISE check_violation USING CONSTRAINT='project_opening_conflict';
        END IF;
    ELSIF NEW.action='link' THEN
        IF NOT witness.eligible OR plan.archived OR plan.build_status='completed' THEN
            RAISE check_violation USING CONSTRAINT='project_opening_ineligible';
        END IF;
        IF prior.action='link' OR EXISTS (
            SELECT FROM brickvault.current_project_opening_links
            WHERE run_id=NEW.run_id AND source_project_id=NEW.source_project_id AND project_id<>NEW.project_id
        ) THEN RAISE check_violation USING CONSTRAINT='project_opening_conflict'; END IF;
        SELECT (v->>'quantity')::integer INTO required_units FROM jsonb_array_elements(plan.lines) v
            WHERE (v#>>'{catalog,id}')::uuid=NEW.catalog_id AND (v#>>'{catalog,revision}')::integer=NEW.catalog_revision;
        IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='project_opening_ineligible'; END IF;
        IF brickvault.project_opening_held(NEW.project_id,NEW.catalog_id,NEW.catalog_revision)+NEW.quantity>required_units THEN
            RAISE check_violation USING CONSTRAINT='project_hold_limit';
        END IF;
    ELSE
        RAISE check_violation USING CONSTRAINT='project_opening_invalid';
    END IF;
    NEW.recorded_at:=clock_timestamp();
    RETURN NEW;
END $$;

-- On a receipt hold, the regular guard has already checked its exact identity
-- and project revision. Under its project lock enforce the combined ceiling.
CREATE FUNCTION brickvault.guard_receipt_opening_limit() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE item uuid; recorded integer; required_units integer;
BEGIN
    IF NEW.project_id IS NULL THEN RETURN NEW; END IF;
    IF current_setting('transaction_isolation') NOT IN ('read committed','read uncommitted') THEN
        RAISE check_violation USING CONSTRAINT='project_hold_limit';
    END IF;
    PERFORM pg_advisory_xact_lock(8503,hashtext(NEW.project_id::text));
    SELECT p.catalog_id,p.catalog_revision INTO STRICT item,recorded FROM brickvault.placement_positions p WHERE p.id=NEW.position_id;
    IF EXISTS (SELECT FROM brickvault.current_project_opening_links WHERE project_id=NEW.project_id
               AND (catalog_id,catalog_revision)=(item,recorded)) THEN
        SELECT (v->>'quantity')::integer INTO STRICT required_units FROM brickvault.build_project_revisions plan
        CROSS JOIN LATERAL jsonb_array_elements(plan.lines) v
        WHERE (plan.project_id,plan.revision)=(NEW.project_id,NEW.project_revision)
          AND (v#>>'{catalog,id}')::uuid=item AND (v#>>'{catalog,revision}')::integer=recorded;
        IF brickvault.project_opening_held(NEW.project_id,item,recorded)+NEW.quantity>required_units THEN
            RAISE check_violation USING CONSTRAINT='project_hold_limit';
        END IF;
    END IF;
    RETURN NEW;
END $$;

-- After the row triggers have prepared the new lines and inherited workflow,
-- no linked pieces may be orphaned by a smaller requirement or closed plan.
CREATE FUNCTION brickvault.guard_opening_project_edit() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF current_setting('transaction_isolation') NOT IN ('read committed','read uncommitted') THEN
        RAISE check_violation USING CONSTRAINT='project_holds_outstanding';
    END IF;
    PERFORM pg_advisory_xact_lock(8503,hashtext(NEW.project_id::text));
    IF EXISTS (
        SELECT FROM (
            SELECT DISTINCT catalog_id,catalog_revision FROM brickvault.current_project_opening_links WHERE project_id=NEW.project_id
        ) h WHERE NEW.archived OR NEW.build_status='completed' OR NOT EXISTS (
            SELECT FROM jsonb_array_elements(NEW.lines) v
            WHERE (v#>>'{catalog,id}')::uuid=h.catalog_id AND (v#>>'{catalog,revision}')::integer=h.catalog_revision
              AND (v->>'quantity')::integer>=brickvault.project_opening_held(NEW.project_id,h.catalog_id,h.catalog_revision)
        )
    ) THEN RAISE check_violation USING CONSTRAINT='project_holds_outstanding'; END IF;
    RETURN NULL;
END $$;

CREATE FUNCTION brickvault.require_project_opening_link() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM brickvault.project_opening_links e JOIN brickvault.commands c USING(command_id)
        JOIN brickvault.audit a USING(command_id)
        WHERE e.command_id=NEW.command_id AND c.kind='project-opening-link' AND c.entity_id=e.claim_id
          AND c.revision=e.revision AND NOT EXISTS (SELECT FROM brickvault.jobs j WHERE j.command_id=e.command_id)
    ) THEN RAISE check_violation USING CONSTRAINT='project_opening_receipt'; END IF;
    RETURN NULL;
END $$;

-- A later insert cannot attach work to an already committed attribution.
CREATE FUNCTION brickvault.reject_project_opening_job() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF EXISTS (SELECT FROM brickvault.commands WHERE command_id=NEW.command_id AND kind='project-opening-link')
    THEN RAISE check_violation USING CONSTRAINT='project_opening_receipt'; END IF;
    RETURN NULL;
END $$;

CREATE FUNCTION brickvault.protect_project_opening_link() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF TG_TABLE_NAME='audit' THEN
        IF NOT EXISTS (SELECT FROM brickvault.project_opening_links WHERE command_id=OLD.command_id) THEN RETURN NEW; END IF;
    END IF;
    RAISE check_violation USING CONSTRAINT='immutable_project_opening_link';
END $$;

CREATE TRIGGER guard_project_opening_link BEFORE INSERT ON brickvault.project_opening_links
    FOR EACH ROW EXECUTE FUNCTION brickvault.guard_project_opening_link();
CREATE TRIGGER guard_receipt_opening_limit BEFORE INSERT ON brickvault.stock_build_holds
    FOR EACH ROW EXECUTE FUNCTION brickvault.guard_receipt_opening_limit();
CREATE TRIGGER guard_opening_project_edit AFTER INSERT ON brickvault.build_project_revisions
    FOR EACH ROW EXECUTE FUNCTION brickvault.guard_opening_project_edit();
CREATE CONSTRAINT TRIGGER require_project_opening_link AFTER INSERT ON brickvault.project_opening_links
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION brickvault.require_project_opening_link();
CREATE CONSTRAINT TRIGGER require_project_opening_link_event AFTER INSERT ON brickvault.commands
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.kind='project-opening-link')
    EXECUTE FUNCTION brickvault.require_project_opening_link();
CREATE CONSTRAINT TRIGGER reject_project_opening_job AFTER INSERT OR UPDATE OF command_id ON brickvault.jobs
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION brickvault.reject_project_opening_job();
CREATE TRIGGER protect_project_opening_link BEFORE UPDATE OR DELETE ON brickvault.project_opening_links
    FOR EACH ROW EXECUTE FUNCTION brickvault.protect_project_opening_link();
CREATE TRIGGER protect_project_opening_link_history BEFORE TRUNCATE ON brickvault.project_opening_links
    FOR EACH STATEMENT EXECUTE FUNCTION brickvault.protect_project_opening_link();
CREATE TRIGGER protect_project_opening_link_command BEFORE UPDATE ON brickvault.commands
    FOR EACH ROW WHEN (OLD.kind='project-opening-link' OR NEW.kind='project-opening-link')
    EXECUTE FUNCTION brickvault.protect_project_opening_link();
CREATE TRIGGER protect_project_opening_link_audit BEFORE UPDATE ON brickvault.audit
    FOR EACH ROW EXECUTE FUNCTION brickvault.protect_project_opening_link();

REVOKE ALL ON brickvault.project_opening_links,brickvault.project_opening_claims,brickvault.current_project_opening_links
    FROM PUBLIC,bv_api,bv_worker;
GRANT SELECT ON brickvault.project_opening_links,brickvault.project_opening_claims,brickvault.current_project_opening_links TO bv_api;
GRANT INSERT(command_id,run_id,claim_id,revision,action,position_id,location_id,project_id,project_revision,
    catalog_id,catalog_revision,source_project_id,quantity,confirmed_bin_code,confirmed_project_number,reason)
    ON brickvault.project_opening_links TO bv_api;
REVOKE ALL ON FUNCTION brickvault.project_opening_held(uuid,uuid,integer),brickvault.guard_project_opening_link(),
    brickvault.guard_receipt_opening_limit(),brickvault.guard_opening_project_edit(),brickvault.require_project_opening_link(),
    brickvault.reject_project_opening_job(),brickvault.protect_project_opening_link() FROM PUBLIC,bv_api,bv_worker;
