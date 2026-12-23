"""Reconcile net movement between two independently validated opening plans."""

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from asking_prices import compare_asks
from deletion_trace import attach_deletion_evidence
from effects import ACKS, QUEUE, STEPS
from figure_custody import figure_custody
from history import CACHE
from opening import opening_plan
from packing_history import packing_history
from snapshot import RESTORED, decode, encode, identity
from values import require


_DISPATCH = ("action", "target", "state", "attempts", "has_remote_result", "has_completion_time")
_OPERATION_FIELDS = {
    QUEUE: ("queued_action", "has_dispatch_attempt", "attempt_remote_lot", *_DISPATCH),
    STEPS: ("operation", *_DISPATCH),
    ACKS: ("queue", "target", "origin", "has_local_snapshot", "has_remote_snapshot"),
}
PRESENCE_STREAMS = (*_OPERATION_FIELDS, "inventory_items", "listing_bindings")

# Stock and catalog exceptions that undermine the identity of a specific
# draw. A depleted primary bin, price issue or competing hold stays visible
# in the opening without changing an otherwise supported packing movement.
_PACKING_IDENTITY_BLOCKERS = {
    "ambiguous_condition", "missing_part_identity", "unknown_set_completeness", "duplicate_remote_binding",
    "unresolved_part_number", "unresolved_stock_color", "unresolved_catalog_number", "catalog_mapping_required",
    "duplicate_location_code", "invalid_location_ancestry", "orphan_placement", "unavailable_location",
    "missing_location_code", "duplicate_placement",
}


def _facts(plan):
    result = defaultdict(dict)
    for row in plan["sources"]:
        fact = row.get("fact")
        require(isinstance(fact, dict) and fact.get("source") == row["source"])
        if row["stream"] == "inventory_items":
            require({"bl_inventory_id", "quantity", "date_added"} <= fact.keys())
            require(isinstance(fact.get("money"), dict) and
                    {"cost_per_unit", "cost_currency", "price_paid", "price_currency", "price_source"}
                    <= fact["money"].keys())
        elif row["stream"] in _OPERATION_FIELDS:
            require(fact.get("stream") == row["stream"])
        result[row["stream"]][row["source"]] = fact
    # Never turn missing normalized rows into apparent changes in presence.
    manifest = plan["runs"][0]["evidence"]["manifest"]
    for stream in (*_OPERATION_FIELDS, "inventory_items"):
        require(len(result.get(stream, {})) == manifest.get(stream, {}).get("count", 0))
    return result


def _movement(before, after, deductions, allocations, *, placements, changed, uncertain):
    """Keep signed residuals separate. Absence is distinct from a recorded zero."""
    def observation(row):
        if row is None:
            return None
        fields = ("quantity", "lot", "location") if placements else ("quantity",)
        return {field: row[field] for field in fields}

    rows = []
    for key in sorted(before.keys() | after.keys() | deductions.keys()):
        old, new = before.get(key), after.get(key)
        difference = (new["quantity"] if new else 0) - (old["quantity"] if old else 0) + deductions[key]
        if difference == 0:
            continue
        observed = [r for r in (old, new) if r]
        lots = {r["lot"] for r in observed} if placements else {key}
        flags = []
        if placements and key in changed["inventory_locations"]:
            flags.append("placement_changed")
        if placements and any(r["location"] in changed["locations"] for r in observed):
            flags.append("location_changed")
        if lots.intersection(changed["inventory_items"]):
            flags.append("lot_changed")
        if lots.intersection(uncertain):
            flags.append("listing_uncertain")
        evidence = sorted(allocations.get(key, []), key=lambda row: row["allocation"])
        require(sum(row["quantity"] for row in evidence) == deductions[key])
        rows.append(dict(source=key, before=observation(old), after=observation(new),
                         identity_review=flags, new_packed_units=deductions[key],
                         allocations=evidence, difference=difference))
    totals = dict(before=sum(r["quantity"] for r in before.values()),
                  after=sum(r["quantity"] for r in after.values()),
                  new_packed_units=sum(deductions.values()),
                  excess=sum(max(0, r["difference"]) for r in rows),
                  short=sum(max(0, -r["difference"]) for r in rows),
                  unresolved_keys=len(rows))
    require(totals["after"] - totals["before"] + totals["new_packed_units"] == totals["excess"] - totals["short"])
    return totals, rows


def _changes(before, after):
    result = {}
    for name in sorted(before.keys() | after.keys()):
        old, new = before[name], after[name]
        shared = old.keys() & new.keys()
        result[name] = dict(retained=len(shared), added=len(new.keys() - old.keys()),
                            removed=len(old.keys() - new.keys()),
                            changed=sum(encode(old[k]) != encode(new[k]) for k in shared))
    return result


def _operation_observation(fact, names, identify):
    # Invalid references and counters can be absent in a fenced projection.
    # Preserve the unknowns while requiring the source's observation flags.
    optional = {"target", "operation", "queue", "attempts", "attempt_remote_lot", "conflicting_action"}
    require(all(name in fact or name in optional for name in names))
    result = {name: fact.get(name) for name in names}
    if result.get("attempt_remote_lot") is not None:
        result["attempt_remote_lot"] = identify(CACHE, int(result["attempt_remote_lot"]))
    return result


def _operation_evidence_changes(before, after, identify):
    # Compare only evidence on the retained record. Adding another request can
    # change same_target_actions and the disposition of an unchanged sibling.
    changes = []
    for stream, names in _OPERATION_FIELDS.items():
        for key in sorted(before[stream].keys() & after[stream].keys()):
            fields_to_compare = names
            if stream == QUEUE and any("conflicting_action" in side[stream][key] for side in (before, after)):
                fields_to_compare = (*names, "conflicting_action")
            old, new = (_operation_observation(side[stream][key], fields_to_compare, identify)
                        for side in (before, after))
            changed = [name for name in fields_to_compare if old[name] != new[name]]
            if changed:
                changes.append(dict(stream=stream, source=key, changed_fields=changed, before=old, after=new))
    return changes


def _lot_evidence(lot):
    money = lot["money"]
    return dict(quantity=lot["quantity"], date_added=lot["date_added"],
                cost_per_unit=money["cost_per_unit"], cost_currency=money["cost_currency"],
                price_paid=money["price_paid"], price_currency=money["price_currency"],
                price_source=money["price_source"])


def _lot_evidence_changes(before, after, rebound):
    # Compare the validated values, but keep the original decimal and timestamp
    # spellings in the evidence. Only price_paid carries a currency in V1.
    def comparable(value, parse):
        return None if value is None else parse(value)

    fields = dict(cost_per_unit=Decimal, price_paid=Decimal, price_currency=str,
                  price_source=str, date_added=datetime.fromisoformat)
    changes = []
    for key in sorted(before.keys() & after.keys()):
        old, new = _lot_evidence(before[key]), _lot_evidence(after[key])
        changed = [name for name, parse in fields.items()
                   if comparable(old[name], parse) != comparable(new[name], parse)]
        if changed or key in rebound:
            changes.append(dict(lot=key, changed_fields=changed, before=old, after=new,
                                identity_changed=key in rebound or "date_added" in changed))
    return changes


def _listing_groups(lots):
    bindings = defaultdict(set)
    for key, row in lots.items():
        if row["bl_inventory_id"] is not None:
            bindings[row["bl_inventory_id"]].add(key)
    return bindings


def _owners(lots, keys):
    return [dict(lot=key, **_lot_evidence(lots[key])) for key in sorted(keys)]


def _listing_bindings(before, after, old, new, identify):
    # A reload may replace every local key. Keep both sets, including duplicate
    # bindings, without carrying a cost or a claim from one lot to another.
    # Only later owners can supply a new packing deduction. For review,
    # identify affected sources on both sides, including a disappeared key.
    prior = {key for keys in old.values() if len(keys) > 1 for key in keys}
    uncertain = {key for keys in new.values() if len(keys) > 1 for key in keys}
    changes = []
    for remote in old.keys() & new.keys():
        if old[remote] != new[remote]:
            prior.update(old[remote])
            uncertain.update(new[remote])
            changes.append(dict(listing=identify(CACHE, int(remote)),
                                before=_owners(before, old[remote]),
                                after=_owners(after, new[remote])))
    return sorted(changes, key=lambda row: row["listing"]), uncertain, prior | uncertain


def _presence(before, after, old_bindings, new_bindings, identify):
    # Listing numbers group local owners independently of any optional store
    # cache. Never pair one missing key with a different newly observed key.
    rows, counts = [], {}
    for stream in PRESENCE_STREAMS:
        old, new = (old_bindings, new_bindings) if stream == "listing_bindings" else (before[stream], after[stream])
        shared = len(old.keys() & new.keys())
        counts[stream] = dict(added=len(new) - shared, removed=len(old) - shared)
        for key in old.keys() ^ new.keys():
            added = key in new
            source = key
            fact = new[key] if added else old[key]
            if stream == "listing_bindings":
                source = identify(CACHE, int(key))
                observation = _owners((after if added else before)["inventory_items"], fact)
            elif stream == "inventory_items":
                remote = fact["bl_inventory_id"]
                listing = identify(CACHE, int(remote)) if remote is not None else None
                observation = dict(**_lot_evidence(fact), listing=listing)
            else:
                names = _OPERATION_FIELDS[stream]
                if stream == QUEUE and "conflicting_action" in fact:
                    names = (*names, "conflicting_action")
                observation = _operation_observation(fact, names, identify)
            rows.append(dict(stream=stream, source=source, side="later" if added else "earlier",
                             transition="added" if added else "removed",
                             before=None if added else observation, after=observation if added else None))
    rows.sort(key=lambda row: (row["stream"], row["source"]))
    return dict(rows=rows, controls=dict(total=len(rows), streams=counts))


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
    added = facts["inventory_items"][line["lot"]]["date_added"]
    if added is None or datetime.fromisoformat(added) > datetime.fromisoformat(order["packed_at"]):
        return "unverified_packing_time"


def _packing_window(order, first, second):
    # The two captures are instants. V1's wall clocks have no known zone.
    # Exclude a packing time only if no possible instant falls in (first, second].
    # A delayed import may legitimately carry an older order date.
    packed = datetime.fromisoformat(order["packed_at"])
    earliest = timezone(timedelta(hours=14))
    if packed.replace(tzinfo=timezone(timedelta(hours=-12))) <= first:
        return "packed_by_earlier_capture"
    if packed.replace(tzinfo=earliest) > second:
        return "packed_after_later_capture"
    if order["shipped_at"]:
        shipped = datetime.fromisoformat(order["shipped_at"])
        if shipped.replace(tzinfo=earliest) > second:
            return "shipment_after_capture"
        # At any common offset the elapsed wall time stays the same. Equality
        # would put packing at or before the exclusive lower bound.
        if shipped - packed >= second - first:
            return "packing_and_shipment_span_window"


def _ambiguous_lines(before, after, candidates):
    # An order or remote line moved to a different local key cannot establish
    # continuity. V1 sometimes lacks a remote line number, so check the
    # order/listing pair independently, including both sides of a duplicate.
    order_keys = {after["order_items"][key]["order"] for key in candidates}
    orders = {after["orders"][key]["remote"]: set() for key in order_keys}
    lines, listings = defaultdict(set), defaultdict(set)
    for facts in (before, after):
        for key, order in facts["orders"].items():
            if order["remote"] in orders:
                orders[order["remote"]].add(key)
        for key, line in facts["order_items"].items():
            if line["order"] not in order_keys:
                continue
            if line["remote"] is not None:
                lines[line["order"], line["remote"]].add(key)
            if line["remote_lot"] is not None:
                listings[line["order"], line["remote_lot"]].add(key)
    ambiguous = {}
    for key in candidates:
        line = after["order_items"][key]
        order = after["orders"][line["order"]]
        if len(orders[order["remote"]]) > 1:
            ambiguous[key] = "ambiguous_remote_order"
        elif line["remote"] is not None and len(lines[line["order"], line["remote"]]) > 1:
            ambiguous[key] = "duplicate_remote_line"
        elif line["remote_lot"] is None:
            ambiguous[key] = "missing_line_listing"
        elif len(listings[line["order"], line["remote_lot"]]) > 1:
            ambiguous[key] = "ambiguous_order_listing"
    return ambiguous


def _consumption(before, after, changed, uncertain, issues, *, captures, identity_holds, details):
    prior = before["order_item_allocations"]
    by_lot, by_place = Counter(), Counter()
    lot_evidence, place_evidence = defaultdict(list), defaultdict(list)
    earlier, later = {}, {}
    previously_consumed = set()
    for key, old in prior.items():
        if old["consumed"] is not None:
            previously_consumed.add(old["line"])
            reason = _dispute(before, old)
            if reason:
                earlier[key] = reason
    candidates = defaultdict(list)
    closed = {o["remote"] for o in before["orders"].values() if o["disposition"] != "open"}
    disputed = set()
    other_claims = {r["line"] for r in after["order_item_shortages"].values()}
    for key, row in after["order_item_allocations"].items():
        old = prior.get(key)
        prior_pack = old and old["consumed"] is not None
        if prior_pack and old != row:
            issues["changed_consumption"] += 1
        if row["consumed"] is None:
            other_claims.add(row["line"])
            continue
        reason = _dispute(after, row)
        if reason:
            later[key] = reason
            disputed.add(row["line"])
            continue
        # A parcel already deducted at packing contributes zero when it ships.
        if prior_pack:
            # A reused allocation key also compromises its new line.
            previously_consumed.add(row["line"])
            continue
        line = after["order_items"][row["line"]]
        place = after["inventory_locations"][row["placement"]]
        previous = before["orders"].get(line["order"])
        order = after["orders"][line["order"]]
        if (previous and previous["disposition"] != "open") or order["remote"] in closed:
            # Later allocations on a previously packed or closed order may
            # merely fill gaps in the history of an earlier deduction.
            later[key] = "prior_order_not_open"
            continue
        timing = _packing_window(order, *captures)
        if timing:
            later[key] = "unverified_packing_time"
            details[key] = timing
            continue
        location = after["locations"][place["location"]]
        hold = (identity_holds.get(line["lot"]) or identity_holds.get(place["location"])
                or identity_holds.get(row["placement"]))
        if (hold or (old and old["released"] is not None) or line["lot"] in uncertain
                or location["archived"] or not location["code"]
                or key in changed["order_item_allocations"] or row["line"] in changed["order_items"]
                or row["placement"] in changed["inventory_locations"] or place["location"] in changed["locations"]
                or line["order"] in changed["orders"] or line["lot"] in changed["inventory_items"]):
            later[key] = "unresolved_consumption"
            details[key] = hold or "unverified_allocation_identity"
            disputed.add(row["line"])
            continue
        candidates[row["line"]].append(row)

    # Verify the whole line before crediting any part of a split, including
    # repeat draws from one bin.
    ambiguous = _ambiguous_lines(before, after, candidates) if candidates else {}
    for line_id, draws in candidates.items():
        line = after["order_items"][line_id]
        total = sum(row["packed"] for row in draws)
        detail = ambiguous.get(line_id)
        if line_id in disputed:
            detail = "disputed_sibling"
        elif line_id in previously_consumed:
            detail = "previously_consumed_line"
        elif line_id in other_claims:
            detail = "other_line_claims"
        elif line["reserved"] or not line["quantity"] == line["picked"] == line["packed"] == total:
            detail = "line_totals_disagree"
        for row in draws:
            key, placement = row["source"], row["placement"]
            if detail:
                later[key] = "unresolved_consumption"
                details[key] = detail
                continue
            by_lot[line["lot"]] += row["packed"]
            by_place[placement] += row["packed"]
            evidence = dict(allocation=key, order=line["order"], line=line_id,
                            placement=placement, quantity=row["packed"])
            lot_evidence[line["lot"]].append(evidence)
            place_evidence[placement].append(evidence)
    return by_lot, by_place, lot_evidence, place_evidence, earlier, later


def _archive_changes(earlier, later, left, right):
    """Validated capture bytes only. Do not copy fingerprints into the operator report."""
    first, second = (decode(data)["archive_roots"] for data in (earlier, later))
    require(first.keys() == second.keys())
    changes = []
    for name in sorted(first):
        if first[name] == second[name]:
            continue
        before, after = (side["manifest"][name] for side in (left, right))
        disposition = before["disposition"]
        require(disposition == after["disposition"])
        if disposition == "stage":
            kind = "projected" if before["checksum"] != after["checksum"] else "outside_projection"
        else:
            kind = disposition
        changes.append(dict(stream=name, kind=kind, before=before["count"], after=after["count"]))
    return dict(tables=len(first), changed=changes)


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
    first_at, second_at = (datetime.fromisoformat(h["captured_at"]) for h in (left, right))
    require(first_at < second_at)

    before, after = _facts(first), _facts(second)
    streams = _changes(before, after)
    changed = _rebindings(before, after)
    issues = Counter()
    extra = {}
    if left["format"] == RESTORED:
        archive = _archive_changes(earlier, later, left, right)
        extra["archive_inventory"] = archive
        issues.update("changed_" + row["kind"] + "_tables" for row in archive["changed"]
                      if row["kind"] in ("outside_projection", "archive", "decision"))
    old_lots, new_lots = before["inventory_items"], after["inventory_items"]
    identify = identity(left["installation"])
    operations = _operation_evidence_changes(before, after, identify)
    for row in operations:
        issues["changed_" + row["stream"]] += 1
    old_bindings, new_bindings = _listing_groups(old_lots), _listing_groups(new_lots)
    bindings, uncertain, review_lots = _listing_bindings(old_lots, new_lots, old_bindings, new_bindings, identify)
    presence = _presence(before, after, old_bindings, new_bindings, identify)
    if presence["rows"]:
        extra["presence"] = presence
    if bindings:
        issues["changed_listing_bindings"] = len(bindings)
    evidence = _lot_evidence_changes(old_lots, new_lots, changed["inventory_items"])
    for row in evidence:
        issues.update("changed_" + field for field in row["changed_fields"])
        # A new creation timestamp can mean the local key was reused even
        # when the catalog identity and listing still match.
        if "date_added" in row["changed_fields"]:
            changed["inventory_items"].add(row["lot"])
    if left.get("workstations", {}).get("roster_sha256") != right.get("workstations", {}).get("roster_sha256"):
        issues["client_scope_changed"] = 1
    for name, rows in changed.items():
        if rows:
            issues["rebound_" + name] = len(rows)
    removed = sum(r["removed"] for r in streams.values())
    if removed:
        issues["removed_sources"] = removed
    identity_holds = {}
    for side, header in zip(("earlier", "later"), headers):
        if header["exceptions"]:
            issues[side + "_exceptions"] = len(header["exceptions"])
            for issue in header["exceptions"]:
                if issue["reason"] in _PACKING_IDENTITY_BLOCKERS:
                    identity_holds.setdefault(issue["source"], side + "_" + issue["reason"])
        if header["fenced_lines"]:
            issues[side + "_fenced_lines"] = header["fenced_lines"]
    details = {}
    lots, places, lot_evidence, place_evidence, prior, current = _consumption(
        before, after, changed, uncertain, issues, captures=(first_at, second_at),
        identity_holds=identity_holds, details=details)
    # Residual rows disappear when a bin balances. Keep one private reference
    # per deduction even in that case, without summing both accounting levels.
    if lot_evidence:
        credits = [dict(row, lot=lot) for lot, rows in lot_evidence.items() for row in rows]
        by_key = {r["allocation"]: r for r in credits}
        require(len(by_key) == len(credits) == sum(map(len, place_evidence.values())))
        for placement, rows in place_evidence.items():
            require(sum(r["quantity"] for r in rows) == places[placement])
            for row in rows:
                linked = by_key.pop(row["allocation"], None)
                require(row["placement"] == placement and
                        linked == dict(row, lot=after["inventory_locations"][placement]["lot"]))
        require(not by_key)
        extra["packing_deductions"] = sorted(
            credits, key=lambda r: (r["order"], r["line"], r["placement"], r["allocation"]))
    # Classify only after the strict movement calculation. Historical evidence
    # cannot justify a new deduction or change the opening facts.
    packing = packing_history((first, second), (before, after), (prior, current), identify, details)
    attach_deletion_evidence(packing, first, second)
    corroborated = {r["source"] for r in packing["rows"] if r["classification"] == "corroborated_minifig_color"}
    require(all(prior.get(k) == current.get(k) == "unresolved_consumption" for k in corroborated))
    issues.update("earlier_" + reason for key, reason in prior.items() if key not in corroborated)
    issues.update(reason for key, reason in current.items() if key not in corroborated)
    stock, lot_rows = _movement(old_lots, new_lots, lots, lot_evidence,
                                placements=False, changed=changed, uncertain=review_lots)
    bins, place_rows = _movement(before["inventory_locations"], after["inventory_locations"], places,
                                 place_evidence, placements=True, changed=changed, uncertain=review_lots)
    for name, totals in (("lots", stock), ("placements", bins)):
        if totals["unresolved_keys"]:
            issues["unexplained_" + name] = totals["unresolved_keys"]
    asks = compare_asks(before, after, changed["inventory_items"], first_at, second_at)
    if asks["controls"]["review_lots"]:
        issues["asking_prices"] = asks["controls"]["review_lots"]
    figures = figure_custody((earlier, later), (before, after), identify, first_at, changed["inventory_items"])
    if figures["controls"]["review_figures"]:
        issues["figure_custody"] = figures["controls"]["review_figures"]
    return dict(**extra, mode="net_stock_comparison", publish_allowed=False, promotion_allowed=False,
                inputs=[h["input_sha256"] for h in headers], plans=[h["plan_sha256"] for h in headers],
                movement_trace=dict(lots=lot_rows, placements=place_rows), streams=streams,
                lots=stock, placements=bins, lot_evidence_changes=evidence,
                listing_binding_changes=bindings, operation_evidence_changes=operations,
                packing_history=packing, figure_custody=figures, asking_prices=asks, review=dict(issues))
