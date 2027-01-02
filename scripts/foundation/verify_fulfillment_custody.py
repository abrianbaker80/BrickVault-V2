"""Run single-order custody through authenticated API commands and the canonical simulator collector."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import datetime, timezone
import json
from time import monotonic, sleep
from uuid import uuid4

from inventory_simulator import BOXED, DEMAND_LOT, DEMAND_SET, SimulatedStore, provider_lot, running_simulator
from order_simulator import SimulatedOrders, demand_sale
from runtime import start, stop
from verify_customer_demand import seed_catalog, write
from verify_fulfillment_shipping import handoff_confirmation, handoff_labels
from verify_lot_ownership import LOTS, command, selection, signed_in
from verify_market_observations import observe
from verify_order_discovery import DISCOVERY, scan, sightings
from verify_order_revisions import collect
from verify_pooled_offers import CAPABILITIES, FULL_SET
from publication_simulator import PublicationStore
from verify_publication import operator, simulator
from verify_inventory_reconciliation import submit as request_inventory


def after_admission_busy(run, is_busy, request_id=None):
    deadline = monotonic() + 15
    while True:
        result = run(request_id or str(uuid4()))
        if not is_busy(result):
            return result
        if monotonic() + 1 > deadline:
            raise AssertionError(f"Marketplace read remained busy: {result}")
        # Admission did not send the deferred call. Use the next eligible second
        # and a fresh request ID because the original attempt is immutable.
        sleep(1)
        request_id = None


def discovery_was_busy(result):
    scopes = result["scopes"]
    return (result["status"] == "incomplete"
            and any(scope["reason"] == "admission-busy" for scope in scopes)
            and all(scope["status"] == "read" or scope["reason"] == "admission-busy" for scope in scopes))


DISPATCH_LOT = 41881


def seed_pick_stock(instance, client):
    catalog = seed_catalog(client)
    bins = [write(client, "locations", 0, code=code, name="Fictional train shelf " + code)["entityId"]
            for code in ("PICK-A01", "PICK-B01")]
    purchase = write(client, "receiving/purchases", 0, reference="TRAIN-CUSTODY", source="Fictional supplier",
                     currency="USD", orderedQuantity=6, pendingChargeMinor=None)["entityId"]
    delivery = write(client, "receiving/deliveries", 1, purchaseId=purchase, catalogId=catalog, quantity=6,
                     reference="Six identified trains", itemCostMinor=2345, setContents=FULL_SET)["entityId"]
    sources = [write(client, "receiving/putaway", 2 + i, purchaseId=purchase, deliveryId=delivery, catalogId=catalog,
                     locationId=location, confirmedLocationCode=code, quantity=3, setContents=FULL_SET)["entityId"]
               for i, (location, code) in enumerate(zip(bins, ("PICK-A01", "PICK-B01")))]
    offer = write(client, "receiving/offers", 4, purchaseId=purchase, catalogId=catalog, currency="USD",
                  unitPriceMinor=1950, setContents=FULL_SET, backing=[{"placementId": p, "quantity": 1} for p in sources])["entityId"]
    with running_simulator(SimulatedStore(demand_lot=True)) as port:
        assert observe(instance, port, str(uuid4()))["status"] == "complete"
    compared = selection(client, str(DEMAND_LOT), offer)
    client.call(LOTS + "/bind", "POST", command(compared, offer, FULL_SET), expected=(200, 201))
    return purchase, delivery, catalog


def seed_dispatch_stock(instance, client, store, port, catalog):
    # Six handoffs across the four positive scenarios plus two units to keep
    # the foreign and externally shipped controls independent of stock scarcity.
    purchase = write(client, "receiving/purchases", 0, reference="TRAIN-DISPATCH", source="Fictional supplier",
                     currency="USD", orderedQuantity=8, pendingChargeMinor=None)["entityId"]
    backing = []
    for index, code in enumerate(("DISPATCH-A01", "DISPATCH-B01")):
        location = write(client, "locations", 0, code=code, name=f"Fictional dispatch shelf {index+1}")["entityId"]
        delivery = write(client, "receiving/deliveries", 1 + 2*index, purchaseId=purchase, catalogId=catalog, quantity=4,
                         reference=f"Four identified dispatch trains {index+1}", itemCostMinor=1600 + index,
                         setContents=FULL_SET)["entityId"]
        position = write(client, "receiving/putaway", 2 + 2*index, purchaseId=purchase, deliveryId=delivery,
                         catalogId=catalog, locationId=location, confirmedLocationCode=code, quantity=4,
                         setContents=FULL_SET)["entityId"]
        backing.append({"placementId":position,"quantity":4})
    offer = write(client, "receiving/offers", 5, purchaseId=purchase, catalogId=catalog, currency="USD",
                  unitPriceMinor=1950, setContents=FULL_SET, backing=backing)["entityId"]
    lot = provider_lot(DISPATCH_LOT, DEMAND_SET, "Fictional dispatch train", BOXED, 8, "19.5000", "Y")
    with store.lock:
        store.lots[DISPATCH_LOT] = {**lot,"provider_scope":"Y","includes_box":True,"includes_instructions":True}
    observed = observe(instance, port, str(uuid4()))
    assert observed["status"] == "complete", observed
    compared = selection(client, str(DISPATCH_LOT), offer)
    receipt = client.call(LOTS + "/bind", "POST", command(compared, offer, FULL_SET), expected=(200, 201))
    saved, = selection(client, str(DISPATCH_LOT), offer)["bindings"]
    expected = {row["placementId"]: row["quantity"] for row in backing}
    assert saved["id"] == receipt["entityId"] and saved["retiredAt"] is None
    assert {row["positionId"]:row["quantity"] for row in saved["offer"]["backing"]} == expected, saved["offer"]["backing"]
    return set(expected)


def add_alternate_handoff_label(client, order, parcel, version, selected):
    shipping = client.call(f"fulfillment/orders/{order}/shipping")
    basis = dict(orderId=str(order), parcelId=parcel, expectedRevision=shipping["revision"],
                 expectedPackVersion=version, expectedAddressReviewId=shipping["addressReviewId"], destinationConfirmed=True)
    purchase_id = str(uuid4())
    alternative = dict(carrier="Alternate Training Carrier", service="Tracked parcel", trackingNumber="ALTERNATE-" + parcel,
                       purchaseReference="ALTERNATE-PURCHASE-" + parcel)
    client.call("fulfillment/postage", "POST", dict(**basis, commandId=purchase_id, existingPostageId=None,
                actualCost=5.125, currency="USD", labelPdf=None, **alternative))
    current_document = str(uuid4())
    client.call("fulfillment/postage", "POST", dict(**basis, commandId=current_document, existingPostageId=purchase_id))
    observed_version, labels = handoff_labels(client, order, parcel)
    assert observed_version == version
    assert {row["documentId"]: row for row in labels} == {
        selected["documentId"]: selected, current_document: dict(documentId=current_document, **alternative)}, labels
    assert len(labels) == 2, labels
    return purchase_id, current_document


def qualify_custody(instance, browser, prepare_parcel, *, before_pick=None, after_handoff=None, restock_store=None,
                    qualify_additional_shipments=None, additional_only=False):
    client = signed_in(browser, instance)
    purchase, delivery, catalog = seed_pick_stock(instance, client)
    orders = SimulatedOrders()
    ordered = datetime.now(timezone.utc)
    dispatch_ordered = None
    custody_orders = () if additional_only else (71060, 71061)
    dispatch_orders = (71062, 71063, 71064, 71065, 71066) if qualify_additional_shipments else ()
    for order in (*custody_orders, *dispatch_orders):
        orders.record(order, filed=False)
    # Discovery establishes durable identity once. Subsequent detail amendments
    # use that identity through the same real collector, without extra list reads.
    with running_simulator(orders) as port:
        discovered = after_admission_busy(lambda key: scan(instance, port, key), discovery_was_busy)
        assert discovered["status"] == "complete", discovered
    assert set(sightings(client.call(DISCOVERY))) == {(str(order), filed) for order, filed in orders.filed.items()}

    def read_order(port, order, request_id):
        return after_admission_busy(
            lambda key: collect(instance, port, key, order_id=order),
            lambda result: (result["status"], result["reason"]) == ("deferred", "admission-busy"),
            request_id,
        )

    def submit(order, version, quantity, status="PAID", *, payment_status=None, address_text=None, description=None,
               expected=None, notified=None, shipped_evidence=None, request_id=None):
        sale_time = dispatch_ordered if order in dispatch_orders else ordered
        header, items = demand_sale(sale_time, quantity=max(1, quantity), revision=version, status=status)
        if order in dispatch_orders:
            items["data"][0][0]["inventory_id"] = DISPATCH_LOT
        header["data"].update(order_id=order, unique_count=int(quantity > 0), total_count=quantity)
        if notified is not None:
            header["data"]["sent_drive_thru"]=notified
        if payment_status:
            header["data"]["payment"]["status"]=payment_status
        if address_text:
            header["data"]["shipping"]["address"]["full"]=address_text
        if description:
            items["data"][0][0]["description"]=description
        for doc in (header, items):
            doc["meta"].update(simulator_order_id=order, simulator_batch_count=int(quantity > 0))
        if not quantity:
            items["data"] = []
        orders.set_documents(order, header, items)
        if restock_store and shipped_evidence != "different-store":
            restock_store[0].set_shipping_documents(header, items)
        if shipped_evidence == "commissioned":
            result = read_order(restock_store[1], order, request_id)
        elif shipped_evidence == "different-store":
            commissioned = restock_store[0]
            with commissioned.lock:
                actual = commissioned.shipping_orders[order]
                header["data"]["shipping"]["tracking_no"] = actual["shipping"]["tracking_no"]
                header["data"]["sent_drive_thru"] = actual["sent_drive_thru"]
            foreign = PublicationStore()
            foreign.set_shipping_documents(header,items)
            with simulator(foreign) as other_port:
                result = read_order(other_port, order, request_id)
        else:
            with running_simulator(orders) as port:
                result = read_order(port, order, request_id)
        assert (result["status"], result["revision"]) == (expected or ("accepted", version)), result
        return result

    def path(order):
        return f"fulfillment/orders/{order}/custody"

    def current(order):
        return client.call(path(order))

    def request(order, action, **fields):
        current_order = current(order)
        return dict(commandId=str(uuid4()), action=action, expectedVersion=current_order["version"],
                    expectedOrderRevision=current_order["orderRevision"], **fields)

    def send(order, data, expect=(200, 201)):
        return client.call(path(order) + "/commands", "POST", data, expected=expect)

    def pick_fields(source, tote):
        return dict(inventoryId=source["inventoryId"], positionId=source["positionId"], binCode=source["binCode"],
                    itemNumber=source["itemNumber"], colorId=source["colorId"], condition=source["condition"],
                    quantity=1, toteCode=tote)

    def run_additional_shipments():
        nonlocal dispatch_ordered
        dispatch_positions = seed_dispatch_stock(instance, client, *restock_store, catalog)
        dispatch_ordered = datetime.now(timezone.utc)

        def ship_one(order, prepare, before_single_handoff=None, *, new_quantity=1):
            if new_quantity is not None:
                submit(order,1,new_quantity)
            sources = current(order)["sources"]
            expected_quantity = new_quantity if new_quantity is not None else 1
            if (sum(source["quantity"] for source in sources) != expected_quantity
                or any(source["inventoryId"] != str(DISPATCH_LOT) or source["positionId"] not in dispatch_positions
                       for source in sources)):
                demand = client.call(f"marketplace/orders/{order}/customer-demand")
                raise AssertionError(f"Order {order} needs {expected_quantity} from the dispatch binding, "
                                     f"got {sources!r}; demand={demand!r}")
            source=sources[0]
            selection=pick_fields(source,f"TOTE-{order}")
            pick=send(order,request(order,"pick",**selection))
            parcel_id=str(uuid4())
            parcel_label=f"PARCEL-{order}-{parcel_id.replace('-', '')}"
            send(order,request(order,"pack",**selection,pickId=pick["entityId"],parcelId=parcel_id,parcelLabel=parcel_label))
            tracking=prepare(client,order,parcel_id)
            if before_single_handoff:
                before_single_handoff(tracking)
            label = handoff_confirmation(client, order, parcel_id, tracking)
            handoff=request(order,"handoff",parcelId=parcel_id,parcelLabel=parcel_label,toteCode=selection["toteCode"],
                            reason="Fictional carrier collection",evidence="Witnessed one prepared training parcel", **label)
            receipt=send(order,handoff)
            assert send(order,handoff)==receipt
            return tracking
        qualify_additional_shipments(client,ship_one,submit)

    if additional_only:
        assert qualify_additional_shipments
        run_additional_shipments()
        return

    submit(71060, 1, 2)
    submit(71061, 1, 1)
    if before_pick:
        before_pick(client, 71060)
    sources = current(71060)["sources"]
    assert [(s["binCode"], s["quantity"]) for s in sources] == [("PICK-A01", 1), ("PICK-B01", 1)]
    first, second = [pick_fields(s, "TOTE-TRAIN") for s in sources]
    layer_path=f"inventory/receipt-lots/{delivery}?buyerDemand=true&quarantine=true&partOuts=true&recoveries=true"
    receiving_path="receiving/current?losses=true&quarantine=true&recoveries=true&partOuts=true&pooledOffers=true"
    old_headers={**CAPABILITIES,"X-BrickVault-Buyer-Demand":"1","X-BrickVault-Invoice-Components":"1"}
    for old_path in (layer_path,receiving_path):
        client.call(old_path,headers=old_headers)
    bad = request(71060, "pick", **first)
    assert send(71060, {**bad, "itemNumber": "wrong"}, 409)["code"] == "fulfillment_blocked"
    assert send(71060, {**bad, "colorId": 7}, 409)["code"] == "fulfillment_blocked"
    assert send(71060, {**bad, "condition": "N"}, 409)["code"] == "fulfillment_blocked"
    # Two stations submitting the same command must get the same committed receipt.
    stations = [signed_in(browser, instance), signed_in(browser, instance)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        receipts = list(pool.map(lambda station: station.call(path(71060) + "/commands", "POST", bad, expected=(200, 201)), stations))
    first_pick, repeated = receipts
    for old_path in (layer_path,receiving_path):
        assert client.call(old_path,headers=old_headers,expected=426)["code"]=="fulfillment_client_upgrade_required"
    assert repeated == first_pick
    assert send(71060, bad) == first_pick
    assert send(71060, {**bad, "quantity": 2}, 409)["code"] == "command_mismatch"
    assert send(71060, {**bad, "commandId": str(uuid4())}, 409)["code"] == "fulfillment_stale"
    other_source = current(71061)["sources"][0]
    assert send(71061, request(71061, "pick", **pick_fields(other_source, "TOTE-TRAIN")), 409)["code"] == "fulfillment_blocked"
    assert send(71060, request(71060, "pick", **{**second, "toteCode":"UNRELATED-EMPTY-TOTE"}), 409)["code"] == "fulfillment_blocked"
    send(71060, request(71060, "short", **second, reason="Second train temporarily missing"))
    send(71060, request(71060, "substitution", inventoryId=second["inventoryId"], positionId=second["positionId"],
                        reason="Alternative train proposed", evidence="Awaiting amended buyer listing for that variant"))
    assert current(71060)["sources"][0]["shortQuantity"] == 1
    stop(instance)
    start(instance)
    client = signed_in(browser, instance)
    assert send(71060, bad) == first_pick and current(71060)["sources"][0]["shortQuantity"] == 1
    second_pick = send(71060, request(71060, "pick", **second))
    parcels = [str(uuid4()), str(uuid4())]
    for index, (pick, fields) in enumerate(((first_pick, first), (second_pick, second))):
        pack = request(71060, "pack", **fields, pickId=pick["entityId"], parcelId=parcels[index], parcelLabel=f"TRAIN-{index+1}")
        assert send(71060, {**pack, "toteCode": "TOTE-WRONG"}, 409)["code"] == "fulfillment_blocked"
        receipt = send(71060, pack)
        assert send(71060, pack) == receipt
        duplicate = {**pack, "commandId": str(uuid4()), "expectedVersion": current(71060)["version"]}
        assert send(71060, duplicate, 409)["code"] == "fulfillment_blocked"
    assert [b["state"] for b in current(71060)["balances"]] == ["packed", "packed"]
    assert not current(71060)["costs"]
    assert all("Box included" in b["variantDetails"] and "Instructions included" in b["variantDetails"]
               for b in current(71060)["balances"])

    def balance():
        read = client.call(f"inventory/receipt-lots/{delivery}?buyerDemand=true&quarantine=true&partOuts=true&recoveries=true", headers={**CAPABILITIES,"X-BrickVault-Fulfillment-Stock":"1"})
        return read["currentOnHandQuantity"], read["remainingItemCostMinor"], read["fulfillment"]

    onhand, remaining, custody = balance()
    assert (onhand, remaining, custody["buyerCustodyQuantity"]) == (6, 2345, 2)
    first_document = None
    for index, parcel in enumerate(parcels):
        fields = dict(parcelId=parcel, parcelLabel=f"TRAIN-{index+1}", toteCode="TOTE-TRAIN",
                      reason="Carrier collected this parcel", evidence=f"Fictional handoff witness {index+1}")
        version, labels = handoff_labels(client, 71060, parcel)
        assert labels == [], labels
        absent = request(71060, "handoff", postageDocumentId=str(uuid4()), expectedPackVersion=version, **fields)
        assert send(71060, absent, 409)["code"] == "fulfillment_blocked"
        prepare_parcel(client, 71060, parcel)
        version, labels = handoff_labels(client, 71060, parcel)
        confirmed, = labels
        document = confirmed["documentId"]
        assert set(confirmed) == {"documentId", "carrier", "service", "trackingNumber", "purchaseReference"}, confirmed
        assert "handoffLabels" not in next(p for p in current(71060)["parcels"] if p["id"] == parcel)
        wrong_document = str(uuid4())
        alternate = None
        if index == 0:
            first_document = document
        else:
            old_link, alternate = add_alternate_handoff_label(client, 71060, parcel, version, confirmed)
            # A replaced confirmation for the second purchase is no longer selectable.
            rejected = request(71060, "handoff", postageDocumentId=old_link, expectedPackVersion=version, **fields)
            assert send(71060, rejected, 409)["code"] == "fulfillment_blocked"
            wrong_document = first_document
        handoff = request(71060, "handoff", postageDocumentId=document, expectedPackVersion=version, **fields)
        # A frozen transaction snapshot cannot prove a label is still current
        # after waiting for another writer. The existing reservation trigger
        # runs before the postage check, even for a currently valid pair.
        if index == 0:
            instance.sql(f"""
                BEGIN ISOLATION LEVEL REPEATABLE READ;
                DO $$
                DECLARE failed_constraint text;
                BEGIN
                    INSERT INTO brickvault.fulfillment_events(id,command_id,order_id,order_revision,revision,
                        kind,parcel_id,tote_code,handoff_document_id,handoff_pack_version)
                    VALUES(gen_random_uuid(),gen_random_uuid(),71060,{handoff["expectedOrderRevision"]},
                        {handoff["expectedVersion"] + 1},'handoff','{parcel}','TOTE-TRAIN','{document}',{version});
                    RAISE EXCEPTION 'Handoff accepted an obsolete snapshot';
                EXCEPTION WHEN check_violation THEN
                    GET STACKED DIAGNOSTICS failed_constraint = CONSTRAINT_NAME;
                    IF failed_constraint IS DISTINCT FROM 'opening_reservation_stale' THEN RAISE; END IF;
                END $$;
                ROLLBACK;
            """, role="bv_api")
        for missing in ("postageDocumentId", "expectedPackVersion"):
            assert send(71060, {k: v for k, v in handoff.items() if k != missing}, 409)["code"] == "fulfillment_blocked"
        assert send(71060, dict(handoff, postageDocumentId=wrong_document), 409)["code"] == "fulfillment_blocked"
        assert send(71060, dict(handoff, expectedPackVersion=version+1), 409)["code"] == "fulfillment_blocked"
        saved = send(71060, handoff)
        assert send(71060, handoff) == saved
        changed = dict(handoff, postageDocumentId=alternate or wrong_document)
        assert send(71060, changed, 409)["code"] == "command_mismatch"
        duplicate = request(71060, "handoff", postageDocumentId=document, expectedPackVersion=version, **fields)
        assert send(71060, duplicate, 409)["code"] == "fulfillment_blocked"
        assert instance.sql(f"SELECT document_id FROM brickvault.fulfillment_handoff_shipping "
                            f"WHERE handoff_id='{saved['entityId']}'") == document
        tracking, = [step for step in client.call("fulfillment/orders/71060/dispatch")["steps"]
                     if step["kind"] == "tracking" and step["handoffId"] == saved["entityId"]]
        assert tracking["trackingNumber"] == confirmed["trackingNumber"], tracking
        state = current(71060)
        assert sum(p["handoffEventId"] is not None for p in state["parcels"]) == index + 1
        assert client.call(layer_path,headers=old_headers,expected=426)["code"]=="fulfillment_client_upgrade_required"
        onhand, remaining, custody = balance()
        assert onhand == 5-index and custody["buyerCustodyQuantity"] == 1-index and custody["netShippedQuantity"] == index+1
        assert remaining + sum(e["itemCostMinor"] for e in state["costs"]) == 2345
        if after_handoff:
            after_handoff(client, 71060, parcel, index, submit)
    returned = dict(**first, pickId=first_pick["entityId"], parcelId=parcels[0], parcelLabel="TRAIN-1",
                    reason="Physical parcel arrived", evidence="Recorded return intake")
    destination = write(client, "locations", 0, code="RETURN-A01", name="Fictional inspected returns shelf")["entityId"]
    return_cmd = request(71060, "return", **{**returned, "binCode": "RETURN-A01"}, destinationLocationId=destination,
                         sourceState="shipped", inspection="quarantine")
    assert send(71060, {**return_cmd, "binCode":"OTHER"}, 409)["code"] == "fulfillment_blocked"
    send(71060, {**return_cmd,"condition":"damaged"})
    assert current(71060)["events"][0]["observedCondition"] == "damaged"
    inspected, = [b for b in current(71060)["balances"] if b["state"] == "quarantine"]
    assert inspected["binCode"] == "RETURN-A01" and inspected["positionId"] != first["positionId"]
    assert inspected["deliveryId"] == delivery and inspected["purchaseId"] == purchase
    returned.update(positionId=inspected["positionId"], binCode=inspected["binCode"])
    assert balance()[:2] == (5, 2345-current(71060)["costs"][1]["itemCostMinor"])
    review, = current(71060)["restockReviews"]
    assert review["cause"] == "physical-return" and review["state"] == "awaiting-read"
    inspected_cmd = request(71060, "inspect", **returned, sourceState="quarantine", inspection="sellable")
    assert send(71060, {**inspected_cmd,"condition":"damaged"},409)["code"] == "fulfillment_blocked"
    send(71060, inspected_cmd)
    assert all(b["state"] != "quarantine" for b in current(71060)["balances"])
    timeline = client.call(f"inventory/positions/{inspected['positionId']}/timeline?quarantine=true&partOuts=true",
                           headers={**CAPABILITIES, "X-BrickVault-Buyer-Demand":"1","X-BrickVault-Fulfillment-Stock":"1"})
    assert [(e["kind"], e["physicalDelta"], e["quarantineDelta"]) for e in timeline["events"]] == [
        ("fulfillment-inspect", 0, -1), ("fulfillment-return", 1, 1)]
    assert all(e["fulfillmentOrderId"] == "71060" for e in timeline["events"])
    second_order = pick_fields(other_source, "TOTE-CANCEL")
    sb = send(71061, request(71061, "pick", **second_order))
    parcel = str(uuid4())
    recovery = dict(**second_order, pickId=sb["entityId"], parcelId=parcel, parcelLabel="RETURN-TRAIN")
    send(71061, request(71061, "pack", **recovery))
    submit(71061, 2, 2)
    extra = pick_fields(current(71061)["sources"][0], "TOTE-CANCEL")
    extra_pick = send(71061, request(71061, "pick", **extra))
    submit(71061, 3, 1)
    amendment, = current(71061)["amendments"]
    assert amendment == {"inventoryId": second_order["inventoryId"], "excessQuantity": 1}
    assert send(71061, request(71061, "pack", **extra, pickId=extra_pick["entityId"], parcelId=parcel,
                               parcelLabel="RETURN-TRAIN"), 409)["code"] == "fulfillment_blocked"
    send(71061, request(71061, "recover", **extra, pickId=extra_pick["entityId"], sourceState="picked",
                        inspection="sellable", reason="Only one left on order", evidence="Inspected chosen excess at its source bin"))
    assert not current(71061)["amendments"] and current(71061)["balances"][0]["state"] == "packed"
    submit(71061, 4, 0, "CANCELLED")
    reviews = current(71061)["restockReviews"]
    assert len(reviews) == 2 and all(r["cause"] == "order-reduction" for r in reviews)
    assert [b["state"] for b in current(71061)["balances"]] == ["recovery"]
    assert balance()[2]["recoveryQuantity"] == 1
    reviewed = request(71061, "recover", **recovery, sourceState="recovery", inspection="sellable",
                       reason="Confirmed original condition", evidence="Fictional bin inspection")
    assert send(71061, {**reviewed, "binCode": "OTHER"}, 409)["code"] == "fulfillment_blocked"
    send(71061, reviewed)
    assert not current(71061)["balances"] and balance()[2]["recoveryQuantity"] == 0
    store = restock_store[0] if restock_store else PublicationStore()
    previous_writes = store.received_writes
    store.lots[DEMAND_LOT] = {
        "inventory_id": DEMAND_LOT, "provider_scope": "Y", "item": {"type": "SET", "no": DEMAND_SET},
        "new_or_used": "U", "completeness": "C", "color_id": 0, "quantity": 2, "description": BOXED,
        "remarks": "", "unit_price": "19.5000", "bulk": 1, "is_retain": False, "is_stock_room": False,
        "stock_room_id": None, "tiers": [], "includes_box": True, "includes_instructions": True,
    }
    with (nullcontext(restock_store[1]) if restock_store else simulator(store)) as port:
        def collect_inventory():
            result = json.loads(operator(instance, "collect-inventory-reconciliation", "--simulator-port", str(port)))
            assert result["status"] == "complete", result
        # One read per physical return or confirmed drop, even when several concern the same lot.
        for _ in range(3):
            collect_inventory()
        assert all(r["observedQuantity"] == 2 and r["state"] == "excess" and r["backedQuantity"] == 0
                   for r in current(71061)["restockReviews"])
        store.lots[DEMAND_LOT]["includes_box"] = False
        request_inventory(client, str(DEMAND_LOT))
        collect_inventory()
        assert all(r["state"] == "identity-review" for r in current(71061)["restockReviews"])
        del store.lots[DEMAND_LOT]
        request_inventory(client, str(DEMAND_LOT))
        collect_inventory()
        assert all(r["state"] == "missing" and r["observedQuantity"] is None for r in current(71061)["restockReviews"])
    assert store.received_writes == previous_writes and balance()[0] == 5
    if qualify_additional_shipments:
        run_additional_shipments()
    print("Two-bin pick, named tote, shortage, restart, packed partial parcels, handoff, COGS, cancellation and return passed.", flush=True)
