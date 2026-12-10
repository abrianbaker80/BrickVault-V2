-- Standalone read-only evidence. These records cannot create or modify a publication intent or a lot binding.
CREATE TABLE brickvault.sim_inventory_reconciliation_requests (
    id uuid PRIMARY KEY CHECK (id <> '00000000-0000-0000-0000-000000000000'),
    sequence_no bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
    inventory_id bigint CHECK (inventory_id > 0),
    requested_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE brickvault.sim_inventory_reconciliation_starts (
    request_id uuid PRIMARY KEY REFERENCES brickvault.sim_inventory_reconciliation_requests(id),
    started_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE brickvault.sim_inventory_reconciliation_outcomes (
    request_id uuid PRIMARY KEY REFERENCES brickvault.sim_inventory_reconciliation_starts(request_id),
    finished_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    store_id uuid,
    restore_generation uuid,
    status text NOT NULL CHECK (status IN ('complete','partial','interrupted')),
    target_status text CHECK (target_status IN ('observed','missing','unknown')),
    reason text,
    next_eligible_at timestamptz,
    lots jsonb NOT NULL CHECK (jsonb_typeof(lots)='array' AND jsonb_array_length(lots)<=10000),
    CHECK ((status='complete') = (reason IS NULL)),
    CHECK ((store_id IS NULL) = (restore_generation IS NULL)),
    CHECK (store_id IS NULL OR (status='complete' AND target_status IS NULL)),
    CHECK (status='complete' OR target_status IS NULL OR target_status='unknown'),
    CHECK (status<>'interrupted' OR lots='[]'::jsonb)
);

-- An operator closed an absent issuer command after reviewing restored simulator inventory.
CREATE TABLE brickvault.sim_publication_issuer_closures (
    command_id uuid PRIMARY KEY CHECK (command_id <> '00000000-0000-0000-0000-000000000000'),
    workspace_id uuid NOT NULL,
    actor text NOT NULL,
    original_intent jsonb CHECK (jsonb_typeof(original_intent)='object'),
    original_resolution jsonb CHECK (jsonb_typeof(original_resolution)='object'),
    intent_id uuid,
    reconciliation_id uuid NOT NULL REFERENCES brickvault.sim_inventory_reconciliation_outcomes(request_id),
    restore_generation uuid NOT NULL,
    store_id uuid NOT NULL,
    reason text NOT NULL,
    request_hash text NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK ((original_intent IS NOT NULL AND original_resolution IS NULL AND intent_id IS NULL) OR
           (original_intent IS NULL AND original_resolution IS NOT NULL AND intent_id IS NOT NULL))
);

CREATE INDEX sim_publication_recent_issuer_closures ON brickvault.sim_publication_issuer_closures (workspace_id,recorded_at DESC,command_id);
