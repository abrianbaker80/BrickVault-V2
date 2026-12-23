"""Qualify opening parcel documents and tracked postage in a fictional, isolated API lab."""

from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from verify_opening_parcels import (Browser, ORDER, balances, capture, command, detail, fresh, isolated_instance,
                                    local_port, parcel, probe_listener, require, sale, setup, signed_in, start,
                                    stop, submit)
from verify_fulfillment_shipping import fetch_document, label_pdf, prepare_parcel


SHIPPING = ORDER + "/shipping"
DOCUMENTS = "fulfillment/documents"
POSTAGE = "fulfillment/postage"


def shipping(owner, boxes, *, eligible=True):
    page = owner.call(SHIPPING)
    require(page["orderId"] == "501" and page["openingStock"] is True)
    require(page["shippingEligible"] is eligible and (page["destination"] is not None) is eligible)
    require(len(page["parcels"]) == len(boxes))
    require({p["id"]: (p["label"], p["packVersion"], p["packedQuantity"]) for p in page["parcels"]} == boxes)
    require(all(p["toteCode"] == "ONE" and p["handoffEventId"] is None for p in page["parcels"]))
    return page


def issue_pick(owner, page, sources, bins):
    lines = page["pickLines"]
    require([(r["bin"], r["quantity"]) for r in lines] == bins)
    for line in lines:
        require((line["item"], line["color"], line["condition"], line["lotId"]) == ("Fiction-1", 2, "U", "999"))
        require(line["positionId"] == sources[line["bin"]]["positionId"])
    request = dict(orderId="501", expectedRevision=page["revision"], commandId=str(uuid4()), kind="pick",
                   format="Letter", parcelId=None, expectedPackVersion=None, expectedAddressReviewId=None,
                   expectedPickBasis=page["pickBasis"])
    saved = owner.call(DOCUMENTS, "POST", request)
    require(owner.call(DOCUMENTS, "POST", request) == saved)
    html, _ = fetch_document(owner, ORDER + "/documents/" + saved["entityId"] + "/print")
    require(b"Pick list" in html and b"Order 501" in html and b"Training Recipient" not in html)
    require(b"Opening stock snapshot." in html and b"Check current quantities in Pick and pack" in html)
    require(html.count(b"Fiction-1") == len(bins))
    for code, count in bins:
        require(f"<td>{code}</td>".encode() in html and f"<td>{count}</td></tr>".encode() in html)
    return request


def evidence(page, box):
    selected, = [p for p in page["parcels"] if p["id"] == box]
    return dict(orderId="501", parcelId=box, expectedRevision=page["revision"],
                expectedPackVersion=selected["packVersion"], expectedAddressReviewId=page["addressReviewId"])


def slip(basis):
    return fresh(basis, kind="packing", format="Letter", expectedPickBasis=None)


def confirm_postage(basis, purchase):
    return fresh(basis, existingPostageId=purchase, destinationConfirmed=True)


def reject_basis(owner, basis, purchase):
    owner.call(DOCUMENTS, "POST", slip(basis), expected=409)
    owner.call(POSTAGE, "POST", confirm_postage(basis, purchase), expected=409)


def verify_files(owner, page, box, count, tracking, files):
    # Verify only the contents of this parcel. A packing slip is buyer-facing.
    label, = [p["label"] for p in page["parcels"] if p["id"] == box]
    docs = [r for r in page["documents"] if r["parcelId"] == box]
    require(len(docs) == 3 and {r["format"] for r in docs if r["kind"] == "packing"} == {"Letter", "A4"})
    purchase, = [r for r in docs if r["kind"] == "postage"]
    require(purchase["trackingNumber"] == tracking and purchase["purchaseReference"] == "RECEIPT-" + box)
    require((purchase["currency"], purchase["actualCost"], purchase["carrier"], purchase["service"]) ==
            ("USD", 4.875, "Training Carrier", "Tracked parcel"))
    for row in docs:
        require(row["orderRevision"] == 1 and row["packVersion"] == evidence(page, box)["expectedPackVersion"])
        route = ORDER + "/documents/" + row["id"]
        html, _ = fetch_document(owner, route + "/print")
        files[route + "/print"] = html
        require(sha256(html).hexdigest() == row["digest"])
        require(b"Training Recipient" in html and b"42 Example Lane" in html and b"Order 501" in html)
        require(("Parcel " + label).encode() in html and html.count(b"Fiction-1") == 1 and b"lot 999" in html)
        require(f"<td>2</td><td>U</td><td>{count}</td></tr>".encode() in html)
        if row["kind"] == "packing":
            require(b"Packing slip" in html and b"Tracking number" not in html and b"Purchase reference" not in html)
            require(b"A-01" not in html and b"A-02" not in html and b"0.001" not in html)
        else:
            require(row["labelAvailable"] and tracking.encode() in html and b"USD 4.875" in html)
            require(row["purchaseReference"].encode() in html)
            files[route + "/label"] = label_pdf()
            require(fetch_document(owner, route + "/label")[0] == label_pdf())
    return purchase["postageId"]


def protected(lab, *, handoffs=0):
    snapshot = capture(lab)
    require(snapshot["schema_ok"] and snapshot["gates"]["write_calls"] == 0)
    facts = snapshot["facts"]
    for name in ("fulfillment_events", "fulfillment_movements", "fulfillment_parcels",
                 "fulfillment_dispatch_events", "financial_settlement_entries"):
        require(facts[name][0] == 0)
    require(facts["fulfillment_handoff_shipping"][0] == handoffs)
    require(facts["fulfillment_dispatch_steps"][0] == (handoffs + 2 if handoffs else 0))
    require(snapshot["gates"]["pending_dispatches"] == facts["fulfillment_dispatch_steps"][0])
    return {name: facts[name] for name in ("jobs", "job_effects", "purchases", "placements", "deliveries",
                                          "offers", "offer_backing", "opening_stock_admissions", "opening_lots",
                                          "opening_positions", "opening_claims", "sim_publication_intents")}


def closing_receipt(owner, request):
    close = dict(commandId=request["commandId"], orderId="501", originalKind="fulfillment-postage",
                 clientDigest="e"*64, reason="Compared the training parcel and purchase receipt")
    result = owner.call("fulfillment/closures", "POST", close)
    require(owner.call("fulfillment/closures", "POST", close) == result)
    return result


def verify(lab):
    owner, path, bin_id, _, pick = setup(lab, hold=False, split=True)
    sale(lab)
    baseline = protected(lab)
    Browser(lab).call(SHIPPING, expected=401)
    owner.call(SHIPPING, expected=409, headers={"X-Workspace-Id": str(uuid4())})
    sources = {r["binCode"]: r for r in owner.call(path)["sources"]}
    original = issue_pick(owner, shipping(owner, {}), sources, [("A-01", 2), ("A-02", 1)])
    first = submit(owner, pick)
    owner.call(DOCUMENTS, "POST", fresh(original), expected=409)
    remaining = issue_pick(owner, shipping(owner, {}), sources, [("A-02", 1)])
    other = sources["A-02"]
    pick_b = fresh(pick, binCode="A-02", claimId=other["claimId"], positionId=other["positionId"],
                   expectedVersion=1, quantity=1)
    second = submit(owner, pick_b)
    owner.call(DOCUMENTS, "POST", fresh(remaining), expected=409)
    require(not shipping(owner, {})["pickLines"])

    # Two different opening picks and parcels share the order but never a version or purchase.
    pack_a = fresh(command(pick, first, 2), expectedVersion=2)
    pack_b = fresh(command(pick_b, second, label="BOX-B"), expectedVersion=3)
    a = parcel(owner, pack_a)["entityId"]
    b = parcel(owner, pack_b)["entityId"]
    boxes = {a: ("BOX-A", 3, 2), b: ("BOX-B", 4, 1)}
    page = shipping(owner, boxes)
    require(not page["pickLines"] and page["addressReviewId"] is None)
    packed = balances(owner, path, version=4, loose=0, packed=3, available=0)
    require(detail(owner, bin_id)["bin"]["physicalQuantity"] == 0)

    files, purchases = {}, {}
    for box, count in ((a, 2), (b, 1)):
        # This helper checks both media sizes, required tracking, stale versions,
        # duplicate purchase references, byte-exact PDF downloads and retries.
        tracking = prepare_parcel(owner, 501, box)
        purchases[box] = verify_files(owner, shipping(owner, boxes), box, count, tracking, files)
    current = owner.call(path)
    require(purchases[a] != purchases[b] and current == dict(packed, parcels=current["parcels"]))
    require(current["parcels"] == owner.call(SHIPPING)["openingParcels"])
    require(all(p["documentId"] and p["trackingNumber"] and p["handoffId"] is None for p in current["parcels"]))
    owner.call(POSTAGE, "POST", confirm_postage(evidence(page, b), purchases[a]), expected=409)
    handoff = dict(commandId=str(uuid4()), expectedVersion=owner.call(ORDER + "/custody")["version"],
                   expectedOrderRevision=1, action="handoff", parcelId=a, parcelLabel="BOX-A", toteCode="ONE",
                   reason="Fictional carrier pickup", evidence="Training receipt")
    owner.call(ORDER + "/custody/commands", "POST", handoff, expected=409)
    require(protected(lab) == baseline)

    # Empty and refill the same parcel. Equal quantities do not revive version four.
    previous = evidence(page, b)
    parcel(owner, fresh(pack_b, action="unpack", parcelId=b, packId=b, expectedVersion=4))
    boxes[b] = ("BOX-B", 5, 0)
    empty = shipping(owner, boxes)
    require(not empty["pickLines"])
    reject_basis(owner, evidence(empty, b), purchases[b])
    reject_basis(owner, previous, purchases[b])
    parcel(owner, fresh(pack_b, parcelId=b, expectedVersion=5))
    boxes[b] = ("BOX-B", 6, 1)
    refilled = shipping(owner, boxes)
    reject_basis(owner, previous, purchases[b])
    current = evidence(refilled, b)
    request = confirm_postage(current, purchases[b])
    require(closing_receipt(owner, request)["kind"] == "fulfillment-closure")
    require(owner.call(POSTAGE, "POST", request, expected=409)["code"] == "command_mismatch")
    request = fresh(request)
    saved = owner.call(POSTAGE, "POST", request)
    require(saved == owner.call(POSTAGE, "POST", request) == closing_receipt(owner, request))
    require(owner.call("fulfillment/commands/" + saved["commandId"]) == saved)
    confirmed, = [r for r in shipping(owner, boxes)["documents"] if r["id"] == saved["entityId"]]
    require((confirmed["postageId"], confirmed["packVersion"], confirmed["parcelId"]) == (purchases[b], 6, b))

    # An address correction changes the required evidence without changing either pack version.
    correction = dict(commandId=str(uuid4()), orderId="501", revision=1, expectedReviewId=None, action="correct",
                      address=dict(page["destination"], full="17 Training Avenue"), reason="Verified fictional correction")
    review = owner.call("fulfillment/address-reviews", "POST", correction)
    revised = shipping(owner, boxes)
    require(revised["addressReviewId"] == review["commandId"] and revised["destination"] == correction["address"])
    reject_basis(owner, current, purchases[b])
    updated = owner.call(DOCUMENTS, "POST", slip(evidence(revised, b)))
    route = ORDER + "/documents/" + updated["entityId"] + "/print"
    files[route] = fetch_document(owner, route)[0]
    require(b"17 Training Avenue" in files[route] and b"42 Example Lane" not in files[route])
    full = balances(owner, path, version=6, loose=0, packed=3, available=0)
    final = shipping(owner, boxes)
    require([d["id"] for d in final["documents"] if d["addressReviewId"] == review["commandId"]] == [updated["entityId"]])
    require(all(d["addressReviewId"] is None for d in final["documents"] if d["id"] != updated["entityId"]))
    require(len(final["documents"]) == 10)
    stop(lab)
    start(lab)
    owner = signed_in(Browser, lab)
    require(shipping(owner, boxes) == final and owner.call(path) == full)
    require(owner.call(POSTAGE, "POST", request) == saved)
    for filename, content in files.items():
        require(fetch_document(owner, filename)[0] == content)

    # Even current revision and destination evidence cannot authorize new documents on cancellation.
    sale(lab, 2, status="CANCELLED")
    cancelled = shipping(owner, boxes, eligible=False)
    require(cancelled["revision"] == 2 and cancelled["documents"] == final["documents"])
    for box in (a, b):
        reject_basis(owner, evidence(cancelled, box), purchases[box])
    balances(owner, path, version=6, loose=0, packed=3, available=0, ready=False)
    require(detail(owner, bin_id)["bin"]["physicalQuantity"] == 0)
    require(protected(lab) == baseline)
    require(lab.sql("""SELECT (SELECT count(*) FROM brickvault.fulfillment_postage),
                              (SELECT count(*) FROM brickvault.fulfillment_shipping_documents),
                              (SELECT count(*) FROM brickvault.opening_pick_events)""",
                    lab.database, "bv_migrator") == "2|10|6")


if __name__ == "__main__":
    with TemporaryDirectory(prefix="bv-m8-opening-shipping-") as root:
        with isolated_instance(Path(root), "opening-shipping", local_port(probe_listener)) as instance:
            verify(instance)
    print("Opening shipping verified with split parcels, immutable slips, tracked postage and cancellation fences.")
