-- Preserve the shared preview key and result journal. Opening stock has its
-- own frozen identity and custody versions, never a supplier receipt.
CREATE TABLE brickvault.opening_recount_targets (
    preview_id uuid NOT NULL,
    position_id uuid NOT NULL,
    run_id uuid NOT NULL,
    location_id uuid NOT NULL REFERENCES brickvault.locations(id),
    location_code text NOT NULL,
    location_revision integer NOT NULL CHECK (location_revision>0),
    quantity integer NOT NULL CHECK (quantity>=0),
    catalog_id uuid NOT NULL REFERENCES brickvault.catalog(id),
    catalog_revision integer NOT NULL CHECK (catalog_revision>0),
    inventory_id text NOT NULL,
    item_number text NOT NULL,
    color_id integer NOT NULL,
    condition_code text NOT NULL CHECK (condition_code IN ('N','U')),
    count_revision integer NOT NULL CHECK (count_revision>=0),
    movement_version integer NOT NULL CHECK (movement_version>=0),
    PRIMARY KEY (preview_id,position_id),
    FOREIGN KEY (preview_id,position_id) REFERENCES brickvault.recount_preview_targets,
    FOREIGN KEY (run_id,position_id) REFERENCES brickvault.opening_positions
);
CREATE INDEX opening_recount_origin ON brickvault.opening_recount_targets(run_id,position_id,preview_id);

-- Absence means pending. A resolution with no witness means a pick emptied
-- the bin first. A later inspected return cannot reopen that task.
CREATE TABLE brickvault.opening_recount_resolutions (
    batch_id uuid NOT NULL,
    position_id uuid NOT NULL,
    observation_id uuid REFERENCES brickvault.opening_count_events(id),
    PRIMARY KEY (batch_id,position_id),
    FOREIGN KEY (batch_id,position_id) REFERENCES brickvault.recount_results,
    FOREIGN KEY (batch_id,position_id) REFERENCES brickvault.opening_recount_targets
);
REVOKE ALL ON brickvault.opening_recount_targets,brickvault.opening_recount_resolutions FROM PUBLIC;

CREATE FUNCTION brickvault.protect_opening_recount() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    RAISE check_violation USING CONSTRAINT='immutable_opening_recount';
END $$;
CREATE TRIGGER protect_opening_recount_targets BEFORE UPDATE OR DELETE OR TRUNCATE
    ON brickvault.opening_recount_targets FOR EACH STATEMENT EXECUTE FUNCTION brickvault.protect_opening_recount();
CREATE TRIGGER protect_opening_recount_resolutions BEFORE UPDATE OR DELETE OR TRUNCATE
    ON brickvault.opening_recount_resolutions FOR EACH STATEMENT EXECUTE FUNCTION brickvault.protect_opening_recount();

-- Validate the whole freeze in one pass. Admission owns the item identity.
-- Current bin facts include empty positions and the registered canonical code.
CREATE FUNCTION brickvault.guard_opening_recount_targets() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT EXISTS (SELECT FROM new_targets) THEN RETURN NULL; END IF;
    PERFORM pg_advisory_xact_lock_shared(471139,145);
    PERFORM pg_advisory_xact_lock(471139,65);
    PERFORM pg_advisory_xact_lock(471139,66);
    PERFORM 1 FROM brickvault.locations WHERE id IN (SELECT location_id FROM new_targets)
        ORDER BY id FOR SHARE;
    IF EXISTS (
        SELECT FROM new_targets n
        JOIN brickvault.recount_previews p ON p.id=n.preview_id
        JOIN brickvault.recount_preview_targets t USING(preview_id,position_id)
        LEFT JOIN brickvault.opening_stock_scopes s ON (s.run_id,s.position_id)=(n.run_id,n.position_id)
        LEFT JOIN brickvault.opening_count_state c ON (c.run_id,c.position_id)=(n.run_id,n.position_id)
        LEFT JOIN brickvault.locations l ON l.id=c.location_id
        -- The placeholder and preview must be part of this same freeze.
        -- Never reinterpret a previously committed unknown selection.
        WHERE t.xmin<>pg_current_xact_id()::xid OR p.xmin<>pg_current_xact_id()::xid
           OR t.purchase_id IS NOT NULL OR p.item_type<>'part'
           OR (p.location_id IS NOT NULL AND p.location_id<>n.location_id)
           OR EXISTS (SELECT FROM brickvault.placement_positions WHERE id=n.position_id)
           OR EXISTS (SELECT FROM brickvault.recount_batches WHERE id=n.preview_id)
           OR (s.location_id,s.catalog_id,s.catalog_revision,s.listing,s.item_number,s.color_id,s.condition_code)
              IS DISTINCT FROM
              (n.location_id,n.catalog_id,n.catalog_revision,n.inventory_id,n.item_number,n.color_id,n.condition_code)
           OR (c.location_id,l.code,c.location_revision,c.ledger_quantity,c.revision,c.movement_version)
              IS DISTINCT FROM
              (n.location_id,n.location_code,n.location_revision,n.quantity,n.count_revision,n.movement_version)
    ) THEN RAISE check_violation USING CONSTRAINT='opening_recount_stale'; END IF;
    RETURN NULL;
END $$;
CREATE TRIGGER guard_opening_recount_targets AFTER INSERT ON brickvault.opening_recount_targets
    REFERENCING NEW TABLE AS new_targets FOR EACH STATEMENT EXECUTE FUNCTION brickvault.guard_opening_recount_targets();

-- Confirmation and the custody/count guards hold 65 and 66 until commit.
-- Resolve in that order, independent of timestamps or a later bin balance.
CREATE FUNCTION brickvault.resolve_opening_recount() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    witness uuid;
    observed_revision integer;
BEGIN
    IF TG_TABLE_NAME='opening_count_events' THEN
        witness:=NEW.id;
        observed_revision:=NEW.revision;
    END IF;
    INSERT INTO brickvault.opening_recount_resolutions(batch_id,position_id,observation_id)
    SELECT r.batch_id,r.position_id,witness
    FROM brickvault.opening_recount_targets t
    JOIN brickvault.recount_results r ON (r.batch_id,r.position_id)=(t.preview_id,t.position_id)
    WHERE (t.run_id,t.position_id)=(NEW.run_id,NEW.position_id) AND r.outcome='queued'
      AND NOT EXISTS (SELECT FROM brickvault.opening_recount_resolutions x
                      WHERE (x.batch_id,x.position_id)=(r.batch_id,r.position_id))
      AND CASE WHEN witness IS NOT NULL THEN observed_revision>t.count_revision
               -- Only consult movements for this position. The immutable
               -- admitted quantity is the original sealed position quantity.
               ELSE (SELECT p.quantity FROM brickvault.opening_positions p
                     WHERE (p.run_id,p.position_id)=(t.run_id,t.position_id)) =
                    (SELECT sum(CASE WHEN m.action='pick' THEN m.quantity ELSE -m.quantity END)
                     FROM brickvault.opening_pick_events m
                     WHERE (m.run_id,m.position_id)=(t.run_id,t.position_id)
                       AND m.action IN ('pick','inspect-return')) END;
    RETURN NULL;
END $$;
CREATE TRIGGER resolve_opening_recount_observation AFTER INSERT ON brickvault.opening_count_events
    FOR EACH ROW WHEN (NEW.action='observe') EXECUTE FUNCTION brickvault.resolve_opening_recount();
CREATE TRIGGER resolve_opening_recount_depletion AFTER INSERT ON brickvault.opening_pick_events
    FOR EACH ROW WHEN (NEW.action='pick') EXECUTE FUNCTION brickvault.resolve_opening_recount();
REVOKE ALL ON FUNCTION brickvault.guard_opening_recount_targets(),brickvault.protect_opening_recount(),
    brickvault.resolve_opening_recount() FROM PUBLIC;

-- Preserve the purchase revision frontier for receipts. Only opening tasks
-- use the immutable first resolution recorded above.
CREATE OR REPLACE VIEW brickvault.recount_task_states AS
SELECT r.batch_id,r.position_id,t.purchase_revision,
    CASE WHEN depleted.revision IS NULL THEN witness.id END AS observation_id,
    depleted.revision IS NOT NULL AS depleted
FROM brickvault.recount_results r
JOIN brickvault.recount_preview_targets t ON t.preview_id=r.batch_id AND t.position_id=r.position_id
LEFT JOIN LATERAL (
    SELECT n.id,n.expected_purchase_revision FROM brickvault.stock_count_observations n
    WHERE n.position_id=r.position_id AND n.expected_purchase_revision>=t.purchase_revision
    ORDER BY n.expected_purchase_revision,n.id LIMIT 1
) witness ON true
LEFT JOIN LATERAL (
    SELECT min(frontier.revision) AS revision
    FROM (
        SELECT physical.revision,t.quantity+sum(physical.delta) OVER (ORDER BY physical.revision) AS quantity
        FROM brickvault.stock_position_physical_deltas physical
        WHERE physical.position_id=r.position_id AND physical.revision>t.purchase_revision
            AND (witness.id IS NULL OR physical.revision<=witness.expected_purchase_revision)
    ) frontier
    WHERE frontier.quantity=0
) depleted ON true
WHERE r.outcome='queued' AND t.purchase_revision IS NOT NULL
UNION ALL
SELECT r.batch_id,r.position_id,NULL::integer AS purchase_revision,x.observation_id,
       x.batch_id IS NOT NULL AND x.observation_id IS NULL AS depleted
FROM brickvault.recount_results r
JOIN brickvault.opening_recount_targets t ON (t.preview_id,t.position_id)=(r.batch_id,r.position_id)
LEFT JOIN brickvault.opening_recount_resolutions x ON (x.batch_id,x.position_id)=(r.batch_id,r.position_id)
WHERE r.outcome='queued';

-- The legacy projection only understands purchase-based tasks.
CREATE OR REPLACE VIEW brickvault.recount_tasks AS
SELECT batch_id,position_id,purchase_revision,observation_id FROM brickvault.recount_task_states
WHERE purchase_revision IS NOT NULL;
