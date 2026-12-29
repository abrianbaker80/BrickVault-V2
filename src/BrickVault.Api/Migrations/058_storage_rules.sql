ALTER TABLE brickvault.commands DROP CONSTRAINT commands_kind_check;
ALTER TABLE brickvault.commands ADD CONSTRAINT commands_kind_check CHECK (kind IN
    ('catalog','location','purchase','delivery','putaway','offer','transfer','count','hold','hold-release',
     'stock-loss','recount','offer-withdrawal','quarantine','quarantine-release','shortage-closure','stock-loss-recovery',
     'part-out','part-out-output','location-label','location-archive','location-capacity','set-inspection',
     'pooled-offer-unapplied','invoice-component','sim-lot-bind','sim-lot-retire','sim-order-lot-resolve',
     'fulfillment-custody','fulfillment-address','fulfillment-document','fulfillment-postage','fulfillment-dispatch',
     'fulfillment-closure','fulfillment-refund','financial-settlement','financial-invoice-allocation','financial-invoice-allocation-closed',
     'intake-unit-weight','catalog-visual-color','catalog-visual-image','bin-lock-policy','bin-lock','figure-repair','figure-input','fulfillment-opening-pick','fulfillment-opening-pack','fulfillment-opening-handoff',
     'opening-count','opening-count-close','fulfillment-opening-reservation',
     'storage-policy','storage-item','storage-bin'));

-- Capture only the physical identity of superseded catalog revisions. Stock
-- continues to refer to its recorded revision. A rename does not create a new
-- SKU, and a changed identity never relabels old physical pieces.
CREATE TABLE brickvault.storage_catalog_history (
    id uuid NOT NULL REFERENCES brickvault.catalog(id),
    revision integer NOT NULL CHECK (revision > 0),
    source text NOT NULL,
    item_type text NOT NULL,
    item_number text NOT NULL,
    variant text,
    color_state text NOT NULL,
    color_id integer,
    condition text NOT NULL,
    PRIMARY KEY(id,revision)
);
CREATE FUNCTION brickvault.remember_storage_identity() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    INSERT INTO brickvault.storage_catalog_history
        (id,revision,source,item_type,item_number,variant,color_state,color_id,condition)
    VALUES (OLD.id,OLD.revision,OLD.source,OLD.item_type,OLD.item_number,OLD.variant,OLD.color_state,OLD.color_id,OLD.condition);
    RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION brickvault.remember_storage_identity() FROM PUBLIC;
CREATE TRIGGER remember_storage_identity AFTER UPDATE OF revision ON brickvault.catalog
    FOR EACH ROW WHEN (OLD.revision<>NEW.revision) EXECUTE FUNCTION brickvault.remember_storage_identity();
CREATE VIEW brickvault.storage_identities AS
    SELECT id,revision,source,item_type,item_number,variant,color_state,color_id,condition FROM brickvault.catalog
    UNION ALL
    SELECT id,revision,source,item_type,item_number,variant,color_state,color_id,condition FROM brickvault.storage_catalog_history;
REVOKE ALL ON brickvault.storage_identities FROM PUBLIC;

-- Dimension evidence is revision-bound. A replacement measurement or a cleared
-- rule is another version. Nothing here moves or relabels existing stock.
CREATE TABLE brickvault.storage_policies (
    id uuid PRIMARY KEY,
    command_id uuid NOT NULL UNIQUE REFERENCES brickvault.audit(command_id) DEFERRABLE INITIALLY DEFERRED,
    version integer NOT NULL UNIQUE CHECK (version > 0),
    result_count integer NOT NULL CHECK (result_count BETWEEN 1 AND 10),
    consolidate boolean NOT NULL,
    mix_parts boolean NOT NULL,
    mix_colors boolean NOT NULL,
    mix_conditions boolean NOT NULL,
    max_fill_percent integer NOT NULL CHECK (max_fill_percent BETWEEN 1 AND 100),
    packing_mode text NOT NULL CHECK (packing_mode IN ('loose','stacked'))
);

CREATE TABLE brickvault.storage_bins (
    id uuid PRIMARY KEY,
    command_id uuid NOT NULL UNIQUE REFERENCES brickvault.audit(command_id) DEFERRABLE INITIALLY DEFERRED,
    version integer NOT NULL CHECK (version > 0),
    location_id uuid NOT NULL REFERENCES brickvault.locations(id),
    location_revision integer NOT NULL CHECK (location_revision > 0),
    cabinet text CHECK (cabinet=btrim(cabinet) AND length(cabinet) BETWEEN 1 AND 48 AND cabinet !~ '[[:cntrl:]]'),
    drawer integer CHECK (drawer BETWEEN 1 AND 999999),
    slot integer CHECK (slot BETWEEN 1 AND 999999),
    sort_order integer NOT NULL CHECK (sort_order BETWEEN 0 AND 999999),
    storage_type text NOT NULL CHECK (storage_type IN ('any','part','set','minifigure','container')),
    condition text NOT NULL CHECK (condition IN ('any','new','used')),
    mix_parts boolean, mix_colors boolean, mix_conditions boolean,
    separate_space boolean NOT NULL,
    sku_limit integer CHECK (sku_limit BETWEEN 1 AND 1000000),
    length_mm numeric CHECK (length_mm BETWEEN 0.01 AND 100000 AND length_mm=round(length_mm,2)),
    width_mm numeric CHECK (width_mm BETWEEN 0.01 AND 100000 AND width_mm=round(width_mm,2)),
    height_mm numeric CHECK (height_mm BETWEEN 0.01 AND 100000 AND height_mm=round(height_mm,2)),
    CHECK (num_nonnulls(length_mm,width_mm,height_mm) IN (0,3)),
    CHECK ((drawer IS NULL AND slot IS NULL) OR (drawer IS NOT NULL AND slot IS NOT NULL AND cabinet IS NOT NULL)),
    UNIQUE (location_id,version)
);

CREATE TABLE brickvault.storage_items (
    id uuid PRIMARY KEY,
    command_id uuid NOT NULL UNIQUE REFERENCES brickvault.audit(command_id) DEFERRABLE INITIALLY DEFERRED,
    version integer NOT NULL CHECK (version > 0),
    catalog_id uuid NOT NULL REFERENCES brickvault.catalog(id),
    catalog_revision integer NOT NULL CHECK (catalog_revision > 0),
    length_mm numeric CHECK (length_mm BETWEEN 0.01 AND 100000 AND length_mm=round(length_mm,2)),
    width_mm numeric CHECK (width_mm BETWEEN 0.01 AND 100000 AND width_mm=round(width_mm,2)),
    height_mm numeric CHECK (height_mm BETWEEN 0.01 AND 100000 AND height_mm=round(height_mm,2)),
    loose_percent integer NOT NULL CHECK (loose_percent BETWEEN 1 AND 100),
    stacked_percent integer NOT NULL CHECK (stacked_percent BETWEEN 1 AND 100),
    keep_upright boolean NOT NULL,
    CHECK (num_nonnulls(length_mm,width_mm,height_mm) IN (0,3)),
    UNIQUE (catalog_id,version)
);
CREATE INDEX storage_item_measurements ON brickvault.storage_items(catalog_id,catalog_revision,version DESC);

-- Share the existing policy fence with D20. The location fence independently
-- serializes an edit with arrivals in that bin. A changed policy or item
-- measurement must also invalidate an older repeatable-read writer.
CREATE FUNCTION brickvault.review_storage_rule() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    previous integer;
BEGIN
    IF TG_TABLE_NAME='storage_bins' THEN
        PERFORM 1 FROM brickvault.locations WHERE id=NEW.location_id AND revision=NEW.location_revision FOR SHARE;
        IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='storage_rule_stale'; END IF;
        PERFORM brickvault.lock_location_capacity_fences(ARRAY[NEW.location_id]);
        IF EXISTS (SELECT FROM brickvault.location_registry_events WHERE location_id=NEW.location_id AND kind='archived') THEN
            RAISE check_violation USING CONSTRAINT='storage_rule_stale';
        END IF;
        SELECT max(version) INTO previous FROM brickvault.storage_bins WHERE location_id=NEW.location_id;
    ELSE
        IF TG_TABLE_NAME='storage_items' THEN
            PERFORM 1 FROM brickvault.catalog WHERE id=NEW.catalog_id AND revision=NEW.catalog_revision FOR SHARE;
            IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='storage_rule_stale'; END IF;
        END IF;
        UPDATE brickvault.bin_lock_policy_fence SET singleton=true WHERE singleton;
        IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='storage_rule_stale'; END IF;
        IF TG_TABLE_NAME='storage_items' THEN
            SELECT max(version) INTO previous FROM brickvault.storage_items WHERE catalog_id=NEW.catalog_id;
        ELSE
            SELECT max(version) INTO previous FROM brickvault.storage_policies;
        END IF;
    END IF;
    IF NEW.version-1<>coalesce(previous,0) THEN
        RAISE check_violation USING CONSTRAINT='storage_rule_stale';
    END IF;
    IF NOT EXISTS (SELECT FROM brickvault.commands WHERE command_id=NEW.command_id
        AND entity_id=NEW.id AND revision=NEW.version AND kind=TG_ARGV[0]) THEN
        RAISE check_violation USING CONSTRAINT='storage_receipt_required';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION brickvault.review_storage_rule() FROM PUBLIC;
CREATE TRIGGER review_storage_rule BEFORE INSERT ON brickvault.storage_policies
    FOR EACH ROW EXECUTE FUNCTION brickvault.review_storage_rule('storage-policy');
CREATE TRIGGER review_storage_rule BEFORE INSERT ON brickvault.storage_items
    FOR EACH ROW EXECUTE FUNCTION brickvault.review_storage_rule('storage-item');
CREATE TRIGGER review_storage_rule BEFORE INSERT ON brickvault.storage_bins
    FOR EACH ROW EXECUTE FUNCTION brickvault.review_storage_rule('storage-bin');

CREATE FUNCTION brickvault.require_storage_event() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    IF NEW.kind='storage-policy' THEN
        PERFORM 1 FROM brickvault.storage_policies WHERE command_id=NEW.command_id;
    ELSIF NEW.kind='storage-item' THEN
        PERFORM 1 FROM brickvault.storage_items WHERE command_id=NEW.command_id;
    ELSE
        PERFORM 1 FROM brickvault.storage_bins WHERE command_id=NEW.command_id;
    END IF;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='storage_receipt_required'; END IF;
    RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION brickvault.require_storage_event() FROM PUBLIC;
CREATE CONSTRAINT TRIGGER require_storage_event AFTER INSERT ON brickvault.commands
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.kind IN ('storage-policy','storage-item','storage-bin'))
    EXECUTE FUNCTION brickvault.require_storage_event();

-- The uniform grid is a lower bound on the best possible packing. The
-- first two entries use the legacy 0.5 mm tolerance. Entry three is the
-- nominal capacity. Only the nominal grid can support a verified fit. The
-- componentwise minima over all viable orientations give an enclosing upper
-- bound on the count, since each occupied box contains that smaller cuboid.
CREATE FUNCTION brickvault.storage_grid(x numeric,y numeric,z numeric,a numeric,b numeric,c numeric,upright boolean)
RETURNS numeric[] LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE SET search_path=pg_catalog AS $$
    SELECT ARRAY[coalesce(max(floor((x+0.5)/u)*floor((y+0.5)/v)*floor((z+0.5)/w)),0),
        coalesce(floor((x+0.5)/min(u))*floor((y+0.5)/min(v))*floor((z+0.5)/min(w)),0),
        coalesce(max(floor(x/u)*floor(y/v)*floor(z/w)),0)]
    FROM (VALUES (a,b,c),(a,c,b),(b,a,c),(b,c,a),(c,a,b),(c,b,a)) AS orient(u,v,w)
    WHERE (NOT upright OR w=c) AND u<=x+0.5 AND v<=y+0.5 AND w<=z+0.5
$$;
REVOKE ALL ON FUNCTION brickvault.storage_grid(numeric,numeric,numeric,numeric,numeric,numeric,boolean) FROM PUBLIC;

-- For previews, add requested units. For deferred checks the committed shape
-- of the transaction already includes all outputs and removed inputs, so pass
-- zero. Aggregate all sources once, including holds still physically in a bin.
CREATE FUNCTION brickvault.storage_candidates(wanted uuid, recorded integer, incoming integer, target uuid)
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
    FROM brickvault.physical_stock_positions s CROSS JOIN item i
    LEFT JOIN brickvault.storage_identities c ON c.id=s.catalog_id AND c.revision=s.catalog_revision
    LEFT JOIN measures m ON m.catalog_id=s.catalog_id AND m.catalog_revision=s.catalog_revision
    WHERE s.quantity>0 AND (target IS NULL OR s.location_id=target)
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
        b.storage_type NOT IN ('any','container') AND (NOT i.known_identity OR b.storage_type<>i.item_type) AS wrong_type,
        b.condition<>'any' AND (NOT i.known_identity OR b.condition<>i.condition) AS wrong_condition,
        t.other_part AND NOT coalesce(b.mix_parts,p.mix_parts) AS part_conflict,
        t.other_color AND NOT coalesce(b.mix_colors,p.mix_colors) AS color_conflict,
        t.other_condition AND NOT coalesce(b.mix_conditions,p.mix_conditions) AS condition_conflict
    FROM places l CROSS JOIN item i CROSS JOIN policy p
    LEFT JOIN totals t ON t.location_id=l.id LEFT JOIN profile b ON b.location_id=l.id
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
            CASE WHEN incoming>0 AND v.units+incoming>v.lim THEN 'The piece limit would be exceeded.' END,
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
SELECT v.id,v.revision,v.code,v.name,v.matched,v.units,v.lim,v.lim-v.units,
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
        CASE WHEN v.matched>0 AND v.consolidate THEN 'Already stores this item.'
            WHEN v.same_part AND v.consolidate THEN 'Already stores this part in another color.' END,
        CASE WHEN v.too_large THEN 'Oversized for this quantity. Use only if smaller bins are unsuitable.' END,
        CASE WHEN v.sequence=1 THEN 'Next slot in the active cabinet.'
            WHEN v.nearby THEN 'Near the same part in its cabinet.' END,
        CASE WHEN v.fill BETWEEN 30 AND 70 THEN 'Good projected use of space.' END,
        CASE WHEN v.sort_order<=10 THEN 'Near the front.' END
    ],NULL),v.page_size,CASE WHEN v.current_pct<1e26 THEN round(v.current_pct,2) END,
    v.too_large,v.same_part,coalesce(v.nearby,false),v.sort_order
FROM scored v
$$;
REVOKE ALL ON FUNCTION brickvault.storage_candidates(uuid,integer,integer,uuid) FROM PUBLIC;

-- The existing capacity and lock triggers serialize the affected destinations.
-- Check the net post-write contents so transformations do not count both the
-- consumed source and its outputs. A failed check aborts the entire receipt.
CREATE FUNCTION brickvault.enforce_storage_rules() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    bin uuid;
    item uuid;
    recorded integer;
    destination uuid;
    admission record;
BEGIN
    PERFORM 1 FROM brickvault.bin_lock_policy_fence WHERE singleton FOR SHARE;
    IF NOT FOUND THEN RAISE check_violation USING CONSTRAINT='storage_rule_stale'; END IF;
    IF NOT EXISTS (SELECT FROM brickvault.storage_bins) AND NOT EXISTS (SELECT FROM brickvault.storage_policies) THEN
        RETURN NULL;
    END IF;
    IF TG_TABLE_NAME='opening_stock_admissions' THEN
        FOR admission IN SELECT DISTINCT p.location_id,p.catalog_id,p.catalog_revision
            FROM jsonb_to_recordset(NEW.positions) AS p(location_id uuid,catalog_id uuid,catalog_revision integer)
        LOOP
            IF NOT EXISTS (SELECT FROM brickvault.storage_candidates(admission.catalog_id,admission.catalog_revision,
                    0,admission.location_id) c WHERE c.allowed) THEN
                RAISE check_violation USING CONSTRAINT='storage_fit_conflict';
            END IF;
        END LOOP;
        RETURN NULL;
    ELSIF TG_TABLE_NAME='opening_pick_events' THEN
        SELECT location_id,catalog_id,catalog_revision INTO STRICT bin,item,recorded
        FROM brickvault.opening_stock_scopes WHERE run_id=NEW.run_id AND position_id=NEW.position_id;
    ELSIF TG_TABLE_NAME='placements' THEN
        bin:=NEW.location_id;
        item:=NEW.catalog_id;
        recorded:=NEW.catalog_revision;
    ELSE
        IF TG_TABLE_NAME='placement_transfers' THEN
            destination:=NEW.id;
        ELSE
            destination:=coalesce(NEW.returned_position_id,NEW.position_id);
        END IF;
        SELECT location_id,catalog_id,catalog_revision INTO STRICT bin,item,recorded
            FROM brickvault.placement_positions WHERE id=destination;
    END IF;
    IF NOT EXISTS (SELECT FROM brickvault.storage_candidates(item,recorded,0,bin) c WHERE c.allowed) THEN
        RAISE check_violation USING CONSTRAINT='storage_fit_conflict';
    END IF;
    RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION brickvault.enforce_storage_rules() FROM PUBLIC;
CREATE CONSTRAINT TRIGGER enforce_storage_rules AFTER INSERT ON brickvault.placements
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION brickvault.enforce_storage_rules();
CREATE CONSTRAINT TRIGGER enforce_storage_rules AFTER INSERT ON brickvault.placement_transfers
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION brickvault.enforce_storage_rules();
CREATE CONSTRAINT TRIGGER enforce_storage_rules AFTER INSERT ON brickvault.fulfillment_movements
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
    WHEN (NEW.to_state IN ('bin','quarantine') AND NEW.from_state<>'quarantine')
    EXECUTE FUNCTION brickvault.enforce_storage_rules();
CREATE CONSTRAINT TRIGGER enforce_storage_rules AFTER INSERT ON brickvault.opening_stock_admissions
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION brickvault.enforce_storage_rules();
CREATE CONSTRAINT TRIGGER enforce_storage_rules AFTER INSERT ON brickvault.opening_pick_events
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.action='inspect-return')
    EXECUTE FUNCTION brickvault.enforce_storage_rules();
