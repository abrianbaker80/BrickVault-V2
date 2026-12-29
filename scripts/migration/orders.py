"""Reconcile order evidence without writing openings or inferring a handoff."""

from collections import Counter, defaultdict

from values import amount, integer, require, stamp, token, uuid_string

FIELDS = {
    "orders": ("order_id", "bl_order_id", "order_direction", "order_status", "date_ordered",
               "packed_at", "shipped_at", "total_amount", "shipping_cost", "drive_thru_sent"),
    "order_items": ("order_item_id", "order_id", "inventory_id", "bl_order_item_id",
                    "bl_inventory_id", "item_type", "item_no", "color_id", "condition",
                    "quantity", "price_per_unit", "quantity_reserved", "quantity_picked", "quantity_packed"),
    "order_item_allocations": ("allocation_id", "order_item_id", "inventory_location_id",
                               "quantity_reserved", "quantity_picked", "quantity_packed",
                               "is_substitution", "released_at", "consumed_at"),
    "order_item_shortages": ("shortage_id", "order_id", "order_item_id", "required_qty",
                             "packed_qty", "shortage_qty"),
    "pending_minifigures": ("pending_id", "intake_request_id", "unit_index", "minifig_no",
                            "condition", "status", "completion_request_id", "inventory_id",
                            "original_inventory_id", "completed_at"),
}
OPEN = {"pending", "updated", "processing", "ready", "paid"}
HISTORY = {"shipped", "received", "completed"}


def _disposition(row):
    if row["order_direction"] == "out":
        return "purchase_review"
    status = row["order_status"]
    if status in HISTORY:
        return "shipment_history"
    if status == "cancelled":
        return "cancelled"
    if row["shipped_at"]:
        return "handoff_conflict"
    if status == "packed" or row["packed_at"]:
        return "packed_bridge"
    return "open" if status in OPEN else "status_review"


def _quantities(row):
    return {key: integer(row["quantity_" + key], 0) for key in ("reserved", "picked", "packed")}


def _remote(value):
    return None if value is None else str(integer(value))


def stage_orders(tables, identify, stock):
    issues = set()

    def flag(source, reason):
        issues.add((source, reason))

    def ref(table, value):
        return None if value is None else identify(table, integer(value))

    lots = {row["source"]: row for row in stock["lots"]}
    places = {row["source"]: row for row in stock["placements"]}
    orders = {}
    lines = {}
    remote_orders = set()
    remote_lines = set()
    for row in tables["orders"]:
        source = identify("orders", row["order_id"])
        require(row["order_direction"] in ("in", "out") and type(row["drive_thru_sent"]) is bool)
        remote = str(integer(row["bl_order_id"]))
        if remote in remote_orders:
            flag(source, "duplicate_remote_order")
        remote_orders.add(remote)
        state = _disposition(row)
        if state in ("handoff_conflict", "packed_bridge", "status_review", "purchase_review"):
            flag(source, state)
        if state == "cancelled" and (row["packed_at"] or row["shipped_at"]):
            flag(source, "cancelled_custody")
        if state == "shipment_history" and not row["shipped_at"]:
            flag(source, "handoff_evidence_missing")
        orders[source] = dict(
            source=source, remote=remote, direction=row["order_direction"],
            status=token(row["order_status"], 20), disposition=state,
            ordered=stamp(row["date_ordered"]), drive_thru_sent=row["drive_thru_sent"],
            packed_at=None if row["packed_at"] is None else stamp(row["packed_at"]),
            shipped_at=None if row["shipped_at"] is None else stamp(row["shipped_at"]),
            total=amount(row["total_amount"], 2), currency=None,
            shipping=None if row["shipping_cost"] is None else amount(row["shipping_cost"], 2),
        )

    for row in tables["order_items"]:
        source = identify("order_items", row["order_item_id"])
        parent = ref("orders", row["order_id"])
        remote = _remote(row["bl_order_item_id"])
        if remote and (parent, remote) in remote_lines:
            flag(source, "duplicate_remote_line")
        remote_lines.add((parent, remote))
        state = orders.get(parent, {}).get("disposition")
        if not state:
            flag(source, "orphan_order_line")
        lot = ref("inventory_items", row["inventory_id"])
        line = dict(
            source=source, order=parent, lot=lot, remote=remote,
            remote_lot=_remote(row["bl_inventory_id"]),
            color=None if row["color_id"] is None else identify("colors", integer(row["color_id"], 0)),
            quantity=integer(row["quantity"]), unit_price=amount(row["price_per_unit"], 4),
            **_quantities(row),
        )
        for field in ("item_type", "item_no", "condition"):
            line[field] = None if row[field] is None else token(row[field], 50)
        lines[source] = line
        if state in ("open", "packed_bridge"):
            if lot not in lots:
                flag(source, "unbound_demand")
            else:
                target = lots[lot]
                if (any(line[k] != target[k] for k in ("item_type", "item_no", "condition", "color"))
                        or (line["remote_lot"] and line["remote_lot"] != target["bl_inventory_id"])):
                    flag(source, "demand_lot_mismatch")
        if (line["reserved"] + line["packed"] > line["quantity"]
                or line["picked"] > line["quantity"] or line["packed"] > line["picked"]):
            flag(source, "line_overallocated")
        if state == "cancelled" and any(line[k] for k in ("reserved", "picked", "packed")):
            flag(source, "cancelled_custody")

    allocations = []
    by_line = defaultdict(Counter)
    by_place, by_lot = Counter(), Counter()
    for row in tables["order_item_allocations"]:
        source = identify("order_item_allocations", row["allocation_id"])
        parent = ref("order_items", row["order_item_id"])
        place = ref("inventory_locations", row["inventory_location_id"])
        released, consumed = row["released_at"], row["consumed_at"]
        require(type(row["is_substitution"]) is bool)
        values = _quantities(row)
        require(values["reserved"] > 0)
        allocations.append(dict(source=source, line=parent, placement=place, **values,
                                substitution=row["is_substitution"],
                                released=None if released is None else stamp(released),
                                consumed=None if consumed is None else stamp(consumed)))
        if parent not in lines or place not in places:
            flag(source, "orphan_allocation")
        line = lines.get(parent, {})
        state = orders.get(line.get("order"), {}).get("disposition")
        if not values["packed"] <= values["picked"] <= values["reserved"]:
            flag(source, "allocation_quantity_conflict")
        if consumed and released:
            flag(source, "conflicting_allocation_outcome")
        if (consumed or not released) and place in places:
            if places[place]["lot"] != line.get("lot") or row["is_substitution"]:
                flag(source, "verify_substitution")
        if consumed:
            by_line[parent]["consumed"] += values["packed"]
            by_line[parent]["consumed_picks"] += values["picked"]
            if not values["packed"] or values["reserved"] > line.get("quantity", 0):
                flag(source, "allocation_quantity_conflict")
            if state != "shipment_history":
                flag(source, "verify_packed_deduction")
        elif not released:
            by_line[parent]["reserved"] += values["reserved"]
            by_line[parent]["picked"] += values["picked"]
            by_place[place] += values["reserved"]
            if place in places:
                actual = places[place]["lot"]
                by_lot[actual] += values["reserved"]
            if state != "open" or values["packed"]:
                flag(source, "unexpected_active_allocation")
        elif values["picked"] or values["packed"]:
            flag(source, "verify_released_custody")

    for objects, reserved in ((places, by_place), (lots, by_lot)):
        for source, item in objects.items():
            if reserved[source] + item["active_build_units"] > item["quantity"]:
                flag(source, "combined_holds_exceed_stock")

    with_lines = set()
    for source, line in lines.items():
        with_lines.add(line["order"])
        state = orders.get(line["order"], {}).get("disposition")
        balances = by_line[source]
        if line["packed"] != balances["consumed"] or line["reserved"] != balances["reserved"]:
            flag(source, "allocation_totals_disagree")
        if (line["picked"] != balances["picked"] + balances["consumed_picks"]
                or (state == "open" and line["packed"])):
            flag(source, "verify_pick_or_pack")
        if state == "open":
            if line["quantity"] != balances["reserved"]:
                flag(source, "uncovered_demand")
        if state == "shipment_history" and balances["consumed"] != line["quantity"]:
            flag(source, "verify_historical_deduction")
        if state == "packed_bridge" and balances["consumed"] != line["quantity"]:
            flag(source, "partial_packed_bridge")
    for source in orders.keys() - with_lines:
        flag(source, "missing_order_lines")

    shortages = []
    for row in tables["order_item_shortages"]:
        source = identify("order_item_shortages", row["shortage_id"])
        parent = ref("order_items", row["order_item_id"])
        order = ref("orders", row["order_id"])
        record = dict(source=source, order=order, line=parent, required=integer(row["required_qty"]),
                      packed=integer(row["packed_qty"], 0), short=integer(row["shortage_qty"], 0))
        shortages.append(record)
        if (parent not in lines or order not in orders or lines[parent]["order"] != order
                or record["packed"] + record["short"] != record["required"]):
            flag(source, "shortage_conflict")
        elif orders[order]["disposition"] != "shipment_history":
            flag(source, "verify_shortage")

    figures = []
    receipts = {r["request_id"] for r in tables["inventory_mutation_requests"]}
    units, completions = set(), set()
    for row in tables["pending_minifigures"]:
        source = identify("pending_minifigures", row["pending_id"])
        receipt = uuid_string(row["intake_request_id"])
        unit = integer(row["unit_index"])
        require(unit <= 1000 and row["condition"] in ("N", "U"))
        require(row["status"] in ("awaiting_parts", "completed"))
        if (receipt, unit) in units:
            flag(source, "duplicate_pending_unit")
        units.add((receipt, unit))
        done = row["status"] == "completed"
        complete = row["completion_request_id"]
        lot = ref("inventory_items", row["inventory_id"])
        original = ref("inventory_items", row["original_inventory_id"])
        if done:
            uuid_string(complete)
            if complete in completions:
                flag(source, "duplicate_figure_completion")
            completions.add(complete)
            stamp(row["completed_at"], aware=True)
            require(original is not None)
            if lot and (lot != original or lot not in lots or lots[lot]["item_type"] != "MINIFIG"
                        or lots[lot]["item_no"] != row["minifig_no"]
                        or lots[lot]["condition"] != row["condition"]):
                flag(source, "figure_completion_mismatch")
        else:
            require(complete is None and lot is None and original is None and row["completed_at"] is None)
            flag(source, "verify_awaiting_parts_custody")
        if receipt not in receipts or (done and complete not in receipts):
            flag(source, "missing_figure_receipt")
        figures.append(dict(
            source=source, intake=identify("inventory_mutation_requests", receipt), unit=unit,
            number=token(row["minifig_no"], 50), condition=row["condition"], lot=lot, original=original,
            completion=identify("inventory_mutation_requests", complete) if done else None,
            completed_at=row["completed_at"], disposition="completion_history" if done else "held_for_repair",
        ))

    return dict(orders=list(orders.values()), lines=list(lines.values()), allocations=allocations,
                shortages=shortages, figures=figures,
                exceptions=[dict(source=s, reason=r) for s, r in sorted(issues)])
