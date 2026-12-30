-- Each resale completion produces one physical unit, owned by the build. The
-- consumption inputs keep the material purchases, original slots and basis.
CREATE TABLE brickvault.project_outputs (
    command_id uuid PRIMARY KEY REFERENCES brickvault.project_consumptions(command_id),
    catalog_id uuid NOT NULL REFERENCES brickvault.catalog(id),
    catalog_revision integer NOT NULL CHECK (catalog_revision>0),
    catalog jsonb NOT NULL,
    location_id uuid NOT NULL REFERENCES brickvault.locations(id),
    location_code text NOT NULL CHECK (length(location_code) BETWEEN 1 AND 48),
    set_contents smallint CHECK (set_contents BETWEEN 0 AND 3)
);
CREATE INDEX project_outputs_location ON brickvault.project_outputs(location_id);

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
FROM brickvault.project_outputs o;

CREATE OR REPLACE FUNCTION brickvault.guard_project_consumption() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    bins uuid[];
    use_choice text;
BEGIN
    PERFORM pg_advisory_xact_lock(8503,hashtext(NEW.project_id::text));
    SELECT plan.permanent_use INTO use_choice FROM brickvault.build_project_revisions plan
        JOIN brickvault.build_project_revisions done ON done.project_id=plan.project_id AND done.revision=plan.revision+1
        JOIN brickvault.commands child ON child.command_id=done.command_id
        JOIN brickvault.commands parent ON parent.command_id=NEW.command_id
        WHERE plan.project_id=NEW.project_id AND plan.revision=NEW.project_revision
          AND plan.build_status='in-progress' AND plan.permanent_use IN ('personal','resale') AND NOT plan.archived
          AND done.command_id=NEW.completion_id AND done.build_status='completed' AND done.permanent_use=plan.permanent_use
          AND NOT done.archived AND done.color_change IS NULL
          AND (done.lines,done.name,done.notes,done.priority)=(plan.lines,plan.name,plan.notes,plan.priority)
          AND done.revision=(SELECT max(revision) FROM brickvault.build_project_revisions WHERE project_id=plan.project_id)
          AND child.kind='build-project' AND parent.kind='project-use' AND child.entity_id=plan.project_id
          AND parent.entity_id=plan.project_id AND child.revision=done.revision AND parent.revision=done.revision
          AND done.xmin=pg_current_xact_id()::xid AND child.xmin=done.xmin AND parent.xmin=done.xmin;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='project_use_invalid'; END IF;

    -- Resale locks all source and output bins together when the destination
    -- is known. Uncommitted component movements are invisible to other writers.
    IF use_choice='resale' THEN RETURN NEW; END IF;
    -- The release writers already hold the purchase locks. Lock the affected
    -- bins together in the same order as other physical and capacity writers.
    SELECT array_agg(DISTINCT h.location_id) INTO bins FROM brickvault.stock_build_holds h
    JOIN brickvault.stock_build_hold_releases r ON r.hold_id=h.id
    WHERE h.project_id=NEW.project_id AND r.xmin=pg_current_xact_id()::xid;
    PERFORM 1 FROM brickvault.locations WHERE id=ANY(bins) ORDER BY id FOR SHARE;
    PERFORM brickvault.lock_location_capacity_fences(bins);
    RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION brickvault.guard_consumed_project_edit() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF EXISTS (
        SELECT FROM brickvault.project_consumptions use_record
        JOIN brickvault.build_project_revisions done ON done.command_id=use_record.completion_id
        JOIN brickvault.build_project_revisions prior ON prior.project_id=NEW.project_id AND prior.revision=NEW.revision-1
        WHERE use_record.project_id=NEW.project_id AND (NEW.build_status IS DISTINCT FROM 'completed'
            OR NEW.permanent_use IS DISTINCT FROM done.permanent_use OR NEW.lines IS DISTINCT FROM done.lines
            OR NEW.color_change IS NOT NULL OR prior.archived OR NOT NEW.archived
            OR (NEW.name,NEW.priority,NEW.notes) IS DISTINCT FROM (done.name,done.priority,done.notes))
    ) THEN RAISE check_violation USING CONSTRAINT='project_use_invalid'; END IF;
    RETURN NULL;
END $$;

CREATE FUNCTION brickvault.guard_project_output() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    item brickvault.catalog%ROWTYPE;
    bins uuid[];
    consumed_here bigint;
BEGIN
    IF NOT EXISTS (
        SELECT FROM brickvault.project_consumptions u
        JOIN brickvault.build_project_revisions plan ON (plan.project_id,plan.revision)=(u.project_id,u.project_revision)
        WHERE u.command_id=NEW.command_id AND u.xmin=pg_current_xact_id()::xid AND plan.permanent_use='resale'
    ) OR NOT EXISTS (SELECT FROM brickvault.project_consumption_inputs WHERE command_id=NEW.command_id) THEN
        RAISE check_violation USING CONSTRAINT='project_use_invalid';
    END IF;
    -- A client-supplied command ID also serves as this stock position's
    -- cursor. It cannot reuse a retired or current physical stock identity.
    IF EXISTS (SELECT FROM brickvault.placement_positions WHERE id=NEW.command_id)
       OR EXISTS (SELECT FROM brickvault.opening_positions WHERE position_id=NEW.command_id) THEN
        RAISE check_violation USING CONSTRAINT='project_use_invalid';
    END IF;
    SELECT c.* INTO item FROM brickvault.catalog c WHERE c.id=NEW.catalog_id
        AND c.revision=NEW.catalog_revision AND c.integration_eligible FOR SHARE;
    IF NOT FOUND OR ((item.item_type='set')<>(NEW.set_contents IS NOT NULL))
       OR NEW.set_contents NOT BETWEEN 0 AND 3 THEN
        RAISE check_violation USING CONSTRAINT='project_use_invalid';
    END IF;
    IF NEW.catalog IS NOT NULL AND NEW.catalog IS DISTINCT FROM brickvault.part_out_catalog_snapshot(item) THEN
        RAISE check_violation USING CONSTRAINT='project_use_invalid';
    END IF;
    NEW.catalog:=brickvault.part_out_catalog_snapshot(item);

    SELECT array_append(array_agg(DISTINCT p.location_id),NEW.location_id),
           coalesce(sum(i.quantity) FILTER (WHERE p.location_id=NEW.location_id),0)
    INTO bins,consumed_here FROM brickvault.project_consumption_inputs i
    JOIN brickvault.placement_positions p ON p.id=i.position_id WHERE i.command_id=NEW.command_id;
    PERFORM 1 FROM brickvault.locations WHERE id=ANY(bins) ORDER BY id FOR SHARE;
    -- Preserve the operator's exact spelling after validating the registered label.
    PERFORM brickvault.confirm_location_label(NEW.location_id,NEW.location_code,true,'project_use_invalid');
    PERFORM brickvault.lock_location_capacity_fences(bins);
    PERFORM 1 FROM brickvault.bin_lock_policy_fence WHERE singleton FOR SHARE;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='bin_lock_policy_stale'; END IF;
    IF NOT brickvault.bin_allows_part(NEW.location_id,NEW.catalog_id,NEW.catalog_revision) THEN
        RAISE check_violation USING CONSTRAINT='bin_lock_conflict';
    END IF;

    -- A one-unit output replacing at least one input in the same bin cannot
    -- increase its piece count. Measured fit and mixing still use the final contents.
    PERFORM brickvault.check_location_capacity(NEW.location_id,1,consumed_here);
    RETURN NEW;
END $$;

CREATE FUNCTION brickvault.require_project_output() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF EXISTS (
        SELECT FROM brickvault.build_project_revisions plan WHERE (plan.project_id,plan.revision)=(NEW.project_id,NEW.project_revision)
          AND ((plan.permanent_use='resale')<>EXISTS (
              SELECT FROM brickvault.project_outputs WHERE command_id=NEW.command_id))
    ) THEN RAISE check_violation USING CONSTRAINT='project_use_invalid'; END IF;
    RETURN NULL;
END $$;

-- The output guard locks every input bin and computes the net destination
-- occupancy. Additional inputs cannot be attached after that decision.
CREATE FUNCTION brickvault.reject_input_after_output() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF EXISTS (SELECT FROM brickvault.project_outputs WHERE command_id=NEW.command_id) THEN
        RAISE check_violation USING CONSTRAINT='project_use_invalid';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER guard_project_output BEFORE INSERT ON brickvault.project_outputs
    FOR EACH ROW EXECUTE FUNCTION brickvault.guard_project_output();
CREATE CONSTRAINT TRIGGER require_project_output AFTER INSERT ON brickvault.project_consumptions
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION brickvault.require_project_output();
CREATE TRIGGER reject_input_after_output BEFORE INSERT ON brickvault.project_consumption_inputs
    FOR EACH ROW EXECUTE FUNCTION brickvault.reject_input_after_output();
CREATE TRIGGER protect_project_output BEFORE UPDATE OR DELETE ON brickvault.project_outputs
    FOR EACH ROW EXECUTE FUNCTION brickvault.protect_project_consumption();
CREATE TRIGGER protect_project_output_history BEFORE TRUNCATE ON brickvault.project_outputs
    FOR EACH STATEMENT EXECUTE FUNCTION brickvault.protect_project_consumption();

CREATE OR REPLACE FUNCTION brickvault.enforce_storage_rules() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    bin uuid;
    item uuid;
    recorded integer;
    destination uuid;
    admission record;
BEGIN
    PERFORM 1 FROM brickvault.bin_lock_policy_fence WHERE singleton FOR SHARE;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='storage_rule_stale'; END IF;
    IF NOT EXISTS (SELECT FROM brickvault.storage_bins) AND NOT EXISTS (SELECT FROM brickvault.storage_policies) THEN
        RETURN NULL;
    END IF;
    IF TG_TABLE_NAME='opening_stock_admissions' THEN
        FOR admission IN SELECT DISTINCT p.location_id,p.catalog_id,p.catalog_revision
            FROM jsonb_to_recordset(NEW.positions) AS p(location_id uuid,catalog_id uuid,catalog_revision integer)
        LOOP
            IF NOT EXISTS (SELECT FROM brickvault.storage_candidates(admission.catalog_id,admission.catalog_revision,
                    0,admission.location_id) c WHERE c.allowed) THEN
                RAISE check_violation USING CONSTRAINT='storage_fit_conflict';
            END IF;
        END LOOP;
        RETURN NULL;
    ELSIF TG_TABLE_NAME='opening_pick_events' THEN
        SELECT location_id,catalog_id,catalog_revision INTO STRICT bin,item,recorded
        FROM brickvault.opening_stock_scopes WHERE run_id=NEW.run_id AND position_id=NEW.position_id;
    ELSIF TG_TABLE_NAME IN ('placements','project_outputs') THEN
        bin:=NEW.location_id;
        item:=NEW.catalog_id;
        recorded:=NEW.catalog_revision;
    ELSE
        IF TG_TABLE_NAME='placement_transfers' THEN
            destination:=NEW.id;
        ELSE
            destination:=coalesce(NEW.returned_position_id,NEW.position_id);
        END IF;
        SELECT location_id,catalog_id,catalog_revision INTO STRICT bin,item,recorded
            FROM brickvault.placement_positions WHERE id=destination;
    END IF;
    IF NOT EXISTS (SELECT FROM brickvault.storage_candidates(item,recorded,0,bin) c WHERE c.allowed) THEN
        RAISE check_violation USING CONSTRAINT='storage_fit_conflict';
    END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER enforce_storage_rules AFTER INSERT ON brickvault.project_outputs
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION brickvault.enforce_storage_rules();

REVOKE ALL ON brickvault.project_outputs FROM PUBLIC,bv_api,bv_worker;
GRANT SELECT,INSERT ON brickvault.project_outputs TO bv_api;
REVOKE ALL ON FUNCTION brickvault.guard_project_output(),brickvault.require_project_output(),
    brickvault.reject_input_after_output() FROM PUBLIC,bv_api,bv_worker;
