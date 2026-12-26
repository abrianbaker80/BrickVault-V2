"""Recheck frozen opening stock after a new filed sale in a large simulated store."""

from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic_ns
from uuid import uuid4

from rehearsal_timing import check_candidate, switch_measurement, timed_rehearsal
from snapshot import digest, encode
from verify_opening_valuation_volume import (Browser, SimulatedOrders, day, download, isolated_instance, local_port,
                                             populate, probe_listener, report, require, running_simulator, sales,
                                             signed_in, store)
from verify_batch import (collect, detail, observe, order_documents, requests, scan, simulator, start, stop)
from verify_opening_reservations import send
from volume_restore import _disconnected, restore_volume

ORDER = "fulfillment/orders/80102"


def opening_sales(orders, market):
    # The invented volume source uses UTC wall times. Re-observe those same orders.
    sales(orders, market, opening_time="2026-01-03T10:00:00+00:00")


def new_sale(orders, market):
    header, items = order_documents(80102)
    for doc in (header, items):
        doc["meta"].update(simulator_batch_count=1, simulator_revision=1)
    when = datetime.now(timezone.utc).isoformat()
    header["data"].update(date_ordered=when, unique_count=1, total_count=3)
    header["data"]["payment"]["date_paid"] = when
    header["data"]["cost"].update(subtotal="3.7500", grand_total="3.7500")
    items["data"] = [[dict(inventory_id=90041, item={"type": "PART", "no": "Training-41"},
                           color_id=2, new_or_used="U", quantity=3, description="Used blue brick",
                           unit_price="1.2500", currency_code="USD")]]
    expected = digest([header["data"], items["data"][0][0]])
    orders.set_documents(80102, header, items)
    orders.record(80102, filed=True)
    with market.lock:
        market.lots[90041]["quantity"] -= 3
    return expected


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
    return key, digest(page)


def check_stock(owner, extra):
    rows = report(owner, day(), day())["openingInventory"]
    bins = download(owner, "positions")
    by_lot = {int(p["inventoryId"]): p for p in rows}
    require(len(bins) == len(rows) == len(by_lot) == 2000)
    require(len({p["positionId"] for p in rows}) == len(rows))
    require(set(by_lot) == {int(b["opening_inventory_id"]) for b in bins} == set(range(90001, 92001)))
    for b in bins:
        lot = int(b["opening_inventory_id"])
        p = by_lot[lot]
        units = 14 if lot <= 90040 else 16
        reserved = (2 if 90041 <= lot <= 90100 else 0) + (extra if lot == 90041 else 0)
        require(p["positionId"] == b["position_id"] and p["runId"] == b["opening_run_id"])
        require(p["binCode"] == b["location_code"] == f"B-{1+(lot-90001)%200:04d}")
        require(p["itemNumber"] == f"Training-{lot-90000}" and p["colorId"] == 2 and p["condition"] == "U")
        require(p["binQuantity"] == p["openQuantity"] == p["originalQuantity"] == int(b["bin_units"]) == units)
        require(p["shippedQuantity"] == p["buildQuantity"] == 0 and not p.get("countShortageOpen"))
        require(p["customerQuantity"] == int(b["buyer_reserved_in_bins"]) == reserved)
        require(p["unclaimedQuantity"] == units - reserved)
        require(p["currency"] == b["currency"] == "USD" and Decimal(p["unitCost"]) == Decimal("0.001"))
        require(Decimal(p["shippedItemCost"]) == 0 and Decimal(p["originalItemCost"]) == Decimal("0.001") * units)
        require(Decimal(p["remainingItemCost"]) == Decimal("0.001") * units)
        require(int(b["known_basis_units"]) == units and b["item_cost_precision"] == "opening-declaration")
        require(Decimal(b["known_item_basis_minor"]) == Decimal("0.1") * units)
    require(sum(Decimal(p["remainingItemCost"]) for p in rows) == Decimal("31.920"))
    require(sum(p["openQuantity"] for p in rows) == 31920)
    require(sum(p["customerQuantity"] for p in rows) == 120 + extra)
    require(sum(int(p["buyer_reserved_in_bins"]) for p in bins) == 120 + extra)
    return digest(by_lot)


def check_orders(owner, body, receipt):
    queue = owner.call("fulfillment/orders?filter=all&limit=100")
    require(queue["counts"] == dict(all=61, ready=60, review=1, shortage=0, pickup=0, closed=0))
    require(queue["nextBefore"] is None)
    require([row["orderId"] for row in queue["orders"]] == ["80102", *map(str, range(80100, 80040, -1))])
    for row in queue["orders"]:
        later = row["orderId"] == "80102"
        require((row["revision"], row["providerStatus"], row["shortage"]) == (1, "PAID", 0))
        require(row["review"] is later and row["nextAction"] == ("opening-protected" if later else "opening-pick"))
    page = owner.call(ORDER)
    protection = page["protection"]
    key = body["commandId"]
    require(receipt["commandId"] == receipt["entityId"] == protection["commandId"] == key)
    require(receipt["kind"] == "fulfillment-opening-reservation" and receipt["revision"] == 1)
    require(owner.call("fulfillment/commands/" + key) == receipt)
    require(protection["positionId"] == body["positionId"] and protection["orderRevision"] == 1)
    require((protection["inventoryId"], protection["binCode"], protection["quantity"]) == ("90041", "B-0041", 3))
    require(page["openingReservations"] == [dict(inventoryId="90041", reserved=3, inBin=3, inTote=0, packed=0, shipped=0)])
    require(page["order"] == queue["orders"][0] and not page["reservationChoices"])
    require([e["id"] for e in page["timeline"] if e["outcome"] == "opening-reserved"] == [key])
    require(owner.call(ORDER + "/dispatch") == dict(steps=[], events=[]))
    return digest([queue, protection])


def exercise_switch(lab):
    """Keep the actual opening, simulator and reservation for an isolated return check."""
    if not __debug__:
        raise RuntimeError("Run the fictional volume rehearsal with assertions enabled.")
    _disconnected(lab, restored=False)
    started = monotonic_ns()
    plan = populate(lab)
    admitted = monotonic_ns()
    orders = SimulatedOrders()
    orders.filed.clear()
    market = store()
    opening_sales(orders, market)
    stop(lab)
    expected_sale = new_sale(orders, market)
    offline = monotonic_ns()
    start(lab)
    owner = signed_in(Browser, lab)
    sweeps = []
    for step in range(3):
        sweeps.append(read_all(lab, owner, orders, market, step))
        print(f"Pass {step+1} complete at {(monotonic_ns()-started)/1e9:.2f}s.", flush=True)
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
    collected = monotonic_ns()
    review, = page["openingDemandReviews"]
    require((review["incrementalQuantity"], review["eligibleUnclaimedQuantity"], review["shortfall"]) == (3, 14, 0))
    choice, = page["reservationChoices"]
    require(choice["quantity"] == 3 and choice["inventoryId"] == "90041")
    body = dict(choice, commandId=str(uuid4()))
    receipt = send(owner, body)
    initial_stock = check_stock(owner, 3)
    reserved = monotonic_ns()
    stop(lab)
    start(lab)
    owner = signed_in(Browser, lab)
    require(send(owner, body) == receipt)
    stock = check_stock(owner, 3)
    require(stock == initial_stock)
    queue = check_orders(owner, body, receipt)
    _disconnected(lab, restored=False)
    counts = lab.sql("""SELECT (SELECT count(*) FROM brickvault.opening_reservations),
                               (SELECT count(*) FROM brickvault.fulfillment_dispatch_steps),
                               (SELECT count(*) FROM brickvault.sim_marketplace_calls WHERE is_read IS NOT TRUE)
                      """, lab.database, "bv_migrator")
    require(counts == "1|0|0")
    finished = monotonic_ns()
    measured = switch_measurement(started=started, admitted=admitted, offline=offline, collected=collected,
                                  reserved=reserved, finished=finished, stock_sha256=stock, queue_sha256=queue,
                                  sweep_hashes=[sha for _, sha in sweeps])
    print(f"Verified 61 orders, a manual edit and one additional reservation in "
          f"{measured['elapsed_ns']/1e9:.2f}s from import.", flush=True)

    def reconcile(rescue):
        restored = signed_in(Browser, rescue)
        require(restored.lineage == owner.lineage)
        require(check_orders(restored, body, receipt) == queue)
        require(send(restored, body) == receipt)
        require(check_orders(restored, body, receipt) == queue and check_stock(restored, 3) == stock)
        for key, expected in sweeps:
            require(digest(detail(restored, key)) == expected)

    return measured, reconcile, plan, orders, market, body, receipt, expected_sale


def _switch(lab):
    return exercise_switch(lab)[:2]


def verify(lab):
    _, reconcile = _switch(lab)
    result = restore_volume(lab, reconcile)
    print(f"Fictional source stop and encrypted capture {result['capture_us']/1e6:.2f}s. "
          f"Fresh cluster through restore, replay and reconciliation {result['restore_us']/1e6:.2f}s. "
          "Preserve 31,920 units and USD 31.920 including 123 reserved. "
          "Publisher held for review. No dispatch or simulator write.", flush=True)
    return result


def _build(lab):
    payload = (lab.path / "release" / "BrickVault.Api.dll").read_bytes()
    require(payload)
    return sha256(payload).hexdigest()


def _record(lab, release, tree):
    build = _build(lab)
    switch, reconcile = _switch(lab)
    require(_build(lab) == build)
    replayed = False

    def checked_replay(rescue):
        nonlocal replayed
        require(not replayed and _build(rescue) == build)
        reconcile(rescue)
        require(_build(rescue) == build)
        replayed = True

    restore = restore_volume(lab, checked_replay)
    require(replayed and _build(lab) == build)
    return timed_rehearsal(switch, restore, release=release, tree=tree, build_sha256=build)


def _run(*, switch_only, candidate=None):
    if not __debug__:
        raise RuntimeError("Run the fictional volume rehearsal with assertions enabled.")
    if candidate is not None:
        require(not switch_only)
        check_candidate(*candidate)
    with TemporaryDirectory(prefix="bv-m8-reservation-volume-") as root:
        with isolated_instance(Path(root), "volume", local_port(probe_listener)) as instance:
            if switch_only:
                return _switch(instance)[0]
            if candidate is not None:
                return _record(instance, *candidate)
            return verify(instance)


def rehearse_switch():
    """Measure only the installed switch exercise in a fresh disposable instance."""
    return _run(switch_only=True)


def main(args):
    if args == ["--switch-only"]:
        print(encode(rehearse_switch()))
    elif len(args) == 3 and args[0] == "--record":
        print(encode(_run(switch_only=False, candidate=args[1:])))
    elif not args:
        _run(switch_only=False)
    else:
        raise SystemExit("Usage: verify_opening_reservation_volume.py [--switch-only | --record RELEASE TREE]")


if __name__ == "__main__":
    main(sys.argv[1:])
