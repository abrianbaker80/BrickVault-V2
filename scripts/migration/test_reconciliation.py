"""Operator summaries stay aggregate, reproducible and blocked even on a clean delta."""

from hashlib import sha256
from unittest import TestCase
from unittest.mock import patch

from delta import compare_snapshots
from effects import ACKS, QUEUE, STEPS
from examples import delta_example, example, listing_example, uid
from purchase_example import purchase_example
import reconciliation
from reconciliation import reconciliation_report
from snapshot import encode, identity
from test_delta import raw, updated
from test_snapshot import rows


def comparison_bytes(delta):
    return (encode(delta) + "\n").encode()


class ReconciliationTests(TestCase):
    def test_balanced_movement_does_not_confirm_physical_custody_or_release(self):
        earlier, later = raw(example()), raw(delta_example())
        comparison = comparison_bytes(compare_snapshots(earlier, later))
        result = reconciliation_report(earlier, later)
        self.assertEqual(encode(result), encode(reconciliation_report(earlier, later, comparison=comparison)))
        self.assertEqual(result["changes"]["movement_trace"],
                         dict(lots=0, placements=0, comparison_sha256=sha256(comparison).hexdigest()))
        self.assertTrue(result["review"])
        for key in ("opening_allowed", "publish_allowed", "promotion_allowed", "posting_allowed", "replay_allowed"):
            self.assertIs(result[key], False)
        self.assertTrue({"physical_custody", "live_listings_and_orders", "cutover_authorization"}
                        <= set(result["outstanding_evidence"]))
        first, second = result["earlier"], result["later"]
        self.assertEqual(first["input_sha256"], sha256(earlier).hexdigest())
        self.assertEqual(second["input_sha256"], sha256(later).hexdigest())
        self.assertEqual(result["changes"]["review"], {})
        self.assertEqual(result["changes"]["lots"]["new_packed_units"], 1)
        self.assertEqual(first["stock"]["paid_value_by_currency"], {"CAD": "3.69", "USD": "4.00"})
        self.assertEqual(second["stock"]["paid_value_by_currency"], {"CAD": "2.46", "USD": "4.00"})
        self.assertEqual(second["stock"]["unknown_cost_units"], 2)
        self.assertEqual(second["stock"]["legacy_cost_units"], 2)
        self.assertEqual(second["stock"]["active_build_units"], 1)
        self.assertEqual(second["source_custody"]["packed"], 1)
        self.assertEqual(second["custody"], dict(ordered=2, reserved=1, picked=0, uncovered=0, bridge=0, historical=1))
        self.assertIsNone(first["effects"][ACKS])
        self.assertEqual(first["effects"][STEPS], dict(historical=0, fenced=0))
        self.assertEqual(first["effects"][QUEUE], dict(historical=1, fenced=0))

    def test_wrong_bin_and_cache_overstatement_are_still_visible(self):
        earlier, later = raw(listing_example()), raw(delta_example(wrong_bin=True))
        delta = compare_snapshots(earlier, later)
        comparison = comparison_bytes(delta)
        result = reconciliation_report(earlier, later, comparison=comparison)
        self.assertEqual(encode(result), encode(reconciliation_report(earlier, later)))
        self.assertEqual(delta["plans"], [result[side]["plan_sha256"] for side in ("earlier", "later")])
        self.assertEqual(result["changes"]["movement_trace"],
                         dict(lots=0, placements=2, comparison_sha256=sha256(comparison).hexdigest()))
        identify = identity(listing_example()["installation"])
        for key in (31, 32):
            placement = identify("inventory_locations", key)
            self.assertIn(placement, encode(delta["movement_trace"]["placements"]))
            self.assertNotIn(placement, encode(result))
        self.assertNotIn(identify("inventory_items", 11), encode(result))
        self.assertEqual(result["changes"]["review"]["unexplained_placements"], 2)
        self.assertEqual(result["changes"]["lots"]["unresolved_keys"], 0)
        listing = result["earlier"]["listing"]
        self.assertEqual(listing["above_unclaimed_units"], 1)
        self.assertEqual(listing["claim_totals"]["customer"], 1)
        self.assertFalse(listing["visibility_verified"] or listing["live_quantity_verified"])
        self.assertEqual(result["later"]["exception_counts"]["combined_holds_exceed_stock"], 1)
        self.assertEqual(result["later"]["fenced_lines"], 1)

    def test_comparison_must_match_exact_saved_bytes_for_this_pair(self):
        earlier, later = raw(example()), raw(delta_example(wrong_bin=True))
        delta = compare_snapshots(earlier, later)
        saved = comparison_bytes(delta)
        # Swap just the trace entries, preserving both totals and both digests.
        altered = dict(delta["movement_trace"])
        altered["placements"] = altered["placements"][::-1]
        for label, supplied in (
            ("missing newline", saved[:-1]),
            ("extra newline", saved + b"\n"),
            ("text", saved.decode()),
            ("different pair", comparison_bytes(compare_snapshots(earlier, raw(delta_example())))),
            ("swapped plans", comparison_bytes(dict(delta, plans=delta["plans"][::-1]))),
            ("changed trace", comparison_bytes(dict(delta, movement_trace=altered))),
        ):
            with self.subTest(label=label), self.assertRaises(ValueError):
                reconciliation_report(earlier, later, comparison=supplied)

    def test_comparison_plan_digests_must_agree_with_independent_openings(self):
        first, second = raw(example()), raw(delta_example())
        delta = compare_snapshots(first, second)
        for index in (0, 1):
            plans = list(delta["plans"])
            plans[index] = "0" * 64
            corrupted = dict(delta, plans=plans)
            with self.subTest(index=index), patch.object(reconciliation, "compare_snapshots", return_value=corrupted):
                # Even a byte-identical comparison cannot validate its own plan digests.
                with self.assertRaises(ValueError):
                    reconciliation_report(first, second, comparison=comparison_bytes(corrupted))

    def test_equal_totals_do_not_cancel_unlocated_and_overplaced_stock(self):
        later = delta_example()
        left, right = rows(later, "inventory_locations")[-2:]
        left["quantity"], right["quantity"] = 0, 2
        result = reconciliation_report(raw(example()), raw(updated(later, "inventory_locations")))
        stock = result["later"]["stock"]
        self.assertEqual(stock["recorded_units"], stock["placed_units"])
        self.assertEqual(stock["unlocated_units"], 1)
        self.assertEqual(stock["overplaced_lot_units"], 1)

    def test_fenced_dispatch_purchase_and_packed_custody_without_row_identifiers(self):
        earlier = example(interrupted=True)
        later = purchase_example(interrupted=True)
        later["captured_at"] = "2026-01-05T10:00:00Z"
        rows(later, QUEUE)[0]["has_remote_result"] = False
        rows(later, "orders")[0]["bl_order_id"] = 123456789123
        result = reconciliation_report(raw(earlier), raw(updated(later, QUEUE, "orders")))
        side = result["later"]
        self.assertEqual(side["effects"][ACKS], dict(historical=1, fenced=0))
        for stream in (QUEUE, STEPS, "client_inventory", "client_workbench"):
            self.assertEqual(side["effects"][stream], dict(historical=0, fenced=1))
        self.assertEqual(result["changes"]["operation_evidence_changes"], 1)
        self.assertEqual(side["order_dispositions"]["purchase_review"], 2)
        self.assertEqual(side["purchases"]["ordered_units"], 6)
        self.assertEqual(side["purchases"]["unexplained_amounts"], 1)
        self.assertEqual(side["source_custody"]["awaiting_parts"], 1)
        self.assertEqual(side["custody"]["bridge"], 1)
        self.assertEqual(side["custody"]["historical"], 0)
        for value in ("123456789123", "Fiction-1", "A-01", uid(100), uid(7),
                      identity(earlier["installation"])(QUEUE, 10), "remote_order", "request_id"):
            self.assertNotIn(value, encode(result))

    def test_requires_original_verified_inputs_in_order(self):
        first, second = raw(example()), raw(delta_example())
        for earlier, later in ((second, first), (first, first), (example(), second)):
            with self.assertRaises(ValueError):
                reconciliation_report(earlier, later)
        for key in ("earlier_options", "later_options"):
            with self.assertRaises(ValueError):
                reconciliation_report(first, second, **{key: {"approved_schema": "0" * 64}})

    def test_mismatched_evidence_digests_are_rejected(self):
        first, second = raw(example()), raw(delta_example())
        for name, field in (("compare_snapshots", "inputs"), ("exposure_report", "input_sha256"),
                            ("purchase_report", "input_sha256"), ("purchase_report", "plan_sha256")):
            original = getattr(reconciliation, name)

            def corrupt(*args, **kwargs):
                return {**original(*args, **kwargs), field: "0" * 64}

            with self.subTest(name=name, field=field), patch.object(reconciliation, name, corrupt):
                with self.assertRaises(ValueError):
                    reconciliation_report(first, second)
