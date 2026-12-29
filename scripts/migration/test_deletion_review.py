"""A saved request can explain a historical key, never establish a wire result."""

from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

import rehearse
from deletion_review import deletion_report
from delta import compare_snapshots
from effects import QUEUE
from examples import delta_example, example
from history import CACHE
from reconciliation import reconciliation_report
from snapshot import decode, digest, encode, identity
from test_deletion_trace import without_wire
from test_snapshot import rows, update


def captured(bundle, target=None):
    without_wire(bundle, inventory_id=target)
    update(bundle, QUEUE)
    return encode(bundle).encode()


def evidence(bundle, raw):
    return dict(format="archived-deletions-1", installation=bundle["installation"],
                input_sha256=sha256(raw).hexdigest(), archive_sha256=bundle["archive_sha256"],
                evidence_sha256=digest("reviewed deletion record"),
                requests=[dict(queue=10, local=11, listing=778812345, created_at="2025-12-25T12:00:00",
                               matching_event=False)])


def compare(raw, register):
    return deletion_report(raw, register=encode(register).encode(), expected_sha256=digest(register))


class DeletionReviewTests(TestCase):
    def setUp(self):
        self.bundle = example()
        self.data = captured(self.bundle)
        self.archive = evidence(self.bundle, self.data)

    def test_payload_target_never_becomes_the_attempted_listing(self):
        plain = deletion_report(self.data)
        report = compare(self.data, self.archive)
        self.assertEqual(plain["controls"], report["controls"])
        row, = report["rows"]
        self.assertEqual((row["reason"], row["disposition"]), ("missing_wire_intent", "fenced"))
        self.assertIsNone(row["attempted_listing"])
        self.assertIsNone(row["target"])
        identify = identity(self.bundle["installation"])
        self.assertEqual(row["archive"], dict(local=identify("inventory_items", 11),
                         requested_listing=identify(CACHE, 778812345), matching_local_event=False,
                         occupant="later_different_listing", listing_owners=0, cached=False))
        self.assertFalse(any(report[k] for k in ("replay_allowed", "posting_allowed", "promotion_allowed",
                                                 "publish_allowed", "live_visibility_verified", "remote_completion_verified")))
        for value in ("778812345", "2025-12-25", "Fiction-1"):
            self.assertNotIn(value, encode(report))

    def test_local_event_does_not_settle_remote_action(self):
        self.archive["requests"][0].update(local=77, matching_event=True, listing=999)
        report = compare(self.data, self.archive)
        row, = report["rows"]
        self.assertEqual(row["archive"]["occupant"], "no_current_lot")
        self.assertEqual(row["archive"]["listing_owners"], 1)
        self.assertEqual(report["archive"]["matching_local_events"], 1)
        self.assertTrue(report["review"])
        self.assertFalse(report["remote_completion_verified"] or report["replay_allowed"])

    def test_same_listing_and_uncertain_date_are_not_reuse(self):
        for patch, outcome in ((dict(listing=999), "same_listing"),
                               (dict(created_at="2026-01-01T08:00:00"), "different_listing")):
            doc = evidence(self.bundle, self.data)
            doc["requests"][0].update(patch)
            self.assertEqual(compare(self.data, doc)["archive"]["occupants"], {outcome: 1})

    def test_wrong_register_version_source_digest_or_coverage_rejected(self):
        doc = self.archive
        for patch in (dict(format="bad"), dict(installation="other"), dict(input_sha256=digest(1)),
                      dict(archive_sha256=digest(1)), dict(evidence_sha256="bad"), dict(requests=[]),
                      dict(requests=doc["requests"]*2), dict(replay_allowed=True)):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                compare(self.data, dict(doc, **patch))
        with self.assertRaises(ValueError):
            deletion_report(self.data, register=encode(doc).encode(), expected_sha256=digest(1))
        with self.assertRaises(ValueError):
            deletion_report(self.data, expected_sha256=digest(doc))

    def test_unknown_request_conflicting_target_and_invalid_records_rejected(self):
        data = captured(self.bundle, target=11)
        for patch in (dict(local=12), dict(queue=20), dict(listing=True), dict(created_at="2030-01-01T09:00:00"),
                      dict(matching_event=1), dict(private_note="secret")):
            doc = evidence(self.bundle, data)
            doc["requests"][0].update(patch)
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                compare(data, doc)

    def test_contradictory_delete_marker_is_reported_without_inferring_an_attempt(self):
        before, after = example(), delta_example()
        for bundle, marker in ((before, "DELETE"), (after, "untrusted-text")):
            without_wire(bundle, operation="UPDATE", attempt_operation=marker)
            update(bundle, QUEUE)
        first, second = (encode(x).encode() for x in (before, after))
        report = deletion_report(first)
        self.assertTrue(report["review"])
        row, = report["rows"]
        self.assertEqual(row["conflicting_action"], "DELETE")
        self.assertEqual(row["reason"], "invalid_wire_intent")
        self.assertIsNone(row["attempted_action"])
        self.assertIsNone(row["attempted_listing"])
        change, = compare_snapshots(first, second)["operation_evidence_changes"]
        self.assertEqual(change["changed_fields"], ["conflicting_action"])
        self.assertEqual(change["after"]["conflicting_action"], "unknown")
        self.assertNotIn("untrusted-text", encode(change))

    def test_unchanged_requests_stay_visible_as_counts_only(self):
        report = reconciliation_report(self.data, captured(delta_example()))
        self.assertEqual(report["changes"]["operation_evidence_changes"], 0)
        first = report["earlier"]["deletions"]
        self.assertEqual(first, report["later"]["deletions"])
        self.assertEqual(first["completed_without_attempt"], 1)
        self.assertEqual(first["binding_states"], {"no_target": 1})
        self.assertNotIn(identity(self.bundle["installation"])(QUEUE, 10), encode(report))
        self.assertFalse(report["replay_allowed"])

    def test_cli_example_keeps_historical_conflict_and_fenced_request(self):
        with TemporaryDirectory() as tmp, redirect_stdout(StringIO()):
            first = str(Path(tmp) / "deletions.json")
            self.assertEqual(rehearse.main(["example", "--deletions", first]), 0)
            self.assertEqual(rehearse.main(["deletions", first, first+".report"]), 2)
            report = decode(Path(first+".report").read_bytes())
            self.assertEqual(report["controls"]["binding_states"], {"different_listing": 1, "no_target": 1})
            self.assertEqual(report["controls"]["historical"], 1)
            self.assertEqual(report["controls"]["completed_without_attempt"], 1)
            self.assertFalse(report["replay_allowed"])

    def test_new_output_required_and_empty_review_distinguished(self):
        with TemporaryDirectory() as tmp, redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            for raw, code in ((encode(example()).encode(), 0), (self.data, 2)):
                path = Path(tmp) / f"input-{code}"
                target = path.with_suffix(".report")
                path.write_bytes(raw)
                command = ["deletions", str(path), str(target)]
                self.assertEqual(rehearse.main(command), code)
                content = target.read_bytes()
                self.assertEqual(decode(content), deletion_report(raw))
                self.assertEqual(rehearse.main(command), 1)
                self.assertEqual(target.read_bytes(), content)
