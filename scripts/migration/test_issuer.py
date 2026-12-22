"""Faults at the fictional handover boundary. verify_fence also exercises real SQL and HTTP."""

from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock
from uuid import uuid4

from issuer import INVENTORIES, Channel, Journal, Permit
from snapshot import digest


ENDPOINT = "/api/store/v1/orders/47"
MATCH = '"' + "a" * 64 + '"'
TRACK = ("PUT", ENDPOINT, {"shipping": {"tracking_no": "TRAIN-01"}}, MATCH)
SHIP = ("PUT", ENDPOINT + "/status", {"field": "status", "value": "SHIPPED"}, MATCH)
NOTIFY = ("POST", ENDPOINT + "/drive_thru", None, MATCH)
PAID = dict(order_id=47, status="PAID", shipping={"tracking_no": ""}, sent_drive_thru=False, total_count=1)
TRACKED = dict(PAID, shipping=TRACK[2]["shipping"])
SHIPPED = dict(TRACKED, status="SHIPPED")
NOTIFIED = dict(SHIPPED, sent_drive_thru=True)
OK = {"code": 200}


class IssuerTests(TestCase):
    def setUp(self):
        self.request = ("PUT", f"{INVENTORIES}/9", {"quantity": "+1"})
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
        for request in (("POST", INVENTORIES, {"quantity": "+1"}), ("PUT", f"{INVENTORIES}/8", {"quantity": "+1"}),
                        ("PUT", f"{INVENTORIES}/9", {"quantity": "+2"})):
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
                         (200, {"meta": {"code": 200}, "data": {"inventory_id": True}}),
                         (200, {"meta": {"code": 200}, "data": {"order_id": 9}}),
                         (200, {"meta": {"code": 200}, "data": None}), (200, None),
                         (200, {"meta": {"code": 201}}), (503, {})):
            self.market.handle.return_value = response
            self.assertEqual(self.call(), response)
            self.assertIn("state='unknown'", self.sql.call_args.args[0])

    def test_inventory_put_and_create_acknowledge_the_correct_reply(self):
        for action, status in ((self.request, 200), (("POST", INVENTORIES, {"quantity": 1}), 201)):
            self.channel.turn = replace(self.turn, request=digest(action))
            self.market.handle.return_value = status, {"meta": {"code": status}, "data": {"inventory_id": 9}}
            self.assertEqual(self.call(action), self.market.handle.return_value)
            self.assertIn("state='acknowledged'", self.sql.call_args.args[0])

    def order_call(self, permit, action=None, **options):
        self.channel.turn = replace(self.turn, request=digest(permit))
        method, path, body, token = action or permit
        arguments = dict(body_present=body is not None, if_match=token)
        return self.call((method, path, body), **{**arguments, **options})

    def read(self, data, *, token="b", **meta):
        fields = dict(OK, simulator_id=self.turn.store, simulator_order_id=47, simulator_order_token=token * 64)
        return 200, dict(meta={**fields, **meta}, data=data)

    def test_order_requires_exact_method_route_body_and_precondition(self):
        for action in (("POST", *TRACK[1:]), ("PUT", ENDPOINT + "1", *TRACK[2:]),
                       ("PUT", ENDPOINT, {"shipping": {"tracking_no": "TRAIN-02"}}, MATCH),
                       (*TRACK[:3], MATCH.replace("a", "b")), (*TRACK[:3], None), (*TRACK[:3], MATCH[1:-1]),
                       SHIP, NOTIFY, (*self.request, None)):
            self.assertEqual(self.order_call(TRACK, action)[0], 403)
        self.assertEqual(self.order_call(NOTIFY, body_present=True)[0], 403)
        self.assertEqual(self.order_call(self.request, NOTIFY)[0], 403)
        self.market.handle.assert_not_called()
        self.sql.assert_not_called()

    def test_stale_snapshot_missing_tracking_or_previous_notice_never_sends(self):
        for action, before in ((TRACK, self.read(PAID)), (SHIP, self.read(PAID, token="a")),
                               (NOTIFY, self.read(NOTIFIED, token="a")), (NOTIFY, self.read(TRACKED, token="a"))):
            self.market.handle.reset_mock()
            self.market.handle.return_value = before
            self.assertEqual(self.order_call(action)[0], 412)
            self.market.handle.assert_called_once_with("GET", ENDPOINT, None, "127.0.0.1", self.turn.store)
            self.assertIn("state='unknown'", self.sql.call_args.args[0])

    def test_order_reply_and_changed_read_must_show_the_requested_effect(self):
        for action, before, reply, after in (
                (TRACK, PAID, dict(meta=OK, data=TRACKED), TRACKED),
                (SHIP, TRACKED, dict(meta=OK, data={}), SHIPPED),
                (NOTIFY, SHIPPED, dict(meta=OK), NOTIFIED)):
            with self.subTest(action=action):
                prior = self.read(before, token="a")
                self.market.handle.side_effect = [prior, (200, reply), self.read(after)]
                self.assertEqual(self.order_call(action), (200, reply))
                self.assertIn("state='acknowledged'", self.sql.call_args.args[0])
                for readback in (None, (200, {}), (404, {"meta": {"code": 404}}),
                                 self.read(after, token="a"), self.read(after, simulator_id=str(uuid4())),
                                 self.read(after, simulator_order_id=48), self.read(dict(after, order_id=48)),
                                 self.read(dict(after, shipping={"tracking_no": "OTHER"})),
                                 self.read(dict(after, sent_drive_thru=1)), self.read(dict(after, total_count=True)),
                                 self.read(before)):
                    self.market.handle.side_effect = [prior, (200, reply), readback]
                    self.order_call(action)
                    self.assertIn("state='unknown'", self.sql.call_args.args[0])

    def test_ambiguous_replies_are_unknown_even_if_another_read_would_match(self):
        for action, before, after, bad in (
                (TRACK, PAID, TRACKED, dict(meta=OK, data=dict(TRACKED, order_id=48))),
                (TRACK, PAID, TRACKED, dict(meta=OK, data=PAID)),
                (SHIP, TRACKED, SHIPPED, dict(meta=OK, data={"inventory_id": 47})),
                (SHIP, TRACKED, SHIPPED, dict(meta=OK)),
                (NOTIFY, SHIPPED, NOTIFIED, dict(meta=OK, data={}))):
            for reply in (None, (200, bad), (200, None), (200, {"meta": None}),
                          (200, {"meta": {"code": 201}}), (201, {"meta": {"code": 201}})):
                self.market.handle.side_effect = [self.read(before, token="a"), reply, self.read(after)]
                self.assertEqual(self.order_call(action), reply)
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
