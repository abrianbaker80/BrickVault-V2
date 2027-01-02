"""Verify per-piece thousandths through authenticated intake, loss, sale and return."""

from decimal import Decimal
from uuid import uuid4

from verify_add_part import base_request, bin_with_capacity, save
from verify_customer_demand import seed_catalog, write
from verify_financial_reports import ORDER, day, dec, import_order, record_postage, report, usd_order
from verify_focused import isolated_instance
from verify_intake_receiving import item, purchase
from verify_lot_ownership import signed_in
from verify_management_exports import download
from verify_receipt_precision import CURRENT, FULL_SET, PRECISION
from verify_stock_recoveries import exact_receipt, inspected, post_loss, recovery


def _loss(client):
    code = "COST-SMALL"
    catalog = item(client, "part", "TEST-SMALL", "Thousandth example", 7)
    location = bin_with_capacity(client, code, None)
    buy = purchase(client, "Small fractional receipt", 3)
    request = dict(base_request(catalog, buy, location, code), amountScaleVersion=2, itemCostMinor=0.3)
    # Reject an incompatible client, a half thousandth and a total that cannot
    # represent an exact unit amount for this quantity. None consumes the key.
    save(client, dict(request, amountScaleVersion=1), expected=400)
    save(client, dict(request, itemCostMinor=0.15), expected=400)
    save(client, dict(request, itemCostMinor=1), expected=400)
    receipt = save(client, request)
    assert save(client, request) == receipt
    save(client, dict(request, itemCostMinor=0.6), expected=409)

    def read():
        row = next(r for r in client.call(CURRENT, headers=PRECISION)["purchases"] if r["id"] == buy)
        assert row["invoice"]["knownNetMinor"] == "0.3"
        assert row["balances"]["knownItemCostMinor"] == 0.3
        delivery, = row["deliveries"]
        assert delivery["itemCostMinor"] == 0.3 and delivery["itemCostPrecision"] == "verified"
        return delivery

    assert read()["remainingItemCostMinor"] == 0.3
    where = dict(purchaseId=buy, positionId=receipt["placementId"], locationId=location, confirmedLocationCode=code)
    _, loss = post_loss(client, where, receipt["purchaseRevision"], 1)
    assert read()["allocatedLostItemCostMinor"] == 0.2
    body, saved = recovery(client, where, catalog, 1, loss["revision"], loss, [inspected(None, 1, 0)])
    exact_receipt(client, body, saved)
    assert read()["remainingItemCostMinor"] == 0.2 and read()["allocatedLostItemCostMinor"] == 0.1
    return receipt["deliveryId"]


def _sale(instance, client):
    code = "COST-BOXED"
    catalog = seed_catalog(client)
    location = bin_with_capacity(client, code, None)
    buy = purchase(client, "Cost equals one cent for ten", 10)
    request = dict(base_request(catalog, buy, location, code), quantity=10, itemCostMinor=1,
                   amountScaleVersion=2, setContents=FULL_SET)
    saved = save(client, request)
    offer = write(client, "receiving/offers", saved["purchaseRevision"], purchaseId=buy, catalogId=catalog,
                  currency="USD", unitPriceMinor=1950, setContents=FULL_SET,
                  backing=[{"placementId": saved["placementId"], "quantity": 6}])["entityId"]
    import_order(instance, client, offer)
    route = f"fulfillment/orders/{ORDER}/"
    parcel, label = str(uuid4()), "COST-PARCEL"

    def custody(action, **fields):
        state = client.call(route + "custody")
        body = dict(commandId=str(uuid4()), action=action, expectedOrderRevision=state["orderRevision"],
                    expectedVersion=state["version"], **fields)
        return client.call(route + "custody/commands", "POST", body)

    row, = client.call(route + "custody")["sources"]
    source = {k: row[k] for k in ("positionId", "inventoryId", "binCode", "itemNumber", "colorId", "condition")}
    source.update(toteCode="COST-TOTE", quantity=1)
    picked = custody("pick", **source)
    custody("pack", **source, pickId=picked["entityId"], parcelId=parcel, parcelLabel=label)
    label_confirmation = record_postage(client, route, parcel)
    custody("handoff", parcelId=parcel, parcelLabel=label, toteCode=source["toteCode"],
            reason="Training pickup", evidence="Witnessed collection", **label_confirmation)
    finance = report(client, day(), day())
    total = usd_order(finance)
    assert dec(total["knownCostOfGoods"]) == Decimal("-0.001")
    assert dec(total["knownContribution"]) == Decimal("19.50") - Decimal("4.875") - Decimal("0.001")
    layer = next(r for r in finance["inventory"] if r["deliveryId"] == saved["deliveryId"])
    assert dec(layer["remainingItemCost"]) == Decimal("0.009")
    sold = next(r for r in finance["purchaseTotals"] if r["purchaseId"] == buy)
    assert dec(sold["knownCostOfGoods"]) == Decimal("-0.001")
    custody("return", **dict(source, condition="damaged"), pickId=picked["entityId"], parcelId=parcel,
            parcelLabel=label, sourceState="shipped", inspection="quarantine",
            reason="Fictional unit returned", evidence="Inspected the original piece")
    returned = report(client, day(), day())
    assert dec(usd_order(returned)["knownCostOfGoods"]) == 0
    reversal, = [f for f in returned["facts"] if f["kind"] == "cost-of-goods-return"]
    assert dec(reversal["amount"]) == Decimal("0.001")
    assert dec(next(r for r in returned["inventory"] if r["deliveryId"] == saved["deliveryId"])["remainingItemCost"]) == Decimal("0.010")


def qualify_unit_costs(lab, port, browser_type):
    with isolated_instance(lab, "unit-costs", port) as instance:
        client = signed_in(browser_type, instance)
        delivery = _loss(client)
        _sale(instance, client)
        receipt = next(r for r in download(client, "receipt-layers") if r["delivery_id"] == delivery)
        assert dec(receipt["original_item_basis_minor"]) == Decimal("0.3")
        assert dec(receipt["remaining_item_basis_minor"]) == Decimal("0.2")
        print("Exact thousandths passed through intake, loss, recovery, handoff, return, profit and CSV.", flush=True)
