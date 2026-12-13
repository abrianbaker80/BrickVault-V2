"""Derive controls from source columns independently of the staging calculations."""

from collections import Counter, defaultdict
from decimal import Decimal, localcontext

from values import require


def source_controls(tables):
    lots = tables["inventory_items"]
    by_currency = defaultdict(Decimal)
    with localcontext() as context:
        context.prec = 64
        for row in lots:
            if row["price_paid"] is not None:
                by_currency[row["price_currency"]] += Decimal(row["price_paid"]) * row["quantity"]
    allocations = tables["order_item_allocations"]
    lines = tables["order_items"]
    return {
        "stock": {
            "recorded_units": sum(r["quantity"] for r in lots),
            "placed_units": sum(r["quantity"] for r in tables["inventory_locations"]),
            "active_build_units": sum(r["quantity_reserved"] for r in tables["reserved_inventory"]
                                      if r["resolved_at"] is None),
            "retained_zero_bindings": sum(r["bl_inventory_id"] is not None and not r["quantity"] for r in lots),
            "unknown_cost_units": sum(r["quantity"] for r in lots if r["cost_per_unit"] is None),
            "legacy_cost_units": sum(r["quantity"] for r in lots if r["cost_per_unit"] is not None),
            "paid_value_by_currency": {code: format(value, ".2f") for code, value in by_currency.items()},
        },
        "custody": {
            "ordered": sum(r["quantity"] for r in lines),
            "picked": sum(r["quantity_picked"] for r in lines),
            "packed": sum(r["quantity_packed"] for r in lines),
            "active_reservations": sum(r["quantity_reserved"] for r in allocations
                                       if r["released_at"] is None and r["consumed_at"] is None),
            "consumed_at_packing": sum(r["quantity_packed"] for r in allocations if r["consumed_at"] is not None),
            "shortages": sum(r["shortage_qty"] for r in tables["order_item_shortages"]),
            "awaiting_parts": sum(r["status"] == "awaiting_parts" for r in tables["pending_minifigures"]),
        },
    }


def check_controls(tables, stock, custody, effects, catalog, crosswalk):
    actual = {
        "stock": stock["controls"],
        "custody": {
            "ordered": sum(r["quantity"] for r in custody["lines"]),
            "picked": sum(r["picked"] for r in custody["lines"]),
            "packed": sum(r["packed"] for r in custody["lines"]),
            "active_reservations": sum(r["reserved"] for r in custody["allocations"]
                                       if not r["released"] and not r["consumed"]),
            "consumed_at_packing": sum(r["packed"] for r in custody["allocations"] if r["consumed"]),
            "shortages": sum(r["short"] for r in custody["shortages"]),
            "awaiting_parts": sum(r["disposition"] == "held_for_repair" for r in custody["figures"]),
        },
    }
    require(actual == source_controls(tables))
    expected = Counter((r["stream"], r["source"]) for r in crosswalk)
    observed = Counter((r["stream"], r["source"]) for r in effects["rows"] + catalog["rows"])
    for group, pairs in (
        (stock, {"lots": "inventory_items", "placements": "inventory_locations",
                 "locations": "locations", "build_holds": "reserved_inventory"}),
        (custody, {"orders": "orders", "lines": "order_items", "allocations": "order_item_allocations",
                   "shortages": "order_item_shortages", "figures": "pending_minifigures"}),
    ):
        for collection, stream in pairs.items():
            observed.update((stream, row["source"]) for row in group[collection])
    require(expected == observed and all(n == 1 for n in expected.values()))
    return actual
