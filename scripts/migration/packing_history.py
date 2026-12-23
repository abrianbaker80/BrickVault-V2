"""Corroborate one V1 color convention on unchanged, already deducted history."""

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

from effects import QUEUE
from history import CACHE


def _holds(plan, facts, identify):
    # Opening line fences include duplicate order/line references and related
    # effects. Also follow exceptions from other streams targeting this stock.
    flags = defaultdict(set)
    for row in plan["lines"]:
        flags[row["line_id"]].update(row["reasons"])
    exceptions = defaultdict(set)
    for issue in plan["runs"][0]["exceptions"]:
        exceptions[issue["source"]].add(issue["reason"])
    for entry in plan["sources"]:
        key, fact = entry["source"], entry["fact"]
        if key in exceptions:
            flags[key].update(exceptions[key])
            for field in ("target", "queue", "order", "line", "lot", "original", "placement"):
                if fact.get(field):
                    flags[fact[field]].update(exceptions[key])
    # Follow each recorded listing independently of the local target. Read
    # the complete fences, including those inherited from an order or claim.
    for stream, field in ((QUEUE, "attempt_remote_lot"), ("order_items", "remote_lot")):
        for key, fact in facts[stream].items():
            remote = fact.get(field)
            if remote is not None and flags.get(key):
                flags[identify(CACHE, int(remote))].update(flags[key])
    return flags


def _check_shipment(order, row, lot, captured, reasons):
    if order.get("direction") != "in" or order.get("disposition") != "shipment_history":
        reasons.add("not_shipped_incoming")
    if not order.get("packed_at") or not order.get("shipped_at"):
        reasons.add("unverified_packing_time")
        return
    packed, shipped = (datetime.fromisoformat(order[field]) for field in ("packed_at", "shipped_at"))
    if not (datetime.fromisoformat(order["ordered"]) <= packed == datetime.fromisoformat(row["consumed"]) <= shipped):
        reasons.add("unverified_packing_time")
    # Local wall times have no recorded offset. Only reject a shipment
    # impossible by the capture even at the earliest possible instant.
    if shipped.replace(tzinfo=timezone(timedelta(hours=14))) > captured:
        reasons.add("shipment_after_capture")
    if not lot.get("date_added") or datetime.fromisoformat(lot["date_added"]) >= packed:
        reasons.add("unverified_lot_creation")


def _check_identity(line, lot, figures, reasons):
    if not lot:
        reasons.add("missing_lot")
        return None
    number = lot["item_no"]
    if not number or not line["item_no"]:
        reasons.add("missing_item_number")
        return None
    if line["item_no"] != number:
        same_casefold = line["item_no"].casefold() == number.casefold()
        reasons.add("item_number_case_mismatch" if same_casefold else "item_number_mismatch")
    if line["condition"] != lot["condition"]:
        reasons.add("condition_mismatch")
    if line["item_type"] != lot["item_type"]:
        reasons.add("item_type_mismatch")
    if line["item_type"] != "MINIFIG" or lot["item_type"] != "MINIFIG":
        return None
    candidates = figures[number.casefold()]
    if len(candidates) != 1:
        reasons.add("ambiguous_catalog" if candidates else "missing_catalog")
        return None
    figure, = candidates
    if figure["minifig_num"] != number:
        reasons.add("catalog_case_mismatch")
    return figure["source"]


def _check_listing(line, lot, listings, owners, identify, reasons):
    # V1 sometimes has no remote line ID. Require a unique order/listing
    # even when an explicit line ID exists. Opening fences cover duplicates.
    listing, current = line["remote_lot"], lot.get("bl_inventory_id")
    if listing is None:
        reasons.add("missing_line_listing")
    elif listings[line["order"], listing] != 1:
        reasons.add("ambiguous_order_listing")
    if current is None:
        reasons.add("missing_current_listing")
    elif owners[current] != 1:
        reasons.add("ambiguous_current_listing")
    if listing and current and listing != current:
        reasons.add("listing_mismatch")

    def opaque(value):
        return identify(CACHE, int(value)) if value is not None else None

    return opaque(listing), opaque(current)


def _color(line, lot, zero, local_zero, reasons):
    if lot and line["color"] == zero and lot["color"] is None:
        if local_zero:
            reasons.add("local_color_zero")
        return "order_zero_stock_absent"
    if lot and line["color"] == lot["color"]:
        return "equal"
    reasons.add("other_color_representation")
    return "other"


def _observations(plan, facts, disputes, keys, identify, details):
    if not keys:
        return {}
    captured = datetime.fromisoformat(plan["runs"][0]["evidence"]["captured_at"])
    flags = _holds(plan, facts, identify)
    zero = identify("colors", 0)
    local_zero = zero in facts["colors"] or any(r["color"] == zero for r in facts["color_mappings"].values())
    figures = defaultdict(list)
    for figure in facts["minifigs"].values():
        figures[figure["minifig_num"].casefold()].append(figure)
    owners = Counter(r["bl_inventory_id"] for r in facts["inventory_items"].values())
    listings = Counter((r["order"], r["remote_lot"]) for r in facts["order_items"].values())
    shortages = {r["line"] for r in facts["order_item_shortages"].values()}
    consumed, other_claims = Counter(), set()
    for claim in facts["order_item_allocations"].values():
        if claim["consumed"] is None:
            other_claims.add(claim["line"])
        else:
            consumed[claim["line"]] += claim["packed"]

    observations = {}
    for key in keys:
        row = facts["order_item_allocations"].get(key)
        if not row or row["consumed"] is None:
            continue
        line = facts["order_items"][row["line"]]
        order = facts["orders"].get(line["order"], {})
        lot = facts["inventory_items"].get(line["lot"], {})
        place = facts["inventory_locations"].get(row["placement"], {})
        location = facts["locations"].get(place.get("location"), {})
        reasons = set()
        _check_shipment(order, row, lot, captured, reasons)
        catalog = _check_identity(line, lot, figures, reasons)
        if (row["released"] or row["substitution"]
                or not 0 < row["reserved"] == row["picked"] == row["packed"]):
            reasons.add("allocation_conflict")
        if line["reserved"] or not line["quantity"] == line["picked"] == line["packed"] == consumed[row["line"]]:
            reasons.add("line_totals_disagree")
        if row["line"] in shortages or row["line"] in other_claims:
            reasons.add("other_line_claims")
        if not lot or place.get("lot") != line["lot"] or not location.get("code"):
            reasons.add("unverified_placement")
        if location.get("archived"):
            reasons.add("archived_location")

        listing, current = _check_listing(line, lot, listings, owners, identify, reasons)
        color = _color(line, lot, zero, local_zero, reasons)
        detail = dict(order=line["order"], line=row["line"], lot=line["lot"], placement=row["placement"],
                      location=place.get("location"), catalog=catalog, listing=listing, current_listing=current)
        holds = sorted({reason for ref in (key, *detail.values()) for reason in flags.get(ref, ())})
        if holds:
            reasons.add("independent_hold")
        dispute = disputes.get(key)
        if dispute != "unresolved_consumption":
            reasons.add(dispute or "not_disputed")
        if key in details:
            reasons.add(details[key])
        # Context such as a valid PART color is not itself an exception.
        # Only an exact MINIFIG catalog match and this color form qualify.
        if (catalog is None or color != "order_zero_stock_absent") and not reasons:
            reasons.add("outside_minifig_convention")
        observations[key] = dict(detail, units=row["packed"], color_representation=color, dispute=dispute,
                                 fences=holds, reasons=sorted(reasons))
    return observations


def _continuity(key, old, new, before, after):
    if not old or not new:
        return {"new_consumption" if new else "removed_consumption"}
    changes = set()
    if before["order_item_allocations"][key] != after["order_item_allocations"][key]:
        changes.add("changed_allocation")
    for name, stream in (("order", "orders"), ("line", "order_items"), ("lot", "inventory_items"),
                         ("placement", "inventory_locations"), ("location", "locations"), ("catalog", "minifigs")):
        ref = old[name]
        if ref != new[name] or before[stream].get(ref) != after[stream].get(ref):
            changes.add("changed_" + name)
    return changes


def _totals(rows, side):
    counts = [r[side]["units"] for r in rows if r[side] and r[side]["dispute"]]
    return dict(allocations=len(counts), units=sum(counts))


def packing_history(plans, facts, disputes, identify, new_details):
    """One evidence row per allocation disputed in either verified opening."""
    keys = sorted(disputes[0].keys() | disputes[1].keys())
    earlier, later = (_observations(plan, side, issues, keys, identify, details)
                      for plan, side, issues, details in zip(plans, facts, disputes, ({}, new_details)))
    rows, blocked = [], set()
    for key in keys:
        old, new = earlier.get(key), later.get(key)
        reasons = _continuity(key, old, new, *facts)
        lines = set()
        for detail in (old, new):
            if detail:
                lines.add(detail["line"])
                reasons.update(detail["reasons"])
        if reasons:
            blocked.update(lines)
        rows.append(dict(source=key, earlier=old, later=new, reasons=sorted(reasons)))

    # A split line must be corroborated as a whole. A new, deleted or
    # conflicting sibling invalidates the apparent match on every other bin.
    disputed, matched = [], []
    for row in rows:
        if not row["reasons"] and row["earlier"]["line"] in blocked:
            row["reasons"].append("disputed_sibling")
        if row["reasons"]:
            row["classification"] = "disputed"
            disputed.append(row)
        else:
            row["classification"] = "corroborated_minifig_color"
            matched.append(row)
    counts = Counter(reason for row in disputed for reason in row["reasons"])
    controls = dict(corroborated_minifig_color=_totals(matched, "earlier"),
                    disputed=dict(allocations=len(disputed), earlier=_totals(disputed, "earlier"),
                                  later=_totals(disputed, "later"), reason_counts=dict(counts)))
    return dict(rows=rows, controls=controls)
