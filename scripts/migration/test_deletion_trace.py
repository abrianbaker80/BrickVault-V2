"""Fictional queue evidence for offline deletion review."""

from unittest import TestCase

from deletion_trace import trace
from effects import ACKS, QUEUE
from examples import delta_example, example, uid
from history import CACHE
from opening import opening_plan
from snapshot import encode, identity
from test_snapshot import rows, update


def plan(bundle):
    for name in (QUEUE, ACKS, "inventory_items"):
        if name in bundle["sources"]:
            update(bundle, name)
    return opening_plan(encode(bundle).encode())


def deletion(bundle, **changes):
    request, = rows(bundle, QUEUE)
    request.update(operation="DELETE", attempt_operation="DELETE")
    request.update(changes)
    return request


def without_wire(bundle, **changes):
    request = deletion(bundle, has_dispatch_attempt=False, attempt_operation=None, attempt_inventory_id=None,
                       has_remote_result=False, has_processed_at=False, retry_count=0)
    request.update(changes)
    return request


class DeletionTraceTests(TestCase):
    def test_unchanged_completed_without_dispatch_stays_fenced(self):
        first, later = example(), delta_example()
        for bundle in (first, later):
            without_wire(bundle, inventory_id=None)
        opening = plan(first)
        before = encode(opening)
        result = trace(opening)
        self.assertEqual(before, encode(opening))
        self.assertEqual(result, trace(plan(later)))
        row, = result["rows"]
        self.assertEqual(row["reason"], "missing_wire_intent")
        self.assertEqual(row["queued_action"], "DELETE")
        self.assertFalse(row["has_dispatch_attempt"])
        for field in ("attempted_action", "attempted_listing", "target", "target_listing", "acknowledgements"):
            self.assertIsNone(row[field])
        self.assertEqual(result["controls"], dict(
            total=1, historical=0, fenced=1, without_attempt=1, completed_without_attempt=1,
            binding_states={"no_target": 1}, acknowledgements=None, exception_counts={"missing_wire_intent": 1}))
        for flag in ("posting_allowed", "promotion_allowed", "publish_allowed", "replay_allowed"):
            self.assertIs(result[flag], False)

    def test_acknowledgements_cannot_fill_an_absent_dispatch_or_clear_the_fence(self):
        bundle = example(interrupted=True)
        request = without_wire(bundle)
        rows(bundle, QUEUE).append(dict(request, queue_id=77))
        rows(bundle, ACKS).append(dict(rows(bundle, ACKS)[0], acknowledgement_id=uid(20), inventory_id=12))
        result = trace(plan(bundle))
        identify = identity(bundle["installation"])
        sources = [r["source"] for r in result["rows"]]
        self.assertEqual(sources, sorted(identify(QUEUE, i) for i in (10, 77)))
        for row in result["rows"]:
            self.assertEqual(row["target"], identify("inventory_items", 11))
            self.assertEqual(row["target_listing"], identify(CACHE, 999))
            self.assertEqual(row["binding_state"], "present_unverified")
            self.assertIsNone(row["attempted_listing"])
            self.assertEqual(row["disposition"], "fenced")
            if row["source"] == identify(QUEUE, 10):
                self.assertEqual(row["acknowledgements"], dict(historical=1, fenced=1))
                self.assertEqual(row["acknowledgement_exceptions"], ["unmatched_acknowledgement"])
            else:
                self.assertEqual(row["acknowledgements"], dict(historical=0, fenced=0))
        self.assertEqual(result["controls"]["acknowledgements"], dict(historical=1, fenced=1))
        self.assertEqual(result["controls"]["fenced"], 2)

    def test_historical_disposition_does_not_erase_a_different_or_missing_binding(self):
        for local, state, issue in ((11, "same_listing", None), (12, "different_listing", "verify_historical_binding"),
                                    (84, "missing_target", "missing_effect_target")):
            with self.subTest(state=state):
                bundle = example()
                deletion(bundle, inventory_id=local)
                result = trace(plan(bundle))
                row, = result["rows"]
                self.assertEqual(row["disposition"], "historical")
                self.assertEqual(row["binding_state"], state)
                self.assertEqual(row["attempted_listing"], identity(bundle["installation"])(CACHE, 999))
                self.assertEqual(row["exceptions"], [issue] if issue else [])
                self.assertFalse(result["replay_allowed"])

    def test_contradictory_actions_preserve_both_directions_and_skip_other_requests(self):
        bundle = example()
        self.assertEqual(trace(plan(bundle))["rows"], [])
        for queued, attempted in (("DELETE", "UPDATE"), ("UPDATE", "DELETE")):
            deletion(bundle, operation=queued, attempt_operation=attempted)
            row, = trace(plan(bundle))["rows"]
            self.assertEqual((row["queued_action"], row["attempted_action"]), (queued, attempted))
            self.assertEqual((row["disposition"], row["reason"]), ("fenced", "invalid_wire_intent"))
        without_wire(bundle, attempt_inventory_id=999)
        row, = trace(plan(bundle))["rows"]
        self.assertEqual(row["reason"], "invalid_wire_intent")
        self.assertIsNone(row["attempted_listing"])
        self.assertIsNone(row["attempted_action"])

    def test_missing_remote_or_unbound_target_never_implies_a_successful_deletion(self):
        bundle = example()
        deletion(bundle, attempt_inventory_id=None)
        row, = trace(plan(bundle))["rows"]
        self.assertIsNone(row["attempted_listing"])
        self.assertEqual((row["attempted_action"], row["reason"]), ("DELETE", "invalid_wire_intent"))
        deletion(bundle, inventory_id=12, attempt_inventory_id=9090)
        rows(bundle, "inventory_items")[1]["bl_inventory_id"] = None
        row, = trace(plan(bundle))["rows"]
        self.assertEqual(row["binding_state"], "unbound_target")
        self.assertIsNone(row["target_listing"])
        self.assertEqual(row["attempted_listing_owners"], 0)
        self.assertIn("verify_historical_binding", row["exceptions"])

    def test_duplicate_binding_and_opaque_identity(self):
        bundle = example()
        deletion(bundle, queue_id=1234567890, inventory_id=12, attempt_inventory_id=9876543210)
        for lot in rows(bundle, "inventory_items")[1:]:
            lot["bl_inventory_id"] = 9876543210
        result = trace(plan(bundle))
        row, = result["rows"]
        self.assertEqual(row["attempted_listing_owners"], 2)
        self.assertIn("duplicate_remote_binding", row["target_exceptions"])
        for value in ("1234567890", "9876543210", "Fiction-1", "Sample-2", uid(100)):
            self.assertNotIn(value, encode(result))
        for field in ("source", "target", "target_listing", "attempted_listing"):
            self.assertNotIn(row[field], encode(result["controls"]))
