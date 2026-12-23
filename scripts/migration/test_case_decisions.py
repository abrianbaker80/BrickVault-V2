"""Case decisions on real, regenerated fictional review registers."""

from copy import deepcopy
from unittest import TestCase

from case_decisions import decision_report, decision_template
from examples import delta_example, example, listing_example
from review_register import review_register
from snapshot import decode, digest, encode
from test_review_register import inputs


RELEASE = "ab" * 20
NOW = "2026-01-12T15:00:00Z"
DUE = "2026-01-15T00:00:00Z"
RECHECK = "2026-01-14T00:00:00Z"


def register(before, after):
    pair, evidence = inputs(before, after)
    return review_register(*pair, **evidence)


def reviewed(book, index=0, status="resolved", previous=None, day=10):
    case_id = book["cases"][index]["case_id"]
    entry = decision_template(book, case_id, release=RELEASE, prior_sha256=previous)
    entry.update(status=status, owner_acknowledged=True, owner="Fixture owner", operator="Test operator",
                 reviewer="Second operator", reviewed_at=f"2026-01-{day}T11:00:00Z",
                 decided_at=f"2026-01-{day}T12:00:00Z", reason="Witnessed a recount at both locations.",
                 impact=dict(units=-1, amount="-1.2320", currency="CAD", customer="Existing buyer protected."),
                 containment=dict(restriction="Hold both positions.", exposure="verified_withdrawn",
                                  checked_by="Test operator", checked_at=f"2026-01-{day}T10:00:00Z",
                                  recheck_at=RECHECK),
                 evidence=[dict(reference="fictional receipt", sha256=digest(["recount", day]))],
                 follow_up=dict(responsible="Fixture owner", action="Recheck the affected bins.", due_at=DUE))
    return entry


def evaluate(book, entries, at=NOW):
    return decision_report(book, entries, release=RELEASE, as_of=at)


class CaseDecisionTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.book = register(example(), delta_example(wrong_bin=True))

    def assert_held(self, report):
        self.assertEqual(report["outcome"], "hold")
        self.assertIs(report["review"], True)
        for action in ("opening", "posting", "replay", "promotion", "publish"):
            self.assertIs(report[action + "_allowed"], False)
        self.assertEqual(report["outstanding"], report["counts"]["pending"] + report["counts"]["expired"])
        self.assertEqual(sum(report["counts"].values()), len(report["cases"]))

    def test_missing_decisions_are_pending_even_with_matching_physical_evidence(self):
        result = evaluate(self.book, [])
        self.assert_held(result)
        self.assertEqual(result["counts"], dict(pending=4, resolved=0, accepted_restricted=0, expired=0))
        self.assertEqual(result["cases"], [dict(case_id=row["case_id"], status="pending", history=[])
                                           for row in self.book["cases"]])
        self.assertEqual(result["register_sha256"], digest(self.book))
        blank = decision_template(self.book, result["cases"][0]["case_id"], release=RELEASE)
        self.assertIs(blank["owner_acknowledged"], False)
        self.assertIsNone(blank["prior_sha256"])
        with self.assertRaises(ValueError):
            evaluate(self.book, [blank])
        clean = evaluate(register(example(), delta_example()), [])
        self.assert_held(clean)
        self.assertEqual(clean["outstanding"], 0)

    def test_revisions_do_not_overwrite_history_or_count_overlapping_units_twice(self):
        first = reviewed(self.book, status="pending")
        first["containment"]["exposure"] = "unsafe"
        first["impact"].update(units=None, amount=None, currency=None)
        second = reviewed(self.book, 1, "accepted_restricted")
        pin = evaluate(self.book, [first])["cases"][0]["history"][0]["record_sha256"]
        self.assertEqual(pin, digest(["migration-case-decision-v1", first]))
        last = reviewed(self.book, previous=pin, day=11)
        entries = [first, second, last]
        original = encode([self.book, entries])
        result = evaluate(self.book, entries)
        self.assertEqual(encode([self.book, entries]), original)
        self.assertEqual(decode(encode(result)), result)
        self.assert_held(result)
        self.assertEqual(result["counts"], dict(pending=2, resolved=1, accepted_restricted=1, expired=0))
        self.assertEqual(result["cases"][0]["history"],
                         [dict(row, record_sha256=digest(["migration-case-decision-v1", row])) for row in (first, last)])
        self.assertEqual(result, evaluate(self.book, [first, last, second]))
        result["cases"][0]["history"][0]["impact"]["customer"] = "Edit"
        self.assertEqual(encode([self.book, entries]), original)

    def test_all_cases_reviewed_still_confer_no_authority(self):
        report = evaluate(self.book, [reviewed(self.book, i) for i in range(4)])
        self.assert_held(report)
        self.assertEqual(report["counts"]["resolved"], 4)
        self.assertEqual(report["outstanding"], 0)

    def test_first_deadline_expires_the_decision_but_not_an_unresolved_hold(self):
        entry = reviewed(self.book)
        entry["follow_up"]["due_at"] = "2026-01-13T02:00:00+02:00"
        restricted = reviewed(self.book, 1, "accepted_restricted")
        pending = reviewed(self.book, 2, "pending")
        pending["containment"]["exposure"] = "unknown"
        decisions = [entry, restricted, pending]
        midway = evaluate(self.book, decisions, "2026-01-13T00:00:00Z")
        self.assertEqual(midway["counts"], dict(pending=2, resolved=0, accepted_restricted=1, expired=1))
        later = evaluate(self.book, decisions, RECHECK)
        self.assert_held(later)
        self.assertEqual(later["counts"], dict(pending=2, resolved=0, accepted_restricted=0, expired=2))
        self.assertEqual(later["cases"][0]["history"][0]["status"], "resolved")
        self.assertEqual(later["cases"][2]["status"], "pending")

    def test_cross_register_release_unknown_case_and_edited_register_fail(self):
        entry = reviewed(self.book)
        other = register(listing_example(), delta_example(wrong_bin=True))
        with self.assertRaises(ValueError):
            evaluate(other, [entry])
        for patch in (dict(case_id="c" * 64), dict(case_id=self.book["cases"][1]["case_id"]),
                      dict(register_sha256=digest("different")), dict(binding_sha256=digest("swapped")),
                      dict(release="c" * 40), dict(prior_sha256=digest("missing"))):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                evaluate(self.book, [dict(entry, **patch)])
        with self.assertRaises(ValueError):
            decision_report(self.book, [dict(entry, release="c" * 40)], release="c" * 40, as_of=NOW)
        for release in ("1234567", "0" * 40, "z" * 40, 1, None):
            with self.subTest(release=release), self.assertRaises(ValueError):
                decision_report(self.book, [], release=release, as_of=NOW)
        for edit in (lambda book: book.update(opening_allowed=True),
                     lambda book: book["cases"][0].update(status="resolved"),
                     lambda book: book["cases"][0].update(owner="Someone"),
                     lambda book: book["cases"][2].update(difference=4),
                     lambda book: book["cases"].append(book["cases"][0]),
                     lambda book: book["counts"].update(placement=True)):
            changed = deepcopy(self.book)
            edit(changed)
            with self.assertRaises(ValueError):
                evaluate(changed, [])

    def test_reordered_duplicate_forked_and_stale_decisions_fail(self):
        first = reviewed(self.book)
        prior = digest(["migration-case-decision-v1", first])
        last = reviewed(self.book, day=11, previous=prior)
        for entries in ([first, first], [last, first], [first, reviewed(self.book, day=11)],
                        [first, reviewed(self.book, 1, day=11, previous=prior)],
                        [first, last, reviewed(self.book, day=12, previous=prior)],
                        [dict(first, reason="Changed prior evidence."), last],
                        [first, reviewed(self.book, previous=prior)]):
            with self.assertRaises(ValueError):
                evaluate(self.book, entries)

    def test_chronology_requires_aware_instants_and_a_fresh_check(self):
        entry = reviewed(self.book)
        for at in ("2026-01-15", "2026-01-12T00:00:00", "2026-01-10T11:00:00Z", 0, None):
            with self.subTest(at=at), self.assertRaises(ValueError):
                evaluate(self.book, [entry], at)
        for key, field, value in (("containment", "checked_at", "2026-01-10T06:00:00-06:00"),
                                  (None, "reviewed_at", "2026-01-10T13:00:00Z"),
                                  (None, "decided_at", "2026-01-10T12:00:00"),
                                  ("containment", "recheck_at", entry["decided_at"]),
                                  ("follow_up", "due_at", "2026-01-09T00:00:00Z")):
            row = deepcopy(entry)
            (row[key] if key else row)[field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                evaluate(self.book, [row])

    def test_unsupported_exposure_cannot_be_accepted_or_resolved(self):
        for status in ("accepted_restricted", "resolved"):
            for exposure in ("unknown", "unsafe", "local_hold", "", None):
                row = reviewed(self.book, status=status)
                row["containment"]["exposure"] = exposure
                with self.subTest(status=status, exposure=exposure), self.assertRaises(ValueError):
                    evaluate(self.book, [row])

    def test_pending_retains_original_amount_with_unknown_currency(self):
        row = reviewed(self.book, 1, "pending")
        row["impact"].update(amount=self.book["cases"][1]["line_total"], currency=None)
        case = evaluate(self.book, [row])["cases"][1]
        self.assertEqual(case["status"], "pending")
        self.assertEqual(case["history"][0]["impact"], row["impact"])
        with self.assertRaises(ValueError):
            evaluate(self.book, [dict(row, status="accepted_restricted")])

    def test_required_fields_strict_types_owner_and_independent_review(self):
        entry = reviewed(self.book)
        for key in entry:
            with self.subTest(missing=key), self.assertRaises(ValueError):
                evaluate(self.book, [{name: value for name, value in entry.items() if name != key}])
        for patch in (dict(owner_acknowledged=1), dict(owner_acknowledged=False),
                      dict(status="approved"), dict(operator="SECOND  OPERATOR"), dict(owner=""),
                      dict(reason="\t"), dict(evidence=[]), dict(evidence=[dict(reference="a", sha256="missing")]),
                      dict(evidence=entry["evidence"] * 2), dict(publish_allowed=True),
                      dict(follow_up=dict(entry["follow_up"], responsible=None)),
                      dict(containment=dict(entry["containment"], restriction=""))):
            with self.subTest(fields=list(patch)), self.assertRaises(ValueError):
                evaluate(self.book, [dict(entry, **patch)])
        for patch in (dict(customer=""), dict(units=True), dict(units=None), dict(amount=1.23),
                      dict(amount="1e2"), dict(amount=None, currency=None), dict(currency="usd")):
            with self.subTest(impact=patch), self.assertRaises(ValueError):
                evaluate(self.book, [dict(entry, impact=dict(entry["impact"], **patch))])
