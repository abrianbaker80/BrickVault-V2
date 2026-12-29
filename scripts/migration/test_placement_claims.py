"""Fictional per-bin exposure and claim attribution checks."""

from copy import deepcopy
import unittest

from examples import example, history_and_pending
from placement_claims import claim_evidence
from snapshot import encode, rehearse
from test_obligations import WHEN, staged


class PlacementClaimTests(unittest.TestCase):
    def setUp(self):
        self.fields = {k: v["rows"] for k, v in example()["sources"].items() if "rows" in v}
        self.order, = self.fields["orders"]
        self.line, = self.fields["order_items"]
        self.claim, = self.fields["order_item_allocations"]
        self.hold, = self.fields["reserved_inventory"]
        self.keys = {(k["stream"], k["key"]): k["source"] for k in staged()["crosswalk"]}
        self.part = self.keys["inventory_items", 11]
        self.boxed = self.keys["inventory_items", 12]

    def test_picked_subset_and_uncovered_are_not_subtracted_twice(self):
        source = staged(order_items=[dict(self.line, quantity=2, quantity_picked=1)],
                        order_item_allocations=[dict(self.claim, quantity_picked=1)],
                        order_item_shortages=[dict(shortage_id=1, order_id=15, order_item_id=61,
                                                   required_qty=2, packed_qty=1, shortage_qty=1)])
        result = claim_evidence(source)
        self.assertEqual(result["controls"], dict(recorded=5, placed=5, customer=1, build=1, picked=1,
                                                  uncovered=1, bridge=0, historical=0))
        lot = result["lots"][self.part]
        self.assertEqual(lot["remaining"], 1)
        self.assertIn("verify_shortage", lot["reasons"])
        self.assertEqual(sorted((p["recorded"], p["build"], p["customer"], p["picked"], p["remaining"])
                                for p in lot["positions"]), [(1, 0, 0, 0, 1), (2, 1, 1, 1, 0)])

    def test_no_resubtraction_of_packed_or_shipped_units(self):
        source = rehearse(encode(example(interrupted=True)).encode())["logical"]
        before = deepcopy(source)
        report = claim_evidence(source)
        self.assertEqual(source, before)
        lot = report["lots"][self.part]
        self.assertEqual((lot["remaining"], lot["bridge"], lot["picked"]), (1, 1, 0))
        self.assertIn("verify_packed_deduction", lot["reasons"])
        for rows in source["custody"].values():
            rows.reverse()
        source["stock"]["placements"].reverse()
        self.assertEqual(claim_evidence(source), report)
        shipped = staged(orders=[dict(self.order, order_status="shipped", shipped_at=WHEN)],
                         order_items=[dict(self.line, quantity_reserved=0, quantity_picked=1, quantity_packed=1)],
                         order_item_allocations=[dict(self.claim, quantity_picked=1, quantity_packed=1,
                                                      consumed_at=WHEN)])
        row = claim_evidence(shipped)["lots"][self.part]
        self.assertEqual((row["customer"], row["bridge"], row["historical"], row["remaining"]), (0, 0, 1, 2))

    def test_placement_and_hold_cross_lot_conflicts_fence_both_endpoints(self):
        for stream, row, counter in (("reserved_inventory", self.hold, "build"),
                                     ("order_item_allocations", self.claim, "customer")):
            with self.subTest(stream=stream):
                result = claim_evidence(staged(**{stream: [dict(row, inventory_location_id=33)]}))
                part, boxed = [result["lots"][k] for k in (self.part, self.boxed)]
                self.assertEqual((part[counter], boxed[counter], result["controls"][counter]), (0, 1, 1))
                self.assertIsNone(part["remaining"])
                self.assertIsNone(boxed["remaining"])
                self.assertFalse(result["unmatched"])

    def test_detached_positions_and_claims_remain_in_controls(self):
        places = self.fields["inventory_locations"]
        places[0]["inventory_id"] = 99
        result = claim_evidence(staged(inventory_locations=places))
        self.assertCountEqual([r["kind"] for r in result["unmatched"]], ["hold", "allocation", "position"])
        self.assertEqual(result["controls"]["placed"], 5)
        self.assertEqual([sum(r[k] for r in result["unmatched"]) for k in ("build", "customer")], [1, 1])
        self.assertIsNone(result["lots"][self.part]["remaining"])
        pending = staged(order_items=[dict(self.line, inventory_id=None, quantity_reserved=0)],
                         order_item_allocations=[])
        missing, = claim_evidence(pending)["unmatched"]
        self.assertEqual((missing["kind"], missing["uncovered"]), ("line", 1))

    def test_no_offsetting_overcommit_or_inference_from_unusable_bins(self):
        over = staged(order_items=[dict(self.line, quantity=2, quantity_reserved=2)],
                      order_item_allocations=[dict(self.claim, quantity_reserved=2)])
        part = claim_evidence(over)["lots"][self.part]
        self.assertEqual(part["customer"] + part["build"], 3)
        self.assertIsNone(part["remaining"])
        self.assertIn("combined_holds_exceed_stock", part["reasons"])
        for change in (dict(is_archived=True), dict(location_code="a-02"), dict(parent_location_id=21)):
            with self.subTest(change=change):
                first, second = self.fields["locations"]
                row = claim_evidence(staged(locations=[dict(first, **change), second]))["lots"][self.part]
                self.assertIsNone(row["remaining"])

    def test_cancelled_picked_stock_requires_verified_release(self):
        for released in (None, WHEN):
            evidence = staged(orders=[dict(self.order, order_status="cancelled")],
                              order_items=[dict(self.line, quantity_reserved=int(not released), quantity_picked=1)],
                              order_item_allocations=[dict(self.claim, quantity_picked=1, released_at=released)])
            row = claim_evidence(evidence)["lots"][self.part]
            self.assertEqual(row["customer"], int(not released))
            self.assertIsNone(row["remaining"])
            self.assertIn("cancelled_custody", row["reasons"])

    def test_unrelated_cache_review_does_not_erase_arithmetic(self):
        source = staged(bricklink_store_inventory_cache=history_and_pending()["bricklink_store_inventory_cache"][1:])
        row = claim_evidence(source)["lots"][self.part]
        self.assertIn("missing_cached_binding_positive", row["reasons"])
        self.assertEqual(row["remaining"], 1)

    def test_duplicate_remote_claims_preserve_each_position_but_block_remainder(self):
        first = dict(self.line, bl_order_item_id=77)
        source = staged(order_items=[first, dict(first, order_item_id=62)],
                        order_item_allocations=[self.claim, dict(self.claim, allocation_id=72,
                                                                 order_item_id=62, inventory_location_id=32)])
        row = claim_evidence(source)["lots"][self.part]
        self.assertEqual([p["customer"] for p in row["positions"]], [1, 1])
        self.assertIn("duplicate_remote_line", row["reasons"])
        self.assertIsNone(row["remaining"])

    def test_resolved_hold_and_untouched_cancelled_line_do_not_claim_stock(self):
        source = staged(reserved_inventory=[dict(self.hold, resolution="RETURNED", returned_at=WHEN,
                                                 resolved_at=WHEN)],
                        orders=[dict(self.order, order_status="cancelled")],
                        order_items=[dict(self.line, quantity_reserved=0)],
                        order_item_allocations=[dict(self.claim, released_at=WHEN)])
        row = claim_evidence(source)["lots"][self.part]
        self.assertEqual((row["build"], row["customer"], row["remaining"]), (0, 0, 3))

    def test_control_drift_and_duplicate_claims_rejected(self):
        for key in ("recorded_units", "placed_units", "active_build_units"):
            source = staged()
            source["controls"]["stock"][key] += 1
            with self.assertRaises(ValueError):
                claim_evidence(source)
        source = staged()
        source["stock"]["build_holds"] *= 2
        with self.assertRaises(ValueError):
            claim_evidence(source)
