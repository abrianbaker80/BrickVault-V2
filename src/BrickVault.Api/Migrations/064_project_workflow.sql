-- Prior entries have no recorded status or permanent-use decision. Never
-- rewrite them or manufacture a completion or a stock event from an edit.
ALTER TABLE brickvault.build_project_revisions
    ADD COLUMN build_status text CHECK (build_status IN ('planned','in-progress','paused','completed')),
    ADD COLUMN permanent_use text CHECK (permanent_use IN ('undecided','personal','resale')),
    ADD CONSTRAINT project_workflow_pair CHECK ((build_status IS NULL)=(permanent_use IS NULL));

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
