"""Reconcile a local handoff after the workstation loses its command receipt."""

from decimal import Decimal
from time import monotonic
from uuid import uuid4

from order_simulator import READBACK_ORDER
from recovery import row_signatures
from runtime import start, stop
from verify import Browser
from verify_fulfillment_shipping import handoff_confirmation, prepare_parcel
from verify_lot_ownership import signed_in
from verify_market import full_read
from verify_pooled_offers import CAPABILITIES
from verify_set_lot_readback import SOLD


ROOT = f"fulfillment/orders/{READBACK_ORDER}/"
CUSTODY = ROOT + "custody"
EVIDENCE = (
    "fulfillment_events", "fulfillment_movements", "fulfillment_parcels", "fulfillment_postage",
    "fulfillment_handoff_shipping", "fulfillment_dispatch_steps", "fulfillment_dispatch_events",
    "current_buyer_reservations", "current_placement_stock", "current_offer_backing",
    "sim_publication_intents", "commands", "audit",
)


def check_receipt_layer(reader, delivery, *, handed_off):
    layer = reader.call(f"inventory/receipt-lots/{delivery}?buyerDemand=true&quarantine=true&partOuts=true&recoveries=true",
                        headers={**CAPABILITIES, "X-BrickVault-Fulfillment-Stock": "1"}, parse_float=Decimal)
    custody = layer["fulfillment"]
    assert layer["itemCostMinor"] == Decimal("0.4") and layer["currency"] == "USD"
    assert (layer["currentOnHandQuantity"], layer["remainingItemCostMinor"], custody["buyerCustodyQuantity"],
            custody["netShippedQuantity"]) == ((2, Decimal("0.2"), 0, 2) if handed_off else (4, Decimal("0.4"), 2, 0))
    return layer


def handoff(instance, client, inventory, inventory_port, bindings, reserved_backing):
    """Use saved fulfillment evidence after restart. The store publisher stays disabled."""
    route = CUSTODY + "/commands"
    backing, = bindings[SOLD]["offer"]["backing"]
    state = client.call(CUSTODY)
    source, = state["sources"]
    assert state["current"] and state["orderRevision"] == 2 and not state["events"]
    assert (source["inventoryId"], source["quantity"], source["positionId"], source["binCode"]) == (
        SOLD, 2, backing["positionId"], backing["locationCode"])

    def command(action, **fields):
        current = client.call(CUSTODY)
        return dict(commandId=str(uuid4()), action=action, expectedVersion=current["version"],
                    expectedOrderRevision=2, toteCode="TRAIN-TOTE", **fields)

    def check_backing():
        # Picking transfers the deduction from a reservation to a custody movement.
        # The remaining saleable backing must be identical through each transition.
        observed = row_signatures(instance, instance.database, ("current_offer_backing",))
        assert observed["current_offer_backing"] == reserved_backing

    pick_fields = {key: source[key] for key in ("inventoryId", "positionId", "binCode", "itemNumber",
                                                "colorId", "condition", "quantity")}
    pick = client.call(route, "POST", command("pick", **pick_fields))
    check_backing()
    parcel = dict(parcelId=str(uuid4()), parcelLabel="TRAIN-PARCEL")
    pack = command("pack", pickId=pick["entityId"], **pick_fields, **parcel)
    client.call(route, "POST", pack)
    check_backing()
    tracking = prepare_parcel(client, READBACK_ORDER, parcel["parcelId"])
    check_receipt_layer(client, backing["deliveryId"], handed_off=False)
    label = handoff_confirmation(client, READBACK_ORDER, parcel["parcelId"], tracking)
    request = command("handoff", **parcel, **label, reason="Training collection", evidence="Fictional parcel collected")
    # The service commits successfully. Discard the result before restarting, like a workstation
    # that closed before saving the receipt. Do not infer a carrier or provider confirmation.
    client.call(route, "POST", request)
    started = monotonic()
    stop(instance)
    start(instance)
    reader = signed_in(Browser, instance)
    receipt = reader.call("fulfillment/commands/" + request["commandId"])
    saved = reader.call(CUSTODY, parse_float=Decimal)
    assert [event["action"] for event in saved["events"]] == ["handoff", "pack", "pick"]
    event = saved["events"][0]
    shipped, = saved["parcels"]
    assert receipt["kind"] == "fulfillment-custody" and receipt["commandId"] == event["commandId"] == request["commandId"]
    assert receipt["entityId"] == event["id"] == shipped["handoffEventId"] and shipped["id"] == parcel["parcelId"]
    assert not saved["sources"] and not saved["amendments"]
    cost, = saved["costs"]
    assert (cost["eventId"], cost["pickId"], cost["deliveryId"], cost["currency"], cost["quantity"],
            cost["itemCostMinor"]) == (event["id"], pick["entityId"], backing["deliveryId"], "USD", 2, Decimal("0.2"))
    check_receipt_layer(reader, backing["deliveryId"], handed_off=True)
    dispatch = reader.call(ROOT + "dispatch")
    assert not dispatch["events"]
    assert sorted(step["kind"] for step in dispatch["steps"]) == ["drive-thru", "status", "tracking"]
    assert all(step["state"] == "pending" and step["handoffId"] == event["id"]
               and step["trackingNumber"] == tracking for step in dispatch["steps"])
    reconciled = row_signatures(instance, instance.database, EVIDENCE)
    assert reconciled["current_offer_backing"] == reserved_backing
    assert all(reconciled[name]["rows"] == 0 for name in (
        "current_buyer_reservations", "fulfillment_dispatch_events", "sim_publication_intents"))
    # Re-delivery of that exact request is idempotent. A second physical handoff is impossible.
    assert reader.call(route, "POST", request) == receipt
    duplicate = dict(request, commandId=str(uuid4()), expectedVersion=saved["version"])
    assert reader.call(route, "POST", duplicate, expected=409)["code"] == "fulfillment_blocked"
    full_read(instance, inventory, inventory_port, reader, bindings, sold=2)
    assert row_signatures(instance, instance.database, EVIDENCE) == reconciled
    print(f"Local handoff reconciled after restart in {monotonic() - started:.2f}s. "
          "Two shipped at USD 0.002 total, USD 0.002 remains. Three unsent steps retained.", flush=True)
    return reader, tracking
