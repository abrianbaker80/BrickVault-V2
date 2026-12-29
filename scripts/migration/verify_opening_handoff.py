"""Exercise inspected opening handoffs against the isolated API and immutable ledger."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from verify_opening_parcels import assess, rejects
from verify_opening_register import verify_pages
from verify_opening_shipping import (Browser, DOCUMENTS, ORDER, POSTAGE, SHIPPING, capture, command,
                                     confirm_postage, detail, evidence, fresh, isolated_instance, local_port,
                                     parcel, prepare_parcel, probe_listener, protected, require, sale, setup,
                                     signed_in, slip, start, stop, submit)


ROUTE = "fulfillment/opening-handoffs"
KIND = "fulfillment-opening-handoff"


def selected(page, box):
    result, = [p for p in page["openingParcels"] if p["id"] == box]
    return result


def inspection(page, box):
    p = selected(page, box)
    return dict(commandId=str(uuid4()), orderId="501", expectedOrderRevision=page["revision"],
                expectedVersion=page["openingVersion"], expectedPackVersion=p["packVersion"],
                expectedAddressReviewId=page["addressReviewId"], parcelId=box, documentId=p["documentId"],
                confirmedOrder="501", parcelLabel=p["label"], toteCode=p["toteCode"],
                trackingNumber=p["trackingNumber"], quantity=p["quantity"], evidence="Training collection " + p["label"],
                handoffConfirmed=True)


def handoff(owner, request, status=200):
    return owner.call(ROUTE, "POST", request, expected=status)


def balances(owner, path, version, shipped, packed, in_bin, action):
    opening = owner.call(path)
    shipping = owner.call(SHIPPING)
    order = owner.call(ORDER)
    require(opening == owner.call(ORDER + "/custody")["opening"])
    require(opening["version"] == shipping["openingVersion"] == version)
    require(opening["parcels"] == shipping["openingParcels"])
    require(order["order"]["nextAction"] == action)
    require(opening["shipmentAction"] == (action if shipped == 3 else None))
    require(order["openingReservations"] == [dict(inventoryId="999", reserved=3-shipped, inBin=in_bin,
                                                   inTote=3-shipped-packed-in_bin, packed=packed, shipped=shipped)])
    require(sum(s["reserved"] for s in opening["sources"]) == 3-shipped)
    require(sum(s["shipped"] for s in opening["sources"]) == sum(e["shipped"] for e in opening["events"]) == shipped)
    require(sum(s["packed"] for s in opening["sources"]) == sum(e["remainingInParcel"] for e in opening["events"]) == packed)
    sent = {p["id"]: p["handoffId"] for p in opening["parcels"] if p["handoffId"]}
    require(sent == {p["id"]: p["handoffEventId"] for p in shipping["parcels"] if p["handoffEventId"]})
    require(sum(p["quantity"] for p in opening["parcels"] if p["handoffId"]) == shipped)
    require(sum(e["kind"] == "custody" for e in order["timeline"]) == version)
    if action not in ("opening-review", "opening-reconcile"):
        require(order["lines"][0]["reserved"] == 3-shipped and order["lines"][0]["shortfall"] == 0)
    return shipping


def verify(lab):
    def sql(statement):
        return lab.sql(statement, lab.database, "bv_migrator")

    owner, path, bin_id, _, pick = setup(lab)
    sale(lab)
    baseline = protected(lab)
    picked = submit(owner, pick)
    pack = command(pick, picked, quantity=2)
    a = parcel(owner, pack)["entityId"]
    blank = inspection(owner.call(SHIPPING), a)
    require(blank["documentId"] is None)
    handoff(owner, fresh(blank, documentId=str(uuid4()), trackingNumber="TRAIN-A"), 409)
    prepare_parcel(owner, 501, a, tracking_number="TRAIN-A")
    page = owner.call(SHIPPING)
    original = inspection(page, a)
    purchase, = [d["postageId"] for d in page["documents"] if d["id"] == original["documentId"]]
    correction = dict(commandId=str(uuid4()), orderId="501", revision=1, expectedReviewId=None, action="correct",
                      address=dict(page["destination"], full="17 Training Avenue"), reason="Training correction")
    review = owner.call("fulfillment/address-reviews", "POST", correction)
    current = owner.call(SHIPPING)
    require(selected(current, a)["documentId"] is None)
    handoff(owner, original, 409)
    handoff(owner, fresh(original, expectedAddressReviewId=review["commandId"]), 409)
    owner.call(POSTAGE, "POST", confirm_postage(evidence(current, a), purchase))
    request = inspection(owner.call(SHIPPING), a)
    require(request["documentId"] != original["documentId"])
    before = capture(lab)
    Browser(lab).call(ROUTE, "POST", request, expected=401)
    owner.call(ROUTE, "POST", request, expected=409, headers={"X-Workspace-Id": str(uuid4())})
    for key in request:
        handoff(owner, {k: v for k, v in request.items() if k != key}, 400)
    for change in (dict(confirmedOrder="502"), dict(quantity=0), dict(handoffConfirmed=False),
                   dict(evidence=" "), dict(evidence="x"*501), dict(trackingNumber=""), dict(parcelLabel=" BOX-A")):
        handoff(owner, fresh(request, **change), 400)
    for change in (dict(parcelId=str(uuid4())), dict(documentId=original["documentId"]), dict(expectedPackVersion=1),
                   dict(expectedAddressReviewId=None), dict(expectedVersion=1), dict(expectedOrderRevision=2),
                   dict(toteCode="OTHER"), dict(parcelLabel="BOX-B"), dict(trackingNumber="TRAIN-B"), dict(quantity=1)):
        handoff(owner, fresh(request, **change), 409)
    closed = fresh(request)
    closure = dict(commandId=closed["commandId"], originalKind=KIND, orderId="501", clientDigest="c"*64,
                   reason="Inspected the training parcel before closing the interrupted command")
    owner.call("fulfillment/closures", "POST", closure)
    handoff(owner, closed, 409)
    require(sql("SELECT count(*) FROM brickvault.opening_handoffs") == "0")

    attempts = (request, fresh(request))
    with ThreadPoolExecutor(2) as workers:
        results = list(workers.map(lambda c, r: handoff(c, r, (200, 409)), (owner, signed_in(Browser, lab)), attempts))
    receipt, = [r for r in results if r.get("revision") == 3]
    require(sum(r.get("code") == "opening_handoff_stale" for r in results) == 1)
    winner, = [r for r in attempts if r["commandId"] == receipt["commandId"]]
    require(receipt["kind"] == KIND and handoff(owner, winner) == owner.call("fulfillment/commands/" + receipt["commandId"]) == receipt)
    require(handoff(owner, dict(winner, quantity=1), 409)["code"] == "command_mismatch")
    first = balances(owner, path, 3, 2, 0, 1, "opening-pick")
    sealed = selected(first, a)
    require(sealed["handoffId"] == receipt["entityId"] and sealed["handoffVersion"] == 3 and sealed["handedOffAt"])
    require(sealed["itemCostUsd"] == "0.002" and sealed["evidence"] == request["evidence"])
    require(detail(owner, bin_id)["bin"]["physicalQuantity"] == 2)
    require(sql("""SELECT on_hand,customer_units,build_units,unclaimed_units,shipped,
                          on_hand_cost=0.002,shipped_cost=0.002
                   FROM brickvault.opening_current_stock WHERE shipped>0""") == "2|1|1|0|2|t|t")
    handoff(owner, fresh(winner, expectedVersion=3), 409)
    owner.call(DOCUMENTS, "POST", slip(evidence(first, a)), expected=409)
    owner.call(POSTAGE, "POST", confirm_postage(evidence(first, a), purchase), expected=409)
    parcel(owner, fresh(pack, expectedVersion=3, action="unpack", parcelId=a, packId=a), 409)
    submit(owner, fresh(pick, expectedVersion=3, action="inspect-return", pickId=picked["entityId"]), 409)
    submit(owner, fresh(pick, expectedVersion=3), 409)

    # Released tote may be reused. The shipped slots and parcel cannot.
    last = submit(owner, fresh(pick, expectedVersion=3, quantity=1))
    parcel(owner, fresh(command(pick, last), parcelId=a), 409)
    b = parcel(owner, command(pick, last, label="BOX-B"))["entityId"]
    prepare_parcel(owner, 501, b, tracking_number="TRAIN-B")
    pending = balances(owner, path, 5, 2, 1, 0, "opening-handoff")
    second = inspection(pending, b)
    handoff(owner, fresh(second, documentId=winner["documentId"]), 409)
    final = handoff(owner, second)
    done = balances(owner, path, 6, 3, 0, 0, "opening-dispatch")
    require(not done["shippingEligible"] and not done["pickLines"] and selected(done, a) == sealed)
    require(selected(done, b)["handoffId"] == final["entityId"] and selected(done, b)["itemCostUsd"] == "0.001")
    require(detail(owner, bin_id)["bin"]["physicalQuantity"] == 1)
    mixed = owner.call(f"receiving/bins/{bin_id}/movements?opening=true")
    opening_position, = mixed["openingInventory"]
    require(mixed["physicalOnHand"] == opening_position["binQuantity"] == opening_position["buildQuantity"] == 1)
    require(opening_position["customerQuantity"] == mixed["freeToBackQuantity"] == 0)
    verify_pages(owner, [opening_position], locationId=bin_id)
    require(opening_position["shippedQuantity"] == 3 and opening_position["shippedItemCost"] == "0.003")
    require(sql("""SELECT on_hand,customer_units,build_units,unclaimed_units,shipped,on_hand_cost=0.001,shipped_cost=0.003
                   FROM brickvault.opening_current_stock WHERE shipped>0""") == "1|0|1|0|3|t|t")
    require(sql("""SELECT count(*),sum(quantity),sum(cost_minor)=0.3,NOT brickvault.pick_tote_conflict(502,'one',true)
                   FROM brickvault.opening_handoff_lines""") == "2|3|t|t")
    # Plain truncation stops at the new shipping foreign key. Even including
    # its dependants must still reach and fail the immutable journal guard.
    require(sql("""
        DO $check$ BEGIN
            TRUNCATE brickvault.opening_handoffs;
            RAISE EXCEPTION 'Expected dispatch references to block truncation';
        EXCEPTION WHEN feature_not_supported THEN
            NULL;
        END $check$;
        SELECT count(*) FROM pg_constraint WHERE contype='f'
          AND conrelid='brickvault.fulfillment_handoff_shipping'::regclass
          AND confrelid='brickvault.opening_handoffs'::regclass
    """) == "1")
    for statement in ("DELETE FROM brickvault.opening_handoffs", "TRUNCATE brickvault.opening_handoffs CASCADE",
                      "UPDATE brickvault.opening_handoffs SET quantity=1"):
        rejects(sql, statement, "immutable_opening_handoff")
    stop(lab)
    start(lab)
    owner = signed_in(Browser, lab)
    require(handoff(owner, winner) == receipt and handoff(owner, second) == final)
    require(done == balances(owner, path, 6, 3, 0, 0, "opening-dispatch"))
    sale(lab, 2, status="CANCELLED")
    cancelled = balances(owner, path, 6, 3, 0, 0, "opening-reconcile")
    require(cancelled["openingParcels"] == done["openingParcels"] and not cancelled["shippingEligible"])
    require(handoff(owner, second) == final and detail(owner, bin_id)["bin"]["physicalQuantity"] == 1)
    after = capture(lab)
    require(after["gates"]["opening_handoffs"] == 2 and "opening_handoffs" in assess(before, after)["changed"])
    require(protected(lab, handoffs=2) == baseline)


def cancellation(lab):
    owner, path, _, _, pick = setup(lab, split=True)
    sale(lab)
    baseline = protected(lab)
    first = submit(owner, pick)
    other = owner.call(path)["sources"][1]
    another = fresh(pick, expectedVersion=1, quantity=1, claimId=other["claimId"],
                    positionId=other["positionId"], binCode=other["binCode"])
    second = submit(owner, another)
    a = parcel(owner, fresh(command(pick, first), expectedVersion=2))["entityId"]
    parcel(owner, fresh(command(another, second), parcelId=a, expectedVersion=3))
    remainder = fresh(command(pick, first, label="BOX-B"), expectedVersion=4)
    b = parcel(owner, remainder)["entityId"]
    for box in (a, b):
        prepare_parcel(owner, 501, box)
    full = owner.call(SHIPPING)
    handoff(owner, inspection(full, a))
    handoff(owner, inspection(full, b), 409)
    partial = balances(owner, path, 6, 2, 1, 0, "opening-handoff")
    require(lab.sql("""SELECT count(DISTINCT position_id),sum(quantity),sum(cost_minor)=0.2
                       FROM brickvault.opening_handoff_lines""", lab.database, "bv_migrator") == "2|2|t")
    pending = inspection(partial, b)
    sale(lab, 2, status="CANCELLED")
    handoff(owner, pending, 409)
    handoff(owner, fresh(pending, expectedOrderRevision=2), 409)
    parcel(owner, fresh(remainder, expectedOrderRevision=2, expectedVersion=6, action="unpack", parcelId=b, packId=b))
    submit(owner, fresh(pick, expectedOrderRevision=2, expectedVersion=7, action="inspect-return",
                        quantity=1, pickId=first["entityId"]))
    stopped = balances(owner, path, 8, 2, 0, 1, "opening-review")
    require(not stopped["shippingEligible"] and selected(stopped, a) == selected(partial, a))
    require(protected(lab, handoffs=1) == baseline)


if __name__ == "__main__":
    for scenario in (verify, cancellation):
        with TemporaryDirectory(prefix="bv-m8-handoff-") as root:
            with isolated_instance(Path(root), "opening-handoff", local_port(probe_listener)) as instance:
                scenario(instance)
    print("Opening handoffs verified with split parcels, exact costs, replay, cancellation and zero simulator writes.")
