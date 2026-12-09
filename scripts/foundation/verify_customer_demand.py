"""Exercise customer demand from the installed simulator collectors through signed-in Workbench."""

from datetime import datetime, timezone
import json
from uuid import uuid4

from inventory_simulator import DEMAND_LOT, DEMAND_SET, SimulatedStore, running_simulator
from order_simulator import SimulatedOrders, demand_sale
from recovery import activate, backup, restore, row_signatures
from runtime import start, stop
from verify_lot_ownership import LOTS, command, selection, signed_in
from verify_market_observations import observe
from verify_order_discovery import scan
from verify_order_revisions import collect
from verify_pooled_offers import CAPABILITIES, FULL_SET

ORDER = 71049
BIN = "DEMAND-49"
PAGE = f"marketplace/orders/{ORDER}/customer-demand"
RELEASE = "marketplace/customer-demand/release-hold"
DEMAND_FACTS = ("sim_customer_demand_frontiers", "sim_customer_demand_events", "sim_customer_demand_allocations")


def write(client, path, revision, **fields):
    return client.call(path, "POST", dict(commandId=str(uuid4()), expectedRevision=revision, **fields),
                       headers=CAPABILITIES, expected=(200, 201))


def seed_catalog(client):
    return write(client, "catalog", 0, itemType="set", itemNumber=DEMAND_SET, variant=None,
                 name="Fictional reservation train", colorState="not-applicable", colorId=None, condition="used",
                 completeness="complete", source="Customer demand qualification", license="operator-owned",
                 mapping="confirmed")["entityId"]


def seed_source(instance, client):
    catalog = seed_catalog(client)
    location = write(client, "locations", 0, code=BIN, name="Customer reservation shelf")["entityId"]
    purchase = write(client, "receiving/purchases", 0, reference="DEMAND-49-RECEIPT", source="Fictional supplier",
                     currency="USD", orderedQuantity=6, pendingChargeMinor=None)["entityId"]
    delivery = write(client, "receiving/deliveries", 1, purchaseId=purchase, catalogId=catalog, quantity=6,
                     reference="Six inspected trains", itemCostMinor=2345, setContents=FULL_SET)["entityId"]
    position = write(client, "receiving/putaway", 2, purchaseId=purchase, deliveryId=delivery, catalogId=catalog,
                     locationId=location, confirmedLocationCode=BIN, quantity=6, setContents=FULL_SET)["entityId"]
    offer = write(client, "receiving/offers", 3, purchaseId=purchase, catalogId=catalog, currency="USD",
                  unitPriceMinor=1950, setContents=FULL_SET, backing=[{"placementId": position, "quantity": 2}])["entityId"]
    ctx = dict(purchaseId=purchase, positionId=position, locationId=location, confirmedLocationCode=BIN)
    bridge = write(client, "receiving/holds", 4, **ctx, quantity=3, purpose="Bridge model", reason="Named build")
    tower = write(client, "receiving/holds", bridge["revision"], **ctx, quantity=1, purpose="Tower model", reason="Named build")
    with running_simulator(SimulatedStore(demand_lot=True)) as port:
        assert observe(instance, port, str(uuid4()))["status"] == "complete"
    compared = selection(client, str(DEMAND_LOT), offer)
    binding = client.call(LOTS + "/bind", "POST", command(compared, offer, FULL_SET), expected=(200, 201))
    return ctx, {"offer": offer, "delivery": delivery, "binding": binding["entityId"], "bridge": bridge["entityId"],
                 "tower": tower["entityId"], "revision": tower["revision"]}


def demand(client):
    page = client.call(PAGE)
    assert page["orderId"] == str(ORDER) and page["providerStatus"] == "PAID" and page["revision"] == 1
    line, = page["lines"]
    assert line["inventoryId"] == str(DEMAND_LOT) and line["quantity"] == 3
    return line


def check_line(line, ctx, ids, backed, bridge_remaining, observed):
    assert (line["offerId"], line["bindingId"]) == (ids["offer"], ids["binding"])
    assert (line["backedQuantity"], line["shortfallQuantity"]) == (backed, 3 - backed)
    pos, = line["positions"]
    assert (pos["positionId"], pos["locationId"], pos["purchaseId"], pos["deliveryId"]) == (
        ctx["positionId"], ctx["locationId"], ctx["purchaseId"], ids["delivery"])
    assert (pos["physicalQuantity"], pos["locationCode"], pos["totalBuyerReservedQuantity"],
            pos["buyerReservedQuantity"], pos["observedQuantity"]) == (6, BIN, backed, backed, observed)
    assert pos["offerBackedQuantity"] == 0
    assert {h["id"]: h["remainingQuantity"] for h in pos["projectHolds"]} == {
        ids["bridge"]: bridge_remaining, ids["tower"]: 1}
    return pos


def check_stock(client, ctx, ids, *, buyer, builds, priority):
    position = "inventory/positions/" + ctx["positionId"]
    headers = {**CAPABILITIES, "X-BrickVault-Price-Scale": "1"}
    current = {**headers, "X-BrickVault-Buyer-Demand": "1"}
    for path in (position + "/quarantine", position + "/part-out-review", position + "/draft-backing?quarantine=true"):
        assert client.call(path, headers=headers, expected=426)["code"] == "buyer_reservation_client_upgrade_required"
        assert client.call(path, headers=current)["buyerReservedQuantity"] == buyer
    lot = "inventory/receipt-lots/" + ids["delivery"]
    assert client.call(lot, headers=headers, expected=426)["code"] == "buyer_demand_client_upgrade_required"
    receipt = client.call(lot + "?buyerDemand=true&quarantine=true", headers=current)
    assert (receipt["currentOnHandQuantity"], receipt["buyerReservedQuantity"], receipt["heldQuantity"],
            receipt["offerBackedQuantity"], receipt["freeToBackQuantity"], receipt["itemCostMinor"]) == (
        6, buyer, builds, 0, 0, 2345)
    holds = f"receiving/bins/{ctx['locationId']}/positions/{ctx['positionId']}/holds"
    assert client.call(holds, expected=426)["code"] == "buyer_demand_client_upgrade_required"
    summary = client.call(holds + "?buyerDemand=true")
    assert (summary["buyerReservedQuantity"], summary["reservedQuantity"], summary["customerDemandPriority"],
            summary["availableToHoldQuantity"]) == (buyer, builds, priority, 0)


def exercise(instance, client, run_tests):
    ctx, ids = seed_source(instance, client)
    stable = ("deliveries", "placements", "current_placement_stock", "stock_quarantines", "stock_loss_postings")
    before = row_signatures(instance, instance.database, stable)
    store = SimulatedOrders()
    store.record(ORDER, filed=False)
    store.set_documents(ORDER, *demand_sale(datetime.now(timezone.utc)))
    key = str(uuid4())
    with running_simulator(store) as port:
        assert scan(instance, port, str(uuid4()))["status"] == "complete"
        result = collect(instance, port, key, order_id=ORDER)
        assert result["status"] == "accepted"
        check_line(demand(client), ctx, ids, 2, 3, None)
        check_stock(client, ctx, ids, buyer=2, builds=4, priority=True)
        snapshot = row_signatures(instance, instance.database, DEMAND_FACTS)
        calls = len(store.requests)
        assert collect(instance, port, key, order_id=ORDER) == result and len(store.requests) == calls
        assert collect(instance, port, order_id=ORDER)["status"] == "unchanged"
        assert row_signatures(instance, instance.database, DEMAND_FACTS) == snapshot
    # Read current purchase revision, since reservations can change its stock frontier.
    revision = int(instance.sql(f"SELECT revision FROM brickvault.purchases WHERE id='{ctx['purchaseId']}'", role="bv_api"))
    proposed = dict(commandId=str(uuid4()), expectedRevision=revision, **ctx, quantity=1,
                    purpose="Third model", reason="Buyer obligations have priority")
    rejected = client.call("receiving/holds", "POST", proposed, headers=CAPABILITIES, expected=409)
    assert rejected["code"] in ("customer_demand_priority", "buyer_reserved_stock_unavailable"), rejected
    count = write(client, "receiving/counts", revision, **ctx, countedQuantity=5, reason="Five trains witnessed")
    previous = demand(client)
    pos = check_line(previous, ctx, ids, 2, 3, 5)
    assert pos["observationId"] == count["entityId"] and pos["shortageId"]
    assert previous["selectionToken"]
    type(client)(instance).call(PAGE, expected=401)
    run_tests(instance, "customer-demand")
    after = demand(client)
    current = check_line(after, ctx, ids, 3, 1, 5)
    assert current["shortageId"] == pos["shortageId"] and current["observationId"] == count["entityId"]
    release = after["lastHoldRelease"]
    assert (release["holdId"], release["quantity"], release["allocatedQuantity"], release["positionId"]) == (
        ids["bridge"], 2, 1, ctx["positionId"])
    replay = dict(commandId=release["commandId"], orderId=str(ORDER), revision=1, inventoryId=str(DEMAND_LOT),
                  selectionToken=previous["selectionToken"], holdId=ids["bridge"], quantity=2,
                  reason="Release two bridge pieces against the latest witnessed count.")
    receipt = client.call(RELEASE, "POST", replay)
    assert receipt["entityId"] == release["releaseId"] and receipt["commandId"] == release["commandId"]
    assert row_signatures(instance, instance.database, stable) == before

    def readback(reader):
        assert demand(reader) == after
        check_stock(reader, ctx, ids, buyer=3, builds=2, priority=False)
        assert reader.call(RELEASE, "POST", replay) == receipt
        with running_simulator(store) as port:
            calls = len(store.requests)
            assert collect(reader.s, port, key, order_id=ORDER) == result and len(store.requests) == calls

    return readback


def seed_prior_custody(instance):
    # This is the canonical schema-22 record layout written by the earlier collector.
    order = 71048
    line = dict(inventoryId=str(DEMAND_LOT), itemNumber=DEMAND_SET, itemType="SET", colorId=0, quantity=2,
                condition="U", completeness="C", description="Box and manual included", unitPrice="19.5000",
                currencyCode="USD", batch=1, line=1)
    for revision, status in enumerate(("PAID", "PACKED", "CANCELLED"), start=1):
        request = uuid4()
        evidence = {"dateOrdered": "2026-01-05T12:00:00Z", "cost": {"currencyCode": "USD"},
                    "lines": [] if status == "CANCELLED" else [line]}
        rows = len(evidence["lines"])
        instance.sql(f"""
            BEGIN;
            INSERT INTO brickvault.sim_order_read_requests(id,order_id,sequence_no) VALUES ('{request}',{order},{revision});
            INSERT INTO brickvault.sim_order_read_headers(request_id,simulator_revision) VALUES ('{request}',{revision});
            INSERT INTO brickvault.sim_order_revisions(order_id,revision,simulator_revision,request_id,status,total_count,
                unique_count,batch_count,evidence) VALUES ({order},{revision},{revision},'{request}','{status}',{2*rows},
                {rows},{rows},'{json.dumps(evidence)}'::jsonb);
            INSERT INTO brickvault.sim_order_read_attempts(request_id,order_id,status,simulator_revision,
                header_simulator_revision,items_simulator_revision,revision)
                VALUES ('{request}',{order},'accepted',{revision},{revision},{revision},{revision});
            COMMIT;
        """, role="bv_worker")


def seed_prior_loss(instance, purchase):
    count, observation, command, posting = (uuid4() for _ in range(4))
    instance.sql(f"""
        BEGIN;
        INSERT INTO brickvault.stock_count_observations(id,command_id,purchase_id,position_id,location_id,location_code,
            expected_purchase_revision,counted_quantity,reason)
            SELECT '{observation}','{count}',p.purchase_id,p.id,p.location_id,p.location_code,b.revision,0,'Empty shelf'
            FROM brickvault.current_placement_stock p JOIN brickvault.purchases b ON b.id=p.purchase_id
            WHERE p.purchase_id='{purchase}' AND p.location_code='NEW-02';
        INSERT INTO brickvault.commands(command_id,kind,digest,entity_id,revision,correlation_id)
            SELECT '{count}','count',decode(repeat('00',32),'hex'),id,expected_purchase_revision+1,gen_random_uuid()
            FROM brickvault.stock_count_observations WHERE id='{observation}';
        INSERT INTO brickvault.audit(command_id,actor) VALUES ('{count}','operator');
        COMMIT;
        BEGIN;
        INSERT INTO brickvault.stock_loss_postings(id,command_id,purchase_id,position_id,location_id,location_code,case_id,
            observation_id,expected_purchase_revision,reason)
            SELECT '{posting}','{command}',n.purchase_id,n.position_id,n.location_id,n.location_code,s.id,n.id,
                n.expected_purchase_revision+1,'Confirmed empty shelf'
            FROM brickvault.stock_count_observations n JOIN brickvault.stock_shortage_cases s ON s.position_id=n.position_id
            WHERE n.id='{observation}' AND s.resolved_by_command_id IS NULL;
        INSERT INTO brickvault.commands(command_id,kind,digest,entity_id,revision,correlation_id)
            SELECT '{command}','stock-loss',decode(repeat('00',32),'hex'),id,expected_purchase_revision+1,gen_random_uuid()
            FROM brickvault.stock_loss_postings WHERE id='{posting}';
        INSERT INTO brickvault.audit(command_id,actor) VALUES ('{command}','operator');
        COMMIT;
    """, role="bv_migrator")
    return posting


def verify_prior_custody(candidate, browser, poll):
    start(candidate)
    try:
        reader = signed_in(browser, candidate)
        poll(lambda: candidate.sql("SELECT count(*) FROM brickvault.sim_customer_demand_frontiers WHERE order_id=71048"),
             lambda count: count == "1")
        page = reader.call("marketplace/orders/71048/customer-demand")
        line, = page["lines"]
        assert (page["revision"], page["providerStatus"], line["quantity"], line["protectedQuantity"],
                line["backedQuantity"], line["status"]) == (3, "CANCELLED", 0, 2, 0, "review"), line
        assert line["inventoryId"] == str(DEMAND_LOT) and not line["selectionToken"]
    finally:
        stop(candidate)


def qualify_customer_demand(lab, port, init, browser, run_tests, *, include_recovery=False):
    source = init(lab / "customer-demand", lab / "demand-keys", port)
    archive = lab / "demand-keys" / "customer-demand.age"
    try:
        start(source)
        readback = exercise(source, signed_in(browser, source), run_tests)
        stop(source)
        start(source)
        reader = signed_in(browser, source)
        readback(reader)
        from verify_demand_amendments import qualify_amendments
        amended = qualify_amendments(source, reader)
        if not include_recovery:
            amended(reader)
            run_tests(source, "customer-demand-history")
            print("Customer reservations, named hold release, current count, restart and reservation history passed.", flush=True)
            return
        proof = backup(source, archive)
    finally:
        stop(source)
    restored = init(lab / "restored-demand", None, port, recipient=source.config["recipient"])
    target = "bv_m2_restored_customer_demand"
    restored.pg_start()
    try:
        evidence = restore(restored, archive, lab / "demand-keys" / (source.config["id"] + ".agekey"), target)
        assert evidence["facts"] == proof["facts"]
    finally:
        restored.pg_stop()
    activate(restored, target)
    try:
        start(restored)
        reader = signed_in(browser, restored)
        readback(reader)
        amended(reader)
        run_tests(restored, "customer-demand-history")
    finally:
        stop(restored)
    print("Customer reservations, named hold release, current count, restart and restored replay passed.", flush=True)
