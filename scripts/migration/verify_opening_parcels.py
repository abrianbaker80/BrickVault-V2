"""Verify opening pack custody through the installed API in fresh, fictional labs."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from verify_opening_picks import (Browser, assess, capture, detail, fresh, isolated_instance, local_port,
                                  probe_listener, rejects, require, sale, setup, signed_in, start, stop, submit)


ROUTE = "fulfillment/opening-packs"
ORDER = "fulfillment/orders/501"


def parcel(client, data, status=200):
    return client.call(ROUTE, "POST", data, expected=status)


def command(pick, receipt, quantity=1, label="BOX-A"):
    body = fresh(pick, expectedVersion=receipt["revision"], action="pack", confirmedOrder="501",
                 pickId=receipt["entityId"], packId=None, parcelId=None, parcelLabel=label, quantity=quantity)
    del body["binCode"]
    return body


def balances(client, path, *, version, loose, packed, available, ready=True):
    page = client.call(path)
    require(page["remoteOrder"] == "501" and page["version"] == version == len(page["events"]))
    require(client.call(ORDER + "/custody")["opening"] == page)
    order = client.call(ORDER)
    require(order["openingReservations"] == [dict(inventoryId="999", reserved=3, inBin=3-loose-packed,
                                                   inTote=loose, packed=packed, shipped=0)])
    if not ready:
        action = "opening-unpack" if packed else "opening-inspect" if loose else "opening-review"
        require(order["order"]["nextAction"] == action and order["order"]["review"])
        require(all(row["reserved"] == 0 for row in order["lines"]))
    require(sum(s["reserved"] for s in page["sources"]) == 3)
    require(sum(s["inTote"] for s in page["sources"]) == sum(e["remainingInTote"] for e in page["events"]) == loose)
    require(sum(s["packed"] for s in page["sources"]) == sum(e["remainingInParcel"] for e in page["events"]) == packed)
    require(sum(s["pickable"] for s in page["sources"]) == available)
    require(all(s["status"] == ("ready" if ready else "review") for s in page["sources"]))
    require(all(e["costUsd"] == f"0.{e['quantity']:03d}" for e in page["events"]))
    return page


def pack_recovery(lab):
    def sql(command):
        return lab.sql(command, lab.database, "bv_migrator")

    owner, path, bin_id, _, pick = setup(lab)
    sale(lab)
    pick["quantity"] = 3
    hold = submit(owner, pick)
    pack = command(pick, hold, 2)
    before = capture(lab)
    Browser(lab).call(ROUTE, "POST", pack, expected=401)
    owner.call(ROUTE, "POST", pack, expected=409, headers={"X-Workspace-Id": str(uuid4())})
    for key in ("parcelId", "packId", "colorId", "confirmedOrder"):
        parcel(owner, {k: v for k, v in pack.items() if k != key}, 400)
    for change in (dict(parcelLabel=" "), dict(confirmedOrder="0501"), dict(packId=str(uuid4())),
                   dict(action="unpack"), dict(action="pick"), dict(quantity=0), dict(parcelLabel=" BOX")):
        parcel(owner, fresh(pack, **change), 400)
    for change in (dict(confirmedOrder="502"), dict(toteCode="WRONG"), dict(pickId=str(uuid4())),
                   dict(itemNumber="Other"), dict(colorId=0), dict(condition="N"), dict(quantity=4),
                   dict(parcelId=str(uuid4())), dict(expectedOrderRevision=2), dict(expectedVersion=2)):
        parcel(owner, fresh(pack, **change), 409)
    balances(owner, path, version=1, loose=3, packed=0, available=0)

    # Two sessions observe the same tote. A committed retry has the same receipt.
    peer = signed_in(Browser, lab)
    with ThreadPoolExecutor(2) as pool:
        first, retry = pool.map(lambda c: parcel(c, pack), (owner, peer))
    require(first == retry and first["kind"] == "fulfillment-opening-pack" and first["revision"] == 2)
    require(parcel(owner, dict(pack, quantity=1), 409)["code"] == "command_mismatch")
    require(parcel(owner, fresh(pack), 409)["code"] == "opening_pick_stale")
    a = first["entityId"]
    page = balances(owner, path, version=2, loose=1, packed=2, available=0)
    require(page["events"][1]["parcelId"] == a and page["events"][1]["remainingInParcel"] == 2)
    require(detail(owner, bin_id)["bin"]["physicalQuantity"] == 1)
    require(sql("SELECT count(*) FROM brickvault.fulfillment_parcels") == "0")
    rejects(sql, f"""INSERT INTO brickvault.fulfillment_parcels(id,order_id,tote_code,label)
                     VALUES('{uuid4()}',71111,'OTHER','box-a')""", "opening_parcel_conflict")
    put = fresh(pick, action="inspect-return", pickId=hold["entityId"], quantity=2, expectedVersion=2)
    submit(owner, put, 409)
    for change in (dict(parcelLabel="box-a"), dict(parcelId=a, parcelLabel="WRONG"), dict(parcelId=a, quantity=2)):
        parcel(owner, fresh(pack, **({"quantity": 1, "expectedVersion": 2} | change)), 409)

    # Different commands race for the last piece. The losing scan must not create a parcel.
    candidates = [fresh(pack, expectedVersion=2, quantity=1, parcelLabel="BOX-B") for _ in range(2)]
    with ThreadPoolExecutor(2) as pool:
        replies = list(pool.map(lambda c, data: parcel(c, data, (200, 409)), (owner, peer), candidates))
    second, = [r for r in replies if r.get("revision") == 3]
    require(len([r for r in replies if r.get("code") == "opening_pick_stale"]) == 1)
    b = second["entityId"]
    full = balances(owner, path, version=3, loose=0, packed=3, available=0)
    require(owner.call(ORDER)["order"]["nextAction"] == "opening-packed")
    require(not owner.call(ORDER + "/custody")["parcels"])
    require(owner.call("fulfillment/orders?filter=review")["counts"]["ready"] == 0)
    submit(owner, fresh(put, quantity=1, expectedVersion=3), 409)
    stop(lab)
    start(lab)
    owner = signed_in(Browser, lab)
    require(owner.call(path) == full and parcel(owner, pack) == first)
    require(owner.call("fulfillment/commands/" + first["commandId"]) == first)
    require(submit(owner, pick) == hold)

    unpack = fresh(pack, expectedVersion=3, quantity=1, parcelId=a, packId=a, action="unpack")
    for change in (dict(parcelId=b), dict(packId=b), dict(parcelLabel="BOX-B"), dict(quantity=3),
                   dict(toteCode="OTHER"), dict(pickId=a), dict(condition="N")):
        parcel(owner, fresh(unpack, **change), 409)
    require(parcel(owner, unpack) == parcel(owner, unpack))
    balances(owner, path, version=4, loose=1, packed=2, available=0)
    again = fresh(pack, expectedVersion=4, quantity=1, parcelId=b, parcelLabel="BOX-B")
    third = parcel(owner, again)
    balances(owner, path, version=5, loose=0, packed=3, available=0)
    require(sql("""SELECT sum(quantity),sum(cost_minor)=0.3,range_agg(slots)
                   FROM brickvault.opening_parcel_balances""") == "3|t|{[1,4)}")
    require(sql("SELECT count(*) FROM brickvault.opening_loose_balances") == "0")

    # A new provider revision blocks packing, but permits inspection into the same tote.
    sale(lab, 2, status="CANCELLED")
    require(owner.call(ORDER)["order"]["nextAction"] == "opening-unpack")
    balances(owner, path, version=5, loose=0, packed=3, available=0, ready=False)
    parcel(owner, fresh(unpack, expectedVersion=5), 409)
    parcel(owner, fresh(unpack, expectedVersion=5, expectedOrderRevision=2))
    require(parcel(owner, fresh(again, expectedVersion=6, expectedOrderRevision=2), 409)["code"] == "opening_pick_review")
    parcel(owner, fresh(unpack, expectedVersion=6, expectedOrderRevision=2), 409)
    for version, event in enumerate((b, third["entityId"]), 6):
        parcel(owner, fresh(unpack, expectedVersion=version, expectedOrderRevision=2,
                            packId=event, parcelId=b, parcelLabel="BOX-B"))
    require(owner.call(ORDER)["order"]["nextAction"] == "opening-inspect")
    balances(owner, path, version=8, loose=3, packed=0, available=0, ready=False)
    require(detail(owner, bin_id)["bin"]["physicalQuantity"] == 1)
    submit(owner, fresh(put, expectedVersion=8, expectedOrderRevision=2, quantity=3))
    balances(owner, path, version=9, loose=0, packed=0, available=0, ready=False)
    require(detail(owner, bin_id)["bin"]["physicalQuantity"] == 4)
    require(sql("""SELECT count(*),sum(CASE WHEN action IN ('pick','pack') THEN cost_minor ELSE -cost_minor END)=0
                   FROM brickvault.opening_pick_events JOIN brickvault.audit USING(command_id)""") == "9|t")
    require(sql("""SELECT (SELECT count(*) FROM brickvault.fulfillment_events),
                          (SELECT count(*) FROM brickvault.fulfillment_postage),
                          (SELECT count(*) FROM brickvault.fulfillment_shipping_documents),
                          (SELECT count(*) FROM brickvault.fulfillment_dispatch_steps),
                          (SELECT count(*) FROM brickvault.financial_settlement_entries),
                          (SELECT count(*) FROM brickvault.jobs JOIN brickvault.opening_pick_events USING(command_id))
                """) == "0|0|0|0|0|0")
    after = capture(lab)
    require(after["gates"]["opening_pick_events"] == 9 and assess(before, after)["branch"] == "preserve")


def split_parcel(lab):
    owner, path, a, _, pick = setup(lab, hold=False, split=True)
    sale(lab)
    first = submit(owner, pick)
    other = owner.call(path)["sources"][1]
    pick_b = fresh(pick, claimId=other["claimId"], positionId=other["positionId"],
                   binCode="A-02", quantity=1, expectedVersion=1)
    second = submit(owner, pick_b)
    balances(owner, path, version=2, loose=3, packed=0, available=0)
    require(owner.call(ORDER)["order"]["nextAction"] == "opening-pack")
    require(owner.call("fulfillment/orders?filter=ready")["counts"]["ready"] == 1)

    # Close a missing command before a delayed request can place stock in a parcel.
    delayed = fresh(command(pick, first, 2), expectedVersion=2)
    closure = dict(commandId=delayed["commandId"], orderId="501", originalKind="fulfillment-opening-pack",
                   clientDigest="e"*64, reason="Inspected empty parcel and both picks in the tote")
    result = owner.call("fulfillment/closures", "POST", closure)
    require(result["kind"] == "fulfillment-closure" and owner.call("fulfillment/closures", "POST", closure) == result)
    require(parcel(owner, delayed, 409)["code"] == "command_mismatch")
    body = fresh(delayed)
    packed = parcel(owner, body)
    box = packed["entityId"]
    require(owner.call("fulfillment/closures", "POST", dict(closure, commandId=body["commandId"])) == packed)
    add = fresh(command(pick_b, second), expectedVersion=3, parcelId=box)
    parcel(owner, fresh(add, pickId=first["entityId"]), 409)
    addition = parcel(owner, add)
    page = balances(owner, path, version=4, loose=0, packed=3, available=0)
    require([s["packed"] for s in page["sources"]] == [2, 1])
    require([e["parcelId"] for e in page["events"][2:]] == [box, box])
    require(owner.call(ORDER)["order"]["nextAction"] == "opening-packed")
    require(detail(owner, a)["bin"]["physicalQuantity"] == 0)

    # Retiring a now-empty shelf does not strand the parcel or permit a blind bin return.
    owner.call("locations/archives", "POST", dict(commandId=str(uuid4()), locationId=a, expectedRevision=2,
               confirmedLabel="A-01", reason="Retire an empty bin", expectedPhysicalQuantity=0, expectedPositionCount=0))
    remove = fresh(body, action="unpack", parcelId=box, packId=box, expectedVersion=4)
    parcel(owner, fresh(remove, packId=addition["entityId"], quantity=1), 409)
    parcel(owner, remove)
    page = balances(owner, path, version=5, loose=2, packed=1, available=0, ready=False)
    require([s["packed"] for s in page["sources"]] == [0, 1])
    back = fresh(pick, action="inspect-return", pickId=first["entityId"], expectedVersion=5)
    require(submit(owner, back, 409)["code"] == "location_destination_archived")
    require(owner.call(path) == page)


if __name__ == "__main__":
    with TemporaryDirectory(prefix="bv-m8-parcels-") as root:
        for exercise in (pack_recovery, split_parcel):
            with isolated_instance(Path(root), exercise.__name__, local_port(probe_listener)) as instance:
                exercise(instance)
    print("Opening parcels, inspected unpacking and split order custody verified.")
