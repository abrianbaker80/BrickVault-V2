"""Faults at the fictional handover boundary. verify_fence also exercises real SQL and HTTP."""

from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock
from uuid import uuid4

from issuer import Channel, Journal, Permit
from snapshot import digest


class IssuerTests(TestCase):
    def setUp(self):
        self.request = ("PUT", "/lot/9", {"quantity": "+1"})
        self.turn = Permit(str(uuid4()), 2, "v2", str(uuid4()), digest(self.request))
        self.market = Mock(store_id=self.turn.store)
        self.market.result.side_effect = lambda code: (code, None)
        self.sql = Mock(return_value=b"1")
        self.journal = Journal(self.sql)
        self.channel = Channel(self.market, self.journal, self.turn)

    def call(self, request=None, **options):
        arguments = dict(peer="127.0.0.1", expected_store=self.turn.store, body_present=True)
        return self.channel.handle(*(request or self.request), **{**arguments, **options})

    def test_store_issuer_and_exact_request_cannot_be_substituted(self):
        with self.assertRaises(ValueError):
            replace(self.turn, issuer="other")
        for arguments in ({"peer": "::1"}, {"expected_store": None}, {"expected_store": str(uuid4())},
                          {"body_present": False}, {"if_match": "unexpected"}):
            self.assertIn(self.call(**arguments)[0], (403, 412))
        for request in (("POST", "/lot/9", {"quantity": "+1"}), ("PUT", "/lot/8", {"quantity": "+1"}),
                        ("PUT", "/lot/9", {"quantity": "+2"})):
            self.assertEqual(self.call(request)[0], 403)
        self.market.store_id = str(uuid4())
        self.assertEqual(self.call()[0], 412)
        self.market.handle.assert_not_called()
        self.sql.assert_not_called()

    def test_missing_or_unreadable_admission_never_calls_store(self):
        self.sql.return_value = b""
        self.assertEqual(self.call()[0], 403)
        self.sql.return_value = b"unexpected"
        with self.assertRaises(ValueError):
            self.call()
        self.sql.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            self.call()
        self.market.handle.assert_not_called()

    def test_missing_reply_wrong_lot_or_mismatched_meta_is_unknown(self):
        for response in (None, (200, {"meta": {"code": 200}, "data": {"inventory_id": 8}}),
                         (200, {"meta": {"code": 201}}), (503, {})):
            self.market.handle.return_value = response
            self.assertEqual(self.call(), response)
            self.assertIn("state='unknown'", self.sql.call_args.args[0])

    def test_failure_between_admission_and_outcome_leaves_the_send_unresolved(self):
        self.market.handle.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            self.call()
        self.sql.assert_called_once()
        self.assertIn("state='sending'", self.sql.call_args.args[0])
        self.market.handle.side_effect = None
        self.market.handle.return_value = 200, {"meta": {"code": 200}, "data": {"inventory_id": 9}}
        self.sql.side_effect = [b"1", b""]
        with self.assertRaises(ValueError):
            self.call()
        self.assertEqual(self.market.handle.call_count, 2)

    def test_unknown_send_needs_matching_review_and_cannot_be_marked_confirmed(self):
        proof = dict(store=self.turn.store, request=self.turn.request, generation=2, outcome="unknown",
                     comparison=digest("store"), attempt=str(uuid4()), intent=str(uuid4()),
                     decision="operator_closed_unattributed")
        for key, changed in (("store", str(uuid4())), ("request", digest("different")), ("generation", 1),
                             ("outcome", "acknowledged"), ("comparison", None), ("attempt", None),
                             ("intent", None), ("decision", "confirmed")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.journal.record_review(self.turn, "unknown", {**proof, key: changed})
        with self.assertRaises(ValueError):
            self.journal.record_review(replace(self.turn, issuer="legacy"), "unknown", proof)
        self.sql.assert_not_called()
