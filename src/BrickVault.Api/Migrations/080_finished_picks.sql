-- A build has one physical identity even when many receipts supplied it.
-- Use the order's existing custody version, receipt and retry journal. The
-- original placement FK is exclusively for ordinary receipt positions.
ALTER TABLE brickvault.fulfillment_events
    DROP CONSTRAINT fulfillment_events_kind_check,
    ADD COLUMN finished_position_id uuid REFERENCES brickvault.project_outputs(command_id),
    ADD COLUMN finished_demand_id uuid REFERENCES brickvault.sim_customer_demand_events(id),
    ADD COLUMN finished_pick_id uuid REFERENCES brickvault.fulfillment_events(id),
    ADD COLUMN finished_contents smallint,
    ADD CONSTRAINT fulfillment_events_kind_check CHECK(kind IN
        ('pick','short','substitution','pack','handoff','cancel','recover','return','inspect','finished-pick','finished-restore')),
    ADD CONSTRAINT finished_custody_fields CHECK (CASE WHEN kind IN ('finished-pick','finished-restore') THEN
        finished_position_id IS NOT NULL AND finished_demand_id IS NOT NULL AND inventory_id IS NOT NULL
        AND position_id IS NULL AND parcel_id IS NULL AND destination_location_id IS NULL AND basis_mode IS NULL
        AND observed_condition IS NOT NULL AND observed_condition IN ('N','U')
        AND bin_code IS NOT NULL AND tote_code IS NOT NULL AND length(tote_code) BETWEEN 1 AND 64
        AND btrim(tote_code)=tote_code AND tote_code !~ '[[:cntrl:]]'
        AND CASE WHEN kind='finished-pick' THEN finished_pick_id IS NULL
            ELSE finished_pick_id IS NOT NULL AND coalesce(btrim(reason),'')<>'' AND coalesce(btrim(evidence),'')<>'' END
        ELSE num_nonnulls(finished_position_id,finished_demand_id,finished_pick_id,finished_contents)=0 END);
CREATE UNIQUE INDEX finished_pick_return_once ON brickvault.fulfillment_events(finished_pick_id)
    WHERE finished_pick_id IS NOT NULL;
CREATE INDEX finished_pick_by_position ON brickvault.fulfillment_events(finished_position_id)
    WHERE kind='finished-pick';

CREATE VIEW brickvault.finished_totes AS
SELECT e.id AS pick_id,e.order_id,e.inventory_id,e.finished_position_id AS position_id,e.tote_code
FROM brickvault.fulfillment_events e
WHERE e.kind='finished-pick' AND NOT EXISTS (
    SELECT FROM brickvault.fulfillment_events r WHERE r.finished_pick_id=e.id);
GRANT SELECT ON brickvault.finished_totes TO bv_api;

-- The collector needs only the order and lot, never tote labels.
CREATE VIEW brickvault.picked_finished_claims AS
SELECT order_id,inventory_id FROM brickvault.finished_totes;
GRANT SELECT ON brickvault.picked_finished_claims TO bv_worker;
GRANT EXECUTE ON FUNCTION brickvault.lock_finished_order_sources(bigint[]) TO bv_api;
GRANT INSERT(finished_binding_id,finished_reserved) ON brickvault.sim_customer_demand_events TO bv_api;

CREATE OR REPLACE VIEW brickvault.physical_stock_positions AS
SELECT 'receipt'::text AS origin,id AS position_id,location_id,catalog_id,catalog_revision,quantity
FROM brickvault.current_placement_stock WHERE quantity>0
UNION ALL
SELECT 'opening',s.position_id,s.location_id,s.catalog_id,s.catalog_revision,
       (s.quantity-coalesce(t.units,0)-coalesce(project.units,0)-coalesce(used.units,0))::integer
FROM brickvault.opening_stock_scopes s LEFT JOIN (
    SELECT run_id,position_id,sum(quantity) AS units FROM brickvault.opening_pick_balances
    GROUP BY run_id,position_id
) t USING (run_id,position_id)
LEFT JOIN (
    SELECT run_id,position_id,sum(checked_out) AS units FROM brickvault.project_opening_custody
    GROUP BY run_id,position_id
) project USING (run_id,position_id)
LEFT JOIN (
    SELECT run_id,position_id,sum(quantity) AS units FROM brickvault.project_opening_consumption_inputs
    GROUP BY run_id,position_id
) used USING (run_id,position_id)
WHERE s.quantity>coalesce(t.units,0)+coalesce(project.units,0)+coalesce(used.units,0)
UNION ALL
SELECT 'project-output',o.command_id,o.location_id,o.catalog_id,o.catalog_revision,1
FROM brickvault.current_project_outputs o WHERE o.disposition_state IS DISTINCT FROM 'lost'
    AND NOT EXISTS (SELECT FROM brickvault.finished_totes t WHERE t.position_id=o.command_id)
UNION ALL
SELECT 'opening-project',h.hold_id,h.project_location_id,h.catalog_id,h.catalog_revision,h.checked_out
FROM brickvault.project_opening_custody h;

CREATE OR REPLACE FUNCTION brickvault.pick_tote_conflict(customer_order bigint, tote text, opening boolean)
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT EXISTS (
        SELECT FROM (
            SELECT order_id,tote_code,false AS from_opening FROM brickvault.fulfillment_balances
            WHERE state IN ('picked','packed','recovery')
            UNION ALL
            SELECT order_id,tote_code,false FROM brickvault.finished_totes
            UNION ALL
            SELECT e.remote_order,b.tote_code,true FROM (
                SELECT pick_id,tote_code FROM brickvault.opening_loose_balances
                UNION ALL
                SELECT pick_id,tote_code FROM brickvault.opening_parcel_balances
            ) b
            JOIN brickvault.opening_pick_events e ON e.id=b.pick_id
        ) active
        WHERE (active.order_id=customer_order AND (active.tote_code<>tote OR active.from_opening<>opening))
           OR (active.order_id<>customer_order AND upper(active.tote_code)=upper(tote))
    )
$$;
REVOKE ALL ON FUNCTION brickvault.pick_tote_conflict(bigint,text,boolean) FROM PUBLIC;

CREATE OR REPLACE VIEW brickvault.fulfillment_line_obligations AS
SELECT d.order_id,d.inventory_id,d.required_quantity,
    CASE WHEN d.finished_reserved THEN 'review' ELSE d.state END AS state,
    CASE WHEN d.finished_reserved THEN coalesce(d.reason,
        CASE WHEN EXISTS (SELECT FROM brickvault.picked_finished_claims t
            WHERE t.order_id=d.order_id AND t.inventory_id=d.inventory_id)
        THEN 'finished_pack_required' ELSE 'finished_pick_required' END) ELSE d.reason END AS reason,
    (coalesce(a.allocated,0)+d.finished_reserved::integer)::integer AS allocated,
    greatest(0,d.protected_quantity-coalesce(a.allocated,0)-d.finished_reserved::integer-coalesce(p.covered_quantity,0))::integer AS shortfall
FROM brickvault.current_customer_demands d
LEFT JOIN LATERAL (SELECT sum(quantity) allocated FROM brickvault.sim_customer_demand_allocations WHERE event_id=d.id) a ON true
LEFT JOIN brickvault.fulfillment_line_progress p ON p.order_id=d.order_id AND p.inventory_id=d.inventory_id;

-- Demand and physical custody serialize in the same order as receipt picks.
-- The cancellation event can release a claim only after its physical return.
CREATE FUNCTION brickvault.protect_finished_tote() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF TG_TABLE_NAME='sim_customer_demand_events' THEN
        IF EXISTS (SELECT FROM brickvault.finished_totes WHERE order_id=NEW.order_id AND inventory_id=NEW.inventory_id) THEN
            RAISE check_violation USING CONSTRAINT='finished_tote_occupied';
        END IF;
    ELSE
        PERFORM 1 FROM brickvault.project_outputs WHERE command_id=NEW.position_id FOR UPDATE;
        IF EXISTS (SELECT FROM brickvault.finished_totes WHERE position_id=NEW.position_id) THEN
            RAISE check_violation USING CONSTRAINT='finished_tote_occupied';
        END IF;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER protect_finished_tote_claim BEFORE INSERT ON brickvault.sim_customer_demand_events
    FOR EACH ROW WHEN (NEW.state='cancelled') EXECUTE FUNCTION brickvault.protect_finished_tote();
CREATE TRIGGER protect_finished_tote_inspection BEFORE INSERT ON brickvault.project_output_inspections
    FOR EACH ROW EXECUTE FUNCTION brickvault.protect_finished_tote();
CREATE TRIGGER protect_finished_tote_disposition BEFORE INSERT ON brickvault.project_output_dispositions
    FOR EACH ROW EXECUTE FUNCTION brickvault.protect_finished_tote();

-- A picked unit needs a usable return path. Serialize irreversible changes
-- with the location and catalog row locks held throughout pick and return.
CREATE FUNCTION brickvault.protect_finished_return() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF TG_TABLE_NAME='location_registry_events' THEN
        PERFORM 1 FROM brickvault.locations WHERE id=NEW.location_id FOR UPDATE;
        IF EXISTS (SELECT FROM brickvault.finished_totes t JOIN brickvault.current_project_outputs o
                   ON o.command_id=t.position_id WHERE o.location_id=NEW.location_id)
        THEN RAISE check_violation USING CONSTRAINT='finished_return_bin_required'; END IF;
    ELSIF EXISTS (SELECT FROM brickvault.finished_totes t JOIN brickvault.project_outputs o
                  ON o.command_id=t.position_id WHERE o.catalog_id=OLD.id)
        AND (to_jsonb(NEW)-ARRAY['name','revision']) IS DISTINCT FROM (to_jsonb(OLD)-ARRAY['name','revision']) THEN
        RAISE check_violation USING CONSTRAINT='finished_return_catalog_required';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER protect_finished_return_bin BEFORE INSERT ON brickvault.location_registry_events
    FOR EACH ROW WHEN (NEW.kind='archived') EXECUTE FUNCTION brickvault.protect_finished_return();
CREATE TRIGGER protect_finished_return_catalog AFTER UPDATE ON brickvault.catalog
    FOR EACH ROW EXECUTE FUNCTION brickvault.protect_finished_return();
REVOKE ALL ON FUNCTION brickvault.protect_finished_return() FROM PUBLIC;

-- Use the original dimensions and the current verified identity for a
-- renamed build. A different identity never inherits this permission.
CREATE VIEW brickvault.finished_return_identities AS
SELECT o.command_id AS position_id,o.location_id,o.catalog_id,o.catalog_revision,c.revision AS current_revision
FROM brickvault.current_project_outputs o
JOIN brickvault.catalog c ON c.id=o.catalog_id AND c.integration_eligible
WHERE (brickvault.part_out_catalog_snapshot(c)-ARRAY['name','revision']) =
      (o.catalog-ARRAY['name','revision']);
GRANT SELECT ON brickvault.finished_return_identities TO bv_api;

CREATE OR REPLACE FUNCTION brickvault.storage_candidates_for_draft(wanted uuid, recorded integer, incoming integer, target uuid,
    source_position uuid, consumed integer, assigned jsonb, lock_revision integer)
RETURNS TABLE(bin_id uuid, bin_revision integer, code text, name text, matching bigint, occupied bigint,
    piece_limit bigint, remaining bigint, allowed boolean, verified boolean, projected_fill numeric,
    score integer, reasons text[], result_count integer, current_fill numeric, oversized boolean,
    same_part boolean, cabinet_match boolean, sort_rank integer)
LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
WITH policy AS (
    SELECT coalesce(p.result_count,5) AS page_size,coalesce(p.consolidate,true) AS consolidate,
        coalesce(p.mix_parts,true) AS mix_parts,coalesce(p.mix_colors,true) AS mix_colors,
        coalesce(p.mix_conditions,true) AS mix_conditions,coalesce(p.max_fill_percent,90) AS fill_limit,
        coalesce(p.packing_mode,'loose') AS mode
    FROM (VALUES (1)) seed(k) LEFT JOIN (SELECT * FROM brickvault.storage_policies ORDER BY version DESC LIMIT 1) p ON true
), measures AS NOT MATERIALIZED (
    SELECT DISTINCT ON (i.catalog_id,i.catalog_revision) i.catalog_id,i.catalog_revision,
        i.length_mm AS a,i.width_mm AS b,i.height_mm AS c,i.keep_upright,i.length_mm*i.width_mm*i.height_mm*100 /
        CASE WHEN p.mode='loose' THEN i.loose_percent ELSE i.stacked_percent END AS volume
    FROM brickvault.storage_items i CROSS JOIN policy p ORDER BY i.catalog_id,i.catalog_revision,i.version DESC
), item AS (
    SELECT parent.id,c.id IS NOT NULL AS known_identity,c.source,c.item_type,c.item_number,c.variant,
        c.color_id,c.color_state,c.condition,m.a,m.b,m.c,m.volume,m.keep_upright
    FROM brickvault.catalog parent
    LEFT JOIN brickvault.storage_identities c ON c.id=parent.id AND c.revision=recorded
    LEFT JOIN measures m ON m.catalog_id=c.id AND m.catalog_revision=recorded
    WHERE parent.id=wanted AND (lock_revision=recorded OR (lock_revision>recorded AND EXISTS (
        SELECT FROM (
            SELECT catalog_id,catalog_revision,current_revision,location_id FROM brickvault.opening_return_identities
            UNION ALL
            SELECT catalog_id,catalog_revision,current_revision,location_id FROM brickvault.finished_return_identities
        ) identity_match
        WHERE (identity_match.catalog_id,identity_match.catalog_revision,identity_match.current_revision,identity_match.location_id)
            =(wanted,recorded,lock_revision,target))))
), profile AS MATERIALIZED (
    SELECT DISTINCT ON (b.location_id) b.* FROM brickvault.storage_bins b
    WHERE target IS NULL OR b.location_id=target ORDER BY b.location_id,b.version DESC
), live AS NOT MATERIALIZED (
    SELECT s.* FROM brickvault.physical_stock_positions s
    WHERE s.quantity>0 AND (target IS NULL OR s.location_id=target)
), draft AS (
    SELECT s.location_id,s.catalog_id,s.catalog_revision,
        s.quantity-CASE WHEN s.origin='receipt' AND s.position_id=source_position THEN consumed ELSE 0 END AS quantity
    FROM live s
    UNION ALL
    SELECT a."locationId",a."catalogId",a."catalogRevision",a.quantity
    FROM jsonb_to_recordset(assigned) AS a("locationId" uuid,"catalogId" uuid,"catalogRevision" integer,quantity integer)
    WHERE target IS NULL OR a."locationId"=target
), live_totals AS MATERIALIZED (
    SELECT s.location_id,sum(s.quantity)::bigint AS units
    FROM live s WHERE source_position IS NOT NULL GROUP BY s.location_id
), stock AS (
    SELECT s.location_id,s.catalog_id,s.catalog_revision,s.quantity,m.volume,
        (m.a,m.b,m.c,m.keep_upright) IS NOT DISTINCT FROM (i.a,i.b,i.c,i.keep_upright) AS same_shape,
        least(m.a,m.b,m.c) AS inner_side,
        (s.catalog_id=wanted AND s.catalog_revision=recorded) OR (c.id IS NOT NULL AND i.known_identity AND
            (c.source,c.item_type,c.item_number,c.variant,c.color_state,c.color_id,c.condition) IS NOT DISTINCT FROM
            (i.source,i.item_type,i.item_number,i.variant,i.color_state,i.color_id,i.condition)) AS exact,
        CASE WHEN c.id IS NULL THEN jsonb_build_array(s.catalog_id,s.catalog_revision)
            ELSE jsonb_build_array(c.source,c.item_type,c.item_number,c.variant,c.color_state,c.color_id,c.condition) END AS sku,
        CASE WHEN c.id IS NULL OR NOT i.known_identity THEN NULL ELSE
            (c.source,c.item_type,c.item_number,c.variant) IS NOT DISTINCT FROM
            (i.source,i.item_type,i.item_number,i.variant) END AS same_part,
        CASE WHEN c.id IS NULL OR NOT i.known_identity THEN NULL ELSE
            (c.color_state,c.color_id) IS NOT DISTINCT FROM (i.color_state,i.color_id) END AS same_color,
        CASE WHEN c.id IS NULL OR NOT i.known_identity THEN NULL ELSE c.condition=i.condition END AS same_condition
    FROM draft s CROSS JOIN item i
    LEFT JOIN brickvault.storage_identities c ON c.id=s.catalog_id AND c.revision=s.catalog_revision
    LEFT JOIN measures m ON m.catalog_id=s.catalog_id AND m.catalog_revision=s.catalog_revision
    WHERE s.quantity>0
), totals AS MATERIALIZED (
    SELECT s.location_id,sum(s.quantity)::bigint AS units,
        sum(s.quantity) FILTER (WHERE s.exact)::bigint AS identical,
        sum(s.quantity) FILTER (WHERE s.same_shape)::bigint AS like_units,
        max(s.inner_side) FILTER (WHERE NOT s.same_shape) AS other_side,
        bool_or(s.same_part AND s.same_condition) AS neighbor,
        bool_or(NOT s.exact AND s.same_part IS NOT TRUE) AS other_part,
        bool_or(NOT s.exact AND s.same_part IS NOT FALSE AND s.same_color IS NOT TRUE) AS other_color,
        bool_or(NOT s.exact AND s.same_condition IS NOT TRUE) AS other_condition,
        count(DISTINCT s.sku) AS kinds,
        bool_or(s.same_part IS NULL) AS unknown_identity,
        sum(s.volume*s.quantity) AS used_volume,bool_or(s.volume IS NULL) AS missing_volume
    FROM stock s GROUP BY s.location_id
), places AS (
    -- Placeholder and test labels are never automatic destinations. A
    -- historical label can still be inspected explicitly by its identifier.
    SELECT l.* FROM brickvault.locations l
    LEFT JOIN profile b ON b.location_id=l.id
    WHERE l.id=target OR (target IS NULL
        AND lower(btrim(l.name))<>'unassigned' AND lower(btrim(l.code))<>'unassigned'
        AND lower(coalesce(b.cabinet,''))<>'unassigned'
        AND concat_ws(' ',l.code,l.name,b.cabinet) !~* '(smoke-bin-|smk-)')
), preferred AS (
    SELECT upper(b.cabinet) AS cabinet,max(b.drawer::bigint*1000000+b.slot) AS last_slot
    FROM totals t JOIN profile b ON b.location_id=t.location_id
    JOIN places l ON l.id=t.location_id
    WHERE target IS NULL AND t.neighbor AND b.cabinet IS NOT NULL AND b.storage_type<>'container' AND NOT EXISTS (
        SELECT FROM brickvault.location_registry_events e WHERE e.location_id=b.location_id AND e.kind='archived')
    GROUP BY upper(b.cabinet) ORDER BY count(*) DESC,upper(b.cabinet) LIMIT 1
), inputs AS (
    SELECT l.id,l.revision,l.code::text,l.name::text,
        coalesce(t.identical,0) AS matched,coalesce(t.units,0) AS units,cap.piece_limit AS lim,
        coalesce(actual.units,0) AS live_units,
        t.other_side IS NOT NULL AND i.volume IS NOT NULL AS mixed_shapes,
        b.separate_space,coalesce(t.neighbor,false) AS same_part,
        CASE WHEN NOT coalesce(t.missing_volume,false) THEN coalesce(t.used_volume,0) END AS current_volume,
        b.separate_space AND t.other_side+least(i.a,i.b,i.c)>greatest(b.length_mm,b.width_mm,b.height_mm)+0.5 AS overlap,
        coalesce(t.kinds,0) AS kinds,coalesce(t.like_units,0) AS like_units,
        p.page_size,p.consolidate,p.fill_limit,b.sort_order,b.sku_limit,b.cabinet,b.drawer,b.slot,
        upper(b.cabinet)=pref.cabinet AS nearby,
        CASE WHEN upper(b.cabinet)=pref.cabinet AND b.drawer::bigint*1000000+b.slot>pref.last_slot
            THEN b.drawer::bigint*1000000+b.slot END AS next_slot,
        brickvault.storage_grid(b.length_mm,b.width_mm,b.height_mm,i.a,i.b,i.c,i.keep_upright) AS grid_limit,
        b.length_mm*b.width_mm*b.height_mm AS capacity,
        coalesce(t.used_volume,0)+coalesce(i.volume,0)*incoming AS projected,
        coalesce(t.missing_volume,false) OR i.volume IS NULL AS incomplete,
        EXISTS (SELECT FROM brickvault.location_registry_events e WHERE e.location_id=l.id AND e.kind='archived') AS archived,
        NOT brickvault.bin_allows_part(l.id,wanted,lock_revision) AS locked,
        NOT i.known_identity OR coalesce(t.unknown_identity,false) AS unknown_identity,
        b.storage_type='container' AS container,
        b.storage_type NOT IN ('any','container') AND
            (NOT i.known_identity OR NOT (i.item_type = ANY(string_to_array(b.storage_type,'+')))) AS wrong_type,
        b.condition<>'any' AND (NOT i.known_identity OR b.condition<>i.condition) AS wrong_condition,
        t.other_part AND NOT coalesce(b.mix_parts,p.mix_parts) AS part_conflict,
        t.other_color AND NOT coalesce(b.mix_colors,p.mix_colors) AS color_conflict,
        t.other_condition AND NOT coalesce(b.mix_conditions,p.mix_conditions) AS condition_conflict
    FROM places l CROSS JOIN item i CROSS JOIN policy p
    LEFT JOIN totals t ON t.location_id=l.id LEFT JOIN profile b ON b.location_id=l.id
    LEFT JOIN live_totals actual ON actual.location_id=l.id
    LEFT JOIN preferred pref ON true
    LEFT JOIN LATERAL (SELECT e.piece_limit FROM brickvault.location_capacity_events e
        WHERE e.location_id=l.id ORDER BY e.revision DESC LIMIT 1) cap ON true
    WHERE target IS NULL OR l.id=target
), assessed AS (
    -- One uniform grid is a sufficient arrangement, not an impossibility
    -- proof for mixed orientations. Preserve a hard single-piece rejection.
    SELECT v.*,v.capacity IS NOT NULL AND NOT v.incomplete AND NOT v.unknown_identity AND NOT v.mixed_shapes
                AND v.like_units+incoming<=v.grid_limit[3] AS measured,
        CASE WHEN v.capacity IS NOT NULL THEN v.current_volume*100/v.capacity END AS current_pct,
        CASE WHEN NOT v.incomplete THEN v.projected*100/v.capacity END AS fill,
        array_remove(ARRAY[
            CASE WHEN v.archived THEN 'This bin is archived.' END,
            CASE WHEN v.container THEN 'Choose a storage bin inside this location.' END,
            CASE WHEN v.locked THEN 'The bin lock excludes this part or color.' END,
            -- Existing piece-capacity guards check the net change before posting.
            -- A transformation that reduces an already overfull bin remains valid.
            CASE WHEN v.units+incoming>v.lim AND
                (CASE WHEN source_position IS NULL THEN incoming>0 ELSE v.units+incoming>v.live_units END)
                THEN 'The piece limit would be exceeded.' END,
            CASE WHEN v.unknown_identity AND (v.wrong_type OR v.wrong_condition OR v.part_conflict OR
                    v.color_conflict OR v.condition_conflict OR v.sku_limit IS NOT NULL AND v.kinds>=v.sku_limit AND v.matched=0)
                THEN 'An older item identity cannot be confirmed for this restriction. Inspect the stock or choose another bin.' END,
            CASE WHEN v.wrong_type AND NOT v.unknown_identity THEN 'The storage type excludes this item.' END,
            CASE WHEN v.wrong_condition AND NOT v.unknown_identity THEN 'The bin excludes this condition.' END,
            CASE WHEN v.part_conflict AND NOT v.unknown_identity THEN 'This bin keeps different parts separate.' END,
            CASE WHEN v.color_conflict AND NOT v.unknown_identity THEN 'This bin keeps colors of the same part separate.' END,
            CASE WHEN v.condition_conflict AND NOT v.unknown_identity THEN 'This bin keeps different conditions separate.' END,
            CASE WHEN v.kinds+CASE WHEN v.matched=0 AND incoming>0 THEN 1 ELSE 0 END>v.sku_limit
                THEN 'The distinct item limit would be exceeded.' END,
            CASE WHEN v.overlap THEN 'This bin requires separate space. The two item envelopes cannot fit side by side.'
                WHEN v.grid_limit[1]=0 THEN 'The item cannot fit in any permitted orientation.'
                WHEN v.separate_space AND v.like_units+incoming>v.grid_limit[2] THEN 'The combined quantity exceeds the available dimensions.'
            END,
            CASE WHEN v.projected*100>v.capacity*v.fill_limit THEN
                'Known contents require '||round(v.projected/1000,2)||' ml. The '||v.fill_limit||
                '% fill limit allows '||round(v.capacity*v.fill_limit/100000,2)||' ml.' END
        ],NULL) AS failures
    FROM inputs v
), ranked AS (
    SELECT v.*,coalesce(v.fill<5 AND v.capacity>300000 AND v.grid_limit[1]>50,false) AS too_large,
        CASE WHEN v.next_slot IS NOT NULL AND cardinality(v.failures)=0 THEN
        row_number() OVER (ORDER BY (cardinality(v.failures)=0) DESC,v.next_slot NULLS LAST,v.code,v.id) END AS sequence
    FROM assessed v
), scored AS (
    SELECT v.*,
        CASE WHEN v.matched>0 AND v.consolidate THEN 500
            WHEN v.same_part AND v.consolidate THEN 20 ELSE 0 END +
        CASE WHEN v.lim IS NULL THEN 0 WHEN v.units*2<=v.lim THEN 10 WHEN v.units*4<=v.lim*3 THEN 7
            WHEN v.units*10<=v.lim*9 THEN 4 ELSE 1 END +
        CASE WHEN v.fill IS NULL THEN 0 WHEN v.fill BETWEEN 30 AND 70 THEN 20
            WHEN v.fill BETWEEN 20 AND 85 THEN 12 WHEN v.fill BETWEEN 10 AND 105 THEN 5
            WHEN v.too_large THEN -1000 WHEN v.fill>105 THEN -20 ELSE -10 END +
        CASE WHEN v.kinds<=1 THEN 5 ELSE 0 END +
        CASE WHEN v.sort_order<=10 THEN 10 WHEN v.sort_order<=50 THEN 5 ELSE 2 END +
        CASE WHEN v.sequence IS NOT NULL THEN greatest(25,80-(v.sequence-1)*10)
            WHEN v.nearby THEN 15 ELSE 0 END AS points
    FROM ranked v
)
SELECT v.id,v.revision,v.code,v.name,v.matched,v.units,v.lim,
    CASE WHEN source_position IS NOT NULL AND v.lim IS NOT NULL THEN greatest(v.lim-v.units,0) ELSE v.lim-v.units END,
    cardinality(v.failures)=0,v.measured AND cardinality(v.failures)=0,
    -- Apply exact limits above. Avoid serializing unrepresentable decimal
    -- percentages for extreme measurements on a rejected destination.
    CASE WHEN v.fill<1e26 THEN round(v.fill,2) END,greatest(0,v.points)::integer,
    v.failures||array_remove(ARRAY[
        CASE WHEN v.mixed_shapes AND NOT coalesce(v.overlap,false) THEN 'Verify how the different shapes fit together.'
            WHEN v.like_units+incoming>v.grid_limit[3] AND v.like_units+incoming<=v.grid_limit[1] THEN
                'Fit depends on the 0.5 mm tolerance. Check the actual clearance.'
            WHEN v.grid_limit[1]>0 AND v.like_units+incoming>v.grid_limit[2] AND NOT coalesce(v.separate_space,false) THEN
                'Check by hand that these pieces nest inside the bin.'
            WHEN v.grid_limit[1]>0 AND v.like_units+incoming>v.grid_limit[1] AND v.like_units+incoming<=v.grid_limit[2] THEN
                'One orientation holds up to '||v.grid_limit[1]||'. Verify mixed orientations by hand.'
            WHEN NOT v.measured THEN 'Fit unverified. Check the item, bin and existing contents.'
            ELSE 'Measured dimensions and estimated packing.' END,
        CASE WHEN v.cabinet IS NOT NULL THEN 'Cabinet '||v.cabinet||
            coalesce(' · drawer '||v.drawer||' · slot '||v.slot,'') END,
        CASE WHEN v.matched>0 AND v.consolidate THEN
                CASE WHEN source_position IS NULL THEN 'Already stores this item.'
                    ELSE 'The bin contains or is assigned this item in the draft.' END
            WHEN v.same_part AND v.consolidate THEN
                CASE WHEN source_position IS NULL THEN 'Already stores this part in another color.'
                    ELSE 'The bin contains or is assigned this part in another color.' END END,
        CASE WHEN v.too_large THEN 'Oversized for this quantity. Use only if smaller bins are unsuitable.' END,
        CASE WHEN v.sequence=1 THEN 'Next slot in the active cabinet.'
            WHEN v.nearby THEN 'Near the same part in its cabinet.' END,
        CASE WHEN v.fill BETWEEN 30 AND 70 THEN 'Good projected use of space.' END,
        CASE WHEN v.sort_order<=10 THEN 'Near the front.' END
    ],NULL),v.page_size,CASE WHEN v.current_pct<1e26 THEN round(v.current_pct,2) END,
    v.too_large,v.same_part,coalesce(v.nearby,false),v.sort_order
FROM scored v
$$;

CREATE FUNCTION brickvault.guard_finished_custody() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    item brickvault.current_project_outputs%ROWTYPE;
    demand brickvault.current_customer_demands%ROWTYPE;
    lock_revision integer;
    restoring boolean := NEW.kind='finished-restore';
BEGIN
    IF current_setting('transaction_isolation') NOT IN ('read committed','read uncommitted') THEN
        RAISE check_violation USING CONSTRAINT='finished_custody_stale';
    END IF;
    PERFORM pg_advisory_xact_lock(471139,65);
    PERFORM pg_advisory_xact_lock(471139,66);
    PERFORM 1 FROM brickvault.project_outputs WHERE command_id=NEW.finished_position_id FOR UPDATE;
    SELECT * INTO STRICT item FROM brickvault.current_project_outputs WHERE command_id=NEW.finished_position_id;
    SELECT * INTO demand FROM brickvault.current_customer_demands
        WHERE order_id=NEW.order_id AND inventory_id=NEW.inventory_id;
    IF NOT FOUND OR demand.id<>NEW.finished_demand_id OR NOT demand.finished_reserved
       OR NOT EXISTS (SELECT FROM brickvault.finished_order_sources WHERE binding_id=demand.finished_binding_id
            AND position_id=item.command_id AND usable)
       OR NEW.order_revision<>(SELECT max(revision) FROM brickvault.sim_order_revisions WHERE order_id=NEW.order_id)
       OR NEW.revision<>1+coalesce((SELECT max(revision) FROM brickvault.fulfillment_events WHERE order_id=NEW.order_id),0)
       OR NEW.finished_contents IS DISTINCT FROM item.set_contents
       OR NEW.observed_condition IS DISTINCT FROM (CASE item.catalog->>'condition' WHEN 'used' THEN 'U' WHEN 'new' THEN 'N' END)
    THEN RAISE check_violation USING CONSTRAINT='finished_custody_stale'; END IF;
    IF restoring THEN
        IF NOT EXISTS (SELECT FROM brickvault.finished_totes WHERE pick_id=NEW.finished_pick_id
            AND order_id=NEW.order_id AND inventory_id=NEW.inventory_id AND position_id=item.command_id AND tote_code=NEW.tote_code)
        THEN RAISE check_violation USING CONSTRAINT='finished_custody_stale'; END IF;
    ELSIF demand.state<>'active' OR demand.revision<>NEW.order_revision
        OR EXISTS (SELECT FROM brickvault.finished_totes WHERE position_id=item.command_id)
        OR brickvault.pick_tote_conflict(NEW.order_id,NEW.tote_code,false)
    THEN RAISE check_violation USING CONSTRAINT='finished_tote_occupied'; END IF;

    SELECT revision INTO lock_revision FROM brickvault.catalog WHERE id=item.catalog_id FOR SHARE;
    IF NOT FOUND OR NOT EXISTS (SELECT FROM brickvault.finished_return_identities
        WHERE position_id=item.command_id AND current_revision=lock_revision)
    THEN RAISE check_violation USING CONSTRAINT='finished_custody_catalog'; END IF;
    PERFORM 1 FROM brickvault.locations WHERE id=item.location_id AND code=NEW.bin_code FOR SHARE;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='finished_custody_stale'; END IF;
    PERFORM brickvault.confirm_location_label(item.location_id,NEW.bin_code,true,'finished_custody_stale');
    PERFORM brickvault.lock_location_capacity_fences(ARRAY[item.location_id]);
    IF restoring THEN
        PERFORM 1 FROM brickvault.bin_lock_policy_fence WHERE singleton FOR SHARE;
        IF NOT FOUND OR NOT brickvault.bin_allows_part(item.location_id,item.catalog_id,lock_revision) THEN
            RAISE check_violation USING CONSTRAINT='bin_lock_conflict';
        END IF;
        PERFORM brickvault.check_location_capacity(item.location_id,1,0);
        PERFORM brickvault.check_opening_project_transfer_storage(item.location_id,item.catalog_id,item.catalog_revision,1,lock_revision);
    END IF;
    NEW.item_name:=item.catalog->>'name';
    NEW.recorded_at:=clock_timestamp();
    RETURN NEW;
END $$;
CREATE TRIGGER guard_finished_custody BEFORE INSERT ON brickvault.fulfillment_events
    FOR EACH ROW WHEN (NEW.kind IN ('finished-pick','finished-restore')) EXECUTE FUNCTION brickvault.guard_finished_custody();

CREATE FUNCTION brickvault.require_finished_custody_receipt() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT EXISTS (SELECT FROM brickvault.commands c JOIN brickvault.audit a USING(command_id)
        WHERE c.command_id=NEW.command_id AND c.entity_id=NEW.id AND c.kind='fulfillment-custody' AND c.revision=NEW.revision)
    THEN RAISE check_violation USING CONSTRAINT='finished_custody_receipt'; END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER require_finished_custody_receipt AFTER INSERT ON brickvault.fulfillment_events
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.kind IN ('finished-pick','finished-restore'))
    EXECUTE FUNCTION brickvault.require_finished_custody_receipt();
REVOKE ALL ON FUNCTION brickvault.protect_finished_tote(),brickvault.guard_finished_custody(),
    brickvault.require_finished_custody_receipt() FROM PUBLIC;
