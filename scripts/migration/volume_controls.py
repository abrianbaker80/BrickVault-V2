"""Independent SQL checks for the two fictional volume openings."""

from values import require


def verify_volume_rows(lab, database, *, later):
    """Recompute expected rows from fixture keys, without using the import plan."""
    require(type(later) is bool)
    orders = 100 if later else 0
    # Count matched keys as well as stored rows. A duplicate cannot replace a
    # missing position, and a matching grand total cannot hide a swapped bin.
    matched = lab.sql(f"""
        BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
        SET LOCAL search_path = pg_catalog, brickvault;
        -- Match by source first, then check quantities and prices on those rows.
        WITH expected AS (
            SELECT s.run_id, s.source, s.fact, i, i::text AS key, (90000+i)::text AS listing, 'Training-'||i AS part,
                   (1+(i-1)%200)::text AS bin,
                   CASE WHEN i <= {orders} AND i <= 40 THEN 14 ELSE 16 END AS qty,
                   CASE WHEN i%5 <> 0 THEN 0.001 END AS rate
            FROM generate_series(1,2000) AS i
            JOIN opening_sources s ON s.stream='inventory_items' AND s.original_key=i::text
        ), stock AS MATERIALIZED (
            SELECT e.run_id, e.i, e.key, e.listing, e.part, l.lot, p.placement,
                  (e.fact->>'bl_inventory_id'=e.listing AND e.fact->>'item_no'=e.part
              AND e.fact->>'part'=part.source::text AND part.fact->>'part_num'=e.part
              AND e.fact->>'color'=color.source::text AND e.fact->>'condition'='U'
              AND e.fact->>'quantity'=e.qty::text AND e.fact->>'item_type'='PART'
              AND e.fact->'money'->'price_paid'='null'::jsonb
              AND e.fact->'money'->>'price_per_unit'='1.2500'
              AND e.fact->>'primary_location'=loc.source::text
              AND loc.original_key=e.bin AND loc.fact->>'code'='B-'||lpad(e.bin,4,'0')
              AND pos.original_key=e.key AND pos.fact->>'lot'=e.source::text
              AND pos.fact->>'location'=loc.source::text AND pos.fact->>'quantity'=e.qty::text
              AND q.disposition='historical' AND q.fact->>'action'='UPDATE'
              AND q.fact->>'target'=e.source::text AND q.fact->>'attempt_remote_lot'=e.listing
              AND l.placement_state='balanced' AND l.quantity=e.qty AND p.quantity=e.qty
              AND l.unit_cost IS NOT DISTINCT FROM e.rate
              AND l.extended_cost IS NOT DISTINCT FROM e.qty*e.rate
              AND p.extended_cost IS NOT DISTINCT FROM e.qty*e.rate
              AND l.paid_currency='USD' AND l.paid_unit IS NULL
              AND l.paid_value IS NULL AND p.paid_value IS NULL) AS valid
            FROM expected e
            JOIN opening_lots l ON l.run_id=e.run_id AND l.lot=e.source
            JOIN opening_positions p ON p.run_id=e.run_id AND p.lot=l.lot
            JOIN opening_sources loc ON loc.run_id=e.run_id AND loc.source=p.location_id AND loc.stream='locations'
            JOIN opening_sources pos ON pos.run_id=e.run_id AND pos.source=p.placement AND pos.stream='inventory_locations'
            JOIN opening_sources part ON part.run_id=e.run_id AND part.stream='parts' AND part.original_key=e.key
            JOIN opening_sources color ON color.run_id=e.run_id AND color.stream='colors' AND color.original_key='2'
            JOIN opening_sources q ON q.run_id=e.run_id AND q.stream='sync_queue' AND q.original_key=e.key
        ), sales AS (
            SELECT s.i
            FROM stock s
            JOIN opening_sources o ON o.run_id=s.run_id AND o.stream='orders' AND o.original_key=s.key
            JOIN opening_orders sale ON sale.run_id=s.run_id AND sale.order_id=o.source
            JOIN opening_lines line ON line.run_id=s.run_id AND line.order_id=o.source AND line.lot=s.lot
            JOIN opening_sources item ON item.run_id=s.run_id AND item.source=line.line_id AND item.stream='order_items'
            JOIN opening_sources a ON a.run_id=s.run_id AND a.stream='order_item_allocations' AND a.original_key=s.key
            LEFT JOIN opening_claims c ON c.run_id=s.run_id AND c.claim_id=a.source
            WHERE s.i <= {orders} AND o.fact->>'remote'=(80000+s.i)::text
              AND sale.order_total=2.50 AND sale.shipping=0 AND item.original_key=s.key
              AND item.fact->>'remote_lot'=s.listing AND item.fact->>'item_no'=s.part
              AND line.unit_price=1.25 AND line.line_total=2.50 AND line.ordered=2
              AND line.picked=0 AND line.bridge=0 AND line.uncovered=0 AND line.reasons='[]'::jsonb
              AND a.fact->>'line'=line.line_id::text AND a.fact->>'placement'=s.placement::text
              AND a.fact->>'reserved'='2'
              AND CASE WHEN s.i <= 40 THEN
                    sale.disposition='shipment_history' AND line.historical=2 AND line.reserved=0
                    AND a.fact->>'consumed'='2026-01-03T11:00:00' AND c.claim_id IS NULL
                  ELSE
                    sale.disposition='open' AND line.historical=0 AND line.reserved=2
                    AND a.fact->'consumed'='null'::jsonb AND c.line_id=line.line_id
                    AND c.placement=s.placement AND c.quantity=2 AND c.picked=0
                  END
        )
        SELECT (SELECT count(*) FROM opening_runs WHERE NOT publish_allowed)=1
           AND (SELECT count(*) FROM opening_sources)=8201+3*{orders}
           AND (SELECT count(*) FROM opening_lots)=2000
           AND (SELECT count(*) FROM opening_positions)=2000
           AND (SELECT count(DISTINCT i) FROM stock WHERE valid)=2000
           AND (SELECT count(*) FROM opening_orders)={orders}
           AND (SELECT count(*) FROM opening_lines)={orders}
           AND (SELECT count(*) FROM opening_claims)={60 if later else 0}
           AND (SELECT count(DISTINCT i) FROM sales)={orders};
        COMMIT;
    """, database, "bv_migrator")
    require(matched == "t")
