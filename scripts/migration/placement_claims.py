"""Reconcile placement claims in a verified rehearsal. Never infer listing capacity."""

from collections import defaultdict

from obligations import opening_obligations
from values import require


# Identity, prices, missing cache observations, uncovered demand and historical
# packed deductions stay visible without changing the arithmetic of active claims.
_UNCERTAIN = {
    "unavailable_location", "missing_location_code", "duplicate_location_code",
    "invalid_location_ancestry", "primary_location_mismatch", "duplicate_placement",
    "placement_quantity_mismatch", "unlocated_stock", "combined_holds_exceed_stock",
    "build_exceeds_placement", "build_exceeds_lot", "build_placement_mismatch",
    "build_inventory_mismatch", "ambiguous_build_resolution", "missing_build_project",
    "duplicate_build_hold", "verify_substitution", "allocation_quantity_conflict",
    "conflicting_allocation_outcome", "unexpected_active_allocation", "verify_released_custody",
    "cancelled_custody", "allocation_totals_disagree", "line_overallocated", "verify_pick_or_pack",
    "orphan_order_line", "orphan_allocation", "unbound_demand", "demand_lot_mismatch",
    "duplicate_remote_order", "duplicate_remote_line", "unattributed_claim", "custody_binding_conflict",
}
_MEASURES = ("build", "customer", "picked", "uncovered", "bridge", "historical")


def claim_evidence(logical):
    """Count each active claim on its actual placement, never on both endpoints."""
    stock = logical["stock"]
    flags = defaultdict(set)
    for issue in logical["exceptions"]:
        flags[issue["source"]].add(issue["reason"])
    for stream, key in (("inventory_items", "lots"), ("reserved_inventory", "build_holds")):
        expected = {r["source"] for r in logical["crosswalk"] if r["stream"] == stream}
        require(len(stock[key]) == len(expected) and {r["source"] for r in stock[key]} == expected)

    recorded = {r["source"]: r["quantity"] for r in stock["lots"]}
    lots = {k: dict(positions=[], reasons=set(flags[k]), **dict.fromkeys(_MEASURES, 0)) for k in sorted(recorded)}
    positions = {}
    owners = {}
    unmatched = []

    def unresolved(kind, source, lot, placement, reasons, **amounts):
        unmatched.append(dict(kind=kind, source=source, lot=lot, placement=placement, reasons=sorted(reasons),
                              **(dict.fromkeys(("recorded", *_MEASURES), 0) | amounts)))

    for row in sorted(stock["placements"], key=lambda r: r["source"]):
        key, owner, location = row["source"], row["lot"], row["location"]
        reasons = flags[key] | flags[location]
        if owner not in lots:
            unresolved("position", key, owner, key, reasons | {"orphan_placement"}, recorded=row["quantity"])
            continue
        positions[key] = dict(placement=key, location=location, recorded=row["quantity"], reasons=reasons,
                              build=0, customer=0, picked=0)
        owners[key] = owner
        lots[owner]["positions"].append(positions[key])

    def attribute(kind, source, declared, place, reasons, **amounts):
        owner = owners.get(place)
        if owner is None:
            reasons = reasons | {"unattributed_claim"}
            unresolved(kind, source, declared, place, reasons, **amounts)
        else:
            if owner != declared:
                reasons = reasons | {"build_placement_mismatch" if kind == "hold" else "verify_substitution"}
            for key, value in amounts.items():
                lots[owner][key] += value
                if key in ("customer", "build", "picked"):
                    positions[place][key] += value
            positions[place]["reasons"].update(reasons)
        if declared in lots:
            lots[declared]["reasons"].update(reasons)

    for hold in stock["build_holds"]:
        if hold["active"]:
            attribute("hold", hold["source"], hold["lot"], hold["placement"], flags[hold["source"]],
                      build=hold["quantity"])

    lines = opening_obligations(logical)
    details = {r["source"]: r for r in logical["custody"]["lines"]}
    bindings = defaultdict(set)
    for row in stock["lots"]:
        if row["bl_inventory_id"] is not None:
            bindings[row["bl_inventory_id"]].add(row["source"])
    disputed = defaultdict(set)
    shortages = {r["line"] for r in logical["custody"]["shortages"]}
    for line in lines:
        lot, reasons = line["lot"], set(line["reasons"])
        detail = details[line["line_id"]]
        remote = detail["remote_lot"]
        if "shipment_link" in detail:
            # A reviewed reference explains a past sale. Its missing historical
            # allocation stays fenced on the line and claims neither current bin.
            require(line["disposition"] == "shipment_history" and line["line_id"] not in shortages)
            require(not line["allocations"] and not any(
                line[k] for k in ("reserved", "picked", "uncovered", "bridge", "historical")))
            require(detail["reserved"] == 0 and detail["picked"] == detail["packed"] == line["ordered"])
            require(remote and bindings[remote] == (set() if lot is None else {lot}))
            continue
        # A cancelled pick can lose its local link without resolving custody.
        # Keep the line evidence separate from actual allocation quantities.
        custody = bool(reasons & _UNCERTAIN) and any((
            detail["picked"], detail["packed"], detail["reserved"], line["picked"], line["reserved"],
            line["bridge"], line["historical"], reasons & {"cancelled_custody", "verify_released_custody"},
        ))
        conflict = custody and (lot not in lots or (remote is not None and bindings[remote] != {lot}))
        if conflict:
            reasons.add("custody_binding_conflict")
            if remote is not None:
                disputed[remote].update(reasons)
        if conflict or (lot not in lots and line["uncovered"]):
            unresolved("line", line["line_id"], lot, None, reasons, remote_lot=remote,
                       reported_picked=detail["picked"], reported_packed=detail["packed"],
                       reported_reserved=detail["reserved"], uncovered=0 if lot in lots else line["uncovered"])
        if lot in lots:
            lots[lot]["reasons"].update(reasons)
            lots[lot]["uncovered"] += line["uncovered"]
        for item in line["allocations"]:
            if item["state"] == "released" and "verify_released_custody" not in flags[item["allocation_id"]]:
                continue
            attribute("allocation", item["allocation_id"], lot, item["placement"], reasons,
                      customer=item["reserved"], picked=item["picked"],
                      bridge=item["bridge"], historical=item["historical"])

    for remote, reasons in disputed.items():
        for owner in bindings[remote]:
            lots[owner]["reasons"].update(reasons)
    placed = 0
    for key, lot in lots.items():
        total = sum(p["recorded"] for p in lot["positions"])
        placed += total
        if recorded[key] != total:
            lot["reasons"].add("placement_quantity_mismatch")
        for p in lot["positions"]:
            free = p["recorded"] - p["build"] - p["customer"]
            if free < 0:
                p["reasons"].add("combined_holds_exceed_stock")
            p["remaining"] = None if p["reasons"] & _UNCERTAIN else free
            lot["reasons"].update(p["reasons"])
            p["reasons"] = sorted(p["reasons"])
        lot["remaining"] = (None if lot["reasons"] & _UNCERTAIN
                            else sum(p["remaining"] for p in lot["positions"]))
        lot["reasons"] = sorted(lot["reasons"])

    controls = {k: sum(r[k] for r in lots.values()) + sum(r[k] for r in unmatched) for k in _MEASURES}
    controls.update(recorded=sum(recorded.values()), placed=placed + sum(r["recorded"] for r in unmatched))
    source = logical["controls"]
    require(controls["recorded"] == source["stock"]["recorded_units"])
    require(controls["placed"] == source["stock"]["placed_units"])
    require(controls["build"] == source["stock"]["active_build_units"])
    require(controls["customer"] == source["custody"]["active_reservations"])
    require(controls["bridge"] + controls["historical"] == source["custody"]["consumed_at_packing"])
    for key in ("picked", "uncovered", "bridge", "historical"):
        require(controls[key] == sum(r[key] for r in lines))
    return dict(lots=lots, unmatched=sorted(unmatched, key=lambda r: (r["kind"], r["source"])), controls=controls)
