"""V2 opening controls against independent fictional examples."""

from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from examples import example, uid
from opening import opening_plan, receipt
from snapshot import digest, encode
from test_snapshot import rows, update


def plan(bundle):
    return opening_plan(encode(bundle).encode())


class OpeningTests(TestCase):
    def test_history_is_not_an_opening_or_a_receipt(self):
        ordinary = plan(example())
        interrupted = plan(example(interrupted=True))
        for name in ("positions", "lots", "claims"):
            before, after = [[{k: v for k, v in row.items() if k != "run_id"} for row in p[name]]
                             for p in (ordinary, interrupted)]
            self.assertCountEqual(before, after)
        summary = receipt(interrupted)
        self.assertEqual(sum(summary["exception_counts"].values()), 6)
        self.assertEqual(summary["exception_counts"]["unresolved_dispatch"], 1)
        self.assertEqual(summary["fenced_lines"], 1)
        self.assertEqual(summary["custody"], dict(ordered=2, reserved=1, picked=0, bridge=1,
                                                   historical=0, uncovered=0))
        self.assertFalse(summary["publish_allowed"] or summary["promotion_allowed"])
        self.assertEqual(sum(r["quantity"] for r in interrupted["positions"]), 5)
        self.assertEqual(sum(r["quantity"] for r in interrupted["claims"]), 2)
        self.assertEqual(sum(r["disposition"] == "fenced" for r in interrupted["sources"]), 3)

    def test_unlocated_stock_stays_unknown_without_a_new_location(self):
        bundle = example()
        rows(bundle, "inventory_locations").pop(1)
        update(bundle, "inventory_locations")
        bundle["controls"]["stock"]["placed_units"] -= 1
        result = plan(bundle)
        unresolved, = [p for p in result["positions"] if p["placement"] is None]
        self.assertEqual((unresolved["quantity"], unresolved["extended_cost"], unresolved["location_id"]),
                         (1, "1.2320", None))
        self.assertIn("placement_quantity_mismatch", receipt(result)["exception_counts"])

    def test_duplicate_order_amounts_are_not_repeated_in_line_facts(self):
        bundle = example()
        rows(bundle, "order_items").append(dict(rows(bundle, "order_items")[0], order_item_id=62))
        rows(bundle, "order_item_allocations").append(
            dict(rows(bundle, "order_item_allocations")[0], allocation_id=72, order_item_id=62,
                 inventory_location_id=32))
        for name in ("order_items", "order_item_allocations"):
            update(bundle, name)
        bundle["controls"]["custody"].update(ordered=2, active_reservations=2)
        bundle["controls"]["money"]["line_price"]["62"] = "4.0000"
        result = plan(bundle)
        self.assertEqual(len(result["lines"]), 2)
        self.assertEqual([r["order_total"] for r in result["orders"]], ["4.00"])
        self.assertTrue(all("order_total" not in r and "shipping" not in r for r in result["lines"]))

    def test_independent_facts_reject_wrong_currency_price_and_allocation(self):
        from basis import opening_basis
        from obligations import opening_obligations

        def wrong_currency(logical):
            layers = opening_basis(logical)
            next(r for r in layers if r["paid_currency"] == "CAD")["paid_currency"] = "USD"
            return layers

        with patch("opening.opening_basis", wrong_currency), self.assertRaises(ValueError):
            plan(example())
        for price in (True, False):
            def wrong_line(logical):
                lines = opening_obligations(logical)
                if price:
                    lines[0].update(unit_price="7.0000", line_total="7.0000")
                else:
                    lines[0]["allocations"][0]["placement"] = logical["stock"]["placements"][1]["source"]
                return lines

            with patch("opening.opening_obligations", wrong_line), self.assertRaises(ValueError):
                plan(example())

    def test_independent_splits_reject_corrupt_position_amounts(self):
        from basis import opening_basis
        for field, value in (("quantity", 99), ("extended_cost", "0.00"), ("paid_value", None)):
            def change(logical):
                layers = opening_basis(logical)
                next(row for row in layers if row["unit_cost"] is not None)["splits"][0][field] = value
                return layers

            with patch("opening.opening_basis", change), self.assertRaises(ValueError):
                plan(example())

    def test_receive_source_bytes_only_and_keep_business_keys_stable(self):
        bundle = example()
        before = plan(bundle)
        self.assertEqual(before, plan(bundle))
        changed = deepcopy(bundle)
        changed["snapshot"] = uid(12345)
        after = plan(changed)
        self.assertNotEqual(receipt(before)["run_id"], receipt(after)["run_id"])
        self.assertEqual({p["position_id"] for p in before["positions"]},
                         {p["position_id"] for p in after["positions"]})
        with self.assertRaises(ValueError):
            plan(before)
        stored = before["runs"][0].pop("plan_sha256")
        self.assertEqual(digest(before), stored)
