"""Exercise the recovery report boundary without installing a lab or starting listeners."""

from pathlib import Path
import sys
from unittest import TestCase
from unittest.mock import Mock, patch

from recovery_rehearsal import rehearse_recovery
from snapshot import decode, digest, encode

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "foundation"), *sys.path]):
    from inventory_simulator import PATH, READBACK_SOLD_LOT
    from order_simulator import ORDERS, order_documents


RELEASE = "a1" * 20
INCREASE = ("PUT", f"{PATH}/{READBACK_SOLD_LOT}", {"quantity": "+1"})


def returns():
    def branch(name, shipped, writes):
        sample = dict(ledger_sha256=digest(["ledger", shipped]), market_sha256=digest(["market", shipped]),
                      writes_sha256=digest(list(range(writes))), writes=writes, received_writes=writes,
                      pending_writes=0, publisher_disabled=True)
        return dict(branch=name, reasons=["ledger_changed", "current_not_clear"] if shipped else [],
                    publish_allowed=False, elapsed_us=100 + shipped, restore_us=15 + shipped,
                    archive_sha256=digest("archive"), baseline_sha256=digest(["ledger", 0]),
                    projection_sha256=digest(["rows", shipped]), before=sample, after=sample.copy(),
                    outcome=dict(on_hand=14-shipped, reserved=1, shipped=shipped, sellable=13-shipped))

    return dict(catch_up=branch("catch_up", 0, 0), preserve=branch("preserve", 2, 3),
                restart_us=110, reservation_us=120, filing_us=130)


def version(order, tracking, status="PAID"):
    header, batches = order_documents(order)
    header["data"].update(sent_drive_thru=False, status=status)
    header["data"]["shipping"]["tracking_no"] = tracking
    return '"' + digest([header["data"], [header["meta"], batches]]) + '"'


def order_handover():
    first, second = f"{ORDERS}/71851", f"{ORDERS}/71852"
    status = {"field": "status", "value": "SHIPPED"}
    sent = [("PUT", first, {"shipping": {"tracking_no": "TRAIN-01"}}, version(71851, "")),
            ("PUT", first + "/status", status, version(71851, "TRAIN-01")),
            ("POST", first + "/drive_thru", None, version(71851, "TRAIN-01", "SHIPPED")),
            INCREASE,
            ("PUT", second + "/status", status, version(71852, "TRAIN-02"))]
    late = ("POST", second + "/drive_thru", None, version(71852, "TRAIN-02", "SHIPPED"))
    history = []
    for n, action in enumerate([INCREASE, *sent], 1):
        history.append(dict(generation=n, issuer="legacy" if n < 6 else "v2", order_write=action != INCREASE,
                            request=digest(action), frozen=True, state="ready" if n == 1 else "unknown" if n == 6 else "verified",
                            outcome=None if n == 1 else "unknown" if n == 6 else "acknowledged",
                            proof=digest(["review", n]) if 1 < n < 6 else None))
    return dict(history=history, frozen_issuers=6, unresolved_sends=1, received_writes=5, pending_writes=0,
                notices=1, writes=[digest(s[:3]) for s in sent], late_status="SHIPPED", blocked_notice=digest(late))


def handover():
    history = []
    for n, (issuer, action) in enumerate((
            ("legacy", INCREASE), ("v2", "create"), ("legacy", INCREASE),
            ("v2", "create"), ("v2", "adjust"), ("legacy", INCREASE)), 1):
        history.append(dict(generation=n, issuer=issuer, request=digest(action), frozen=True,
                            state="ready" if n <= 2 else "verified", proof=digest(n) if n > 2 else None,
                            outcome=None if n <= 2 else "unknown" if n == 5 else "acknowledged"))
    return dict(history=history, order_handover=order_handover(), elapsed_us=500, stock_before_sha256=digest("stock"),
                stock_after_sha256=digest("stock"), publisher="disabled", frozen_issuers=6,
                received_writes=4, pending_writes=0, writes=[row["request"] for row in history[2:]],
                race=dict(grants=1, admissions=1, state="sending", frozen=True))


class RecoveryRehearsalTests(TestCase):
    def setUp(self):
        self.catchup, self.fence = Mock(), Mock()
        self.catchup.verify.return_value = returns()
        self.fence.verify.return_value = handover()
        modules = patch.dict("sys.modules", verify_catchup=self.catchup, verify_fence=self.fence)
        modules.start()
        self.addCleanup(modules.stop)

    def test_both_fictional_labs_run_and_remain_on_hold(self):
        result = rehearse_recovery(release=RELEASE)
        self.catchup.verify.assert_called_once_with()
        self.fence.verify.assert_called_once_with()
        self.assertEqual(decode(encode(result)), dict(release=RELEASE, scope="fictional", outcome="hold",
                         publish_allowed=False, promotion_allowed=False, returns=returns(), handover=handover()))

    def test_missing_release_or_failed_lab_cannot_be_qualified(self):
        for bad in (None, False, "main", "0" * 40, "a" * 39, "g" * 40):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                rehearse_recovery(release=bad)
        self.catchup.verify.assert_not_called()
        self.catchup.verify.side_effect = RuntimeError("unavailable")
        with self.assertRaises(RuntimeError):
            rehearse_recovery(release=RELEASE)
        self.fence.verify.assert_not_called()

    def test_both_returns_must_match_the_same_baseline_and_measured_outcomes(self):
        verify = self.catchup.verify
        for name in ("catch_up", "preserve"):
            verify.return_value = returns()
            del verify.return_value[name]
            with self.subTest(missing=name), self.assertRaises(ValueError):
                rehearse_recovery(release=RELEASE)
            for key, change in (
                    ("branch", "other"), ("archive_sha256", digest("other")), ("baseline_sha256", digest("other")),
                    ("restore_us", 0), ("elapsed_us", 9), ("publish_allowed", True), ("reasons", ["unknown"]),
                    ("outcome", {"reserved": 1})):
                verify.return_value = returns()
                verify.return_value[name][key] = change
                with self.subTest(branch=name, key=key), self.assertRaises(ValueError):
                    rehearse_recovery(release=RELEASE)
            for key, change in (("ledger_sha256", digest("other")), ("writes_sha256", digest("other")),
                                ("market_sha256", digest("other")), ("received_writes", 4), ("writes", 4),
                                ("pending_writes", 1), ("publisher_disabled", False)):
                verify.return_value = returns()
                verify.return_value[name]["after"][key] = change
                with self.subTest(branch=name, after=key), self.assertRaises(ValueError):
                    rehearse_recovery(release=RELEASE)
        self.fence.verify.assert_not_called()

    def test_agreeing_samples_still_cannot_add_writes_or_change_quantities(self):
        verify = self.catchup.verify
        for change in (dict(writes=4, received_writes=4), dict(pending_writes=False), dict(publisher_disabled=False)):
            verify.return_value = returns()
            for side in ("before", "after"):
                verify.return_value["preserve"][side].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                rehearse_recovery(release=RELEASE)
        verify.return_value = returns()
        verify.return_value["preserve"]["outcome"].update(reserved=2, sellable=10)
        with self.assertRaises(ValueError):
            rehearse_recovery(release=RELEASE)

    def test_handover_requires_frozen_listeners_one_winner_and_exact_request_history(self):
        verify = self.fence.verify
        for key, change in (
                ("elapsed_us", True), ("stock_after_sha256", digest("other")), ("publisher", "enabled"),
                ("frozen_issuers", 5), ("received_writes", 3), ("pending_writes", 1),
                ("writes", handover()["writes"][::-1]), ("history", handover()["history"][1:]),
                ("race", dict(handover()["race"], grants=2))):
            verify.return_value = dict(handover(), **{key: change})
            with self.subTest(key=key), self.assertRaises(ValueError):
                rehearse_recovery(release=RELEASE)
        for key, change in (("issuer", "legacy"), ("generation", 3), ("outcome", "acknowledged"),
                            ("frozen", False), ("request", digest("other")), ("proof", None), ("state", "unknown")):
            verify.return_value = handover()
            verify.return_value["history"][4][key] = change
            with self.subTest(unknown=key), self.assertRaises(ValueError):
                rehearse_recovery(release=RELEASE)

    def test_inventory_only_or_incomplete_order_handover_cannot_qualify(self):
        result = self.fence.verify.return_value
        orders = result.pop("order_handover")
        with self.assertRaises(ValueError):
            rehearse_recovery(release=RELEASE)
        for field, change in (("history", orders["history"][:-1]), ("frozen_issuers", 5), ("received_writes", 4),
                              ("pending_writes", 1), ("pending_writes", False), ("unresolved_sends", 0),
                              ("notices", True), ("notices", 2), ("late_status", "PAID"), ("blocked_notice", None),
                              ("blocked_notice", orders["history"][3]["request"]), ("store", "unredacted")):
            result["order_handover"] = dict(orders, **{field: change})
            with self.subTest(field=field, change=change), self.assertRaises(ValueError):
                rehearse_recovery(release=RELEASE)

    def test_order_grants_keep_the_exact_order_version_and_unresolved_send(self):
        result = self.fence.verify.return_value
        history = result["order_handover"]["history"]
        stale = ("PUT", f"{ORDERS}/71851/status", {"field": "status", "value": "SHIPPED"}, version(71851, ""))
        for n, change in ((0, dict(generation=True)), (1, dict(issuer="v2")), (1, dict(order_write=False)),
                          (2, dict(request=digest(stale))), (2, dict(proof=history[1]["proof"])),
                          (3, dict(frozen=False)), (4, dict(order_write=True)), (5, dict(order_write=1)),
                          (5, dict(proof=digest("late"))), (5, dict(request=history[2]["request"])),
                          (5, dict(state="verified", outcome="acknowledged", proof=digest("late")))):
            result["order_handover"] = order_handover()
            result["order_handover"]["history"][n].update(change)
            with self.subTest(generation=n + 1, change=change), self.assertRaises(ValueError):
                rehearse_recovery(release=RELEASE)

    def test_store_writes_must_correspond_to_the_five_sent_grants_in_order(self):
        result = self.fence.verify.return_value
        orders = result["order_handover"]
        tracking, status, notice, quantity, lost = orders["writes"]
        for changed in ([tracking, status, notice, quantity], [tracking, status, notice, quantity, lost, notice],
                        [tracking, status, notice, quantity, notice], [tracking, notice, status, quantity, lost],
                        [tracking, status, notice, quantity, status],
                        [row["request"] for row in orders["history"][1:]]):
            result["order_handover"] = dict(orders, writes=changed)
            with self.subTest(writes=changed), self.assertRaises(ValueError):
                rehearse_recovery(release=RELEASE)
        # An internally consistent swap of both the observed and authorized order actions must also fail.
        h = orders["history"]
        result["order_handover"] = dict(orders, writes=[tracking, notice, status, quantity, lost])
        h[2], h[3] = dict(h[3], generation=3), dict(h[2], generation=4)
        with self.assertRaises(ValueError):
            rehearse_recovery(release=RELEASE)
