"""Round-trip a split purchase invoice with known, unknown and documented zero amounts."""

from uuid import uuid4

from verify_receiving import INVOICE_READ_HEADERS, post


ENDPOINT = "receiving/invoice-components"


def read_purchase(client, path, headers, purchase_id):
    result = client.call(path, headers={**headers, **INVOICE_READ_HEADERS})
    return next(row for row in result["purchases"] if row["id"] == purchase_id)


def qualify_invoice(client, path, headers):
    _, catalog = post(client, "catalog", 0, itemType="part", itemNumber="INVOICE-PLATE", variant=None,
                      name="Training plate", colorState="known", colorId=1, condition="used",
                      completeness="complete", source="Lab invoice", license="operator-owned", mapping="confirmed")
    _, bin_receipt = post(client, "locations", 0, code="INVOICE-BIN", name="Invoice training stock")
    _, purchase = post(client, "receiving/purchases", 0, reference="SPLIT-INVOICE", source="Invoice summary",
                       currency="USD", orderedQuantity=3, pendingChargeMinor=125)
    parent = {"purchaseId": purchase["entityId"]}
    item = catalog["entityId"]
    _, delivery = post(client, "receiving/deliveries", 1, **parent, reference="Box A",
                       quantity=2, catalogId=item, itemCostMinor=1800)
    post(client, "receiving/deliveries", 2, **parent, reference="Box B", quantity=1, catalogId=item, itemCostMinor=None)
    _, position = post(client, "receiving/putaway", 3, **parent, deliveryId=delivery["entityId"], catalogId=item,
                       quantity=2, locationId=bin_receipt["entityId"], confirmedLocationCode="INVOICE-BIN")
    post(client, "receiving/offers", 4, **parent, catalogId=item, unitPriceMinor=900, currency="CAD",
         backing=[{"placementId": position["entityId"], "quantity": 1}])
    before = read_purchase(client, path, headers, purchase["entityId"])
    entries = [
        ("freight", 325, "Carrier invoice"),
        ("fee", 50, "Service receipt"),
        ("discount", 600, "Supplier credit"),
        ("fee", 0, "Waived fee on invoice"),
        ("freight", None, "Second carton awaiting invoice"),
    ]
    for revision, (kind, amount, source) in enumerate(entries, start=5):
        command, receipt = post(client, ENDPOINT, revision, **parent, componentKind=kind,
                                amountMinor=amount, currency="USD", source=source)
        assert receipt["kind"] == "invoice-component"
    stale = {**command, "commandId": str(uuid4())}
    client.call(ENDPOINT, "POST", stale, expected=409)
    assert client.call(ENDPOINT, "POST", command) == receipt
    row = read_purchase(client, path, headers, purchase["entityId"])
    assert row["revision"] == 10 and row["pendingChargeMinor"] == 125
    for key in ("balances", "deliveries", "offers"):
        assert row[key] == before[key], "Invoice entry changed " + key
    invoice = row["invoice"]
    assert (invoice["knownNetMinor"], invoice["unappliedMinor"]) == ("1700", "-100")
    assert (invoice["unknownReceiptCount"], invoice["unknownComponentCount"]) == (1, 1)
    assert [(entry["componentKind"], entry["amountMinor"], entry["source"]) for entry in invoice["components"]] == [
        ("unclassified", 125, "Invoice summary"), *entries
    ]
    last = invoice["components"][-1]
    assert (last["commandId"], last["correlationId"]) == (command["commandId"], receipt["correlationId"])
    return row, command, receipt


def verify_restored_invoice(client, path, headers, saved):
    row, command, receipt = saved
    assert client.call(ENDPOINT, "POST", command) == receipt
    assert read_purchase(client, path, headers, row["id"]) == row
    print("Restored split invoice entries, signed totals, receipt costs, offer and replay receipt.", flush=True)
