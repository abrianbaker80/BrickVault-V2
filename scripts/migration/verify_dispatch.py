"""Reconcile one simulator parcel across a lost status reply and publisher restart."""

from copy import deepcopy
import json
from time import monotonic, sleep

from effect_boundary import assess, capture
from order_simulator import ORDERS, READBACK_ORDER
from publication_worker import publication_status
from recovery import row_signatures
from runtime import start, stop
from verify import Browser
from verify_fulfillment_shipping import assert_drive_thru_wire
from verify_handoff import CUSTODY, ROOT, check_receipt_layer
from verify_lot_ownership import signed_in
from verify_market import full_read
from verify_order_revisions import collect
from verify_publication import operator, writes
from verify_set_lot_readback import SOLD


def wait_dispatch(client, ready):
    deadline = monotonic() + 60
    while True:
        page = client.call(ROOT + "dispatch")
        steps = {row["kind"]: row for row in page["steps"]}
        assert len(page["steps"]) == 3 and set(steps) == {"tracking", "status", "drive-thru"}
        if ready(steps):
            return page
        if monotonic() >= deadline or any(row["state"] in ("review", "rejected") for row in steps.values()):
            raise AssertionError([(r["kind"], r["state"], r["reason"]) for r in steps.values()])
        sleep(0.2)


def reconcile_dispatch(instance, client, store, port, bindings, tracking, reserved_backing, baseline):
    """Only the disposable store is reachable. No external publisher credentials are used."""
    endpoint = f"{ORDERS}/{READBACK_ORDER}"
    expected = [
        ("PUT", endpoint, {"shipping": {"tracking_no": tracking}}),
        ("PUT", endpoint + "/status", {"field": "status", "value": "SHIPPED"}),
        ("POST", endpoint + "/drive_thru", None),
    ]
    custody = client.call(CUSTODY)
    saved = row_signatures(instance, instance.database, (
        "fulfillment_events", "fulfillment_movements", "fulfillment_handoff_shipping",
        "fulfillment_postage", "current_placement_stock", "current_offer_backing", "current_buyer_reservations",
    ))
    assert saved["current_offer_backing"] == reserved_backing
    assert not writes(store) and publication_status(instance)["status"] == "disabled"
    store.inject_shipping(READBACK_ORDER, "tracking", "delay")
    store.inject_shipping(READBACK_ORDER, "status", "drop-status-and-hold-confirmation")
    try:
        operator(instance, "configure-publication", "--simulator-port", str(port))
        assert store.entered.wait(20), "Tracking never reached the simulator."
        # A second process must lose the publisher lease while the first request is in flight.
        competitor = json.loads(operator(instance, "publish-simulator", "--simulator-port", str(port)))
        assert competitor["status"] == "busy" and writes(store) == expected[:1]
        assert store.pending_writes == 1
    finally:
        store.release.set()

    pending = wait_dispatch(client, lambda rows: rows["status"]["reason"] == "write_outcome_unknown")
    assert {r["kind"]: r["state"] for r in pending["steps"]} == {
        "tracking": "confirmed", "status": "verify", "drive-thru": "pending"}
    assert writes(store) == expected[:2] and store.pending_writes == 0
    with store.lock:
        remote = store.shipping_orders[READBACK_ORDER]
        assert remote["status"] == "SHIPPED" and remote["sent_drive_thru"] is False
        assert remote["shipping"]["tracking_no"] == tracking
        lost, = [r for r in store.shipping_wire if r["action"] == "status"]
        assert lost["httpStatus"] is None and lost["ifMatch"]

    # Freeze before any confirming read. Preserve the receipt journal across a full stop.
    frozen = monotonic()
    operator(instance, "disable-publication")
    stop(instance)
    start(instance)
    client = signed_in(Browser, instance)
    assert publication_status(instance)["status"] == "disabled"
    assert client.call(ROOT + "dispatch") == pending and client.call(CUSTODY) == custody
    assert writes(store) == expected[:2]
    decision = assess(baseline, capture(instance))
    assert decision["branch"] == "preserve" and decision["after"]["pending_dispatches"] == 2
    assert decision["after"]["write_calls"] == 2 and not decision["publish_allowed"], decision["after"]
    store.release_shipping_confirmation(READBACK_ORDER)
    operator(instance, "configure-publication", "--simulator-port", str(port))
    final = wait_dispatch(client, lambda rows: all(r["state"] == "confirmed" for r in rows.values()))
    operator(instance, "disable-publication")
    status, = [row for row in final["steps"] if row["kind"] == "status"]
    assert status["reason"] == "observed_converged" and status["observedStatus"] == "SHIPPED"
    unknown, = [e for e in final["events"] if e["stepId"] == status["id"] and e["reason"] == "write_outcome_unknown"]
    assert unknown["httpStatus"] is None
    assert_drive_thru_wire(store, READBACK_ORDER, tracking)

    # Advance only the simulator revision marker. Use its actual order after the three writes.
    with store.lock:
        remote = deepcopy(store.shipping_orders[READBACK_ORDER])
        meta, items = deepcopy(store.shipping_documents[READBACK_ORDER])
        assert remote["status"] == "SHIPPED" and remote["sent_drive_thru"] is True
        assert remote["shipping"]["tracking_no"] == tracking
        meta["simulator_revision"] = items["meta"]["simulator_revision"] = 3
    store.set_shipping_documents({"meta": meta, "data": remote}, items)
    receipt = collect(instance, port, order_id=READBACK_ORDER)
    assert (receipt["status"], receipt["revision"]) == ("accepted", 3), receipt
    # A newer canonical order reopens the status check, even when it corroborates the
    # shipment. Keep the prior notice settled and requalify that status against revision 3.
    order = client.call(f"fulfillment/orders/{READBACK_ORDER}")["order"]
    assert (order["providerStatus"], order["nextAction"]) == ("SHIPPED", "dispatch"), order["nextAction"]
    reopened = client.call(ROOT + "dispatch")
    waiting, = [r for r in reopened["steps"] if r["kind"] == "status"]
    assert (waiting["id"], waiting["state"], waiting["reason"]) == (
        status["id"], "pending", "shipment_manifest_changed")
    assert all(r["state"] == "confirmed" for r in reopened["steps"] if r["kind"] != "status")
    operator(instance, "configure-publication", "--simulator-port", str(port))
    checked = wait_dispatch(client, lambda rows: all(r["state"] == "confirmed" for r in rows.values()))
    operator(instance, "disable-publication")
    assert any(e["stepId"] == status["id"] and e["state"] == "confirmed"
               and e["evidenceOrderRevision"] == 3 for e in checked["events"])
    order = client.call(f"fulfillment/orders/{READBACK_ORDER}")["order"]
    assert (order["providerStatus"], order["nextAction"]) == ("SHIPPED", "closed"), order["nextAction"]
    original, = bindings[SOLD]["offer"]["backing"]
    check_receipt_layer(client, original["deliveryId"], handed_off=True)
    full_read(instance, store, port, client, bindings, sold=2)
    assert row_signatures(instance, instance.database, saved) == saved
    assert writes(store) == expected and store.received_writes == 3 and store.pending_writes == 0
    print(f"Simulator publisher restart through reconciliation took {monotonic() - frozen:.2f}s. "
          "One tracking update, one shipped update despite a lost reply, one drive-through.", flush=True)
    return client
