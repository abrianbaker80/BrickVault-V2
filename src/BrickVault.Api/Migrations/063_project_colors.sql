-- A reviewed change replaces an exact number of one part with another
-- color on a single project revision. Earlier line edits imply no decision.
ALTER TABLE brickvault.build_project_revisions ADD COLUMN color_change jsonb;
CREATE INDEX project_color_history ON brickvault.build_project_revisions(project_id,revision DESC)
    WHERE color_change IS NOT NULL;

-- Runs after the normal catalog snapshot and outstanding-hold guards.
CREATE FUNCTION brickvault.validate_project_color_change() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
DECLARE
    prior brickvault.build_project_revisions%ROWTYPE;
    change jsonb:=NEW.color_change;
    origin jsonb;
    replacement jsonb;
    src uuid:=(change->>'fromCatalogId')::uuid;
    dst uuid:=(change->>'toCatalogId')::uuid;
    amount integer:=(change->>'quantity')::integer;
    explanation text:=change->>'reason';
BEGIN
    SELECT * INTO prior FROM brickvault.build_project_revisions
        WHERE project_id=NEW.project_id AND revision=NEW.revision-1;
    IF NOT FOUND OR prior.archived OR NEW.archived OR (prior.name,prior.priority,prior.notes)<>(NEW.name,NEW.priority,NEW.notes)
       OR src IS NULL OR dst IS NULL OR src=dst OR amount IS NULL OR amount NOT BETWEEN 1 AND 1000000
       OR explanation IS NULL OR length(explanation) NOT BETWEEN 1 AND 200 OR explanation<>btrim(explanation)
       OR explanation ~ '[[:cntrl:]]' OR jsonb_typeof(change->'reason')<>'string' THEN
        RAISE check_violation USING CONSTRAINT='project_color_invalid';
    END IF;

    SELECT value->'catalog' INTO origin FROM jsonb_array_elements(prior.lines)
        WHERE (value#>>'{catalog,id}')::uuid=src;
    SELECT value->'catalog' INTO replacement FROM jsonb_array_elements(NEW.lines)
        WHERE (value#>>'{catalog,id}')::uuid=dst;
    IF origin IS NULL OR replacement IS NULL
       OR origin->'revision' IS DISTINCT FROM change->'fromRevision'
       OR replacement->'revision' IS DISTINCT FROM change->'toRevision'
       OR origin->>'itemType'<>'part' OR origin->>'colorState'<>'known' OR replacement->>'colorState'<>'known'
       OR origin->'colorId' IS NOT DISTINCT FROM replacement->'colorId'
       OR (origin->'source',origin->'itemType',origin->'itemNumber',origin->'variant',origin->'condition',origin->'completeness')
          IS DISTINCT FROM (replacement->'source',replacement->'itemType',replacement->'itemNumber',
                             replacement->'variant',replacement->'condition',replacement->'completeness') THEN
        RAISE check_violation USING CONSTRAINT='project_color_invalid';
    END IF;

    -- The original may have disappeared completely from NEW.lines.
    -- Lock and verify it even in that case.
    PERFORM 1 FROM brickvault.catalog WHERE id=src AND revision=(origin->>'revision')::integer
        AND integration_eligible FOR SHARE;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='build_project_catalog_stale'; END IF;

    -- Exactly two quantities change. No extra edit or catalog rebind can
    -- travel with the decision, including a refresh of an existing target.
    IF EXISTS (
        WITH old_lines AS (SELECT (value#>>'{catalog,id}')::uuid id,value,ordinality FROM jsonb_array_elements(prior.lines) WITH ORDINALITY),
             new_lines AS (SELECT (value#>>'{catalog,id}')::uuid id,value,ordinality FROM jsonb_array_elements(NEW.lines) WITH ORDINALITY)
        SELECT FROM old_lines o FULL JOIN new_lines n USING (id)
        WHERE (o.value IS NOT NULL AND n.value IS NOT NULL AND o.value->'catalog'<>n.value->'catalog')
           OR COALESCE((n.value->>'quantity')::integer,0)-COALESCE((o.value->>'quantity')::integer,0)
              <> CASE id WHEN src THEN -amount WHEN dst THEN amount ELSE 0 END
        UNION ALL
        -- The order of all surviving requirements is part of the saved plan.
        SELECT FROM old_lines o JOIN new_lines n USING (id)
        HAVING array_agg(id ORDER BY o.ordinality)<>array_agg(id ORDER BY n.ordinality)
    ) THEN RAISE check_violation USING CONSTRAINT='project_color_invalid'; END IF;
    NEW.color_change:=jsonb_build_object('original',origin,'replacement',replacement,'quantity',amount,'reason',explanation);
    RETURN NEW;
END $$;
CREATE TRIGGER validate_project_color_change BEFORE INSERT ON brickvault.build_project_revisions
    FOR EACH ROW WHEN (NEW.color_change IS NOT NULL)
    EXECUTE FUNCTION brickvault.validate_project_color_change();
REVOKE ALL ON FUNCTION brickvault.validate_project_color_change() FROM PUBLIC,bv_api,bv_worker;
