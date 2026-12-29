"""Keep only the two sealed fictional business images for in-process comparison."""

from datetime import timezone

from backout_projection import _instant, capture_time, seed_rows, verify_rows
from effect_boundary import assess, check_shipment
from order_simulator import ORDERS, READBACK_ORDER
from recovery_rehearsal import _returns
from snapshot import digest, encode
from values import integer, require, uuid_string


def ledger(capture):
    # The summary compares the ledger without its observation time. The stored
    # receipt binds the complete timestamped captures separately.
    return digest({key: value for key, value in capture.items() if key != "captured_us"})


def _dispatch(proof, frozen_at):
    handoff, _, pick = proof["custody"]["events"]
    label = proof["postage"]
    tracking = label["trackingNumber"]
    require(tracking == "TRAIN-" + uuid_string(label["parcelId"]))
    require(sorted(slip["format"] for slip in proof["slips"]) == ["A4", "Letter"])
    require(all(slip["parcelId"] == label["parcelId"] for slip in proof["slips"]))
    for version, (event, receipt) in enumerate(zip(proof["custody"]["events"], proof["receipts"], strict=True)):
        require(receipt["commandId"] == event["commandId"] and receipt["entityId"] == event["id"])
        require(receipt["kind"] == "fulfillment-custody" and event["orderRevision"] == 2)
        require(integer(event["version"]) == integer(receipt["revision"]) == 3 - version)

    steps, events = proof["dispatch"]["steps"], proof["dispatch"]["events"]
    actions = [step["kind"] for step in steps]
    require(actions == ["tracking", "status", "drive-thru"])
    ids = {step["id"] for step in steps}
    require(len(ids) == 3 and {event["stepId"] for event in events} == ids)
    # Each worker claim records the remote state before sending. An attempt's
    # reply carries no remote observation. Only the subsequent GET confirms it.
    expected = {
        "tracking": [
            ("sending", "wire_claimed", 2, None, "", "PAID", False),
            ("verify", "write_acknowledged", 2, 200, None, None, None),
            ("confirmed", "confirmed_by_readback", 2, 200, tracking, "PAID", False)],
        "status": [
            ("sending", "wire_claimed", 2, None, tracking, "PAID", False),
            ("verify", "write_outcome_unknown", 2, None, None, None, None),
            ("confirmed", "observed_converged", 2, 200, tracking, "SHIPPED", False),
            ("pending", "shipment_manifest_changed", None, None, None, None, None),
            ("confirmed", "observed_converged", 3, 200, tracking, "SHIPPED", True)],
        "drive-thru": [
            ("sending", "wire_claimed", 2, None, tracking, "SHIPPED", False),
            ("verify", "write_acknowledged", 2, 200, None, None, None),
            ("confirmed", "confirmed_by_readback", 2, 200, tracking, "SHIPPED", True)],
    }
    fields = ("state", "reason", "evidenceOrderRevision", "httpStatus",
              "observedTracking", "observedStatus", "observedDriveThru")
    times = {}
    for step in steps:
        kind = step["kind"]
        require(step["handoffId"] == handoff["id"] and step["parcelId"] == label["parcelId"])
        require(step["trackingNumber"] == step["expectedTracking"] == tracking)
        history = sorted((e for e in events if e["stepId"] == step["id"]), key=lambda e: integer(e["version"]))
        require(integer(step["version"]) == len(history) == len(expected[kind]))
        require([e["version"] for e in history] == list(range(1, len(history) + 1)))
        require(encode([[e[field] for field in fields] for e in history]) == encode(expected[kind]))
        require(all(step[field] == history[-1][field] for field in ("state", "reason", "observedTracking", "observedStatus")))
        require(step["observedDriveThru"] is history[-1]["observedDriveThru"])
        times[kind] = [_instant(e["recordedAt"]) for e in history]
        require(times[kind] == sorted(times[kind]))
    # Versions order events within a step. Across steps require distinct,
    # ordered instants, including the later manifest change and read-only check.
    status = times["status"]
    notice = times["drive-thru"]
    require(_instant(handoff["recordedAt"]) <= times["tracking"][0])
    require(times["tracking"][-1] < status[0] and status[2] < notice[0])
    require(notice[-1] < status[3] < status[4] <= frozen_at)
    return tracking, _instant(pick["recordedAt"]).astimezone(timezone.utc).isoformat(), actions


def _case(summary, rows, saved, seal, baseline, frozen, final, proof):
    # Bind the last independent SQL read to the already verified replay. Never
    # call project() here or use a fresh wall clock as the recovery cutoff.
    require(digest([rows, saved]) == seal and digest(rows) == summary["projection_sha256"])
    require(encode(saved["shipment"]) == encode(proof))
    name = "catch_up" if proof is None else "preserve"
    decision = assess(baseline, frozen) if proof is None else check_shipment(baseline, frozen, proof)
    require(decision["branch"] == summary["branch"] == name and summary["reasons"] == decision["reasons"])
    expected = dict(decision=decision, archive_sha256=summary["archive_sha256"],
                    baseline=digest(baseline), frozen=digest(frozen),
                    baseline_us=baseline["captured_us"], frozen_us=frozen["captured_us"])
    require(encode(saved["boundary"]) == encode(expected))
    require(ledger(baseline) == summary["baseline_sha256"])
    sample = summary["before"]
    require(ledger(frozen) == ledger(final) == sample["ledger_sha256"])
    market = saved["market"]
    require(digest(market) == sample["market_sha256"])
    checkpoint = market["checkpoint"]
    require(checkpoint["receivedWrites"] == sample["received_writes"] and checkpoint["pendingWrites"] == 0)
    cutoff = saved["recovered_at"]
    require(_instant(cutoff) <= _instant(capture_time(final["captured_us"])))
    freeze = capture_time(expected["frozen_us"])
    verify_rows(seed_rows(), rows, market, saved["shipment"], capture_time(expected["baseline_us"]), cutoff,
                frozen_at=freeze)
    tracking, picked_at, actions = None, None, []
    if proof is not None:
        tracking, picked_at, actions = _dispatch(saved["shipment"], _instant(freeze))
        table = "fulfillment_dispatch_events"
        require(frozen["facts"][table][0] - baseline["facts"][table][0] == len(proof["dispatch"]["events"]))
        endpoint = f"{ORDERS}/{READBACK_ORDER}"
        require(sample["writes_sha256"] == digest([
            ("PUT", endpoint, {"shipping": {"tracking_no": tracking}}),
            ("PUT", endpoint + "/status", {"field": "status", "value": "SHIPPED"}),
            ("POST", endpoint + "/drive_thru", None)]))
    return encode(dict(branch=name, rows=rows, tracking=tracking, picked_at=picked_at, actions=actions,
                       projection_sha256=summary["projection_sha256"])).encode("utf-8")


class Readback:
    """One exercise only. No global cache and no access to raw receipts after recording."""

    def __init__(self):
        self._records = {}

    def record(self, summary, rows, saved, seal, *, baseline, frozen, final, proof):
        try:
            data = _case(summary, rows, saved, seal, baseline, frozen, final, proof)
            branch = summary["branch"]
            require(branch not in self._records)
            self._records[branch] = (digest(summary), data)
        except (KeyError, TypeError, IndexError, OverflowError) as error:
            raise ValueError("Incomplete fictional recovery evidence") from error

    def finish(self, summary):
        _returns(summary)
        require(self._records.keys() == {"catch_up", "preserve"})
        require(all(digest(summary[name]) == binding for name, (binding, _) in self._records.items()))
        return {name: data for name, (_, data) in self._records.items()}
