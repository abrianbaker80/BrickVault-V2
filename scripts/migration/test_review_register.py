"""Exercise the private worksheet separately from the aggregate operator report."""

from hashlib import sha256
from unittest import TestCase

from delta import compare_snapshots
from examples import delta_example, example, listing_example, uid
from figure_example import figure_example
from opening import opening_plan
from reconciliation import reconciliation_report
from review_register import review_register
from review_sheet import review_sheet
from snapshot import digest, encode, identity
from test_delta import raw, shipment_with_edits, updated
from test_opening_costs import declare


def saved(payload):
    return (encode(payload) + "\n").encode()


def inputs(before, after, **options):
    first, second = map(raw, (before, after))
    comparison = saved(compare_snapshots(first, second))
    report = saved(reconciliation_report(first, second, comparison=comparison, **options))
    return (first, second), dict(comparison=comparison, report=report, **options)


class RegisterTests(TestCase):
    def test_balanced_openings_still_require_physical_review(self):
        pair, evidence = inputs(example(), delta_example())
        result = review_register(*pair, **evidence)
        self.assertEqual(result["cases"], [])
        self.assertIsNone(result["archive_tables_checked"])
        self.assertTrue(result["review"])
        self.assertEqual(result["outcome"], "hold")
        self.assertIn("physical_custody", result["outstanding_evidence"])
        for action in ("opening", "posting", "replay", "promotion", "publish"):
            self.assertIs(result[action + "_allowed"], False)
        self.assertEqual(result["scope"]["inputs"], [sha256(b).hexdigest() for b in pair])
        self.assertEqual(result["scope"]["plans"], [opening_plan(b)["runs"][0]["plan_sha256"] for b in pair])
        for key in ("comparison", "report"):
            self.assertEqual(result["scope"][key + "_sha256"], sha256(evidence[key]).hexdigest())

    def test_opposite_bins_remain_separate_from_root_causes_and_affected_lines(self):
        pair, evidence = inputs(listing_example(), delta_example(wrong_bin=True))
        result = review_register(*pair, **evidence)
        self.assertEqual(result["counts"], dict(exception=2, line=1, placement=2, lot=0, archive=0,
                                               operation=0, lot_evidence=0, binding=0, ask=0, figure=0, packing=0, presence=0))
        self.assertEqual(result, review_register(*pair, **evidence))
        cases = result["cases"]
        self.assertEqual(len(set(r["case_id"] for r in cases)), len(cases))
        for row in cases:
            self.assertEqual(row["status"], "pending")
            for field in ("owner", "reviewer", "evidence", "impact", "containment", "follow_up"):
                self.assertIsNone(row[field])
        by_bin = {r["after"]["bin_code"]: r for r in cases if r["kind"] == "placement"}
        short, excess = by_bin["A-01"], by_bin["A-02"]
        self.assertEqual((short["difference"], excess["difference"]), (-1, 1))
        self.assertEqual((short["new_packed_units"], excess["new_packed_units"]), (0, 1))
        self.assertEqual(len(excess["allocations"]), 1)
        root, = [r for r in cases if r["kind"] == "exception" and r["side"] == "later"]
        self.assertEqual(root["source"], short["source"])
        line, = [r for r in cases if r["kind"] == "line"]
        self.assertIn(root["reason"], line["reasons"])
        self.assertEqual(line["lot"], short["after"]["lot"])
        self.assertIsNone(line["currency"])
        self.assertEqual(line["line_total"], "4.0000")
        self.assertNotIn("original_key", encode(result))
        self.assertNotIn("Fiction-1", encode(result))

    def test_sale_and_manual_edits_retain_separate_lot_and_bin_cases(self):
        earlier, later = shipment_with_edits()
        pair, evidence = inputs(earlier, later)
        result = review_register(*pair, **evidence)
        self.assertEqual(result["outcome"], "hold")
        self.assertFalse(result["publish_allowed"] or result["posting_allowed"] or result["replay_allowed"])
        self.assertEqual((result["counts"]["lot"], result["counts"]["placement"]), (2, 4))
        cases = result["cases"]
        self.assertEqual(len(cases), 6)
        self.assertEqual(len({r["case_id"] for r in cases}), 6)
        self.assertTrue(all(r["status"] == "pending" and r["side"] == "pair" for r in cases))
        identify = identity(earlier["installation"])
        lots = {r["source"]: r["difference"] for r in cases if r["kind"] == "lot"}
        places = [r for r in cases if r["kind"] == "placement"]
        for i, difference in ((11, 0), (12, 1), (13, -1)):
            key = identify("inventory_items", i)
            rows = [r for r in places if r["after"]["lot"] == key]
            self.assertEqual(sum(r["difference"] for r in rows), difference)
            if difference:
                self.assertEqual(lots[key], difference)
                self.assertEqual([r["after"]["bin_code"] for r in rows], ["A-02"])
            else:
                self.assertNotIn(key, lots)
                self.assertEqual({r["after"]["bin_code"]: r["difference"] for r in rows}, {"A-01": -1, "A-02": 1})
        packed, = [r for r in cases if r["new_packed_units"]]
        self.assertEqual(packed["allocations"], [identify("order_item_allocations", 73)])
        self.assertEqual(packed["source"], identify("inventory_locations", 32))
        page = review_sheet(*pair, **evidence).decode()
        for row in cases:
            self.assertEqual(page.count(row["case_id"]), 1)

    def test_fenced_client_requests_remain_distinct_between_captures(self):
        first = example(interrupted=True)
        first["sources"]["ingest_jobs"].update(count=1, checksum=digest("private-facts"))
        later = dict(first, snapshot=uid(998), captured_at="2026-01-08T00:00:00Z")
        pair, evidence = inputs(first, later)
        result = review_register(*pair, **evidence)
        cases = result["cases"]
        requests = [r for r in cases if r.get("reason") == "pending_client_request"]
        self.assertEqual(len(requests), 4)
        self.assertEqual(len({r["source"] for r in requests}), 2)
        self.assertEqual(len({r["case_id"] for r in requests}), 4)
        self.assertEqual([r["stream"] for r in cases if r.get("reason") == "requires_mapping"], ["ingest_jobs"] * 2)
        self.assertNotIn("private-facts", encode(result))
        self.assertEqual(result["counts"]["line"], 2)
        self.assertTrue(all("unresolved_dispatch" in r["reasons"] for r in cases if r["kind"] == "line"))

    def test_movement_references_preserve_lot_and_placement_detail(self):
        pair, evidence = inputs(figure_example(), figure_example(later=True))
        result = review_register(*pair, **evidence)
        lot, = [r for r in result["cases"] if r["kind"] == "lot"]
        place, = [r for r in result["cases"] if r["kind"] == "placement"]
        self.assertEqual(lot["difference"], place["difference"])
        self.assertEqual((place["after"] or place["before"])["lot"], lot["source"])
        self.assertNotEqual(lot["case_id"], place["case_id"])

    def test_offline_sheet_escapes_source_text_and_binds_each_case(self):
        later = delta_example(wrong_bin=True)
        later["sources"]["locations"]["rows"][0]["location_code"] = '<script>"&</script>'
        pair, evidence = inputs(example(), updated(later, "locations"))
        page = review_sheet(*pair, **evidence).decode()
        self.assertEqual(page, review_sheet(*pair, **evidence).decode())
        self.assertIn("&lt;script&gt;&quot;&amp;&lt;/script&gt;", page)
        self.assertIn("default-src 'none'", page)
        for text in ("<script", "<form", "Fiction-1", "original_key"):
            self.assertNotIn(text, page)
        for text in ("1 short", "1 extra", "Currency unverified", "Cutover on hold", "Archive not checked"):
            self.assertIn(text, page)
        for row in review_register(*pair, **evidence)["cases"]:
            self.assertEqual(page.count(row["case_id"]), 1)

    def test_orphan_order_line_keeps_its_references_without_guessing_an_order(self):
        later = delta_example()
        later["sources"]["order_items"]["rows"][0]["order_id"] = None
        pair, evidence = inputs(example(), updated(later, "order_items"))
        register = review_register(*pair, **evidence)
        line, = [row for row in register["cases"] if row["kind"] == "line"]
        self.assertIsNone(line["order"])
        self.assertIn("orphan_order_line", line["reasons"])
        page = review_sheet(*pair, **evidence).decode()
        for text in ("Unknown order", "Orphan order line", line["source"], line["case_id"]):
            self.assertIn(text, page)
        self.assertEqual(page.count("<article>"), len(register["cases"]))

    def test_balanced_sheet_still_shows_missing_evidence_and_hold(self):
        pair, evidence = inputs(example(), delta_example())
        page = review_sheet(*pair, **evidence).decode()
        for text in ("0 pending cases", "Cutover on hold", "Physical custody", "No comparison flags"):
            self.assertIn(text, page)
        self.assertNotIn("<article>", page)

    def test_refuses_edited_reports_and_wrong_cost_decision(self):
        before, after = listing_example(), delta_example(wrong_bin=True)
        pair, plain = inputs(before, after)
        decision = declare(opening_plan(pair[1]), rate="0.001")
        _, costed = inputs(before, after, opening_cost=decision)
        def ids(options):
            return {r["case_id"] for r in review_register(*pair, **options)["cases"]}
        self.assertTrue(ids(plain).isdisjoint(ids(costed)))
        self.assertEqual(plain["comparison"], costed["comparison"])
        for changes in (dict(report=plain["report"]), dict(opening_cost=None),
                        dict(report=costed["report"] + b" "), dict(comparison=costed["comparison"].rstrip()),
                        dict(comparison=None), dict(report=bytearray(costed["report"]))):
            supplied = costed | changes
            with self.assertRaises(ValueError):
                review_register(*pair, **supplied)
        with self.assertRaises(ValueError):
            review_register(*pair[::-1], **plain)
