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
     'storage-policy','storage-item','storage-bin','build-project'));

CREATE TABLE brickvault.build_project_revisions (
    project_id uuid NOT NULL CHECK (project_id<>'00000000-0000-0000-0000-000000000000'),
    revision integer NOT NULL CHECK (revision>0),
    command_id uuid NOT NULL UNIQUE REFERENCES brickvault.audit(command_id),
    name text NOT NULL CHECK (name=btrim(name) AND length(name) BETWEEN 1 AND 120 AND name !~ '[[:cntrl:]]'),
    priority integer NOT NULL CHECK (priority BETWEEN 1 AND 999),
    notes text NOT NULL CHECK (notes=btrim(notes) AND length(notes)<=500 AND notes !~ '[[:cntrl:]]'),
    archived boolean NOT NULL,
    lines jsonb NOT NULL CHECK (CASE WHEN jsonb_typeof(lines)='array' THEN jsonb_array_length(lines) BETWEEN 1 AND 500 ELSE false END),
    PRIMARY KEY (project_id,revision)
);

CREATE FUNCTION brickvault.guard_build_project_revision() RETURNS trigger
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

    -- Retiring an unchanged plan copies its historical snapshots. Never bind an
    -- obsolete requirement to a new identity merely to take it out of the queue.
    IF NEW.archived AND NEW.revision > 1 THEN
        SELECT * INTO prior FROM brickvault.build_project_revisions
        WHERE project_id=NEW.project_id AND revision=NEW.revision-1;

        IF NOT prior.archived AND (NEW.name,NEW.priority,NEW.notes) = (prior.name,prior.priority,prior.notes)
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

CREATE FUNCTION brickvault.require_build_project_revision() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    IF NOT EXISTS (SELECT FROM brickvault.build_project_revisions WHERE command_id=NEW.command_id) THEN
        RAISE check_violation USING CONSTRAINT='build_project_receipt_required';
    END IF;
    RETURN NULL;
END $$;

CREATE FUNCTION brickvault.protect_build_project_revision() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    RAISE check_violation USING CONSTRAINT='immutable_build_project_revision';
END $$;

CREATE TRIGGER guard_build_project_revision BEFORE INSERT ON brickvault.build_project_revisions
    FOR EACH ROW EXECUTE FUNCTION brickvault.guard_build_project_revision();
CREATE CONSTRAINT TRIGGER require_build_project_revision AFTER INSERT ON brickvault.commands
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.kind='build-project')
    EXECUTE FUNCTION brickvault.require_build_project_revision();
CREATE TRIGGER protect_build_project_revision BEFORE UPDATE OR DELETE ON brickvault.build_project_revisions
    FOR EACH ROW EXECUTE FUNCTION brickvault.protect_build_project_revision();
CREATE TRIGGER protect_build_project_history BEFORE TRUNCATE ON brickvault.build_project_revisions
    FOR EACH STATEMENT EXECUTE FUNCTION brickvault.protect_build_project_revision();

REVOKE ALL ON brickvault.build_project_revisions FROM PUBLIC,bv_api,bv_worker;
REVOKE ALL ON FUNCTION brickvault.guard_build_project_revision(),brickvault.require_build_project_revision(),
    brickvault.protect_build_project_revision() FROM PUBLIC,bv_api,bv_worker;
GRANT SELECT,INSERT ON brickvault.build_project_revisions TO bv_api;
