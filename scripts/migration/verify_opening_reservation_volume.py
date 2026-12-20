"""Recheck frozen opening stock after a new filed sale in a large simulated store."""

from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import uuid4

from verify_opening_valuation_volume import (Browser, SimulatedOrders, day, download, isolated_instance, local_port,
                                             populate, probe_listener, report, require, running_simulator, sales,
                                             signed_in, store)
from verify_batch import (collect, detail, observe, order_documents, requests, scan, simulator, start, stop)
from verify_opening_reservations import send

ORDER = "fulfillment/orders/80102"


def new_sale(orders, market):
    header, items = order_documents(80102)
    for doc in (header, items):
        doc["meta"].update(simulator_batch_count=1, simulator_revision=1)
    when = datetime.now(timezone.utc).isoformat()
    header["data"].update(date_ordered=when, unique_count=1, total_count=3)
    header["data"]["payment"]["date_paid"] = when
    header["data"]["cost"]["subtotal"] = "3.7500"
    items["data"] = [[dict(inventory_id=90041, item={"type": "PART", "no": "Training-41"},
                           color_id=2, new_or_used="U", quantity=3, description="Used blue brick",
                           unit_price="1.2500", currency_code="USD")]]
    orders.set_documents(80102, header, items)
    orders.record(80102, filed=True)
    with market.lock:
        market.lots[90041]["quantity"] -= 3


def read_all(lab, owner, orders, market, step):
    with running_simulator(orders) as port, simulator(market) as inventory_port:
        offset = len(orders.requests)
        attempt = scan(lab, port, str(uuid4()))
        require(orders.requests[offset:] == requests(False, True))
        require(attempt["status"] == "complete")
        require([(r["filed"], r["orderCount"]) for r in attempt["scopes"]] == [(False, 30), (True, 31)])
        for number in [*range(80041, 80101), 80102]:
            result = collect(lab, port, order_id=number)
            require((result["orderId"], result["status"], result["revision"]) ==
                    (str(number), "accepted" if step == 0 else "unchanged", 1))
        require(not owner.call(ORDER)["reservationChoices"])
        offset = len(market.requests)
        key = str(uuid4())
        result = observe(lab, inventory_port, key)
        market.check_reads(offset)
        page = detail(owner, key)
        require(result["status"] == "complete" and page["attempt"] == result)
        require({int(r["inventoryId"]): r["quantity"] for r in page["lots"]} ==
                {n: lot["quantity"] for n, lot in market.lots.items()})
    require(all(r[0] == "GET" for r in orders.requests + market.requests))


def check_stock(owner, extra):
    rows = report(owner, day(), day())["openingInventory"]
    bins = download(owner, "positions")
    by_lot = {int(p["inventoryId"]): p for p in rows}
    require(len(bins) == len(rows) == len(by_lot) == 2000)
    require(set(by_lot) == {int(b["opening_inventory_id"]) for b in bins} == set(range(90001, 92001)))
    for b in bins:
        lot = int(b["opening_inventory_id"])
        p = by_lot[lot]
        units = 14 if lot <= 90040 else 16
        reserved = (2 if 90041 <= lot <= 90100 else 0) + (extra if lot == 90041 else 0)
        require(p["positionId"] == b["position_id"])
        require(p["openQuantity"] == int(b["bin_units"]) == units)
        require(p["customerQuantity"] == int(b["buyer_reserved_in_bins"]) == reserved)
        require(p["unclaimedQuantity"] == units - reserved)
        require(Decimal(p["remainingItemCost"]) == Decimal("0.001") * units)
        require(Decimal(b["known_item_basis_minor"]) == Decimal("0.1") * units)
    require(sum(Decimal(p["remainingItemCost"]) for p in rows) == Decimal("31.920"))
    require(sum(p["openQuantity"] for p in rows) == 31920)
    require(sum(p["customerQuantity"] for p in rows) == 120 + extra)
    require(sum(int(p["buyer_reserved_in_bins"]) for p in bins) == 120 + extra)


def verify(lab):
    populate(lab)
    orders = SimulatedOrders()
    orders.filed.clear()
    market = store()
    sales(orders, market)
    stop(lab)
    new_sale(orders, market)
    begun = monotonic()
    start(lab)
    owner = signed_in(Browser, lab)
    for step in range(3):
        read_all(lab, owner, orders, market, step)
        print(f"Pass {step+1} complete at {monotonic()-begun:.2f}s.", flush=True)
        page = owner.call(ORDER)
        if step == 0:
            require(not page["reservationChoices"])
            stop(lab)
            with market.lock:
                market.lots[90042]["quantity"] -= 1
            start(lab)
            owner = signed_in(Browser, lab)
        elif step == 1:
            require(not page["reservationChoices"])
            check_stock(owner, 0)
    review, = page["openingDemandReviews"]
    require((review["incrementalQuantity"], review["eligibleUnclaimedQuantity"], review["shortfall"]) == (3, 14, 0))
    choice, = page["reservationChoices"]
    require(choice["quantity"] == 3 and choice["inventoryId"] == "90041")
    body = dict(choice, commandId=str(uuid4()))
    receipt = send(owner, body)
    check_stock(owner, 3)
    stop(lab)
    start(lab)
    owner = signed_in(Browser, lab)
    require(send(owner, body) == receipt)
    check_stock(owner, 3)
    page = owner.call(ORDER)
    require(page["protection"]["commandId"] == body["commandId"] and not page["reservationChoices"])
    require(page["order"]["nextAction"] == "opening-protected")
    counts = lab.sql("""SELECT (SELECT count(*) FROM brickvault.opening_reservations),
                               (SELECT count(*) FROM brickvault.fulfillment_dispatch_steps),
                               (SELECT count(*) FROM brickvault.sim_marketplace_calls WHERE is_read IS NOT TRUE)
                      """, lab.database, "bv_migrator")
    require(counts == "1|0|0")
    print(f"Verified 61 orders, a manual edit and one additional reservation in {monotonic()-begun:.2f}s.")


if __name__ == "__main__":
    with TemporaryDirectory(prefix="bv-m8-reservation-volume-") as root:
        with isolated_instance(Path(root), "volume", local_port(probe_listener)) as instance:
            verify(instance)
