-- Older observations retain unknown prices. Keep the provider's exact decimal string.
ALTER TABLE brickvault.sim_inventory_lots ADD COLUMN unit_price varchar(64)
    CHECK (unit_price ~ '\A(0|[1-9][0-9]*)(\.[0-9]+)?\Z');

CREATE OR REPLACE FUNCTION brickvault.record_sim_inventory_scope(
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
           OR (lot ? 'unitPrice' AND pg_catalog.jsonb_typeof(lot->'unitPrice') NOT IN ('string','null'))
    ) THEN
        RAISE check_violation USING CONSTRAINT='sim_inventory_scope_lot';
    END IF;
    INSERT INTO brickvault.sim_inventory_lots(sweep_id,scope,inventory_id,item_number,item_type,condition,
        completeness,color_id,quantity,description,stock_room_id,unit_price)
    SELECT p_sweep,p_scope,"inventoryId"::bigint,"itemNumber","itemType",condition,
        completeness,"colorId",quantity,description,"stockRoomId","unitPrice"
    FROM pg_catalog.jsonb_to_recordset(p_lots) AS lots("inventoryId" text,"itemNumber" text,"itemType" text,
        condition text,completeness text,"colorId" integer,quantity integer,description text,"stockRoomId" text,"unitPrice" text);
END;
$$;
REVOKE ALL ON FUNCTION brickvault.record_sim_inventory_scope(uuid,text,text,text,jsonb) FROM PUBLIC;
