"""Exercise both return paths against the stopped, installed fictional lab only."""

from datetime import datetime, timezone
from time import monotonic

from backout_market import LATER_ORDER, observe, sale
from backout_projection import exercise_target, seed_rows
from effect_boundary import assess, capture, check_shipment
from fixture_archive import restore_seed
from instance import PG_BIN
from order_simulator import READBACK_ORDER, SimulatedOrders
from runtime import running
from snapshot import digest, encode
from values import require
from verify_handoff import CUSTODY, ROOT, check_receipt_layer
from verify_postgres import disposable, expect_rejection
from verify_publication import writes
from verify_set_lot_readback import SOLD


def shipment_proof(client, binding, tracking):
    """Retain confirmed custody, command receipts and the entire dispatch history."""
    state = client.call(CUSTODY)
    require((state["orderId"], state["orderRevision"], state["providerStatus"]) ==
            (str(READBACK_ORDER), 3, "SHIPPED"))
    require(state["current"] and not state["sources"] and not state["amendments"] and not state["restockReviews"])
    handoff, pack, pick = state["events"]
    require([event["action"] for event in state["events"]] == ["handoff", "pack", "pick"])
    receipts = []
    for event in state["events"]:
        receipt = client.call("fulfillment/commands/" + event["commandId"])
        require(receipt["kind"] == "fulfillment-custody" and receipt["commandId"] == event["commandId"])
        require(receipt["entityId"] == event["id"] and receipt["revision"] == event["version"])
        require(event["orderRevision"] == 2)
        receipts.append(receipt)
    parcel, = state["parcels"]
    source, = binding["offer"]["backing"]
    cost, = state["costs"]
    require(pick["inventoryId"] == pack["inventoryId"] == SOLD)
    require(cost["eventId"] == handoff["id"] == parcel["handoffEventId"] and cost["pickId"] == pick["id"])
    require(cost["parcelId"] == parcel["id"] == pack["parcelId"] == handoff["parcelId"])
    require(cost["positionId"] == pick["positionId"] == pack["positionId"])
    require(all(cost[key] == source[key] for key in ("positionId", "deliveryId", "purchaseId")))
    require(source["locationCode"] == "READBACK-" + SOLD and source["quantity"] == 4)
    require(cost["quantity"] == parcel["packedQuantity"] == 2)
    require(cost["currency"] == "USD" and cost["itemCostMinor"] == 625)
    layer = check_receipt_layer(client, source["deliveryId"], handed_off=True)
    require(layer["complete"] and layer["receivedQuantity"] == source["quantity"])
    require(layer["currency"] == cost["currency"] and layer["deliveryId"] == cost["deliveryId"])
    require(layer["purchaseId"] == cost["purchaseId"])
    require(cost["itemCostMinor"] + layer["remainingItemCostMinor"] == layer["itemCostMinor"] == 1250)
    position, = layer["positions"]
    require(position["layer"]["placementId"] == source["positionId"])
    require(position["location"]["id"] == source["locationId"] and position["location"]["code"] == source["locationCode"])
    basis = {key: layer[key] for key in ("receiptCommandId", "receiptCorrelationId", "purchaseRevision",
                                         "itemCostMinor", "currency",
                                         "remainingItemCostMinor", "receivedQuantity", "currentOnHandQuantity")}
    documents = client.call(ROOT + "shipping")["documents"]
    require(sorted(doc["format"] for doc in documents if not doc["postageId"]) == ["A4", "Letter"])
    label, = [doc for doc in documents if doc["postageId"]]
    require(label["parcelId"] == parcel["id"] and label["trackingNumber"] == tracking)
    require(label["currency"] == "USD" and label["actualCost"] == 4.875)
    label["actualCost"] = str(label["actualCost"])
    dispatch = client.call(ROOT + "dispatch")
    require(sorted(step["kind"] for step in dispatch["steps"]) == ["drive-thru", "status", "tracking"])
    require(all(step["state"] == "confirmed" and step["handoffId"] == handoff["id"]
                and step["parcelId"] == parcel["id"] and step["trackingNumber"] == tracking
                for step in dispatch["steps"]))
    return dict(custody=state, receipts=receipts, source=source, basis=basis,
                postage=label, slips=[doc for doc in documents if not doc["postageId"]], dispatch=dispatch)


def _later_sale(inventory):
    when = datetime.now(timezone.utc)
    inventory.set_shipping_documents(*sale(when, LATER_ORDER))
    with inventory.lock:
        inventory.orders[False] = [SimulatedOrders.summary(inventory.shipping_orders[LATER_ORDER])]
        inventory.lots[int(SOLD)]["quantity"] -= 1
    return when


def _frozen(instance):
    require(not running(instance))
    instance.pg_start()
    try:
        return capture(instance)
    finally:
        instance.pg_stop()


def check_unchanged(before, after, *, preserved):
    decision = assess(before, after)
    expected = ["baseline_not_clear", "current_not_clear"] if preserved else []
    require(decision["reasons"] == expected and decision["before"] == decision["after"])


def rehearse_return(instance, baseline, inventory, port, initial_lots, ordered_at, archive, *, order_port=None,
                    proof=None, attested=None):
    started = monotonic()
    saved_writes = writes(inventory)
    frozen = _frozen(instance)
    decision = assess(baseline, frozen) if proof is None else check_shipment(baseline, frozen, proof)
    require(not decision["publish_allowed"])
    store_id = inventory.store_id
    if proof is None:
        require(decision["branch"] == "catch_up" and not saved_writes and order_port is not None)
        later_at = tracking = None
    else:
        check_unchanged(attested, frozen, preserved=True)
        require(len(saved_writes) == 3)
        tracking = proof["postage"]["trackingNumber"]
        later_at = _later_sale(inventory)
        order_port = port

    def read():
        return observe(order_port, port, store_id, initial_lots, ordered_at, later_at=later_at, tracking=tracking)

    if proof:
        # PublicationStore intentionally separates discovery from order details.
        # A filed listing still showing PAID cannot confirm a shipped parcel.
        expect_rejection(read)
        with inventory.lock:
            inventory.orders[True] = [SimulatedOrders.summary(inventory.shipping_orders[READBACK_ORDER])]
    observed = read()
    with disposable(PG_BIN) as sql:
        restoring = monotonic()
        restore_seed(sql, archive, seed_rows())
        elapsed = monotonic() - restoring
        evidence = dict(decision=decision, archive_sha256=archive.sha256,
                        baseline=digest(baseline), frozen=digest(frozen),
                        baseline_us=baseline["captured_us"], frozen_us=frozen["captured_us"])
        exercise_target(sql, observed, proof, evidence)
        require(encode(read()) == encode(observed))
    check_unchanged(frozen, _frozen(instance), preserved=proof is not None)
    require(writes(inventory) == saved_writes and not running(instance))
    print(f"Fictional {decision['branch']} branch and replay in {monotonic() - started:.2f}s. "
          f"Includes {elapsed:.2f}s restoring and verifying the pre-outage projection. "
          f"{12 if proof else 14} on hand, one reserved, {11 if proof else 13} sellable. "
          "Frozen ledger unchanged. No publisher released.", flush=True)
