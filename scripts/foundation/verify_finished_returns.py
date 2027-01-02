"""Receive the exact shipped pack once. Fictional store and receipts only."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal

from verify_finished_comparison import BIN, LOT
from verify_inventory_reconciliation import collect, detail
from verify_management_exports import download
from verify_publication import operator
from verify_finished_parcels import write
from verify_finished_picks import request, save
from verify_finished_shipments import (
    FIRST, SECOND, CUSTODY, MANIFEST_HEADERS, _custody, _report, _totals, make_id,
)
from recovery import row_signatures


HEADERS = {**MANIFEST_HEADERS, "X-BrickVault-Finished-Returns": "1", "X-BV-Location-Contract": "2"}
FROZEN = ("finished_shipments", "fulfillment_movements", "fulfillment_handoff_shipping",
          "fulfillment_postage", "fulfillment_shipping_documents", "project_consumption_inputs",
          "financial_settlement_entries", "finished_ownership_events", "finished_draft_events")


def check_customer_return(instance, owner, draft, parcel_id, begin, store, simulator_port, *, mixed, out_of_order, unknown_roof, roof_currency):
    def post(data, expected=(200, 201)):
        return save(owner, FIRST, data, headers=HEADERS, expected=expected)

    def unit(custody):
        package, = [p for p in custody["parcels"] if p["id"] == parcel_id]
        item, = package["shippedBuilds"]
        return package, item

    page = _custody(owner, HEADERS)
    parcel, shipped = unit(page)
    assert page["finishedReturns"] and "returned" not in shipped
    assert "finishedReturns" not in _custody(owner, MANIFEST_HEADERS)
    position = draft["positionId"]
    if unknown_roof:
        label = scan = BIN
        destination = draft["locationId"]
    else:
        label, scan = "QUARANTINE-01", "INCOMING-01"
        location = write(owner, "locations", 0, code=label, name="Fictional quarantine bin")
        destination = location["entityId"]
        write(owner, "locations/labels", location["revision"], locationId=destination, label=scan)
    observed = dict(includesBox=False, includesInstructions=False)
    body = request(page, "finished-return", finishedPackId=shipped["packId"], finishedEventId=shipped["handoffId"],
                   positionId=position, inventoryId=shipped["inventoryId"], parcelId=parcel_id, parcelLabel=parcel["label"],
                   itemNumber=shipped["itemNumber"], trackingNumber=shipped["trackingNumber"], quantity=1,
                   destinationLocationId=destination, binCode=scan, condition="damaged" if mixed else "U",
                   finishedSetContents=observed, reason="Customer returned one train",
                   evidence="Matched parcel sticker and tracking. Box missing.")
    frozen = row_signatures(instance, instance.database, FROZEN)
    def capacity(bin_id):
        return owner.call(f"locations/{bin_id}/capacity", headers=HEADERS)["bin"]["physicalQuantity"]
    assert capacity(destination) == 0
    save(owner, FIRST, body, headers=MANIFEST_HEADERS, expected=426)
    for bad in (dict(trackingNumber="OTHER"), dict(finishedPackId=make_id()), dict(finishedEventId=make_id()),
                dict(positionId=make_id()), dict(itemNumber="OTHER"), dict(parcelLabel="OTHER"),
                dict(colorId=11), dict(quantity=2), dict(binCode="UNKNOWN"), dict(finishedSetContents=None)):
        post(dict(body, **bad), (400, 409))
    assert _custody(owner, HEADERS) == page
    assert capacity(destination) == 0
    prior = _totals(_report(owner, begin))
    start = begin - timedelta(days=4 if out_of_order else 2) if mixed else begin
    original = _report(owner, start)
    origin = [r for r in original["facts"] if r.get("finishedPackId") == shipped["packId"] and
              r["kind"] == "cost-of-goods"]
    # Both submits carry valid, competing confirmations against the same version.
    candidates = [body, dict(body, commandId=make_id())]
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(lambda cmd: post(cmd, (200, 201, 409)), candidates))
    success, = [r for r in replies if r.get("entityId")]
    body, = [row for row in candidates if row["commandId"] == success["commandId"]]
    assert post(body) == success
    post(dict(body, reason="Conflicting replay"), 409)
    current = _custody(owner, HEADERS)
    post(dict(body, commandId=make_id(), expectedVersion=current["version"]), 409)
    _, row = unit(current)
    received = row.pop("returned")
    assert row == shipped and received["id"] == success["entityId"]
    assert received["binCode"] == body["binCode"] and received["locationId"] == destination and received["condition"] == body["condition"], received
    assert received["reviewRequired"] and received["observedContents"] == observed
    assert received["restockReview"] == "awaiting-read"
    assert not current.get("finished")
    owner.call(CUSTODY, headers=MANIFEST_HEADERS, expected=426)
    assert capacity(destination) == 1
    assert capacity(draft["locationId"]) == int(destination == draft["locationId"])
    assert instance.sql("SELECT count(*) FROM brickvault.finished_returns") == "1"
    assert instance.sql("SELECT count(*) FROM brickvault.current_finished_buyers") == "0"
    assert instance.sql("SELECT count(*) FROM brickvault.current_finished_drafts WHERE active") == "0"
    assert row_signatures(instance, instance.database, FROZEN) == frozen
    report = _report(owner, begin)
    total = _totals(report)
    assert total["returnedQuantity"] == 1 and total["shippedQuantity"] == prior["shippedQuantity"], total
    assert total["knownMerchandise"] == prior["knownMerchandise"]
    known = 2 if unknown_roof or roof_currency != "USD" else 3
    assert Decimal(total["knownCostOfGoods"] or "0") == (
        Decimal(prior["knownCostOfGoods"] or "0") + known + (2 if out_of_order else 0)), total
    if mixed:
        assert total["shippedQuantity"] == 0 and total["knownMerchandise"] is None
    if roof_currency != "USD":
        assert Decimal(_totals(report, roof_currency)["knownCostOfGoods"]) == 0
    # Every individual material amount including unknowns, currency, source
    # and non-duplicated quantity must return on this exact receipt.
    def basis(rows, sign):
        return sorted((r["currency"], r["basis"], r.get("purchaseId") or "", str(r.get("quantity")),
                       Decimal(r["amount"]) * sign if r["amount"] is not None else None) for r in rows)
    returned = [r for r in report["facts"] if r["kind"] == "cost-of-goods-return"
                and r["evidenceId"] == received["id"] and r.get("finishedPackId") == shipped["packId"]]
    assert returned and basis(origin, -1) == basis(returned, 1), (origin, returned)
    registered = f"inventory/positions?positionId={position}"
    owner.call(registered, headers=MANIFEST_HEADERS, expected=426)
    stock, = owner.call(registered, headers=HEADERS)["finished"]["rows"]
    assert stock["returnOrderId"] == str(FIRST) and stock["inspection"]["reviewRequired"]
    assert not stock.get("buyer") and not stock.get("draft")
    value, = [r for r in report["finishedInventory"] if r["positionId"] == position]
    assert value["returnOrderId"] == str(FIRST) and value["inspection"]["reviewRequired"]
    owner.call(f"financials?from={begin}&through={begin}", headers=MANIFEST_HEADERS, expected=426)
    waiting, = owner.call(f"marketplace/orders/{SECOND}/customer-demand", headers=HEADERS)["lines"]
    assert (waiting["inventoryId"], waiting["quantity"], waiting["backedQuantity"], waiting["shortfallQuantity"]) == (
        str(LOT), 1, 0, 1), waiting

    def check_quarantine(held):
        exceptions = owner.call("inventory/positions?finishedExceptions=true", headers=HEADERS)
        assert exceptions["matchingUnits"] == exceptions["matchingPositions"] == int(held)
        if held:
            exception, = exceptions["finished"]["rows"]
            assert exception["positionId"] == position and exception["inspection"]["reviewRequired"]
        physical = [r for r in download(owner, "positions") if r["position_id"] == position]
        assert sum(int(r["bin_units"]) for r in physical) == 1
        assert sum(int(r["quarantined_units"]) for r in physical) == int(held)
        assert all(r["bin_units"] == "1" or r["quarantined_units"] == "0" for r in physical)

    check_quarantine(True)
    inspect = f"finished-inspections/{position}"
    review = owner.call(inspect, headers=HEADERS)
    assert review["reviewRequired"]
    close = dict(commandId=make_id(), positionId=position, locationId=destination, confirmedLocationCode=label,
                 expectedRevision=review["revision"], expectedInspectionVersion=review["rows"][0]["version"],
                 countedQuantity=1, assessment="match", observedContents=shipped["setContents"],
                 reason="Verified one complete build with original packaging", closeReview=True)
    owner.call("finished-inspections", "POST", dict(close, observedContents=observed), headers=HEADERS, expected=409)
    owner.call("finished-inspections", "POST", close, headers=HEADERS, expected=(200, 201))
    assert not unit(_custody(owner, HEADERS))[1]["returned"]["reviewRequired"]
    check_quarantine(False)
    assert post(body) == success and capacity(destination) == 1
    assert instance.sql("SELECT count(*) FROM brickvault.current_finished_drafts WHERE active") == "0"
    assert row_signatures(instance, instance.database, FROZEN) == frozen
    if out_of_order:
        # A targeted read belongs to this receipt, even after inspection.
        # Separate manual changes in the simulator never repost local stock.
        ticket = instance.sql("SELECT request_id FROM brickvault.finished_returns").strip()
        result = json.loads(operator(instance, "collect-inventory-reconciliation", "--simulator-port", str(simulator_port)))
        assert result["requestId"] == ticket, result

        def restock():
            return unit(_custody(owner, HEADERS))[1]["returned"]["restockReview"]

        # The abbreviated comparison lot lacks the stock room, tier and
        # structured set fields required for a verified reconciliation.
        assert restock() == "read-unverified", detail(owner, ticket)["attempt"]
        assert detail(owner, ticket)["attempt"]["reason"] == "invalid-response"
        with store.lock:
            store.lots[LOT].update(stock_room_id=None, tiers=[], includes_box=True, includes_instructions=False)
        positive = collect(instance, simulator_port, owner, str(LOT))
        assert restock() == "review-listing", positive["attempt"]
        with store.lock:
            store.lots[LOT]["quantity"] = 0
        collect(instance, simulator_port, owner, str(LOT))
        assert restock() == "observed-zero", restock()
        with store.lock:
            del store.lots[LOT]
        collect(instance, simulator_port, owner, str(LOT))
        assert restock() == "missing", restock()
        assert capacity(destination) == 1 and row_signatures(instance, instance.database, FROZEN) == frozen
    print("Verified physical return, competing receipts, inspection and original cost for", roof_currency, mixed, unknown_roof)
