-- Store the owner's decision alongside the historical ledger. The immutable
-- position is the layer identity. No purchase, delivery or offer is created.
CREATE TABLE brickvault.opening_cost_declarations (
    run_id uuid PRIMARY KEY REFERENCES brickvault.opening_runs,
    scope text NOT NULL CHECK (scope IN ('parts', 'all_listed')),
    unit_cost numeric NOT NULL CHECK (unit_cost > 0 AND unit_cost < 1000000 AND scale(unit_cost) = 3),
    decision_sha256 text NOT NULL CHECK (decision_sha256 ~ '^[0-9a-f]{64}$'),
    positions_sha256 text NOT NULL CHECK (positions_sha256 ~ '^[0-9a-f]{64}$')
);

CREATE TRIGGER protect_opening BEFORE INSERT OR UPDATE OR DELETE ON brickvault.opening_cost_declarations
    FOR EACH ROW EXECUTE FUNCTION brickvault.protect_opening();
-- Row triggers cannot see TRUNCATE. The derived balances depend on the
-- sealed sources and positions as well as the declaration itself.
DO $guard$
DECLARE
    target text;
BEGIN
    FOREACH target IN ARRAY ARRAY['opening_runs','opening_sources','opening_lots','opening_positions',
                                    'opening_orders','opening_lines','opening_claims','opening_seals',
                                    'opening_cost_declarations']
    LOOP
        EXECUTE format('CREATE TRIGGER protect_opening_truncate BEFORE TRUNCATE ON brickvault.%I
                        FOR EACH STATEMENT EXECUTE FUNCTION brickvault.protect_opening()', target);
    END LOOP;
END $guard$;

-- Count all bindings, including retained zero rows, before expanding lots
-- into positions. Holds and claims are part of the same physical quantity.
CREATE VIEW brickvault.opening_cost_layers AS
WITH bound AS (
    SELECT s.run_id, s.source AS lot, s.fact->>'item_type' AS item_type,
           s.fact->>'bl_inventory_id' AS listing, s.fact#>>'{money,cost_per_unit}' AS legacy_unit_cost,
           count(*) OVER (PARTITION BY s.run_id,s.fact->>'bl_inventory_id') AS bindings
    FROM brickvault.opening_sources s WHERE s.stream='inventory_items'
), layers AS (
    SELECT p.run_id,p.position_id,p.lot,p.placement,p.location_id,p.quantity,
           b.listing,b.item_type,b.legacy_unit_cost,
           CASE WHEN b.listing IS NOT NULL AND b.bindings=1
                     AND (d.scope='all_listed' OR b.item_type='PART') THEN d.unit_cost END AS rate
    FROM brickvault.opening_positions p
    JOIN bound b USING (run_id,lot)
    JOIN brickvault.opening_cost_declarations d USING (run_id)
)
SELECT run_id,position_id,lot,placement,location_id,quantity,listing,item_type,legacy_unit_cost,
       CASE WHEN rate IS NULL THEN 'source_only' ELSE 'owner_declared' END AS basis,
       CASE WHEN rate IS NOT NULL THEN 'USD' END AS currency,
       rate AS unit_cost, rate*quantity AS extended_cost
FROM layers;

CREATE VIEW brickvault.opening_cost_balances AS
SELECT d.run_id,d.decision_sha256,d.positions_sha256,d.scope,d.unit_cost,'USD'::text AS currency,
       count(l.position_id) AS positions,coalesce(sum(l.quantity),0) AS recorded_units,
       count(DISTINCT l.lot) FILTER (WHERE l.unit_cost IS NOT NULL) AS declared_lots,
       coalesce(sum(l.quantity) FILTER (WHERE l.unit_cost IS NOT NULL),0) AS declared_units,
       sum(l.extended_cost) AS declared_amount,
       coalesce(sum(l.quantity) FILTER (WHERE l.unit_cost IS NULL),0) AS source_only_units,
       coalesce(sum(l.quantity) FILTER (WHERE l.unit_cost IS NULL AND l.legacy_unit_cost IS NULL),0) AS unknown_units,
       coalesce(sum(l.quantity) FILTER (WHERE l.unit_cost IS NOT NULL AND l.placement IS NULL),0)
           AS unresolved_placement_units
FROM brickvault.opening_cost_declarations d
LEFT JOIN brickvault.opening_cost_layers l USING (run_id)
GROUP BY d.run_id;

-- The two canonical documents contain only flat scalar fields. Match the
-- offline encoder's key order, exact decimal strings and explicit nulls.
CREATE FUNCTION brickvault.opening_cost_object(doc jsonb) RETURNS text
LANGUAGE sql IMMUTABLE STRICT SET search_path=pg_catalog AS $$
    SELECT '{' || string_agg(to_json(key)::text || ':' || value::text, ',' ORDER BY key COLLATE "C") || '}'
    FROM jsonb_each(doc)
$$;
REVOKE ALL ON FUNCTION brickvault.opening_cost_object(jsonb) FROM PUBLIC;

CREATE FUNCTION brickvault.validate_opening_cost() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
DECLARE
    totals brickvault.opening_cost_balances%ROWTYPE;
    opening brickvault.opening_runs%ROWTYPE;
    eligible text;
    positions text;
    terms text;
BEGIN
    SELECT * INTO totals FROM brickvault.opening_cost_balances WHERE run_id=NEW.run_id;
    IF NOT FOUND THEN
        -- A historical rehearsal without an owner decision stays unpriced.
        RETURN NEW;
    END IF;
    SELECT * INTO STRICT opening FROM brickvault.opening_runs WHERE run_id=NEW.run_id;
    IF totals.declared_units=0 OR totals.recorded_units IS DISTINCT FROM
            (opening.controls#>>'{stock,recorded_units}')::numeric THEN
        RAISE check_violation USING CONSTRAINT='opening_cost_coverage';
    END IF;

    SELECT '[' || string_agg('[' || to_json(lot)::text || ',' || to_json(listing)::text ||
                            ',' || units::text || ']', ',' ORDER BY lot) || ']'
    INTO eligible
    FROM (SELECT lot,listing,sum(quantity) AS units FROM brickvault.opening_cost_layers
          WHERE run_id=NEW.run_id AND basis='owner_declared' GROUP BY lot,listing) roster;

    terms := brickvault.opening_cost_object(jsonb_build_object(
        'format','listed-opening-cost-1','installation',opening.installation,'snapshot',opening.snapshot,
        'input_sha256',opening.input_sha256,'plan_sha256',opening.plan_sha256,
        'scope',totals.scope,'currency',totals.currency,'unit_cost',totals.unit_cost::text,
        'declared_units',totals.declared_units,'declared_amount',totals.declared_amount::text,
        'eligible_sha256',encode(sha256(convert_to(eligible,'UTF8')),'hex')));
    IF totals.decision_sha256 IS DISTINCT FROM encode(sha256(convert_to(terms,'UTF8')),'hex') THEN
        RAISE check_violation USING CONSTRAINT='opening_cost_decision';
    END IF;

    SELECT '[' || string_agg(brickvault.opening_cost_object(jsonb_build_object(
        'position_id',position_id,'lot',lot,'placement',placement,'location_id',location_id,
        'quantity',quantity,'basis',basis,'legacy_unit_cost',legacy_unit_cost,
        'unit_cost',unit_cost::text,'extended_cost',extended_cost::text)), ',' ORDER BY position_id) || ']'
    INTO positions FROM brickvault.opening_cost_layers WHERE run_id=NEW.run_id;
    IF totals.positions_sha256 IS DISTINCT FROM encode(sha256(convert_to(positions,'UTF8')),'hex') THEN
        RAISE check_violation USING CONSTRAINT='opening_cost_positions';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION brickvault.validate_opening_cost() FROM PUBLIC;
CREATE TRIGGER validate_opening_cost BEFORE INSERT ON brickvault.opening_seals
    FOR EACH ROW EXECUTE FUNCTION brickvault.validate_opening_cost();
