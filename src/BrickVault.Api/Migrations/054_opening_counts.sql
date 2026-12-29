ALTER TABLE brickvault.commands DROP CONSTRAINT commands_kind_check;
ALTER TABLE brickvault.commands ADD CONSTRAINT commands_kind_check CHECK (kind IN
    ('catalog','location','purchase','delivery','putaway','offer','transfer','count','hold','hold-release',
     'stock-loss','recount','offer-withdrawal','quarantine','quarantine-release','shortage-closure','stock-loss-recovery',
     'part-out','part-out-output','location-label','location-archive','location-capacity','set-inspection',
     'pooled-offer-unapplied','invoice-component','sim-lot-bind','sim-lot-retire','sim-order-lot-resolve',
     'fulfillment-custody','fulfillment-address','fulfillment-document','fulfillment-postage','fulfillment-dispatch',
     'fulfillment-closure','fulfillment-refund','financial-settlement','financial-invoice-allocation','financial-invoice-allocation-closed',
     'intake-unit-weight','catalog-visual-color','catalog-visual-image','bin-lock-policy','bin-lock','figure-repair','figure-input','fulfillment-opening-pick','fulfillment-opening-pack','fulfillment-opening-handoff',
     'opening-count','opening-count-close'));

-- A count records a bin observation. Only the existing custody journals can
-- move a piece, spend its basis or change the balance of a customer claim.
CREATE TABLE brickvault.opening_count_events (
    id uuid PRIMARY KEY,
    command_id uuid NOT NULL UNIQUE REFERENCES brickvault.audit(command_id) DEFERRABLE INITIALLY DEFERRED,
    run_id uuid NOT NULL,
    position_id uuid NOT NULL,
    location_id uuid NOT NULL REFERENCES brickvault.locations(id),
    revision integer NOT NULL CHECK (revision>0),
    movement_version integer NOT NULL CHECK (movement_version>=0),
    location_revision integer NOT NULL CHECK (location_revision>0),
    ledger_quantity integer NOT NULL CHECK (ledger_quantity>=0),
    action text NOT NULL,
    location_code text NOT NULL CHECK (length(location_code) BETWEEN 1 AND 48),
    counted_quantity integer,
    reason text NOT NULL,
    open_shortage_id uuid REFERENCES brickvault.opening_count_events(id),
    witness_id uuid UNIQUE REFERENCES brickvault.opening_count_events(id),
    shortage_id uuid UNIQUE REFERENCES brickvault.opening_count_events(id),
    observed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY (run_id,position_id) REFERENCES brickvault.opening_positions,
    CONSTRAINT opening_count_invalid CHECK (
        length(reason) BETWEEN 1 AND 200 AND reason !~ '^[[:space:]]|[[:space:]]$|[[:cntrl:]]'
        AND ((action='observe' AND counted_quantity IS NOT NULL AND counted_quantity>=0
              AND shortage_id IS NULL AND witness_id IS NULL)
          OR (action='close' AND counted_quantity IS NULL AND shortage_id IS NOT NULL
              AND witness_id IS NOT NULL AND open_shortage_id IS NULL)))
);
CREATE UNIQUE INDEX opening_count_revision ON brickvault.opening_count_events(run_id,position_id,revision DESC)
    INCLUDE (open_shortage_id);
CREATE INDEX opening_count_bin_history ON brickvault.opening_count_events(location_id,observed_at DESC,id DESC);

CREATE VIEW brickvault.opening_count_history AS
SELECT id,command_id,run_id,position_id,location_id,revision,movement_version,location_revision,
       ledger_quantity,action,location_code,counted_quantity,reason,open_shortage_id,witness_id,shortage_id,observed_at
FROM brickvault.opening_count_events;

-- Filter after taking the latest event. Earlier shortage rows remain in the
-- history after closure. Register and pick reads need no custody expansion.
CREATE VIEW brickvault.opening_count_shortages AS
SELECT run_id,position_id,open_shortage_id FROM (
    SELECT DISTINCT ON (run_id,position_id) run_id,position_id,open_shortage_id
    FROM brickvault.opening_count_events ORDER BY run_id,position_id,revision DESC
) latest WHERE open_shortage_id IS NOT NULL;

-- Count each movement through this bin across all orders. A pick and an
-- inspected return can restore quantity while invalidating a prior witness.
-- Packing and handoff concern pieces already outside the bin.
CREATE VIEW brickvault.opening_count_state AS
SELECT s.run_id,s.position_id,s.location_id,coalesce(e.revision,0) AS revision,
       coalesce(m.movement_version,0) AS movement_version,l.revision AS location_revision,
       (s.quantity-coalesce(m.outside_bin,0))::integer AS ledger_quantity,e.open_shortage_id
FROM brickvault.opening_stock_scopes s
JOIN brickvault.locations l ON l.id=s.location_id
LEFT JOIN (
    SELECT run_id,position_id,count(*)::integer AS movement_version,
           sum(CASE WHEN action='pick' THEN quantity ELSE -quantity END) AS outside_bin
    FROM brickvault.opening_pick_events WHERE action IN ('pick','inspect-return')
    GROUP BY run_id,position_id
) m USING(run_id,position_id)
LEFT JOIN LATERAL (
    SELECT revision,open_shortage_id FROM brickvault.opening_count_events
    WHERE run_id=s.run_id AND position_id=s.position_id ORDER BY revision DESC LIMIT 1
) e ON true;

REVOKE ALL ON brickvault.opening_count_events,brickvault.opening_count_history,
    brickvault.opening_count_shortages,brickvault.opening_count_state FROM PUBLIC;

CREATE FUNCTION brickvault.guard_opening_count() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
DECLARE
    origin brickvault.opening_stock_scopes%ROWTYPE;
    current_bin brickvault.opening_count_state%ROWTYPE;
BEGIN
    IF TG_OP<>'INSERT' THEN
        RAISE check_violation USING CONSTRAINT='immutable_opening_count';
    END IF;
    -- Follow the admission and fulfillment lock order. Refresh the bin
    -- snapshot after concurrent observations, label changes and movements.
    PERFORM pg_advisory_xact_lock_shared(471139,145);
    PERFORM pg_advisory_xact_lock(471139,65);
    PERFORM pg_advisory_xact_lock(471139,66);
    SELECT * INTO origin FROM brickvault.opening_stock_scopes
    WHERE (run_id,position_id,location_id)=(NEW.run_id,NEW.position_id,NEW.location_id);
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='opening_count_identity'; END IF;

    -- Inspection remains available in archived bins. Confirm the actual
    -- registered spelling, including an alias, and bind its current revision.
    NEW.location_code:=brickvault.confirm_location_label(origin.location_id,NEW.location_code,false,'opening_count_bin');
    PERFORM brickvault.lock_location_capacity_fences(ARRAY[origin.location_id]);
    PERFORM 1 FROM brickvault.bin_lock_policy_fence WHERE singleton FOR SHARE;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='opening_count_bin'; END IF;
    PERFORM 1 FROM brickvault.catalog WHERE id=origin.catalog_id
        AND revision=origin.catalog_revision AND integration_eligible FOR SHARE;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='opening_count_identity'; END IF;

    SELECT * INTO current_bin FROM brickvault.opening_count_state
    WHERE (run_id,position_id,location_id)=(NEW.run_id,NEW.position_id,NEW.location_id);
    IF NOT FOUND OR NEW.revision IS DISTINCT FROM current_bin.revision::bigint+1
       OR NEW.movement_version IS DISTINCT FROM current_bin.movement_version
       OR NEW.location_revision IS DISTINCT FROM current_bin.location_revision
       OR NEW.ledger_quantity IS DISTINCT FROM current_bin.ledger_quantity THEN
        RAISE check_violation USING CONSTRAINT='opening_count_stale';
    END IF;
    IF NEW.action='observe' THEN
        -- Retain the first shortage across every subsequent observation,
        -- including exact counts, until the operator explicitly closes it.
        NEW.open_shortage_id:=coalesce(current_bin.open_shortage_id,
            CASE WHEN NEW.counted_quantity<NEW.ledger_quantity THEN NEW.id END);
    ELSIF NEW.action='close' THEN
        IF current_bin.open_shortage_id IS NULL OR NEW.shortage_id IS DISTINCT FROM current_bin.open_shortage_id
           OR NOT EXISTS (
               SELECT FROM brickvault.opening_count_events w
               WHERE w.id=NEW.witness_id AND w.run_id=NEW.run_id AND w.position_id=NEW.position_id
                 AND w.location_id=NEW.location_id AND w.revision=current_bin.revision
                 AND w.action='observe' AND w.open_shortage_id=NEW.shortage_id
                 AND w.location_revision=NEW.location_revision AND w.movement_version=NEW.movement_version
                 AND w.ledger_quantity=NEW.ledger_quantity AND w.counted_quantity=w.ledger_quantity
           ) THEN RAISE check_violation USING CONSTRAINT='opening_count_witness'; END IF;
        NEW.open_shortage_id:=NULL;
    ELSE
        RAISE check_violation USING CONSTRAINT='opening_count_invalid';
    END IF;
    NEW.observed_at:=clock_timestamp();
    RETURN NEW;
END $$;
CREATE TRIGGER guard_opening_count BEFORE INSERT OR UPDATE OR DELETE ON brickvault.opening_count_events
    FOR EACH ROW EXECUTE FUNCTION brickvault.guard_opening_count();
CREATE TRIGGER guard_opening_count_truncate BEFORE TRUNCATE ON brickvault.opening_count_events
    FOR EACH STATEMENT EXECUTE FUNCTION brickvault.guard_opening_count();
CREATE TRIGGER guard_opening_count_command BEFORE UPDATE ON brickvault.commands
    FOR EACH ROW WHEN (OLD.kind IN ('opening-count','opening-count-close')
                    OR NEW.kind IN ('opening-count','opening-count-close'))
    EXECUTE FUNCTION brickvault.guard_opening_count();

-- The event and journal receipt must commit together and identify one
-- another, regardless of which side was written first.
CREATE FUNCTION brickvault.require_opening_count_receipt() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM brickvault.opening_count_events e JOIN brickvault.commands c USING(command_id)
        JOIN brickvault.audit a USING(command_id)
        WHERE e.command_id=NEW.command_id AND c.entity_id=e.id AND c.revision=e.revision
          AND c.kind=CASE e.action WHEN 'observe' THEN 'opening-count' ELSE 'opening-count-close' END
    ) THEN RAISE check_violation USING CONSTRAINT='opening_count_receipt'; END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER opening_count_receipt AFTER INSERT ON brickvault.opening_count_events
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION brickvault.require_opening_count_receipt();
CREATE CONSTRAINT TRIGGER opening_count_event AFTER INSERT ON brickvault.commands
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.kind IN ('opening-count','opening-count-close'))
    EXECUTE FUNCTION brickvault.require_opening_count_receipt();

-- The existing pick guard holds the movement and location locks. Check only
-- new picks here so loose and packed pieces can continue through custody.
CREATE FUNCTION brickvault.guard_opening_count_pick() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    IF EXISTS (SELECT FROM brickvault.opening_count_shortages
               WHERE run_id=NEW.run_id AND position_id=NEW.position_id) THEN
        RAISE check_violation USING CONSTRAINT='opening_pick_shortage';
    END IF;
    RETURN NULL;
END $$;
CREATE TRIGGER guard_opening_count_pick AFTER INSERT ON brickvault.opening_pick_events
    FOR EACH ROW WHEN (NEW.action='pick') EXECUTE FUNCTION brickvault.guard_opening_count_pick();

CREATE FUNCTION brickvault.post_opening_count(
    id uuid,command_id uuid,run_id uuid,position_id uuid,location_id uuid,expected_revision integer,
    expected_movement_version integer,expected_location_revision integer,expected_quantity integer,
    action text,confirmed_location_code text,counted_quantity integer,reason text,shortage_id uuid,witness_id uuid)
RETURNS void LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog AS $$
    INSERT INTO brickvault.opening_count_events(id,command_id,run_id,position_id,location_id,revision,
        movement_version,location_revision,ledger_quantity,action,location_code,counted_quantity,reason,
        shortage_id,witness_id)
    VALUES ($1,$2,$3,$4,$5,CASE WHEN $6 BETWEEN 0 AND 2147483646 THEN $6+1 END,
            $7,$8,$9,$10,$11,$12,$13,$14,$15)
$$;
REVOKE ALL ON FUNCTION brickvault.guard_opening_count(),brickvault.require_opening_count_receipt(),
    brickvault.guard_opening_count_pick(),
    brickvault.post_opening_count(uuid,uuid,uuid,uuid,uuid,integer,integer,integer,integer,text,text,integer,text,uuid,uuid)
    FROM PUBLIC;
