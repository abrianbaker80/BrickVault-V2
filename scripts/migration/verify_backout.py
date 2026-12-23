"""Exercise both return paths against the stopped, installed fictional lab only."""

from datetime import datetime, timezone
from decimal import Decimal
from time import monotonic

import backout_target
from backout_market import LATER_ORDER, observe, sale
from backout_projection import exercise_target, seed_rows
from backout_readback import ledger
from backout_shipment import decimal_text, verify_shipment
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
    state = client.call(CUSTODY, parse_float=Decimal)
    require((state["orderId"], state["orderRevision"], state["providerStatus"]) ==
            (str(READBACK_ORDER), 3, "SHIPPED"))
    handoff, _, _ = state["events"]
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
    layer = check_receipt_layer(client, source["deliveryId"], handed_off=True)
    require(layer["complete"] and layer["receivedQuantity"] == source["quantity"])
    require(layer["currency"] == cost["currency"] and layer["deliveryId"] == cost["deliveryId"])
    require(layer["purchaseId"] == cost["purchaseId"])
    require(cost["itemCostMinor"] + layer["remainingItemCostMinor"] == layer["itemCostMinor"] == Decimal("0.4"))
    position, = layer["positions"]
    require(position["layer"]["placementId"] == source["positionId"])
    require(position["location"]["id"] == source["locationId"] and position["location"]["code"] == source["locationCode"])
    basis = {key: layer[key] for key in ("receiptCommandId", "receiptCorrelationId", "purchaseRevision", "purchaseId", "deliveryId",
                                         "itemCostMinor", "currency",
                                         "remainingItemCostMinor", "receivedQuantity", "currentOnHandQuantity")}
    # The archive uses exact decimal strings. No other numeric field is
    # implicitly converted or allowed through the strict snapshot decoder.
    for record, field in ((cost, "itemCostMinor"), (basis, "itemCostMinor"), (basis, "remainingItemCostMinor")):
        record[field] = decimal_text(record[field])
    documents = client.call(ROOT + "shipping", parse_float=Decimal)["documents"]
    require(sorted(doc["format"] for doc in documents if not doc["postageId"]) == ["A4", "Letter"])
    label, = [doc for doc in documents if doc["postageId"]]
    require(label["parcelId"] == parcel["id"] and label["trackingNumber"] == tracking)
    require(label["currency"] == "USD" and label["actualCost"] == Decimal("4.875"))
    label["actualCost"] = decimal_text(label["actualCost"])
    dispatch = client.call(ROOT + "dispatch")
    require(sorted(step["kind"] for step in dispatch["steps"]) == ["drive-thru", "status", "tracking"])
    require(all(step["state"] == "confirmed" and step["handoffId"] == handoff["id"]
                and step["parcelId"] == parcel["id"] and step["trackingNumber"] == tracking
                for step in dispatch["steps"]))
    proof = dict(custody=state, receipts=receipts, source=source, basis=basis, set_contents=binding["setContents"],
                 postage=label, slips=[doc for doc in documents if not doc["postageId"]], dispatch=dispatch)
    verify_shipment(proof)
    return proof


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


def _sample(frozen, market, requests):
    checkpoint = market["checkpoint"]
    return dict(ledger_sha256=ledger(frozen), market_sha256=digest(market), writes_sha256=digest(requests),
                writes=len(requests), received_writes=checkpoint["receivedWrites"],
                pending_writes=checkpoint["pendingWrites"], publisher_disabled=frozen["gates"]["publisher"] == 0)


def rehearse_return(instance, baseline, inventory, port, initial_lots, ordered_at, archive, *, order_port=None,
                    proof=None, attested=None, readback=None):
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
    before = _sample(frozen, observed, saved_writes)
    with disposable(PG_BIN) as sql:
        restoring = monotonic()
        restore_seed(sql, archive, seed_rows())
        elapsed = monotonic() - restoring
        evidence = dict(decision=decision, archive_sha256=archive.sha256,
                        baseline=digest(baseline), frozen=digest(frozen),
                        baseline_us=baseline["captured_us"], frozen_us=frozen["captured_us"])
        seal = exercise_target(sql, observed, proof, evidence)
        rows, saved = backout_target.read(sql)
        require(encode(saved["boundary"]) == encode(evidence))
        repeated = read()
        require(encode(repeated) == encode(observed))
    final = _frozen(instance)
    check_unchanged(frozen, final, preserved=proof is not None)
    final_writes = writes(inventory)
    require(final_writes == saved_writes and not running(instance))
    after = _sample(final, repeated, final_writes)
    require(before == after)
    outcome = dict(on_hand=sum(row["quantity"] for row in rows["inventory_items"]),
                   reserved=sum(row["quantity_reserved"] for row in rows["order_items"]),
                   shipped=sum(row["quantity_packed"] for row in rows["order_items"]),
                   sellable=sum(row["quantity"] for row in repeated["inventory"]))
    duration = monotonic() - started
    summary = dict(branch=decision["branch"], reasons=decision["reasons"], publish_allowed=decision["publish_allowed"],
                   elapsed_us=round(duration * 1_000_000), restore_us=round(elapsed * 1_000_000),
                   archive_sha256=archive.sha256, baseline_sha256=ledger(baseline), projection_sha256=digest(rows),
                   before=before, after=after, outcome=outcome)
    if readback is not None:
        readback.record(summary, rows, saved, seal, baseline=baseline, frozen=frozen, final=final, proof=proof)
    print(f"Fictional {decision['branch']} branch and replay in {duration:.2f}s. "
          f"Includes {elapsed:.2f}s restoring and verifying the pre-outage projection. "
          f"{12 if proof else 14} on hand, one reserved, {11 if proof else 13} sellable. "
          "Frozen ledger unchanged. No publisher released.", flush=True)
    return summary
