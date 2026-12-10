"""Drive the custody workbench against a single fictional, allocated two-bin order."""
from datetime import datetime, timezone
from uuid import uuid4

from inventory_simulator import running_simulator
from order_simulator import SimulatedOrders, demand_sale
from verify_focused import isolated_instance
from verify_customer_demand import write
from verify_fulfillment_custody import seed_pick_stock
from verify_fulfillment_shipping import prepare_parcel
from verify_lot_ownership import signed_in
from verify_order_discovery import scan
from verify_order_revisions import collect


def qualify_custody_workbench(lab, port, browser_type, run_tests):
    with isolated_instance(lab, "fulfillment-custody", port) as instance:
        client = signed_in(browser_type, instance)
        seed_pick_stock(instance, client)
        write(client,"locations",0,code="RETURN-C01",name="Fictional return inspection bin")
        order_id = 71065
        store = SimulatedOrders()
        store.filed.clear()
        store.record(order_id, filed=False)
        ordered = datetime.now(timezone.utc)

        def receive(number, quantity, revision=1, status="PAID"):
            store.record(number, filed=False)
            header, items = demand_sale(ordered, quantity=max(1, quantity), revision=revision, status=status)
            header["data"].update(order_id=number, unique_count=int(quantity>0), total_count=quantity)
            for document in (header, items):
                document["meta"].update(simulator_order_id=number, simulator_batch_count=int(quantity>0))
            if not quantity:
                items["data"] = []
            store.set_documents(number, header, items)
            with running_simulator(store) as simulator_port:
                assert scan(instance, simulator_port, str(uuid4()))["status"] == "complete"
                assert collect(instance, simulator_port, order_id=number)["status"] == "accepted"

        def staged_parcel(number):
            receive(number, 1)
            route = f"fulfillment/orders/{number}/custody"
            current = client.call(route)
            source = current["sources"][0]
            fields = {key:source[key] for key in ("inventoryId", "positionId", "binCode", "itemNumber", "colorId", "condition")}
            fields.update(toteCode=f"TOTE-{number}", quantity=1, expectedOrderRevision=1)
            pick = client.call(route+"/commands", "POST", dict(**fields, action="pick", expectedVersion=current["version"],
                               commandId=str(uuid4())), expected=(200, 201))
            parcel = str(uuid4())
            client.call(route+"/commands", "POST", dict(**fields, action="pack", expectedVersion=pick["revision"], pickId=pick["entityId"],
                        commandId=str(uuid4()), parcelId=parcel, parcelLabel=f"PARCEL-{number}"), expected=(200, 201))
            return parcel

        receive(order_id, 2)
        staged = staged_parcel(71066)
        prepare_parcel(client, 71066, staged)
        staged_parcel(71067)
        receive(71067, 0, 2, "CANCELLED")
        path = f"fulfillment/orders/{order_id}/custody"
        assert [(s["binCode"], s["quantity"]) for s in client.call(path)["sources"]] == [("PICK-A01", 1), ("PICK-B01", 1)]
        run_tests(instance, "fulfillment-custody")
        current = client.call(path)
        assert not current["sources"]
        assert len(current["parcels"]) == 1 and current["parcels"][0]["packedQuantity"] == 2
        assert all(b["state"] == "packed" for b in current["balances"])
        assert [e["action"] for e in reversed(current["events"])] == ["pick", "short", "substitution", "pack", "pick", "pack"]
        assert not current["costs"]
        returned = client.call("fulfillment/orders/71066/custody")
        assert not returned["balances"] and len(returned["costs"]) == 2
        assert returned["parcels"][0]["handoffEventId"]
        assert not client.call("fulfillment/orders/71067/custody")["balances"]
        print("Firefox confirmed split-bin picks, shortage, substitution, lost receipt, packing, handoff, return and canceled-order recovery.", flush=True)
