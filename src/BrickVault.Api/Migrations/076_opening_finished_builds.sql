-- Record the intended destination before any opening hold is retired. All
-- input and output bins can then take their capacity fences in one order.
ALTER TABLE brickvault.project_opening_consumption_inputs
    ADD COLUMN output_location_id uuid REFERENCES brickvault.locations(id);
GRANT INSERT (output_location_id) ON brickvault.project_opening_consumption_inputs TO bv_api;

CREATE OR REPLACE FUNCTION brickvault.guard_project_opening_consumption_input() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    plan brickvault.build_project_revisions%ROWTYPE;
    held brickvault.current_project_opening_reservations%ROWTYPE;
    origin brickvault.project_opening_local_state%ROWTYPE;
    control brickvault.financial_opening_controls%ROWTYPE;
    observations brickvault.opening_verified_passes%ROWTYPE;
    bins uuid[];
BEGIN
    IF current_setting('transaction_isolation') NOT IN ('read committed','read uncommitted') THEN
        RAISE check_violation USING CONSTRAINT='project_use_invalid';
    END IF;
    PERFORM pg_advisory_xact_lock_shared(471139,145);
    PERFORM pg_advisory_xact_lock(471139,64);
    PERFORM pg_advisory_xact_lock(471139,65);
    PERFORM pg_advisory_xact_lock(471139,66);
    PERFORM pg_advisory_xact_lock(471139,63);
    PERFORM pg_advisory_xact_lock(8503,hashtext(NEW.project_id::text));

    SELECT * INTO plan FROM brickvault.build_project_revisions WHERE project_id=NEW.project_id ORDER BY revision DESC LIMIT 1;
    IF NOT FOUND OR plan.revision IS DISTINCT FROM NEW.project_revision OR plan.archived
       OR plan.build_status IS DISTINCT FROM 'in-progress' OR coalesce(plan.permanent_use,'') NOT IN ('personal','resale')
       OR ((plan.permanent_use='resale') IS DISTINCT FROM (NEW.output_location_id IS NOT NULL))
       OR EXISTS (SELECT FROM brickvault.project_opening_consumption_inputs i WHERE i.command_id=NEW.command_id
                   AND i.output_location_id IS DISTINCT FROM NEW.output_location_id)
       OR EXISTS (SELECT FROM brickvault.project_consumptions p WHERE p.project_id=NEW.project_id OR p.command_id=NEW.command_id)
       OR EXISTS (SELECT FROM brickvault.current_project_opening_links WHERE project_id=NEW.project_id)
       OR NEW.ordinal<>coalesce((SELECT max(i.ordinal) FROM brickvault.project_opening_consumption_inputs i
                                 WHERE i.command_id=NEW.command_id),0)+1
    THEN RAISE check_violation USING CONSTRAINT='project_use_invalid'; END IF;

    -- Freeze every bin in the posting before the first input disappears.
    -- An existing receipt release in this transaction still needs its fence.
    IF NEW.ordinal=1 THEN
        SELECT array_agg(DISTINCT q.bin ORDER BY q.bin) INTO bins
        FROM (
            SELECT location_id AS bin FROM brickvault.project_opening_custody WHERE project_id=NEW.project_id
            UNION ALL SELECT project_location_id FROM brickvault.project_opening_custody WHERE project_id=NEW.project_id
            UNION ALL SELECT NEW.output_location_id WHERE NEW.output_location_id IS NOT NULL
            UNION ALL
            SELECT h.location_id FROM brickvault.stock_build_holds h
            WHERE h.project_id=NEW.project_id AND (
                EXISTS (SELECT FROM brickvault.current_build_holds c WHERE c.id=h.id)
                OR EXISTS (SELECT FROM brickvault.stock_build_hold_releases r
                           WHERE r.hold_id=h.id AND r.xmin=pg_current_xact_id()::xid))
        ) q;
        PERFORM 1 FROM brickvault.catalog
        WHERE id IN (SELECT (line#>>'{catalog,id}')::uuid FROM jsonb_array_elements(plan.lines) line)
        ORDER BY id FOR SHARE;
        PERFORM 1 FROM brickvault.locations WHERE id=ANY(bins) ORDER BY id FOR SHARE;
        PERFORM brickvault.lock_location_capacity_fences(bins);
        PERFORM 1 FROM brickvault.bin_lock_policy_fence WHERE singleton FOR SHARE;
        IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='project_use_invalid'; END IF;
    END IF;

    SELECT * INTO held FROM brickvault.current_project_opening_reservations WHERE hold_id=NEW.hold_id;
    IF NOT FOUND OR NOT held.credited OR
       (held.revision,held.project_id,held.run_id,held.position_id,held.project_location_id,held.remaining_quantity,held.checked_out)
       IS DISTINCT FROM (NEW.expected_revision,NEW.project_id,NEW.run_id,NEW.position_id,NEW.location_id,NEW.quantity,NEW.quantity)
    THEN RAISE check_violation USING CONSTRAINT='project_use_invalid'; END IF;

    PERFORM brickvault.confirm_location_label(NEW.location_id,NEW.location_code,true,'project_use_invalid');
    PERFORM 1 FROM brickvault.locations WHERE (id,revision)=(NEW.location_id,NEW.location_revision) FOR SHARE;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='project_use_invalid'; END IF;

    SELECT line->'catalog' INTO NEW.catalog FROM jsonb_array_elements(plan.lines) line
    WHERE ((line#>>'{catalog,id}')::uuid,(line#>>'{catalog,revision}')::integer)=(held.catalog_id,held.catalog_revision);
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='project_use_invalid'; END IF;

    SELECT * INTO origin FROM brickvault.project_opening_local_state s
    WHERE (s.run_id,s.position_id,s.location_id,s.listing,s.catalog_id,s.catalog_revision)=
          (held.run_id,held.position_id,held.location_id,held.listing,held.catalog_id,held.catalog_revision);
    IF NOT FOUND OR NOT origin.count_ok OR NOT origin.current_identity OR origin.customer_movement_version<>0
       OR NOT EXISTS (
           SELECT FROM brickvault.physical_stock_positions b WHERE b.origin='opening-project'
             AND (b.position_id,b.location_id,b.catalog_id,b.catalog_revision,b.quantity)=
                 (NEW.hold_id,NEW.location_id,held.catalog_id,held.catalog_revision,NEW.quantity))
    THEN RAISE check_violation USING CONSTRAINT='project_use_invalid'; END IF;

    SELECT a.* INTO control
    FROM brickvault.financial_opening_controls a
    JOIN brickvault.opening_current_stock s USING(run_id,position_id,location_id,listing)
    WHERE (a.run_id,a.position_id,a.location_id,a.listing,a.catalog_id,a.catalog_revision)=
          (origin.run_id,origin.position_id,origin.location_id,origin.listing,origin.catalog_id,origin.catalog_revision)
      AND a.quantity=origin.quantity AND a.quantity=s.on_hand+s.shipped+s.consumed_units
      AND s.on_hand=s.build_units+s.customer_units+s.unclaimed_units
      AND (a.build_units,a.customer_units-a.shipped,a.unclaimed_units,a.shipped,a.consumed_units,a.consumed_cost,a.currency)
          =(s.build_units,s.customer_units,s.unclaimed_units,s.shipped,s.consumed_units,s.consumed_cost,s.currency)
      AND a.recorded_cost=s.on_hand_cost+s.shipped_cost+s.consumed_cost AND a.shipped_minor=s.shipped_cost*100
      AND a.project_checked_out BETWEEN NEW.quantity AND s.build_units
      AND a.project_checked_out=(SELECT sum(h.checked_out) FROM brickvault.project_opening_custody h
              WHERE (h.run_id,h.position_id,h.location_id,h.listing)=(a.run_id,a.position_id,a.location_id,a.listing))
      AND a.in_custody BETWEEN 0 AND s.customer_units
      AND least(s.unclaimed_units,s.customer_units,s.build_units,s.consumed_units)>=0
      AND s.on_hand-a.in_custody-a.project_checked_out=origin.ledger_quantity
      AND a.unit_cost>0
      AND origin.ledger_quantity=coalesce((SELECT b.quantity FROM brickvault.physical_stock_positions b
              WHERE b.origin='opening' AND (b.position_id,b.location_id,b.catalog_id,b.catalog_revision)=
                    (origin.position_id,origin.location_id,origin.catalog_id,origin.catalog_revision)),0);
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='project_use_invalid'; END IF;

    -- Checkout retained protection. Revalidate the listing and buyer scope
    -- before the irreversible stock and cost posting.
    SELECT * INTO observations FROM brickvault.opening_verified_passes WHERE run_id=NEW.run_id;
    NEW.recorded_at:=clock_timestamp();
    IF NOT FOUND OR observations.sweep_start+interval '5 minutes'<=NEW.recorded_at THEN
        RAISE check_violation USING CONSTRAINT='project_use_invalid';
    END IF;
    NEW.source_location_id:=origin.location_id;
    NEW.listing:=origin.listing;
    NEW.catalog_id:=origin.catalog_id;
    NEW.catalog_revision:=origin.catalog_revision;
    NEW.currency:=control.currency;
    NEW.unit_cost:=control.unit_cost;
    NEW.item_cost:=control.unit_cost*NEW.quantity;
    NEW.count_revision:=origin.count_revision;
    NEW.movement_version:=origin.movement_version;
    NEW.first_scan_id:=observations.first_scan_id;
    NEW.scan_id:=observations.scan_id;
    NEW.first_sweep_id:=observations.first_sweep_id;
    NEW.sweep_id:=observations.sweep_id;
    RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION brickvault.require_project_consumption() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    requirements jsonb;
BEGIN
    -- The final input rechecks the complete posting even if a writer forces
    -- deferred constraints early and appends another input in the same transaction.
    IF TG_TABLE_NAME='project_consumption_inputs' THEN
        IF EXISTS (SELECT FROM brickvault.project_consumption_inputs
                WHERE command_id=NEW.command_id AND ordinal>NEW.ordinal) THEN RETURN NULL; END IF;
    ELSIF TG_TABLE_NAME='project_opening_consumption_inputs' THEN
        IF EXISTS (SELECT FROM brickvault.project_opening_consumption_inputs
                WHERE command_id=NEW.command_id AND ordinal>NEW.ordinal) THEN RETURN NULL; END IF;
    END IF;
    SELECT plan.lines INTO requirements FROM brickvault.project_consumptions parent
    JOIN brickvault.build_project_revisions plan ON (plan.project_id,plan.revision)=(parent.project_id,parent.project_revision)
    WHERE parent.command_id=NEW.command_id;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='project_use_invalid'; END IF;

    IF EXISTS (
        WITH required AS (
            SELECT (value#>>'{catalog,id}')::uuid AS catalog_id,(value#>>'{catalog,revision}')::integer AS catalog_revision,
                (value->>'quantity')::integer AS quantity FROM jsonb_array_elements(requirements)
        ), inputs AS (
            SELECT p.catalog_id,p.catalog_revision,i.quantity
            FROM brickvault.project_consumption_inputs i JOIN brickvault.placement_positions p ON p.id=i.position_id
            WHERE i.command_id=NEW.command_id
            UNION ALL
            SELECT i.catalog_id,i.catalog_revision,i.quantity
            FROM brickvault.project_opening_consumption_inputs i WHERE i.command_id=NEW.command_id
        ), used AS (
            SELECT catalog_id,catalog_revision,sum(quantity) AS quantity FROM inputs GROUP BY catalog_id,catalog_revision
        )
        SELECT FROM required FULL JOIN used USING (catalog_id,catalog_revision)
        WHERE required.quantity IS DISTINCT FROM used.quantity
    ) OR EXISTS (
        SELECT FROM (
            SELECT i.ordinal,row_number() OVER (ORDER BY r.hold_id) AS expected
            FROM brickvault.project_consumption_inputs i JOIN brickvault.stock_build_hold_releases r ON r.id=i.release_id
            WHERE i.command_id=NEW.command_id
        ) seq WHERE seq.ordinal<>seq.expected
    ) OR EXISTS (
        SELECT FROM (
            SELECT i.ordinal,row_number() OVER (ORDER BY i.hold_id) AS expected,
                   i.project_id,i.project_revision,parent.project_id AS posted_project,parent.project_revision AS posted_revision,
                   i.xmin=parent.xmin AS same_post,plan.permanent_use,i.output_location_id,o.location_id AS posted_location_id
            FROM brickvault.project_opening_consumption_inputs i JOIN brickvault.project_consumptions parent USING(command_id)
            JOIN brickvault.build_project_revisions plan ON (plan.project_id,plan.revision)=(parent.project_id,parent.project_revision)
            LEFT JOIN brickvault.project_outputs o ON o.command_id=i.command_id
            WHERE i.command_id=NEW.command_id
        ) seq WHERE seq.ordinal<>seq.expected OR NOT seq.same_post
                 OR (seq.project_id,seq.project_revision) IS DISTINCT FROM (seq.posted_project,seq.posted_revision)
                 OR ((seq.permanent_use='resale') IS DISTINCT FROM (seq.posted_location_id IS NOT NULL))
                 OR seq.output_location_id IS DISTINCT FROM seq.posted_location_id
    ) OR EXISTS (
        SELECT FROM brickvault.project_consumption_inputs i WHERE i.command_id=NEW.command_id AND (
            EXISTS (SELECT FROM brickvault.project_custody WHERE release_id=i.release_id)
            OR EXISTS (SELECT FROM brickvault.project_custody_exceptions WHERE release_id=i.release_id))
    ) THEN RAISE check_violation USING CONSTRAINT='project_use_invalid'; END IF;
    RETURN NULL;
END $$;

CREATE OR REPLACE FUNCTION brickvault.guard_project_output() RETURNS trigger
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
    ) OR (
        NOT EXISTS (SELECT FROM brickvault.project_consumption_inputs WHERE command_id=NEW.command_id)
        AND NOT EXISTS (SELECT FROM brickvault.project_opening_consumption_inputs WHERE command_id=NEW.command_id)
    ) OR EXISTS (
        SELECT FROM brickvault.project_opening_consumption_inputs i WHERE i.command_id=NEW.command_id
          AND (i.output_location_id IS DISTINCT FROM NEW.location_id OR i.xmin<>pg_current_xact_id()::xid)
    ) THEN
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

    -- For opening stock the material left its admitted bin at checkout. The
    -- consumed bin is the recorded project bin, even for a mixed build.
    SELECT array_append(array_agg(DISTINCT input.location_id),NEW.location_id),
           coalesce(sum(input.quantity) FILTER (WHERE input.location_id=NEW.location_id),0)
    INTO bins,consumed_here FROM (
        SELECT p.location_id,i.quantity FROM brickvault.project_consumption_inputs i
        JOIN brickvault.placement_positions p ON p.id=i.position_id WHERE i.command_id=NEW.command_id
        UNION ALL
        SELECT i.location_id,i.quantity FROM brickvault.project_opening_consumption_inputs i
        WHERE i.command_id=NEW.command_id
    ) input;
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
