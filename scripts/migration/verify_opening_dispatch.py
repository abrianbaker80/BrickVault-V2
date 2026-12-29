"""Rehearse split opening dispatch through the installed API and one disposable loopback store."""

from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from verify_opening_handoff import (Browser, ORDER, balances, command, detail, fresh, handoff,
                                     inspection, isolated_instance, local_port, parcel, prepare_parcel,
                                     probe_listener, require, sale, setup, signed_in, start, stop, submit)
from verify_opening_picks import after_admission_busy
from order_simulator import ORDERS
from publication_simulator import PublicationStore
from publication_worker import publication_status
from recovery import row_signatures
from verify_fulfillment_shipping import assert_drive_thru_wire
from verify_order_revisions import collect
from verify_publication import operator, simulator, writes


DISPATCH = ORDER + "/dispatch"
ENDPOINT = ORDERS + "/501"
CUSTODY = ("opening_positions", "opening_claims", "opening_pick_events", "opening_handoffs",
           "opening_handoff_lines", "opening_current_stock", "physical_stock_positions",
           "fulfillment_postage", "fulfillment_shipping_documents", "fulfillment_handoff_shipping")


def read_steps(client, parcels):
    page = client.call(DISPATCH)
    labels = [row for row in page["steps"] if row["kind"] == "tracking"]
    status, = [row for row in page["steps"] if row["kind"] == "status"]
    notice, = [row for row in page["steps"] if row["kind"] == "drive-thru"]
    require(len(page["steps"]) == len(labels) + 2 == len(parcels) + 2)
    require({row["parcelId"]: (row["handoffId"], row["trackingNumber"]) for row in labels} == parcels)
    return page, labels, status, notice


def publish_until(lab, port, client, parcels, ready):
    # Let only the installed publisher drive transitions. Stop it between checkpoints.
    operator(lab, "configure-publication", "--simulator-port", str(port))
    try:
        deadline = monotonic() + 60
        while True:
            page, labels, status, notice = read_steps(client, parcels)
            if ready(labels, status, notice):
                return page, labels, status, notice
            if monotonic() >= deadline or any(row["state"] in ("review", "rejected") for row in page["steps"]):
                raise AssertionError([(r["kind"], r["state"], r["reason"]) for r in page["steps"]])
            sleep(0.2)
    finally:
        operator(lab, "disable-publication")


def confirmed(labels, status, notice):
    return all(row["state"] == "confirmed" for row in (*labels, status, notice))


def check_stock(lab, owner, path, bin_id, shipped):
    # All three pieces were picked in one pass. Handoff changes on-hand and
    # reservations exactly once, never a second deduction from the physical bin.
    require(detail(owner, bin_id)["bin"]["physicalQuantity"] == 1)
    source, = owner.call(path)["sources"]
    require((source["reserved"], source["shipped"], source["packed"], source["inTote"], source["pickable"]) ==
            (3-shipped, shipped, 3-shipped, 0, 0))
    require(owner.call(ORDER)["openingReservations"] == [
        dict(inventoryId="999", reserved=3-shipped, inBin=0, inTote=0, packed=3-shipped, shipped=shipped)])
    require(lab.sql("""
        SELECT on_hand,customer_units,build_units,unclaimed_units,shipped,
               on_hand_cost=(4-shipped)*0.001,shipped_cost=shipped*0.001
        FROM brickvault.opening_current_stock WHERE shipped>0
        """, lab.database, "bv_migrator") == f"{4-shipped}|{3-shipped}|1|0|{shipped}|t|t")
    require(lab.sql("""
        SELECT count(*),bool_and(opening_handoff_id=handoff_id AND receipt_handoff_id IS NULL AND receipt_parcel_id IS NULL)
        FROM brickvault.fulfillment_handoff_shipping
        """, lab.database, "bv_migrator") == f"{1 if shipped == 2 else 2}|t")
    require(lab.sql("""
        SELECT sum(quantity),sum(cost_minor)=sum(quantity)*0.1,count(DISTINCT handoff_id),
               (SELECT count(*) FROM brickvault.fulfillment_events),
               (SELECT count(*) FROM brickvault.fulfillment_movements),
               (SELECT count(*) FROM brickvault.fulfillment_parcels),
               (SELECT count(*) FROM brickvault.financial_settlement_entries)
        FROM brickvault.opening_handoff_lines
        """, lab.database, "bv_migrator") == f"{shipped}|t|{1 if shipped == 2 else 2}|0|0|0|0")


def import_shipped(lab, owner, store, port, *, sent):
    # Advance only the provider revision on the store that accepted the shipment.
    with store.lock:
        remote = deepcopy(store.shipping_orders[501])
        meta, items = deepcopy(store.shipping_documents[501])
        require(remote["status"] == "SHIPPED" and remote["sent_drive_thru"] is sent)
        meta["simulator_revision"] = items["meta"]["simulator_revision"] = 2
    store.set_shipping_documents({"meta": meta, "data": remote}, items)
    result = after_admission_busy(lambda key: collect(lab, port, key, order_id=501),
                                  lambda row: (row["status"], row["reason"]) == ("deferred", "admission-busy"))
    require((result["status"], result["revision"]) == ("accepted", 2))
    order = owner.call(ORDER)["order"]
    require((order["providerStatus"], order["nextAction"]) == ("SHIPPED", "opening-dispatch"))
    require(owner.call(ORDER + "/custody")["opening"]["shipmentAction"] == "opening-dispatch")


def recollect(lab, owner, store, port, parcels, prior_status, prior_notice):
    import_shipped(lab, owner, store, port, sent=True)
    _, labels, status, notice = read_steps(owner, parcels)
    require((status["id"], status["state"], status["reason"]) ==
            (prior_status["id"], "pending", "shipment_manifest_changed"))
    require(notice["id"] == prior_notice["id"] and all(r["state"] == "confirmed" for r in (*labels, notice)))
    result, _, checked, sent = publish_until(lab, port, owner, parcels, confirmed)
    require(checked["id"] == status["id"] and sent["id"] == notice["id"])
    require(any(e["stepId"] == checked["id"] and e["state"] == "confirmed" and e["evidenceOrderRevision"] == 2
                for e in result["events"]))
    require(owner.call(ORDER)["order"]["nextAction"] == "opening-closed")


def verify(lab, *, shared):
    owner, path, bin_id, _, pick = setup(lab)
    store = PublicationStore()
    store.set_shipping_documents(*sale(lab))
    require(publication_status(lab)["status"] == "disabled")
    first = "TRAIN-501-A"
    second = first if shared else "TRAIN-501-B"
    combined = first if shared else first + ", " + second
    picked = submit(owner, dict(pick, quantity=3))
    a = parcel(owner, command(pick, picked, quantity=2))["entityId"]
    b = parcel(owner, fresh(command(pick, picked, label="BOX-B"), expectedVersion=2))["entityId"]
    prepare_parcel(owner, 501, a, tracking_number=first)
    prepare_parcel(owner, 501, b, tracking_number=second)
    require(not owner.call(DISPATCH)["steps"])
    page = balances(owner, path, 3, 0, 3, 0, "opening-handoff")
    first_request = inspection(page, a)
    receipt = handoff(owner, first_request)
    parcels = {a: (receipt["entityId"], first)}
    require(handoff(owner, first_request) == receipt and not writes(store))

    with simulator(store) as port:
        _, labels, status, notice = publish_until(lab, port, owner, parcels,
                                                  lambda rows, *_: rows[0]["state"] == "confirmed")
        require(labels[0]["observedTracking"] == first and status["state"] == notice["state"] == "pending")
        expected = [("PUT", ENDPOINT, {"shipping": {"tracking_no": first}})]
        require(writes(store) == expected)
        with store.lock:
            remote = store.shipping_orders[501]
            require(remote["status"] == "PAID" and remote["sent_drive_thru"] is False)
        check_stock(lab, owner, path, bin_id, 2)
        second_request = inspection(balances(owner, path, 4, 2, 1, 0, "opening-handoff"), b)
        final = handoff(owner, second_request)
        parcels[b] = (final["entityId"], second)
        require(handoff(owner, second_request) == final)
        require(owner.call(ORDER)["order"]["nextAction"] == "opening-dispatch")
        _, _, pending_status, pending_notice = read_steps(owner, parcels)
        require((pending_status["id"], pending_notice["id"]) == (status["id"], notice["id"]))
        check_stock(lab, owner, path, bin_id, 3)
        saved = row_signatures(lab, lab.database, CUSTODY)
        if not shared:
            expected.append(("PUT", ENDPOINT, {"shipping": {"tracking_no": combined}}))
        expected.append(("PUT", ENDPOINT + "/status", {"field": "status", "value": "SHIPPED"}))

        store.inject_shipping(501, "status", "drop-status-and-hold-confirmation")
        pending, labels, unknown, waiting = publish_until(
            lab, port, owner, parcels, lambda _, step, __: step["reason"] == "write_outcome_unknown")
        require(all(r["state"] == "confirmed" for r in labels))
        require(unknown["state"] == "verify" and waiting["state"] == "pending")
        require(writes(store) == expected and store.pending_writes == 0)
        with store.lock:
            remote = store.shipping_orders[501]
            require(remote["status"] == "SHIPPED" and remote["sent_drive_thru"] is False)
            lost, = [r for r in store.shipping_wire if r["action"] == "status"]
            require(lost["httpStatus"] is None and lost["ifMatch"])
        stop(lab)
        start(lab)
        owner = signed_in(Browser, lab)
        require(publication_status(lab)["status"] == "disabled" and owner.call(DISPATCH) == pending)
        require(handoff(owner, first_request) == receipt and handoff(owner, second_request) == final)
        require(writes(store) == expected)
        store.release_shipping_confirmation(501)

        if shared:
            # The collector can see SHIPPED before the publisher reads the lost
            # reply back and before the notice step has claimed any store.
            import_shipped(lab, owner, store, port, sent=False)
            require(lab.sql("""
                SELECT count(*) FROM brickvault.fulfillment_shipped_revisions w
                JOIN brickvault.fulfillment_dispatch_events e ON e.event_id=w.status_event_id
                WHERE w.confirmed_event_id IS NULL AND e.reason='write_outcome_unknown'
                  AND EXISTS (SELECT FROM brickvault.fulfillment_dispatch_steps
                              WHERE kind='drive-thru' AND state='pending' AND store_id IS NULL)
            """, lab.database, "bv_migrator") == "1")
            require(writes(store) == expected)

        done, labels, status, notice = publish_until(lab, port, owner, parcels, confirmed)
        require(status["observedStatus"] == "SHIPPED" and status["expectedTracking"] == combined)
        require(notice["observedDriveThru"] is True and notice["notice"] == "provider_marked_sent")
        require(owner.call(ORDER)["order"]["nextAction"] == ("opening-closed" if shared else "opening-sent"))
        expected.append(("POST", ENDPOINT + "/drive_thru", None))
        require(writes(store) == expected)
        if shared:
            require(all(row["expectedTracking"] == row["observedTracking"] == first for row in labels))
        else:
            require(status["reason"] == "observed_converged")
            lost, = [e for e in done["events"] if e["stepId"] == status["id"] and e["reason"] == "write_outcome_unknown"]
            require(lost["httpStatus"] is None)
            recollect(lab, owner, store, port, parcels, status, notice)

        assert_drive_thru_wire(store, 501, combined)
        require(writes(store) == expected and store.received_writes == len(expected) and store.pending_writes == 0)
        require(row_signatures(lab, lab.database, CUSTODY) == saved)
        check_stock(lab, owner, path, bin_id, 3)


def conflict(lab, *, partial=False):
    owner, path, bin_id, _, pick = setup(lab)
    store = PublicationStore()
    store.set_shipping_documents(*sale(lab))
    picked = submit(owner, dict(pick, quantity=3))
    box = parcel(owner, command(pick, picked, quantity=2 if partial else 3))["entityId"]
    if partial:
        parcel(owner, fresh(command(pick, picked, label="WAITING"), expectedVersion=2))
    prepare_parcel(owner, 501, box, tracking_number="TRAIN-501")
    request = inspection(owner.call(ORDER + "/shipping"), box)
    receipt = handoff(owner, request)
    saved = row_signatures(lab, lab.database, CUSTODY)
    store.override_shipping_readback(501, tracking_no="OUTSIDE-501")
    with simulator(store) as port:
        parcels = {box: (receipt["entityId"], request["trackingNumber"])}
        _, labels, status, notice = publish_until(lab, port, owner, parcels,
                                                  lambda rows, *_: rows[0]["state"] == "review")
        require(labels[0]["reason"] == "tracking_changed" and labels[0]["observedTracking"] == "OUTSIDE-501")
        require(not labels[0]["canRetry"] and status["state"] == notice["state"] == "pending")
        require(not writes(store) and store.received_writes == 0)
    if partial:
        page = owner.call(path)
        detail_page = owner.call(ORDER)
        require(page["shipmentAction"] == detail_page["order"]["nextAction"] == "opening-dispatch-review")
        require(detail_page["order"]["review"] and detail_page["lines"][0]["reserved"] == 1)
        check_stock(lab, owner, path, bin_id, 2)
        require(not owner.call(ORDER + "/shipping")["shippingEligible"])
        require(row_signatures(lab, lab.database, CUSTODY) == saved)
        return
    require(owner.call(ORDER)["order"]["nextAction"] == "opening-reconcile")
    # A separate SHIPPED observation is not proof that our status write succeeded.
    sale(lab, 2, status="SHIPPED")
    require(owner.call(path)["shipmentAction"] == "opening-reconcile")
    require(lab.sql("SELECT count(*) FROM brickvault.fulfillment_shipped_revisions", lab.database, "bv_migrator") == "0")
    require(handoff(owner, request) == receipt and detail(owner, bin_id)["bin"]["physicalQuantity"] == 1)
    require(row_signatures(lab, lab.database, CUSTODY) == saved)


if __name__ == "__main__":
    for partial in (False, True):
        with TemporaryDirectory(prefix="bv-m8-tracking-conflict-") as root:
            with isolated_instance(Path(root), "opening-conflict", local_port(probe_listener)) as lab:
                conflict(lab, partial=partial)
    for shared in (False, True):
        with TemporaryDirectory(prefix="bv-m8-opening-dispatch-") as root:
            with isolated_instance(Path(root), "opening-dispatch", local_port(probe_listener)) as lab:
                verify(lab, shared=shared)
    print("Opening dispatch verified with split and shared tracking, lost status recovery and a single Drive Thru per order.")
