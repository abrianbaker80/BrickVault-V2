"""Exercise finished picks and inspected undo through an isolated simulator release."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from inventory_simulator import provider_lot, running_simulator
from order_simulator import SimulatedOrders, order_documents
from publication_simulator import PublicationStore
from verify_customer_demand import write
from verify_finished_comparison import BIN, CONTENTS, ITEM, LOT, PRICE, make_id, receive
from verify_finished_ownership import DESCRIPTION, no_writes, sweep
from verify_finished_reservations import (FIRST, SECOND, FULFILLMENT_HEADERS, make_listing,
                                          order_read, stock_facts)
from verify_focused import isolated_instance
from verify_lot_ownership import LOTS, command as bind_command, signed_in
from verify_management_exports import download
from verify_order_discovery import scan
from verify_order_revisions import collect
from verify_publication import simulator


HEADERS = {**FULFILLMENT_HEADERS, "X-BV-Location-Contract": "2", "X-BV-Storage-Rules": "1",
           "X-BrickVault-Finished-Fulfillment": "2", "X-BrickVault-Finished-Buyers": "2"}
RETURN_BINS_HEADERS = {**HEADERS, "X-BrickVault-Finished-Fulfillment": "3", "X-BrickVault-Finished-Return-Bins": "1"}
REVIEW_HEADERS = {**RETURN_BINS_HEADERS, "X-BrickVault-Finished-Return-Review": "1"}
THIRD = 71003
TOTE = "PICK-TRAIN-01"


def custody_route(order):
    return f"fulfillment/orders/{order}/custody"


def custody(owner, order):
    return owner.call(custody_route(order), headers=HEADERS)


def demand(owner, order):
    page = owner.call(f"marketplace/orders/{order}/customer-demand", headers=HEADERS)
    row, = [row for row in page["lines"] if row["inventoryId"] == str(LOT)]
    return row


def finished_source(owner, order, draft, binding, *, reserved=True, pick=None, review=False,
                    inspection_required=False, bin_code=BIN):
    page = custody(owner, order)
    row, = page["finished"]
    line = demand(owner, order)
    assert (row["inventoryId"], row["positionId"], row["locationId"], row["binCode"], row["bindingId"],
            row["eventId"], row["reserved"], row["review"]) == (
        str(LOT), draft["positionId"], draft["locationId"], bin_code, binding, line["eventId"], reserved, review), row
    assert row["catalog"]["id"] == draft["catalogId"] and row["catalog"]["revision"] == draft["catalogRevision"], row
    assert row["setContents"] == CONTENTS and row["inspectionRequired"] is inspection_required, row
    assert row.get("pickId") == pick and row.get("toteCode") == (TOTE if pick else None), row
    assert line["backedQuantity"] == int(reserved) and line["positions"] == [], line
    assert line["finished"].get("toteCode") == row.get("toteCode"), line
    assert all(source["positionId"] != draft["positionId"] for source in page["sources"]), page
    return page, row


def request(page, action, **fields):
    return dict(commandId=make_id(), action=action, expectedOrderRevision=page["orderRevision"],
                expectedVersion=page["version"], **fields)


def finished_command(page, source, action, *, tote=TOTE):
    catalog = source["catalog"]
    color = {} if catalog.get("colorId") is None else dict(colorId=catalog["colorId"])
    return request(page, action, inventoryId=source["inventoryId"], positionId=source["positionId"], toteCode=tote,
                   binCode=source["binCode"], itemNumber=catalog["itemNumber"], condition="U", quantity=1,
                   finishedEventId=source["eventId"], finishedBindingId=source["bindingId"],
                   finishedSetContents=source["setContents"], **color)


def restore_command(page, source):
    return dict(finished_command(page, source, "finished-restore"), pickId=source["pickId"], inspection="sellable",
                reason="Return to the verified source shelf", evidence="Inspected the exact set, box and condition")


def save(owner, order, command, *, expected=(200, 201), headers=HEADERS):
    receipt = owner.call(custody_route(order) + "/commands", "POST", command, headers=headers, expected=expected)
    if expected == (200, 201):
        assert (receipt["commandId"], receipt["kind"], receipt["revision"]) == (
            command["commandId"], "fulfillment-custody", command["expectedVersion"] + 1), receipt
        assert receipt["entityId"] and receipt["correlationId"], receipt
    return receipt


def check_stock(owner, draft, original_costs=None, *, picked=False):
    position = draft["positionId"]
    capacity = owner.call(f"locations/{draft['locationId']}/capacity", headers=HEADERS)["bin"]
    assert capacity["physicalQuantity"] == int(not picked), capacity
    stock_page = owner.call(f"inventory/positions?positionId={position}", headers=HEADERS)
    row, = stock_page["finished"]["rows"]
    assert row["positionId"] == position and row["buyer"].get("toteCode") == (TOTE if picked else None), row
    today = datetime.now(timezone.utc).date()
    report = owner.call(f"financials?from={today}&through={today}", headers=HEADERS)
    value, = [row for row in report["finishedInventory"] if row["positionId"] == position]
    assert value.get("toteCode") == (TOTE if picked else None), value
    assert len(value["costs"]) == 1 and Decimal(value["costs"][0]["knownItemMinor"]) == 300, value
    if original_costs is not None:
        assert value["costs"] == original_costs, value
    csv_row, = [r for r in download(owner, "positions") if r["position_id"] == position]
    assert (csv_row["bin_units"], csv_row["buyer_reserved_in_bins"]) == (str(int(not picked)),) * 2, csv_row
    assert int(csv_row["finished_custody_units"] or "0") == int(picked), csv_row
    assert csv_row["finished_tote_code"] == (TOTE if picked else ""), csv_row
    assert Decimal(csv_row["known_item_basis_minor"]) == 300, csv_row
    return value["costs"]


def receipt_lot(instance, owner, store, port, draft, lot, bin_code):
    _, purchase, placement = receive(owner, draft["catalogId"], bin_code, setContents=CONTENTS)
    offer = write(owner, "receiving/offers", placement["revision"], purchaseId=purchase,
                  catalogId=draft["catalogId"], currency="USD", unitPriceMinor=PRICE,
                  backing=[dict(placementId=placement["entityId"], quantity=1)], setContents=CONTENTS)["entityId"]
    with store.lock:
        store.lots[lot] = dict(provider_lot(lot, ITEM, "Training set", DESCRIPTION, 1, "19.5000", "Y"), provider_scope="Y")
    sweep(instance, port)
    choice = owner.call(f"{LOTS}?inventoryId={lot}&offerId={offer}", headers=HEADERS)
    owner.call(LOTS + "/bind", "POST", bind_command(choice, offer, CONTENTS), headers=HEADERS, expected=(200, 201))
    return placement["entityId"]


def ordinary_pick(owner, order, placement, tote):
    page = custody(owner, order)
    row, = [row for row in page["sources"] if row["positionId"] == placement]
    return request(page, "pick", toteCode=tote, quantity=1, **{
        key: row[key] for key in ("inventoryId", "positionId", "binCode", "itemNumber", "colorId", "condition")})


def queue_line(owner, order, reason):
    detail = owner.call(f"fulfillment/orders/{order}", headers=HEADERS)
    row, = [row for row in detail["lines"] if row["inventoryId"] == str(LOT)]
    assert detail["order"]["review"] and detail["order"]["nextAction"] not in ("pack", "handoff", "dispatch", "closed"), detail
    assert row["reason"] == reason, row


def verify_full_bin(owner, draft, binding):
    # The original space can be filled by someone else while the build is out.
    page, source = finished_source(owner, FIRST, draft, binding)
    receipt = save(owner, FIRST, finished_command(page, source, "finished-pick"))
    page, source = finished_source(owner, FIRST, draft, binding, pick=receipt["entityId"])
    undo = restore_command(page, source)
    location = draft["locationId"]

    def limit(pieces):
        before = owner.call(f"locations/{location}/capacity", headers=HEADERS)["bin"]
        write(owner, "locations/capacities", before["location"]["revision"],
              locationId=location, pieceLimit=pieces, reason="Fictional shelf capacity")

    def archive(units, expected):
        before = owner.call(f"locations/{location}/capacity", headers=HEADERS)["bin"]
        command = dict(commandId=make_id(), locationId=location, expectedRevision=before["location"]["revision"],
                       confirmedLabel=BIN, reason="Retire the fictional shelf",
                       expectedPhysicalQuantity=units, expectedPositionCount=units)
        return owner.call("locations/archives", "POST", command, headers=HEADERS, expected=expected)

    assert archive(0, 409)["code"] == "finished_return_bin_required"
    limit(1)
    purchase = write(owner, "receiving/purchases", 0, reference="SHELF-FILL", source="Fictional supplier",
                     currency="USD", orderedQuantity=1, pendingChargeMinor=None)["entityId"]
    delivery = write(owner, "receiving/deliveries", 1, purchaseId=purchase, catalogId=draft["catalogId"],
                     quantity=1, reference="SHELF-FILL", itemCostMinor=300, setContents=CONTENTS)["entityId"]
    write(owner, "receiving/putaway", 2, purchaseId=purchase, deliveryId=delivery, catalogId=draft["catalogId"],
          locationId=location, confirmedLocationCode=BIN, quantity=1, setContents=CONTENTS)
    denied = save(owner, FIRST, undo, expected=409)
    assert denied["code"] == "location_capacity_exceeded", denied
    assert denied["capacity"] == dict(locationId=location, pieceLimit=1, physicalQuantity=1,
                                       remainingQuantity=0, requestedNetQuantity=1), denied
    unchanged, _ = finished_source(owner, FIRST, draft, binding, pick=receipt["entityId"])
    assert unchanged["version"] == page["version"]
    limit(2)
    owner.call("storage-rules/items", "POST", dict(commandId=make_id(), expectedVersion=0,
               catalogId=draft["catalogId"], catalogRevision=1, lengthMm=10, widthMm=10, heightMm=10,
               loosePercent=65, stackedPercent=65, keepUpright=False), headers=HEADERS)

    def measure(size, version):
        before = owner.call(f"locations/{location}/capacity", headers=HEADERS)["bin"]
        owner.call("storage-rules/bins", "POST", dict(commandId=make_id(), expectedVersion=version,
                   locationId=location, locationRevision=before["location"]["revision"], cabinet="BUILD",
                   drawer=1, slot=1, sortOrder=0, storageType="set", condition="any", mixParts=None,
                   mixColors=None, mixConditions=None, separateSpace=False, skuLimit=None,
                   lengthMm=size, widthMm=size, heightMm=size), headers=HEADERS)

    measure(14, 0)
    # A new display name must not change the physical identity or invalidate
    # the pick. A different item must never inherit the original reservation.
    change = dict(commandId=make_id(), expectedRevision=1, id=draft["catalogId"], itemType="set",
                  itemNumber=ITEM, name="Renamed training train", variant=None, colorId=None,
                  colorState="not-applicable", condition="used", completeness="complete",
                  source="Training catalog", license="operator-owned", mapping="confirmed")
    denied = owner.call("catalog", "POST", dict(change, itemNumber="TRAIN-DIFFERENT-1"), headers=HEADERS, expected=409)
    assert denied["code"] == "finished_return_catalog_required", denied
    owner.call("catalog", "POST", change, headers=HEADERS, expected=(200, 201))
    denied = save(owner, FIRST, restore_command(page, source), expected=409)
    assert denied["code"] == "storage_fit_conflict", denied
    measure(30, 1)
    save(owner, FIRST, restore_command(page, source))
    assert owner.call(f"locations/{location}/capacity", headers=HEADERS)["bin"]["physicalQuantity"] == 2
    archive(2, (200, 201))
    page, source = finished_source(owner, FIRST, draft, binding)
    denied = save(owner, FIRST, finished_command(page, source, "finished-pick"), expected=409)
    assert denied["code"] == "fulfillment_blocked", denied


def verify_mixed(instance, owner, store, port):
    draft, binding, _ = make_listing(instance, owner, store, port)
    shared_lot, other_lot = LOT + 1, LOT + 2
    shared_position = receipt_lot(instance, owner, store, port, draft, shared_lot, "RECEIPT-SHARED")
    other_position = receipt_lot(instance, owner, store, port, draft, other_lot, "RECEIPT-OTHER")
    ordered_at = datetime.now(timezone.utc)
    orders = SimulatedOrders()
    order_read(orders, FIRST, ordered_at, 1, receipt_lot=shared_lot)
    header, items = order_documents(SECOND)
    line = items["data"][0][0]
    line.update(inventory_id=other_lot, description=DESCRIPTION, unit_price="19.5000")
    line["item"]["no"] = ITEM
    items["data"] = [[line]]
    header["data"].update(date_ordered=ordered_at.isoformat(), status="PAID", total_count=1, unique_count=1)
    for document in (header, items):
        document["meta"]["simulator_batch_count"] = 1
    orders.set_documents(SECOND, header, items)
    with running_simulator(orders) as order_port:
        assert scan(instance, order_port, make_id())["status"] == "complete"
        for order in (FIRST, SECOND):
            assert collect(instance, order_port, order_id=order)["status"] == "accepted"

    baseline = stock_facts(instance)
    page, source = finished_source(owner, FIRST, draft, binding)
    original_costs = check_stock(owner, draft)
    owner.call(custody_route(FIRST), headers=FULFILLMENT_HEADERS)
    pick = finished_command(page, source, "finished-pick")
    for changes in (dict(binCode="WRONG-BIN"), dict(finishedEventId=make_id()), dict(finishedBindingId=make_id()),
                    dict(finishedSetContents=dict(includesBox=False, includesInstructions=False))):
        save(owner, FIRST, dict(pick, **changes), expected=409)
    owner.call(custody_route(FIRST) + "/commands", "POST", pick, headers=FULFILLMENT_HEADERS, expected=426)
    received = save(owner, FIRST, pick)
    assert save(owner, FIRST, pick) == received
    save(owner, FIRST, dict(pick, toteCode="CHANGED-TOTE"), expected=409)
    save(owner, FIRST, dict(pick, commandId=make_id()), expected=409)
    pick_id = received["entityId"]
    finished_source(owner, FIRST, draft, binding, pick=pick_id)
    for path in (custody_route(FIRST), f"fulfillment/orders/{FIRST}", f"fulfillment/orders/{FIRST}/shipping",
                 f"marketplace/orders/{FIRST}/customer-demand", f"inventory/positions?positionId={draft['positionId']}"):
        owner.call(path, headers=FULFILLMENT_HEADERS, expected=426)
    queue_line(owner, FIRST, "finished_pack_required")
    check_stock(owner, draft, original_costs, picked=True)
    for blocked in (TOTE, TOTE.lower()):
        save(owner, SECOND, ordinary_pick(owner, SECOND, other_position, blocked), expected=409)
    save(owner, FIRST, ordinary_pick(owner, FIRST, shared_position, "EMPTY-TOTE"), expected=409)
    save(owner, FIRST, ordinary_pick(owner, FIRST, shared_position, TOTE))

    missing = dict(commandId=make_id(), positionId=draft["positionId"], locationId=draft["locationId"],
                   confirmedLocationCode=BIN, expectedRevision=1, expectedInspectionVersion=0, countedQuantity=0,
                   assessment="missing", reason="Attempt an ordinary in-bin inspection", closeReview=False)
    owner.call("finished-inspections", "POST", missing, headers=HEADERS, expected=409)
    page, source = finished_source(owner, FIRST, draft, binding, pick=pick_id)
    undo = restore_command(page, source)
    for changes in (dict(pickId=make_id()), dict(toteCode="OTHER-TOTE"), dict(binCode="WRONG-BIN"),
                    dict(finishedSetContents=dict(includesBox=True, includesInstructions=True))):
        save(owner, FIRST, dict(undo, **changes), expected=409)
    undone = save(owner, FIRST, undo)
    assert save(owner, FIRST, undo) == undone
    save(owner, FIRST, dict(undo, evidence="Different evidence for the same command"), expected=409)
    check_stock(owner, draft, original_costs)
    page, source = finished_source(owner, FIRST, draft, binding)
    save(owner, FIRST, finished_command(page, source, "finished-pick", tote="EMPTY-TOTE"), expected=409)
    repicked = save(owner, FIRST, finished_command(page, source, "finished-pick"))
    page, source = finished_source(owner, FIRST, draft, binding, pick=repicked["entityId"])
    save(owner, FIRST, restore_command(page, source))
    assert stock_facts(instance) == baseline
    verify_full_bin(owner, draft, binding)
    assert all(method == "GET" and peer == "127.0.0.1" for method, _, peer in orders.requests)
    no_writes(store)


def return_targets(owner, catalog):
    def create(code):
        return write(owner, "locations", 0, code=code, name="Fictional return shelf")["entityId"], code

    ready = create("RETURN-READY")
    full = create("RETURN-FULL")
    archived = create("RETURN-ARCHIVED")
    location, code = full
    capacity = owner.call(f"locations/{location}/capacity", headers=HEADERS)["bin"]
    write(owner, "locations/capacities", capacity["location"]["revision"], locationId=location, pieceLimit=1,
          reason="Fictional shelf can hold one set")
    purchase = write(owner, "receiving/purchases", 0, reference="FULL-RETURN-SHELF", source="Fictional seller",
                     currency="USD", orderedQuantity=1, pendingChargeMinor=None)["entityId"]
    delivery = write(owner, "receiving/deliveries", 1, purchaseId=purchase, catalogId=catalog, quantity=1,
                     reference="FULL-RETURN-SHELF", itemCostMinor=300, setContents=CONTENTS)["entityId"]
    write(owner, "receiving/putaway", 2, purchaseId=purchase, deliveryId=delivery, catalogId=catalog,
          locationId=location, confirmedLocationCode=code, quantity=1, setContents=CONTENTS)
    location, code = archived
    registry = owner.call(f"locations/{location}/capacity", headers=HEADERS)["bin"]
    write(owner, "locations/archives", registry["location"]["revision"], locationId=location, confirmedLabel=code,
          reason="Fictional retired return shelf", expectedPhysicalQuantity=0, expectedPositionCount=0)
    return ready, full, archived


def check_return_history(owner, order, label, alternate=None):
    previous = {**HEADERS, "X-BrickVault-Finished-Fulfillment": "3"}
    legacy = owner.call(custody_route(order), headers=previous)
    page = owner.call(custody_route(order), headers={**previous, "X-BrickVault-Finished-Return-Bins": "1"})
    assert "finishedReturnBins" not in legacy and page["finishedReturnBins"] is True
    history, current = legacy["events"], page["events"]
    event, = [row for row in current if row["action"] == "finished-restore"]
    assert event.pop("binCode") == label
    if alternate is None:
        assert "destinationLocationId" not in event
    else:
        assert event.pop("destinationLocationId") == alternate
    assert history == current, history
    return event["id"]


def alternate_return(owner, order, page, source, draft, binding, ready, full, archived):
    position = draft["positionId"]
    history_path = f"finished-transfers/{position}"
    before = owner.call(history_path, headers=HEADERS)
    destination, label = ready
    # With a one-result cap the original bin must not consume the only
    # suggestion. The archived bin and full bin are independently ineligible.
    path = (f"receiving/intake/add-part/bins?catalogId={draft['catalogId']}&catalogRevision={draft['catalogRevision']}"
            f"&quantity=1&includeFit=true&limit=1&excludeLocationId={draft['locationId']}")
    candidate, = owner.call(path, headers=HEADERS)["bins"]
    assert candidate["location"]["id"] == destination and candidate["fit"]["allowed"], candidate
    assert custody(owner, order) == page
    undo = dict(restore_command(page, source), destinationLocationId=destination, binCode=label)
    save(owner, order, dict(undo, binCode=BIN), expected=409)
    denied = save(owner, order, dict(undo, destinationLocationId=full[0], binCode=full[1]), expected=409)
    assert denied["code"] == "location_capacity_exceeded" and denied["capacity"]["locationId"] == full[0], denied
    save(owner, order, dict(undo, destinationLocationId=archived[0], binCode=archived[1]), expected=409)
    current, retained = finished_source(owner, order, draft, binding, pick=source["pickId"], review=True)
    assert current["version"] == page["version"] and retained == source, current
    assert owner.call(history_path, headers=HEADERS) == before
    check_stock(owner, draft, picked=True)
    assert owner.call(f"locations/{destination}/capacity", headers=HEADERS)["bin"]["physicalQuantity"] == 0

    saved = save(owner, order, undo)
    assert save(owner, order, undo) == saved
    save(owner, order, dict(undo, binCode="CHANGED-REPLAY"), expected=409)
    after = owner.call(history_path, headers=HEADERS)
    movement, *earlier = after["rows"]
    assert earlier == before["rows"] and after["revision"] == before["revision"] + 1, after
    assert movement["revision"] == after["revision"] and movement["commandId"] == undo["commandId"], movement
    assert (movement["sourceLocationId"], movement["sourceLocationCode"], movement["destinationLocationId"],
            movement["destinationLocationCode"]) == (draft["locationId"], BIN, destination, label), movement
    assert after["locationId"] == destination
    assert check_return_history(owner, order, label, destination) == saved["entityId"]
    assert owner.call(f"locations/{draft['locationId']}/capacity", headers=HEADERS)["bin"]["physicalQuantity"] == 0
    ordinary = dict(commandId=make_id(), positionId=position, expectedRevision=after["revision"],
                    sourceLocationId=destination, confirmedSourceLocationCode=label,
                    destinationLocationId=draft["locationId"], confirmedDestinationLocationCode=BIN,
                    reason="Attempt an ordinary move of the still-reserved set")
    owner.call("finished-transfers", "POST", ordinary, headers=HEADERS, expected=409)
    assert owner.call(history_path, headers=HEADERS) == after
    return dict(draft, locationId=destination), label


def verify_reassignment(instance, owner, store, port):
    draft, binding, bound_at = make_listing(instance, owner, store, port)
    ready, full, archived = return_targets(owner, draft["catalogId"])
    current_bin = BIN
    ordered_at = max(datetime.now(timezone.utc), bound_at + timedelta(microseconds=1))
    times = {FIRST: ordered_at, SECOND: ordered_at + timedelta(microseconds=1), THIRD: ordered_at + timedelta(microseconds=2)}
    orders = SimulatedOrders()
    for order, timestamp in times.items():
        orders.record(order, filed=False)
        order_read(orders, order, timestamp, 1)
    with running_simulator(orders) as order_port:
        assert scan(instance, order_port, make_id())["status"] == "complete"
        # Buyer-demand FIFO favors the first accepted waiter, not the lower order ID.
        for order in (FIRST, THIRD, SECOND):
            assert collect(instance, order_port, order_id=order)["status"] == "accepted"
        baseline = stock_facts(instance)
        for order, next_order in ((FIRST, THIRD), (THIRD, SECOND)):
            page, source = finished_source(owner, order, draft, binding, bin_code=current_bin)
            pick = finished_command(page, source, "finished-pick")
            if order == THIRD:
                save(owner, order, dict(pick, binCode=BIN), expected=409)
            receipt = save(owner, order, pick)
            page, source = finished_source(owner, order, draft, binding, pick=receipt["entityId"], bin_code=current_bin)
            stale = restore_command(page, source)
            if order == FIRST:
                order_read(orders, order, times[order], 2, status="CANCELLED")
            else:
                header, items = order_documents(order)
                header["data"].update(date_ordered=times[order].isoformat(), status="PAID", total_count=0, unique_count=0)
                items["data"] = []
                for document in (header, items):
                    document["meta"].update(simulator_revision=2, simulator_batch_count=0)
                orders.set_documents(order, header, items)
            assert collect(instance, order_port, order_id=order)["status"] == "accepted"
            queue_line(owner, order, "finished_restore_required")
            page, source = finished_source(owner, order, draft, binding, pick=receipt["entityId"],
                                           review=True, bin_code=current_bin)
            finished_source(owner, next_order, draft, binding, reserved=False, bin_code=current_bin)
            save(owner, order, stale, expected=409)
            if order == FIRST:
                draft, current_bin = alternate_return(owner, order, page, source, draft, binding, ready, full, archived)
            else:
                saved = save(owner, order, restore_command(page, source))
                assert check_return_history(owner, order, current_bin) == saved["entityId"]
            assert not custody(owner, order).get("finished")
            finished_source(owner, next_order, draft, binding, bin_code=current_bin)
            check_stock(owner, draft)
            if order == FIRST:
                finished_source(owner, SECOND, draft, binding, reserved=False, bin_code=current_bin)
        assert stock_facts(instance) == baseline
        final = owner.call(f"finished-transfers/{draft['positionId']}", headers=HEADERS)
        assert final["revision"] == 2 and len(final["rows"]) == 1 and final["locationId"] == ready[0], final
    assert all(method == "GET" and peer == "127.0.0.1" for method, _, peer in orders.requests)
    no_writes(store)


def verify_return_review(instance, owner, store, port, *, alternate):
    draft, binding, bound_at = make_listing(instance, owner, store, port)
    origin, position = draft["locationId"], draft["positionId"]
    label = "REVIEW-RETURNS" if alternate else BIN
    destination = (write(owner, "locations", 0, code=label, name="Fictional return review shelf")["entityId"]
                   if alternate else origin)
    stock_revision = 2 if alternate else 1
    observed = dict(includesBox=False, includesInstructions=False) if alternate else CONTENTS
    expected_assessment = "match" if alternate else "damaged"
    order_date = max(datetime.now(timezone.utc), bound_at + timedelta(microseconds=1))
    orders = SimulatedOrders()
    for order in (FIRST, SECOND):
        order_read(orders, order, order_date, 1)

    def assert_still_reserved():
        stock_page = owner.call(f"inventory/positions?positionId={position}", headers=REVIEW_HEADERS)
        row, = stock_page["finished"]["rows"]
        held = demand(owner, FIRST)
        assert (row["locationId"], row["binCode"], row["buyer"]["orderId"], row["inspection"]["reviewRequired"]) == (
            destination, label, str(FIRST), True), row
        assert not row["buyer"].get("toteCode") and row["buyer"]["review"], row
        assert (held["backedQuantity"], held["bindingId"], held["status"]) == (1, binding, "review"), held
        assert held["reason"] == "finished_inspection_required", held
        queue_line(owner, FIRST, "finished_inspection_required")
        assert demand(owner, SECOND)["backedQuantity"] == 0

    with running_simulator(orders) as order_port:
        assert scan(instance, order_port, make_id())["status"] == "complete"
        for order in (FIRST, SECOND):
            assert collect(instance, order_port, order_id=order)["status"] == "accepted"
        costs = check_stock(owner, draft)
        baseline, _ = stock_facts(instance)
        page, source = finished_source(owner, FIRST, draft, binding)
        picked = save(owner, FIRST, finished_command(page, source, "finished-pick"))
        cancelled_request = make_id()
        if alternate:
            order_read(orders, FIRST, order_date, 2, status="CANCELLED")
            cancelled = collect(instance, order_port, cancelled_request, order_id=FIRST)
            assert cancelled["status"] == "accepted", cancelled
        page, source = finished_source(owner, FIRST, draft, binding, pick=picked["entityId"], review=alternate)
        base = restore_command(page, source)
        if alternate:
            assert demand(owner, FIRST)["reason"] == "finished_restore_required"
            queue_line(owner, FIRST, "finished_restore_required")
            base.update(destinationLocationId=destination, binCode=label)
        returning = dict(base, inspection="quarantine", condition="U" if alternate else "damaged", finishedSetContents=observed,
                         reason="Send the identified finished set for review", evidence="Witnessed the condition and actual set contents")
        save(owner, FIRST, returning, headers=RETURN_BINS_HEADERS, expected=426)
        save(owner, FIRST, dict(returning, condition="unverified"), headers=REVIEW_HEADERS, expected=(400, 409))
        save(owner, FIRST, dict(returning, condition="U", finishedSetContents=CONTENTS), headers=REVIEW_HEADERS, expected=(400, 409))
        save(owner, FIRST, dict(returning, inspection="sellable"), headers=REVIEW_HEADERS, expected=(400, 409))
        inspections = f"finished-inspections/{position}"
        assert not owner.call(inspections, headers=REVIEW_HEADERS)["rows"]
        assert custody(owner, FIRST)["version"] == page["version"]
        check_stock(owner, draft, costs, picked=True)

        saved = save(owner, FIRST, returning, headers=REVIEW_HEADERS)
        assert save(owner, FIRST, returning, headers=REVIEW_HEADERS) == saved
        changed = dict(returning, evidence="Changed observation on a committed return")
        assert save(owner, FIRST, changed, headers=REVIEW_HEADERS, expected=409)["code"] == "command_mismatch"
        history = owner.call(custody_route(FIRST), headers=REVIEW_HEADERS)
        assert history["finishedReturnReview"] is True and not history["costs"], history
        event, = [row for row in history["events"] if row["action"] == "finished-restore"]
        assert event["id"] == saved["entityId"] and event["binCode"] == label and event["finishedObservedContents"] == observed, event
        assert event.get("destinationLocationId") == (destination if alternate else None), event
        inspection_history = owner.call(inspections, headers=REVIEW_HEADERS)
        linked, = inspection_history["rows"]
        assert inspection_history["reviewRequired"] is True and inspection_history["revision"] == stock_revision, inspection_history
        assert (linked["commandId"], linked["locationId"], linked["stockRevision"], linked["version"],
                linked["countedQuantity"], linked["assessment"], linked["reviewRequired"]) == (
            event["finishedReviewId"], destination, stock_revision, 1, 1, expected_assessment, True), linked
        assert linked.get("observedContents") == (observed if alternate else None), linked
        assert instance.sql(f"SELECT command_id FROM brickvault.project_output_inspections WHERE position_id='{position}'") == linked["commandId"]
        placed = dict(draft, locationId=destination)
        check_stock(owner, placed, costs)
        assert_still_reserved()
        if alternate:
            assert owner.call(f"locations/{origin}/capacity", headers=HEADERS)["bin"]["physicalQuantity"] == 0
        page, source = finished_source(owner, FIRST, placed, binding, review=True, inspection_required=True, bin_code=label)
        save(owner, FIRST, finished_command(page, source, "finished-pick"), headers=REVIEW_HEADERS, expected=409)

        if not alternate:
            order_read(orders, FIRST, order_date, 2, status="CANCELLED")
            cancelled = collect(instance, order_port, cancelled_request, order_id=FIRST)
            assert cancelled["status"] == "accepted", cancelled
        assert_still_reserved()
        assert collect(instance, order_port, order_id=FIRST)["status"] == "unchanged"
        assert collect(instance, order_port, order_id=SECOND)["status"] == "unchanged"
        assert_still_reserved()

        recheck = dict(commandId=make_id(), positionId=position, locationId=destination, confirmedLocationCode=label,
                       expectedRevision=stock_revision, expectedInspectionVersion=1, countedQuantity=1,
                       assessment="match", observedContents=CONTENTS, reason="Rechecked the exact set", closeReview=False)
        wrong_contents = dict(includesBox=True, includesInstructions=True)
        owner.call("finished-inspections", "POST", dict(recheck, observedContents=wrong_contents, closeReview=True),
                   headers=REVIEW_HEADERS, expected=409)
        owner.call("finished-inspections", "POST", recheck, headers=REVIEW_HEADERS, expected=(200, 201))
        assert_still_reserved()
        closing = dict(recheck, commandId=make_id(), expectedInspectionVersion=2, closeReview=True)
        owner.call("finished-inspections", "POST", closing, headers=REVIEW_HEADERS, expected=(200, 201))
        assert owner.call(inspections, headers=REVIEW_HEADERS)["reviewRequired"] is False
        assert demand(owner, FIRST)["reason"] == "finished_order_recheck_required"
        queue_line(owner, FIRST, "finished_order_recheck_required")
        assert collect(instance, order_port, cancelled_request, order_id=FIRST) == cancelled
        assert demand(owner, SECOND)["backedQuantity"] == 0
        assert collect(instance, order_port, order_id=FIRST)["status"] == "unchanged"
        assert collect(instance, order_port, order_id=SECOND)["status"] == "unchanged"
        assert not demand(owner, FIRST)["backedQuantity"]
        page, source = finished_source(owner, SECOND, placed, binding, bin_code=label)
        check_stock(owner, placed, costs)
        successor = save(owner, SECOND, finished_command(page, source, "finished-pick"), headers=REVIEW_HEADERS)
        finished_source(owner, SECOND, placed, binding, pick=successor["entityId"], bin_code=label)
        assert stock_facts(instance)[0] == baseline
    assert all(method == "GET" and peer == "127.0.0.1" for method, _, peer in orders.requests)
    no_writes(store)


def verify_damaged_return(instance, owner, store, port):
    verify_return_review(instance, owner, store, port, alternate=False)


def verify_contents_return(instance, owner, store, port):
    verify_return_review(instance, owner, store, port, alternate=True)


def qualify_finished_picks(lab, port, browser):
    for name, exercise in (("finished-mixed-pick", verify_mixed), ("finished-pick-reassign", verify_reassignment),
                           ("finished-return-damage", verify_damaged_return), ("finished-return-contents", verify_contents_return)):
        store = PublicationStore()
        with simulator(store) as simulator_port, isolated_instance(lab, name, port) as instance:
            exercise(instance, signed_in(browser, instance), store, simulator_port)
    print("Verified finished picks, tote conflicts, inspected returns, blocking reviews and queued buyers in the simulator.")


if __name__ == "__main__":
    from instance import probe_listener
    from verify import Browser
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "migration"))
    from rehearsal import local_port

    with TemporaryDirectory(prefix="bv-finished-picks-") as root:
        qualify_finished_picks(Path(root), local_port(probe_listener), Browser)
