"""Opening demand and historical deductions, without an inventory or money posting."""

from collections import Counter, defaultdict
from decimal import Decimal, localcontext

from values import amount, integer, require, uuid_string


def _index(rows, expected):
    result = {uuid_string(r["source"]): r for r in rows}
    require(len(result) == len(rows) and result.keys() == expected)
    return result


def _allocation(row, disposition, reasons):
    # Keep every allocation ID. Picked is a subset of reserved. A consumed
    # allocation in V1 already reduced recorded stock, even before handoff.
    consumed = row["consumed"] is not None
    released = row["released"] is not None
    reserved = integer(row["reserved"])
    picked = integer(row["picked"], 0)
    packed = integer(row["packed"], 0)
    if not packed <= picked <= reserved:
        reasons.add("allocation_quantity_conflict")
    if row["substitution"] and (not released or consumed or picked or packed):
        reasons.add("verify_substitution")
    if consumed and released:
        state = "conflict"
        reasons.add("conflicting_allocation_outcome")
    elif consumed:
        state = "consumed"
    elif released:
        state = "released"
        if picked or packed:
            reasons.add("verify_released_custody")
    else:
        state = "active"
        if disposition != "open" or packed:
            reasons.add("unexpected_active_allocation")

    history = state == "consumed" and disposition == "shipment_history"
    if consumed and not history:
        reasons.add("verify_packed_deduction")
    return dict(allocation_id=row["source"], placement=row["placement"], state=state,
                reserved=reserved if state == "active" else 0,
                picked=picked if state == "active" else 0,
                bridge=packed if consumed and not history else 0,
                historical=packed if history else 0)


def _flags(logical):
    # Preserve relevant staged fences. A matching receipt is not clearance.
    flags = defaultdict(set)
    for issue in logical["exceptions"]:
        flags[issue["source"]].add(issue["reason"])
    for effect in logical["effects"]["rows"]:
        if effect.get("target"):
            flags[effect["target"]].update(flags[effect["source"]])
    for hold in logical["stock"]["build_holds"]:
        if hold["active"]:
            flags[hold["lot"]].update(flags[hold["source"]])
    return flags


def opening_obligations(logical):
    """Translate one validated rehearsal's logical data to one record per line.

    Reserved quantities measure even disputed active claims against a bin.
    Fenced rows need evidence and review before promotion. Repeated order
    amounts are references by order ID and must never be summed over lines.
    """
    expected = defaultdict(set)
    for item in logical["crosswalk"]:
        stream = expected[item["stream"]]
        require(item["source"] not in stream)
        stream.add(item["source"])
    custody = logical["custody"]
    orders = _index(custody["orders"], expected["orders"])
    lines = _index(custody["lines"], expected["order_items"])
    allocations = _index(custody["allocations"], expected["order_item_allocations"])
    shortages = _index(custody["shortages"], expected["order_item_shortages"])
    places = _index(logical["stock"]["placements"], expected["inventory_locations"])
    flags = _flags(logical)
    by_line = defaultdict(list)
    for evidence in shortages.values():
        require(evidence["line"] in lines)
        flags[evidence["line"]].update(flags[evidence["source"]])
    for key in sorted(allocations):
        row = allocations[key]
        require(row["line"] in lines)
        by_line[row["line"]].append(row)

    # Stage checks may have marked only the later duplicate. Fence both.
    order_refs = Counter(o["remote"] for o in orders.values())
    line_refs = Counter((line["order"], line["remote"]) for line in lines.values() if line["remote"])
    result = []
    for line_id in sorted(lines):
        line = lines[line_id]
        order_id, lot = line["order"], line["lot"]
        order = orders.get(order_id, {})
        disposition = order.get("disposition", "orphan_order_line")
        reasons = flags[order_id] | flags[line_id] | flags[lot]
        if disposition not in ("open", "shipment_history"):
            reasons.add(disposition)
        if order and order_refs[order["remote"]] > 1:
            reasons.add("duplicate_remote_order")
        if line_refs[order_id, line["remote"]] > 1:
            reasons.add("duplicate_remote_line")

        details = []
        for row in by_line[line_id]:
            place = places.get(row["placement"])
            reasons.update(flags[row["source"]], flags[row["placement"]])
            if not place:
                reasons.add("orphan_allocation")
            else:
                reasons.update(flags[place["location"]], flags[place["lot"]])
                if place["lot"] != lot and (not row["released"] or row["consumed"] or row["picked"] or row["packed"]):
                    reasons.add("verify_substitution")
            details.append(_allocation(row, disposition, reasons))

        totals = {k: sum(r[k] for r in details) for k in ("reserved", "picked", "bridge", "historical")}
        ordered = integer(line["quantity"])
        consumed = totals["bridge"] + totals["historical"]
        if totals["reserved"] != line["reserved"] or consumed != line["packed"]:
            reasons.add("allocation_totals_disagree")
        assigned = totals["reserved"] + consumed
        if assigned > ordered:
            reasons.add("line_overallocated")
        uncovered = max(ordered - assigned, 0) if disposition in ("open", "packed_bridge") else 0
        if uncovered:
            reasons.add("uncovered_demand")
        price = amount(line["unit_price"], 4)
        with localcontext() as context:
            context.prec = 40
            extended = format(Decimal(price) * ordered, ".4f")
        result.append(dict(
            order_id=order_id, line_id=line_id, lot=lot, disposition=disposition,
            ordered=ordered, uncovered=uncovered, allocations=details, **totals,
            unit_price=price, line_total=extended, order_total=order.get("total"),
            shipping=order.get("shipping"), currency=order.get("currency"),
            fenced=bool(reasons), reasons=sorted(reasons),
        ))
    control = logical["controls"]["custody"]
    require(sum(r["ordered"] for r in result) == control["ordered"])
    require(sum(r["reserved"] for r in result) == control["active_reservations"])
    require(sum(r["bridge"] + r["historical"] for r in result) == control["consumed_at_packing"])
    return result
