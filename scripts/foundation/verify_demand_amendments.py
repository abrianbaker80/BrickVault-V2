"""Accepted amendments across two sale lots that share a physical shelf position."""

from datetime import datetime, timezone
from uuid import uuid4

from inventory_simulator import BOXED, DEMAND_LOT, DEMAND_SET, SimulatedStore, running_simulator
from order_simulator import SimulatedOrders, demand_sale
from verify_customer_demand import FULL_SET, LOTS, command, observe, scan, selection, write
from verify_order_revisions import collect


def qualify_amendments(instance, client):
    first, second = 41492, 41493
    catalog = next(row["id"] for row in client.call("workspace")["catalog"] if row["itemNumber"] == DEMAND_SET)
    location = write(client, "locations", 0, code="AMEND-49", name="Amendment shelf")["entityId"]
    purchase = write(client, "receiving/purchases", 0, reference="AMEND-49", source="Fictional purchase", currency="USD",
                     orderedQuantity=4, pendingChargeMinor=None)["entityId"]
    receipt = write(client, "receiving/deliveries", 1, purchaseId=purchase, catalogId=catalog, quantity=4,
                    reference="Four trains", itemCostMinor=4100, setContents=FULL_SET)["entityId"]
    position = write(client, "receiving/putaway", 2, purchaseId=purchase, deliveryId=receipt, catalogId=catalog,
                     locationId=location, confirmedLocationCode="AMEND-49", quantity=4, setContents=FULL_SET)["entityId"]

    class SharedShelf(SimulatedStore):
        def read(self, method, path, peer):
            status, doc = super().read(method, path, peer)
            for lot in list(doc.get("data", [])):
                if lot["inventory_id"] == DEMAND_LOT:
                    doc["data"].extend({**lot, "inventory_id": number, "quantity": 1} for number in (first, second))
            return status, doc

    with running_simulator(SharedShelf(demand_lot=True)) as port:
        assert observe(instance, port, str(uuid4()))["status"] == "complete"
    for revision, lot in enumerate((first, second), 3):
        offer = write(client, "receiving/offers", revision, purchaseId=purchase, catalogId=catalog, currency="USD",
                      unitPriceMinor=1950, setContents=FULL_SET, backing=[{"placementId": position, "quantity": 1}])["entityId"]
        compared = selection(client, str(lot), offer)
        client.call(LOTS + "/bind", "POST", command(compared, offer, FULL_SET), expected=(200, 201))

    orders = SimulatedOrders()
    ordered = datetime.now(timezone.utc)
    for order in (71050, 71051):
        orders.record(order, filed=False)

    def submit(order, version, status, lot, qty, description=BOXED):
        header, items = demand_sale(ordered, quantity=max(1, qty), revision=version, status=status)
        header["data"]["order_id"] = order
        for doc in (header, items):
            doc["meta"].update(simulator_order_id=order, simulator_batch_count=int(qty > 0))
        header["data"].update(unique_count=int(qty > 0), total_count=qty)
        if qty:
            items["data"][0][0].update(inventory_id=lot, description=description)
        else:
            items["data"] = []
        orders.set_documents(order, header, items)
        result = collect(instance, port, order_id=order)
        assert (result["status"], result["revision"]) == ("accepted", version), result
        return {line["inventoryId"]: (line["status"], line["quantity"], line["protectedQuantity"],
                                      line["backedQuantity"], line["shortfallQuantity"])
                for line in client.call(f"marketplace/orders/{order}/customer-demand")["lines"]}

    with running_simulator(orders) as port:
        assert scan(instance, port, str(uuid4()))["status"] == "complete"
        original = submit(71050, 1, "PAID", second, 3)
        assert original[str(second)] == ("active", 3, 3, 3, 0), original
        changed = submit(71050, 2, "PAID", first, 3)
        assert changed == {str(first): ("active", 3, 3, 3, 0), str(second): ("cancelled", 0, 0, 0, 0)}, changed
        cleared = submit(71050, 3, "CANCELLED", first, 0)
        assert all(line == ("cancelled", 0, 0, 0, 0) for line in cleared.values()), cleared
        assert submit(71051, 1, "PAID", second, 2)[str(second)] == ("active", 2, 2, 2, 0)
        changed_terms = submit(71051, 2, "PAID", second, 3, "Box and manual no longer confirmed")
        assert changed_terms[str(second)] == ("review", 3, 2, 2, 1), changed_terms
        assert submit(71051, 3, "PICKED", second, 2)[str(second)] == ("review", 2, 2, 2, 0)
        retained = submit(71051, 4, "CANCELLED", second, 0)
        assert retained[str(second)] == ("review", 0, 2, 2, 0), retained
    print("Accepted lot swaps, pre-pick cancellation and uncertain-custody retention passed.", flush=True)
