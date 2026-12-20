"""Keep review cases aligned with the original price, figure and packing observations."""

from unittest import TestCase

from examples import changed_asks_example, example, packing_example
from figure_example import figure_example
from review_register import review_register
from review_sheet import review_sheet
from snapshot import decode, encode
from test_delta import updated
from test_review_register import inputs, saved


class HistoryCases(TestCase):
    def inspect(self, earlier, later):
        pair, options = inputs(earlier, later)
        report = decode(options["comparison"])
        register = review_register(*pair, **options)
        self.assertEqual(register, review_register(*pair, **options))
        self.assertEqual(register["outcome"], "hold")
        for action in ("opening", "posting", "promotion", "publish", "replay"):
            self.assertIs(register[action + "_allowed"], False)
        sheet = review_sheet(*pair, **options).decode()
        self.assertIn("Cutover on hold", sheet)
        self.assertEqual(sheet.count("<article>"), len(register["cases"]))
        verified = {}
        for kind, name in (("ask", "asking_prices"), ("figure", "figure_custody"), ("packing", "packing_history")):
            cases = [r for r in register["cases"] if r["kind"] == kind]
            rows = report[name]["rows"]
            indices = [i for i, row in enumerate(rows) if row["reasons"]]
            self.assertEqual([r["index"] for r in cases], indices)
            self.assertEqual(register["counts"][kind], len(indices))
            for case in cases:
                row = rows[case["index"]]
                self.assertEqual((case["side"], case["status"]), ("pair", "pending"))
                self.assertEqual(case["source"], row["lot"] if kind == "ask" else row["source"])
                self.assertEqual((case["before"], case["after"]), (row["earlier"], row["later"]))
                self.assertEqual(case["reasons"], row["reasons"])
                self.assertEqual(sheet.count(case["case_id"]), 1)
            verified[kind] = cases
        for private in ("Fiction-1", "original_key", "8123456789", "Figure-3"):
            self.assertNotIn(private, sheet)
            self.assertNotIn(private, encode(register))
        return verified, sheet

    def test_revised_asks_with_and_without_price_history(self):
        cases, page = self.inspect(example(), changed_asks_example())
        asks = cases["ask"]
        self.assertEqual(len(asks), 2)
        self.assertTrue(all(r["currency"] is None and r["transition"] == "changed" for r in asks))
        self.assertCountEqual([len(r["after"]["history"]) for r in asks], [0, 1])
        self.assertCountEqual([r["after"]["price_per_unit"] for r in asks], ["4.0001", "9.5000"])
        for term in ("Asking price reviews", "4.0001", "9.5000", "4.0000", "9.0000"):
            self.assertIn(term, page)

    def test_price_missing_zero_and_equivalent_decimal_text(self):
        second = changed_asks_example()
        lots = second["sources"]["inventory_items"]["rows"]
        lots[0]["price_per_unit"] = "0.0000"
        lots[1]["price_per_unit"] = None
        cases, page = self.inspect(example(), updated(second, "inventory_items"))
        self.assertCountEqual([r["after"]["price_per_unit"] for r in cases["ask"]], [None, "0.0000"])
        self.assertIn("0.0000", page)
        lots[0]["price_per_unit"] = "4"
        cases, _ = self.inspect(example(), updated(second, "inventory_items"))
        self.assertEqual(len(cases["ask"]), 1)
        self.assertIsNone(cases["ask"][0]["after"]["price_per_unit"])

    def test_one_repair_one_held_sibling_and_a_separate_new_arrival(self):
        cases, page = self.inspect(figure_example(), figure_example(later=True))
        by_change = {r["transition"]: r for r in cases["figure"]}
        self.assertEqual(len(cases["figure"]), len(by_change))
        self.assertEqual(set(by_change), {"added", "held_to_completed", "unchanged_hold"})
        self.assertIsNone(by_change["added"]["before"])
        completed = by_change["held_to_completed"]
        self.assertIn("completion_receipt", completed["changed_fields"])
        held = by_change["unchanged_hold"]
        self.assertEqual(held["before"]["intake"], completed["before"]["intake"])
        self.assertNotEqual(held["source"], completed["source"])
        self.assertIsNone(held["after"]["completion"])
        self.assertIn("Figure custody reviews", page)

    def test_packing_disputes_keep_nonconsecutive_indices_and_deletion_references(self):
        cases, page = self.inspect(packing_example(), packing_example(later=True))
        disputed = cases["packing"]
        self.assertEqual([r["index"] for r in disputed], [0, 2])
        self.assertEqual({r["classification"] for r in disputed}, {"disputed"})
        self.assertEqual({r["after"]["units"] for r in disputed}, {2, 3})
        self.assertTrue(all(r["before"]["recorded_deletions"] for r in disputed))
        self.assertIn("Packing disputes", page)
        self.assertIn("Unverified stock use", page)
        self.assertIn("packing_history.rows[2]", page)
        self.assertNotIn("packing_history.rows[1]", page)
        self.assertIn("Do not add or deduct these units.", page)

    def test_missing_deletion_result_and_later_packing_conflict_are_distinct(self):
        first, second = packing_example(), packing_example(later=True)
        deletion = next(r for r in second["sources"]["sync_queue"]["rows"] if r["queue_id"] == 11)
        deletion["has_remote_result"] = False
        for allocation in second["sources"]["order_item_allocations"]["rows"]:
            if allocation["quantity_packed"] in (2, 3):
                allocation["is_substitution"] = True
        cases, page = self.inspect(first, updated(second, "sync_queue", "order_item_allocations"))
        self.assertEqual(len(cases["packing"]), 2)
        for case in cases["packing"]:
            self.assertTrue(case["before"]["recorded_deletions"])
            self.assertNotIn("recorded_deletions", case["after"])
            self.assertNotIn("allocation_conflict", case["before"]["reasons"])
            self.assertIn("allocation_conflict", case["after"]["reasons"])
        self.assertIn("Zero means no qualifying historical link", page)
        self.assertIn("A deletion attempt may still be recorded", page)
        self.assertIn("Linked historical deletion requests</th><td><bdi>1</bdi></td><td><bdi>0</bdi>", page)
        self.assertIn("Packing flags</th><td><bdi>Independent hold · Missing current listing</bdi></td>"
                      "<td><bdi>Allocation conflict", page)

    def test_one_sided_packing_does_not_create_a_fictitious_earlier_observation(self):
        cases, _ = self.inspect(example(), packing_example(later=True))
        self.assertEqual(len(cases["packing"]), 3)
        self.assertTrue(all(r["before"] is None for r in cases["packing"]))
        self.assertFalse(cases["ask"])

    def test_changed_comparison_rows_are_rejected_even_when_counts_match(self):
        for name, pair in (("figure_custody", (figure_example(), figure_example(later=True))),
                           ("packing_history", (packing_example(), packing_example(later=True))),
                           ("asking_prices", (example(), changed_asks_example()))):
            with self.subTest(name=name):
                captures, options = inputs(*pair)
                changed = decode(options["comparison"])
                changed[name]["rows"].reverse()
                with self.assertRaises(ValueError):
                    review_sheet(*captures, **dict(options, comparison=saved(changed)))
