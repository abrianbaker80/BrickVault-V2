"""Compare private bin counts with the later sealed opening. No stock writes.

Use a trusted opening_plan, a verified release and one stationary stock window.
Witness identity, evidence provenance and the absence of movements throughout
that window are external checks. Never infer a count from a missing worksheet.
"""

from copy import deepcopy
from datetime import datetime
import re

from opening_custody import expected_custody
from snapshot import digest, encode
from values import integer, require, stamp, uuid_string


def _instant(value):
    try:
        return datetime.fromisoformat(stamp(value, aware=True))
    except ValueError:
        raise ValueError("invalid physical evidence time") from None


class _Scope:
    def __init__(self, plan, release):
        require(type(release) is str and re.fullmatch("[0-9a-f]{40}", release) and release != "0" * 40)
        self.release = release
        header, = plan["runs"]
        # Recheck the translator's seal without mutating the caller's plan.
        unsigned = header.copy()
        self.seal = unsigned.pop("plan_sha256")
        require(header["publish_allowed"] is False and self.seal == digest(dict(plan, runs=[unsigned])))
        evidence = header["evidence"]
        profiles = evidence.get("workstations", {}).get("profiles", [])
        self.start = max((_instant(p["after_at"]) for p in profiles), default=_instant(evidence["captured_at"]))
        self.lots = {}
        self.bins = {}
        self.placed = set()
        colors = {s["source"]: s["fact"]["color_name"] for s in plan["sources"] if s["stream"] == "colors"}
        issues = {e["source"] for e in header["exceptions"] if e["reason"] in
                  ("duplicate_location_code", "invalid_location_ancestry", "duplicate_placement")}
        for row in plan["sources"]:
            key, fact = row["source"], row["fact"]
            if row["stream"] == "inventory_items":
                identity = {k: fact[k] for k in ("item_type", "item_no", "condition", "color", "color_state",
                                                 "set_subcondition", "has_box", "has_instructions", "bl_inventory_id")}
                self.lots[key] = dict(identity, inventory_key=row["original_key"], color_name=colors.get(fact["color"]))
            elif row["stream"] == "locations" and not fact["archived"] and fact["code"] and key not in issues:
                self.bins[key] = fact["code"]
            elif row["stream"] == "inventory_locations" and fact["quantity"]:
                # Includes overplaced lots that have no attributable opening split.
                self.placed.add((fact["lot"], fact["location"]))
        self.targets = {p["position_id"]: p for p in plan["positions"]
                        if p["location_id"] in self.bins and p["placement"] not in issues}

    def template(self, lot, location_id, position_id):
        require(uuid_string(lot) in self.lots and uuid_string(location_id) in self.bins)
        if position_id is None:
            require((lot, location_id) not in self.placed)
        else:
            position = self.targets.get(uuid_string(position_id))
            require(position and (position["lot"], position["location_id"]) == (lot, location_id))
        return dict(release=self.release, plan_sha256=self.seal, lot=lot, position_id=position_id,
                    location_id=location_id, bin_code=self.bins[location_id], identity=self.lots[lot].copy(),
                    evidence_id=None, witness_id=None, observed_at=None, counted_units=None)


def physical_worksheet(plan, *, release):
    """Blind counts for identified placements only. Submit just the completed rows."""
    scope = _Scope(plan, release)
    rows = [scope.template(p["lot"], p["location_id"], key) for key, p in scope.targets.items()]
    return sorted(rows, key=lambda row: (row["bin_code"], row["lot"], row["position_id"]))


def physical_found(plan, lot, location_id, *, release):
    """Prepare a positive observation for a known lot found in an unexpected known bin."""
    return _Scope(plan, release).template(lot, location_id, None)


_SET_FIELDS = ("condition", "set_subcondition", "has_box", "has_instructions")
_SET_OUTCOMES = ("matched", "different", "unknown")


def set_inspection(observation):
    """Compare only witnessed details. A unit with a known difference cannot match even if other fields are unknown."""
    identity = observation["identity"]
    counted = integer(observation["counted_units"], 0)
    if identity["item_type"] != "SET" or not counted:
        require("inspected_sets" not in observation)
        return None

    entries = observation.get("inspected_sets", [])
    require(type(entries) is list)
    groups, seen = [], set()
    remaining = counted
    for entry in entries:
        require(type(entry) is dict and entry.keys() == {"units", *_SET_FIELDS})
        remaining -= integer(entry["units"])
        require(remaining >= 0)
        for field, codes in (("condition", ("N", "U")), ("set_subcondition", ("C", "B", "S"))):
            value = entry[field]
            require(value is None or (type(value) is str and value in codes))
        for field in ("has_box", "has_instructions"):
            require(entry[field] is None or type(entry[field]) is bool)
        key = tuple(entry[field] for field in _SET_FIELDS)
        require(key not in seen)
        seen.add(key)
        groups.append(dict(entry, uninspected=False))
    groups.sort(key=encode)
    if remaining:
        groups.append(dict.fromkeys(_SET_FIELDS) | dict(units=remaining, uninspected=True))

    # Legacy condition codes outside N/U are ambiguous, not witnessed differences.
    expected = {field: identity[field] for field in _SET_FIELDS}
    if expected["condition"] not in ("N", "U"):
        expected["condition"] = None
    totals = dict.fromkeys(_SET_OUTCOMES, 0)
    for group in groups:
        unknown = [k for k in _SET_FIELDS if expected[k] is None or group[k] is None]
        different = [k for k in _SET_FIELDS if k not in unknown and expected[k] != group[k]]
        outcome = "different" if different else "unknown" if unknown else "matched"
        group.update(outcome=outcome, different_fields=different, unknown_fields=unknown)
        totals[outcome] += group["units"]
    reasons = []
    if totals["different"]:
        reasons.append("set_contents_differ")
    if totals["unknown"]:
        reasons.append("set_contents_unknown")
    return dict(totals, groups=groups, reasons=reasons)


def set_checks(observations):
    """Keep set comparisons independent of quantity discrepancies, including unexpected placements."""
    reasons = {}
    totals = dict.fromkeys(_SET_OUTCOMES, 0)
    for row in observations:
        result = set_inspection(row)
        if result is not None:
            reasons[row["evidence_id"]] = result["reasons"]
            for key in totals:
                totals[key] += result[key]
    require(sum(totals.values()) == sum(row["counted_units"] for row in observations
                                        if row["identity"]["item_type"] == "SET"))
    return reasons, {"set_units_" + k: v for k, v in totals.items()}


def _read(scope, observations, end):
    require(type(observations) is list and scope.start <= end)
    counts, found, used = {}, {}, set()
    for row in observations:
        require(type(row) is dict and {"lot", "location_id", "position_id"} <= row.keys())
        key = row["position_id"]
        expected = scope.template(row["lot"], row["location_id"], key)
        if "inspected_sets" in row:
            expected["inspected_sets"] = row["inspected_sets"]
        require(row.keys() == expected.keys())
        # Rebuild the immutable fields. In particular True must not match 1
        # for a box or instructions marker.
        expected.update(evidence_id=uuid_string(row["evidence_id"]), witness_id=uuid_string(row["witness_id"]),
                        observed_at=row["observed_at"], counted_units=integer(row["counted_units"], int(key is None)))
        require(scope.start <= _instant(row["observed_at"]) <= end)
        require(type(row["identity"]) is dict and row["identity"].keys() == expected["identity"].keys())
        for field, value in expected["identity"].items():
            require(type(row["identity"][field]) is type(value))
        require(row == expected and row["evidence_id"] not in used)
        used.add(row["evidence_id"])
        if key is None:
            pair = (row["lot"], row["location_id"])
            require(pair not in found)
            found[pair] = expected
        else:
            require(key not in counts)
            counts[key] = expected
    return counts, [found[k] for k in sorted(found)]


def _compare(scope, position, count):
    key, units = position["position_id"], position["quantity"]
    issues = []
    if not position["placement"]:
        issues.append("unplaced")
    elif key not in scope.targets:
        issues.append("unverified_bin")
    elif count is None:
        issues.append("missing_count")
    if position["requires_review"]:
        issues.append("custody_review")
    if position["picked_units"]:
        issues.append("picked_custody")
    # A bin observation cannot locate a picked piece or resolve competing
    # claims. Keep the actual count but do not assert a loss or a surplus.
    observed = count["counted_units"] if count else None
    witnessed = short = extra = 0
    if not issues:
        witnessed = min(units, observed)
        short, extra = units - witnessed, observed - witnessed
        if short or extra:
            issues.append("shortage" if short else "excess")
    return dict(position_id=key, lot=position["lot"], location_id=position["location_id"],
                bin_code=scope.bins.get(position["location_id"]), placement=position["placement"],
                recorded_units=units, build_units=position["build_units"], customer_units=position["customer_units"],
                picked_units=position["picked_units"], counted_units=observed, witnessed_units=witnessed,
                unknown_units=units - witnessed - short, shortage_units=short, excess_units=extra,
                uncompared_units=(observed or 0) - witnessed - extra, outstanding=issues,
                evidence_id=count["evidence_id"] if count else None)


def physical_report(plan, observations, *, release, as_of):
    """Bind a partial count to one exact release and plan. Never net differences."""
    scope = _Scope(plan, release)
    counts, found = _read(scope, observations, _instant(as_of))
    custody = expected_custody(plan)
    positions = [_compare(scope, p, counts.get(p["position_id"])) for p in custody["positions"]]
    # Quantity reconciliation must not suppress a contents issue or vice versa.
    reasons, set_totals = set_checks(observations)
    for position in positions:
        position["outstanding"].extend(reasons.get(position["evidence_id"], []))
    claims = custody["assignments"]
    controls = {key: sum(row[key] for row in positions) for key in
                ("recorded_units", "witnessed_units", "unknown_units", "shortage_units", "excess_units",
                 "uncompared_units")}
    controls.update(set_totals)
    controls.update(positions=len(positions), counted_positions=len(counts), found_positions=len(found),
                    outstanding_positions=sum(bool(p["outstanding"]) for p in positions) + len(found),
                    mismatched_positions=sum(bool(p["shortage_units"] or p["excess_units"]) for p in positions)
                    + len(found),
                    counted_units=sum(r["counted_units"] for r in observations),
                    build_units=sum(c["quantity"] for c in claims if c["line_id"] is None),
                    customer_units=sum(c["quantity"] for c in claims if c["line_id"] is not None),
                    picked_units=sum(c["picked"] for c in claims),
                    unassigned_claim_units=sum(c["quantity"] for c in claims if c["position_id"] is None))
    controls["excess_units"] += sum(row["counted_units"] for row in found)
    original = plan["runs"][0]["controls"]
    require(controls["recorded_units"] == original["stock"]["recorded_units"] ==
            controls["witnessed_units"] + controls["unknown_units"] + controls["shortage_units"])
    require(controls["counted_units"] ==
            controls["witnessed_units"] + controls["excess_units"] + controls["uncompared_units"])
    require(controls["build_units"] == original["stock"]["active_build_units"] and
            controls["customer_units"] == original["custody"]["active_reservations"])
    return dict(mode="offline_physical_evidence", outcome="hold", opening_allowed=False, posting_allowed=False,
                replay_allowed=False, promotion_allowed=False, publish_allowed=False, cutover_allowed=False,
                release=release, plan_sha256=scope.seal, as_of=as_of,
                observations_sha256=digest(sorted(observations, key=lambda row: row["evidence_id"])),
                controls=controls, positions=positions, found=deepcopy(found))
