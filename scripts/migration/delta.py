"""Reconcile net movement between two independently validated opening plans."""

from collections import Counter, defaultdict
from datetime import datetime

from opening import opening_plan
from snapshot import encode
from values import require


def _facts(plan):
    result = defaultdict(dict)
    for row in plan["sources"]:
        result[row["stream"]][row["source"]] = row["fact"]
    return result


def _movement(before, after, deductions):
    # Positive and negative residuals never cancel across bins or lots.
    residuals = [after.get(key, {}).get("quantity", 0) - before.get(key, {}).get("quantity", 0)
                 + deductions[key] for key in before.keys() | after.keys() | deductions.keys()]
    return dict(before=sum(r["quantity"] for r in before.values()),
                after=sum(r["quantity"] for r in after.values()),
                new_packed_units=sum(deductions.values()),
                excess=sum(n for n in residuals if n > 0), short=sum(-n for n in residuals if n < 0),
                unresolved_keys=sum(n != 0 for n in residuals))


def _changes(before, after):
    result = {}
    for name in sorted(before.keys() | after.keys()):
        old, new = before[name], after[name]
        shared = old.keys() & new.keys()
        result[name] = dict(retained=len(shared), added=len(new.keys() - old.keys()),
                            removed=len(old.keys() - new.keys()),
                            changed=sum(encode(old[k]) != encode(new[k]) for k in shared))
    return result


def _rebindings(before, after):
    # A stable primary key alone cannot establish continuity of a sale or bin.
    fields = {
        "inventory_items": ("item_type", "item_no", "part", "color", "condition", "set_subcondition",
                            "has_box", "has_instructions", "bl_inventory_id"),
        "inventory_locations": ("lot", "location"),
        "locations": ("code", "parent"),
        "reserved_inventory": ("project", "lot", "placement", "part", "color"),
        "orders": ("remote", "direction"),
        "order_items": ("order", "lot", "remote", "remote_lot", "item_type", "item_no", "condition", "color"),
        "order_item_allocations": ("line", "placement"),
    }
    return {name: {key for key in before[name].keys() & after[name].keys()
                   if any(before[name][key][field] != after[name][key][field] for field in names)}
            for name, names in fields.items()}


def _same_lot(line, place, after):
    if not place or not line or line["lot"] != place["lot"] or place["location"] not in after["locations"]:
        return False
    lot = after["inventory_items"].get(line["lot"])
    if not lot or line["remote_lot"] is not None and line["remote_lot"] != lot["bl_inventory_id"]:
        return False
    return all(line[key] == lot[key] for key in ("item_type", "item_no", "color", "condition"))


def _packing_evidence(order, row):
    # The normal V1 packing transaction timestamps the allocation and order
    # together. A late reconciliation can preserve earlier dates. That case
    # needs review. These are local timestamps without a known UTC offset.
    if not order or not order["packed_at"]:
        return False
    packed = datetime.fromisoformat(order["packed_at"])
    if datetime.fromisoformat(order["ordered"]) > packed or datetime.fromisoformat(row["consumed"]) != packed:
        return False
    if order["disposition"] == "shipment_history":
        return order["shipped_at"] is not None and datetime.fromisoformat(order["shipped_at"]) >= packed
    return order["disposition"] == "packed_bridge" and order["shipped_at"] is None


def _dispute(facts, row):
    line = facts["order_items"].get(row["line"])
    order = facts["orders"].get(line["order"]) if line else None
    place = facts["inventory_locations"].get(row["placement"])
    if not _packing_evidence(order, row):
        return "unverified_packing_time"
    if (order["direction"] != "in" or row["released"] is not None or row["substitution"]
            or not row["packed"] == row["picked"] == row["reserved"] or not _same_lot(line, place, facts)):
        return "unresolved_consumption"


def _consumption(before, after, changed, issues):
    prior = before["order_item_allocations"]
    by_lot, by_place = Counter(), Counter()
    for old in prior.values():
        if old["consumed"] is not None:
            reason = _dispute(before, old)
            if reason:
                issues["earlier_" + reason] += 1
    for key, row in after["order_item_allocations"].items():
        old = prior.get(key)
        prior_pack = old and old["consumed"] is not None
        if prior_pack and old != row:
            issues["changed_consumption"] += 1
        if row["consumed"] is None:
            continue
        reason = _dispute(after, row)
        if reason:
            issues[reason] += 1
            continue
        # A parcel already deducted at packing contributes zero when it ships.
        if prior_pack:
            continue
        line = after["order_items"][row["line"]]
        place = after["inventory_locations"][row["placement"]]
        previous = before["orders"].get(line["order"])
        if previous and previous["disposition"] != "open":
            # Later allocations on a previously packed or closed order may
            # merely fill gaps in the history of an earlier deduction.
            issues["prior_order_not_open"] += 1
            continue
        if ((old and old["released"] is not None)
                or key in changed["order_item_allocations"] or row["line"] in changed["order_items"]
                or row["placement"] in changed["inventory_locations"] or place["location"] in changed["locations"]
                or line["order"] in changed["orders"] or line["lot"] in changed["inventory_items"]):
            issues["unresolved_consumption"] += 1
            continue
        by_lot[place["lot"]] += row["packed"]
        by_place[row["placement"]] += row["packed"]
    return by_lot, by_place


def compare_snapshots(earlier, later, *, earlier_options=None, later_options=None):
    """Accept original bytes only. Observations cannot authorize a handoff or a stock correction."""
    first = opening_plan(earlier, **(earlier_options or {}))
    second = opening_plan(later, **(later_options or {}))
    headers = [plan["runs"][0] for plan in (first, second)]
    left, right = [h["evidence"] for h in headers]
    for key in ("format", "installation", "schema_sha256", "migration_sha256", "importer"):
        require(left[key] == right[key])
    require(left.get("reference_sha256") == right.get("reference_sha256"))
    require(left.get("shipment_review_sha256") == right.get("shipment_review_sha256"))
    require(left["snapshot"] != right["snapshot"])
    require(datetime.fromisoformat(left["captured_at"]) < datetime.fromisoformat(right["captured_at"]))

    before, after = _facts(first), _facts(second)
    streams = _changes(before, after)
    changed = _rebindings(before, after)
    issues = Counter()
    if left.get("workstations", {}).get("roster_sha256") != right.get("workstations", {}).get("roster_sha256"):
        issues["client_scope_changed"] = 1
    for name, rows in changed.items():
        if rows:
            issues["rebound_" + name] = len(rows)
    removed = sum(r["removed"] for r in streams.values())
    if removed:
        issues["removed_sources"] = removed
    for side, header in zip(("earlier", "later"), headers):
        if header["exceptions"]:
            issues[side + "_exceptions"] = len(header["exceptions"])
        if header["fenced_lines"]:
            issues[side + "_fenced_lines"] = header["fenced_lines"]
    lots, places = _consumption(before, after, changed, issues)
    stock = _movement(before["inventory_items"], after["inventory_items"], lots)
    bins = _movement(before["inventory_locations"], after["inventory_locations"], places)
    for name, totals in (("lots", stock), ("placements", bins)):
        if totals["unresolved_keys"]:
            issues["unexplained_" + name] = totals["unresolved_keys"]
    return dict(mode="net_stock_comparison", publish_allowed=False, promotion_allowed=False,
                inputs=[h["input_sha256"] for h in headers], streams=streams,
                lots=stock, placements=bins, review=dict(issues))
