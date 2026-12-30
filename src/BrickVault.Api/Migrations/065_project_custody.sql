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
     'storage-policy','storage-item','storage-bin','build-project','project-checkout','project-return'));

-- The immutable child records retain both labels, the exact receipt position,
-- quantity and purchase revision. A checkout replaces protection in the project
-- bin. An inspected return ends protection only for the quantity transferred.
CREATE TABLE brickvault.project_custody (
    command_id uuid PRIMARY KEY REFERENCES brickvault.audit(command_id),
    project_id uuid NOT NULL,
    project_revision integer NOT NULL,
    release_id uuid NOT NULL UNIQUE REFERENCES brickvault.stock_build_hold_releases(id),
    transfer_id uuid NOT NULL UNIQUE REFERENCES brickvault.placement_transfers(id),
    replacement_hold_id uuid UNIQUE REFERENCES brickvault.stock_build_holds(id),
    inspected boolean NOT NULL CHECK (inspected = (replacement_hold_id IS NULL)),
    FOREIGN KEY (project_id,project_revision) REFERENCES brickvault.build_project_revisions(project_id,revision)
);
CREATE INDEX project_custody_project ON brickvault.project_custody(project_id,project_revision);

-- An inspected quarantine release or recovered loss can leave unreserved
-- units alongside a checkout. A buyer demand names a whole source position.
-- Keep this position out of new backing until its checkout ends. Free units
-- can still transfer independently to a separate position for sale.
CREATE VIEW brickvault.active_checkout_positions AS
    SELECT h.position_id FROM brickvault.project_custody x
    JOIN brickvault.current_build_holds h ON h.id=x.replacement_hold_id
    WHERE h.remaining_quantity>0;
REVOKE ALL ON brickvault.active_checkout_positions FROM PUBLIC,bv_api,bv_worker;
GRANT SELECT ON brickvault.active_checkout_positions TO bv_api;
CREATE FUNCTION brickvault.guard_checkout_backing() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF EXISTS (SELECT FROM brickvault.active_checkout_positions WHERE position_id=NEW.placement_id) THEN
        RAISE check_violation USING CONSTRAINT='project_checkout_backing';
    END IF;
    RETURN NULL;
END $$;
CREATE TRIGGER guard_checkout_backing AFTER INSERT ON brickvault.offer_backing
    FOR EACH ROW EXECUTE FUNCTION brickvault.guard_checkout_backing();
REVOKE ALL ON FUNCTION brickvault.guard_checkout_backing() FROM PUBLIC,bv_api,bv_worker;

CREATE FUNCTION brickvault.guard_project_custody() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    PERFORM pg_advisory_xact_lock(8503,hashtext(NEW.project_id::text));
    IF NOT EXISTS (
        SELECT FROM brickvault.stock_build_hold_releases r
        JOIN brickvault.stock_build_holds h ON h.id=r.hold_id
        JOIN brickvault.placement_transfers t ON t.id=NEW.transfer_id AND t.source_position_id=h.position_id
        JOIN brickvault.commands rc ON rc.command_id=r.command_id
        JOIN brickvault.commands tc ON tc.command_id=t.command_id
        JOIN brickvault.commands parent ON parent.command_id=NEW.command_id
        LEFT JOIN brickvault.stock_build_holds dest ON dest.id=NEW.replacement_hold_id
        LEFT JOIN brickvault.commands dc ON dc.command_id=dest.command_id
        WHERE r.id=NEW.release_id AND h.project_id=NEW.project_id AND h.location_id=t.source_location_id
          AND r.purchase_id=t.purchase_id AND r.quantity=t.quantity AND r.shortage_id IS NULL
          AND NOT EXISTS (SELECT FROM brickvault.placement_transfer_backing WHERE transfer_id=t.id)
          AND NEW.inspected=EXISTS (SELECT FROM brickvault.project_custody WHERE replacement_hold_id=h.id)
          AND NEW.project_revision=(SELECT max(revision) FROM brickvault.build_project_revisions WHERE project_id=NEW.project_id)
          AND parent.entity_id=t.id AND parent.xmin=pg_current_xact_id()::xid
          AND rc.xmin=parent.xmin AND tc.xmin=parent.xmin AND r.xmin=parent.xmin AND t.xmin=parent.xmin
          AND rc.revision=r.expected_purchase_revision+1 AND tc.revision=rc.revision+1 AND tc.kind='transfer'
          AND ((NEW.inspected AND parent.kind='project-return' AND parent.revision=tc.revision) OR
               (NOT NEW.inspected AND parent.kind='project-checkout' AND parent.revision=tc.revision+1
                AND dc.revision=parent.revision AND dc.xmin=parent.xmin AND dest.xmin=parent.xmin
                AND dest.project_id=h.project_id AND dest.project_revision=NEW.project_revision
                AND dest.position_id=t.id AND dest.quantity=t.quantity))
    ) THEN RAISE check_violation USING CONSTRAINT='project_custody_invalid'; END IF;
    RETURN NEW;
END $$;

-- A damaged or missing piece cannot re-enter free stock through a release.
-- The original checkout can instead end in an identified quarantine or a
-- witnessed loss on this exact receipt position, in the same transaction.
CREATE TABLE brickvault.project_custody_exceptions (
    release_id uuid PRIMARY KEY REFERENCES brickvault.stock_build_hold_releases(id),
    project_id uuid NOT NULL,
    project_revision integer NOT NULL,
    loss_id uuid UNIQUE REFERENCES brickvault.stock_loss_postings(id),
    quarantine_id uuid UNIQUE REFERENCES brickvault.stock_quarantines(id),
    CHECK (num_nonnulls(loss_id,quarantine_id)=1),
    FOREIGN KEY (project_id,project_revision) REFERENCES brickvault.build_project_revisions(project_id,revision)
);

CREATE FUNCTION brickvault.guard_custody_exception() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    PERFORM pg_advisory_xact_lock(8503,hashtext(NEW.project_id::text));
    IF NOT EXISTS (
        SELECT FROM brickvault.stock_build_hold_releases r
        JOIN brickvault.stock_build_holds h ON h.id=r.hold_id
        JOIN brickvault.project_custody x ON x.replacement_hold_id=h.id
        LEFT JOIN brickvault.stock_loss_postings l ON l.id=NEW.loss_id
        LEFT JOIN brickvault.stock_quarantines q ON q.id=NEW.quarantine_id
        WHERE r.id=NEW.release_id AND r.xmin=pg_current_xact_id()::xid AND h.project_id=NEW.project_id
          AND NEW.project_revision=(SELECT max(revision) FROM brickvault.build_project_revisions WHERE project_id=h.project_id)
          AND ((q.xmin=r.xmin AND q.position_id=h.position_id AND q.quantity=r.quantity AND r.shortage_id IS NULL
                AND q.expected_purchase_revision=r.expected_purchase_revision+1)
            OR (l.xmin=r.xmin AND l.position_id=h.position_id AND l.case_id=r.shortage_id
                AND l.observation_id=r.expected_observation_id AND l.expected_purchase_revision=r.expected_purchase_revision+1
                AND r.quantity<=l.lost_quantity-COALESCE((SELECT sum(quantity)
                    FROM brickvault.stock_loss_quarantine_attributions WHERE loss_id=l.id),0)))
    ) THEN RAISE check_violation USING CONSTRAINT='project_custody_invalid'; END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER guard_custody_exception AFTER INSERT ON brickvault.project_custody_exceptions
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION brickvault.guard_custody_exception();
CREATE TRIGGER protect_custody_exception BEFORE UPDATE OR DELETE ON brickvault.project_custody_exceptions
    FOR EACH ROW EXECUTE FUNCTION brickvault.protect_project_hold();
CREATE TRIGGER protect_custody_exceptions BEFORE TRUNCATE ON brickvault.project_custody_exceptions
    FOR EACH STATEMENT EXECUTE FUNCTION brickvault.protect_project_hold();
REVOKE ALL ON brickvault.project_custody_exceptions FROM PUBLIC,bv_api,bv_worker;
REVOKE ALL ON FUNCTION brickvault.guard_custody_exception() FROM PUBLIC,bv_api,bv_worker;
GRANT SELECT,INSERT ON brickvault.project_custody_exceptions TO bv_api;

-- Check at commit so a provisional release cannot escape through a normal
-- hold, shortage or buyer-release command, even if the caller is an older API.
CREATE FUNCTION brickvault.require_project_custody() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF TG_TABLE_NAME='commands' THEN
        IF NOT EXISTS (SELECT FROM brickvault.project_custody WHERE command_id=NEW.command_id) THEN
            RAISE check_violation USING CONSTRAINT='project_custody_invalid';
        END IF;
    ELSIF EXISTS (SELECT FROM brickvault.project_custody WHERE replacement_hold_id=NEW.hold_id)
      AND NOT EXISTS (SELECT FROM brickvault.project_custody WHERE release_id=NEW.id AND inspected)
      AND NOT EXISTS (SELECT FROM brickvault.project_custody_exceptions WHERE release_id=NEW.id) THEN
        RAISE check_violation USING CONSTRAINT='project_inspection_required';
    END IF;
    RETURN NULL;
END $$;

CREATE TRIGGER guard_project_custody BEFORE INSERT ON brickvault.project_custody
    FOR EACH ROW EXECUTE FUNCTION brickvault.guard_project_custody();
CREATE CONSTRAINT TRIGGER require_project_custody AFTER INSERT ON brickvault.commands
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.kind IN ('project-checkout','project-return'))
    EXECUTE FUNCTION brickvault.require_project_custody();
CREATE CONSTRAINT TRIGGER require_inspected_return AFTER INSERT ON brickvault.stock_build_hold_releases
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION brickvault.require_project_custody();
CREATE TRIGGER protect_project_custody BEFORE UPDATE OR DELETE ON brickvault.project_custody
    FOR EACH ROW EXECUTE FUNCTION brickvault.protect_project_hold();
CREATE TRIGGER protect_custody_history BEFORE TRUNCATE ON brickvault.project_custody
    FOR EACH STATEMENT EXECUTE FUNCTION brickvault.protect_project_hold();
REVOKE ALL ON brickvault.project_custody FROM PUBLIC,bv_api,bv_worker;
REVOKE ALL ON FUNCTION brickvault.guard_project_custody(),brickvault.require_project_custody() FROM PUBLIC,bv_api,bv_worker;
GRANT SELECT,INSERT ON brickvault.project_custody TO bv_api;
