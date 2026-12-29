"""Review the offline case index against regenerated fictional registers and decisions."""

from copy import deepcopy
from html import escape
import re
from unittest import TestCase

from examples import delta_example, example, listing_example, uid
from qualification_sheet import _decisions, _set_coverage
from snapshot import encode
from test_case_decisions import evaluate, register, reviewed
from test_delta import updated


def repeated_cases(*, remove_later=False):
    first = example(interrupted=True)
    last = dict(example(interrupted=True), snapshot=uid(998), captured_at="2026-01-08T00:00:00Z")
    if remove_later:
        last["sources"]["client_workbench"]["rows"].clear()
        updated(last, "client_workbench")
    return register(first, last)


def inputs(book, *records):
    decisions = evaluate(book, list(records))
    return dict(register=book, decisions=decisions, summary=dict(decision_counts=decisions["counts"]))


class QualificationSheetTests(TestCase):
    def test_set_contents_are_separate_from_counts_and_previous_reports(self):
        self.assertIn("no separate set inspections", _set_coverage({}))
        empty = dict(set_units_matched=0, set_units_different=0, set_units_unknown=0)
        self.assertIn("No sets counted", _set_coverage(empty))
        html = _set_coverage(dict(set_units_matched=1, set_units_different=2, set_units_unknown=3))
        self.assertIn("1 matched the record · 2 differed · 3 unverified", html)
        self.assertIn("cannot verify the listing", html)

    def test_matching_entries_keep_status_identity_evidence_and_open_priority(self):
        book = repeated_cases()
        earlier = reviewed(book, 1)
        later = reviewed(book, 8, "accepted_restricted")
        expired = reviewed(book, 9)
        expired["containment"]["recheck_at"] = "2026-01-11T02:00:00Z"
        for label, entry in (("First", earlier), ("Second", later), ("Last", expired)):
            entry["reason"] = label + ' <script>"&</script>'
            entry["follow_up"]["action"] = label + " <action>"
            entry["evidence"][0]["reference"] = label + " <receipt>"
        data = inputs(book, earlier, later, expired)
        original = encode(data)
        html = _decisions(data)
        self.assertEqual(original, encode(data))
        self.assertEqual(html, _decisions(data))
        self.assertEqual(html.count('class="twins"'), 7)
        self.assertNotIn("<script", html)
        self.assertNotIn("<action>", html)
        self.assertNotIn("<receipt>", html)
        self.assertIn('href="#group-2">Pending client request</a></th>'
                      '<td>2</td><td>2</td><td>2 of 4</td><td>1</td>', html)
        section = html.split('id="group-2"', 1)[1].split("</section>", 1)[0]
        self.assertEqual(re.findall(r'id="case-(\d+)"', section), ["3", "10", "2", "9"])
        self.assertIn("Case 3 · Pending", section)
        self.assertIn("Case 10 · Expired", section)
        self.assertIn("Case 2 · Resolved", section)
        self.assertIn("Case 9 · Accepted restricted", section)
        for n, entry in ((2, earlier), (9, later), (10, expired)):
            article = section.split(f'id="case-{n}"', 1)[1].split("</article>", 1)[0]
            for detail in (entry["reason"], entry["follow_up"]["action"], entry["evidence"][0]["reference"],
                           entry["containment"]["recheck_at"]):
                self.assertIn(escape(detail), article)
            self.assertEqual(html.count(escape(entry["reason"])), 1)

    def test_every_group_and_case_has_one_destination_even_with_unpaired_entries(self):
        book = repeated_cases(remove_later=True)
        html = _decisions(inputs(book))
        groups = re.findall(r'href="#(group-\d+)"', html)
        self.assertTrue(groups)
        self.assertEqual(len(set(groups)), len(groups))
        self.assertCountEqual(groups, re.findall(r'<section id="(group-\d+)"', html))
        self.assertIn('href="#group-2">Pending client request</a></th>'
                      '<td>2</td><td>1</td><td>3 of 3</td><td>0</td>', html)
        targets = re.findall(r'id="case-(\d+)"', html)
        self.assertCountEqual(targets, [str(n) for n in range(1, len(book["cases"]) + 1)])
        for n, case in enumerate(book["cases"], 1):
            card = html.split(f'id="case-{n}"', 1)[1].split("</article>", 1)[0]
            self.assertIn(f"Case {n} · Pending", card)
            self.assertIn(case["case_id"], card)
            self.assertEqual(html.count(case["case_id"]), 1)
        self.assertEqual(html.count('class="twins"'), 6)
        self.assertIn("Figure</a></th><td>—</td><td>—</td><td>1 of 1</td>", html)

    def test_matching_exceptions_can_have_different_cached_quantities_and_decisions(self):
        earlier, later = listing_example(), listing_example()
        later.update(snapshot=uid(998), captured_at="2026-01-08T00:00:00Z")
        cache = "bricklink_store_inventory_cache"
        for bundle, quantity in ((earlier, 17), (later, 55)):
            bundle["sources"][cache]["rows"][0]["quantity"] = quantity
            updated(bundle, cache)
        book = register(earlier, later)
        left, right = book["cases"]
        self.assertEqual(left["source"], right["source"])
        self.assertEqual(left["reason"], right["reason"])
        self.assertEqual(left["reason"], "cached_quantity_difference")
        self.assertNotEqual(left["case_id"], right["case_id"])
        data = inputs(book, reviewed(book, 0))
        original = encode(data)
        html = _decisions(data)
        self.assertEqual(encode(data), original)
        self.assertIn("Matching review entries", html)
        self.assertIn("same source and reason. The underlying values can differ.", html)
        self.assertNotIn("Same details across captures", html)
        self.assertIn("Case 1 · Resolved", html)
        self.assertIn("Case 2 · Pending", html)
        self.assertIn("1 of 2", html)

    def test_exception_index_names_the_issue_and_details_retain_the_raw_reason(self):
        earlier = listing_example()
        cache = "bricklink_store_inventory_cache"
        earlier["sources"][cache]["rows"].pop()
        html = _decisions(inputs(register(updated(earlier, cache), delta_example())))
        index, details = html.split("</table>", 1)
        self.assertIn(">Stocked lot missing from cache</a>", index)
        self.assertNotIn("Exception ·", index)
        self.assertIn("<code>missing_cached_binding_positive</code>", details)

    def test_decision_must_still_match_its_case_and_counts(self):
        book = repeated_cases()
        data = inputs(book)
        for change in ("order", "count", "missing"):
            bad = deepcopy(data)
            rows = bad["decisions"]["cases"]
            if change == "order":
                rows[1], rows[8] = rows[8], rows[1]
            elif change == "count":
                bad["summary"]["decision_counts"]["expired"] += 1
            else:
                rows.pop()
            with self.subTest(change=change), self.assertRaises(ValueError):
                _decisions(bad)

    def test_empty_register_still_points_to_remaining_checks(self):
        html = _decisions(inputs(register(example(), delta_example())))
        self.assertIn("remaining checks", html)
        self.assertNotIn("href=", html)
