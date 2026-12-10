CREATE TABLE brickvault.pricing_commands (
    id uuid PRIMARY KEY,
    kind text NOT NULL CHECK (kind IN ('rule','control','refresh','preview','send')),
    digest text NOT NULL CHECK (length(digest) = 64),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE brickvault.pricing_rules (
    id uuid PRIMARY KEY REFERENCES brickvault.pricing_commands(id),
    currency text NOT NULL CHECK (currency ~ '^[A-Z]{3}$'),
    revision integer NOT NULL CHECK (revision > 0),
    guide_type text NOT NULL CHECK (guide_type IN ('sold','stock')),
    statistic text NOT NULL CHECK (statistic IN ('minimum','maximum','average','quantity-weighted')),
    multiplier_basis_points integer NOT NULL CHECK (multiplier_basis_points BETWEEN 1 AND 100000),
    max_age_hours integer NOT NULL CHECK (max_age_hours BETWEEN 1 AND 8760),
    rounding text NOT NULL CHECK (rounding = 'half-away-from-zero'),
    reason text NOT NULL,
    UNIQUE(currency,revision)
);

CREATE TABLE brickvault.pricing_controls (
    id uuid PRIMARY KEY REFERENCES brickvault.pricing_commands(id),
    binding_id uuid NOT NULL REFERENCES brickvault.sim_lot_bindings(id),
    revision integer NOT NULL CHECK (revision > 0),
    currency text NOT NULL CHECK (currency ~ '^[A-Z]{3}$'),
    override_minor integer CHECK (override_minor > 0),
    locked boolean NOT NULL,
    reason text NOT NULL,
    UNIQUE(binding_id,revision)
);

CREATE TABLE brickvault.pricing_guide_attempts (
    id uuid PRIMARY KEY REFERENCES brickvault.pricing_commands(id),
    binding_id uuid NOT NULL REFERENCES brickvault.sim_lot_bindings(id),
    rule_id uuid NOT NULL REFERENCES brickvault.pricing_rules(id),
    scope jsonb NOT NULL CHECK (jsonb_typeof(scope) = 'object')
);
CREATE INDEX pricing_guide_by_lot ON brickvault.pricing_guide_attempts(binding_id,id);

CREATE TABLE brickvault.pricing_guide_results (
    attempt_id uuid PRIMARY KEY REFERENCES brickvault.pricing_guide_attempts(id),
    status text NOT NULL CHECK (status IN ('observed','unavailable','failed','interrupted')),
    evidence jsonb,
    failure text,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK ((status='observed' AND evidence IS NOT NULL AND failure IS NULL)
        OR (status<>'observed' AND evidence IS NULL AND failure IS NOT NULL))
);

CREATE TABLE brickvault.pricing_batches (
    id uuid PRIMARY KEY REFERENCES brickvault.pricing_commands(id),
    token text NOT NULL CHECK (length(token) = 64)
);

CREATE TABLE brickvault.pricing_batch_lines (
    batch_id uuid NOT NULL REFERENCES brickvault.pricing_batches(id),
    binding_id uuid NOT NULL REFERENCES brickvault.sim_lot_bindings(id),
    snapshot jsonb NOT NULL CHECK (jsonb_typeof(snapshot) = 'object'),
    fingerprint text NOT NULL CHECK (length(fingerprint) = 64),
    PRIMARY KEY(batch_id,binding_id)
);
CREATE INDEX pricing_lines_by_lot ON brickvault.pricing_batch_lines(binding_id,batch_id);

CREATE TABLE brickvault.pricing_batch_sends (
    id uuid PRIMARY KEY REFERENCES brickvault.pricing_commands(id),
    batch_id uuid NOT NULL UNIQUE REFERENCES brickvault.pricing_batches(id),
    reason text NOT NULL
);

CREATE TABLE brickvault.pricing_line_outcomes (
    batch_id uuid NOT NULL REFERENCES brickvault.pricing_batch_sends(batch_id),
    binding_id uuid NOT NULL,
    disposition text NOT NULL CHECK (disposition IN ('blocked','authorized')),
    reason text NOT NULL,
    intent_id uuid UNIQUE REFERENCES brickvault.sim_publication_intents(id),
    PRIMARY KEY(batch_id,binding_id),
    FOREIGN KEY(batch_id,binding_id) REFERENCES brickvault.pricing_batch_lines(batch_id,binding_id),
    CHECK ((disposition='authorized') = (intent_id IS NOT NULL))
);

CREATE VIEW brickvault.pricing_confirmed_prices AS
SELECT DISTINCT ON (b.id)
    b.id AS binding_id,b.offer_id,b.inventory_id,r.retired_at IS NULL AS current_binding,'USD'::text AS currency,
    (p.observed->'terms'->>'unitPriceMinor')::integer AS unit_price_minor,
    p.id AS intent_id,p.attempt_id,p.revision,p.updated_at AS confirmed_at
FROM brickvault.sim_lot_bindings b
LEFT JOIN brickvault.sim_lot_binding_retirements r ON r.binding_id=b.id
JOIN brickvault.sim_publication_intents p ON p.offer_id=b.offer_id
WHERE p.state='confirmed' AND p.attempt_id IS NOT NULL AND p.observed->>'inventoryId'=b.inventory_id::text
  AND (p.binding_id=b.id OR p.attempt_id=b.command_id) AND p.observed->'terms'->>'unitPriceMinor' IS NOT NULL
  AND (r.retired_at IS NULL OR p.updated_at<=r.retired_at)
ORDER BY b.id,p.updated_at DESC,p.id;
