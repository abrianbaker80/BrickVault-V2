"""Physical discrepancies have separate, time-bound cases even when the imports agree."""

from copy import deepcopy
from unittest import TestCase

from case_decisions import decision_report
from examples import example, uid
from opening import opening_plan
from physical_evidence import physical_found, physical_worksheet
from review_register import with_bin_reviews
from review_sheet import _case
from snapshot import decode
from test_case_decisions import evaluate, register, reviewed
from test_physical_evidence import RELEASE, count, report
from verify_opening_custody import capture


class BinReviewTests(TestCase):
    def setUp(self):
        self.source = register(example(), decode(capture(0)))
        self.plan = opening_plan(capture(0))
        self.sheet = physical_worksheet(self.plan, release=RELEASE)
        self.a, self.b = [r for r in self.sheet if r["identity"]["item_type"] == "PART"]
        self.set = next(r for r in self.sheet if r["identity"]["item_type"] == "SET")

    def book(self, *rows):
        return with_bin_reviews(self.source, report(self.plan, list(rows)), list(rows))

    def test_blank_and_matching_counts_do_not_invent_discrepancies(self):
        self.assertEqual(self.source["cases"], [])
        self.assertEqual(self.book(), self.source)
        self.assertEqual(self.book(count(self.a, 2)), self.source)
        self.assertEqual(self.book(count(self.a, 2), count(self.b, 1, 2)), self.source)

    def test_opposing_errors_remain_separate_in_a_previously_clear_register(self):
        rows = [count(self.a, 1), count(self.b, 2, 2)]
        book = self.book(*rows)
        self.assertEqual(book, self.book(*reversed(rows)))
        self.assertEqual(book["counts"]["bin_count"], 2)
        self.assertEqual(evaluate(book, [])["outstanding"], 2)
        cases = {r["observation"]["bin_code"]: r for r in book["cases"]}
        self.assertEqual(cases["A-01"]["reasons"], ["shortage"])
        self.assertEqual(cases["A-02"]["reasons"], ["excess"])
        position = cases["A-01"]["position"]
        self.assertEqual((position["customer_units"], position["build_units"]), (1, 1))
        partial = evaluate(book, [reviewed(book)])
        self.assertEqual((partial["outstanding"], partial["counts"]["resolved"]), (1, 1))
        self.assertIs(partial["publish_allowed"], False)
        self.assertEqual(self.source["cases"], [])

    def test_unexpected_placement_and_witnessed_zero_have_independent_references(self):
        extra = physical_found(self.plan, self.set["lot"], self.a["location_id"], release=RELEASE)
        book = self.book(count(self.set, 0), count(extra, 1, 2))
        shortage, found = book["cases"]
        self.assertEqual(shortage["position"]["shortage_units"], 1)
        self.assertEqual(found["reasons"], ["unexpected_placement", "set_contents_unknown"])
        self.assertIsNone(found["position"])
        self.assertNotEqual(shortage["case_id"], found["case_id"])
        body = _case(found, 2)
        for expected in ("Unexpected placement", "No placement", "box", "instructions", extra["bin_code"], uid(2)):
            self.assertIn(expected, body)
        self.assertNotIn("Shortage", body)

    def test_set_case_compares_actual_contents_with_the_recorded_lot(self):
        recorded = self.set["identity"]
        inspection = dict(units=1, condition="U", set_subcondition="C",
                          has_box=not recorded["has_box"], has_instructions=None)
        observed = dict(count(self.set, 1), inspected_sets=[inspection])
        case, = self.book(observed)["cases"]
        html = _case(case, 1)
        for text in ("Recorded · Used · Complete", "Set contents differ", "Quantity", "Matches record",
                     "Physical inspection", "1 set · Differs from record", "Different (box)",
                     "Box absent" if recorded["has_box"] else "Box present",
                     "Instructions unknown", "Unverified (instructions)"):
            self.assertIn(text, html)
        self.assertNotIn("Check custody first", html)
        partial, = self.book(dict(observed, counted_units=3))["cases"]
        html = _case(partial, 1)
        self.assertIn("2 sets · No inspection recorded", html)
        self.assertIn("Excess", html)
        self.assertNotIn("Quantity</dt><dd><bdi>Matches record", html)

    def test_register_preserves_inspections_when_transcription_is_edited(self):
        inspection = dict(units=1, condition="U", set_subcondition="C", has_box=None, has_instructions=None)
        observed = dict(count(self.set, 1), inspected_sets=[inspection])
        book = self.book(observed)
        record = deepcopy(book)
        inspection["has_box"] = True
        self.assertEqual(book, record)
        self.assertEqual(evaluate(book, [])["outstanding"], 1)
        self.assertNotEqual(book["cases"][0]["case_id"], self.book(observed)["cases"][0]["case_id"])

    def test_observation_replacement_reopens_review_and_preserves_unaffected_references(self):
        first, second = count(self.a, 1), count(self.b, 0, 2)
        book = self.book(first, second)
        entry = reviewed(book)
        for change in (dict(witness_id=uid(700)), dict(evidence_id=uid(701)), dict(counted_units=3),
                       dict(observed_at="2026-01-07T20:20:00Z")):
            changed = self.book(dict(first, **change), second)
            a, b = [{r["source"]: r["case_id"] for r in item["cases"]} for item in (book, changed)]
            self.assertEqual(a[uid(2)], b[uid(2)])
            self.assertEqual(len(set(a.values()) & set(b.values())), 1)
            with self.assertRaises(ValueError):
                evaluate(changed, [entry])
        self.assertEqual(evaluate(book, [entry])["outstanding"], 1)

    def test_owner_review_cannot_predate_the_count(self):
        book = self.book(count(self.a, 0))
        with self.assertRaises(ValueError):
            evaluate(book, [reviewed(book, day=6)])
        with self.assertRaises(ValueError):
            evaluate(book, [], at="2026-01-07T20:14:59Z")
        with self.assertRaises(ValueError):
            decision_report(book, [], release="f"*40, as_of="2026-01-10T13:00:00Z")
        self.assertEqual(evaluate(book, [reviewed(book)])["outstanding"], 0)

    def test_other_plan_missing_evidence_and_inconsistent_totals_are_rejected(self):
        checks = [count(self.a, 0)]
        physical = report(self.plan, checks)
        with self.assertRaises(ValueError):
            with_bin_reviews(self.source, physical, [])
        with self.assertRaises(ValueError):
            with_bin_reviews(self.source, dict(physical, plan_sha256="0"*64), checks)
        wrong = deepcopy(physical)
        wrong["controls"]["shortage_units"] = 0
        with self.assertRaises(ValueError):
            with_bin_reviews(self.source, wrong, checks)
        with self.assertRaises(ValueError):
            with_bin_reviews(self.book(*checks), physical, checks)

    def test_observed_disputed_or_picked_position_cannot_imply_a_shortage(self):
        for stage in (1, 2):
            plan = opening_plan(capture(stage))
            source = register(example(), decode(capture(stage)))
            check = count(physical_worksheet(plan, release=RELEASE)[0], 0)
            data = report(plan, [check])
            book = with_bin_reviews(source, data, [check])
            review, = [r for r in book["cases"] if r["kind"] == "bin_count"]
            self.assertEqual(review["position"]["shortage_units"], 0)
            self.assertIn("Check custody first", _case(review, 1))
            self.assertEqual(len(source["cases"]) + 1, evaluate(book, [])["outstanding"])
