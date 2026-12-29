"""One-sided observations in private comparisons, independently of movement and changed keys."""

from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from delta import compare_snapshots
from effects import ACKS, QUEUE, STEPS
from examples import delta_example, example, uid
from history import CACHE
from opening import opening_plan
from reconciliation import reconciliation_report
from review_register import review_register
from snapshot import decode, encode, identity
from test_delta import raw, updated
from test_review_register import inputs, saved
from test_snapshot import rows


class PresenceTests(TestCase):
    def inspect(self, first, second):
        pair, options = inputs(first, second)
        comparison, report = (decode(options[name]) for name in ("comparison", "report"))
        evidence = comparison["presence"]
        controls = evidence["controls"]
        self.assertEqual(controls, report["changes"]["presence"])
        register = review_register(*pair, **options)
        self.assertEqual(register, review_register(*pair, **options))
        self.assertEqual(register["outcome"], "hold")
        self.assertFalse(any(v for k, v in register.items() if k.endswith("_allowed")))
        self.assertEqual(register["comparison_review"], comparison["review"])
        cases = [r for r in register["cases"] if r["kind"] == "presence"]
        self.assertEqual(len(cases), register["counts"]["presence"])
        self.assertEqual(len(cases), controls["total"])
        self.assertEqual(len({r["case_id"] for r in cases}), len(cases))
        keys = [(r["stream"], r["source"]) for r in cases]
        self.assertEqual(keys, sorted(set(keys)))
        for index, (case, row) in enumerate(zip(cases, evidence["rows"], strict=True)):
            self.assertEqual((case["index"], case["status"]), (index, "pending"))
            self.assertEqual(row, {key: case[key] for key in row})
            added = row["transition"] == "added"
            self.assertEqual(row["side"], "later" if added else "earlier")
            self.assertEqual(row["before"] is None, added)
            self.assertEqual(row["after"] is None, not added)
            self.assertNotIn(row["source"], encode(report))
        for stream, counts in controls["streams"].items():
            for change in ("added", "removed"):
                count = sum(r["stream"] == stream and r["transition"] == change for r in cases)
                self.assertEqual(count, counts[change])
                if stream != "listing_bindings":
                    self.assertEqual(count, comparison["streams"].get(stream, {}).get(change, 0))
        for private in ("Fiction-1", "Sample-2", "original_key", "attempt_inventory_id", "bl_inventory_id",
                        "987654321", uid(900), uid(3), uid(2)):
            self.assertNotIn(private, encode(register))
            self.assertNotIn(private, encode(comparison))
        return comparison, {r["source"]: r for r in cases}

    def test_equal_stream_counts_preserve_both_operation_keys_and_missing_evidence(self):
        first, second = example(interrupted=True), example(interrupted=True)
        second.update(snapshot=uid(104), captured_at="2026-01-04T10:00:00Z")
        rows(second, QUEUE)[0].update(queue_id=120, inventory_id=None, attempt_inventory_id=987654321,
                                     has_dispatch_attempt=False, attempt_operation="DELETE")
        rows(second, STEPS)[0].update(step_id=121, operation_id=None)
        rows(second, ACKS)[0].update(acknowledgement_id=uid(900), queue_id=120)
        detail, cases = self.inspect(first, updated(second, QUEUE, STEPS, ACKS))
        self.assertEqual(detail["operation_evidence_changes"], [])
        self.assertEqual(len(cases), 6)
        identify = identity(first["installation"])
        for name, old, new in ((QUEUE, 10, 120), (STEPS, 12, 121), (ACKS, uid(3), uid(900))):
            self.assertEqual(cases[identify(name, old)]["transition"], "removed")
            self.assertEqual(cases[identify(name, new)]["transition"], "added")
        request = cases[identify(QUEUE, 120)]["after"]
        self.assertIsNone(request["target"])
        self.assertFalse(request["has_dispatch_attempt"])
        self.assertEqual(request["conflicting_action"], "DELETE")
        self.assertEqual(request["attempt_remote_lot"], identify(CACHE, 987654321))
        self.assertIsNone(cases[identify(STEPS, 121)]["after"]["operation"])
        self.assertEqual(cases[identify(ACKS, uid(900))]["after"]["queue"], identify(QUEUE, 120))

    def test_added_sibling_is_separate_from_a_retained_dispatch(self):
        later = delta_example()
        queue = rows(later, QUEUE)
        queue.append(dict(queue[0], queue_id=12))
        detail, cases = self.inspect(example(), updated(later, QUEUE))
        self.assertEqual(detail["review"], {})
        self.assertEqual(detail["operation_evidence_changes"], [])
        only, = cases.values()
        self.assertEqual(only["transition"], "added")
        self.assertTrue(only["after"]["has_remote_result"])

    def test_zero_lots_unknown_cost_and_all_owners_of_each_one_sided_listing(self):
        first, second = example(), delta_example()
        for side, bundle in enumerate((first, second)):
            lots = rows(bundle, "inventory_items")
            for index in range(3):
                lots.append(dict(lots[-1], inventory_id=2040 + 3 * side + index, location_id=None, quantity=0,
                                 bl_inventory_id=987654321 + side if index < 2 else None,
                                 cost_per_unit="0.0000" if side else None, price_paid=None))
            updated(bundle, "inventory_items")
        detail, cases = self.inspect(first, second)
        self.assertEqual(len(cases), 8)
        self.assertEqual(detail["listing_binding_changes"], [])
        self.assertEqual(detail["movement_trace"], dict(lots=[], placements=[]))
        self.assertEqual(detail["lots"]["new_packed_units"], 1)
        identify = identity(first["installation"])
        for side, key in enumerate(("before", "after")):
            source = identify(CACHE, 987654321 + side)
            owners = cases[source][key]
            lots = [identify("inventory_items", 2040 + 3 * side + i) for i in range(3)]
            self.assertEqual([r["lot"] for r in owners], sorted(lots[:2]))
            for owner in owners:
                self.assertEqual((owner["quantity"], owner["cost_per_unit"]), (0, "0.0000" if side else None))
                self.assertIsNone(owner["cost_currency"])
                self.assertEqual(cases[owner["lot"]][key]["listing"], source)
            self.assertIsNone(cases[lots[2]][key]["listing"])

    def test_replaced_lot_under_retained_listing_keeps_one_shared_binding_change(self):
        later = delta_example()
        rows(later, "inventory_items")[1]["inventory_id"] = 14
        rows(later, "inventory_locations")[2]["inventory_id"] = 14
        detail, cases = self.inspect(example(), updated(later, "inventory_items", "inventory_locations"))
        binding, = detail["listing_binding_changes"]
        self.assertEqual(len(cases), 2)
        self.assertEqual({c["stream"] for c in cases.values()}, {"inventory_items"})
        for row in cases.values():
            self.assertEqual((row["before"] or row["after"])["listing"], binding["listing"])

    def test_one_lot_can_lose_one_listing_and_gain_another_without_any_lot_addition(self):
        later = delta_example()
        rows(later, "inventory_items")[1]["bl_inventory_id"] = 987654321
        detail, cases = self.inspect(example(), updated(later, "inventory_items"))
        self.assertEqual(detail["listing_binding_changes"], [])
        self.assertEqual(detail["presence"]["controls"]["streams"]["inventory_items"], dict(added=0, removed=0))
        self.assertEqual({row["stream"] for row in cases.values()}, {"listing_bindings"})
        identify = identity(later["installation"])
        old, = cases[identify(CACHE, 1012)]["before"]
        new, = cases[identify(CACHE, 987654321)]["after"]
        self.assertEqual(old["lot"], new["lot"])
        self.assertEqual(old["lot"], identify("inventory_items", 12))

    def test_shared_only_pairs_keep_the_original_comparison_and_summary_shape(self):
        later = delta_example()
        rows(later, QUEUE)[0].update(operation="DELETE", attempt_operation="DELETE")
        pair, options = inputs(example(), updated(later, QUEUE))
        self.assertNotIn("presence", decode(options["comparison"]))
        self.assertNotIn("presence", decode(options["report"])["changes"])
        self.assertEqual(review_register(*pair, **options)["counts"]["presence"], 0)

    def test_missing_normalized_fact_or_source_cannot_become_a_removed_key(self):
        pair = raw(example()), raw(delta_example())
        for field in ("fact", "state", "source", "money"):
            plans = list(map(opening_plan, pair))
            queue = next(r for r in plans[1]["sources"] if r["stream"] == QUEUE)
            if field == "source":
                plans[1]["sources"].remove(queue)
            elif field == "money":
                lot = next(r for r in plans[1]["sources"] if r["stream"] == "inventory_items")
                del lot["fact"]["money"]
            elif field == "state":
                del queue["fact"][field]
            else:
                del queue[field]
            with self.subTest(field=field), patch("delta.opening_plan", side_effect=plans):
                with self.assertRaises(ValueError):
                    compare_snapshots(*pair)

    def test_omitted_changed_or_unbalanced_evidence_cannot_reach_register(self):
        later = delta_example()
        rows(later, QUEUE)[0]["queue_id"] = 12
        pair, options = inputs(example(), updated(later, QUEUE))
        original = decode(options["comparison"])
        for mutate in (lambda d: d.pop("presence"), lambda d: d["presence"]["rows"].reverse(),
                       lambda d: d["presence"]["controls"].update(total=0)):
            altered = deepcopy(original)
            mutate(altered)
            with self.assertRaises(ValueError):
                review_register(*pair, **dict(options, comparison=saved(altered)))
        altered = deepcopy(original)
        altered["presence"]["controls"]["streams"][QUEUE]["removed"] = 0
        with patch("reconciliation.compare_snapshots", return_value=altered), self.assertRaises(ValueError):
            reconciliation_report(*pair, comparison=saved(altered))
        summary = decode(options["report"])
        summary["changes"]["presence"]["total"] = 42
        with self.assertRaises(ValueError):
            review_register(*pair, **dict(options, report=saved(summary)))
