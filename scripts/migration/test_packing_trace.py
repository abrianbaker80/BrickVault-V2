"""Private per-allocation evidence stays separate from counts and decisions."""

from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from examples import delta_example, example
from reconciliation import reconciliation_report
from review_register import review_register
from review_sheet import review_sheet
from snapshot import decode, encode, identity
from test_delta import updated
from test_packing_window import split, timing
from test_review_register import inputs, saved
from test_snapshot import rows


def paired(before, after):
    for source in (before, after):
        updated(source, *(name for name, item in source["sources"].items() if "rows" in item))
    return inputs(before, after)


class PackingTraceTests(TestCase):
    def test_balanced_split_has_two_draws_one_line_and_no_new_case(self):
        first, last = split()
        key = identity(first["installation"])
        pair, options = paired(first, last)
        delta, report = (decode(options[field]) for field in ("comparison", "report"))
        register = review_register(*pair, **options)
        self.assertFalse(register["cases"])
        self.assertEqual(register["outcome"], "hold")
        self.assertEqual(delta["movement_trace"], {"lots": [], "placements": []})
        totals = dict(units=2, allocations=2, orders=1, lines=1, split_lines=1)
        self.assertEqual(report["changes"]["packing_deductions"], totals)
        self.assertEqual(register["packing_deductions"]["controls"], totals)
        expected = [dict(order=key("orders", 17), line=key("order_items", 63),
                         lot=key("inventory_items", 11), allocation=key("order_item_allocations", draw),
                         placement=key("inventory_locations", place), quantity=1)
                    for draw, place in ((73, 32), (74, 31))]
        self.assertCountEqual(delta["packing_deductions"], expected)
        page = review_sheet(*pair, **options).decode()
        self.assertIn("Packing deductions", page)
        self.assertIn("Do not deduct them again", page)
        for item in expected:
            self.assertIn(item["allocation"], page)
            for field in ("allocation", "line", "order", "placement", "lot"):
                self.assertNotIn(item[field], encode(report))
        for entry in rows(last, "locations")[:2]:
            self.assertIn(entry["location_code"], page)
            self.assertNotIn(entry["location_code"], encode(delta))
        self.assertFalse(report["publish_allowed"] or register["replay_allowed"])

    def test_multiple_draws_at_one_position_show_one_bin_and_escape_its_label(self):
        first, last = split()
        places = rows(first, "inventory_locations")
        places[0]["quantity"] -= 1
        places[1]["quantity"] += 1
        rows(last, "order_item_allocations")[-1].update(inventory_location_id=32)
        for source in (first, last):
            rows(source, "locations")[1]["location_code"] = '<b>"&</b>'
        pair, options = paired(first, last)
        controls = decode(options["report"])["changes"]["packing_deductions"]
        self.assertEqual((controls["split_lines"], controls["allocations"]), (0, 2))
        page = review_sheet(*pair, **options).decode()
        self.assertEqual(page.count("&lt;b&gt;&quot;&amp;&lt;/b&gt;</bdi> × 2"), 1)
        self.assertNotIn('<b>"&</b>', page)

    def test_disputed_timing_is_excluded_and_wrong_bin_remains_visible(self):
        first, last = split()
        timing(last, "2026-01-10T08:00:00", "2026-01-10T09:00:00")
        pair, options = paired(first, last)
        self.assertNotIn("packing_deductions", decode(options["comparison"]))
        self.assertNotIn("packing_deductions", decode(options["report"])["changes"])
        self.assertNotIn("packing_deductions", review_register(*pair, **options))
        self.assertIn("Packing time unverified", review_sheet(*pair, **options).decode())
        pair, options = inputs(example(), delta_example(wrong_bin=True))
        register = review_register(*pair, **options)
        self.assertEqual(register["counts"]["placement"], 2)
        self.assertEqual(register["packing_deductions"]["controls"]["units"], 1)
        self.assertEqual(len(register["packing_deductions"]["rows"]), 1)

    def test_prior_packing_never_appears_as_a_new_deduction(self):
        _, packed = split()
        _, shipped = split()
        packed.update(snapshot=example(interrupted=True)["snapshot"], captured_at="2026-01-03T11:30:00Z")
        timing(packed, "2026-01-03T11:00:00", None)
        pair, options = paired(packed, shipped)
        self.assertNotIn("packing_deductions", decode(options["comparison"]))
        self.assertNotIn("Packing deductions", review_sheet(*pair, **options).decode())

    def test_saved_trace_cannot_be_reassigned_or_counted_twice(self):
        pair, options = paired(*split())
        original = decode(options["comparison"])
        forged = deepcopy(original)
        forged["packing_deductions"][0]["placement"] = forged["packing_deductions"][1]["placement"]
        with self.assertRaises(ValueError):
            review_register(*pair, **dict(options, comparison=saved(forged)))
        for rows_override in ([], original["packing_deductions"][:1] * 2):
            with patch("reconciliation.compare_snapshots", return_value=dict(original, packing_deductions=rows_override)):
                with self.assertRaises(ValueError):
                    reconciliation_report(*pair)
