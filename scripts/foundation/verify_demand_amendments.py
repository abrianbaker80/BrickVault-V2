"""Accepted amendments across two sale lots that share a physical shelf position."""

from datetime import datetime, timezone
from uuid import uuid4

from inventory_simulator import BOXED, DEMAND_LOT, DEMAND_SET, SimulatedStore, running_simulator
from order_simulator import SimulatedOrders, demand_sale
from verify_customer_demand import write
from verify_lot_ownership import LOTS, command, selection
from verify_market_observations import observe
from verify_order_discovery import scan
from verify_pooled_offers import CAPABILITIES, FULL_SET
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
    for order in (71050, 71051, 71052, 71054):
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
        waiting = submit(71052, 1, "PAID", first, 1)
        assert waiting[str(first)] == ("active", 1, 1, 0, 1), waiting
        wait_page = "marketplace/orders/71052/customer-demand"
        intake = client.call(wait_page)["lines"][0]["eventId"]
        cleared = submit(71050, 3, "CANCELLED", first, 0)
        assert all(line == ("cancelled", 0, 0, 0, 0) for line in cleared.values()), cleared
        filled, = client.call(wait_page)["lines"]
        assert (filled["backedQuantity"], filled["shortfallQuantity"], filled["intakeEventId"]) == (1, 0, intake)
        assert filled["eventId"] != intake
        assert collect(instance, port, order_id=71052)["status"] == "unchanged"
        assert client.call(wait_page)["lines"] == [filled]
        assert submit(71052, 2, "CANCELLED", first, 0)[str(first)] == ("cancelled", 0, 0, 0, 0)
        assert submit(71051, 1, "PAID", second, 2)[str(second)] == ("active", 2, 2, 2, 0)
        changed_terms = submit(71051, 2, "PAID", second, 3, "Box and manual no longer confirmed")
        assert changed_terms[str(second)] == ("review", 3, 2, 2, 1), changed_terms
        assert submit(71051, 3, "PICKED", second, 2)[str(second)] == ("review", 2, 2, 2, 0)
        amended_pick = submit(71051, 4, "PICKED", second, 1)
        assert amended_pick[str(second)] == ("review", 1, 2, 2, 0), amended_pick
        retained = submit(71051, 5, "CANCELLED", second, 0)
        assert retained[str(second)] == ("review", 0, 2, 2, 0), retained
    # Two buyer-reserved pieces and one bound seller unit leave one piece for a separate draft.
    # A witnessed loss of one must reduce just that draft, retaining the buyer and historical basis.
    headers = {**CAPABILITIES, "X-BrickVault-Buyer-Demand": "1"}
    lot_path = f"inventory/receipt-lots/{receipt}?buyerDemand=true&quarantine=true"
    revision = client.call(lot_path, headers=headers)["purchaseRevision"]
    draft = write(client, "receiving/offers", revision, purchaseId=purchase, catalogId=catalog, currency="USD",
                  unitPriceMinor=2450, setContents=FULL_SET, backing=[{"placementId": position, "quantity": 1}])
    ctx = dict(purchaseId=purchase, positionId=position, locationId=location, confirmedLocationCode="AMEND-49")
    count = write(client, "receiving/counts", draft["revision"], **ctx, countedQuantity=3, reason="Three trains witnessed")
    base = f"receiving/bins/{location}/positions/{position}"
    case = client.call(f"{base}/holds?buyerDemand=true")["shortageId"]
    review = client.call(f"{base}/shortages/{case}/adjustment-review?draftEligibility=true", headers=headers)
    assert (review["buyerReservedQuantity"], review["protectedProjectQuantity"], review["minimumOfferBackingReduction"]) == (2, 0, 1)
    choice = [{"offerId": draft["entityId"], "quantity": 1}]
    loss = dict(commandId=str(uuid4()), expectedRevision=count["revision"], **ctx, caseId=case,
                expectedObservationId=count["entityId"], reason="Reconciled one missing train", offerReductions=choice)
    saved = client.call("receiving/stock-losses", "POST", loss, headers=headers, expected=(200, 201))
    detail = base + "/posted-loss?commandId=" + loss["commandId"]

    def readback(reader):
        assert reader.call("receiving/stock-losses", "POST", loss, headers=headers) == saved
        assert reader.call(detail, headers=CAPABILITIES, expected=426)["code"] == "buyer_reservation_client_upgrade_required"
        posting = reader.call(detail, headers=headers)
        assert (posting["protectedBuyerQuantity"], posting["protectedProjectQuantity"], posting["ledgerQuantityAfter"],
                posting["allocatedItemCostMinor"], posting["remainingDeliveryItemCostMinor"]) == (2, 0, 3, 1025, 3075)
        reductions, = posting["reductions"]
        assert (reductions["offerId"], reductions["quantity"]) == (draft["entityId"], 1)
        receipt_view = reader.call(lot_path, headers=headers)
        assert (receipt_view["buyerReservedQuantity"], receipt_view["offerBackedQuantity"],
                receipt_view["currentOnHandQuantity"]) == (2, 1, 3)
        kept, = reader.call("marketplace/orders/71051/customer-demand")["lines"]
        assert (kept["status"], kept["quantity"], kept["protectedQuantity"], kept["backedQuantity"]) == ("review", 0, 2, 2)
        assert kept["sourceLineRevision"] == 4  # Last line with pieces, before cancellation omitted it.

    readback(client)
    with running_simulator(orders) as port:
        assert submit(71054, 1, "PAID", first, 1)[str(first)] == ("active", 1, 1, 1, 0)
        assert client.call(lot_path, headers=headers)["buyerReservedQuantity"] == 3
        assert client.call(detail, headers=headers)["protectedBuyerQuantity"] == 2
        assert submit(71054, 2, "CANCELLED", first, 0)[str(first)] == ("cancelled", 0, 0, 0, 0)
        readback(client)
    print("Accepted lot swaps, buyer reassignment, uncertain custody and posted draft reduction passed.", flush=True)
    return readback
