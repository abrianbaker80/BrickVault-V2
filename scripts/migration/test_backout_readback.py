"""Fictional receipt faults. No installed instance or listener is required."""

from contextlib import contextmanager, nullcontext
from copy import deepcopy
from datetime import datetime
import sys
from unittest import TestCase
from unittest.mock import patch

import test_backout as fixture
from test_backout_timing import FROZEN
from test_effect_boundary import sample
from test_recovery_rehearsal import returns
from effect_boundary import SHIPMENT_DELTAS, assess, check_shipment
from examples import uid
from snapshot import decode, digest, encode

with patch.object(sys, "path", sys.path.copy()):
    import verify_catchup
    from backout_readback import Readback, _dispatch, ledger
    from verify_backout import _sample


def _shipment(proof, market):
    parcel = uid(911)
    tracking = "TRAIN-" + parcel
    state = proof["custody"]
    state["parcels"][0]["id"] = parcel
    handoff, pack, pick = state["events"]
    for row in (handoff, pack, state["costs"][0], state["balances"][0], proof["postage"]):
        row["parcelId"] = parcel
    proof["postage"]["trackingNumber"] = market["orders"][0]["order"]["shipping"]["tracking_no"] = tracking
    proof["basis"]["purchaseRevision"] = 7
    proof["slips"] = [dict(format=fmt, parcelId=parcel) for fmt in ("A4", "Letter")]
    proof["receipts"] = []
    for version, event in enumerate((pick, pack, handoff), 1):
        event.update(version=version, orderRevision=2, commandId=uid(920+version))
        proof["receipts"].insert(0, dict(revision=version, entityId=event["id"], commandId=event["commandId"],
                                        kind="fulfillment-custody"))
    steps, events = [], []
    for n, kind in enumerate(("tracking", "status", "drive-thru")):
        key = uid(930+n)
        history = [("sending", "wire_claimed"), ("verify", "write_acknowledged"), ("confirmed", "confirmed_by_readback")]
        seconds = [1, 2, 3] if kind == "tracking" else [7, 8, 9]
        if kind == "status":
            history[1:] = [("verify", "write_outcome_unknown"), ("confirmed", "observed_converged"),
                           ("pending", "shipment_manifest_changed"), ("confirmed", "observed_converged")]
            seconds = [4, 5, 6, 10, 11]
        for version, (state, reason) in enumerate(history, 1):
            second = seconds[version-1]
            event = dict(stepId=key, version=version, state=state, reason=reason,
                         recordedAt=f"2026-01-02T11:10:{second:02d}Z",
                         evidenceOrderRevision=3 if second == 11 else None if second == 10 else 2,
                         httpStatus=200 if state == "confirmed" or reason == "write_acknowledged" else None,
                         observedTracking=None, observedStatus=None, observedDriveThru=None)
            if state in ("sending", "confirmed"):
                event.update(observedTracking="" if second == 1 else tracking,
                             observedStatus="PAID" if second < 6 else "SHIPPED", observedDriveThru=second >= 9)
            events.append(event)
        steps.append(dict(id=key, handoffId=handoff["id"], parcelId=parcel, kind=kind, version=len(history),
                          state="confirmed", reason=events[-1]["reason"], trackingNumber=tracking, expectedTracking=tracking,
                          observedTracking=tracking, observedStatus=events[-1]["observedStatus"],
                          observedDriveThru=events[-1]["observedDriveThru"]))
    proof["dispatch"] = dict(steps=steps, events=events)
    path = f"{fixture.ORDERS}/{fixture.READBACK_ORDER}"
    return [("PUT", path, {"shipping": {"tracking_no": tracking}}),
            ("PUT", path + "/status", {"field": "status", "value": "SHIPPED"}),
            ("POST", path + "/drive_thru", None)]


def _micros(instant):
    return int(datetime.fromisoformat(instant).timestamp()) * 1_000_000


def _branch(summary, *, preserved):
    case = fixture.BackoutTests()
    case.setUp()
    market = case.observe()
    baseline, frozen = sample(_micros(fixture.START)), sample(_micros(FROZEN))
    for point in (baseline, frozen):
        point["purchases"]["purchase"] = point["purchases"].pop("sold")
    writes, proof = [], None
    if preserved:
        proof = case.proof
        writes = _shipment(proof, market)
        frozen["gates"].update(dispatches=3, write_calls=3)
        frozen["bin_revisions"] = [["purchase", name, n] for n, name in enumerate(("pick", "pack", "handoff"), 5)]
        frozen["purchases"]["purchase"][0] = 7
        for name, count in dict(SHIPMENT_DELTAS, fulfillment_dispatch_events=len(proof["dispatch"]["events"])).items():
            frozen["facts"][name][0] += count
            frozen["facts"][name][1] = "f" * 64
    else:
        header, items = fixture.sale(fixture.FIRST)
        market["orders"] = [dict(order=header["data"], line=items["data"][0][0])]
        market["checkpoint"]["receivedWrites"] = 0
        sold, = [row for row in market["inventory"] if row["inventory_id"] == fixture.READBACK_SOLD_LOT]
        sold["quantity"] += 2
    decision = check_shipment(baseline, frozen, proof) if preserved else assess(baseline, frozen)
    rows = fixture.project(case.seed, market, proof)
    sample_before = _sample(frozen, market, writes)
    summary.update(projection_sha256=digest(rows), baseline_sha256=ledger(baseline),
                   before=sample_before, after=sample_before.copy())
    boundary = dict(decision=decision, archive_sha256=summary["archive_sha256"], baseline=digest(baseline),
                    frozen=digest(frozen), baseline_us=baseline["captured_us"], frozen_us=frozen["captured_us"])
    saved = dict(boundary=boundary, market=market, shipment=deepcopy(proof), recovered_at=fixture.END)
    return dict(summary=summary, rows=rows, saved=saved, seal=digest([rows, saved]), baseline=baseline,
                frozen=frozen, final=dict(frozen, captured_us=_micros(fixture.END)+1), proof=proof)


class BackoutReadbackTests(TestCase):
    def setUp(self):
        self.summary = returns()
        self.clean = _branch(self.summary["catch_up"], preserved=False)
        self.shipped = _branch(self.summary["preserve"], preserved=True)

    def test_only_canonical_business_rows_are_released_after_closure(self):
        active = []

        @contextmanager
        def running(*args):
            active.append(True)
            try:
                yield None
            finally:
                active.pop()

        def installed(*args, readback):
            self.assertEqual(len(active), 3)
            readback.record(**self.clean)
            readback.record(**self.shipped)
            return self.summary

        def completed(readback, summary):
            self.assertFalse(active)
            return finish(readback, summary)

        finish = Readback.finish
        with patch.object(verify_catchup, "simulator", running), patch.object(verify_catchup, "running_simulator", running), \
                patch.object(verify_catchup, "isolated_instance", running), patch.object(verify_catchup, "local_port"), \
                patch.object(verify_catchup, "TemporaryDirectory", return_value=nullcontext(".")), \
                patch.object(verify_catchup, "exercise", installed), patch.object(Readback, "finish", completed):
            summary, cases = verify_catchup.verify_readback()
        self.assertEqual(summary, self.summary)
        self.assertEqual(set(cases), {"catch_up", "preserve"})
        for name, sample in (("catch_up", self.clean), ("preserve", self.shipped)):
            payload = cases[name]
            data = decode(payload)
            self.assertIs(type(payload), bytes)
            self.assertEqual(payload, encode(data).encode())
            self.assertEqual(data, dict(branch=name, rows=sample["rows"], projection_sha256=digest(sample["rows"]),
                             actions=["tracking", "status", "drive-thru"] if sample["proof"] else [],
                             tracking="TRAIN-" + uid(911) if sample["proof"] else None,
                             picked_at="2026-01-02T11:01:00+00:00" if sample["proof"] else None))
            sample["rows"]["orders"].clear()
            self.assertTrue(decode(payload)["rows"]["orders"])
        with patch.object(verify_catchup, "verify_readback", return_value=(summary, cases)):
            self.assertEqual(verify_catchup.verify(), summary)

    def test_require_both_branches_exactly_once_and_validate_summary(self):
        collector = Readback()
        collector.record(**self.clean)
        with self.assertRaises(ValueError):
            collector.finish(self.summary)
        with self.assertRaises(ValueError):
            collector.record(**self.clean)
        collector.record(**self.shipped)
        for change in (dict(projection_sha256=digest("substitution")), dict(before={}), dict(publish_allowed=True)):
            with patch.dict(self.summary["preserve"], change), self.assertRaises(ValueError):
                collector.finish(self.summary)
        with patch.dict(self.summary, restart_us=False), self.assertRaises(ValueError):
            collector.finish(self.summary)

    def test_last_read_must_match_original_receipt_and_both_boundary_captures(self):
        for change in (lambda r: r["saved"].update(recovered_at="2026-01-02T12:50:00Z"),
                       lambda r: r["saved"]["market"]["checkpoint"].update(storeId="other"),
                       lambda r: r["proof"]["postage"].update(trackingNumber="other"),
                       lambda r: r["final"].update(lineage=digest("changed")),
                       lambda r: r["baseline"].update(captured_us=1),
                       lambda r: r["summary"]["before"].update(writes_sha256=digest(["duplicate"]))):
            sample = deepcopy(self.shipped)
            change(sample)
            with self.assertRaises(ValueError):
                Readback().record(**sample)

    def test_catch_up_cannot_inherit_a_shipment_or_reuse_a_changed_market(self):
        for change in (lambda r: r["saved"].update(shipment=self.shipped["proof"]),
                       lambda r: r["saved"]["market"]["checkpoint"].update(receivedWrites=1),
                       lambda r: r["saved"]["boundary"].update(archive_sha256=digest("other")),
                       lambda r: r["saved"]["boundary"].update(baseline_us=1),
                       lambda r: r["rows"]["orders"][0].update(shipped_at="2026-01-02T10:03:00")):
            sample = deepcopy(self.clean)
            change(sample)
            sample["summary"]["projection_sha256"] = digest(sample["rows"])
            sample["seal"] = digest([sample["rows"], sample["saved"]])
            with self.assertRaises(ValueError):
                Readback().record(**sample)

    def test_even_resealed_rows_cannot_substitute_business_evidence(self):
        for change in (lambda r: r["rows"]["order_items"][0].update(inventory_id=11),
                       lambda r: r["rows"]["order_item_allocations"][0].update(order_item_id=42),
                       lambda r: r["rows"]["order_item_allocations"][1].update(quantity_reserved=2),
                       lambda r: r["rows"]["order_item_allocations"][0].update(inventory_location_id=22),
                       lambda r: r["rows"]["orders"][0].update(drive_thru_sent=False),
                       lambda r: r["rows"]["orders"][0].update(token="private"),
                       lambda r: r["rows"]["order_item_shortages"].append(dict(payload="private")),
                       lambda r: r["saved"].update(recovered_at=FROZEN),
                       lambda r: r["saved"]["boundary"].update(frozen_us=1)):
            sample = deepcopy(self.shipped)
            change(sample)
            sample["summary"]["projection_sha256"] = digest(sample["rows"])
            sample["seal"] = digest([sample["rows"], sample["saved"]])
            with self.assertRaises(ValueError):
                Readback().record(**sample)

    def test_lost_status_must_be_confirmed_on_the_same_parcel_without_a_second_send(self):
        for change in (lambda p: p["dispatch"]["steps"][1].update(state="verify"),
                       lambda p: p["dispatch"]["steps"][1].update(parcelId="different"),
                       lambda p: p["dispatch"]["steps"][2].update(observedDriveThru=False),
                       lambda p: p["dispatch"]["events"][1].update(state="sending"),
                       lambda p: p["dispatch"]["events"].pop(),
                       lambda p: p["dispatch"]["events"][4].update(httpStatus=200),
                       lambda p: p["dispatch"]["events"][7].update(evidenceOrderRevision=2),
                       lambda p: p["receipts"][1].update(entityId="other"),
                       lambda p: p["custody"]["events"][-1].update(recordedAt=FROZEN)):
            sample = deepcopy(self.shipped)
            change(sample["proof"])
            sample["saved"]["shipment"] = sample["proof"]
            sample["seal"] = digest([sample["rows"], sample["saved"]])
            with self.assertRaises(ValueError):
                Readback().record(**sample)

    def test_revision_three_cannot_substitute_for_the_pre_notice_confirmation(self):
        proof = self.shipped["proof"]
        frozen = datetime.fromisoformat(FROZEN)
        dispatch = proof["dispatch"]
        # Remove the first convergence. Keep the later recheck, contiguous
        # versions and a matching step head so counts alone cannot catch it.
        dispatch["events"].pop(5)
        dispatch["steps"][1]["version"] = 4
        for event in dispatch["events"][5:7]:
            event["version"] -= 1
        self.assertEqual(dispatch["events"][6]["evidenceOrderRevision"], 3)
        with self.assertRaises(ValueError):
            _dispatch(proof, frozen)

    def test_lost_reply_and_claim_must_follow_version_order_and_time(self):
        proof = self.shipped["proof"]
        claim, lost = proof["dispatch"]["events"][3:5]
        frozen = datetime.fromisoformat(FROZEN)
        # Exchanging both version and instant preserves a plausible timeline.
        # It still puts the missing reply ahead of the only send.
        first, second = claim["recordedAt"], lost["recordedAt"]
        with patch.dict(claim, version=2, recordedAt=second), patch.dict(lost, version=1, recordedAt=first), \
                self.assertRaises(ValueError):
            _dispatch(proof, frozen)
        with patch.dict(claim, recordedAt=second), patch.dict(lost, recordedAt=first), self.assertRaises(ValueError):
            _dispatch(proof, frozen)

    def test_distinct_cross_step_instants_and_exact_readbacks_are_required(self):
        proof = self.shipped["proof"]
        events = proof["dispatch"]["events"]
        frozen = datetime.fromisoformat(FROZEN)
        for index, change in (
                (2, dict(observedTracking="")), (3, dict(recordedAt="2026-01-02T11:10:02Z")),
                (3, dict(recordedAt="2026-01-02T11:10:03Z")), (3, dict(observedTracking="other")),
                (5, dict(observedTracking="other")), (5, dict(observedStatus="PAID")), (5, dict(httpStatus=None)),
                (5, dict(observedDriveThru=True)), (5, dict(evidenceOrderRevision=3)),
                (8, dict(recordedAt="2026-01-02T12:10:05+01:00")), (8, dict(observedDriveThru=True)),
                (8, dict(observedStatus="PAID")), (8, dict(observedTracking="other")),
                (6, dict(recordedAt="2026-01-02T11:10:08Z")), (7, dict(observedDriveThru=False))):
            with self.subTest(index=index, change=change), patch.dict(events[index], change), self.assertRaises(ValueError):
                _dispatch(proof, frozen)
        # The API returns newest first. Instants with an equivalent offset
        # and the original per-step versions still describe the same facts.
        events[8]["recordedAt"] = "2026-01-02T12:10:07+01:00"
        events.sort(key=lambda e: datetime.fromisoformat(e["recordedAt"]), reverse=True)
        self.assertEqual(_dispatch(proof, frozen)[2], ["tracking", "status", "drive-thru"])
