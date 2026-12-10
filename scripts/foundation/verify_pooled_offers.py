"""Check the buyer-visible set configuration through signed-in receiving and encrypted recovery."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from threading import Barrier
from uuid import uuid4

from recovery import activate, backup, restore, signatures
from runtime import start, stop
from verify_invoice_components import qualify_invoice, verify_restored_invoice
from verify_receiving import INVOICE_READ_HEADERS
from verify_order_revisions import qualify_order_revisions, check_restored_revisions
from verify_order_discovery import qualify_order_discovery, check_restored_discovery
from verify_market_observations import qualify_market_observations, verify_restored_market_observations

CAPABILITIES = {"X-BrickVault-Set-Contents": "1", "X-BrickVault-Pooled-Offers": "1"}
CURRENT = "receiving/current?holds=true&losses=true&quarantine=true&recoveries=true&partOuts=true&pooledOffers=true"
FULL_SET = {"includesBox": True, "includesInstructions": True}
LOOSE_SET = {"includesBox": False, "includesInstructions": False}


def settle(client, command, expected):
    contents = command.get("setContents")
    sources = [[source["purchaseId"], source["expectedRevision"],
                [[row["placementId"], row["quantity"]] for row in source["backing"]]]
               for source in [command, *command["additionalSources"]]]
    fields = ["brickvault.pooled-offer.v1", command["commandId"], command["catalogId"],
              command["expectedCatalogRevision"], command["currency"], command["unitPriceMinor"],
              [contents["includesBox"], contents["includesInstructions"]] if contents else None, sources]
    digest = sha256(json.dumps(fields, separators=(",", ":")).encode()).hexdigest()
    return client.call(f"receiving/pooled-offers/{command['commandId']}/confirmation", "POST",
                       headers={**CAPABILITIES, "X-BrickVault-Command-Digest": digest}, expected=expected)


def check_closed(client, command):
    assert settle(client, command, 204) is None
    late = client.call("receiving/pooled-offers", "POST", command, headers=CAPABILITIES, expected=409)
    assert late["code"] == "pooled_offer_unapplied"
    changed = {**command, "unitPriceMinor": command["unitPriceMinor"] + 1}
    assert settle(client, changed, 409)["code"] == "command_mismatch"


def record_examples(client, observer):
    def post(path, revision, **fields):
        body = {"commandId": str(uuid4()), "expectedRevision": revision, **fields}
        reply = client.call(path, "POST", body, headers=CAPABILITIES, expected=(200, 201))
        assert reply["commandId"] == body["commandId"]
        return reply["entityId"]

    catalog = post("catalog", 0, itemType="set", itemNumber="LAB-TRAIN", variant=None, name="Fictional complete used train",
                   colorState="not-applicable", colorId=None, condition="used", completeness="complete",
                   source="Offer recovery qualification", license="operator-owned", mapping="confirmed")

    def purchase(label, currency, amount, contents):
        location = post("locations", 0, code=label, name="Train shelf " + label)
        order = post("receiving/purchases", 0, reference="TRAIN-" + label, source="Fictional purchase",
                     currency=currency, orderedQuantity=2, pendingChargeMinor=None)
        receipt = post("receiving/deliveries", 1, purchaseId=order, reference="Carton " + label,
                       quantity=2, catalogId=catalog, itemCostMinor=amount, setContents=contents)
        position = post("receiving/putaway", 2, purchaseId=order, deliveryId=receipt, catalogId=catalog,
                        locationId=location, confirmedLocationCode=label, quantity=2, setContents=contents)
        return order, position, location

    first, first_position, _ = purchase("TRAIN-A", "EUR", 8500, FULL_SET)
    second, second_position, _ = purchase("TRAIN-B", "USD", None, FULL_SET)
    loose, loose_position, loose_location = purchase("TRAIN-C", "EUR", 0, LOOSE_SET)
    command = {"commandId": str(uuid4()), "purchaseId": first, "expectedRevision": 3, "catalogId": catalog,
               "expectedCatalogRevision": 1, "currency": "USD", "unitPriceMinor": 4900, "setContents": FULL_SET,
               "backing": [{"placementId": first_position, "quantity": 1}],
               "additionalSources": [{"purchaseId": second, "expectedRevision": 3,
                                      "backing": [{"placementId": second_position, "quantity": 2}]}]}
    incompatible = {**command, "commandId": str(uuid4()), "additionalSources": [
        {"purchaseId": loose, "expectedRevision": 3, "backing": [{"placementId": loose_position, "quantity": 1}]}
    ]}
    rejection = client.call("receiving/pooled-offers", "POST", incompatible, headers=CAPABILITIES, expected=409)
    assert rejection["code"] == "set_contents_mismatch"
    # Exercise two sessions contending for one command ID before either has a receipt.
    barrier = Barrier(2, timeout=15)

    def race_confirmation():
        barrier.wait()
        return settle(observer, command, (200, 204))

    with ThreadPoolExecutor(max_workers=1) as worker:
        proof = worker.submit(race_confirmation)
        barrier.wait()
        result = client.call("receiving/pooled-offers", "POST", command, headers=CAPABILITIES, expected=(200, 409))
        confirmed = proof.result()
    if confirmed is None:
        assert result["code"] == "pooled_offer_unapplied"
        command = {**command, "commandId": str(uuid4())}
        receipt = client.call("receiving/pooled-offers", "POST", command, headers=CAPABILITIES)
    else:
        assert result == confirmed and result["kind"] == "offer"
        receipt = result
    assert settle(client, command, 200) == receipt
    loose_offer = post("receiving/offers", 3, purchaseId=loose, catalogId=catalog, currency="USD", unitPriceMinor=3100,
                       setContents=LOOSE_SET, backing=[{"placementId": loose_position, "quantity": 1}])
    hold = post("receiving/holds", 4, purchaseId=loose, locationId=loose_location, positionId=loose_position,
                confirmedLocationCode="TRAIN-C", quantity=1, purpose="Training display", reason="Reserve one used train")
    held = client.call(f"receiving/bins/{loose_location}/positions/{loose_position}/holds")
    assert any(row["id"] == hold and row["remainingQuantity"] == 1 for row in held["holds"])
    return command, receipt, loose, loose_offer


def checked_purchases(client, examples):
    command, receipt, loose, loose_offer = examples
    page = client.call(CURRENT, headers={**CAPABILITIES, **INVOICE_READ_HEADERS})
    assert page["complete"]
    indexed = {p["id"]: p for p in page["purchases"]}
    first = indexed[command["purchaseId"]]
    second = indexed[command["additionalSources"][0]["purchaseId"]]
    for purchase, quantity, currency, cost in ((first, 1, "EUR", 8500), (second, 2, "USD", None)):
        offer, = purchase["offers"]
        assert offer["id"] == receipt["entityId"] and offer["setContents"] == FULL_SET
        assert offer["backedQuantity"] == quantity and offer["pool"]["totalBackedQuantity"] == 3
        assert offer["currency"] == "USD" and offer["unitPriceMinor"] == 4900 and offer["publishedQuantity"] == 0
        assert purchase["currency"] == currency and purchase["deliveries"][0]["itemCostMinor"] == cost
        assert purchase["balances"]["physicalOnHand"] == 2 and purchase["balances"]["backedQuantity"] == quantity
    other = indexed[loose]
    separate, = other["offers"]
    assert separate["id"] == loose_offer and separate["id"] != receipt["entityId"]
    assert separate["setContents"] == LOOSE_SET and separate["publishedQuantity"] == 0
    assert other["deliveries"][0]["itemCostMinor"] == 0
    return first, second, other


def qualify_set_workspace(lab, port, init, browser, run_tests, poll, *, include_recovery=False):
    source = init(lab / "set-stock", lab / "set-keys", port)
    archive = lab / "set-keys" / "set-contents.age"
    try:
        start(source)
        run_tests(source, "set-stock")
        client = browser(source)
        password = (source.path / "owner-login.txt").read_text().splitlines()[1]
        client.login(password)
        observer = browser(source)
        observer.login(password)
        examples = record_examples(client, observer)
        before = checked_purchases(client, examples)
        closed = {**examples[0], "commandId": str(uuid4())}
        check_closed(client, closed)
        assert checked_purchases(client, examples) == before
        observed = qualify_market_observations(source, client, run_tests)
        assert checked_purchases(client, examples) == before, "The simulator sweep changed local stock, costs or offers."
        orders = qualify_order_discovery(source, client, run_tests)
        assert checked_purchases(client, examples) == before, "Order discovery changed local stock, costs or offers."
        revisions = qualify_order_revisions(source, client, run_tests)
        assert checked_purchases(client, examples) == before, "Order contents changed local stock, costs or offers."
        invoice = qualify_invoice(client, CURRENT, CAPABILITIES)
        poll(lambda: client.call("diagnostics"), lambda status: status["pendingJobs"] == 0)
        facts = signatures(source, source.database)
        previews = checked_previews(client, examples)
        assert signatures(source, source.database) == facts, "Previewing a target changed durable business records."
        assert facts["purchase_invoice_components"]["rows"] >= 5
        assert facts["set_position_inspections"]["rows"] >= 4
        assert facts["position_set_contents"]["rows"] >= 4

        def verify_evidence(instance):
            reader = browser(instance)
            reader.login((instance.path / "owner-login.txt").read_text().splitlines()[1])
            assert reader.lineage == client.lineage
            verify_restored_market_observations(instance, reader, observed)
            check_restored_discovery(instance, reader, orders)
            check_restored_revisions(instance, reader, revisions)
            verify_restored_invoice(reader, CURRENT, CAPABILITIES, invoice)
            assert checked_purchases(reader, examples) == before
            assert checked_previews(reader, examples) == previews
            command, receipt, _, _ = examples
            assert reader.call("receiving/pooled-offers", "POST", command, headers=CAPABILITIES) == receipt
            assert settle(reader, command, 200) == receipt
            check_closed(reader, closed)
            assert checked_purchases(reader, examples) == before

        if not include_recovery:
            stop(source)
            start(source)
            verify_evidence(source)
            print("Restart preserved purchase layers, set contents, distinct draft offers and exact pooled receipt.", flush=True)
            return
        proof = backup(source, archive)
        assert proof["facts"] == facts, "The archive differs from the verified business records."
    finally:
        stop(source)

    rescue = init(lab / "restored-set-stock", None, port, recipient=source.config["recipient"])
    target = "bv_m2_restored_set_stock"
    rescue.pg_start()
    try:
        restored = restore(rescue, archive, lab / "set-keys" / (source.config["id"] + ".agekey"), target)
        assert restored["facts"] == proof["facts"]
    finally:
        rescue.pg_stop()
    activate(rescue, target)
    try:
        start(rescue)
        verify_evidence(rescue)
    finally:
        stop(rescue)
    print("Restored signed-in purchase layers, set contents, distinct draft offers and exact pooled receipt: passed.", flush=True)


def checked_previews(client, examples):
    _, receipt, _, loose_offer = examples
    results = []
    cases = [
        (receipt["entityId"], "public", 2, 3, FULL_SET, (2, 0, 1)),
        (receipt["entityId"], "stockroom", 2, 3, FULL_SET, (0, 2, 1)),
        (receipt["entityId"], "public", 0, 3, FULL_SET, (0, 0, 3)),
        (loose_offer, "public", 1, 1, LOOSE_SET, (1, 0, 0)),
        (loose_offer, "public", 2, 1, LOOSE_SET, (None, None, None)),
    ]
    for offer_id, destination, quantity, total, contents, targets in cases:
        path = f"receiving/offers/{offer_id}/target-preview?destination={destination}&quantity={quantity}"
        preview = client.call(path)
        assert preview["workspaceId"] == client.lineage and preview["offerId"] == offer_id
        assert preview["destination"] == destination and preview["requestedQuantity"] == quantity
        assert preview["totalBackedQuantity"] == total and preview["setContents"] == contents
        assert preview["observedQuantity"] is None and preview["priceVerified"]
        assert (preview["publicQuantity"], preview["stockroomQuantity"], preview["withheldQuantity"]) == targets
        assert bool(preview["reasons"]) == (quantity > total)
        assert preview.pop("asOf")
        results.append(preview)
    return results
