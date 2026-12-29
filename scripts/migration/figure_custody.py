"""Compare pending figures as individual historical records. No stock authority."""

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

from effects import RECEIPTS
from snapshot import decode


FIGURES = "pending_minifigures"


def _conflicts(*captures):
    # A receipt may cover many intake units. Only the (receipt, index)
    # pair is exclusive. A completion receipt belongs to one figure only.
    intakes, units, completions = (defaultdict(set) for _ in range(3))
    for figures in captures:
        for key, row in figures.items():
            intakes[row["intake"]].add(key)
            units[row["intake"], row["unit"]].add(key)
            if row["completion"]:
                completions[row["completion"]].add(key)
    conflicts = defaultdict(set)
    for groups, reason in ((units, "shared_intake_unit"), (completions, "shared_completion_receipt")):
        for keys in groups.values():
            if len(keys) > 1:
                for key in keys:
                    conflicts[key].add(reason)
    for receipt in intakes.keys() & completions.keys():
        for key in intakes[receipt] | completions[receipt]:
            conflicts[key].add("receipt_role_conflict")
    return conflicts


def _receipt(role, row, receipts, reasons):
    key = row[role]
    if key is None:
        return None
    evidence = receipts.get(key)
    if evidence is None:
        reasons.add("missing_" + role + "_receipt")
    elif evidence["disposition"] == "fenced":
        reasons.add("fenced_" + role + "_receipt")
    return evidence


def _catalog(number, matches, reasons):
    if not matches:
        reasons.add("missing_catalog")
    elif len(matches) > 1:
        reasons.add("ambiguous_catalog")
        if len({match["number"] for match in matches}) > 1:
            reasons.add("catalog_case_collision")
    elif matches[0]["number"] != number:
        reasons.add("catalog_case_mismatch")
    else:
        return matches[0]["source"]


def _completion(row, captured, lots, candidates, reasons):
    if not row["completion"]:
        reasons.add("verify_awaiting_parts_custody")
        return
    completed = datetime.fromisoformat(row["completed_at"])
    if completed > captured:
        reasons.add("completion_after_capture")
    # A deleted inventory link leaves the original key as historical
    # evidence. Never reconnect it to a similar lot, even at the same key.
    if row["lot"] is None:
        reasons.add("unlinked_destination")
    else:
        if row["lot"] != row["original"]:
            reasons.add("destination_differs_from_original")
        if row["lot"] not in lots:
            reasons.add("missing_destination")
        else:
            if row["lot"] not in candidates:
                reasons.add("destination_identity_mismatch")
            # V1 recorded lot creation in local wall time. A later date is
            # conclusive only if the earliest possible instant is too late.
            added = lots[row["lot"]]["date_added"]
            if not added:
                reasons.add("missing_destination_creation_time")
            elif datetime.fromisoformat(added).replace(tzinfo=timezone(timedelta(hours=14))) > completed:
                reasons.add("destination_created_after_completion")


def _observations(data, facts, identify):
    figures = facts[FIGURES]
    if not figures:
        return {}
    # Both byte strings have already passed opening_plan. Its effect facts
    # retain the fence but omit which of the two payload flags was absent.
    bundle = decode(data)
    captured = datetime.fromisoformat(bundle["captured_at"])
    receipts = {}
    for raw in bundle["sources"][RECEIPTS]["rows"]:
        key = identify(RECEIPTS, raw["request_id"])
        receipts[key] = dict(disposition=facts[RECEIPTS][key]["disposition"],
                             has_request_payload=raw["has_request_payload"],
                             has_response_payload=raw["has_response_payload"])
    catalog, inventory = defaultdict(list), defaultdict(list)
    numbers = {row["number"].casefold() for row in figures.values()}
    for key, item in sorted(facts["minifigs"].items()):
        number = item["minifig_num"]
        if number.casefold() in numbers:
            catalog[number.casefold()].append(dict(source=key, number=identify("figure_number", number)))
    for key, lot in sorted(facts["inventory_items"].items()):
        if lot["item_type"] == "MINIFIG":
            inventory[lot["item_no"], lot["condition"]].append(key)

    observations = {}
    conflicts = _conflicts(figures)
    for key, row in figures.items():
        reasons = conflicts[key]
        number = identify("figure_number", row["number"])
        matches = catalog[row["number"].casefold()]
        candidates = inventory[row["number"], row["condition"]]
        match = _catalog(number, matches, reasons)
        intake = _receipt("intake", row, receipts, reasons)
        completion = _receipt("completion", row, receipts, reasons)
        _completion(row, captured, facts["inventory_items"], candidates, reasons)
        observations[key] = dict(
            disposition=row["disposition"], number=number, condition=identify("figure_condition", row["condition"]),
            catalog=match, catalog_candidates=matches, inventory_candidates=candidates,
            intake=row["intake"], unit=identify("figure_unit_index", row["unit"]), intake_receipt=intake,
            completion=row["completion"], completion_receipt=completion,
            original=row["original"], lot=row["lot"], reasons=sorted(reasons),
        )
    return observations


def _transition(old, new, changes):
    if old is None or new is None:
        return "added" if new else "removed"
    if changes.intersection(("intake", "unit", "number", "condition", "catalog", "catalog_candidates")):
        return "changed_identity"
    if not old["completion"]:
        return "held_to_completed" if new["completion"] else "unchanged_hold"
    if not new["completion"]:
        return "completion_reversed"
    if changes.intersection(("completion", "completion_receipt", "completion_time", "original", "lot",
                             "destination_identity")):
        return "changed_completion"
    return "unchanged_completion"


def _totals(observations):
    figures = observations.values()
    held = sum(r["disposition"] == "held_for_repair" for r in figures)
    return dict(figures=len(figures), awaiting_parts=held, completed=len(figures) - held,
                with_inventory_candidates=sum(bool(r["inventory_candidates"]) for r in figures),
                reason_counts=dict(Counter(reason for r in figures for reason in r["reasons"])))


def figure_custody(inputs, facts, identify, earlier_capture, rebound_lots):
    """One comparison per pending key, including keys present on only one side."""
    earlier, later = (_observations(data, side, identify) for data, side in zip(inputs, facts))
    before, after = (side[FIGURES] for side in facts)
    # Also catch an exclusive reference moving to a different pending ID
    # across captures, even when neither capture contains a duplicate.
    conflicts = _conflicts(before, after)
    rows = []
    for key in sorted(earlier.keys() | later.keys()):
        old, new = earlier.get(key), later.get(key)
        reasons = conflicts[key]
        changes = set()
        for side in (old, new):
            if side:
                reasons.update(side["reasons"])
                if rebound_lots.intersection((side["lot"], side["original"])):
                    reasons.add("rebound_destination")
        if old and new:
            changes.update(field for field in old if field != "reasons" and old[field] != new[field])
            if "rebound_destination" in reasons:
                changes.add("destination_identity")
        if new and new["completion"]:
            completed = datetime.fromisoformat(after[key]["completed_at"])
            if old and old["completion"]:
                if completed != datetime.fromisoformat(before[key]["completed_at"]):
                    changes.add("completion_time")
            elif completed <= earlier_capture:
                reasons.add("completion_by_earlier_capture")
        transition = _transition(old, new, changes)
        if transition not in ("unchanged_hold", "unchanged_completion"):
            reasons.add(transition)
        if changes and transition == "unchanged_completion":
            reasons.add("changed_supporting_evidence")
        rows.append(dict(source=key, earlier=old, later=new, transition=transition,
                         changed_fields=sorted(changes), reasons=sorted(reasons)))
    controls = dict(earlier=_totals(earlier), later=_totals(later),
                    transitions=dict(Counter(row["transition"] for row in rows)),
                    changed_fields=dict(Counter(field for row in rows for field in row["changed_fields"])),
                    reason_counts=dict(Counter(reason for row in rows for reason in row["reasons"])),
                    review_figures=sum(bool(row["reasons"]) for row in rows))
    return dict(rows=rows, controls=controls, posting_allowed=False, replay_allowed=False, custody_verified=False)
