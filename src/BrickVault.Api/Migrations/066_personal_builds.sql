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
     'storage-policy','storage-item','storage-bin','build-project','project-checkout','project-return','project-use'));

-- A description edit must not strand a checkout. Keep the receipt revision
-- on the returned position. Review both descriptions and require every
-- other identity field to agree with the original project snapshot.
ALTER TABLE brickvault.project_custody ADD COLUMN reviewed_catalog_revision integer
    CHECK (reviewed_catalog_revision IS NULL OR (inspected AND reviewed_catalog_revision>0));

CREATE FUNCTION brickvault.check_return_identity() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM brickvault.stock_build_hold_releases r
        JOIN brickvault.stock_build_holds h ON h.id=r.hold_id
        JOIN brickvault.placement_positions p ON p.id=h.position_id
        JOIN brickvault.catalog c ON c.id=p.catalog_id AND c.integration_eligible
        JOIN brickvault.build_project_revisions plan ON plan.project_id=NEW.project_id AND plan.revision=NEW.project_revision
        CROSS JOIN LATERAL jsonb_array_elements(plan.lines) line
        WHERE r.id=NEW.release_id AND (line#>>'{catalog,id}')::uuid=c.id
          AND (line#>>'{catalog,revision}')::integer=p.catalog_revision
          AND ((c.revision=p.catalog_revision AND NEW.reviewed_catalog_revision IS NULL)
            OR (c.revision=NEW.reviewed_catalog_revision AND c.revision>p.catalog_revision
              AND (brickvault.part_out_catalog_snapshot(c) - ARRAY['name','revision']) =
                  ((line->'catalog') - ARRAY['name','revision'])))
        FOR SHARE OF c
    ) THEN RAISE check_violation USING CONSTRAINT='project_return_identity'; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER check_return_identity BEFORE INSERT ON brickvault.project_custody
    FOR EACH ROW WHEN (NEW.inspected) EXECUTE FUNCTION brickvault.check_return_identity();
REVOKE ALL ON FUNCTION brickvault.check_return_identity() FROM PUBLIC,bv_api,bv_worker;

-- A consumption is one permanent posting on one project. Each input points
-- back to its checked-out hold through the final release of that hold.
CREATE TABLE brickvault.project_consumptions (
    command_id uuid PRIMARY KEY REFERENCES brickvault.audit(command_id),
    project_id uuid NOT NULL UNIQUE,
    project_revision integer NOT NULL,
    completion_id uuid NOT NULL UNIQUE REFERENCES brickvault.build_project_revisions(command_id),
    FOREIGN KEY (project_id,project_revision) REFERENCES brickvault.build_project_revisions(project_id,revision)
);
CREATE TABLE brickvault.project_consumption_inputs (
    command_id uuid NOT NULL REFERENCES brickvault.project_consumptions(command_id),
    ordinal integer NOT NULL CHECK (ordinal>0),
    release_id uuid NOT NULL UNIQUE REFERENCES brickvault.stock_build_hold_releases(id),
    position_id uuid NOT NULL REFERENCES brickvault.placement_positions(id),
    delivery_id uuid NOT NULL REFERENCES brickvault.deliveries(id),
    location_code text NOT NULL,
    quantity integer NOT NULL CHECK (quantity BETWEEN 1 AND 1000000),
    basis_slots int4multirange NOT NULL,
    item_cost_minor numeric,
    PRIMARY KEY (command_id,ordinal)
);
CREATE INDEX project_use_position ON brickvault.project_consumption_inputs(position_id);
CREATE INDEX project_use_delivery ON brickvault.project_consumption_inputs(delivery_id);

CREATE OR REPLACE VIEW brickvault.current_placement_stock AS
SELECT p.*,o.delivery_id,
    (p.introduced_quantity + COALESCE((SELECT sum(delta) FROM brickvault.fulfillment_bin_deltas fd WHERE fd.position_id=p.id),0)
        - COALESCE((SELECT sum(t.quantity) FROM brickvault.placement_transfers t WHERE t.source_position_id=p.id),0)
        - COALESCE((SELECT sum(l.lost_quantity) FROM brickvault.stock_loss_postings l WHERE l.position_id=p.id),0)
        + COALESCE((SELECT sum(r.saleable_quantity+r.quarantine_quantity)
                    FROM brickvault.stock_loss_recoveries r WHERE r.position_id=p.id AND r.result_position_id=p.id),0)
        - COALESCE((SELECT sum(x.quantity) FROM brickvault.stock_part_outs x WHERE x.source_position_id=p.id),0)
        - COALESCE((SELECT sum(i.quantity) FROM brickvault.figure_inputs i WHERE i.source_position_id=p.id),0)
        - COALESCE((SELECT sum(i.quantity) FROM brickvault.project_consumption_inputs i WHERE i.position_id=p.id),0)
        - COALESCE((SELECT sum(s.quantity) FROM brickvault.set_position_inspections s
                    WHERE s.source_position_id=p.id AND s.result_position_id<>s.source_position_id),0))::integer AS quantity
FROM brickvault.placement_positions p JOIN brickvault.placements o ON o.id=p.origin_placement_id;

CREATE OR REPLACE VIEW brickvault.stock_position_physical_deltas AS
SELECT t.source_position_id AS position_id,c.revision,-t.quantity AS delta
FROM brickvault.placement_transfers t JOIN brickvault.commands c ON c.command_id=t.command_id
UNION ALL
SELECT l.position_id,c.revision,-l.lost_quantity
FROM brickvault.stock_loss_postings l JOIN brickvault.commands c ON c.command_id=l.command_id
UNION ALL
SELECT r.position_id,c.revision,r.saleable_quantity+r.quarantine_quantity
FROM brickvault.stock_loss_recoveries r JOIN brickvault.commands c ON c.command_id=r.command_id WHERE r.result_position_id=r.position_id
UNION ALL
SELECT p.source_position_id,c.revision,-p.quantity
FROM brickvault.stock_part_outs p JOIN brickvault.commands c ON c.command_id=p.command_id
UNION ALL
SELECT i.source_position_id,i.purchase_revision,-i.quantity FROM brickvault.figure_inputs i
UNION ALL
SELECT s.source_position_id,c.revision,-s.quantity FROM brickvault.set_position_inspections s
JOIN brickvault.commands c ON c.command_id=s.command_id WHERE s.result_position_id<>s.source_position_id
UNION ALL
SELECT i.position_id,r.expected_purchase_revision+1,-i.quantity FROM brickvault.project_consumption_inputs i
JOIN brickvault.stock_build_hold_releases r ON r.id=i.release_id
UNION ALL SELECT fd.position_id,rev.revision,fd.delta FROM brickvault.fulfillment_bin_deltas fd
JOIN brickvault.placement_positions p ON p.id=fd.position_id JOIN brickvault.fulfillment_bin_revisions rev
 ON rev.event_id=fd.event_id AND rev.purchase_id=p.purchase_id WHERE fd.delta<>0;

CREATE OR REPLACE FUNCTION brickvault.open_stock_basis_slots(layer uuid)
RETURNS int4multirange LANGUAGE sql STABLE STRICT SET search_path=pg_catalog AS $$
    SELECT int4multirange(int4range(0,d.quantity,'[)'))
        - COALESCE((SELECT range_agg(b.basis_slots) FROM brickvault.active_stock_loss_basis b WHERE b.delivery_id=d.id),'{}'::int4multirange)
        - COALESCE((SELECT range_agg(p.basis_slots) FROM brickvault.stock_part_outs p WHERE p.source_delivery_id=d.id),'{}'::int4multirange)
        - COALESCE((SELECT range_agg(f.basis_slots) FROM brickvault.figure_consumption f WHERE f.source_delivery_id=d.id),'{}'::int4multirange)
        - COALESCE((SELECT range_agg(i.basis_slots) FROM brickvault.project_consumption_inputs i WHERE i.delivery_id=d.id),'{}'::int4multirange)
        - COALESCE((SELECT range_agg(b.slots) FROM brickvault.fulfillment_shipped_basis b JOIN brickvault.current_placement_stock p
                ON p.id=b.position_id WHERE p.delivery_id=d.id),'{}'::int4multirange)
    FROM brickvault.deliveries d WHERE d.id=layer;
$$;

CREATE OR REPLACE VIEW brickvault.delivery_part_out_balances AS
SELECT d.id AS delivery_id,coalesce(child.part_out_id,repair.id) AS parent_transformation_id,
    coalesce(parent.source_delivery_id,repair.bag_delivery_id) AS source_delivery_id,
    parent.source_position_id,used.quantity AS transformed_out_quantity,
    CASE WHEN d.item_cost_minor IS NOT NULL THEN used.basis END AS transformed_out_item_cost_minor
FROM brickvault.deliveries d
LEFT JOIN brickvault.stock_part_out_outputs child ON child.delivery_id=d.id
LEFT JOIN brickvault.stock_part_outs parent ON parent.id=child.part_out_id
LEFT JOIN brickvault.figure_repairs repair ON repair.output_delivery_id=d.id
CROSS JOIN LATERAL (
    SELECT COALESCE(sum(x.quantity),0)::integer AS quantity,
        COALESCE(sum(x.source_item_cost_minor),0) AS basis
    FROM (
        SELECT quantity,source_item_cost_minor FROM brickvault.stock_part_outs WHERE source_delivery_id=d.id
        UNION ALL SELECT quantity,source_item_cost_minor FROM brickvault.figure_consumption WHERE source_delivery_id=d.id
        UNION ALL SELECT quantity,item_cost_minor FROM brickvault.project_consumption_inputs WHERE delivery_id=d.id
    ) x
) used;

CREATE OR REPLACE FUNCTION brickvault.require_project_custody() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF TG_TABLE_NAME='commands' THEN
        IF NOT EXISTS (SELECT FROM brickvault.project_custody WHERE command_id=NEW.command_id) THEN
            RAISE check_violation USING CONSTRAINT='project_custody_invalid';
        END IF;
    ELSIF EXISTS (SELECT FROM brickvault.project_custody WHERE replacement_hold_id=NEW.hold_id)
      AND NOT EXISTS (SELECT FROM brickvault.project_custody WHERE release_id=NEW.id AND inspected)
      AND NOT EXISTS (SELECT FROM brickvault.project_custody_exceptions WHERE release_id=NEW.id)
      AND NOT EXISTS (SELECT FROM brickvault.project_consumption_inputs WHERE release_id=NEW.id) THEN
        RAISE check_violation USING CONSTRAINT='project_inspection_required';
    END IF;
    RETURN NULL;
END $$;

CREATE FUNCTION brickvault.guard_project_consumption() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    bins uuid[];
BEGIN
    PERFORM pg_advisory_xact_lock(8503,hashtext(NEW.project_id::text));
    IF NOT EXISTS (
        SELECT FROM brickvault.build_project_revisions plan
        JOIN brickvault.build_project_revisions done ON done.project_id=plan.project_id AND done.revision=plan.revision+1
        JOIN brickvault.commands child ON child.command_id=done.command_id
        JOIN brickvault.commands parent ON parent.command_id=NEW.command_id
        WHERE plan.project_id=NEW.project_id AND plan.revision=NEW.project_revision
          AND plan.build_status='in-progress' AND plan.permanent_use='personal' AND NOT plan.archived
          AND done.command_id=NEW.completion_id AND done.build_status='completed' AND done.permanent_use='personal'
          AND NOT done.archived AND done.color_change IS NULL
          AND (done.lines,done.name,done.notes,done.priority)=(plan.lines,plan.name,plan.notes,plan.priority)
          AND done.revision=(SELECT max(revision) FROM brickvault.build_project_revisions WHERE project_id=plan.project_id)
          AND child.kind='build-project' AND parent.kind='project-use' AND child.entity_id=plan.project_id
          AND parent.entity_id=plan.project_id AND child.revision=done.revision AND parent.revision=done.revision
          AND done.xmin=pg_current_xact_id()::xid AND child.xmin=done.xmin AND parent.xmin=done.xmin
    ) THEN RAISE check_violation USING CONSTRAINT='project_use_invalid'; END IF;

    -- The release writers already hold the purchase locks. Lock the affected
    -- bins together in the same order as other physical and capacity writers.
    SELECT array_agg(DISTINCT h.location_id) INTO bins FROM brickvault.stock_build_holds h
    JOIN brickvault.stock_build_hold_releases r ON r.hold_id=h.id
    WHERE h.project_id=NEW.project_id AND r.xmin=pg_current_xact_id()::xid;
    PERFORM 1 FROM brickvault.locations WHERE id=ANY(bins) ORDER BY id FOR SHARE;
    PERFORM brickvault.lock_location_capacity_fences(bins);
    RETURN NEW;
END $$;

CREATE FUNCTION brickvault.guard_project_consumption_input() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    bin uuid;
    receipt brickvault.deliveries%ROWTYPE;
    expected_slots int4multirange;
BEGIN
    -- Validate insertion order as well as the recorded order: an earlier
    -- ordinal must receive the earlier open slots when a receipt is shared.
    IF NEW.ordinal<>COALESCE((SELECT max(ordinal) FROM brickvault.project_consumption_inputs
            WHERE command_id=NEW.command_id),0)+1 THEN
        RAISE check_violation USING CONSTRAINT='project_use_invalid';
    END IF;
    SELECT p.location_id INTO bin
    FROM brickvault.project_consumptions parent
    JOIN brickvault.stock_build_hold_releases r ON r.id=NEW.release_id
    JOIN brickvault.stock_build_holds h ON h.id=r.hold_id AND h.project_id=parent.project_id
    JOIN brickvault.project_custody x ON x.replacement_hold_id=h.id AND x.project_id=h.project_id
    JOIN brickvault.current_placement_stock p ON p.id=x.transfer_id AND p.id=h.position_id AND p.location_id=h.location_id
    JOIN brickvault.commands rc ON rc.command_id=r.command_id
    LEFT JOIN brickvault.current_position_quarantine q ON q.position_id=p.id
    LEFT JOIN brickvault.current_buyer_reservation_totals buyers ON buyers.position_id=p.id
    WHERE parent.command_id=NEW.command_id AND parent.xmin=pg_current_xact_id()::xid
      AND r.xmin=parent.xmin AND rc.xmin=r.xmin AND rc.kind='hold-release' AND rc.entity_id=r.id
      AND rc.revision=r.expected_purchase_revision+1 AND r.shortage_id IS NULL AND r.expected_observation_id IS NULL
      AND p.id=NEW.position_id AND p.purchase_id=r.purchase_id AND p.delivery_id=NEW.delivery_id
      AND r.quantity=NEW.quantity AND r.quantity=h.quantity-COALESCE((
          SELECT sum(prev.quantity) FROM brickvault.stock_build_hold_releases prev
          WHERE prev.hold_id=h.id AND prev.expected_purchase_revision<r.expected_purchase_revision),0)
      AND p.quantity-COALESCE(q.quantity,0)-COALESCE(buyers.quantity,0)
          -COALESCE((SELECT sum(quantity) FROM brickvault.current_offer_backing WHERE placement_id=p.id),0)
          -COALESCE((SELECT sum(remaining_quantity) FROM brickvault.current_build_holds WHERE position_id=p.id),0)>=NEW.quantity
      AND NOT EXISTS (SELECT FROM brickvault.stock_shortage_cases WHERE position_id=p.id AND resolved_by_command_id IS NULL)
      AND NOT EXISTS (SELECT FROM brickvault.customer_priority_positions WHERE position_id=p.id);
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='project_use_invalid'; END IF;
    -- Keep the exact spelling submitted for replay, including registered aliases.
    PERFORM brickvault.confirm_location_label(bin,NEW.location_code,false,'project_use_invalid');

    -- The receipt is the cost layer, even when two checked-out bins share it.
    -- The purchase lock serializes other users of these receipt slots.
    SELECT * INTO STRICT receipt FROM brickvault.deliveries WHERE id=NEW.delivery_id;
    expected_slots:=brickvault.slice_basis_slots(brickvault.open_stock_basis_slots(receipt.id),0,NEW.quantity);
    IF expected_slots IS DISTINCT FROM NEW.basis_slots
       OR (SELECT COALESCE(sum(upper(span)-lower(span)),0) FROM unnest(expected_slots) span)<>NEW.quantity
       OR NEW.item_cost_minor IS DISTINCT FROM brickvault.basis_slot_amount(expected_slots,receipt.quantity,
           receipt.item_cost_minor,receipt.item_cost_extra_digits) THEN
        RAISE check_violation USING CONSTRAINT='project_use_invalid';
    END IF;
    RETURN NEW;
END $$;

-- Check the whole posting after every release and input is visible. The
-- requirement snapshots on the original plan include the exact revision.
CREATE FUNCTION brickvault.require_project_consumption() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    requirements jsonb;
BEGIN
    -- The final input rechecks the complete posting even if a writer forces
    -- deferred constraints early and appends another input in the same transaction.
    IF TG_TABLE_NAME='project_consumption_inputs' THEN
        IF EXISTS (SELECT FROM brickvault.project_consumption_inputs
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
        ), used AS (
            SELECT p.catalog_id,p.catalog_revision,sum(i.quantity) AS quantity
            FROM brickvault.project_consumption_inputs i JOIN brickvault.placement_positions p ON p.id=i.position_id
            WHERE i.command_id=NEW.command_id GROUP BY p.catalog_id,p.catalog_revision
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
        SELECT FROM brickvault.project_consumption_inputs i WHERE i.command_id=NEW.command_id AND (
            EXISTS (SELECT FROM brickvault.project_custody WHERE release_id=i.release_id)
            OR EXISTS (SELECT FROM brickvault.project_custody_exceptions WHERE release_id=i.release_id))
    ) THEN RAISE check_violation USING CONSTRAINT='project_use_invalid'; END IF;
    RETURN NULL;
END $$;

CREATE FUNCTION brickvault.reject_consumed_release() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF EXISTS (SELECT FROM brickvault.project_consumption_inputs WHERE release_id=NEW.release_id) THEN
        RAISE check_violation USING CONSTRAINT='project_use_invalid';
    END IF;
    RETURN NULL;
END $$;

CREATE FUNCTION brickvault.guard_consumed_project_edit() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF EXISTS (
        SELECT FROM brickvault.project_consumptions use_record
        JOIN brickvault.build_project_revisions done ON done.command_id=use_record.completion_id
        JOIN brickvault.build_project_revisions prior ON prior.project_id=NEW.project_id AND prior.revision=NEW.revision-1
        WHERE use_record.project_id=NEW.project_id AND (NEW.build_status IS DISTINCT FROM 'completed'
            OR NEW.permanent_use IS DISTINCT FROM 'personal' OR NEW.lines IS DISTINCT FROM done.lines
            OR NEW.color_change IS NOT NULL OR prior.archived OR NOT NEW.archived
            OR (NEW.name,NEW.priority,NEW.notes) IS DISTINCT FROM (done.name,done.priority,done.notes))
    ) THEN RAISE check_violation USING CONSTRAINT='project_use_invalid'; END IF;
    RETURN NULL;
END $$;

CREATE FUNCTION brickvault.protect_project_consumption() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    RAISE check_violation USING CONSTRAINT='project_use_invalid';
END $$;

CREATE TRIGGER guard_project_consumption BEFORE INSERT ON brickvault.project_consumptions
    FOR EACH ROW EXECUTE FUNCTION brickvault.guard_project_consumption();
CREATE TRIGGER guard_project_consumption_input BEFORE INSERT ON brickvault.project_consumption_inputs
    FOR EACH ROW EXECUTE FUNCTION brickvault.guard_project_consumption_input();
CREATE CONSTRAINT TRIGGER require_project_consumption AFTER INSERT ON brickvault.commands
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.kind='project-use')
    EXECUTE FUNCTION brickvault.require_project_consumption();
CREATE CONSTRAINT TRIGGER require_complete_project_inputs AFTER INSERT ON brickvault.project_consumption_inputs
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION brickvault.require_project_consumption();
CREATE TRIGGER reject_consumed_release AFTER INSERT ON brickvault.project_custody
    FOR EACH ROW EXECUTE FUNCTION brickvault.reject_consumed_release();
CREATE TRIGGER reject_consumed_release AFTER INSERT ON brickvault.project_custody_exceptions
    FOR EACH ROW EXECUTE FUNCTION brickvault.reject_consumed_release();
CREATE TRIGGER guard_consumed_project_edit AFTER INSERT ON brickvault.build_project_revisions
    FOR EACH ROW EXECUTE FUNCTION brickvault.guard_consumed_project_edit();
CREATE TRIGGER protect_project_consumption BEFORE UPDATE OR DELETE ON brickvault.project_consumptions
    FOR EACH ROW EXECUTE FUNCTION brickvault.protect_project_consumption();
CREATE TRIGGER protect_project_consumption_inputs BEFORE UPDATE OR DELETE ON brickvault.project_consumption_inputs
    FOR EACH ROW EXECUTE FUNCTION brickvault.protect_project_consumption();
CREATE TRIGGER protect_project_consumption_history BEFORE TRUNCATE ON brickvault.project_consumptions
    FOR EACH STATEMENT EXECUTE FUNCTION brickvault.protect_project_consumption();
CREATE TRIGGER protect_project_input_history BEFORE TRUNCATE ON brickvault.project_consumption_inputs
    FOR EACH STATEMENT EXECUTE FUNCTION brickvault.protect_project_consumption();
REVOKE ALL ON brickvault.project_consumptions,brickvault.project_consumption_inputs FROM PUBLIC,bv_api,bv_worker;
GRANT SELECT,INSERT ON brickvault.project_consumptions,brickvault.project_consumption_inputs TO bv_api;
REVOKE ALL ON FUNCTION brickvault.guard_project_consumption(),brickvault.guard_project_consumption_input(),
    brickvault.require_project_consumption(),brickvault.reject_consumed_release(),
    brickvault.guard_consumed_project_edit(),brickvault.protect_project_consumption()
    FROM PUBLIC,bv_api,bv_worker;
