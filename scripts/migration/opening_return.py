"""Reconcile one paid part sale against an immutable fictional volume opening.

No publisher or database connection. The caller owns the two observations,
the selected bin and evidence that the order appeared during the interruption.
"""

from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal, localcontext

from controls import source_controls
from opening import opening_plan, receipt
from snapshot import FIELDS, FORMAT, digest, encode, identity
from values import amount, integer, require, stamp, token


def _instant(value):
    return datetime.fromisoformat(stamp(value, aware=True)).astimezone(timezone.utc)


def _terms(header, line):
    require(type(header) is dict and type(line) is dict)
    payment, cost, item = header.get("payment"), header.get("cost"), line.get("item")
    require(type(payment) is dict and type(cost) is dict and type(item) is dict)
    require(header.get("status") == "PAID" and payment.get("status") == "Received")
    require(header.get("sent_drive_thru", False) is False and integer(header.get("unique_count")) == 1)
    require(item.get("type") == "PART" and line.get("new_or_used") in ("N", "U"))
    require(line.get("completeness") is None and line.get("order_item_id") is None)
    require(cost.keys() == {"subtotal", "grand_total", "shipping", "currency_code"})
    require(payment.get("currency_code") == cost["currency_code"] == line.get("currency_code") == "USD")
    quantity = integer(line.get("quantity"))
    require(quantity == integer(header.get("total_count")))
    price = Decimal(amount(line.get("unit_price"), 4))
    subtotal, shipping, total = (Decimal(amount(cost[k], 4)) for k in ("subtotal", "shipping", "grand_total"))
    with localcontext() as context:
        context.prec = 64
        require(price > 0 and quantity * price == subtotal and subtotal + shipping == total)
        # Legacy order amounts are exact cents. Never round to force a match.
        require(all(n == n.quantize(Decimal("0.01")) for n in (total, shipping)))
    return format(total, ".2f"), format(shipping, ".2f")


def _plan(bundle):
    plan = opening_plan(encode(bundle).encode())
    check = receipt(plan)
    require(not check["exception_counts"] and not check["fenced_lines"])
    require(not check["promotion_allowed"] and not check["publish_allowed"])
    require(not check["custody"]["bridge"] and not check["custody"]["uncovered"])
    require(check["controls"]["recorded_units"] == check["controls"]["placed_units"])
    require(all(o["disposition"] in ("open", "shipment_history") for o in plan["orders"]))
    return plan


def _next(rows, name):
    return integer(1 + max((r[FIELDS[name][0]] for r in rows[name]), default=0))


def _project(bundle, header, line, bin_code):
    require(type(bundle) is dict and bundle.get("format") == FORMAT)
    total, shipping = _terms(header, line)
    ordered, paid = _instant(header.get("date_ordered")), _instant(header["payment"].get("date_paid"))
    require(_instant(bundle.get("captured_at")) < ordered <= paid)
    remote, listing = integer(header.get("order_id")), integer(line.get("inventory_id"))
    number, color = token(line["item"].get("no")), integer(line.get("color_id"), 0)
    token(bin_code)
    plan = _plan(bundle)
    rows = {name: deepcopy(bundle["sources"].get(name, {}).get("rows", [])) for name in FIELDS}
    require(digest(rows) == bundle["database_sha256"] and digest(["synthetic", rows]) == bundle["archive_sha256"])
    require(all(r["bl_order_id"] != remote for r in rows["orders"]))
    lot, = [r for r in rows["inventory_items"] if r["bl_inventory_id"] == listing]
    require((lot["item_type"], lot["item_no"], lot["color_id"], lot["condition"]) ==
            ("PART", number, color, line["new_or_used"]))
    require(lot["price_currency"] == "USD" and lot["set_subcondition"] is None)
    require(Decimal(amount(lot["price_per_unit"], 4)) == Decimal(line["unit_price"]))
    location, = [r for r in rows["locations"] if r["location_code"] == bin_code]
    require(not location["is_archived"])
    slot, = [r for r in rows["inventory_locations"] if r["inventory_id"] == lot["inventory_id"]
             and r["location_id"] == location["location_id"]]
    # Every outstanding buyer allocation and build hold counts at this bin.
    # Already shipped units were removed in the original snapshot.
    place = identity(bundle["installation"])("inventory_locations", slot["inventory_location_id"])
    claimed = sum(c["quantity"] for c in plan["claims"] if c["placement"] == place)
    units = line["quantity"]
    require(units <= slot["quantity"] - claimed)

    order_id = _next(rows, "orders")
    item_id = _next(rows, "order_items")
    allocation_id = _next(rows, "order_item_allocations")
    rows["orders"].append(dict(order_id=order_id, bl_order_id=remote, order_direction="in", order_status="paid",
                               date_ordered=ordered.replace(tzinfo=None).isoformat(), packed_at=None, shipped_at=None,
                               total_amount=total, shipping_cost=shipping, drive_thru_sent=False))
    claim = dict(order_item_id=item_id, quantity_reserved=units, quantity_picked=0, quantity_packed=0)
    rows["order_items"].append(dict(claim, order_id=order_id, inventory_id=lot["inventory_id"], bl_order_item_id=None,
                                    bl_inventory_id=listing, item_type="PART", item_no=number, color_id=color,
                                    condition=lot["condition"], quantity=units, price_per_unit=line["unit_price"]))
    rows["order_item_allocations"].append(dict(
        claim, allocation_id=allocation_id, inventory_location_id=slot["inventory_location_id"],
        is_substitution=False, released_at=None, consumed_at=None))
    return rows, plan


def project(bundle, header, line, *, bin_code):
    """Return a detached image with one additional buyer claim and unchanged stock."""
    return _project(bundle, header, line, bin_code)[0]


def verify_return(bundle, rows, header, line, *, bin_code):
    """Verify every source row, then independently translate the recovered image."""
    expected, before = _project(bundle, header, line, bin_code)
    require(encode(rows) == encode(expected))
    restored = deepcopy(bundle)
    for name, source in restored["sources"].items():
        if "rows" in source:
            source.update(rows=rows[name], count=len(rows[name]), checksum=digest(rows[name]))
    identify = identity(bundle["installation"])
    recovered_id = identify("opening_return", bundle["snapshot"], digest(rows))
    restored.update(snapshot=recovered_id, controls=source_controls(rows),
                    captured_at=header["payment"]["date_paid"], database_sha256=digest(rows),
                    archive_sha256=digest(["synthetic", rows]))
    after = _plan(restored)
    # Run IDs necessarily change. Existing facts, costs, claims and dispositions must not.
    for name, field in (("lots", "lot"), ("positions", "position_id"), ("orders", "order_id"),
                        ("lines", "line_id"), ("claims", "claim_id")):
        remaining = {row[field]: row for row in after[name]}
        require(len(remaining) == len(after[name]))
        for row in before[name]:
            require(row[field] in remaining)
            require(encode(remaining.pop(row[field])) == encode(dict(row, run_id=after["runs"][0]["run_id"])))
        require(len(remaining) == int(name in ("orders", "lines", "claims")))

    checked = receipt(after)
    control = restored["controls"]
    stock, demand = checked["controls"], checked["custody"]
    require(stock == bundle["controls"]["stock"] == control["stock"])
    require(demand["reserved"] == control["custody"]["active_reservations"] ==
            receipt(before)["custody"]["reserved"] + line["quantity"])
    require(demand["historical"] == control["custody"]["consumed_at_packing"])
    available = integer(stock["recorded_units"] - stock["active_build_units"] - demand["reserved"], 0)
    return dict(on_hand=stock["recorded_units"], reserved=demand["reserved"], shipped=demand["historical"],
                sellable=available, orders=len(after["orders"]), reimport_sha256=checked["plan_sha256"])
