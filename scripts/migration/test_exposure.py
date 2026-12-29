"""Fictional listing evidence, order commitments and the offline command boundary."""

import contextlib
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from controls import source_controls
from examples import example, listing_example
from exposure import exposure_report
from history import CACHE
import rehearse
from snapshot import decode, encode
from test_snapshot import rows, update


def compare(bundle):
    return exposure_report(encode(bundle).encode())


def lot(report, remote="999"):
    match, = [row for row in report["lots"] if row["bl_inventory_id"] == remote]
    return match


class ExposureTests(unittest.TestCase):
    def test_order_arithmetic_can_match_while_build_holds_remain_at_risk(self):
        source = listing_example()
        report = compare(source)
        self.assertEqual(report, compare(source))
        self.assertTrue(report["review"])
        for field in ("publish_allowed", "promotion_allowed", "opening_allowed",
                      "visibility_verified", "live_quantity_verified"):
            self.assertIs(report[field], False)
        part = lot(report)
        self.assertEqual((part["recorded"], part["committed"], part["customer"], part["build"]), (3, 1, 1, 1))
        self.assertEqual((part["expected"], part["cached_quantity"], part["remaining"]), (2, 2, 1))
        self.assertEqual((part["cached_minus_recorded"], part["cached_minus_expected"],
                          part["cached_minus_unclaimed"]), (-1, 0, 1))
        self.assertIn("cached_above_unclaimed", part["reasons"])
        self.assertNotIn("cached_expected_difference", part["reasons"])
        self.assertEqual(report["controls"]["above_unclaimed_units"], 1)
        self.assertEqual(report["controls"]["cached_units"], 4)

    def test_exact_set_contents_stay_separate_even_when_number_matches(self):
        source = listing_example()
        for box, manual in ((True, True), (False, True), (True, False), (False, False)):
            rows(source, "inventory_items")[1].update(has_box=box, has_instructions=manual)
            update(source, "inventory_items")
            report = compare(source)
            boxed, loose = lot(report, "1012"), lot(report, "1013")
            self.assertNotEqual(boxed["lot"], loose["lot"])
            self.assertEqual(boxed["identity"]["item_no"], loose["identity"]["item_no"])
            self.assertEqual(boxed["identity"]["set_subcondition"], "C")
            for item, contents in ((boxed, (box, manual)), (loose, (False, False))):
                self.assertEqual((item["identity"]["has_box"], item["identity"]["has_instructions"]), contents)
                self.assertIn("provider_visibility_unknown", item["reasons"])

    def test_cache_absence_future_and_zero_are_different(self):
        missing = lot(compare(example()))
        self.assertIsNone(missing["cached_quantity"])
        self.assertIsNone(missing["cached_minus_unclaimed"])
        self.assertIn("no_cache_observation", missing["reasons"])
        source = listing_example()
        rows(source, CACHE)[0].update(quantity=0, last_refreshed_at="2026-01-02T06:00:00-05:00")
        update(source, CACHE)
        observed = lot(compare(source))
        self.assertEqual(observed["cached_quantity"], 0)
        self.assertEqual(observed["cached_minus_expected"], -2)
        self.assertIn("cache_after_capture", observed["reasons"])
        self.assertIn("cached_expected_difference", observed["reasons"])

    def test_cache_without_a_local_binding_is_accounted_once(self):
        source = listing_example()
        rows(source, "inventory_items")[1]["bl_inventory_id"] = None
        update(source, "inventory_items")
        report = compare(source)
        missing = lot(report, None)
        self.assertIn("no_remote_binding", missing["reasons"])
        self.assertIsNone(missing["expected"])
        item, = report["unmatched_listings"]
        self.assertEqual((item["bl_inventory_id"], item["cached_quantity"], item["candidates"]), ("1012", 1, []))
        self.assertEqual(report["controls"]["cache_rows"], 3)

    def test_retained_zero_binding_is_visible_without_creating_stock(self):
        source = listing_example()
        rows(source, "inventory_items")[1]["quantity"] = 0
        rows(source, "inventory_locations")[2]["quantity"] = 0
        for stream in ("inventory_items", "inventory_locations"):
            update(source, stream)
        controls = source["controls"]["stock"]
        controls.update(recorded_units=4, placed_units=4, retained_zero_bindings=1, unknown_cost_units=1)
        controls["paid_value_by_currency"]["USD"] = "2.00"
        record = lot(compare(source), "1012")
        self.assertEqual((record["recorded"], record["remaining"], record["expected"]), (0, 0, 0))
        self.assertEqual(record["cached_minus_unclaimed"], 1)
        self.assertIn("cached_above_unclaimed", record["reasons"])

    def test_duplicate_remote_owners_cannot_multiply_history_or_commitments(self):
        source = listing_example()
        rows(source, "inventory_items")[1]["bl_inventory_id"] = 999
        update(source, "inventory_items")
        report = compare(source)
        disputed = [r for r in report["lots"] if r["bl_inventory_id"] == "999"]
        self.assertEqual(len(disputed), 2)
        for row in disputed:
            self.assertIsNone(row["cached_quantity"])
            self.assertIsNone(row["committed"])
            self.assertIsNone(row["expected"])
            self.assertIn("duplicate_remote_binding", row["reasons"])
        record, = [r for r in report["unmatched_listings"] if r["bl_inventory_id"] == "999"]
        self.assertEqual(record["candidates"], sorted(r["lot"] for r in disputed))
        self.assertEqual((record["committed"], record["cached_quantity"]), (1, 2))
        self.assertEqual(report["controls"]["committed_units"], 1)
        self.assertEqual(report["controls"]["cached_units"], 4)

    def test_commitment_reproduces_v1_status_direction_and_timestamp_filter(self):
        for status, direction, packed, shipped, expected in (
            ("pending", "in", False, False, 1), ("PAID", "in", False, False, 1),
            ("updated", "in", False, False, 1), ("ready", "in", False, False, 1),
            ("processing", "in", False, False, 1), ("packed", "in", False, False, 1),
            ("packed", "in", True, False, 0), ("paid", "in", False, True, 0),
            ("paid", "out", False, False, 0), ("cancelled", "in", False, False, 0),
            ("shipped", "in", False, False, 0), ("unknown", "in", False, False, 0),
        ):
            with self.subTest(status=status, direction=direction, packed=packed, shipped=shipped):
                source = listing_example()
                order, = rows(source, "orders")
                order.update(order_direction=direction, order_status=status,
                             packed_at=order["date_ordered"] if packed else None,
                             shipped_at=order["date_ordered"] if shipped else None)
                update(source, "orders")
                self.assertEqual(lot(compare(source))["committed"], expected)

    def test_partial_pack_and_uncovered_demand_do_not_double_charge_claims(self):
        source = example(interrupted=True)
        rows(source, "orders")[1]["packed_at"] = None
        rows(source, "order_items")[1]["quantity"] = 5
        source["controls"]["custody"]["ordered"] = 6
        for name in ("orders", "order_items"):
            update(source, name)
        part = lot(compare(source))
        self.assertEqual((part["committed"], part["expected"], part["bridge"], part["uncovered"]), (5, 0, 1, 4))
        self.assertEqual((part["customer"], part["remaining"]), (1, 1))
        self.assertIn("commitments_exceed_recorded", part["reasons"])

    def test_order_links_follow_remote_while_claims_follow_actual_placement(self):
        source = listing_example()
        line, = rows(source, "order_items")
        line["bl_inventory_id"] = 1012
        update(source, "order_items")
        report = compare(source)
        for row in (lot(report), lot(report, "1012")):
            self.assertIn("commitment_binding_conflict", row["reasons"])
        self.assertEqual((lot(report)["customer"], lot(report)["committed"]), (1, 0))
        self.assertEqual((lot(report, "1012")["customer"], lot(report, "1012")["committed"]), (0, 1))
        line["bl_inventory_id"] = None
        update(source, "order_items")
        report = compare(source)
        self.assertEqual(report["controls"]["unlinked_units"], 1)
        self.assertEqual(report["controls"]["committed_units"], 0)
        self.assertIn("unlinked_commitment", lot(report)["reasons"])

    def test_uncertain_write_fences_both_original_and_attempted_lot(self):
        source = listing_example()
        row, = rows(source, "sync_queue")
        row.update(status="IN_PROGRESS", has_remote_result=False, has_processed_at=False, attempt_inventory_id=1013)
        update(source, "sync_queue")
        report = compare(source)
        for remote in ("999", "1013"):
            self.assertIn("verify_historical_binding", lot(report, remote)["reasons"])
        self.assertNotIn("verify_historical_binding", lot(report, "1012")["reasons"])
        row.update(has_dispatch_attempt=False)
        update(source, "sync_queue")
        report = compare(source)
        for remote in ("999", "1013"):
            self.assertIn("invalid_wire_intent", lot(report, remote)["reasons"])

    def test_cancelled_custody_survives_missing_or_conflicting_local_links(self):
        for local, remote, packed in ((None, 999, 0), (12, 999, 1), (None, 444, 1)):
            with self.subTest(local=local, remote=remote, packed=packed):
                source = listing_example()
                rows(source, "orders")[0]["order_status"] = "cancelled"
                rows(source, "order_items")[0].update(inventory_id=local, bl_inventory_id=remote,
                                                     quantity_reserved=0, quantity_picked=1, quantity_packed=packed)
                rows(source, "order_item_allocations").clear()
                for name in ("orders", "order_items", "order_item_allocations"):
                    update(source, name)
                source["controls"] = source_controls({k: v["rows"] for k, v in source["sources"].items()
                                                      if "rows" in v})
                report = compare(source)
                unresolved, = report["unmatched_claims"]
                self.assertEqual(unresolved["kind"], "line")
                self.assertEqual((unresolved["reported_picked"], unresolved["reported_packed"]), (1, packed))
                self.assertEqual(report["controls"]["claim_totals"]["picked"], 0)
                self.assertEqual(report["controls"]["committed_units"], 0)
                if remote == 999:
                    self.assertIn("cancelled_custody", lot(report)["reasons"])
                    self.assertIsNone(lot(report)["cached_minus_unclaimed"])
                else:
                    detached, = report["unmatched_listings"]
                    self.assertIn("custody_binding_conflict", detached["reasons"])
                if local == 12:
                    self.assertIsNone(lot(report, "1012")["remaining"])

    def test_command_writes_one_report_and_rejects_tampering_and_replay_as_input(self):
        with TemporaryDirectory() as folder, contextlib.redirect_stdout(StringIO()), contextlib.redirect_stderr(StringIO()):
            inp, out, bad = (str(Path(folder) / name) for name in ("input", "output", "bad"))
            self.assertEqual(rehearse.main(["example", "--listings", inp]), 0)
            self.assertEqual(rehearse.main(["exposure", inp, out]), 2)
            saved = Path(out).read_bytes()
            self.assertEqual(decode(Path(inp).read_bytes()), listing_example())
            self.assertEqual(decode(saved), exposure_report(Path(inp).read_bytes()))
            self.assertEqual(rehearse.main(["exposure", inp, out]), 1)
            self.assertEqual(saved, Path(out).read_bytes())
            self.assertEqual(rehearse.main(["exposure", out, bad]), 1)
            source = listing_example()
            rows(source, CACHE)[0]["quantity"] = 7
            Path(inp).write_text(encode(source), encoding="utf-8")
            self.assertEqual(rehearse.main(["exposure", inp, bad]), 1)
            self.assertFalse(Path(bad).exists())
