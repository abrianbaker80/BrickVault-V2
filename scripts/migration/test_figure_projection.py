"""Verify individual intake, completion and shortage projections against original keys."""

from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import effects
import orders
from examples import uid
from figure_example import figure_example
from opening import opening_plan
from rehearse import main
from snapshot import decode, encode, identity
from test_delta import raw, updated


class FigureProjectionTests(TestCase):
    def reject_drift(self, bundle, group, change):
        stage = orders.stage_orders

        def altered(*args):
            result = stage(*args)
            change(result[group])
            return result

        with patch.object(orders, "stage_orders", altered), self.assertRaises(ValueError):
            opening_plan(raw(bundle))

    def test_pending_references_and_completed_destinations_are_checked_by_source(self):
        bundle = figure_example(later=True)
        opening_plan(raw(bundle))
        for field in ("source", "unit", "disposition", "completion", "lot", "original", "completed_at"):
            def exchange(rows):
                rows[0][field], rows[1][field] = rows[1][field], rows[0][field]

            with self.subTest(field=field):
                self.reject_drift(bundle, "figures", exchange)
        for field, value in (("number", "Other"), ("condition", "N"), ("intake", uid(777)), ("unit", True)):
            with self.subTest(field=field):
                self.reject_drift(bundle, "figures", lambda rows: rows[0].update({field: value}))

    def test_hold_and_receipt_exceptions_cannot_be_dropped(self):
        bundle = figure_example()
        self.reject_drift(bundle, "exceptions", lambda rows: rows.clear())
        receipts = "inventory_mutation_requests"
        bundle["sources"][receipts]["rows"][0]["has_response_payload"] = False
        updated(bundle, receipts)
        opening_plan(raw(bundle))
        stage = effects.stage_effects

        def altered(*args):
            result = stage(*args)
            receipt, = (r for r in result["rows"] if r["stream"] == receipts)
            receipt.update(reason="local_mutation_receipt", disposition="historical")
            result["exceptions"] = [e for e in result["exceptions"] if e["source"] != receipt["source"]]
            result["counts"]["historical"] += 1
            result["counts"]["fenced"] -= 1
            return result

        with patch.object(effects, "stage_effects", altered), self.assertRaises(ValueError):
            opening_plan(raw(bundle))

    def test_shortage_totals_cannot_hide_changed_evidence(self):
        bundle = figure_example()
        shortages = bundle["sources"]["order_item_shortages"]["rows"]
        for key, qty in ((1, 1), (2, 2)):
            shortages.append(dict(shortage_id=key, order_item_id=61, order_id=15,
                                  required_qty=qty + 1, packed_qty=1, shortage_qty=qty))
        updated(bundle, "order_item_shortages")
        opening_plan(raw(bundle))
        for field, value in (("order", uid(800)), ("line", uid(801)), ("packed", 0), ("required", 8)):
            with self.subTest(field=field):
                self.reject_drift(bundle, "shortages", lambda rows: rows[0].update({field: value}))

        def swap(rows):
            rows[0]["short"], rows[1]["short"] = rows[1]["short"], rows[0]["short"]

        self.reject_drift(bundle, "shortages", swap)

    def test_equal_held_count_does_not_hide_repair_and_arrival(self):
        with TemporaryDirectory() as name, redirect_stdout(StringIO()):
            a, b, detail, report = (str(Path(name) / k) for k in ("earlier", "later", "detail", "report"))
            self.assertEqual(main(["example", "--figures", a]), 0)
            self.assertEqual(main(["example", "--figures-later", b]), 0)
            self.assertEqual(main(["compare", a, b, detail]), 2)
            self.assertEqual(main(["reconcile", a, b, report]), 2)
            comparison = decode(Path(detail).read_bytes())
            summary = decode(Path(report).read_bytes())
            identify = identity(decode(Path(a).read_bytes())["installation"])
        trace = comparison["figure_custody"]
        self.assertEqual(trace["controls"], summary["changes"]["figure_custody"])
        self.assertEqual(trace["controls"]["transitions"], dict(unchanged_hold=1, held_to_completed=1, added=1))
        self.assertEqual(comparison["review"]["figure_custody"], 3)
        indexed = {row["source"]: row for row in trace["rows"]}
        for key, transition in ((5, "unchanged_hold"), (50, "held_to_completed"), (53, "added")):
            row = indexed[identify("pending_minifigures", uid(key))]
            self.assertEqual(row["transition"], transition)
            self.assertNotIn(row["source"], encode(summary))
            self.assertNotIn(uid(key), encode(trace))
        self.assertNotIn("Figure-3", encode(trace))
        for side in ("earlier", "later"):
            self.assertEqual(summary[side]["source_custody"]["awaiting_parts"], 2)
            self.assertEqual(summary[side]["exception_counts"]["verify_awaiting_parts_custody"], 2)
        for stream in ("lots", "placements"):
            self.assertEqual(comparison[stream]["new_packed_units"], 0)
            self.assertEqual(comparison[stream]["excess"], 1)
        self.assertFalse(trace["custody_verified"])
        self.assertFalse(any(value for key, value in summary.items() if key.endswith("_allowed")))
