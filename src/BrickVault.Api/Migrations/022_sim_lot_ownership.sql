ALTER TABLE brickvault.commands DROP CONSTRAINT commands_kind_check;
ALTER TABLE brickvault.commands ADD CONSTRAINT commands_kind_check CHECK (kind IN
    ('catalog','location','purchase','delivery','putaway','offer','transfer','count','hold','hold-release',
     'stock-loss','recount','offer-withdrawal','quarantine','quarantine-release','shortage-closure','stock-loss-recovery',
     'part-out','part-out-output','location-label','location-archive','location-capacity','set-inspection',
     'pooled-offer-unapplied','invoice-component','sim-lot-bind','sim-lot-retire','sim-order-lot-resolve'));

-- These tables describe exactly one simulator store. Supersession is a separate append.
CREATE TABLE brickvault.sim_lot_bindings (
    id uuid PRIMARY KEY,
    command_id uuid NOT NULL UNIQUE REFERENCES brickvault.commands(command_id) DEFERRABLE INITIALLY DEFERRED,
    sweep_id uuid NOT NULL,
    inventory_id bigint NOT NULL,
    offer_id uuid NOT NULL REFERENCES brickvault.offers(id),
    effective_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    reason varchar(200) NOT NULL CHECK (length(reason)>0 AND reason=btrim(reason) AND reason !~ '[[:cntrl:]]'),
    set_contents smallint CHECK (set_contents BETWEEN 0 AND 3),
    offer_evidence jsonb NOT NULL CHECK (jsonb_typeof(offer_evidence)='object'),
    FOREIGN KEY (sweep_id,inventory_id) REFERENCES brickvault.sim_inventory_lots(sweep_id,inventory_id),
    UNIQUE (id,inventory_id)
);
CREATE INDEX sim_lot_binding_history ON brickvault.sim_lot_bindings (inventory_id,effective_at DESC);
CREATE INDEX sim_lot_binding_offer_history ON brickvault.sim_lot_bindings (offer_id,effective_at DESC);

CREATE TABLE brickvault.sim_lot_binding_retirements (
    binding_id uuid PRIMARY KEY REFERENCES brickvault.sim_lot_bindings(id),
    command_id uuid NOT NULL UNIQUE REFERENCES brickvault.commands(command_id) DEFERRABLE INITIALLY DEFERRED,
    retired_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    reason varchar(200) NOT NULL CHECK (length(reason)>0 AND reason=btrim(reason) AND reason !~ '[[:cntrl:]]')
);

CREATE VIEW brickvault.current_sim_lot_bindings AS
SELECT b.id,b.offer_id,b.inventory_id FROM brickvault.sim_lot_bindings b
WHERE NOT EXISTS (SELECT 1 FROM brickvault.sim_lot_binding_retirements r WHERE r.binding_id=b.id);

CREATE FUNCTION brickvault.guard_sim_lot_intervals() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_advisory_xact_lock(471139,66);
    IF TG_TABLE_NAME='sim_lot_binding_retirements' THEN
        IF NEW.retired_at <= (SELECT effective_at FROM brickvault.sim_lot_bindings WHERE id=NEW.binding_id) THEN
            RAISE check_violation USING CONSTRAINT='sim_lot_interval';
        END IF;
    ELSE
        IF EXISTS (SELECT 1 FROM brickvault.sim_lot_bindings WHERE inventory_id=NEW.inventory_id AND offer_id<>NEW.offer_id)
            OR EXISTS (SELECT 1 FROM brickvault.current_sim_lot_bindings WHERE inventory_id=NEW.inventory_id OR offer_id=NEW.offer_id)
            OR EXISTS (SELECT 1 FROM brickvault.sim_lot_bindings b JOIN brickvault.sim_lot_binding_retirements r ON r.binding_id=b.id
                WHERE (b.inventory_id=NEW.inventory_id OR b.offer_id=NEW.offer_id) AND r.retired_at>NEW.effective_at) THEN
            RAISE check_violation USING CONSTRAINT='sim_lot_interval';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER guard_sim_lot_intervals BEFORE INSERT ON brickvault.sim_lot_bindings
    FOR EACH ROW EXECUTE FUNCTION brickvault.guard_sim_lot_intervals();
CREATE TRIGGER guard_sim_lot_intervals BEFORE INSERT ON brickvault.sim_lot_binding_retirements
    FOR EACH ROW EXECUTE FUNCTION brickvault.guard_sim_lot_intervals();
REVOKE ALL ON FUNCTION brickvault.guard_sim_lot_intervals() FROM PUBLIC;

CREATE TABLE brickvault.sim_order_lot_resolutions (
    id uuid PRIMARY KEY,
    sequence_no bigint NOT NULL UNIQUE CHECK (sequence_no>0),
    command_id uuid NOT NULL UNIQUE REFERENCES brickvault.commands(command_id) DEFERRABLE INITIALLY DEFERRED,
    order_id bigint NOT NULL,
    revision integer NOT NULL,
    inventory_id bigint NOT NULL CHECK (inventory_id>0),
    binding_id uuid,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    state text NOT NULL CHECK (state IN ('review','resolved')),
    reason text,
    backing jsonb NOT NULL CHECK (jsonb_typeof(backing)='array'),
    FOREIGN KEY (order_id,revision) REFERENCES brickvault.sim_order_revisions(order_id,revision),
    FOREIGN KEY (binding_id,inventory_id) REFERENCES brickvault.sim_lot_bindings(id,inventory_id),
    CHECK (CASE WHEN state='resolved' THEN binding_id IS NOT NULL AND reason IS NULL AND jsonb_array_length(backing)>0
        ELSE reason IS NOT NULL AND reason IN ('order_time_unknown','order_time_unverified','no_historical_binding',
            'ambiguous_binding','order_lot_mismatch','amendment_time_unverified','catalog_unverified',
            'insufficient_backing','unverified_backing') END)
);
CREATE UNIQUE INDEX sim_order_lot_resolved_once ON brickvault.sim_order_lot_resolutions (order_id,revision,inventory_id)
    WHERE state='resolved';
CREATE INDEX sim_order_lot_resolution_history ON brickvault.sim_order_lot_resolutions (order_id,revision,inventory_id,sequence_no DESC);

-- A retired identification does not establish that the provider listing was removed.
CREATE OR REPLACE VIEW brickvault.internal_draft_offers AS
SELECT o.id FROM brickvault.offers o
JOIN brickvault.commands c ON c.command_id=o.command_id AND c.kind='offer' AND c.entity_id=o.id
JOIN brickvault.audit a ON a.command_id=c.command_id
WHERE NOT EXISTS (SELECT 1 FROM brickvault.sim_lot_bindings b WHERE b.offer_id=o.id);

-- The deferred completion records prior backing after reconciling the required total.
-- Its row checks validate each reduction against that position before checking draft authority.
CREATE FUNCTION brickvault.require_draft_reduction() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.prior_backed_quantity IS NOT NULL AND
        NOT EXISTS (SELECT 1 FROM brickvault.internal_draft_offers WHERE id=NEW.offer_id) THEN
        RAISE check_violation USING CONSTRAINT='offer_reduction_requires_draft';
    END IF;
    RETURN NULL;
END;
$$;
CREATE TRIGGER require_draft_reduction AFTER UPDATE OF prior_backed_quantity ON brickvault.stock_loss_offer_reductions
    FOR EACH ROW EXECUTE FUNCTION brickvault.require_draft_reduction();
REVOKE ALL ON FUNCTION brickvault.require_draft_reduction() FROM PUBLIC;
