"""Qualify historical monetary precision via signed-in receiving, fulfillment and exports."""

import json
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from verify_customer_demand import seed_catalog, write
from verify_financial_reports import ORDER, day, import_order, record_postage, report
from verify_focused import isolated_instance
from verify_lot_ownership import signed_in
from verify_management_exports import download
from verify_part_outs import output, source_fields
from verify_pooled_offers import CAPABILITIES, CURRENT, FULL_SET


M5 = {**CAPABILITIES, "X-BrickVault-Invoice-Components": "1",
      "X-BrickVault-Fulfillment-Stock": "1"}
ALLOCATION = {**M5, "X-BrickVault-Invoice-Allocation": "1"}
PRECISION = {**ALLOCATION, "X-BrickVault-Receipt-Precision": "1"}
UNKNOWN = "precision-unknown"


def post(client, route, revision, *, price_scale=True, **fields):
    body = {"commandId": str(uuid4()), "expectedRevision": revision, **fields}
    path = "receiving/" + route
    receipt = client.call(path, "POST", body, headers=PRECISION, price_scale=price_scale)
    assert client.call(path, "POST", body, headers=PRECISION) == receipt
    return receipt


def receive(client, catalog, location, label, currency, quantity, amount, *, mark=False, old=False, charge=None):
    tag = "PRECISION-" + label
    purchase = post(client, "purchases", 0, price_scale=not old, reference=tag, source="Fictional supplier",
                    currency=currency, orderedQuantity=quantity, pendingChargeMinor=charge)["entityId"]
    marker = {"amountScaleVersion": 1} if mark else {}
    delivery = post(client, "deliveries", 1, price_scale=not old, purchaseId=purchase, reference=tag,
                    catalogId=catalog, quantity=quantity, itemCostMinor=amount, setContents=FULL_SET, **marker)["entityId"]
    position = write(client, "receiving/putaway", 2, purchaseId=purchase, deliveryId=delivery, catalogId=catalog,
                     locationId=location, confirmedLocationCode="PRECISION-BIN", quantity=quantity, setContents=FULL_SET)["entityId"]
    return purchase, delivery, position


def check_stock(client, old, verified, zero, child):
    snapshot = {p["id"]: p for p in client.call(CURRENT, headers=PRECISION)["purchases"]}
    purchase, delivery, position = old
    row = snapshot[purchase]
    assert row["pendingChargeMinor"] == 10 and row["pendingChargePrecision"] == UNKNOWN
    assert row["deliveries"][0]["itemCostMinor"] == 10 and row["deliveries"][0]["itemCostPrecision"] == UNKNOWN
    assert row["derivedLayers"][0]["itemCostMinor"] == 0 and row["derivedLayers"][0]["itemCostPrecision"] == UNKNOWN
    invoice = row["invoice"]
    assert invoice["knownNetMinor"] is None and invoice["unappliedMinor"] is None
    assert invoice["unknownReceiptCount"] == 1 and invoice["unknownComponentCount"] == 2
    assert all(i["amountMinor"] == 10 and i["amountPrecision"] == UNKNOWN for i in invoice["components"])
    assert row["balances"]["knownCostFreeQuantity"] == 0 and row["balances"]["unknownCostFreeQuantity"] == 4
    assert row["balances"]["knownItemCostMinor"] is None
    priced = snapshot[verified[0]]
    assert priced["deliveries"][0]["itemCostPrecision"] == "verified"
    assert priced["balances"]["knownCostFreeQuantity"] == 3 and priced["balances"]["knownItemCostMinor"] == 1000
    assert priced["invoice"]["knownNetMinor"] == "1100" and priced["invoice"]["unknownComponentCount"] == 0
    assert priced["invoice"]["components"][0]["amountPrecision"] == "verified"
    assert snapshot[zero[0]]["deliveries"][0]["itemCostPrecision"] == "invariant-zero"
    for layer, precision in ((delivery, UNKNOWN), (child, UNKNOWN), (verified[1], "verified"), (zero[1], "invariant-zero")):
        path = f"inventory/receipt-lots/{layer}?partOuts=true"
        assert client.call(path, headers=PRECISION)["itemCostPrecision"] == precision
    assert client.call(CURRENT, headers=ALLOCATION, expected=426, receipt_precision=False)["code"] == "receipt_precision_client_upgrade_required"
    assert client.call(f"inventory/receipt-lots/{delivery}?partOuts=true", headers=M5, expected=426, receipt_precision=False)["code"] == "receipt_precision_client_upgrade_required"
    rows = {i["delivery_id"]:i for i in download(client, "receipt-layers")}
    assert rows[delivery]["recorded_item_cost_minor"] == "10"
    assert rows[delivery]["item_cost_precision"] == UNKNOWN
    assert rows[delivery]["original_item_basis_minor"] == rows[delivery]["remaining_item_basis_minor"] == ""
    assert rows[child]["recorded_item_cost_minor"] == "0" and rows[child]["basis_root_delivery_id"] == delivery
    assert rows[child]["known_basis_units"] == "0" and rows[child]["remaining_item_basis_minor"] == ""
    assert rows[zero[1]]["known_basis_units"] == "1" and rows[zero[1]]["remaining_item_basis_minor"] == "0"
    assert rows[verified[1]]["known_basis_units"] == "3" and rows[verified[1]]["remaining_item_basis_minor"] == "1000"
    positions = {i["position_id"]:i for i in download(client, "positions")}
    assert positions[position]["known_item_basis_minor"] == "" and positions[position]["known_basis_units"] == "0"
    assert positions[verified[2]]["known_item_basis_minor"] == "1000" and positions[verified[2]]["known_basis_units"] == "3"


def ship(instance, client, catalog, old, verified):
    offer = client.call("receiving/pooled-offers", "POST", {
        "commandId": str(uuid4()), "purchaseId": old[0], "expectedRevision": 5, "catalogId": catalog,
        "expectedCatalogRevision": 1, "currency": "USD", "unitPriceMinor": 1950, "setContents": FULL_SET,
        "backing": [{"placementId": old[2], "quantity": 3}],
        "additionalSources": [{"purchaseId": verified[0], "expectedRevision": 4,
                               "backing": [{"placementId": verified[2], "quantity": 3}]}]
    }, headers=PRECISION)["entityId"]
    import_order(instance, client, offer)

    route = f"fulfillment/orders/{ORDER}/"
    parcel = str(uuid4())
    label = "PRECISION-PARCEL"

    def custody(action, **fields):
        page = client.call(route+"custody")
        body = {"commandId": str(uuid4()), "action": action, "expectedOrderRevision": page["orderRevision"],
                "expectedVersion":page["version"], **fields}
        return client.call(route+"custody/commands", "POST", body)

    for position, quantity in ((old[2], 3), (verified[2], 2)):
        sources = client.call(route+"custody")["sources"]
        row = next(item for item in sources if item["positionId"] == position)
        source = {key: row[key] for key in ("positionId", "inventoryId", "binCode", "itemNumber", "colorId", "condition")}
        source.update(toteCode="PRECISION-TOTE", quantity=quantity)
        pick = custody("pick", **source, basisMode="fifo", evidence="Indistinguishable stock in one mixed shelf")
        custody("pack", **source, pickId=pick["entityId"], parcelId=parcel, parcelLabel=label)
    label_confirmation = record_postage(client, route, parcel)
    custody("handoff", parcelId=parcel, parcelLabel=label, toteCode="PRECISION-TOTE", reason="Fictional carrier collection",
            evidence="Witnessed original-stock parcel leave the station", **label_confirmation)
    finance = report(client, day(), day())
    costs = {row["deliveryId"]:row for row in finance["facts"] if row["kind"] == "cost-of-goods"}
    assert costs[old[1]]["amount"] is None and costs[old[1]]["recordedMinor"] > 0 and costs[old[1]]["amountPrecision"] == UNKNOWN
    assert costs[verified[1]]["amountPrecision"] == "verified" and costs[verified[1]]["quantity"] == 2
    assert Decimal(str(costs[verified[1]]["amount"])) == -Decimal(costs[verified[1]]["recordedMinor"]) / 100
    totals = next(row for row in finance["orderTotals"] if row["currency"] == "HUF" and row["orderId"] == ORDER)
    assert totals["knownBasisQuantity"] == 2 and totals["shippedQuantity"] == 5 and "cost-basis" in totals["missing"]
    purchases = {row["purchaseId"]:row for row in finance["purchaseTotals"] if row["currency"] == "HUF"}
    assert purchases[old[0]]["knownCostOfGoods"] is None and purchases[old[0]]["knownBasisQuantity"] == 0
    assert purchases[verified[0]]["knownBasisQuantity"] == 2
    order = next(row for row in download(client, "orders", **{"from":day(),"through":day()})
                 if row["currency"] == "HUF" and row["order_id"] == ORDER)
    assert order["known_basis_units"] == "2" and order["realized_profit"] == "" and "cost-basis" in order["missing_evidence"]


def check_raw_allocations(client, catalog, location, part):
    # A raw historical amount of one divided between two outputs must not
    # invent a fractional unit with no attested currency scale.
    purchase, _, source = receive(client, catalog, location, "RAW", "HUF", 1, 1, old=True)
    where = dict(purchaseId=purchase, positionId=source, locationId=location, confirmedLocationCode="PRECISION-BIN")
    parent = {"entityId": catalog, "revision": 1}
    split = write(client, "receiving/part-outs", 3, **source_fields(
        where, parent, 1, [output(part, where, 2, 1, "stock")], 0, []))
    page = client.call(f"inventory/positions/{source}/part-out-receipt?partOutId={split['entityId']}", headers=PRECISION)
    child = page["outputs"][0]["positionId"]
    where["positionId"] = child
    url = f"inventory/positions/{child}/part-out-review?quantity=1"
    first = client.call(url, headers=PRECISION)
    assert first["sourceItemCostPrecision"] == UNKNOWN and first["sourceItemCostMinor"] == 0
    write(client, "receiving/part-outs", split["revision"], **source_fields(
        where, part, 1, [output(part, where, 1, 0, "stock")], 0, []))
    last = client.call(url, headers=PRECISION)
    assert last["sourceItemCostPrecision"] == UNKNOWN and last["sourceItemCostMinor"] == 1


def qualify_receipt_precision(lab, port, browser_type):
    with isolated_instance(lab, "receipt-precision", port) as instance:
        client = signed_in(browser_type, instance)
        catalog = seed_catalog(client)
        part = write(client,"catalog",0,itemType="part",itemNumber="PRECISION-PART",name="Fictional allocated output",
                     variant=None,colorId=0,colorState="known",condition="used",completeness="not-applicable",
                     source="Fictional monetary precision test",license="operator-owned",mapping="confirmed")
        location = write(client,"locations",0,code="PRECISION-BIN",name="Fictional mixed shelf")["entityId"]
        usd = receive(client, catalog, location, "USD", "USD", 1, 100, mark=True)
        zero = receive(client, catalog, location, "ZERO", "HUF", 1, 0, old=True)
        m5 = {p["id"]:p for p in client.call(CURRENT, headers=M5, receipt_precision=False)["purchases"]}
        for purchase in (usd, zero):
            assert "pendingChargePrecision" not in m5[purchase[0]]
            assert "itemCostPrecision" not in m5[purchase[0]]["deliveries"][0]
        old = receive(client, catalog, location, "OLD", "HUF", 4, 10, old=True, charge=10)
        verified = receive(client, catalog, location, "VERIFIED", "HUF", 3, 1000, mark=True)
        for purchase, stamp, minor in ((old[0], {}, 10), (verified[0], {"amountScaleVersion":1}, 100)):
            post(client, "invoice-components", 3, purchaseId=purchase, componentKind="freight",
                 amountMinor=minor, currency="HUF", source="Fictional invoice component", **stamp)
        where = {"purchaseId":old[0],"positionId":old[2],"locationId":location,"confirmedLocationCode":"PRECISION-BIN"}
        review = client.call(f"inventory/positions/{old[2]}/part-out-review?quantity=1",headers=PRECISION)
        assert review["sourceItemCostPrecision"] == UNKNOWN and review["sourceItemCostMinor"] > 0
        split = write(client,"receiving/part-outs",4,**source_fields(where,{"entityId":catalog,"revision":1},1,
            [output(part,where,1,0,"stock")],review["sourceItemCostMinor"],[]))
        transformed = client.call(f"inventory/positions/{old[2]}/part-out-receipt?partOutId={split['entityId']}",headers=PRECISION)
        child = transformed["outputs"][0]["deliveryId"]
        assert transformed["sourceItemCostPrecision"] == UNKNOWN
        assert transformed["sourceItemCostMinor"] == transformed["residualItemCostMinor"]
        check_stock(client, old, verified, zero, child)
        finance = report(client, day(), day())
        supplier = {row["deliveryId"]:row for row in finance["facts"] if row["kind"] == "supplier-item-cost"}
        assert supplier[old[1]]["amount"] is None and supplier[old[1]]["recordedMinor"] == 10
        assert Decimal(supplier[verified[1]]["amount"]) == 10 and supplier[verified[1]]["amountPrecision"] == "verified"
        assert Decimal(supplier[zero[1]]["amount"]) == 0 and supplier[zero[1]]["amountPrecision"] == "invariant-zero"
        stock = {row["deliveryId"]:row for row in finance["inventory"]}
        assert stock[child]["basisRootDeliveryId"] == old[1] and stock[child]["remainingItemCost"] is None
        assert stock[child]["recordedItemCostMinor"] == 0 and stock[child]["knownBasisQuantity"] == 0
        # Keep SQL inference aligned with the published, stable application currency intersection.
        currencies = json.loads((Path(__file__).resolve().parents[2]/"src/BrickVault.Api/legacy-offer-price-currencies.json").read_text())
        literals = ",".join("'" + code + "'" for code in currencies)
        assert instance.sql(f"SELECT bool_and(brickvault.recorded_money_precision(c,10,false)='legacy-compatible') FROM unnest(ARRAY[{literals}]) c") == "t"
        print("Receipt precision, old-client shape, zero, raw part-out lineage and stock exports verified.", flush=True)
        ship(instance, client, catalog, old, verified)
        check_raw_allocations(client, catalog, location, part)
    print("Order and purchase COGS, basis coverage and signed CSV agree across old and newly attested HUF inputs.", flush=True)
