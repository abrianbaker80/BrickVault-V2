"""Fictional proofs against the ordinary sealed ledger, never a production opening."""

from copy import deepcopy
from decimal import Decimal
from hashlib import sha256

from opening import opening_plan
from opening_cost_sql import verify_cost_positions
from opening_costs import OpeningDecision, cost_report, proposed_decision
from snapshot import digest
from values import require
from verify_postgres import expect_rejection


def verify_declared_cost(lab, db, data):
    """Verify both scopes and reject altered positions even with fresh summaries."""
    plan = opening_plan(data)
    for scope, units, amount in (("parts", 3, "0.009"), ("all_listed", 5, "0.015")):
        raw = proposed_decision(plan, scope=scope, unit_cost="0.003")
        decision = OpeningDecision(data=raw, expected_sha256=sha256(raw).hexdigest())
        report = cost_report(plan, decision)
        require(report["controls"]["declared_units"] == units)
        require(report["controls"]["declared_amount"] == amount)
        verify_cost_positions(lab, db, report, decision)

    # The all-listed fixture has a part split 2+1 across two locations
    # and two separate one-unit sets with unknown legacy costs.
    def reject(changed):
        changed["positions_sha256"] = digest(changed["positions"])
        entries = [row for row in changed["positions"] if row["basis"] == "owner_declared"]
        changed["controls"].update(declared_units=sum(row["quantity"] for row in entries),
                                   declared_amount=format(sum(Decimal(r["extended_cost"]) for r in entries), ".3f"))
        expect_rejection(lambda: verify_cost_positions(lab, db, changed, decision))

    swapped = deepcopy(report)
    left, right = [r for r in swapped["positions"] if r["legacy_unit_cost"] is None]
    left["lot"], right["lot"] = right["lot"], left["lot"]
    reject(swapped)
    moved = deepcopy(report)
    left, right = [r for r in moved["positions"] if r["legacy_unit_cost"] is not None]
    for key in ("placement", "location_id"):
        left[key], right[key] = right[key], left[key]
    reject(moved)
    shifted = deepcopy(report)
    left, right = [r for r in shifted["positions"] if r["legacy_unit_cost"] is not None]
    left["extended_cost"], right["extended_cost"] = right["extended_cost"], left["extended_cost"]
    reject(shifted)
    altered = deepcopy(report)
    altered["positions"][0]["legacy_unit_cost"] = "0.0030"
    reject(altered)
    missing = deepcopy(report)
    missing["positions"].pop()
    reject(missing)
    for key in ("opening_allowed", "replay_allowed", "unrecognized"):
        altered = deepcopy(report)
        altered[key] = True
        reject(altered)
    for key in ("input_sha256", "plan_sha256", "decision_sha256"):
        altered = deepcopy(report)
        altered[key] = "0" * 64
        reject(altered)
    return report["controls"]["cache_comparison_units"]
