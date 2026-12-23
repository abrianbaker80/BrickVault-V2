"""Adversarial pairs of fictional, validated opening facts for local asking prices."""

from copy import deepcopy
from datetime import datetime
from unittest import TestCase

from asking_prices import compare_asks
from delta import _facts
from examples import example, history_and_pending, uid
from history import CHANGES, RECOMMENDATIONS
from opening import opening_plan
from snapshot import encode, identity
from test_delta import raw, updated
from test_snapshot import rows


identify = identity(uid(100))
LOTS = "inventory_items"


def sample():
    bundle = example()
    rows(bundle, CHANGES).extend(history_and_pending()[CHANGES])
    return bundle


def compare(first, second=None, rebound=()):
    def facts(bundle):
        return _facts(opening_plan(raw(updated(bundle, LOTS, "inventory_locations", CHANGES, RECOMMENDATIONS))))

    left = facts(first)
    second = dict(second or first, snapshot=uid(106), captured_at="2026-01-05T12:00:00Z")
    right = facts(second)
    return compare_asks(left, right, {identify(LOTS, key) for key in rebound},
                        datetime.fromisoformat(first["captured_at"]), datetime.fromisoformat(second["captured_at"]))


class AskingPriceTests(TestCase):
    def test_sparse_history_at_creation_and_format_only_differences_preserve_text(self):
        first, second = sample(), sample()
        rows(second, LOTS)[0].update(price_per_unit="4", price_currency="EUR", price_paid="5.00")
        rows(second, CHANGES)[0].update(old_price="3.75", new_price="4.0", changed_at="2026-01-01T10:00:00.000")
        rows(second, RECOMMENDATIONS).extend(history_and_pending()[RECOMMENDATIONS])
        result = compare(first, second)
        self.assertEqual(result, compare(first, second))
        self.assertFalse(result["posting_allowed"] or result["publish_allowed"])
        self.assertIsNone(result["currency"])
        controls = result["controls"]
        self.assertEqual(controls["earlier"], controls["later"])
        self.assertEqual(controls["later"], dict(lots=3, known=3, null=0, zero=0, with_history=1, without_history=2,
                                                  history_rows=1, orphan_history_rows=0))
        self.assertEqual(controls["history_transitions"], dict(unchanged=1))
        self.assertEqual(controls["review_lots"], 0)
        row, = result["rows"]
        self.assertEqual(row["lot"], identify(LOTS, 11))
        self.assertEqual(row["transition"], "unchanged")
        self.assertEqual(row["earlier"]["price_per_unit"], "4.0000")
        self.assertEqual(row["later"]["price_per_unit"], "4")
        old, = row["earlier"]["history"]
        new, = row["later"]["history"]
        self.assertEqual((old["source"], new["source"]), (identify(CHANGES, 81),) * 2)
        self.assertEqual((old["old_price"], new["old_price"]), ("3.7500", "3.75"))
        self.assertEqual(new["changed_fields"], [])
        for private in ("Fiction-1", "CAD", "EUR", "ANCHOR", "1.2320", "Example Blue", uid(100)):
            self.assertNotIn(private, encode(result))

    def test_equal_totals_cannot_hide_opposing_asks_or_zero_and_null(self):
        for old, new in (((None, "0.0000"), ("0", None)), (("2.0001", "4.0001"), ("2.0002", "4"))):
            first, second = example(), example()
            for bundle, values in ((first, old), (second, new)):
                for lot, price in zip(rows(bundle, LOTS)[1:], values):
                    lot["price_per_unit"] = price
            result = compare(first, second)
            controls = result["controls"]
            self.assertEqual(controls["review_lots"], 2)
            self.assertEqual(controls["reason_counts"], dict(changed_ask=2))
            self.assertEqual(controls["transitions"], dict(changed=2, unchanged=1))
            self.assertEqual(controls["earlier"], controls["later"])
            self.assertEqual(controls["later"]["null"], int(None in old))
            self.assertEqual(controls["later"]["zero"], int("0" in new))
            self.assertEqual(controls["later"]["known"], 3 - int(None in old))
            self.assertTrue(all(row["transition"] == "changed" for row in result["rows"]))

    def test_new_and_removed_keys_are_not_a_reprice_and_rebindings_need_review(self):
        second = example()
        rows(second, LOTS)[-1].update(inventory_id=14, price_per_unit=None)
        rows(second, "inventory_locations")[-1]["inventory_id"] = 14
        result = compare(example(), second)
        self.assertEqual(result["controls"]["review_lots"], 0)
        added = next(row for row in result["rows"] if row["transition"] == "added")
        self.assertFalse(added["earlier"]["present"])
        self.assertTrue(added["later"]["present"])
        self.assertIsNone(added["later"]["price_per_unit"])
        self.assertEqual(result["controls"]["transitions"], dict(added=1, removed=1, unchanged=2))
        rows(second, LOTS)[0].update(date_added="2026-01-03T10:00:00", price_per_unit="15")
        result = compare(example(), second, rebound=(11,))
        self.assertEqual(result["controls"]["reason_counts"], dict(rebound_lot=1))
        self.assertEqual(result["controls"]["review_lots"], 1)
        self.assertNotIn("changed", result["controls"]["transitions"])

    def test_retargeted_source_counts_once_and_flags_both_lots(self):
        second = sample()
        rows(second, CHANGES)[0].update(inventory_id=12, old_price=None, new_price="9",
                                        changed_at="2026-01-01T11:00:00")
        result = compare(sample(), second)
        self.assertEqual(result["controls"]["history_transitions"], dict(changed=1))
        self.assertEqual(result["controls"]["reason_counts"], dict(changed_history=2))
        self.assertEqual(result["controls"]["review_lots"], 2)
        for row in result["rows"]:
            event, = row["earlier"]["history"] + row["later"]["history"]
            self.assertEqual(event["source"], identify(CHANGES, 81))
            self.assertEqual(event["changed_fields"], ["lot", "old_price", "new_price", "changed_at"])

    def test_history_substitution_and_orphans_do_not_cancel_or_grant_coverage(self):
        second = sample()
        rows(second, CHANGES)[0]["price_history_id"] = 82
        result = compare(sample(), second)
        self.assertEqual(result["controls"]["history_transitions"], dict(added=1, removed=1))
        self.assertEqual(result["controls"]["review_lots"], 1)
        self.assertEqual(result["controls"]["reason_counts"], dict(added_history=1, removed_history=1))
        rows(second, CHANGES)[0]["inventory_id"] = 99
        orphan = compare(second)
        row, = orphan["rows"]
        self.assertEqual(row["lot"], identify(LOTS, 99))
        self.assertEqual(row["transition"], "orphan")
        self.assertEqual(row["reasons"], ["orphan_history"])
        self.assertEqual(orphan["controls"]["earlier"]["with_history"], 0)
        self.assertEqual(orphan["controls"]["later"]["orphan_history_rows"], 1)

    def test_local_time_boundaries_include_utc_plus_fourteen_and_pre_creation(self):
        for when, expected in (("2026-01-01T09:59:59", ["before_lot_creation"]),
                               ("2026-01-03T00:00:00", []), ("2026-01-03T00:00:00.000001", ["after_capture"])):
            bundle = sample()
            rows(bundle, CHANGES)[0]["changed_at"] = when
            row, = compare(bundle)["rows"]
            self.assertEqual(row["earlier"]["reasons"], expected)
            self.assertNotIn("after_capture", row["later"]["reasons"])

    def test_ties_have_no_assumed_order_or_unique_latest(self):
        bundle = sample()
        events = rows(bundle, CHANGES)
        events.append(dict(events[0], price_history_id=82, new_price="5", changed_at="2026-01-01T10:00:00.0"))
        result = compare(bundle)
        events.reverse()
        self.assertEqual(result, compare(bundle))
        row, = result["rows"]
        self.assertEqual(row["reasons"], ["ambiguous_latest"])
        self.assertTrue(all(e["reasons"] == ["ambiguous_latest"] for e in row["earlier"]["history"]))
        events.append(dict(events[0], price_history_id=83, old_price="8", new_price="4",
                           changed_at="2026-01-01T11:00:00"))
        row, = compare(bundle)["rows"]
        self.assertEqual(row["reasons"], ["ambiguous_history_order"])

    def test_ineligible_future_prices_cannot_mask_or_create_disagreement(self):
        for latest, future in (("5", "4"), ("4", "5")):
            bundle = sample()
            events = rows(bundle, CHANGES)
            events[0]["new_price"] = latest
            events.append(dict(events[0], price_history_id=82, old_price="8", new_price=future,
                               changed_at="2026-01-10T09:30:00"))
            row, = compare(bundle)["rows"]
            for side in ("earlier", "later"):
                valid, invalid = row[side]["history"]
                self.assertEqual(invalid["reasons"], ["after_capture"])
                self.assertEqual(valid["reasons"], ["latest_ask_disagrees"] if latest == "5" else [])

    def test_reused_key_does_not_inherit_previous_occupants_price_chain(self):
        later = sample()
        rows(later, LOTS)[0]["date_added"] = "2026-01-03T10:00:00"
        events = rows(later, CHANGES)
        events.append(dict(events[0], price_history_id=82, old_price="9", new_price="4",
                           changed_at="2026-01-04T10:00:00"))
        row, = compare(sample(), later, rebound=(11,))["rows"]
        old, current = row["later"]["history"]
        self.assertEqual(old["reasons"], ["before_lot_creation"])
        self.assertEqual(current["reasons"], ["added_history"])
        self.assertEqual(row["transition"], "rebound")
        self.assertNotIn("history_gap", row["reasons"])

    def test_undated_lot_cannot_establish_history_continuity(self):
        bundle = sample()
        rows(bundle, LOTS)[0]["date_added"] = None
        result = compare(bundle)
        self.assertEqual(result["controls"]["review_lots"], 1)
        self.assertEqual(result["controls"]["reason_counts"], dict(unknown_lot_creation=1))
        row, = result["rows"]
        self.assertEqual(row["earlier"]["history"][0]["reasons"], ["unknown_lot_creation"])

    def test_apparent_gaps_and_unknowns_are_distinct_from_price_disagreement(self):
        bundle = sample()
        events = rows(bundle, CHANGES)
        events.append(dict(events[0], price_history_id=82, old_price="0", new_price="5",
                           changed_at="2026-01-01T11:00:00"))
        result = compare(bundle)
        self.assertEqual(result["controls"]["reason_counts"], dict(history_gap=1, latest_ask_disagrees=1))
        self.assertEqual(result["controls"]["review_lots"], 1)
        next_bundle = deepcopy(bundle)
        rows(next_bundle, LOTS)[0]["price_per_unit"] = None
        rows(next_bundle, CHANGES)[1]["old_price"] = None
        row, = compare(bundle, next_bundle)["rows"]
        self.assertEqual(row["later"]["reasons"],
                         ["changed_history", "latest_ask_unavailable", "unknown_previous_price"])
        self.assertIn("changed_ask", row["reasons"])
