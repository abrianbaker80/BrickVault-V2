-- An immutable rehearsal ledger. These are historical source balances, not
-- receiving commands, offer backing, payment confirmations or publisher jobs.
CREATE TABLE brickvault.opening_runs (
    run_id uuid PRIMARY KEY,
    installation uuid NOT NULL UNIQUE,
    snapshot uuid NOT NULL,
    input_sha256 text NOT NULL CHECK (input_sha256 ~ '^[a-f0-9]{64}$'),
    logical_sha256 text NOT NULL CHECK (logical_sha256 ~ '^[a-f0-9]{64}$'),
    plan_sha256 text NOT NULL CHECK (plan_sha256 ~ '^[a-f0-9]{64}$'),
    evidence jsonb NOT NULL CHECK (jsonb_typeof(evidence) = 'object'),
    controls jsonb NOT NULL CHECK (jsonb_typeof(controls) = 'object'),
    exceptions jsonb NOT NULL CHECK (jsonb_typeof(exceptions) = 'array'),
    fenced_lines bigint NOT NULL CHECK (fenced_lines >= 0),
    publish_allowed boolean NOT NULL DEFAULT false CHECK (NOT publish_allowed)
);

CREATE TABLE brickvault.opening_sources (
    run_id uuid NOT NULL REFERENCES brickvault.opening_runs,
    source uuid NOT NULL,
    stream text NOT NULL,
    original_key text NOT NULL,
    disposition text NOT NULL CHECK (disposition IN ('recorded','historical','fenced')),
    fact jsonb NOT NULL CHECK (jsonb_typeof(fact) = 'object'
        AND (fact->>'source') IS NOT DISTINCT FROM source::text),
    PRIMARY KEY (run_id,source),
    UNIQUE (run_id,stream,original_key)
);

CREATE TABLE brickvault.opening_lots (
    run_id uuid NOT NULL,
    lot uuid NOT NULL,
    quantity bigint NOT NULL CHECK (quantity >= 0),
    placement_state text NOT NULL CHECK (placement_state IN ('balanced','unlocated','overplaced')),
    cost_basis text NOT NULL CHECK (cost_basis IN ('unknown','legacy_possibly_weighted')),
    unit_cost numeric(10,4) CHECK (unit_cost >= 0),
    extended_cost numeric(32,4) CHECK (extended_cost IS NOT DISTINCT FROM unit_cost * quantity),
    paid_currency text NOT NULL CHECK (paid_currency ~ '^[A-Z]{3}$'),
    paid_unit numeric(12,2) CHECK (paid_unit >= 0),
    paid_value numeric(32,2) CHECK (paid_value IS NOT DISTINCT FROM paid_unit * quantity),
    CHECK ((unit_cost IS NULL) = (cost_basis = 'unknown')),
    PRIMARY KEY (run_id,lot),
    FOREIGN KEY (run_id,lot) REFERENCES brickvault.opening_sources
);

CREATE TABLE brickvault.opening_positions (
    run_id uuid NOT NULL,
    position_id uuid NOT NULL,
    lot uuid NOT NULL,
    placement uuid,
    location_id uuid,
    quantity bigint NOT NULL CHECK (quantity > 0),
    extended_cost numeric(32,4) CHECK (extended_cost >= 0),
    paid_value numeric(32,2) CHECK (paid_value >= 0),
    PRIMARY KEY (run_id,position_id),
    UNIQUE NULLS NOT DISTINCT (run_id,lot,placement),
    FOREIGN KEY (run_id,lot) REFERENCES brickvault.opening_lots,
    FOREIGN KEY (run_id,placement) REFERENCES brickvault.opening_sources,
    CHECK ((placement IS NULL) = (location_id IS NULL))
);

-- Order totals occur once, including when a parcel spans multiple lines.
-- The source does not provide a trustworthy currency for these amounts.
CREATE TABLE brickvault.opening_orders (
    run_id uuid NOT NULL,
    order_id uuid NOT NULL,
    disposition text NOT NULL,
    order_total numeric(10,2) NOT NULL CHECK (order_total >= 0),
    shipping numeric(10,2) CHECK (shipping >= 0),
    PRIMARY KEY (run_id,order_id),
    FOREIGN KEY (run_id,order_id) REFERENCES brickvault.opening_sources
);

CREATE TABLE brickvault.opening_lines (
    run_id uuid NOT NULL,
    line_id uuid NOT NULL,
    order_id uuid NOT NULL,
    lot uuid,
    ordered bigint NOT NULL CHECK (ordered > 0),
    reserved bigint NOT NULL CHECK (reserved >= 0),
    picked bigint NOT NULL CHECK (picked >= 0),
    uncovered bigint NOT NULL CHECK (uncovered >= 0),
    bridge bigint NOT NULL CHECK (bridge >= 0),
    historical bigint NOT NULL CHECK (historical >= 0),
    unit_price numeric(10,4) NOT NULL CHECK (unit_price >= 0),
    line_total numeric(32,4) NOT NULL CHECK (line_total = ordered * unit_price),
    reasons jsonb NOT NULL CHECK (jsonb_typeof(reasons) = 'array'),
    CHECK (jsonb_array_length(reasons) > 0 OR
        (picked <= reserved AND reserved + bridge + historical <= ordered AND uncovered = 0 AND bridge = 0)),
    PRIMARY KEY (run_id,line_id),
    FOREIGN KEY (run_id,line_id) REFERENCES brickvault.opening_sources
);

-- A picked piece is part of its reservation. A consumed V1 allocation is
-- absent here. Its deduction remains visible on the line and in source facts.
CREATE TABLE brickvault.opening_claims (
    run_id uuid NOT NULL,
    claim_id uuid NOT NULL,
    line_id uuid,
    placement uuid,
    quantity bigint NOT NULL CHECK (quantity > 0),
    picked bigint NOT NULL CHECK (picked >= 0),
    PRIMARY KEY (run_id,claim_id),
    FOREIGN KEY (run_id,claim_id) REFERENCES brickvault.opening_sources,
    FOREIGN KEY (run_id,line_id) REFERENCES brickvault.opening_lines,
    CHECK (line_id IS NOT NULL OR picked = 0)
);

CREATE TABLE brickvault.opening_seals (
    run_id uuid PRIMARY KEY REFERENCES brickvault.opening_runs,
    source_count bigint NOT NULL CHECK (source_count >= 0)
);
ALTER TABLE brickvault.opening_runs ADD FOREIGN KEY (run_id)
    REFERENCES brickvault.opening_seals DEFERRABLE INITIALLY DEFERRED;

CREATE FUNCTION brickvault.protect_opening() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP <> 'INSERT' OR EXISTS (SELECT FROM brickvault.opening_seals WHERE run_id=NEW.run_id)
       OR (TG_TABLE_NAME <> 'opening_runs' AND NOT EXISTS
           (SELECT FROM brickvault.opening_runs WHERE run_id=NEW.run_id)) THEN
        RAISE check_violation USING CONSTRAINT = 'immutable_opening';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION brickvault.protect_opening() FROM PUBLIC;

DO $guard$
DECLARE
    target text;
BEGIN
    FOREACH target IN ARRAY ARRAY['opening_runs','opening_sources','opening_lots','opening_positions',
                                    'opening_orders','opening_lines','opening_claims','opening_seals']
    LOOP
        EXECUTE format('CREATE TRIGGER protect_opening BEFORE INSERT OR UPDATE OR DELETE ON brickvault.%I
                        FOR EACH ROW EXECUTE FUNCTION brickvault.protect_opening()', target);
    END LOOP;
END $guard$;

CREATE FUNCTION brickvault.validate_opening() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    totals jsonb;
    issues jsonb;
BEGIN
    SELECT controls, exceptions INTO STRICT totals, issues FROM brickvault.opening_runs WHERE run_id=NEW.run_id;
    IF (SELECT fenced_lines FROM brickvault.opening_runs WHERE run_id=NEW.run_id) IS DISTINCT FROM
          (SELECT count(*) FROM brickvault.opening_lines WHERE run_id=NEW.run_id AND reasons <> '[]'::jsonb)
       OR NEW.source_count <> (SELECT count(*) FROM brickvault.opening_sources WHERE run_id=NEW.run_id)
       OR (totals #>> '{stock,recorded_units}')::bigint IS DISTINCT FROM
            (SELECT coalesce(sum(quantity),0) FROM brickvault.opening_lots WHERE run_id=NEW.run_id)
       OR (totals #>> '{stock,active_build_units}')::bigint IS DISTINCT FROM
            (SELECT coalesce(sum(quantity),0) FROM brickvault.opening_claims WHERE run_id=NEW.run_id AND line_id IS NULL)
       OR (totals #>> '{custody,active_reservations}')::bigint IS DISTINCT FROM
            (SELECT coalesce(sum(quantity),0) FROM brickvault.opening_claims WHERE run_id=NEW.run_id AND line_id IS NOT NULL)
       OR (totals #>> '{custody,ordered}')::bigint IS DISTINCT FROM
            (SELECT coalesce(sum(ordered),0) FROM brickvault.opening_lines WHERE run_id=NEW.run_id)
       OR (totals #>> '{custody,consumed_at_packing}')::bigint IS DISTINCT FROM
            (SELECT coalesce(sum(bridge+historical),0) FROM brickvault.opening_lines WHERE run_id=NEW.run_id)
    THEN
        RAISE check_violation USING CONSTRAINT = 'opening_controls';
    END IF;
    IF EXISTS (
        SELECT FROM brickvault.opening_lots l
        LEFT JOIN brickvault.opening_positions p USING (run_id,lot)
        WHERE l.run_id=NEW.run_id
        GROUP BY l.run_id,l.lot
        HAVING coalesce(sum(p.quantity),0) <> l.quantity
            OR bool_or(p.quantity IS NOT NULL AND
                      (p.extended_cost IS DISTINCT FROM p.quantity * l.unit_cost
                       OR p.paid_value IS DISTINCT FROM p.quantity * l.paid_unit))
    ) OR EXISTS (
        SELECT FROM brickvault.opening_lines l
        LEFT JOIN brickvault.opening_claims c USING (run_id,line_id)
        WHERE l.run_id=NEW.run_id
        GROUP BY l.run_id,l.line_id
        HAVING coalesce(sum(c.quantity),0) <> l.reserved OR coalesce(sum(c.picked),0) <> l.picked
    ) THEN
        RAISE check_violation USING CONSTRAINT = 'opening_splits';
    END IF;
    -- Check source identity and amounts before accepting even a first import.
    IF (totals #> '{stock,paid_value_by_currency}') IS DISTINCT FROM (
        SELECT coalesce(jsonb_object_agg(paid_currency, paid::text), '{}'::jsonb)
        FROM (SELECT paid_currency, sum(paid_value) AS paid FROM brickvault.opening_lots
              WHERE run_id=NEW.run_id AND paid_value IS NOT NULL GROUP BY paid_currency) amounts
    ) OR EXISTS (
        SELECT FROM brickvault.opening_sources s
        LEFT JOIN brickvault.opening_lots l ON (l.run_id,l.lot)=(s.run_id,s.source)
        WHERE s.run_id=NEW.run_id AND ((s.stream='inventory_items') <> (l.lot IS NOT NULL)
            OR (l.lot IS NOT NULL AND (
                l.quantity IS DISTINCT FROM (s.fact->>'quantity')::bigint
                OR l.unit_cost IS DISTINCT FROM (s.fact#>>'{money,cost_per_unit}')::numeric
                OR l.paid_unit IS DISTINCT FROM (s.fact#>>'{money,price_paid}')::numeric
                OR l.paid_currency IS DISTINCT FROM s.fact#>>'{money,price_currency}')))
    ) OR EXISTS (
        SELECT FROM brickvault.opening_sources s
        LEFT JOIN brickvault.opening_orders o ON (o.run_id,o.order_id)=(s.run_id,s.source)
        WHERE s.run_id=NEW.run_id AND ((s.stream='orders') <> (o.order_id IS NOT NULL)
            OR (o.order_id IS NOT NULL AND (
                o.order_total IS DISTINCT FROM (s.fact->>'total')::numeric
                OR o.shipping IS DISTINCT FROM (s.fact->>'shipping')::numeric
                OR o.disposition IS DISTINCT FROM s.fact->>'disposition')))
    ) OR EXISTS (
        SELECT FROM brickvault.opening_sources s
        LEFT JOIN brickvault.opening_lines l ON (l.run_id,l.line_id)=(s.run_id,s.source)
        WHERE s.run_id=NEW.run_id AND ((s.stream='order_items') <> (l.line_id IS NOT NULL)
            OR (l.line_id IS NOT NULL AND (
                l.order_id IS DISTINCT FROM (s.fact->>'order')::uuid
                OR l.lot IS DISTINCT FROM (s.fact->>'lot')::uuid
                OR l.ordered IS DISTINCT FROM (s.fact->>'quantity')::bigint
                OR l.unit_price IS DISTINCT FROM (s.fact->>'unit_price')::numeric)))
    ) OR EXISTS (
        SELECT FROM brickvault.opening_claims c
        JOIN brickvault.opening_sources s ON (s.run_id,s.source)=(c.run_id,c.claim_id)
        WHERE c.run_id=NEW.run_id AND (
           c.placement IS DISTINCT FROM (s.fact->>'placement')::uuid
           OR (c.line_id IS NULL AND (s.stream <> 'reserved_inventory'
                OR (s.fact->>'active')::boolean IS DISTINCT FROM true
                OR c.quantity IS DISTINCT FROM (s.fact->>'quantity')::bigint))
           OR (c.line_id IS NOT NULL AND (s.stream <> 'order_item_allocations'
                OR s.fact->>'consumed' IS NOT NULL OR s.fact->>'released' IS NOT NULL
                OR c.line_id IS DISTINCT FROM (s.fact->>'line')::uuid
                OR c.quantity IS DISTINCT FROM (s.fact->>'reserved')::bigint
                OR c.picked IS DISTINCT FROM (s.fact->>'picked')::bigint)))
    ) OR EXISTS (
        SELECT FROM brickvault.opening_positions p
        JOIN brickvault.opening_sources s ON (s.run_id,s.source)=(p.run_id,p.placement)
        WHERE p.run_id=NEW.run_id AND (s.stream <> 'inventory_locations'
           OR p.lot IS DISTINCT FROM (s.fact->>'lot')::uuid
           OR p.location_id IS DISTINCT FROM (s.fact->>'location')::uuid
           OR p.quantity IS DISTINCT FROM (s.fact->>'quantity')::bigint)
    ) THEN
        RAISE check_violation USING CONSTRAINT = 'opening_evidence';
    END IF;
    IF issues = '[]'::jsonb AND (
        EXISTS (SELECT FROM brickvault.opening_sources WHERE run_id=NEW.run_id AND disposition='fenced')
        OR EXISTS (SELECT FROM brickvault.opening_lots WHERE run_id=NEW.run_id AND placement_state <> 'balanced')
        OR EXISTS (
            SELECT FROM brickvault.opening_claims c
            LEFT JOIN brickvault.opening_positions p USING (run_id,placement)
            WHERE c.run_id=NEW.run_id GROUP BY c.placement,p.quantity
            HAVING p.quantity IS NULL OR sum(c.quantity)>p.quantity)
    ) THEN
        RAISE check_violation USING CONSTRAINT = 'opening_review_required';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION brickvault.validate_opening() FROM PUBLIC;
CREATE TRIGGER validate_opening BEFORE INSERT ON brickvault.opening_seals
    FOR EACH ROW EXECUTE FUNCTION brickvault.validate_opening();
