"""Check the fictional exposure report against independent PostgreSQL arithmetic."""

from examples import uid
from observer import guarded
from snapshot import decode, encode, identity
from values import require


# Commitments follow the remote lot. Physical holds follow the placement.
# Aggregate each stream before joining so a split lot cannot multiply claims.
_REFERENCE = """
WITH commitments AS (
    SELECT line.bl_inventory_id,
           sum(greatest(line.quantity - coalesce(line.quantity_packed, 0), 0)) AS committed
    FROM public.order_items line JOIN public.orders o USING (order_id)
    WHERE line.bl_inventory_id IS NOT NULL AND o.order_direction = 'in'
      AND o.packed_at IS NULL AND o.shipped_at IS NULL
      AND lower(o.order_status) IN ('paid', 'ready', 'processing', 'pending', 'updated', 'packed')
    GROUP BY line.bl_inventory_id
), builds AS (
    SELECT inventory_location_id, sum(quantity_reserved) AS held
    FROM public.reserved_inventory WHERE resolution IS NULL AND returned_at IS NULL
    GROUP BY inventory_location_id
), allocations AS (
    SELECT inventory_location_id, sum(quantity_reserved) AS held, sum(quantity_picked) AS picked
    FROM public.order_item_allocations WHERE released_at IS NULL AND consumed_at IS NULL
    GROUP BY inventory_location_id
), balances AS (
    SELECT p.inventory_id, coalesce(sum(b.held), 0) AS build,
           coalesce(sum(a.held), 0) AS customer, coalesce(sum(a.picked), 0) AS picked,
           sum(p.quantity - coalesce(b.held, 0) - coalesce(a.held, 0)) AS remaining
    FROM public.inventory_locations p
    LEFT JOIN builds b USING (inventory_location_id)
    LEFT JOIN allocations a USING (inventory_location_id)
    GROUP BY p.inventory_id
)
SELECT row_to_json(detail) FROM (
    SELECT i.inventory_id, i.bl_inventory_id::text, i.quantity AS recorded,
           b.build, b.customer, b.picked, b.remaining, coalesce(c.committed, 0) AS committed,
           greatest(0, i.quantity - coalesce(c.committed, 0)) AS expected, cache.quantity AS cached_quantity,
           i.item_type, i.item_no, i.condition, i.set_subcondition,
           CASE WHEN i.item_type = 'SET' THEN i.has_box END AS has_box,
           CASE WHEN i.item_type = 'SET' THEN i.has_instructions END AS has_instructions
    FROM public.inventory_items i JOIN balances b USING (inventory_id)
    LEFT JOIN commitments c USING (bl_inventory_id)
    LEFT JOIN public.bricklink_store_inventory_cache cache USING (bl_inventory_id)
    ORDER BY i.inventory_id
) detail;
"""


def verify_exposure(read, report):
    identify = identity(uid(100))
    lots = {row["lot"]: row for row in report["lots"]}
    rows = [decode(line) for line in guarded(read)(_REFERENCE).splitlines()]
    require([r["inventory_id"] for r in rows] == [11, 12, 13])
    require(len(lots) == len(report["lots"]) == len(rows))
    attributes = ("item_type", "item_no", "condition", "set_subcondition", "has_box", "has_instructions")
    for row in rows:
        actual = lots[identify("inventory_items", row.pop("inventory_id"))]
        details = {k: row.pop(k) for k in attributes}
        require(encode({k: actual[k] for k in row}) == encode(row))
        require(encode({k: actual["identity"][k] for k in attributes}) == encode(details))

    # A packed allocation already left stock. A pick belongs to its reservation.
    part, boxed, loose = (lots[identify("inventory_items", k)] for k in (11, 12, 13))
    require(part["cached_quantity"] == part["expected"] == 2 and part["remaining"] == 1)
    require(boxed["bl_inventory_id"] != loose["bl_inventory_id"])
    for lot, contents in ((boxed, True), (loose, False)):
        require(lot["identity"]["has_box"] is contents and lot["identity"]["has_instructions"] is contents)
    print("Fictional exposure matched SQL commitments, placement balances and distinct set contents.")
