-- Review exact V1 source keys and current V2 identities together. These
-- proposals alone have no effect on occupancy. V1's colors PK is the target
-- of color_mappings.bricklink_color_id, never the external LDraw etc. key.
CREATE VIEW brickvault.opening_stock_candidates AS
WITH custody AS MATERIALIZED (
    SELECT * FROM brickvault.opening_position_custody
), qualified AS (
    SELECT p.run_id,p.lot,p.position_id,p.placement,p.quantity,
           p.build_units,p.customer_units,p.unclaimed_units,p.unit_cost,p.currency,p.recorded_cost,
           k.listing,r.plan_sha256,d.decision_sha256,
           s.fact->>'item_no' AS item_number,s.fact->>'condition' AS condition_code,
           color.source AS source_color,color.original_key AS color_key,
           c.id AS catalog_id,c.revision AS catalog_revision,c.source AS catalog_source,c.color_id,
           p.location_id AS source_location,l.id AS location_id,l.revision AS location_revision,l.code,
           count(*) OVER (PARTITION BY p.run_id,p.position_id) AS matches
    FROM custody p
    JOIN brickvault.opening_cost_layers k USING (run_id,position_id)
    JOIN brickvault.opening_runs r USING (run_id)
    JOIN brickvault.opening_cost_declarations d USING (run_id)
    JOIN brickvault.opening_sources s ON (s.run_id,s.source)=(p.run_id,p.lot)
    JOIN brickvault.opening_sources part ON (part.run_id,part.source)=(p.run_id,(s.fact->>'part')::uuid)
    JOIN brickvault.opening_sources color ON (color.run_id,color.source)=(p.run_id,(s.fact->>'color')::uuid)
    JOIN brickvault.opening_sources b ON (b.run_id,b.source)=(p.run_id,p.location_id)
    JOIN brickvault.locations l ON l.code=b.fact->>'code'
    JOIN brickvault.catalog c ON c.item_type='part' AND c.item_number=s.fact->>'item_no'
        AND c.condition=CASE s.fact->>'condition' WHEN 'N' THEN 'new' WHEN 'U' THEN 'used' END
        AND c.color_state='known' AND c.color_id::text=color.original_key
        AND c.integration_eligible AND c.variant IS NULL AND c.completeness IN ('complete','not-applicable')
    WHERE k.basis='owner_declared' AND k.item_type='PART' AND p.quantity BETWEEN 1 AND 2147483647
      AND NOT p.requires_review AND p.picked_units=0 AND p.unit_cost IS NOT NULL
      AND p.build_units+p.customer_units+p.unclaimed_units=p.quantity
      AND s.stream='inventory_items' AND s.disposition='recorded' AND s.fact->>'color_state'='local'
      AND part.stream='parts' AND part.disposition='recorded'
      AND coalesce(part.fact->>'bricklink_part_num',part.fact->>'part_num')=c.item_number
      AND color.stream='colors' AND color.disposition='recorded'
      AND b.stream='locations' AND b.disposition='recorded' AND b.fact->>'archived'='false'
      AND NOT EXISTS (SELECT FROM brickvault.location_registry_events e WHERE e.location_id=l.id AND e.kind='archived')
      AND NOT EXISTS (SELECT FROM jsonb_array_elements(r.exceptions) e
                      WHERE e->>'source' IN (part.source::text,color.source::text))
), covered AS (
    SELECT run_id,position_id,sum(quantity) AS units
    FROM brickvault.opening_fulfillment_sources
    WHERE coverage='declared' AND claim_slots IS NOT NULL AND picked=0
    GROUP BY run_id,position_id
), unique_positions AS (
    SELECT q.* FROM qualified q LEFT JOIN covered h USING (run_id,position_id)
    WHERE q.matches=1 AND coalesce(h.units,0)=q.customer_units
), whole_lots AS (
    SELECT q.run_id,q.lot FROM unique_positions q JOIN brickvault.opening_lots l USING (run_id,lot)
    GROUP BY q.run_id,q.lot,l.quantity HAVING sum(q.quantity)=l.quantity
)
SELECT u.* FROM unique_positions u JOIN whole_lots USING (run_id,lot);
REVOKE ALL ON brickvault.opening_stock_candidates FROM PUBLIC;

-- A rehearsal chooses a single sealed snapshot and one immutable roster.
-- Positions are keyed by (run_id,position_id), without supplier receipts.
CREATE TABLE brickvault.opening_stock_admissions (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    run_id uuid NOT NULL REFERENCES brickvault.opening_seals,
    reviewed_sha256 text NOT NULL CHECK (reviewed_sha256 ~ '^[a-f0-9]{64}$'),
    positions jsonb NOT NULL CHECK (jsonb_typeof(positions)='array' AND jsonb_array_length(positions)>0)
);
REVOKE ALL ON brickvault.opening_stock_admissions FROM PUBLIC;

CREATE FUNCTION brickvault.guard_opening_stock() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
DECLARE
    current_roster jsonb;
    target record;
    bins uuid[];
BEGIN
    IF TG_OP<>'INSERT' THEN
        RAISE check_violation USING CONSTRAINT='immutable_opening_stock';
    END IF;
    IF NEW.reviewed_sha256 IS DISTINCT FROM encode(sha256(convert_to(NEW.positions::text,'UTF8')),'hex') THEN
        RAISE check_violation USING CONSTRAINT='opening_stock_review';
    END IF;
    -- Recount previews take the shared side across the scope check and freeze.
    PERFORM pg_advisory_xact_lock(471139,145);
    IF EXISTS (SELECT FROM brickvault.opening_stock_admissions WHERE run_id=NEW.run_id
               AND reviewed_sha256=NEW.reviewed_sha256 AND positions=NEW.positions) THEN
        RETURN NULL;
    END IF;

    FOR target IN SELECT DISTINCT x.location_id,x.code FROM jsonb_to_recordset(NEW.positions)
        AS x(location_id uuid,code text) ORDER BY x.location_id
    LOOP
        PERFORM brickvault.confirm_location_label(target.location_id,target.code,true,'opening_stock_location');
        bins:=array_append(bins,target.location_id);
    END LOOP;
    PERFORM brickvault.lock_location_capacity_fences(bins);
    PERFORM 1 FROM brickvault.bin_lock_policy_fence WHERE singleton FOR SHARE;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='bin_lock_policy_stale'; END IF;
    PERFORM 1 FROM brickvault.catalog WHERE id IN (
        SELECT x.catalog_id FROM jsonb_to_recordset(NEW.positions) AS x(catalog_id uuid)
    ) ORDER BY id FOR SHARE;

    -- Rebuild under lock. Review includes all positions in every qualifying
    -- lot and the sealed plan and cost decision. Never trust input amounts.
    SELECT jsonb_agg(to_jsonb(c) ORDER BY c.position_id) INTO current_roster
    FROM brickvault.opening_stock_candidates c WHERE c.run_id=NEW.run_id;
    IF current_roster::text IS DISTINCT FROM NEW.positions::text OR current_roster IS NULL THEN
        RAISE check_violation USING CONSTRAINT='opening_stock_changed';
    END IF;
    IF EXISTS (SELECT FROM jsonb_to_recordset(current_roster)
        AS x(location_id uuid,catalog_id uuid,catalog_revision integer)
        WHERE NOT brickvault.bin_allows_part(x.location_id,x.catalog_id,x.catalog_revision)) THEN
        RAISE check_violation USING CONSTRAINT='opening_stock_bin_lock';
    END IF;
    FOR target IN SELECT x.location_id,sum(x.quantity)::bigint AS units
        FROM jsonb_to_recordset(current_roster) AS x(location_id uuid,quantity integer)
        GROUP BY x.location_id ORDER BY x.location_id
    LOOP
        PERFORM brickvault.check_location_capacity(target.location_id,target.units,0);
    END LOOP;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION brickvault.guard_opening_stock() FROM PUBLIC;
CREATE TRIGGER guard_opening_stock BEFORE INSERT OR UPDATE OR DELETE ON brickvault.opening_stock_admissions
    FOR EACH ROW EXECUTE FUNCTION brickvault.guard_opening_stock();
CREATE TRIGGER guard_opening_stock_truncate BEFORE TRUNCATE ON brickvault.opening_stock_admissions
    FOR EACH STATEMENT EXECUTE FUNCTION brickvault.guard_opening_stock();

-- Keep the narrow occupancy interface independent of receipt-only operations.
CREATE VIEW brickvault.physical_stock_positions AS
SELECT 'receipt'::text AS origin,id AS position_id,location_id,catalog_id,catalog_revision,quantity
FROM brickvault.current_placement_stock WHERE quantity>0
UNION ALL
SELECT 'opening',x.position_id,x.location_id,x.catalog_id,x.catalog_revision,x.quantity
FROM brickvault.opening_stock_admissions a CROSS JOIN LATERAL jsonb_to_recordset(a.positions)
    AS x(position_id uuid,location_id uuid,catalog_id uuid,catalog_revision integer,quantity integer);
REVOKE ALL ON brickvault.physical_stock_positions FROM PUBLIC;

CREATE OR REPLACE FUNCTION brickvault.location_physical_stock(bin uuid)
RETURNS TABLE(physical_quantity bigint,position_count bigint)
LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
    SELECT coalesce(sum(s.quantity),0)::bigint,count(*) FROM brickvault.physical_stock_positions s
    WHERE s.location_id=bin;
$$;
REVOKE ALL ON FUNCTION brickvault.location_physical_stock(uuid) FROM PUBLIC;
