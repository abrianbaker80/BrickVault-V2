"""Prove a reviewed historical relationship cannot open or consume stock."""

from copy import deepcopy
from unittest import TestCase

from controls import source_controls
from delta import compare_snapshots
from examples import reloaded_shipments, uid
from exposure import exposure_report
from opening import opening_plan
from shipment_links import ShipmentReview
from snapshot import digest, encode, identity, rehearse


def serialized(value):
    return encode(value).encode()


def approved(proof):
    return ShipmentReview(data=serialized(proof), expected_sha256=digest(proof))


def refresh(bundle):
    tables = {}
    for name, stream in bundle["sources"].items():
        if "rows" in stream:
            rows = tables[name] = stream["rows"]
            stream.update(count=len(rows), checksum=digest(sorted(rows, key=lambda r: r[stream["key"][0]])))
    bundle["controls"] = source_controls(tables)


class ShipmentLinksTests(TestCase):
    def setUp(self):
        self.bundle, self.proof = reloaded_shipments()
        self.raw = serialized(self.bundle)
        self.options = dict(shipment_review=approved(self.proof))

    def test_separate_historical_links_preserve_stock_claims_and_unresolved_deductions(self):
        before = exposure_report(self.raw)
        self.assertEqual(len(before["unmatched_claims"]), 2)
        self.assertTrue(all(r["remaining"] is None for r in before["lots"]))
        after = exposure_report(self.raw, **self.options)
        self.assertEqual(after["unmatched_claims"], [])
        self.assertEqual(after["unmatched_listings"], [])
        self.assertEqual(after["source_exceptions"], before["source_exceptions"])
        self.assertEqual(after["controls"]["claim_totals"], before["controls"]["claim_totals"])
        self.assertEqual({r["bl_inventory_id"]: r["remaining"] for r in after["lots"]},
                         {"999": 1, "1012": 1, "1013": 1})
        ordinary = opening_plan(self.raw)
        plan = opening_plan(self.raw, **self.options)
        for stream in ("orders", "claims", "lots", "positions", "seals"):
            self.assertEqual(plan[stream], ordinary[stream])
        header, = plan["runs"]
        self.assertEqual(header["controls"], self.bundle["controls"])
        self.assertFalse(header["publish_allowed"])
        self.assertEqual(header["evidence"]["shipment_review_sha256"], digest(self.proof))
        identify = identity(self.bundle["installation"])
        facts = {r["original_key"]: r["fact"] for r in plan["sources"] if r["stream"] == "order_items"}
        self.assertNotIn("shipment_link", facts["61"])
        for key, original, destination, state in (("62", 12, identify("inventory_items", 11), "matched"),
                                                  ("63", 13, None, "history_only")):
            fact = facts[key]
            link = fact["shipment_link"]
            self.assertEqual(link["resolution"], state)
            self.assertEqual(link["reported_lot"], identify("inventory_items", original))
            self.assertEqual(link["archive_sha256"], self.proof["archive_sha256"])
            self.assertEqual(link["review_sha256"], digest(self.proof))
            self.assertEqual(fact["lot"], destination)
            line, = [r for r in plan["lines"] if r["line_id"] == fact["source"]]
            self.assertEqual(line["lot"], destination)
            self.assertEqual(line["line_total"], "4.0000")
            self.assertIn("verify_historical_deduction", line["reasons"])
            self.assertFalse(any(line[k] for k in ("reserved", "picked", "bridge", "historical", "uncovered")))

    def test_reject_unpinned_replayed_or_inconsistent_review(self):
        for change in (dict(installation=uid(400)), dict(archive_sha256=""), dict(audit_sha256=None),
                       dict(entries=[]), dict(entries=self.proof["entries"] * 2),
                       dict(reloaded_at="2025-12-11T09:00:00"), dict(extra=True)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                rehearse(self.raw, shipment_review=approved(dict(self.proof, **change)))
        for change in (dict(destination_id=None), dict(destination_id=13), dict(destination_id=True),
                       dict(order_item_id=707), dict(order_sha256=digest("changed order")),
                       dict(line_sha256=digest("changed line")), dict(original={}), dict(replacement={})):
            proof = deepcopy(self.proof)
            proof["entries"][0].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                rehearse(self.raw, shipment_review=approved(proof))
        for data in (self.raw, serialized(self.proof) + b" "):
            with self.assertRaises(ValueError):
                rehearse(self.raw, shipment_review=ShipmentReview(data=data, expected_sha256=digest(self.proof)))

    def test_reject_even_reapproved_ineligible_source(self):
        for stream, index, changes in (
                ("orders", 1, dict(order_direction="out")), ("orders", 1, dict(order_status="cancelled")),
                ("orders", 1, dict(order_status="packed")), ("orders", 1, dict(shipped_at=None)),
                ("orders", 1, dict(packed_at=None)), ("orders", 1, dict(bl_order_id=501)),
                ("orders", 1, dict(shipped_at=self.proof["reloaded_at"])),
                ("order_items", 1, dict(quantity_reserved=1)), ("order_items", 1, dict(quantity_picked=0)),
                ("order_items", 1, dict(quantity_packed=0)), ("order_items", 1, dict(quantity=2)),
                ("inventory_items", 0, dict(color_id=7)), ("inventory_items", 0, dict(condition="N")),
                ("inventory_items", 0, dict(part_id=None)), ("inventory_items", 0, dict(date_added=None)),
                ("inventory_items", 0, dict(bl_inventory_id=None)), ("parts", 0, dict(part_num="other"))):
            bundle, proof = reloaded_shipments()
            bundle["sources"][stream]["rows"][index].update(changes)
            refresh(bundle)
            for entry, line in zip(proof["entries"], bundle["sources"]["order_items"]["rows"][1:], strict=True):
                entry.update(line_sha256=digest(line), order_sha256=digest(bundle["sources"]["orders"]["rows"][1]))
            with self.subTest(stream=stream, changes=changes), self.assertRaises(ValueError):
                rehearse(serialized(bundle), shipment_review=approved(proof))

    def test_reject_disputed_line_custody_or_ambiguous_destination(self):
        for conflict in ("duplicate", "replacement", "reappeared", "line", "remote_line",
                         "archive", "shortage", "released", "active"):
            bundle, proof = reloaded_shipments()
            tables = {k: v["rows"] for k, v in bundle["sources"].items() if "rows" in v}
            if conflict in ("duplicate", "replacement", "reappeared"):
                copy = dict(tables["inventory_items"][0], inventory_id=14,
                            bl_inventory_id={"duplicate": 999, "replacement": 1012, "reappeared": 888}[conflict])
                tables["inventory_items"].append(copy)
            elif conflict == "archive":
                line = tables["order_items"][2]
                line.update(inventory_id=12)
                entry = proof["entries"][1]
                entry["original"].update(inventory_id=12)
                entry.update(replacement=proof["entries"][0]["replacement"], line_sha256=digest(line))
            elif conflict == "line":
                tables["order_items"].append(dict(tables["order_items"][1], order_item_id=64))
            elif conflict == "remote_line":
                for line, entry in zip(tables["order_items"][1:], proof["entries"], strict=True):
                    line.update(bl_order_item_id=123)
                    entry.update(line_sha256=digest(line))
            elif conflict == "shortage":
                tables["order_item_shortages"].append(dict(shortage_id=1, order_id=16, order_item_id=62,
                                                            required_qty=1, packed_qty=0, shortage_qty=1))
            else:
                tables["order_item_allocations"].append(dict(
                    tables["order_item_allocations"][0], allocation_id=72, order_item_id=62,
                    released_at=None if conflict == "active" else "2025-12-11T09:00:00"))
            refresh(bundle)
            raw = serialized(bundle)
            rehearse(raw)
            with self.subTest(conflict=conflict), self.assertRaises(ValueError):
                rehearse(raw, shipment_review=approved(proof))

    def test_same_register_required_for_pair_and_unreviewed_lines_stay_blocked(self):
        later = serialized(dict(self.bundle, snapshot=uid(203), captured_at="2026-01-03T10:00:00Z"))
        partial = dict(shipment_review=approved(dict(self.proof, entries=self.proof["entries"][:1])))
        self.assertEqual(len(exposure_report(self.raw, **partial)["unmatched_claims"]), 1)
        for options in ({}, partial):
            with self.assertRaises(ValueError):
                compare_snapshots(self.raw, later, earlier_options=self.options, later_options=options)
        result = compare_snapshots(self.raw, later, earlier_options=self.options, later_options=self.options)
        self.assertEqual(result["lots"]["new_packed_units"], 0)
        self.assertFalse(result["promotion_allowed"])
