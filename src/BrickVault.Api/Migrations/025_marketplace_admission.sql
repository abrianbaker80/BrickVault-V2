-- Fictional store admission. No scope or settings are inferred from a provider account.
CREATE TABLE brickvault.sim_marketplace_policy (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    daily_limit integer NOT NULL CHECK (daily_limit BETWEEN 2 AND 100000),
    order_reserve integer NOT NULL CHECK (order_reserve >= 0 AND order_reserve < daily_limit),
    recovery_policy_generation uuid
);

CREATE TABLE brickvault.sim_marketplace_calls (
    id uuid PRIMARY KEY,
    started_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    kind text NOT NULL CHECK (kind IN ('order','confirmation','background')),
    is_read boolean NOT NULL
);
CREATE INDEX sim_marketplace_calls_time ON brickvault.sim_marketplace_calls(started_at);

CREATE TABLE brickvault.sim_marketplace_call_outcomes (
    call_id uuid PRIMARY KEY REFERENCES brickvault.sim_marketplace_calls(id),
    finished_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    http_status integer CHECK (http_status BETWEEN 100 AND 599),
    outcome text NOT NULL CHECK (outcome IN ('response','invalid-response','unavailable','throttled','maintenance','interrupted')),
    cooldown_until timestamptz
);
CREATE INDEX sim_marketplace_call_outcomes_recent ON brickvault.sim_marketplace_call_outcomes(finished_at DESC);
CREATE INDEX sim_marketplace_call_outcomes_cooldown ON brickvault.sim_marketplace_call_outcomes(cooldown_until DESC)
    WHERE cooldown_until IS NOT NULL;

ALTER TABLE brickvault.sim_order_read_requests ADD COLUMN collection_lane text
    CHECK (collection_lane IN ('first','open','historical'));
CREATE INDEX sim_order_read_requests_autocollection ON brickvault.sim_order_read_requests (sequence_no)
    WHERE collection_lane IS NOT NULL;

CREATE TABLE brickvault.sim_order_collection_hints (
    id uuid PRIMARY KEY CHECK (id <> '00000000-0000-0000-0000-000000000000'),
    order_id bigint NOT NULL CHECK (order_id > 0),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX sim_order_collection_hints_order ON brickvault.sim_order_collection_hints(order_id,recorded_at DESC);

-- Teach existing append-only receipts to distinguish local admission deferral from provider evidence.
ALTER TABLE brickvault.sim_inventory_scopes DROP CONSTRAINT sim_inventory_scopes_check;
ALTER TABLE brickvault.sim_inventory_scopes ADD CONSTRAINT sim_inventory_scopes_reason CHECK (CASE status
    WHEN 'failed' THEN reason IS NOT NULL AND reason IN ('http-error','invalid-response','unavailable',
        'admission-budget','admission-policy-review','admission-cooldown','admission-busy','throttled','maintenance')
    WHEN 'interrupted' THEN reason IS NOT DISTINCT FROM 'interrupted'
    ELSE reason IS NULL END);

ALTER TABLE brickvault.sim_order_scan_scopes DROP CONSTRAINT sim_order_scan_scopes_check;
ALTER TABLE brickvault.sim_order_scan_scopes ADD CONSTRAINT sim_order_scan_scopes_reason CHECK (CASE status
    WHEN 'failed' THEN reason IS NOT NULL AND reason IN ('http-error','invalid-response','unavailable','simulator_identity_unverified',
        'admission-budget','admission-policy-review','admission-cooldown','admission-busy','throttled','maintenance')
    WHEN 'interrupted' THEN reason IS NOT DISTINCT FROM 'interrupted'
    ELSE reason IS NULL END);

ALTER TABLE brickvault.sim_order_read_attempts DROP CONSTRAINT sim_order_read_attempts_status_check;
ALTER TABLE brickvault.sim_order_read_attempts ADD CONSTRAINT sim_order_read_attempts_status_check
    CHECK (status IN ('accepted','unchanged','stale','review','interrupted','deferred'));
DO $$
DECLARE previous_check text;
BEGIN
    SELECT conname INTO STRICT previous_check FROM pg_constraint
    WHERE conrelid='brickvault.sim_order_read_attempts'::regclass AND contype='c'
      AND pg_get_constraintdef(oid) LIKE '%ambiguous-lot%';
    EXECUTE format('ALTER TABLE brickvault.sim_order_read_attempts DROP CONSTRAINT %I', previous_check);
END $$;
ALTER TABLE brickvault.sim_order_read_attempts ADD CONSTRAINT sim_order_read_attempts_verdict CHECK (CASE status
    WHEN 'accepted' THEN reason IS NULL AND stage IS NULL AND revision IS NOT NULL
    WHEN 'unchanged' THEN reason IS NULL AND stage IS NULL AND revision IS NOT NULL
    WHEN 'stale' THEN reason IS NOT DISTINCT FROM 'older-revision' AND stage IS NOT DISTINCT FROM 'coherence'
    WHEN 'interrupted' THEN reason IS NOT DISTINCT FROM 'interrupted' AND stage IS NULL AND items_simulator_revision IS NULL
    WHEN 'deferred' THEN stage IN ('header','items') AND reason IS NOT NULL AND reason IN
        ('admission-budget','admission-policy-review','admission-cooldown','admission-busy','throttled','maintenance') AND items_simulator_revision IS NULL
    ELSE stage IS NOT NULL AND reason IS NOT NULL AND reason IN ('http-error','unavailable','invalid-response','mismatched-order',
        'incoherent-revision','incomplete-batches','count-mismatch','ambiguous-lot','revision-conflict') END);
