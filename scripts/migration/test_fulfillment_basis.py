"""Every projected cost follows a specific active order allocation."""

from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import rehearse

from examples import example
from fulfillment_basis import check_basis, expected_basis
from opening import opening_plan, receipt
from opening_costs import cost_report
from opening_custody import check_custody, expected_custody
from snapshot import decode
from verify_fulfillment_basis import shared_bin
from verify_opening_cost import _terms
from verify_opening_custody import capture, disputed_examples, snapshot


def priced(raw, rate="0.001"):
    plan = opening_plan(raw)
    projection = cost_report(plan, _terms(plan, "parts", rate)) if rate else None
    custody = expected_custody(plan, projection)
    return plan, custody, expected_basis(plan, custody)


class FulfillmentBasisTests(TestCase):
    def test_shared_bin_picks_and_build_holds(self):
        plan, custody, rows = priced(shared_bin())
        self.assertEqual([r["claim_slots"] for r in rows], ["{[1,4)}", "{[4,6)}"])
        self.assertEqual(len({r["order_id"] for r in rows}), 2)
        summary = check_basis(plan, custody, rows)
        self.assertEqual(summary["declared_usd"], "0.005")
        self.assertEqual(summary["picked_within_declared_usd"], "0.001")
        self.assertEqual(summary["declared_units"], 5)
        custody["assignments"].reverse()
        self.assertEqual(expected_basis(plan, custody), rows)

    def test_no_rate_does_not_reuse_legacy_cost_or_infer_zero(self):
        plan, custody, rows = priced(shared_bin(), None)
        self.assertTrue(all(r["coverage"] == "undeclared" and r["claim_slots"] for r in rows))
        self.assertTrue(all(r["item_cost_minor"] is None and r["picked_cost_minor"] is None for r in rows))
        summary = check_basis(plan, custody, rows)
        self.assertEqual(summary["undeclared_units"], 5)
        self.assertIsNone(summary["declared_usd"])

    def test_consumed_or_cancelled_is_not_new_shipment_cost(self):
        for raw in (capture(2), capture(3), *(raw for label, raw, _, _ in disputed_examples()
                                             if label.startswith("released"))):
            plan, custody, rows = priced(raw)
            self.assertEqual(rows, [])
            self.assertEqual(check_basis(plan, custody, rows)["reserved_units"], 0)

    def test_disputed_or_orphan_demand_stays_in_the_count_without_slots(self):
        for placement in (33, 9999):
            bundle = example()
            bundle["sources"]["order_item_allocations"]["rows"][0]["inventory_location_id"] = placement
            plan, custody, rows = priced(snapshot(bundle))
            self.assertEqual(check_basis(plan, custody, rows)["review_units"], 1)
            self.assertIsNone(rows[0]["claim_slots"])
            self.assertIsNone(rows[0]["item_cost_minor"])

    def test_ledger_exit_status_at_the_allocation_limit(self):
        for units, status in ((1_000_000, 0), (1_000_001, 2)):
            bundle = example()
            source = bundle["sources"]
            source["inventory_items"]["rows"][0]["quantity"] = units + 2
            source["inventory_locations"]["rows"][0]["quantity"] = units + 1
            source["order_items"]["rows"][0].update(quantity=units, quantity_reserved=units)
            source["order_item_allocations"]["rows"][0]["quantity_reserved"] = units
            raw = snapshot(bundle)
            plan, custody, rows = priced(raw, None)
            summary = check_custody(plan, None, custody)
            summary["fulfillment_basis"] = check_basis(plan, custody, rows)
            self.assertEqual(summary["fulfillment_basis"]["outside_limit_units"], units if status else 0)
            self.assertEqual(rows[0]["claim_slots"] is None, bool(status))
            result = dict(receipt(plan), position_custody=summary, independent_databases=2, verified_retry=True)
            self.assertFalse(result["exception_counts"] or result["fenced_lines"] or summary["review_units"])
            with TemporaryDirectory() as folder, redirect_stdout(StringIO()) as message:
                path = Path(folder) / "source.json"
                path.write_bytes(raw)
                with patch("ledger.rehearse_ledger", return_value=result):
                    self.assertEqual(rehearse.main(["ledger", str(path), str(path) + ".result"]), status)
                self.assertEqual("Review required" in message.getvalue(), bool(status))

    def test_split_line_claims_are_separate_even_when_they_share_the_order(self):
        bundle = decode(shared_bin())
        claims = bundle["sources"]["order_item_allocations"]["rows"]
        claims[0]["quantity_reserved"] = 2
        claims.append(dict(claims[0], allocation_id=73, inventory_location_id=32,
                           quantity_reserved=1, quantity_picked=0))
        plan, custody, rows = priced(snapshot(bundle), "0.017")
        self.assertEqual(len({r["position_id"] for r in rows}), 2)
        self.assertEqual(len({r["claim_id"] for r in rows}), 3)
        self.assertEqual(check_basis(plan, custody, rows)["declared_usd"], "0.085")

    def test_swapped_evidence_duplicate_or_unknown_field_fails_even_with_same_total(self):
        plan, custody, rows = priced(shared_bin())
        for key in ("order_id", "line_id", "claim_id", "claim_slots", "item_cost_minor", "picked_cost_minor"):
            changed = deepcopy(rows)
            changed[0][key], changed[1][key] = changed[1][key], changed[0][key]
            with self.subTest(key=key), self.assertRaises(ValueError):
                check_basis(plan, custody, changed)
        for changed in (rows[:1], rows * 2, [dict(rows[0], picked=True), rows[1]],
                        [dict(rows[0], posted=True), rows[1]]):
            with self.assertRaises(ValueError):
                check_basis(plan, custody, changed)
