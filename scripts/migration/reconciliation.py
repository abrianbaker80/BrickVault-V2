"""Aggregate two offline openings for operator review. Never authorize cutover."""

from collections import Counter, defaultdict
from hashlib import sha256

import effects
import pending
from deletion_trace import trace
from delta import PRESENCE_STREAMS, compare_snapshots
from exposure import exposure_report
from opening import opening_plan, receipt
from purchases import purchase_report
from snapshot import encode
from values import require


def _effects(plan, manifest):
    # Include processing history as well as the dispatch queue and client
    # journals. An absent optional source gives no count, even of zero.
    counts = {name: Counter() for name in (*effects.FIELDS, *pending.FIELDS)}
    for row in plan["sources"]:
        name = row["stream"]
        if name in counts:
            require(row["disposition"] in ("historical", "fenced"))
            counts[name][row["disposition"]] += 1
    result = {}
    for name, by_status in counts.items():
        if name not in manifest:
            require(not by_status)
            result[name] = None
        else:
            require(sum(by_status.values()) == manifest[name]["count"])
            result[name] = dict(historical=by_status["historical"], fenced=by_status["fenced"])
    return result


def _opening(data, options, expected, opening_cost=None):
    plan = opening_plan(data, **options)
    header, = plan["runs"]
    evidence = header["evidence"]
    require(header["input_sha256"] == expected)
    summary = receipt(plan)
    # A placement surplus on one lot cannot cover a missing bin on another.
    # Overplaced lots have no defensible split, so keep their whole balance
    # separate from units that simply have no placement.
    state = {lot["lot"]: lot["placement_state"] for lot in plan["lots"]}
    unresolved = Counter()
    for row in plan["positions"]:
        if row["placement"] is None:
            unresolved[state[row["lot"]]] += row["quantity"]
    stock = dict(summary["controls"], unlocated_units=unresolved["unlocated"],
                 overplaced_lot_units=unresolved["overplaced"])
    declared = {}
    if opening_cost is not None:
        from opening_costs import cost_report, cost_summary
        declared["opening_cost"] = cost_summary(cost_report(plan, opening_cost))
    return dict(**declared, input_sha256=expected, plan_sha256=summary["plan_sha256"],
                captured_at=evidence["captured_at"], format=evidence["format"],
                stock=stock, source_custody=header["controls"]["custody"], custody=summary["custody"],
                order_dispositions=dict(Counter(r["disposition"] for r in plan["orders"])),
                effects=_effects(plan, evidence["manifest"]), deletions=trace(plan)["controls"],
                fenced_lines=summary["fenced_lines"],
                exception_counts=summary["exception_counts"])


def _listing(data, options, expected):
    report = exposure_report(data, **options)
    require(report["input_sha256"] == expected)
    return dict(report["controls"], unmatched_listings=len(report["unmatched_listings"]),
                unmatched_claims=len(report["unmatched_claims"]),
                unresolved_lots=sum(r["remaining"] is None for r in report["lots"]),
                visibility_verified=False, live_quantity_verified=False)


def _side(data, options, expected, opening_cost=None):
    # Reconcile the same original bytes through each independent path. Keep
    # only the controls, never the per-listing, per-order or command evidence.
    result = _opening(data, options, expected, opening_cost)
    result["listing"] = _listing(data, options, expected)
    purchases = purchase_report(data, **options)
    require(purchases["input_sha256"] == expected and purchases["plan_sha256"] == result["plan_sha256"])
    result["purchases"] = dict(purchases["controls"], review=purchases["review"],
                               unexplained_amounts=sum("unexplained_amount" in r["reasons"]
                                                       for r in purchases["orders"]))
    return result


def _presence_controls(delta):
    # Recount the private rows. Only fixed stream names and totals belong in
    # the operator report. Listing bindings have their own grouped controls.
    counts = {name: dict(added=0, removed=0) for name in PRESENCE_STREAMS}
    seen = set()
    for row in delta.get("presence", {}).get("rows", []):
        name, transition = row["stream"], row["transition"]
        key = name, row["source"]
        require(name in counts and transition in counts[name] and key not in seen)
        seen.add(key)
        added = transition == "added"
        require(row["side"] == ("later" if added else "earlier"))
        require((row["before"] is None) == added and (row["after"] is None) != added)
        counts[name][transition] += 1
    for name, totals in counts.items():
        if name != "listing_bindings":
            stream = delta["streams"].get(name, {})
            require(all(n == stream.get(key, 0) for key, n in totals.items()))
    if "presence" in delta:
        controls = dict(total=len(seen), streams=counts)
        require(seen and controls == delta["presence"]["controls"])
        return controls


def reconciliation_report(earlier, later, *, earlier_options=None, later_options=None, opening_cost=None,
                          comparison=None):
    """Compare original snapshots under the existing per-capture evidence rules."""
    require(type(earlier) is bytes and type(later) is bytes)
    require(all(o is None or isinstance(o, dict) for o in (earlier_options, later_options)))
    delta = compare_snapshots(earlier, later, earlier_options=earlier_options, later_options=later_options)
    inputs = [sha256(data).hexdigest() for data in (earlier, later)]
    require(delta["inputs"] == inputs)
    # Regenerate from the original bytes. Never accept a saved comparison as
    # evidence for the quantities, order references or posting authority.
    canonical = (encode(delta) + "\n").encode("utf-8")
    require(comparison is None or (type(comparison) is bytes and comparison == canonical))
    first = _side(earlier, earlier_options or {}, inputs[0])
    second = _side(later, later_options or {}, inputs[1], opening_cost)
    require(delta.get("plans") == [first["plan_sha256"], second["plan_sha256"]])
    changes = {key: delta[key] for key in ("lots", "placements", "streams", "review")}
    presence = _presence_controls(delta)
    if presence is not None:
        changes["presence"] = presence
    controls = {}
    for name in ("lots", "placements"):
        rows, totals = delta["movement_trace"][name], delta[name]
        require(len(rows) == totals["unresolved_keys"])
        require(sum(max(0, row["difference"]) for row in rows) == totals["excess"])
        require(sum(max(0, -row["difference"]) for row in rows) == totals["short"])
        controls[name] = len(rows)
    changes["movement_trace"] = dict(**controls, comparison_sha256=sha256(canonical).hexdigest())
    credits = delta.get("packing_deductions", [])
    units = sum(r["quantity"] for r in credits)
    require(units == delta["lots"]["new_packed_units"] == delta["placements"]["new_packed_units"])
    if credits:
        require(len({r["allocation"] for r in credits}) == len(credits))
        positions = defaultdict(set)
        for row in credits:
            positions[row["line"]].add(row["placement"])
        changes["packing_deductions"] = dict(
            units=units, allocations=len(credits), orders=len({r["order"] for r in credits}),
            lines=len(positions), split_lines=sum(len(keys) > 1 for keys in positions.values()))
    if "archive_inventory" in delta:
        changes["archive_inventory"] = delta["archive_inventory"]
    changes["packing_history"] = delta["packing_history"]["controls"]
    changes["figure_custody"] = delta["figure_custody"]["controls"]
    changes["asking_prices"] = delta["asking_prices"]["controls"]
    for key in ("lot_evidence_changes", "listing_binding_changes", "operation_evidence_changes"):
        changes[key] = len(delta[key])
    return dict(mode="offline_reconciliation", review=True, opening_allowed=False, posting_allowed=False, replay_allowed=False,
                publish_allowed=False, promotion_allowed=False,
                outstanding_evidence=["physical_custody", "live_listings_and_orders", "operational_readback",
                                      "workstation_qualification", "writer_exclusion", "rollback",
                                      "exception_decisions", "cutover_authorization"],
                earlier=first, later=second, changes=changes)
