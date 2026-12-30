-- Preserve the schema 6 view and all earlier holds. A purpose alone never identifies a plan.
ALTER TABLE brickvault.stock_build_holds
    ADD COLUMN project_id uuid,
    ADD COLUMN project_revision integer,
    ADD CONSTRAINT hold_project_revision FOREIGN KEY (project_id,project_revision)
        REFERENCES brickvault.build_project_revisions(project_id,revision) MATCH FULL;
CREATE INDEX stock_hold_project ON brickvault.stock_build_holds(project_id,position_id)
    WHERE project_id IS NOT NULL;

-- A purchase revision serializes changes to one receipt. The project lock also
-- serializes holds on different receipts with each other and with plan edits.
CREATE FUNCTION brickvault.guard_project_hold() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    plan brickvault.build_project_revisions%ROWTYPE;
    item uuid;
    item_revision integer;
    required_count integer;
    already_held bigint;
BEGIN
    IF NEW.project_id IS NULL AND NEW.project_revision IS NULL THEN RETURN NEW; END IF;
    PERFORM pg_advisory_xact_lock(8503,hashtext(NEW.project_id::text));
    SELECT * INTO plan FROM brickvault.build_project_revisions
        WHERE project_id=NEW.project_id ORDER BY revision DESC LIMIT 1;
    IF NOT FOUND OR plan.archived OR plan.revision IS DISTINCT FROM NEW.project_revision OR plan.name<>NEW.purpose THEN
        RAISE check_violation USING CONSTRAINT='project_hold_stale';
    END IF;
    SELECT catalog_id,catalog_revision INTO item,item_revision
        FROM brickvault.current_placement_stock WHERE id=NEW.position_id AND purchase_id=NEW.purchase_id;
    SELECT (value->>'quantity')::integer INTO required_count
        FROM jsonb_array_elements(plan.lines)
        WHERE (value#>>'{catalog,id}')::uuid=item AND (value#>>'{catalog,revision}')::integer=item_revision;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='project_hold_mismatch'; END IF;

    SELECT COALESCE(sum(h.remaining_quantity),0) INTO already_held
        FROM brickvault.stock_build_holds link JOIN brickvault.current_build_holds h ON h.id=link.id
        JOIN brickvault.placement_positions p ON p.id=h.position_id
        WHERE link.project_id=NEW.project_id AND p.catalog_id=item AND p.catalog_revision=item_revision;
    IF NEW.quantity + already_held > required_count THEN
        RAISE check_violation USING CONSTRAINT='project_hold_limit';
    END IF;
    RETURN NEW;
END $$;

-- This trigger runs after guard_build_project_revision has prepared the
-- immutable catalog snapshots. Outstanding pieces must remain accounted for.
CREATE FUNCTION brickvault.guard_project_edit_holds() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    PERFORM pg_advisory_xact_lock(8503,hashtext(NEW.project_id::text));
    IF EXISTS (
        WITH held AS (
            SELECT p.catalog_id,p.catalog_revision,sum(h.remaining_quantity) AS quantity
            FROM brickvault.stock_build_holds link JOIN brickvault.current_build_holds h ON h.id=link.id
            JOIN brickvault.placement_positions p ON p.id=h.position_id
            WHERE link.project_id=NEW.project_id AND h.remaining_quantity>0
            GROUP BY p.catalog_id,p.catalog_revision
        )
        SELECT FROM held WHERE NEW.archived OR NOT EXISTS (
            SELECT FROM jsonb_array_elements(NEW.lines)
            WHERE (value#>>'{catalog,id}')::uuid=held.catalog_id
              AND (value#>>'{catalog,revision}')::integer=held.catalog_revision
              AND (value->>'quantity')::integer>=held.quantity
        )
    ) THEN RAISE check_violation USING CONSTRAINT='project_holds_outstanding'; END IF;
    RETURN NEW;
END $$;

CREATE FUNCTION brickvault.protect_project_hold() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    RAISE check_violation USING CONSTRAINT='immutable_build_hold';
END $$;

CREATE TRIGGER guard_project_hold BEFORE INSERT ON brickvault.stock_build_holds
    FOR EACH ROW EXECUTE FUNCTION brickvault.guard_project_hold();
CREATE TRIGGER guard_project_edit_holds BEFORE INSERT ON brickvault.build_project_revisions
    FOR EACH ROW EXECUTE FUNCTION brickvault.guard_project_edit_holds();
CREATE TRIGGER protect_project_hold BEFORE UPDATE OR DELETE ON brickvault.stock_build_holds
    FOR EACH ROW EXECUTE FUNCTION brickvault.protect_project_hold();
CREATE TRIGGER protect_project_hold_history BEFORE TRUNCATE ON brickvault.stock_build_holds
    FOR EACH STATEMENT EXECUTE FUNCTION brickvault.protect_project_hold();
REVOKE ALL ON FUNCTION brickvault.guard_project_hold(),brickvault.guard_project_edit_holds(),
    brickvault.protect_project_hold() FROM PUBLIC,bv_api,bv_worker;
