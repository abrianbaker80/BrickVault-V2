"""Offline history retains claims and amounts without inventing receipt evidence."""

import contextlib
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from controls import source_controls
from examples import example
from opening import opening_plan
from purchase_example import purchase_example
import purchases
import rehearse
from snapshot import decode, encode
from test_snapshot import rows, update


def report(bundle):
    return purchases.purchase_report(encode(bundle).encode())


def by_id(result, number):
    order, = (r for r in result["orders"] if r["remote_order"] == str(number))
    return order


class PurchaseTests(unittest.TestCase):
    def setUp(self):
        self.bundle = purchase_example()
        self.sale, self.received, self.cancelled = rows(self.bundle, "orders")
        self.sale_line, self.referenced, self.loose, self.other = rows(self.bundle, "order_items")

    def altered(self):
        for stream in ("orders", "order_items"):
            update(self.bundle, stream)
        self.bundle["controls"] = source_controls({k: v["rows"] for k, v in self.bundle["sources"].items()
                                                   if "rows" in v})
        return report(self.bundle)

    def test_order_grouping_and_independent_amounts_without_posting(self):
        result = report(self.bundle)
        self.assertEqual(result, report(self.bundle))
        self.assertTrue(result["review"])
        for field in ("posting_allowed", "promotion_allowed", "publish_allowed", "opening_allowed"):
            self.assertIs(result[field], False)
        self.assertEqual(result["controls"], dict(orders=2, lines=3, ordered_units=6, lot_references=1,
                                                  without_remote_line=1, unclassified_lines=0))
        received = by_id(result, 504)
        self.assertEqual((received["recorded_total"], received["shipping"], received["merchandise"],
                          received["difference"]), ("11.33", "2.50", "8.8285", "0.0015"))
        self.assertIn("unexplained_amount", received["reasons"])
        self.assertIsNone(received["currency"])
        self.assertEqual(sorted(line["extended"] for line in received["lines"]), ["3.7035", "5.1250"])
        cancelled = by_id(result, 505)
        self.assertEqual((cancelled["status"], cancelled["difference"]), ("cancelled", "0.0000"))
        self.assertIn("verify_zero_shipping", cancelled["reasons"])
        self.assertNotIn("unexplained_amount", cancelled["reasons"])
        self.assertFalse(report(example())["review"])

    def test_references_cannot_create_receipts_or_change_the_opening(self):
        result = report(self.bundle)
        received = by_id(result, 504)
        linked, = [r for r in received["lines"] if r["lot_reference"]]
        loose, = [r for r in received["lines"] if not r["lot_reference"]]
        self.assertEqual(linked["remote_line"], "601")
        self.assertIsNone(linked["receipt"])
        self.assertNotIn("paid_currency", linked)
        self.assertIsNone(loose["receipt"])
        self.assertIn("missing_remote_line", loose["reasons"])
        self.assertIn("no_lot_reference", loose["reasons"])
        before, after = [opening_plan(encode(x).encode()) for x in (example(), self.bundle)]
        self.assertEqual(after["runs"][0]["plan_sha256"], result["plan_sha256"])
        for table in ("lots", "claims", "positions"):
            def facts(plan):
                return [{k: v for k, v in r.items() if k != "run_id"} for r in plan[table]]
            self.assertEqual(facts(before), facts(after))

    def test_duplicates_flag_both_and_scope_remote_line_ids_to_one_order(self):
        self.other["bl_order_item_id"] = 601
        self.assertNotIn("duplicate_remote_line", by_id(self.altered(), 505)["lines"][0]["reasons"])
        self.loose["bl_order_item_id"] = 601
        self.received["bl_order_id"] = self.cancelled["bl_order_id"]
        result = self.altered()
        self.assertEqual(len(result["orders"]), 2)
        for order in result["orders"]:
            self.assertIn("duplicate_remote_order", order["reasons"])
            if order["status"] == "received":
                self.assertTrue(all("duplicate_remote_line" in line["reasons"] for line in order["lines"]))

    def test_uncertain_lot_identity_and_no_automatic_amount_allocation(self):
        self.referenced.update(item_no="Other")
        self.loose.update(inventory_id=77)
        self.received["total_amount"] = "0.00"
        order = by_id(self.altered(), 504)
        self.assertIn("verify_zero_total", order["reasons"])
        self.assertEqual(order["difference"], "-11.3285")
        self.assertEqual({reason for line in order["lines"] for reason in line["reasons"]} &
                         {"lot_identity_difference", "missing_referenced_lot"},
                         {"lot_identity_difference", "missing_referenced_lot"})
        self.assertTrue(all(line["receipt"] is None for line in order["lines"]))

    def test_missing_shipping_or_missing_lines_leave_difference_unknown(self):
        self.received["shipping_cost"] = None
        self.other["order_id"] = 77
        result = self.altered()
        self.assertEqual(len(result["unclassified_lines"]), 1)
        self.assertIsNone(by_id(result, 504)["difference"])
        self.assertIn("missing_shipping", by_id(result, 504)["reasons"])
        empty = by_id(result, 505)
        self.assertIsNone(empty["merchandise"])
        self.assertIsNone(empty["difference"])
        self.assertIn("missing_order_lines", empty["reasons"])

    def test_cancelled_order_preserves_custody_even_without_lines(self):
        when = self.cancelled["date_ordered"]
        self.cancelled.update(packed_at=when, shipped_at=when)
        self.other["order_id"] = 77
        order = by_id(self.altered(), 505)
        self.assertEqual((order["packed_at"], order["shipped_at"]), (when, when))
        self.assertIn("cancelled_custody", order["reasons"])
        self.assertFalse(order["lines"])

    def test_cancelled_line_preserves_disputed_pick_without_posting(self):
        self.other["quantity_picked"] = 1
        order = by_id(self.altered(), 505)
        self.assertIn("cancelled_custody", order["reasons"])
        self.assertEqual(order["lines"][0]["reported_custody"], dict(reserved=0, picked=1, packed=0))
        self.assertIsNone(order["lines"][0]["receipt"])

    def test_cancelled_order_keeps_active_allocation_even_if_line_reports_zero(self):
        allocs = rows(self.bundle, "order_item_allocations")
        allocs.append(dict(allocs[0], allocation_id=79, order_item_id=self.other["order_item_id"]))
        update(self.bundle, "order_item_allocations")
        order = by_id(self.altered(), 505)
        self.assertIn("cancelled_custody", order["reasons"])
        self.assertEqual(len(order["lines"][0]["disputed_allocations"]), 1)
        self.assertIn("verify_purchase_custody", order["lines"][0]["reasons"])

    def test_independent_reference_and_custody_checks(self):
        for change in (dict(status="received"), dict(currency="USD"), dict(remote_order="777"),
                       dict(shipped_at=self.cancelled["date_ordered"])):
            result = report(self.bundle)
            by_id(result, 505).update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                purchases._check(result, self.bundle)
        for change in (dict(remote_line=None), dict(remote_lot=None), dict(receipt="unsupported")):
            result = report(self.bundle)
            by_id(result, 505)["lines"][0].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                purchases._check(result, self.bundle)

    def test_independent_integer_check_rejects_repeatable_wrong_amounts(self):
        original = purchases._history

        def wrong(plan):
            result = original(plan)
            by_id(result, 504)["difference"] = "0.0000"
            return result

        with patch.object(purchases, "_history", wrong), self.assertRaises(ValueError):
            report(self.bundle)

    def test_command_uses_only_original_sources_and_new_output_files(self):
        with TemporaryDirectory() as folder, contextlib.redirect_stdout(StringIO()), contextlib.redirect_stderr(StringIO()):
            source, review, other = (str(Path(folder) / f) for f in ("sample", "review", "other"))
            self.assertEqual(rehearse.main(["example", "--purchases", source]), 0)
            self.assertEqual(rehearse.main(["purchases", source, review]), 2)
            saved = Path(review).read_bytes()
            self.assertEqual(decode(saved), purchases.purchase_report(Path(source).read_bytes()))
            self.assertEqual(rehearse.main(["purchases", source, review]), 1)
            self.assertEqual(rehearse.main(["purchases", review, other]), 1)
            self.assertEqual(saved, Path(review).read_bytes())
            self.assertFalse(Path(other).exists())
