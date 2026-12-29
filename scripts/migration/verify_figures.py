"""Check held and completed siblings by source key in two disposable SQL openings."""

from delta import compare_snapshots
from examples import uid
from ledger import _apply
from opening import opening_plan
from snapshot import decode, identity
from values import require


def prepare_figures(sql, template, counts):
    # Insert independently of the JSON example. The original fixture already
    # contains unit 1 of intake 1. Only these two copies gain a second unit.
    sql(f"CREATE DATABASE brickvault_restore_bags TEMPLATE {template};")
    sql(f"""\\connect brickvault_restore_bags
        INSERT INTO order_item_shortages
            (shortage_id,order_id,order_item_id,required_qty,packed_qty,shortage_qty)
        VALUES (73,15,61,1,0,1);
        INSERT INTO pending_minifigures
            (pending_id,intake_request_id,unit_index,minifig_no,condition,status)
        VALUES ('{uid(50)}','{uid(1)}',2,'Figure-3','U','awaiting_parts');
    """)
    sql("CREATE DATABASE brickvault_restore_repair TEMPLATE brickvault_restore_bags;")
    sql(f"""\\connect brickvault_restore_repair
        INSERT INTO inventory_mutation_requests (request_id,request_payload,response_payload)
        VALUES ('{uid(51)}','{{"unit":2}}','{{"lot":15}}'), ('{uid(52)}','{{"unit":1}}','{{"hold":true}}');
        INSERT INTO inventory_items
            (inventory_id,item_type,item_no,condition,has_box,has_instructions,quantity,location_id,
             price_per_unit,price_currency,price_source,date_added)
        VALUES (15,'MINIFIG','Figure-3','U',false,false,1,22,3.0000,'USD','manual','2026-01-06T09:30:00');
        INSERT INTO inventory_locations (inventory_location_id,inventory_id,location_id,quantity,is_primary)
        VALUES (35,15,22,1,true);
        UPDATE pending_minifigures
        SET status='completed', completion_request_id='{uid(51)}', inventory_id=15, original_inventory_id=15,
            completed_at='2026-01-06T09:30:00Z'
        WHERE pending_id='{uid(50)}' AND status='awaiting_parts';
        INSERT INTO pending_minifigures
            (pending_id,intake_request_id,unit_index,minifig_no,condition,status)
        VALUES ('{uid(53)}','{uid(52)}',1,'Figure-3','U','awaiting_parts');
    """)
    counts = counts | {"public.order_item_shortages": 1}
    return (counts | {"public.pending_minifigures": 2},
            counts | {"public.pending_minifigures": 3, "public.inventory_mutation_requests": 3,
                      "public.inventory_items": counts["public.inventory_items"] + 1,
                      "public.inventory_locations": counts["public.inventory_locations"] + 1})


def verify_figures(lab, earlier, later):
    report = compare_snapshots(earlier[0], later[0], earlier_options=earlier[1], later_options=later[1])
    history = report["figure_custody"]
    require(history["controls"]["transitions"] == dict(unchanged_hold=1, held_to_completed=1, added=1))
    require(report["review"]["figure_custody"] == 3)
    require(not history["custody_verified"] and not history["replay_allowed"] and not history["posting_allowed"])
    for name in ("lots", "placements"):
        require(report[name] == dict(before=5, after=6, new_packed_units=0, short=0, excess=1, unresolved_keys=1))
    identify = identity(decode(earlier[0])["installation"])
    pending = "pending_minifigures"
    receipts = "inventory_mutation_requests"
    transitions = {row["source"]: row["transition"] for row in history["rows"]}
    require(transitions == {identify(pending, uid(key)): state for key, state in
                            ((5, "unchanged_hold"), (50, "held_to_completed"), (53, "added"))})
    for index, (data, options) in enumerate((earlier, later)):
        db = ("bv_m2_opening_bags", "bv_m2_opening_repair")[index]
        lab.create_db(db)
        lab.migrate(db)
        lab.grants(db)
        first = _apply(lab, db, opening_plan(data, **options))
        require(first == _apply(lab, db, opening_plan(data, **options)))
        require(first["controls"]["recorded_units"] == 5 + index)
        require(first["exception_counts"]["verify_awaiting_parts_custody"] == 2)
        require(not first["promotion_allowed"] and not first["publish_allowed"])
        require(first["exception_counts"]["verify_shortage"] == 1)
        shortage = decode(lab.sql("""
            SELECT json_agg(json_build_array(source, fact->>'order', fact->>'line',
                                             fact->'required', fact->'packed', fact->'short'))
            FROM brickvault.opening_sources WHERE stream='order_item_shortages'
        """, db, "bv_migrator"))
        require(shortage == [[identify("order_item_shortages", 73), identify("orders", 15),
                              identify("order_items", 61), 1, 0, 1]])
        # Read immutable source rows after the retry, through the actual V2
        # ledger. The two present intake receipts cannot release either bag.
        rows = decode(lab.sql("""
            SELECT json_agg(json_build_array(f.original_key, f.source, i.source, f.fact->'unit',
                       f.fact->>'number', f.fact->>'condition', f.fact->>'disposition', c.source,
                       f.fact->>'original', f.fact->>'lot', f.fact->>'completed_at')
                       ORDER BY f.original_key)
            FROM brickvault.opening_sources f
            JOIN brickvault.opening_sources i ON i.run_id=f.run_id AND i.source::text=f.fact->>'intake'
            LEFT JOIN brickvault.opening_sources c ON c.run_id=f.run_id AND c.source::text=f.fact->>'completion'
            WHERE f.stream='pending_minifigures'
        """, db, "bv_migrator"))
        expected = []
        for key, request, unit in [(5, 1, 1), (50, 1, 2)] + ([(53, 52, 1)] if index else []):
            done = index and key == 50
            lot = identify("inventory_items", 15) if done else None
            expected.append([uid(key), identify(pending, uid(key)), identify(receipts, uid(request)),
                             unit, "Figure-3", "U", "completion_history" if done else "held_for_repair",
                             identify(receipts, uid(51)) if done else None, lot, lot,
                             "2026-01-06T09:30:00+00:00" if done else None])
        require(rows == expected)
    print("Figure custody verified across two SQL openings. Two holds persisted in each capture. "
          "One sibling completed and a new bag arrived. Retries preserved every source reference.")
