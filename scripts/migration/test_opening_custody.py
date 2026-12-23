"""A balanced total must never hide a misplaced claim or a repeated deduction."""

from copy import deepcopy
from unittest import TestCase

from examples import example
from opening import opening_plan
from opening_custody import check_custody, expected_custody
from opening_costs import cost_report
from verify_opening_cost import _terms
from verify_opening_custody import capture, disputed_examples, snapshot


def reviewed(raw):
    plan = opening_plan(raw)
    projection = cost_report(plan, _terms(plan, "parts", "0.001"))
    rows = expected_custody(plan, projection)
    return rows, check_custody(plan, projection, rows)


class OpeningCustodyTests(TestCase):
    def test_picked_piece_is_reserved_and_costs_are_subsets(self):
        data, report = reviewed(capture(1))
        self.assertEqual((report["recorded_units"], report["build_units"], report["customer_units"],
                          report["picked_units"], report["unclaimed_units"]), (5, 1, 1, 1, 3))
        self.assertEqual(report["declared_usd"], dict(recorded="0.003", customer="0.001", build="0.001",
                                                      unclaimed="0.001", picked="0.001", review="0.000"))
        unpriced = [p for p in data["positions"] if p["unit_cost"] is None]
        self.assertEqual(len(unpriced), 2)
        self.assertTrue(all(r["recorded_cost"] is None and r["unclaimed_cost"] is None for r in unpriced))

    def test_no_declaration_keeps_positions_and_claims_without_inventing_zero_cost(self):
        plan = opening_plan(capture(0))
        result = check_custody(plan, None, expected_custody(plan))
        self.assertEqual((result["positions"], result["assignments"], result["undeclared_units"]), (4, 2, 5))
        self.assertNotIn("declared_usd", result)

    def test_same_totals_cannot_hide_an_assignment_swap_or_a_type_change(self):
        plan = opening_plan(capture(1))
        projection = cost_report(plan, _terms(plan, "parts", "0.001"))
        data = expected_custody(plan, projection)
        for section, key in (("assignments", "claim_id"), ("assignments", "line_id"),
                             ("positions", "position_id"), ("positions", "customer_cost"),
                             ("positions", "requires_review"), ("positions", "picked_units")):
            changed = deepcopy(data)
            left = changed[section][0]
            right = next((r for r in changed[section] if r[key] != left[key]), None)
            if right:
                left[key], right[key] = right[key], left[key]
            else:
                left[key] = int(left[key])
            with self.subTest(key=key), self.assertRaises(ValueError):
                check_custody(plan, projection, changed)
        for section in data:
            changed = deepcopy(data)
            changed[section][1] = changed[section][0]
            with self.assertRaises(ValueError):
                check_custody(plan, projection, changed)

    def test_overcommit_is_visible_even_with_a_spare_piece_in_the_other_bin(self):
        bundle = example()
        sources = bundle["sources"]
        sources["order_items"]["rows"][0].update(quantity=2, quantity_reserved=2)
        sources["order_item_allocations"]["rows"][0]["quantity_reserved"] = 2
        rows, report = reviewed(snapshot(bundle))
        self.assertEqual(report["review_units"], 3)
        self.assertEqual(report["declared_usd"]["review"], "0.003")
        self.assertEqual(sum(c["quantity"] for c in rows["assignments"]), 3)
        self.assertEqual(sum(p["quantity"] for p in rows["positions"] if p["requires_review"]), 3)
        for p in rows["positions"]:
            if p["requires_review"]:
                self.assertIsNone(p["unclaimed_units"])
                self.assertIsNone(p["build_cost"])
                self.assertIsNone(p["customer_cost"])

    def test_mismatched_build_hold_fences_both_lots_and_preserves_source(self):
        bundle = example()
        bundle["sources"]["reserved_inventory"]["rows"][0]["inventory_location_id"] = 33
        data, summary = reviewed(snapshot(bundle))
        hold, = [r for r in data["assignments"] if r["line_id"] is None]
        self.assertEqual(hold["assignment"], "mismatch")
        self.assertNotEqual(hold["declared_lot"], hold["placed_lot"])
        self.assertEqual(summary["review_units"], 4)
        self.assertEqual(summary["unclaimed_units"], 1)

    def test_bridge_and_prior_shipment_never_create_a_claim(self):
        for stage in (2, 3):
            rows, summary = reviewed(capture(stage))
            self.assertEqual(len(rows["assignments"]), 1)
            self.assertIsNone(rows["assignments"][0]["line_id"])
            self.assertEqual(summary["recorded_units"], 4)
            self.assertEqual(summary["review_units"], 2 if stage == 2 else 0)
            self.assertEqual(summary["declared_usd"]["recorded"], "0.002")

    def test_disputed_placement_and_listing_without_creating_fresh_demand(self):
        for name, raw, review, count in disputed_examples():
            with self.subTest(name=name):
                rows, summary = reviewed(raw)
                self.assertEqual(summary["review_units"], review)
                self.assertEqual(summary["disputed_claims"], count)
                if name != "binding":
                    self.assertFalse(any(r["line_id"] for r in rows["assignments"]))
                if name == "color":
                    self.assertEqual(rows["assignments"][0]["assignment"], "review")

    def test_orphan_claim_is_not_assigned_to_a_null_position(self):
        bundle = example()
        bundle["sources"]["inventory_locations"]["rows"].pop(0)
        rows, summary = reviewed(snapshot(bundle))
        self.assertEqual(summary["unassigned_claim_units"], 2)
        self.assertEqual(summary["review_units"], 3)
        self.assertTrue(all(c["position_id"] is None and c["assignment"] == "unresolved"
                            for c in rows["assignments"]))
        self.assertTrue(any(p["placement"] is None for p in rows["positions"]))
