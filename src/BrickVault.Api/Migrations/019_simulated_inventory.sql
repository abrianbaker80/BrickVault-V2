-- One fixed simulated store. The local sequence orders attempts independent of wall-clock changes.
CREATE TABLE brickvault.sim_inventory_sweeps (
    id uuid PRIMARY KEY,
    sequence_no bigint NOT NULL UNIQUE CHECK (sequence_no > 0),
    started_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE brickvault.sim_inventory_scopes (
    sweep_id uuid NOT NULL REFERENCES brickvault.sim_inventory_sweeps(id),
    scope text NOT NULL CHECK (scope IN ('Y','S')),
    status text NOT NULL CHECK (status IN ('read','failed','unread','interrupted')),
    reason text,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (sweep_id,scope),
    UNIQUE (sweep_id,scope,status),
    CHECK (CASE status
        WHEN 'failed' THEN reason IS NOT NULL AND reason IN ('http-error','invalid-response','unavailable')
        WHEN 'interrupted' THEN reason IS NOT DISTINCT FROM 'interrupted'
        ELSE reason IS NULL END)
);

CREATE TABLE brickvault.sim_inventory_lots (
    sweep_id uuid NOT NULL,
    scope text NOT NULL,
    read_status text GENERATED ALWAYS AS ('read'::text) STORED,
    inventory_id bigint NOT NULL CHECK (inventory_id > 0),
    item_number varchar(128) NOT NULL CHECK (length(item_number)>0),
    item_type varchar(32) NOT NULL CHECK (length(item_type)>0),
    condition text NOT NULL CHECK (condition IN ('N','U')),
    completeness varchar(32) CHECK (length(completeness)>0),
    color_id integer NOT NULL CHECK (color_id>=0),
    quantity integer NOT NULL CHECK (quantity>=0),
    description varchar(4096) NOT NULL,
    stock_room_id text,
    PRIMARY KEY (sweep_id,inventory_id),
    FOREIGN KEY (sweep_id,scope,read_status) REFERENCES brickvault.sim_inventory_scopes(sweep_id,scope,status),
    CHECK ((scope='Y' AND stock_room_id IS NULL) OR (scope='S' AND stock_room_id IS NOT DISTINCT FROM 'A'))
);

-- Inserting the receipt claims the scope once, including an empty read. Every lot in that
-- scope is inserted by the same call. The collector has no separate scope or lot insert grant.
CREATE FUNCTION brickvault.record_sim_inventory_scope(
    p_sweep uuid, p_scope text, p_status text, p_reason text, p_lots jsonb
) RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    IF pg_catalog.jsonb_typeof(p_lots) IS DISTINCT FROM 'array' THEN
        RAISE check_violation USING CONSTRAINT='sim_inventory_lots_array';
    END IF;
    IF pg_catalog.jsonb_array_length(p_lots)>10000 OR (p_status IS DISTINCT FROM 'read' AND p_lots<>'[]'::jsonb) THEN
        RAISE check_violation USING CONSTRAINT='sim_inventory_scope_coverage';
    END IF;
    INSERT INTO brickvault.sim_inventory_scopes(sweep_id,scope,status,reason)
        VALUES (p_sweep,p_scope,p_status,p_reason);
    IF EXISTS (
        SELECT FROM pg_catalog.jsonb_array_elements(p_lots) AS incoming(lot)
        WHERE (lot->'scope') IS DISTINCT FROM pg_catalog.to_jsonb(p_scope)
           OR (lot->'isStockRoom') IS DISTINCT FROM pg_catalog.to_jsonb(p_scope='S')
           OR pg_catalog.jsonb_typeof(lot->'inventoryId') IS DISTINCT FROM 'string'
           OR (lot->>'inventoryId') !~ '^[1-9][0-9]*$'
           OR pg_catalog.jsonb_typeof(lot->'itemNumber') IS DISTINCT FROM 'string'
           OR pg_catalog.jsonb_typeof(lot->'itemType') IS DISTINCT FROM 'string'
           OR pg_catalog.jsonb_typeof(lot->'condition') IS DISTINCT FROM 'string'
           OR (pg_catalog.jsonb_typeof(lot->'completeness') IN ('string','null')) IS NOT TRUE
           OR pg_catalog.jsonb_typeof(lot->'colorId') IS DISTINCT FROM 'number'
           OR pg_catalog.jsonb_typeof(lot->'quantity') IS DISTINCT FROM 'number'
           OR pg_catalog.jsonb_typeof(lot->'description') IS DISTINCT FROM 'string'
           OR (pg_catalog.jsonb_typeof(lot->'stockRoomId') IN ('string','null')) IS NOT TRUE
    ) THEN
        RAISE check_violation USING CONSTRAINT='sim_inventory_scope_lot';
    END IF;
    INSERT INTO brickvault.sim_inventory_lots(sweep_id,scope,inventory_id,item_number,item_type,condition,
        completeness,color_id,quantity,description,stock_room_id)
    SELECT p_sweep,p_scope,"inventoryId"::bigint,"itemNumber","itemType",condition,
        completeness,"colorId",quantity,description,"stockRoomId"
    FROM pg_catalog.jsonb_to_recordset(p_lots) AS lots("inventoryId" text,"itemNumber" text,"itemType" text,
        condition text,completeness text,"colorId" integer,quantity integer,description text,"stockRoomId" text);
END;
$$;
REVOKE ALL ON FUNCTION brickvault.record_sim_inventory_scope(uuid,text,text,text,jsonb) FROM PUBLIC;
