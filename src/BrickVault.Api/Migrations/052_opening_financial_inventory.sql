-- Start from the exact roster admitted under lock, including its declared
-- amounts. Compare with current custody after handoffs, even at zero on hand.
-- Materialize once so joining custody cannot expand the entire JSON document
-- again for every position. The bin label follows the current location.
CREATE VIEW brickvault.financial_opening_inventory AS
WITH roster AS MATERIALIZED (
    SELECT a.run_id,x.* FROM brickvault.opening_stock_admissions a
    CROSS JOIN LATERAL jsonb_to_recordset(a.positions)
        AS x(position_id uuid,location_id uuid,listing text,item_number text,color_id integer,
             condition_code text,currency text,quantity integer,unit_cost numeric,recorded_cost numeric)
), current_stock AS MATERIALIZED (
    SELECT * FROM brickvault.opening_current_stock
)
SELECT x.run_id,x.position_id,x.location_id,l.code,x.listing,x.item_number,x.color_id,x.condition_code,
       x.currency,x.quantity,p.on_hand::integer,p.shipped::integer,p.build_units::integer,
       p.customer_units::integer,p.unclaimed_units::integer,x.unit_cost,x.recorded_cost,
       trim_scale(p.on_hand_cost) AS on_hand_cost,trim_scale(p.shipped_cost) AS shipped_cost
FROM roster x
JOIN brickvault.locations l ON l.id=x.location_id
JOIN current_stock p USING(run_id,position_id,location_id,listing,currency);
REVOKE ALL ON brickvault.financial_opening_inventory FROM PUBLIC;

-- Reconcile the report independently to the frozen review and actual custody
-- events. A balanced report that omits handoffs would otherwise put the sold
-- pieces back in the customer's tote and overstate stock.
CREATE VIEW brickvault.financial_opening_controls AS
WITH admitted AS MATERIALIZED (
    SELECT a.run_id,x.* FROM brickvault.opening_stock_admissions a
    CROSS JOIN LATERAL jsonb_to_recordset(a.positions)
        AS x(position_id uuid,location_id uuid,catalog_id uuid,catalog_revision integer,
             listing text,item_number text,color_id integer,condition_code text,currency text,
             quantity integer,unit_cost numeric,recorded_cost numeric,build_units integer,
             unclaimed_units integer,customer_units integer)
), movements AS (
    SELECT run_id,position_id,quantity AS outside_bin,0 AS sent,0::numeric AS cost
    FROM brickvault.opening_loose_balances
    UNION ALL
    SELECT run_id,position_id,quantity,0,0 FROM brickvault.opening_parcel_balances
    UNION ALL
    SELECT run_id,position_id,0,quantity,cost_minor FROM brickvault.opening_handoff_lines
), totals AS (
    SELECT run_id,position_id,sum(outside_bin) AS in_custody,sum(sent) AS shipped,sum(cost) AS cost_minor
    FROM movements GROUP BY run_id,position_id
)
SELECT a.*,coalesce(t.in_custody,0) AS in_custody,coalesce(t.shipped,0) AS shipped,
       coalesce(t.cost_minor,0) AS shipped_minor
FROM admitted a LEFT JOIN totals t USING(run_id,position_id);
REVOKE ALL ON brickvault.financial_opening_controls FROM PUBLIC;
