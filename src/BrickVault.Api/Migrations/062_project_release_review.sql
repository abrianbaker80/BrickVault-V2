-- A linked hold fixes the original plan revision. The buyer decision can
-- follow later edits. Preserve the review separately, without guessing history.
ALTER TABLE brickvault.sim_customer_demand_events
    ADD COLUMN reviewed_project_revision integer
        CHECK (reviewed_project_revision IS NULL OR (hold_release_id IS NOT NULL AND reviewed_project_revision>0));

-- Only the operator API can insert a hold release event. ReleaseHold has
-- locked the chosen plan and verified the reviewed revision in this transaction.
-- Capture it from the immutable plan history under the same project lock.
CREATE FUNCTION brickvault.capture_buyer_project_review() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
DECLARE
    selected_project uuid;
BEGIN
    SELECT h.project_id INTO STRICT selected_project
      FROM brickvault.stock_build_hold_releases r JOIN brickvault.stock_build_holds h ON h.id=r.hold_id
      WHERE r.id=NEW.hold_release_id AND r.command_id=NEW.command_id;
    IF selected_project IS NULL THEN RETURN NEW; END IF;
    PERFORM pg_advisory_xact_lock(8503,hashtext(selected_project::text));
    SELECT revision INTO STRICT NEW.reviewed_project_revision FROM brickvault.build_project_revisions
      WHERE project_id=selected_project ORDER BY revision DESC LIMIT 1;
    RETURN NEW;
END $$;
CREATE TRIGGER capture_buyer_project_review BEFORE INSERT ON brickvault.sim_customer_demand_events
    FOR EACH ROW WHEN (NEW.hold_release_id IS NOT NULL)
    EXECUTE FUNCTION brickvault.capture_buyer_project_review();
REVOKE ALL ON FUNCTION brickvault.capture_buyer_project_review() FROM PUBLIC,bv_api,bv_worker;
