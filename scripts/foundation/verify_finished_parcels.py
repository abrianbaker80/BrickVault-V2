"""Verify finished parcels, packing slips and inspected recovery in the simulator."""

from base64 import b64encode
from datetime import datetime, timedelta, timezone
from html import unescape
from decimal import Decimal
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory

from inventory_simulator import running_simulator
from order_simulator import SimulatedOrders
from publication_simulator import PublicationStore
from recovery import row_signatures
from verify_customer_demand import write
from verify_finished_comparison import BIN, CONTENTS, ITEM, LOT, PRICE, catalog, make_id, show_lot
from verify_finished_ownership import DESCRIPTION, decision, no_writes, save as save_ownership, sweep
from verify_finished_picks import (HEADERS as PICK_HEADERS, TOTE, check_stock, custody_route, finished_command,
                                  ordinary_pick, receipt_lot, request, restore_command)
from verify_finished_reservations import FIRST, SECOND, STABLE, make_listing, order_read
from verify_focused import isolated_instance
from verify_fulfillment_shipping import fetch_document, label_pdf
from verify_lot_ownership import signed_in
from verify_management_exports import download
from verify_order_discovery import scan
from verify_order_revisions import collect
from verify_pooled_offers import CURRENT
from verify_publication import simulator


LEGACY_POSTAGE_HEADERS = {**PICK_HEADERS, "X-BrickVault-Finished-Fulfillment": "3", "X-BrickVault-Finished-Buyers": "3"}
HEADERS = {**LEGACY_POSTAGE_HEADERS, "X-BrickVault-Finished-Postage": "1"}
ORDER = f"fulfillment/orders/{FIRST}"
SHIPPING = ORDER + "/shipping"
DEMAND = f"marketplace/orders/{FIRST}/customer-demand"
PARCEL = "PARCEL-FINISHED-01"
TRACKING = "TRAIN-440001"
POSTAGE_REFERENCE = "TRAINING-PARCEL"
STABLE_STOCK = (*(table for table in STABLE if table not in ("fulfillment_shipping_documents", "fulfillment_postage")),
                "fulfillment_handoff_shipping", "fulfillment_dispatch_steps", "fulfillment_dispatch_events",
                "financial_settlement_entries")


def custody(owner):
    return owner.call(custody_route(FIRST), headers=HEADERS)


def source(owner):
    page = custody(owner)
    row, = page["finished"]
    assert row["inventoryId"] == str(LOT) and row["reserved"], row
    return page, row


def submit(owner, command, *, expected=(200, 201)):
    response = owner.call(custody_route(FIRST) + "/commands", "POST", command, headers=HEADERS, expected=expected)
    if expected == (200, 201):
        assert (response["commandId"], response["kind"], response["revision"]) == (
            command["commandId"], "fulfillment-custody", command["expectedVersion"] + 1), response
        assert response["entityId"] and response["correlationId"], response
    return response


def pack(owner, parcel, *, label=PARCEL):
    page, row = source(owner)
    return dict(finished_command(page, row, "finished-pack"), pickId=row["pickId"], parcelId=parcel, parcelLabel=label)


def unpack(page, row):
    return dict(finished_command(page, row, "finished-unpack"), pickId=row["pickId"],
                parcelId=row["parcelId"], parcelLabel=row["parcelLabel"], finishedPackId=row["packId"],
                reason="Unpack this inspected finished set to its original tote")


def find_parcel(page, parcel):
    row, = [row for row in page["parcels"] if row["id"] == parcel]
    return row


def check_parcel(owner, parcel, *, version, quantity, pack_id=None):
    page, row = source(owner)
    detail = owner.call(ORDER, headers=HEADERS)
    shipping = owner.call(SHIPPING, headers=HEADERS)
    assert find_parcel(page, parcel) == find_parcel(shipping, parcel), (page, shipping)
    box = find_parcel(page, parcel)
    assert (box["label"], box["toteCode"], box["packVersion"], box["packedQuantity"]) == (PARCEL, TOTE, version, quantity), box
    finished_line, = [line for line in detail["lines"] if line["inventoryId"] == str(LOT)]
    assert finished_line["finished"] == row and shipping["finished"] == [row], (detail, shipping)
    if pack_id is not None:
        assert (row["packId"], row["parcelId"], row["parcelLabel"]) == (pack_id, parcel, PARCEL), row
    else:
        assert not {"packId", "parcelId", "parcelLabel"}.intersection(row), row
    assert row["pickId"] and row["toteCode"] == TOTE, row
    assert all(line["lotId"] != str(LOT) for line in shipping["pickLines"]), shipping
    return page, row


def make_slip(owner, parcel, *, version=None, expected=(200, 201)):
    page = owner.call(SHIPPING, headers=HEADERS)
    box = find_parcel(page, parcel)
    command = dict(commandId=make_id(), orderId=str(FIRST), kind="packing", format="Letter",
                   expectedRevision=page["revision"], parcelId=parcel,
                   expectedPackVersion=box["packVersion"] if version is None else version,
                   expectedAddressReviewId=page["addressReviewId"], expectedPickBasis=None)
    receipt = owner.call("fulfillment/documents", "POST", command, headers=HEADERS, expected=expected)
    if expected == 409:
        return None, None
    assert owner.call("fulfillment/documents", "POST", command, headers=HEADERS) == receipt
    path = ORDER + "/documents/" + receipt["entityId"] + "/print"
    body, headers = fetch_document(owner, path)
    assert headers.get_content_type() == "text/html" and "sandbox" in headers["Content-Security-Policy"]
    document, = [row for row in owner.call(SHIPPING, headers=HEADERS)["documents"] if row["id"] == receipt["entityId"]]
    assert (document["kind"], document["orderRevision"], document["packVersion"], document["parcelId"]) == (
        "packing", page["revision"], command["expectedPackVersion"], parcel), document
    assert f"Parcel {PARCEL} · version {command['expectedPackVersion']}" in body.decode("utf-8")
    return path, body


def check_slip(body, *, receipt_inventory):
    html = body.decode("utf-8")
    assert "<h1>Packing slip</h1>" in html and f"Order {FIRST}" in html, html
    rows = re.findall(r"<tr>(.*?)</tr>", html, flags=re.DOTALL)
    assert len(rows) == (3 if receipt_inventory else 2), rows
    finished, = [row for row in rows if f"lot {LOT}" in row]
    for value in (ITEM, DESCRIPTION, "Fictional train assembly", "Box included", "No instructions"):
        assert value in finished, finished
    assert "<td>—</td>" in unescape(finished) and finished.endswith("<td>1</td>"), finished
    if receipt_inventory:
        receipt, = [row for row in rows if f"lot {receipt_inventory}" in row]
        assert ITEM in receipt and receipt.endswith("<td>1</td>"), receipt


def check_packed_stock(owner, draft, costs):
    position = draft["positionId"]
    page = owner.call(f"inventory/positions?positionId={position}", headers=HEADERS)
    row, = page["finished"]["rows"]
    demand = owner.call(DEMAND, headers=HEADERS)
    claim, = [line["finished"] for line in demand["lines"] if line["inventoryId"] == str(LOT)]
    today = datetime.now(timezone.utc).date()
    report = owner.call(f"financials?from={today}&through={today}", headers=HEADERS)
    value, = [item for item in report["finishedInventory"] if item["positionId"] == position]
    for witness in (row["buyer"], claim, value):
        assert witness["toteCode"] == TOTE and witness["parcelLabel"] == PARCEL, witness
    assert value["costs"] == costs and Decimal(value["costs"][0]["knownItemMinor"]) == 300, value
    bin_state = owner.call(f"locations/{draft['locationId']}/capacity", headers=HEADERS)["bin"]
    assert bin_state["physicalQuantity"] == 0, bin_state
    detail, = [item for item in download(owner, "positions") if item["position_id"] == position]
    assert (detail["bin_units"], detail["buyer_reserved_in_bins"], detail["finished_custody_units"],
            detail["finished_tote_code"], detail["finished_parcel_label"]) == ("0", "0", "1", TOTE, PARCEL), detail
    for path in (ORDER, custody_route(FIRST), SHIPPING, DEMAND, f"inventory/positions?positionId={position}"):
        owner.call(path, headers=PICK_HEADERS, expected=426)


def postage_command(owner, parcel, row, *, existing=None):
    shipping = owner.call(SHIPPING, headers=HEADERS)
    box = find_parcel(shipping, parcel)
    witness = {key: row[key] for key in ("packId", "positionId", "eventId", "bindingId")}
    purchase = {} if existing else dict(carrier="Training Carrier", service="Tracked parcel", actualCost=4.875,
                                        purchaseReference=POSTAGE_REFERENCE, currency="USD", trackingNumber=TRACKING,
                                        labelPdf=b64encode(label_pdf()).decode())
    return dict(commandId=make_id(), orderId=str(FIRST), expectedRevision=shipping["revision"], parcelId=parcel,
                expectedPackVersion=box["packVersion"], expectedAddressReviewId=shipping["addressReviewId"],
                destinationConfirmed=True, existingPostageId=existing, finishedPacks=[witness], **purchase)


def send_postage(owner, command, *, expected=200):
    return owner.call("fulfillment/postage", "POST", command, headers=HEADERS, expected=expected)


def check_postage_witnesses(owner, command):
    witness, = command["finishedPacks"]
    send_postage(owner, {k: v for k, v in command.items() if k != "finishedPacks"}, expected=409)
    for packs in ([], [witness, witness], [witness, dict(witness, packId=make_id())]):
        send_postage(owner, dict(command, finishedPacks=packs), expected=409)
    for key in witness:
        send_postage(owner, dict(command, finishedPacks=[dict(witness, **{key: make_id()})]), expected=409)
    send_postage(owner, dict(command, expectedPackVersion=command["expectedPackVersion"] + 1), expected=409)


def check_postage_document(owner, command, receipt, purchase_id):
    assert (receipt["commandId"], receipt["entityId"], receipt["kind"]) == (
        command["commandId"], command["commandId"], "fulfillment-postage"), receipt
    docs = owner.call(SHIPPING, headers=HEADERS)["documents"]
    item, = [doc for doc in docs if doc["id"] == receipt["entityId"]]
    assert (item["kind"], item["orderRevision"], item["packVersion"], item["parcelId"], item["finishedPacks"]) == (
        "postage", command["expectedRevision"], command["expectedPackVersion"], command["parcelId"], command["finishedPacks"]), item
    assert (item["postageId"], item["purchaseReference"], item["trackingNumber"], item["labelAvailable"]) == (
        purchase_id, POSTAGE_REFERENCE, TRACKING, True), item
    assert item["carrier"] == "Training Carrier" and item["service"] == "Tracked parcel", item
    assert item["currency"] == "USD" and Decimal(str(item["actualCost"])) == Decimal("4.875"), item
    body, headers = fetch_document(owner, f"{ORDER}/documents/{item['id']}/label")
    assert headers.get_content_type() == "application/pdf" and body == label_pdf()
    return item


def only_paid_purchase(instance, parcel):
    # Re-confirmation appends a document, not another charge or an edit to the one payment.
    return instance.sql(f"SELECT to_jsonb(p)::text FROM brickvault.fulfillment_postage p WHERE parcel_id='{parcel}'")


def block_handoff(owner, parcel, document, *, cancelled=False):
    labels = owner.call(custody_route(FIRST), headers={**HEADERS, "X-BrickVault-Handoff-Labels": "1"})
    box = find_parcel(labels, parcel)
    assert box["handoffLabels"] == [] and box["handoffEventId"] is None
    handoff = request(custody(owner), "handoff", parcelId=parcel, parcelLabel=PARCEL, toteCode=TOTE,
                      postageDocumentId=document, expectedPackVersion=box["packVersion"],
                      reason="Attempt carrier handoff", evidence="Fictional carrier receipt")
    denied = submit(owner, handoff, expected=409)
    if not cancelled:
        assert denied["code"] == "finished_handoff_pending", denied


def no_recognized_shipping(owner):
    today = datetime.now(timezone.utc).date()
    rows = owner.call(f"financials?from={today}&through={today}", headers=HEADERS)["facts"]
    assert not [row for row in rows if row.get("orderId") == str(FIRST) and row["basis"] == "realized"
                and row["kind"] in ("postage", "merchandise", "cost-of-goods", "landed-cost-adjustment")], rows


def queue(owner, expected):
    page = owner.call(ORDER, headers=HEADERS)
    line, = [row for row in page["lines"] if row["inventoryId"] == str(LOT)]
    assert page["order"]["review"] and line["reason"] == expected, (page["order"], line)


def mixed_listing(instance, owner, store, port, *, unknown_roof=False, roof_currency="USD"):
    part = catalog(owner, "part", "TRAIN-PARCEL-BRACKET")
    item = catalog(owner, "set", ITEM)
    location = write(owner, "locations", 0, code=BIN, name="Fictional build shelf")["entityId"]
    project, position, offer = (make_id() for _ in range(3))
    name = "Training train assembly"
    write(owner, "build-projects", 0, id=project, name=name, priority=5, notes="", archived=False,
          workflow=dict(status="in-progress", permanentUse="resale"),
          lines=[dict(catalogId=part, catalogRevision=1, quantity=2)])
    purchases = []
    for code, cost, share, currency in (("PARCEL-FRAME", 200, "13", "USD"), ("PARCEL-ROOF", 100, "6.5", roof_currency)):
        source_bin = write(owner, "locations", 0, code=code, name="Fictional supplier bin")["entityId"]
        purchase = write(owner, "receiving/purchases", 0, reference=code, source="Fictional seller", currency=currency,
                         orderedQuantity=1, pendingChargeMinor=None)["entityId"]
        delivery = write(owner, "receiving/deliveries", 1, purchaseId=purchase, catalogId=part, quantity=1,
                         reference=code, itemCostMinor=None if unknown_roof and code == "PARCEL-ROOF" else cost)["entityId"]
        placement = write(owner, "receiving/putaway", 2, purchaseId=purchase, deliveryId=delivery, catalogId=part,
                          locationId=source_bin, confirmedLocationCode=code, quantity=1)
        hold = write(owner, "receiving/holds", placement["revision"], purchaseId=purchase, positionId=placement["entityId"],
                     locationId=source_bin, confirmedLocationCode=code, quantity=1, purpose=name,
                     reason="Reserve exact project material", project=dict(id=project, revision=1))
        write(owner, "build-projects/custody", hold["revision"], projectId=project, projectRevision=1,
              purchaseId=purchase, holdId=hold["entityId"], sourcePlacementId=placement["entityId"], sourceLocationId=source_bin,
              confirmedSourceLocationCode=code, destinationLocationId=location, confirmedDestinationLocationCode=BIN,
              quantity=1, action="checkout", inspected=False)
        purchases.append(dict(purchaseId=purchase, purchaseReference=code, materialMinor=str(cost), share=share))
    plan, = owner.call("build-projects", headers=HEADERS)["projects"]
    holds = plan["lines"][0]["holds"]
    assert len(holds) == 2 and all(h["credited"] and h["checkedOut"] for h in holds), holds
    inputs = [dict(holdId=h["holdId"], positionId=h["positionId"], purchaseId=h["purchaseId"],
                   expectedRevision=h["purchaseRevision"], locationId=location, confirmedLocationCode=BIN, quantity=1)
              for h in sorted(holds, key=lambda hold: hold["holdId"])]
    output = dict(catalogId=item, catalogRevision=1, locationId=location, confirmedLocationCode=BIN, setContents=CONTENTS)
    owner.call("build-projects/use", "POST", dict(commandId=position, projectId=project, projectRevision=1, confirmed=True,
               inputs=inputs, output=output), headers=HEADERS, expected=(200, 201))
    draft = dict(commandId=offer, positionId=position, action="create", expectedRevision=1, expectedInspectionVersion=0,
                 expectedDraftVersion=0, offerId=offer, currency="USD", unitPriceMinor=PRICE,
                 reason="Reviewed the finished set", confirmed=True, **output)
    owner.call("finished-drafts", "POST", draft, headers=HEADERS, expected=(200, 201))
    show_lot(store, description=DESCRIPTION)
    bind = decision(draft, sweep(instance, port))
    save_ownership(owner, bind, headers=HEADERS)
    linked, = owner.call(f"finished-drafts/{position}/ownership", headers=HEADERS)["rows"]
    assert linked["command"] == bind, linked
    shares = [] if unknown_roof or roof_currency != "USD" else purchases
    return draft, datetime.fromisoformat(linked["recordedAt"]), shares


def listing(instance, owner, store, port, mixed):
    if mixed:
        return mixed_listing(instance, owner, store, port)
    draft, _, bound_at = make_listing(instance, owner, store, port)
    project, = owner.call("build-projects", headers=HEADERS)["projects"]
    evidence = owner.call(f"build-projects/{project['id']}/use/{draft['positionId']}", headers=HEADERS)
    original, = evidence["command"]["inputs"]
    return draft, bound_at, [dict(purchaseId=original["purchaseId"], purchaseReference="SOURCE-COMPARE-1",
                                 materialMinor="300", share="19.5")]


def shares(owner, pack_id, *, order=FIRST, expected=200):
    return owner.call(f"fulfillment/orders/{order}/finished/{pack_id}/sale-shares", headers=HEADERS, expected=expected)


def receiving_jobs(instance):
    return instance.sql("SELECT command_id,kind FROM brickvault.jobs ORDER BY command_id").splitlines()


def check_shares(instance, owner, store, orders, page, row, purchases, *, reason="allocated"):
    tables = ("commands", "audit", "financial_settlement_entries", "financial_invoice_allocations",
              "fulfillment_events", "fulfillment_movements", "sim_customer_demand_events", "sim_marketplace_calls")
    before = row_signatures(instance, instance.database, tables)
    jobs = receiving_jobs(instance)
    requests = list(store.requests), list(orders.requests)
    result = shares(owner, row["packId"])
    assert shares(owner, row["packId"]) == result
    expected = dict(orderId=str(FIRST), orderRevision=page["orderRevision"], custodyVersion=page["version"],
                    currency="USD", merchandise="19.5", unallocated="0" if reason == "allocated" else "19.5", reason=reason)
    expected.update({key: row[key] for key in ("inventoryId", "positionId", "eventId", "bindingId", "packId", "parcelId")})
    assert {key: value for key, value in result.items() if key != "purchases"} == expected, result
    assert sorted(result["purchases"], key=lambda item: item["purchaseId"]) == sorted(
        purchases, key=lambda item: item["purchaseId"]), result
    shares(owner, row["packId"], order=SECOND, expected=409)
    assert row_signatures(instance, instance.database, tables) == before
    assert (store.requests, orders.requests) == requests
    assert receiving_jobs(instance) == jobs


def late_material_charge(instance, owner, store, orders, page, row, purchases, draft, costs):
    # A freight invoice changes the consumed roof's basis from USD 1 to USD 2.
    # Keep the accepted sale amount, buyer, packing event and material slots.
    headers = {**HEADERS, "X-BrickVault-Invoice-Components": "1", "X-BrickVault-Invoice-Allocation": "1",
               "X-BrickVault-Fulfillment-Stock": "1"}
    roof, = [p for p in purchases if p["purchaseReference"] == "PARCEL-ROOF"]
    purchase, = [p for p in owner.call(CURRENT, headers=headers)["purchases"] if p["id"] == roof["purchaseId"]]
    entry = dict(commandId=make_id(), purchaseId=roof["purchaseId"], expectedRevision=purchase["revision"],
                 currency="USD", componentKind="freight", amountMinor=100, source="Fictional roof freight",
                 effectiveDate=datetime.now(timezone.utc).date().isoformat())
    path = "receiving/invoice-components"
    before = row_signatures(instance, instance.database, ("project_consumption_inputs", "fulfillment_events",
                            "fulfillment_movements", "sim_customer_demand_events", "financial_settlement_entries"))
    receipt = owner.call(path, "POST", entry, headers=headers, expected=(200, 201))
    assert receipt == owner.call(path, "POST", entry, headers=headers)
    assert row_signatures(instance, instance.database, tuple(before)) == before
    adjusted = [dict(p, materialMinor="200", share="9.75") for p in purchases]
    check_shares(instance, owner, store, orders, page, row, adjusted)
    original, = costs
    assert original["adjustmentMinor"] == "0" and original["complete"], original
    expected = [dict(original, adjustmentMinor="100")]
    check_packed_stock(owner, draft, expected)
    return expected, entry["commandId"]


def unknown_material(instance, owner, store, simulator_port):
    draft, bound_at, purchases = mixed_listing(instance, owner, store, simulator_port, unknown_roof=True)
    orders = SimulatedOrders()
    ordered_at = max(datetime.now(timezone.utc), bound_at + timedelta(microseconds=1))
    order_read(orders, FIRST, ordered_at, 1)
    with running_simulator(orders) as order_port:
        assert scan(instance, order_port, make_id())["status"] == "complete"
        assert collect(instance, order_port, order_id=FIRST)["status"] == "accepted"
        page, row = source(owner)
        submit(owner, finished_command(page, row, "finished-pick"))
        parcel = make_id()
        packed = submit(owner, pack(owner, parcel))
        page, row = check_parcel(owner, parcel, version=packed["revision"], quantity=1, pack_id=packed["entityId"])
        check_shares(instance, owner, store, orders, page, row, purchases, reason="unknown-cost")
        today = datetime.now(timezone.utc).date()
        report = owner.call(f"financials?from={today}&through={today}", headers=HEADERS)
        unit, = [v for v in report["finishedInventory"] if v["positionId"] == draft["positionId"]]
        basis, = unit["costs"]
        assert basis["knownItemMinor"] == "200" and not basis["complete"], basis
    no_writes(store)


def exercise(instance, owner, store, simulator_port, *, mixed):
    draft, bound_at, purchases = listing(instance, owner, store, simulator_port, mixed)
    native_lot = LOT + 1 if mixed else None
    native_position = receipt_lot(instance, owner, store, simulator_port, draft, native_lot, "RECEIPT-PARCEL") if mixed else None
    ordered_at = max(datetime.now(timezone.utc), bound_at + timedelta(microseconds=1))
    orders = SimulatedOrders()
    order_read(orders, FIRST, ordered_at, 1, receipt_lot=native_lot)
    order_read(orders, SECOND, ordered_at, 1)
    with running_simulator(orders) as order_port:
        assert scan(instance, order_port, make_id())["status"] == "complete"
        for order in (FIRST, SECOND):
            assert collect(instance, order_port, order_id=order)["status"] == "accepted"
        costs = check_stock(owner, draft)
        alternative = write(owner, "locations", 0, code="PACKED-RETURN", name="Fictional alternate return bin")["entityId"]
        baseline = row_signatures(instance, instance.database, STABLE_STOCK)
        jobs = receiving_jobs(instance)
        parcel = make_id()
        if mixed:
            native = ordinary_pick(owner, FIRST, native_position, TOTE)
            picked = submit(owner, native)
            payload = {key: native[key] for key in ("inventoryId", "positionId", "itemNumber", "colorId", "condition", "quantity", "toteCode")}
            native_pack = submit(owner, request(custody(owner), "pack", pickId=picked["entityId"],
                                                parcelId=parcel, parcelLabel=PARCEL, **payload))
            assert find_parcel(custody(owner), parcel)["packVersion"] == native_pack["revision"] == 2

        page, row = source(owner)
        pick = submit(owner, finished_command(page, row, "finished-pick"))
        command = pack(owner, parcel)
        assert command["pickId"] == pick["entityId"]
        if mixed:
            submit(owner, dict(command, parcelLabel="INCORRECT-LABEL"), expected=409)
        submit(owner, dict(command, toteCode="INCORRECT-TOTE"), expected=409)
        packed = submit(owner, command)
        assert submit(owner, command) == packed
        submit(owner, dict(command, parcelLabel="CHANGED-REPLAY"), expected=409)
        submit(owner, dict(command, commandId=make_id()), expected=409)
        # The manifest uses the order custody revision of its last movement,
        # including picks before this pack and changes to the same parcel.
        version = packed["revision"]
        assert version == (4 if mixed else 2)
        quantity = 2 if mixed else 1
        page, row = check_parcel(owner, parcel, version=version, quantity=quantity, pack_id=packed["entityId"])
        check_packed_stock(owner, draft, costs)
        check_shares(instance, owner, store, orders, page, row, purchases)
        queue(owner, "finished_handoff_required")
        old_path, old_body = make_slip(owner, parcel)
        check_slip(old_body, receipt_inventory=native_lot)
        owner.call(SHIPPING, headers=LEGACY_POSTAGE_HEADERS)
        postage = postage_command(owner, parcel, row)
        assert not only_paid_purchase(instance, parcel)
        check_postage_witnesses(owner, postage)
        assert not only_paid_purchase(instance, parcel)
        paid = send_postage(owner, postage)
        purchase_id = postage["commandId"]
        assert send_postage(owner, postage) == paid
        send_postage(owner, dict(postage, trackingNumber="CHANGED-REPLAY"), expected=409)
        duplicate = send_postage(owner, dict(postage, commandId=make_id()), expected=409)
        assert duplicate["code"] == "postage_already_recorded", duplicate
        initial_doc = check_postage_document(owner, postage, paid, purchase_id)
        owner.call(SHIPPING, headers=LEGACY_POSTAGE_HEADERS, expected=426)
        saved_purchase = only_paid_purchase(instance, parcel)
        assert len(saved_purchase.splitlines()) == 1
        block_handoff(owner, parcel, paid["entityId"])
        check_packed_stock(owner, draft, costs)
        no_recognized_shipping(owner)
        submit(owner, restore_command(page, row), expected=409)
        alternate_restore = dict(restore_command(page, row), destinationLocationId=alternative, binCode="PACKED-RETURN")
        submit(owner, alternate_restore, expected=409)
        assert custody(owner) == page
        assert owner.call(f"locations/{alternative}/capacity", headers=HEADERS)["bin"]["physicalQuantity"] == 0

        unpacking = unpack(page, row)
        for witness in (dict(finishedPackId=make_id()), dict(parcelId=make_id()), dict(parcelLabel="WRONG-LABEL")):
            submit(owner, dict(unpacking, **witness), expected=409)
        unpacked = submit(owner, unpacking)
        assert submit(owner, unpacking) == unpacked
        shares(owner, packed["entityId"], expected=409)
        check_parcel(owner, parcel, version=version + 1, quantity=quantity - 1)
        owner.call(custody_route(FIRST), headers=PICK_HEADERS)
        owner.call(SHIPPING, headers=LEGACY_POSTAGE_HEADERS, expected=426)
        assert check_postage_document(owner, postage, paid, purchase_id) == initial_doc
        check_stock(owner, draft, costs, picked=True)
        make_slip(owner, parcel, version=version, expected=409)
        assert fetch_document(owner, old_path)[0] == old_body

        repacked = submit(owner, pack(owner, parcel))
        page, row = check_parcel(owner, parcel, version=version + 2, quantity=quantity, pack_id=repacked["entityId"])
        shares(owner, packed["entityId"], expected=409)
        check_shares(instance, owner, store, orders, page, row, purchases)
        make_slip(owner, parcel, version=version, expected=409)
        new_path, new_body = make_slip(owner, parcel)
        assert new_path != old_path and new_body != old_body
        check_slip(new_body, receipt_inventory=native_lot)
        reconfirm = postage_command(owner, parcel, row, existing=purchase_id)
        assert reconfirm["finishedPacks"] != postage["finishedPacks"]
        send_postage(owner, dict(reconfirm, finishedPacks=postage["finishedPacks"]), expected=409)
        send_postage(owner, dict(reconfirm, expectedPackVersion=postage["expectedPackVersion"]), expected=409)
        confirmed = send_postage(owner, reconfirm)
        assert confirmed["entityId"] != paid["entityId"] and send_postage(owner, reconfirm) == confirmed
        send_postage(owner, dict(reconfirm, finishedPacks=postage["finishedPacks"]), expected=409)
        confirmed_doc = check_postage_document(owner, reconfirm, confirmed, purchase_id)
        assert check_postage_document(owner, postage, paid, purchase_id) == initial_doc
        matching = [doc for doc in owner.call(SHIPPING, headers=HEADERS)["documents"]
                    if doc["kind"] == "postage" and doc["parcelId"] == parcel
                    and doc["packVersion"] == reconfirm["expectedPackVersion"]]
        assert matching == [confirmed_doc], matching
        assert only_paid_purchase(instance, parcel) == saved_purchase
        block_handoff(owner, parcel, confirmed["entityId"])
        no_recognized_shipping(owner)
        if mixed:
            costs, invoice = late_material_charge(instance, owner, store, orders, page, row, purchases, draft, costs)
            jobs.append(f"{invoice}|record-receiving")
        before_cancel = unpack(page, row)
        submit(owner, dict(before_cancel, finishedPackId=packed["entityId"]), expected=409)

        order_read(orders, FIRST, ordered_at, 2, status="CANCELLED", receipt_lot=native_lot)
        assert collect(instance, order_port, order_id=FIRST)["status"] == "accepted"
        queue(owner, "finished_restore_required")
        shares(owner, repacked["entityId"], expected=409)
        make_slip(owner, parcel, expected=409)
        page, row = source(owner)
        assert row["review"] and row["packId"] == repacked["entityId"], row
        send_postage(owner, postage_command(owner, parcel, row, existing=purchase_id), expected=409)
        assert send_postage(owner, reconfirm) == confirmed and send_postage(owner, postage) == paid
        assert check_postage_document(owner, reconfirm, confirmed, purchase_id) == confirmed_doc
        assert only_paid_purchase(instance, parcel) == saved_purchase
        block_handoff(owner, parcel, confirmed["entityId"], cancelled=True)
        waiting = owner.call(f"marketplace/orders/{SECOND}/customer-demand", headers=HEADERS)["lines"][0]
        assert waiting["backedQuantity"] == 0 and not waiting["finished"]["reserved"], waiting
        if mixed:
            receipt_balance, = page["balances"]
            assert receipt_balance["positionId"] == native_position and receipt_balance["state"] == "recovery", receipt_balance
        submit(owner, before_cancel, expected=409)
        submit(owner, restore_command(page, row), expected=409)
        parcel_before = find_parcel(page, parcel)
        recovered = submit(owner, unpack(page, row))
        assert recovered["revision"] > parcel_before["packVersion"]
        after, unpacked_row = check_parcel(owner, parcel, version=recovered["revision"],
                                           quantity=parcel_before["packedQuantity"] - 1)
        assert after["balances"] == page["balances"], after
        submit(owner, restore_command(after, unpacked_row))
        assert not custody(owner).get("finished")
        shares(owner, repacked["entityId"], expected=409)
        assert custody(owner)["balances"] == after["balances"]
        assert not find_parcel(custody(owner), parcel)["packedQuantity"]
        check_stock(owner, draft, costs)
        returned = owner.call(f"marketplace/orders/{SECOND}/customer-demand", headers=HEADERS)["lines"][0]
        assert returned["backedQuantity"] == 1 and returned["finished"]["reserved"], returned
        assert not returned["finished"].get("toteCode") and not returned["finished"].get("parcelLabel"), returned
        assert fetch_document(owner, new_path)[0] == new_body
        assert check_postage_document(owner, reconfirm, confirmed, purchase_id) == confirmed_doc
        documents = [doc for doc in owner.call(SHIPPING, headers=HEADERS)["documents"]
                     if doc["kind"] == "postage" and doc["parcelId"] == parcel]
        assert len(documents) == 2 and {doc["id"] for doc in documents} == {paid["entityId"], confirmed["entityId"]}, documents
        assert only_paid_purchase(instance, parcel) == saved_purchase
        no_recognized_shipping(owner)
    assert row_signatures(instance, instance.database, STABLE_STOCK) == baseline
    assert receiving_jobs(instance) == sorted(jobs)
    assert all(method == "GET" and peer == "127.0.0.1" for method, _, peer in orders.requests)
    no_writes(store)


def qualify_finished_parcels(lab, port, browser):
    for mixed in (False, True):
        store = PublicationStore()
        name = "finished-parcel-mixed" if mixed else "finished-parcel"
        with simulator(store) as simulator_port, isolated_instance(lab, name, port) as instance:
            exercise(instance, signed_in(browser, instance), store, simulator_port, mixed=mixed)
    store = PublicationStore()
    with simulator(store) as simulator_port, isolated_instance(lab, "finished-parcel-unknown", port) as instance:
        unknown_material(instance, signed_in(browser, instance), store, simulator_port)
    print("Verified finished parcels, packing evidence, late and unknown costs, sale shares and inspected recovery.")


if __name__ == "__main__":
    from instance import probe_listener
    from verify import Browser
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "migration"))
    from rehearsal import local_port

    with TemporaryDirectory(prefix="bv-finished-parcels-") as root:
        qualify_finished_parcels(Path(root), local_port(probe_listener), Browser)
