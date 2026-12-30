-- Prior entries have no recorded status or permanent-use decision. Never
-- rewrite them or manufacture a completion or a stock event from an edit.
ALTER TABLE brickvault.build_project_revisions
    ADD COLUMN build_status text CHECK (build_status IN ('planned','in-progress','paused','completed')),
    ADD COLUMN permanent_use text CHECK (permanent_use IN ('undecided','personal','resale')),
    ADD CONSTRAINT project_workflow_pair CHECK ((build_status IS NULL)=(permanent_use IS NULL));

CREATE OR REPLACE FUNCTION brickvault.guard_build_project_revision() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    line_count integer;
    distinct_items integer;
    valid_items integer;
    matched_items integer;
    snapshots jsonb;
    prior brickvault.build_project_revisions%ROWTYPE;
BEGIN
    -- The unique command receipt for this kind, project and revision serializes competing writers.
    IF NOT EXISTS (SELECT FROM brickvault.commands WHERE command_id=NEW.command_id AND kind='build-project'
                   AND entity_id=NEW.project_id AND revision=NEW.revision) THEN
        RAISE check_violation USING CONSTRAINT='build_project_receipt_required';
    END IF;
    IF NEW.revision-1<>COALESCE((SELECT max(revision) FROM brickvault.build_project_revisions WHERE project_id=NEW.project_id),0) THEN
        RAISE check_violation USING CONSTRAINT='build_project_revision_conflict';
    END IF;
    IF jsonb_typeof(NEW.lines) IS DISTINCT FROM 'array' THEN
        RAISE check_violation USING CONSTRAINT='build_project_invalid_lines';
    END IF;
    line_count:=jsonb_array_length(NEW.lines);
    IF line_count NOT BETWEEN 1 AND 500 THEN
        RAISE check_violation USING CONSTRAINT='build_project_invalid_lines';
    END IF;

    -- Retire a plan or pause sourcing without reidentifying any stock.
    -- The hold guard still examines every copied snapshot after this trigger.
    IF NEW.revision>1 AND (NEW.archived OR NEW.build_status='paused') AND NEW.color_change IS NULL THEN
        SELECT * INTO prior FROM brickvault.build_project_revisions
        WHERE project_id=NEW.project_id AND revision=NEW.revision-1;

        IF NOT prior.archived AND (NEW.name,NEW.priority,NEW.notes) = (prior.name,prior.priority,prior.notes)
           AND (NEW.archived OR (
               COALESCE(prior.build_status,'planned') IN ('planned','in-progress')
               AND NEW.permanent_use=COALESCE(prior.permanent_use,'undecided')))
           AND NEW.lines = (
               SELECT jsonb_agg(jsonb_build_object('catalogId',value#>'{catalog,id}',
                   'catalogRevision',value#>'{catalog,revision}','quantity',value->'quantity') ORDER BY ordinality)
               FROM jsonb_array_elements(prior.lines) WITH ORDINALITY
           ) THEN
            NEW.lines:=prior.lines;
            RETURN NEW;
        END IF;
    END IF;

    WITH requested AS MATERIALIZED (
        SELECT (value->>'catalogId')::uuid AS id,(value->>'catalogRevision')::integer AS revision,
               (value->>'quantity')::integer AS quantity,ordinality
        FROM jsonb_array_elements(NEW.lines) WITH ORDINALITY
    ), confirmed AS MATERIALIZED (
        SELECT c.id,c AS catalog FROM brickvault.catalog c
        WHERE c.integration_eligible AND EXISTS (SELECT FROM requested r WHERE r.id=c.id AND r.revision=c.revision)
        ORDER BY c.id FOR SHARE OF c
    )
    SELECT count(DISTINCT r.id),
        count(*) FILTER (WHERE r.quantity BETWEEN 1 AND 1000000 AND r.revision>0 AND r.id<>'00000000-0000-0000-0000-000000000000'),
        count(c.id),
        jsonb_agg(jsonb_build_object('catalog',brickvault.part_out_catalog_snapshot(c.catalog),'quantity',r.quantity) ORDER BY r.ordinality)
    INTO distinct_items,valid_items,matched_items,snapshots
    FROM requested r LEFT JOIN confirmed c ON c.id=r.id;

    IF distinct_items<>line_count OR valid_items<>line_count THEN
        RAISE check_violation USING CONSTRAINT='build_project_invalid_lines';
    END IF;
    IF matched_items<>line_count THEN
        RAISE check_violation USING CONSTRAINT='build_project_catalog_stale';
    END IF;
    NEW.lines:=snapshots;
    RETURN NEW;
END $$;

-- guard_project_edit_holds has already acquired the project lock. Older
-- editors and color substitutions omit both fields and retain the choice.
CREATE FUNCTION brickvault.set_project_workflow() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
DECLARE
    previous_status text;
    previous_use text;
BEGIN
    SELECT build_status,permanent_use INTO previous_status,previous_use
        FROM brickvault.build_project_revisions
        WHERE project_id=NEW.project_id AND revision=NEW.revision-1;

    IF NEW.build_status IS NULL AND NEW.permanent_use IS NULL THEN
        NEW.build_status:=COALESCE(previous_status,'planned');
        NEW.permanent_use:=COALESCE(previous_use,'undecided');
    END IF;

    IF NEW.color_change IS NOT NULL AND (previous_status='completed'
       OR NEW.build_status IS DISTINCT FROM COALESCE(previous_status,'planned')
       OR NEW.permanent_use IS DISTINCT FROM COALESCE(previous_use,'undecided')) THEN
        RAISE check_violation USING CONSTRAINT='project_color_invalid';
    END IF;

    IF NEW.build_status='completed' AND EXISTS (
        SELECT FROM brickvault.stock_build_holds link JOIN brickvault.current_build_holds h ON h.id=link.id
        WHERE link.project_id=NEW.project_id AND h.remaining_quantity>0
    ) THEN RAISE check_violation USING CONSTRAINT='project_holds_outstanding'; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER set_project_workflow BEFORE INSERT ON brickvault.build_project_revisions
    FOR EACH ROW EXECUTE FUNCTION brickvault.set_project_workflow();

-- The original project hold guard locks and verifies this exact revision.
CREATE FUNCTION brickvault.reject_completed_project_hold() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    IF EXISTS (SELECT FROM brickvault.build_project_revisions
        WHERE project_id=NEW.project_id AND revision=NEW.project_revision AND build_status='completed') THEN
        RAISE check_violation USING CONSTRAINT='project_hold_stale';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER reject_completed_project_hold AFTER INSERT ON brickvault.stock_build_holds
    FOR EACH ROW WHEN (NEW.project_id IS NOT NULL) EXECUTE FUNCTION brickvault.reject_completed_project_hold();
REVOKE ALL ON FUNCTION brickvault.set_project_workflow(),brickvault.reject_completed_project_hold()
    FROM PUBLIC,bv_api,bv_worker;
