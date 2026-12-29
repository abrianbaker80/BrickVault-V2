"""Test the two timing boundaries without starting a server or reading user evidence."""

from contextlib import nullcontext, redirect_stdout
from copy import deepcopy
from hashlib import sha256
from io import StringIO
from pathlib import Path
import runpy
import sys
from unittest import TestCase
from unittest.mock import Mock, patch

from rehearsal_timing import assess_recovery, check_timed_rehearsal, switch_measurement, timed_rehearsal
from snapshot import digest, encode

with patch.object(sys, "path", sys.path.copy()):
    import verify_opening_reservation_volume as volume


SWITCH = 900_000_000_000
RECOVERY = 14_400_000_000_000
STOCK, QUEUE = digest("stock"), digest("queue")
SWEEPS = [digest(i) for i in range(3)]
CANDIDATE = dict(release="de" * 20, tree="ab" * 20, build_sha256=sha256(b"fictional API").hexdigest())


def switch(**change):
    marks = dict(started=10, admitted=11, offline=13, collected=16, reserved=20, finished=10 + SWITCH,
                 stock_sha256=STOCK, queue_sha256=QUEUE, sweep_hashes=SWEEPS)
    return switch_measurement(**{**marks, **change})


def receipt():
    return dict(scope="fictional", outcome="hold", branch="preserve", publish_allowed=False,
                capture_us=4, restore_us=RECOVERY // 1000 - 6, source_sha256=STOCK, restored_sha256=STOCK,
                positions=2000, orders=61, original_reserved=120, additional_reserved=3, on_hand=31920,
                remaining_usd="31.920", dispatches=0, writes=0, release="de" * 20, tree="ab" * 20)


def recovered(row):
    data = (encode(row) + "\n").encode()
    return assess_recovery(data, expected_sha256=sha256(data).hexdigest())


def restore():
    row = receipt()
    del row["release"], row["tree"]
    return row


def reopen(data, **changes):
    return check_timed_rehearsal(data, expected_sha256=sha256(data).hexdigest(), **{**CANDIDATE, **changes})


class TimingTests(TestCase):
    def check_held(self, row):
        self.assertEqual((row["scope"], row["outcome"]), ("fictional", "hold"))
        for key in ("cutover_allowed", "promotion_allowed", "publish_allowed"):
            self.assertIs(row[key], False)

    def test_switch_uses_one_elapsed_window_down_to_a_nanosecond(self):
        for delta, expected in ((-1, "within_target"), (0, "within_target"), (1, "over_target")):
            result = switch(finished=10 + SWITCH + delta)
            self.check_held(result)
            self.assertEqual(result["status"], expected)
            self.assertEqual(result["limit_ns"], SWITCH)
            self.assertEqual(result["elapsed_ns"], SWITCH + delta)
            self.assertEqual(result["upper_bound_ns"], result["elapsed_ns"])
            self.assertEqual(result["phases_ns"], dict(opening=1, outage=2, collection=3, reservation=4,
                                                       replay=SWITCH + delta - 10))

    def test_bad_timing_and_missing_or_duplicate_readbacks_stop_the_measurement(self):
        for change in (dict(admitted=10), dict(offline=17), dict(offline=False), dict(reserved=19.0),
                       dict(started=-1), dict(finished=2**63), dict(stock_sha256="0" * 64),
                       dict(queue_sha256="short"), dict(sweep_hashes=SWEEPS[:2]), dict(sweep_hashes=SWEEPS[:1]*3)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                switch(**change)

    def test_both_phases_count_and_truncation_cannot_give_a_false_pass(self):
        # Both fields are floored from ns to us. At a recorded 4h exactly, the
        # actual time could have exceeded the limit. Retain that uncertainty.
        for delta, expected in ((-2, "within_target"), (-1, "insufficient_precision"),
                                (0, "insufficient_precision"), (1, "over_target")):
            row = receipt()
            row["restore_us"] = RECOVERY // 1000 - row["capture_us"] + delta
            result = recovered(row)
            self.check_held(result)
            self.assertEqual(result["status"], expected)
            self.assertEqual(result["elapsed_ns"], RECOVERY + delta * 1000)
            self.assertEqual(result["upper_bound_ns"], result["elapsed_ns"] + 1998)
            self.assertEqual(result["limit_ns"], RECOVERY)
            self.assertEqual(result["phases_ns"]["capture"], 4000)
            self.assertEqual(result["ledger_sha256"], STOCK)
            self.assertEqual(result["release"], row["release"])

    def test_recovery_requires_the_exact_original_receipt_and_separate_pin(self):
        absent = assess_recovery(None, expected_sha256=None)
        self.check_held(absent)
        self.assertIsNone(absent["elapsed_ns"])
        self.assertEqual(absent["status"], "unmeasured")
        raw = encode(receipt()).encode()
        pin = sha256(raw).hexdigest()
        changed = encode(dict(receipt(), capture_us=1)).encode()
        duplicates = b'{"writes":1,' + raw[1:]
        for data, reference in ((None, pin), (raw, None), (changed, pin), (raw + b"\n", pin),
                                (duplicates, sha256(duplicates).hexdigest())):
            with self.subTest(pin=reference), self.assertRaises(ValueError):
                assess_recovery(data, expected_sha256=reference)

    def test_tampered_controls_and_partial_evidence_cannot_qualify_even_with_a_new_pin(self):
        base = receipt()
        for name in base:
            with self.subTest(missing=name), self.assertRaises(ValueError):
                recovered({k: v for k, v in base.items() if k != name})
        for key, value in (("writes", 1), ("writes", False), ("dispatches", 1), ("capture_us", True),
                           ("restore_us", 0), ("capture_us", 0), ("release", "0"*40), ("tree", "branch"),
                           ("positions", 1999), ("orders", 60), ("original_reserved", 119),
                           ("additional_reserved", 2), ("remaining_usd", "31.92"), ("on_hand", 31919),
                           ("source_sha256", digest("other")), ("publish_allowed", 0), ("publish_allowed", True),
                           ("promotion_allowed", True), ("outcome", "pass"), ("scope", "live"),
                           ("branch", "catch_up")):
            with self.subTest(field=key), self.assertRaises(ValueError):
                recovered(dict(base, **{key: value}))


class PairedTimingTests(TestCase):
    def test_limits_remain_separate_and_operational_result_unmeasured(self):
        original = dict(restore(), restore_us=RECOVERY // 1000 - 4)
        late = switch(finished=11 + SWITCH)
        row = timed_rehearsal(late, original, **CANDIDATE)
        self.assertEqual(reopen(encode(row).encode()), row)
        self.assertEqual(row["restore"], original)
        self.assertEqual(row["switch"], late)
        self.assertEqual(row["switch"]["status"], "over_target")
        self.assertEqual(row["recovery"]["status"], "insufficient_precision")
        self.assertEqual(row["operational_result"], "unmeasured")
        self.assertEqual(row["outcome"], "hold")
        self.assertFalse(row["publish_allowed"] or row["cutover_allowed"] or row["promotion_allowed"])

    def test_pinned_bytes_candidate_and_attempt_must_match(self):
        row = timed_rehearsal(switch(), restore(), **CANDIDATE)
        data = encode(row).encode()
        other = timed_rehearsal(switch(queue_sha256=digest("other")), dict(restore(), capture_us=5), **CANDIDATE)
        with self.assertRaises(ValueError):
            check_timed_rehearsal(encode(other).encode(), expected_sha256=sha256(data).hexdigest(), **CANDIDATE)
        for key in CANDIDATE:
            with self.subTest(key=key), self.assertRaises(ValueError):
                reopen(data, **{key: "1" * len(CANDIDATE[key])})
        for invalid in (data[:-1], b'{"restore":null,' + data[1:], data + b"\n", b"{}",
                        encode(dict(row, switch=other["switch"])).encode(),
                        encode(dict(row, restore=other["restore"], recovery=other["recovery"])).encode()):
            with self.assertRaises(ValueError):
                reopen(invalid)

    def test_rederive_phase_totals_controls_and_both_statuses_even_with_fresh_pin(self):
        original = timed_rehearsal(switch(), restore(), **CANDIDATE)
        for at, key, value in [("", "unexpected", True), ("", "cutover_allowed", 0), ("", "outcome", "pass"),
                               ("switch", "elapsed_ns", 42), ("switch", "status", "over_target"),
                               ("switch", "controls", {}), ("switch", "sweep_hashes", SWEEPS[:1] * 3),
                               ("restore", "writes", False), ("restore", "release", CANDIDATE["release"]),
                               ("restore", "restored_sha256", QUEUE), ("restore", "restore_us", True),
                               ("recovery", "status", "over_target"), ("recovery", "upper_bound_ns", 10)]:
            row = deepcopy(original)
            (row[at] if at else row)[key] = value
            with self.subTest(at=at, key=key), self.assertRaises(ValueError):
                reopen(encode(row).encode())
        for invalid in (None, {}, dict(switch()["phases_ns"], opening=True)):
            row = deepcopy(original)
            row["switch"]["phases_ns"] = invalid
            with self.assertRaises(ValueError):
                reopen(encode(row).encode())

    def test_record_cli_uses_one_switch_and_replays_that_attempt_on_restored_build(self):
        lab, rescue = Mock(), Mock()
        replay = Mock()
        run = Mock(return_value=(switch(), replay))

        def recover(source, callback):
            self.assertIs(source, lab)
            callback(rescue)
            print("restored")
            return restore()

        output = StringIO()
        with patch.multiple(volume, isolated_instance=Mock(return_value=nullcontext(lab)), local_port=Mock(),
                            TemporaryDirectory=Mock(return_value=nullcontext("unused")),
                            _switch=run, restore_volume=recover), \
                patch.object(Path, "read_bytes", return_value=b"fictional API"), redirect_stdout(output):
            lab.path, rescue.path = Path("source"), Path("restored")
            volume.main(["--record", CANDIDATE["release"], CANDIDATE["tree"]])
        run.assert_called_once_with(lab)
        replay.assert_called_once_with(rescue)
        progress, data = output.getvalue().splitlines()
        self.assertEqual(progress, "restored")
        self.assertEqual(reopen(data.encode()), timed_rehearsal(switch(), restore(), **CANDIDATE))

    def test_reject_bad_arguments_before_creating_lab(self):
        with patch.object(volume, "TemporaryDirectory", side_effect=AssertionError):
            for args in (["--record"], ["--record", "main", CANDIDATE["tree"]],
                         ["--record", CANDIDATE["release"], "0" * 40]):
                with self.assertRaises((SystemExit, ValueError)):
                    volume.main(args)

    def test_never_report_an_attempt_with_failed_replay_or_changed_build(self):
        def recover(lab, callback):
            callback(Mock())
            return restore()

        api = CANDIDATE["build_sha256"]
        for i in range(1, 5):
            builds = [api] * 5
            builds[i] = digest("changed")
            with self.subTest(step=i), patch.object(volume, "_switch", return_value=(switch(), Mock())), \
                    patch.object(volume, "_build", side_effect=builds), patch.object(volume, "restore_volume", recover), \
                    self.assertRaises(ValueError):
                volume._record(Mock(), CANDIDATE["release"], CANDIDATE["tree"])
        for recovery in (recover, lambda *_: restore()):
            with patch.object(volume, "_switch", return_value=(switch(), Mock(side_effect=ValueError))), \
                    patch.object(volume, "_build", return_value=api), patch.object(volume, "restore_volume", recovery), \
                    self.assertRaises(ValueError):
                volume._record(Mock(), CANDIDATE["release"], CANDIDATE["tree"])


class VolumeTimingTests(TestCase):
    def test_switch_only_times_from_import_through_final_sql_without_restoring(self):
        lab, owner, market = Mock(), Mock(), Mock()
        market.lock = nullcontext()
        market.lots = {90042: {"quantity": 5}}
        empty = dict(reservationChoices=[])
        review = dict(incrementalQuantity=3, eligibleUnclaimedQuantity=14, shortfall=0)
        choice = dict(quantity=3, inventoryId="90041")
        owner.call.side_effect = [empty, empty, dict(reservationChoices=[choice], openingDemandReviews=[review])]
        clock = [100]

        def advance(delta, value=None):
            def action(*args, **kwargs):
                clock[0] += delta
                return value
            return Mock(side_effect=action)

        def read_all(lab, owner, orders, market, step):
            clock[0] += 3
            return step, SWEEPS[step]

        lab.sql = advance(5, "1|0|0")
        restore = Mock(side_effect=AssertionError)
        with patch.multiple(volume, isolated_instance=Mock(return_value=nullcontext(lab)),
                            TemporaryDirectory=Mock(return_value=nullcontext("unused")), local_port=Mock(),
                            _disconnected=Mock(), monotonic_ns=lambda: clock[0], populate=advance(1),
                            SimulatedOrders=Mock(), store=Mock(return_value=market), sales=Mock(), new_sale=advance(2),
                            start=Mock(), stop=Mock(), signed_in=Mock(return_value=owner), read_all=read_all,
                            send=Mock(return_value={}), check_stock=advance(4, STOCK), check_orders=Mock(return_value=QUEUE),
                            restore_volume=restore), patch("builtins.print"):
            result = volume.rehearse_switch()
        self.assertEqual(result["phases_ns"], dict(opening=1, outage=2, collection=13, reservation=4, replay=9))
        self.assertEqual(result["sweep_hashes"], SWEEPS)
        self.assertEqual(market.lots[90042]["quantity"], 4)
        self.assertEqual(result["elapsed_ns"], clock[0] - 100)
        restore.assert_not_called()

    def test_default_path_still_runs_restore_and_returns_its_unchanged_result(self):
        lab, reconcile, report = Mock(), Mock(), receipt()
        with patch.object(volume, "_switch", return_value=(switch(), reconcile)), \
                patch.object(volume, "restore_volume", return_value=report) as restore, patch("builtins.print"):
            self.assertIs(volume.verify(lab), report)
        restore.assert_called_once_with(lab, reconcile)

    def test_cli_rejects_operational_arguments_before_creating_an_instance(self):
        path = Path(volume.__file__)
        with patch.object(sys, "path", sys.path.copy()), patch.object(sys, "argv", [str(path), "--switch-only", "db"]), \
                patch("tempfile.TemporaryDirectory", side_effect=AssertionError), self.assertRaises(SystemExit):
            runpy.run_path(str(path), run_name="__main__")
