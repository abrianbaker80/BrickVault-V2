"""Ship all sixty outstanding fictional orders without enabling a publisher."""

from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import uuid4

from verify_opening_valuation_volume import (Browser, command, day, download, handoff, inspection,
                                             isolated_instance, local_port, parcel, populate, probe_listener,
                                             report, require, ship, signed_in, submit)
from verify_batch import start, stop
from verify_management_exports import verify_order_export


def send(owner, number):
    order = str(number)
    route = f"fulfillment/orders/{order}/"
    data = owner.call(route + "custody")["opening"]
    source, = data["sources"]
    require(source["itemNumber"] == f"Training-{number-80000}" and source["pickable"] == 2)
    pick = dict(commandId=str(uuid4()), runId=data["runId"], orderId=data["orderId"], expectedVersion=0,
                expectedOrderRevision=1, action="pick", pickId=None, quantity=2, toteCode=f"TOTE-{number}",
                **{k: source[k] for k in ("claimId", "positionId", "binCode", "itemNumber", "colorId", "condition")})
    pack = dict(command(pick, submit(owner, pick), 2, label=f"BOX-{number}"), confirmedOrder=order)
    box = parcel(owner, pack)["entityId"]
    shipping = owner.call(route + "shipping")
    require(shipping["shippingEligible"])
    base = dict(orderId=order, expectedRevision=shipping["revision"], parcelId=box,
                expectedPackVersion=shipping["parcels"][0]["packVersion"],
                expectedAddressReviewId=shipping["addressReviewId"])
    owner.call("fulfillment/documents", "POST", dict(**base, commandId=str(uuid4()), kind="packing",
                                                     format="Letter", expectedPickBasis=None))
    postage = dict(**base, commandId=str(uuid4()), destinationConfirmed=True, existingPostageId=None,
                   carrier="Training", service="Tracked", purchaseReference=f"Fictional-{number}",
                   actualCost=4.875, currency="USD", trackingNumber=f"EXAMPLE-{number}", labelPdf=None)
    owner.call("fulfillment/postage", "POST", postage)
    receipt = dict(inspection(owner.call(route + "shipping"), box), orderId=order, confirmedOrder=order)
    return receipt, handoff(owner, receipt)


def reconcile(lab, owner, since, count):
    end = day()
    data = report(owner, since, end)
    bins = download(owner, "positions")
    positions = data["openingInventory"]
    by_lot = {int(p["inventoryId"]): p for p in positions}
    require(len(positions) == len(bins) == len(by_lot) == 2000)
    require({int(r["opening_inventory_id"]) for r in bins} == set(range(90001, 92001)))
    for row in bins:
        lot = int(row["opening_inventory_id"])
        position = by_lot[lot]
        # The forty earlier packing deductions precede this rehearsal.
        units = 14 if lot <= 90040 + count else 16
        reserved = 2 if 90040 + count < lot <= 90100 else 0
        sent = 2 if 90040 < lot <= 90040 + count else 0
        require(position["positionId"] == row["position_id"])
        require(position["binQuantity"] == position["openQuantity"] == int(row["bin_units"]) == units)
        require(position["customerQuantity"] == int(row["buyer_reserved_in_bins"]) == reserved)
        require(Decimal(row["known_item_basis_minor"]) == Decimal("0.1") * units)
        require(Decimal(position["remainingItemCost"]) == Decimal("0.001") * units)
        require(position["shippedQuantity"] == sent and Decimal(position["shippedItemCost"]) == Decimal("0.001") * sent)

    total, = data["totals"]
    require(total["currency"] == "USD" and total["incompleteOrderCount"] == count)
    require({int(r["orderId"]) for r in data["orderTotals"]} == set(range(80041, 80041 + count)))
    for field, amount in (("knownMerchandise", "2.50"), ("knownCostOfGoods", "-0.002"), ("knownPostage", "-4.875")):
        require(Decimal(total[field]) == Decimal(amount) * count)
    require(all("marketplace-fee" in r["missing"] for r in data["orderTotals"]))
    require(not data["batchTotals"] and not data["purchaseTotals"])
    verify_order_export(owner, since, end, data)
    state = lab.sql("""SELECT (SELECT count(*) FROM brickvault.opening_handoffs),
                          count(*), count(*) FILTER (WHERE state<>'pending'),
                          (SELECT count(*) FROM brickvault.sim_marketplace_calls WHERE is_read IS NOT TRUE)
                       FROM brickvault.fulfillment_dispatch_steps""", lab.database, "bv_migrator")
    require(state == f"{count}|{count*3}|0|0")


def verify(lab):
    started = monotonic()
    populate(lab)
    owner = signed_in(Browser, lab)
    since = day()
    ship(lab, owner)
    for number in range(80042, 80101):
        request, receipt = send(owner, number)
        count = number - 80040
        if count == 30:
            stop(lab)
            start(lab)
            owner = signed_in(Browser, lab)
        if count % 10 == 0:
            require(handoff(owner, request) == receipt)
        if count in (10, 30, 60):
            reconcile(lab, owner, since, count)
            print(f"{count} handoffs reconciled in {monotonic()-started:.1f}s including setup, collection and checks.",
                  flush=True)


if __name__ == "__main__":
    with TemporaryDirectory(prefix="bv-m8-batch-handoff-") as root:
        with isolated_instance(Path(root), "shipments", local_port(probe_listener)) as instance:
            verify(instance)
    print("60 handoffs, 31,800 remaining units and 180 pending dispatch steps verified. Zero simulator writes.")
