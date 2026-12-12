"""Seed one fictional workstation order with a remaining pick and immutable print files."""

from datetime import datetime, timezone
from uuid import uuid4

from inventory_simulator import running_simulator
from order_simulator import SimulatedOrders, demand_sale
from verify_focused import isolated_instance
from verify_fulfillment_custody import after_admission_busy, discovery_was_busy, seed_pick_stock
from verify_fulfillment_shipping import prepare_parcel
from verify_lot_ownership import signed_in
from verify_order_discovery import scan
from verify_order_revisions import collect


def qualify_workstation(lab, port, browser_type, run_tests):
    with isolated_instance(lab, "workstation", port) as instance:
        client = signed_in(browser_type, instance)
        seed_pick_stock(instance, client)
        number = 71065
        store = SimulatedOrders()
        store.filed.clear()
        store.record(number, filed=False)
        header, items = demand_sale(datetime.now(timezone.utc), quantity=2)
        header["data"]["order_id"] = number
        for payload in header, items:
            payload["meta"]["simulator_order_id"] = number
        store.set_documents(number, header, items)
        with running_simulator(store) as simulator_port:
            assert after_admission_busy(lambda key: scan(instance, simulator_port, key), discovery_was_busy)["status"] == "complete"
            assert after_admission_busy(
                lambda key: collect(instance, simulator_port, key, order_id=number),
                lambda result: (result["status"], result["reason"]) == ("deferred", "admission-busy"),
            )["status"] == "accepted"

        custody = f"fulfillment/orders/{number}/custody"
        page = client.call(custody)
        first, second = page["sources"]
        assert (first["binCode"], second["binCode"]) == ("PICK-A01", "PICK-B01")
        fields = {key: first[key] for key in ("inventoryId", "positionId", "binCode", "itemNumber", "colorId", "condition")}
        fields.update(toteCode="STATION-TOTE", quantity=1, expectedOrderRevision=page["orderRevision"])
        picked = client.call(custody + "/commands", "POST", dict(**fields, action="pick", expectedVersion=page["version"],
            commandId=str(uuid4())), expected=(200, 201))
        parcel = str(uuid4())
        client.call(custody + "/commands", "POST", dict(**fields, action="pack", expectedVersion=picked["revision"],
            commandId=str(uuid4()), pickId=picked["entityId"], parcelId=parcel, parcelLabel="STATION-PRINT-PARCEL"), expected=(200, 201))
        prepare_parcel(client, number, parcel)
        run_tests(instance, "workstation")
