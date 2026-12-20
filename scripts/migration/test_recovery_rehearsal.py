"""Exercise the recovery report boundary without installing a lab or starting listeners."""

from unittest import TestCase
from unittest.mock import Mock, patch

from recovery_rehearsal import rehearse_recovery
from snapshot import decode, digest, encode


RELEASE = "a1" * 20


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


def handover():
    history = []
    for n, (issuer, action) in enumerate((
            ("legacy", "increase"), ("v2", "create"), ("legacy", "increase"),
            ("v2", "create"), ("v2", "adjust"), ("legacy", "increase")), 1):
        history.append(dict(generation=n, issuer=issuer, request=digest(action), frozen=True,
                            state="ready" if n <= 2 else "verified", proof=digest(n) if n > 2 else None,
                            outcome=None if n <= 2 else "unknown" if n == 5 else "acknowledged"))
    return dict(history=history, elapsed_us=500, stock_before_sha256=digest("stock"),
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
