-- Rank real positions plus assigned draft outputs against the same rules as live stock.
-- The exact receipt position is the only row whose consumed units are removed.
CREATE FUNCTION brickvault.storage_candidates_for_draft(wanted uuid, recorded integer, incoming integer, target uuid,
    source_position uuid, consumed integer, assigned jsonb)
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
    WHERE parent.id=wanted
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
        NOT brickvault.bin_allows_part(l.id,wanted,recorded) AS locked,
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

REVOKE ALL ON FUNCTION brickvault.storage_candidates_for_draft(uuid,integer,integer,uuid,uuid,integer,jsonb)
    FROM PUBLIC,bv_api,bv_worker;
GRANT EXECUTE ON FUNCTION brickvault.storage_candidates_for_draft(uuid,integer,integer,uuid,uuid,integer,jsonb)
    TO bv_api;

-- Existing previews and deferred posting checks continue to use unmodified live stock.
CREATE OR REPLACE FUNCTION brickvault.storage_candidates(wanted uuid, recorded integer, incoming integer, target uuid)
RETURNS TABLE(bin_id uuid, bin_revision integer, code text, name text, matching bigint, occupied bigint,
    piece_limit bigint, remaining bigint, allowed boolean, verified boolean, projected_fill numeric,
    score integer, reasons text[], result_count integer, current_fill numeric, oversized boolean,
    same_part boolean, cabinet_match boolean, sort_rank integer)
LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
    SELECT * FROM brickvault.storage_candidates_for_draft(wanted,recorded,incoming,target,NULL,0,'[]'::jsonb)
$$;
