"""Derive controls from source columns independently of the staging calculations."""

from collections import Counter, defaultdict
from decimal import Decimal, localcontext

from evidence_controls import check_history, check_journals, check_pending
from source_map import SOURCES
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
        # Without trustworthy currency metadata, compare amounts by source
        # instead of aggregating across currencies or treating them as zero.
        "money": {
            "lot_cost_and_price": {str(r["inventory_id"]): [r["cost_per_unit"], r["price_per_unit"]]
                                   for r in lots},
            "line_price": {str(r["order_item_id"]): r["price_per_unit"] for r in lines},
            "total_and_shipping": {str(r["order_id"]): [r["total_amount"], r["shipping_cost"]]
                                   for r in tables["orders"]},
        },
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


def _check_rows(tables, stock, custody, crosswalk, identify):
    # Verify individual amounts and quantities, even if a mapper reports a
    # correct summary with the wrong lot split, currency, or reservation.
    keys = {r["source"]: r["key"] for r in crosswalk}
    require(len(keys) == len(crosswalk))

    def pairs(rows, name):
        index = {row[SOURCES[name].key[0]]: row for row in tables[name]}
        for row in rows:
            require(keys[row["source"]] in index)
            yield row, index[keys[row["source"]]]

    def same(actual, expected):
        require(type(actual) is type(expected) and actual == expected)

    def link(actual, stream, key):
        # Preserve an unresolved reference even when no matching source row exists.
        same(actual, None if key is None else identify(stream, key))

    held_lots, held_places = Counter(), Counter()
    for raw in tables["reserved_inventory"]:
        if raw["resolved_at"] is None:
            held_lots[raw["inventory_id"]] += raw["quantity_reserved"]
            held_places[raw["inventory_location_id"]] += raw["quantity_reserved"]
    for location, raw in pairs(stock["locations"], "locations"):
        link(location["parent"], "locations", raw["parent_location_id"])
        same(location["code"], raw["location_code"])
        same(location["archived"], raw["is_archived"])
    for lot, raw in pairs(stock["lots"], "inventory_items"):
        link(lot["primary_location"], "locations", raw["location_id"])
        link(lot["part"], "parts", raw["part_id"])
        link(lot["color"], "colors", raw["color_id"])
        same(lot["active_build_units"], held_lots[raw["inventory_id"]])
        for field in ("quantity", "item_type", "item_no", "condition", "set_subcondition"):
            same(lot[field], raw[field])
        if raw["item_type"] == "SET":
            for field in ("has_box", "has_instructions"):
                same(lot[field], raw[field])
        for field in ("cost_per_unit", "price_per_unit", "price_paid", "price_currency", "price_source"):
            same(lot["money"][field], raw[field])
        remote = raw["bl_inventory_id"]
        same(lot["bl_inventory_id"], None if remote is None else str(remote))
    for place, raw in pairs(stock["placements"], "inventory_locations"):
        link(place["lot"], "inventory_items", raw["inventory_id"])
        link(place["location"], "locations", raw["location_id"])
        same(place["active_build_units"], held_places[raw["inventory_location_id"]])
        same(place["quantity"], raw["quantity"])
        same(place["is_primary"], raw["is_primary"])
    for hold, raw in pairs(stock["build_holds"], "reserved_inventory"):
        link(hold["project"], "build_projects", raw["build_project_id"])
        link(hold["lot"], "inventory_items", raw["inventory_id"])
        link(hold["placement"], "inventory_locations", raw["inventory_location_id"])
        link(hold["part"], "parts", raw["part_id"])
        link(hold["color"], "colors", raw["color_id"])
        same(hold["quantity"], raw["quantity_reserved"])
        same(hold["active"], raw["resolved_at"] is None)
    for order, raw in pairs(custody["orders"], "orders"):
        same(order["total"], raw["total_amount"])
        same(order["shipping"], raw["shipping_cost"])
    for group, name in (("lines", "order_items"), ("allocations", "order_item_allocations")):
        for row, raw in pairs(custody[group], name):
            for field in ("reserved", "picked", "packed"):
                same(row[field], raw["quantity_" + field])
            if group == "lines":
                link(row["order"], "orders", raw["order_id"])
                link(row["lot"], "inventory_items", raw["inventory_id"])
                link(row["color"], "colors", raw["color_id"])
                same(row["quantity"], raw["quantity"])
                same(row["unit_price"], raw["price_per_unit"])
            else:
                link(row["line"], "order_items", raw["order_item_id"])
                link(row["placement"], "inventory_locations", raw["inventory_location_id"])
                same(row["substitution"], raw["is_substitution"])
                same(row["consumed"], raw["consumed_at"])
                same(row["released"], raw["released_at"])
    # Totals cannot detect an exchange of same-number bags or equal shortages.
    held = Counter(identify("pending_minifigures", raw["pending_id"]) for raw in tables["pending_minifigures"]
                   if raw["status"] == "awaiting_parts")
    require(held == Counter(e["source"] for e in custody["exceptions"]
                            if e["reason"] == "verify_awaiting_parts_custody"))
    for row, raw in pairs(custody["figures"], "pending_minifigures"):
        link(row["source"], "pending_minifigures", raw["pending_id"])
        link(row["intake"], "inventory_mutation_requests", raw["intake_request_id"])
        same(row["unit"], raw["unit_index"])
        same(row["number"], raw["minifig_no"])
        same(row["condition"], raw["condition"])
        same(row["disposition"], {"awaiting_parts": "held_for_repair",
                                  "completed": "completion_history"}[raw["status"]])
        link(row["completion"], "inventory_mutation_requests", raw["completion_request_id"])
        link(row["lot"], "inventory_items", raw["inventory_id"])
        link(row["original"], "inventory_items", raw["original_inventory_id"])
        same(row["completed_at"], raw["completed_at"])
    for row, raw in pairs(custody["shortages"], "order_item_shortages"):
        link(row["source"], "order_item_shortages", raw["shortage_id"])
        link(row["order"], "orders", raw["order_id"])
        link(row["line"], "order_items", raw["order_item_id"])
        same(row["required"], raw["required_qty"])
        same(row["packed"], raw["packed_qty"])
        same(row["short"], raw["shortage_qty"])


def check_controls(tables, stock, custody, effects, catalog, crosswalk, pricing, prior_work, identify):
    ids = {r["source"]: str(r["key"]) for r in crosswalk}
    actual = {
        "money": {
            "lot_cost_and_price": {ids.get(r["source"]): [r["money"]["cost_per_unit"], r["money"]["price_per_unit"]]
                                   for r in stock["lots"]},
            "line_price": {ids.get(r["source"]): r["unit_price"] for r in custody["lines"]},
            "total_and_shipping": {ids.get(r["source"]): [r["total"], r["shipping"]] for r in custody["orders"]},
        },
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
    for projected in (pricing, prior_work):
        observed.update((r["stream"], r["source"]) for r in projected["rows"])
    for group, pairs in (
        (stock, {"lots": "inventory_items", "placements": "inventory_locations",
                 "locations": "locations", "build_holds": "reserved_inventory"}),
        (custody, {"orders": "orders", "lines": "order_items", "allocations": "order_item_allocations",
                   "shortages": "order_item_shortages", "figures": "pending_minifigures"}),
    ):
        for collection, stream in pairs.items():
            observed.update((stream, row["source"]) for row in group[collection])
    require(expected == observed and all(n == 1 for n in expected.values()))
    _check_rows(tables, stock, custody, crosswalk, identify)
    check_journals(tables, effects, identify)
    check_history(tables, pricing, identify)
    check_pending(tables, prior_work, identify)
    return actual
