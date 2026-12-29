"""Fictional line, custody, shortage and financial evidence for opening migration."""

from copy import deepcopy
import json
import unittest

from controls import source_controls
from examples import example
from obligations import opening_obligations
from snapshot import digest, encode, rehearse


WHEN = "2026-01-02T10:00:00"


def staged(**edits):
    bundle = example()
    sources = bundle["sources"]
    for name, rows in edits.items():
        entry = sources[name]
        entry.update(rows=rows, count=len(rows), checksum=digest(sorted(rows, key=lambda r: r[entry["key"][0]])))
    bundle["controls"] = source_controls({k: v["rows"] for k, v in sources.items() if "rows" in v})
    return rehearse(encode(bundle).encode())["logical"]


class ObligationTests(unittest.TestCase):
    def setUp(self):
        fixture = example()["sources"]
        self.order = fixture["orders"]["rows"][0]
        self.line = fixture["order_items"]["rows"][0]
        self.claim = fixture["order_item_allocations"]["rows"][0]

    def test_two_examples_are_repeatable_and_preserve_custody(self):
        original = rehearse(encode(example(interrupted=True)).encode())["logical"]
        before = deepcopy(original)
        result = opening_obligations(original)
        self.assertEqual(original, before)
        self.assertEqual(json.loads(json.dumps(result)), result)
        for rows in original["custody"].values():
            rows.reverse()
        self.assertEqual(opening_obligations(original), result)
        active, = opening_obligations(staged())
        self.assertIn(active, result)
        self.assertFalse(active["fenced"])
        self.assertEqual((active["reserved"], active["uncovered"], active["picked"]), (1, 0, 0))
        packed, = [r for r in result if r["disposition"] == "packed_bridge"]
        self.assertTrue(packed["fenced"])
        self.assertEqual((packed["reserved"], packed["picked"], packed["bridge"], packed["historical"]), (0, 0, 1, 0))
        self.assertEqual(packed["uncovered"], 0)
        self.assertIn("unresolved_dispatch", packed["reasons"])
        self.assertIn("verify_packed_deduction", packed["reasons"])

    def test_split_picked_reservations_and_exact_price(self):
        logical = staged(
            orders=[dict(self.order, total_amount="2.01", shipping_cost=None)],
            order_items=[dict(self.line, quantity=2, quantity_reserved=2, quantity_picked=1, price_per_unit="1.0035")],
            order_item_allocations=[dict(self.claim, quantity_picked=1),
                                    dict(self.claim, allocation_id=72, inventory_location_id=32)])
        line, = opening_obligations(logical)
        self.assertFalse(line["fenced"])
        self.assertEqual((line["ordered"], line["reserved"], line["picked"], line["uncovered"]), (2, 2, 1, 0))
        self.assertEqual(len({a["placement"] for a in line["allocations"]}), 2)
        self.assertEqual(sum(a["picked"] for a in line["allocations"]), 1)
        self.assertEqual(line["line_total"], "2.0070")
        self.assertEqual(line["order_total"], "2.01")
        self.assertIsNone(line["shipping"])
        self.assertIsNone(line["currency"])
        logical["custody"]["allocations"].reverse()
        self.assertEqual(opening_obligations(logical), [line])

    def test_shortages_describe_unfilled_demand_without_adding_another_order(self):
        shortage = dict(shortage_id=11, order_id=15, order_item_id=61, required_qty=2, packed_qty=1, shortage_qty=1)
        logical = staged(order_items=[dict(self.line, quantity=2)], order_item_shortages=[shortage])
        line, = opening_obligations(logical)
        self.assertEqual((line["ordered"], line["reserved"], line["uncovered"]), (2, 1, 1))
        self.assertTrue(line["fenced"])
        self.assertIn("verify_shortage", line["reasons"])
        self.assertIn("uncovered_demand", line["reasons"])

    def test_shipped_and_released_rows_cannot_reconsume_stock(self):
        edits = dict(
            orders=[dict(self.order, order_status="shipped", shipped_at=WHEN)],
            order_items=[dict(self.line, quantity_reserved=0, quantity_picked=1, quantity_packed=1)],
            order_item_allocations=[dict(self.claim, quantity_picked=1, quantity_packed=1, consumed_at=WHEN),
                                    dict(self.claim, allocation_id=72, released_at=WHEN)])
        line, = opening_obligations(staged(**edits))
        self.assertFalse(line["fenced"])
        self.assertEqual((line["reserved"], line["picked"], line["bridge"], line["historical"]), (0, 0, 0, 1))
        self.assertCountEqual([a["state"] for a in line["allocations"]], ["released", "consumed"])
        edits["order_item_allocations"][0]["released_at"] = WHEN
        conflict, = opening_obligations(staged(**edits))
        self.assertTrue(conflict["fenced"])
        self.assertIn("conflicting_allocation_outcome", conflict["reasons"])
        self.assertEqual((conflict["historical"], conflict["bridge"]), (0, 1))

    def test_unresolved_active_claims_still_fence_the_bin(self):
        for fields, reason in ((dict(order_status="cancelled"), "cancelled_custody"),
                               (dict(order_status="unclear"), "status_review"),
                               (dict(shipped_at=WHEN), "handoff_conflict"),
                               (dict(order_direction="out"), "purchase_review")):
            logical = staged(orders=[dict(self.order, **fields)],
                             order_items=[dict(self.line, quantity_picked=1)],
                             order_item_allocations=[dict(self.claim, quantity_picked=1)])
            line, = opening_obligations(logical)
            self.assertTrue(line["fenced"])
            self.assertIn(reason, line["reasons"])
            self.assertEqual((line["reserved"], line["picked"], line["historical"]), (1, 1, 0))

    def test_substitution_unknown_bin_and_build_overcommit_stay_fenced(self):
        for fields, reason in ((dict(is_substitution=True), "verify_substitution"),
                               (dict(inventory_location_id=33), "verify_substitution"),
                               (dict(inventory_location_id=999), "orphan_allocation"),
                               (dict(quantity_picked=2), "allocation_quantity_conflict"),
                               (dict(quantity_reserved=2), "combined_holds_exceed_stock")):
            logical = staged(order_item_allocations=[dict(self.claim, **fields)])
            line, = opening_obligations(logical)
            self.assertTrue(line["fenced"])
            self.assertIn(reason, line["reasons"])
            self.assertEqual(line["allocations"][0]["placement"], logical["custody"]["allocations"][0]["placement"])

    def test_orphan_order_line_never_invents_money_or_order(self):
        line, = opening_obligations(staged(orders=[]))
        self.assertIn("orphan_order_line", line["reasons"])
        self.assertIsNone(line["order_total"])
        self.assertIsNone(line["currency"])
        self.assertTrue(line["fenced"])

    def test_duplicate_remote_claims_fence_both_records_without_merging(self):
        base = dict(self.line, bl_order_item_id=750)
        duplicate = dict(base, order_item_id=62)
        claims = [self.claim, dict(self.claim, allocation_id=72, order_item_id=62, inventory_location_id=32)]
        result = opening_obligations(staged(order_items=[base, duplicate], order_item_allocations=claims))
        self.assertEqual(len({r["line_id"] for r in result}), 2)
        self.assertTrue(all("duplicate_remote_line" in r["reasons"] for r in result))
        duplicate["order_id"] = 16
        result = opening_obligations(staged(orders=[self.order, dict(self.order, order_id=16)],
                                            order_items=[base, duplicate], order_item_allocations=claims))
        self.assertTrue(all("duplicate_remote_order" in r["reasons"] for r in result))

    def test_duplicate_missing_and_detached_evidence_cannot_silently_change_balances(self):
        for name in ("orders", "lines", "allocations"):
            logical = staged()
            records = logical["custody"][name]
            records.append(deepcopy(records[0]))
            with self.assertRaises(ValueError):
                opening_obligations(logical)
            records.clear()
            with self.assertRaises(ValueError):
                opening_obligations(logical)
        logical = staged(order_item_allocations=[dict(self.claim, order_item_id=74)])
        with self.assertRaises(ValueError):
            opening_obligations(logical)
