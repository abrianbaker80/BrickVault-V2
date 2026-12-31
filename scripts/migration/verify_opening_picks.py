"""Pick a fictional opening claim through Workbench and the installed order collector."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from effect_boundary import assess, capture
from ledger import _apply_with_custody, local_port
from opening_stock import admit, preview
from values import require
from verify_batch import (Browser, collect, isolated_instance, order_documents, probe_listener,
                          running_simulator, scan, signed_in, SimulatedOrders, start, stop)
from verify_opening_cost import _terms
from verify_opening_custody import example, opening_plan, snapshot
from verify_opening_register import verify_pages
from verify_opening_stock import rejects, settle_setup

from verify_add_part import ADD_PART, CAPACITY, bin_with_capacity
from verify_bin_locks import LOCKS, lock
from verify_financial_reports import day, report
from verify_fulfillment_custody import after_admission_busy, discovery_was_busy
from verify_intake_receiving import item
from verify_location_registry import detail
from verify_management_exports import download


ROUTE = "fulfillment/opening-picks"


def sale(lab, version=1, *, status="PAID", color=2, method="Sample parcel", quantity=3,
         payment="Received", currency="USD", subtotal=None, complete_terms=False):
    header, lines = order_documents(501)
    for doc in (header, lines):
        doc["meta"].update(simulator_batch_count=1, simulator_revision=version)
    header["data"].update(unique_count=1, total_count=quantity, status=status)
    header["data"]["shipping"]["method"] = method
    header["data"]["payment"]["status"] = payment
    header["data"]["cost"]["subtotal"] = subtotal or f"{4*quantity}.0000"
    if complete_terms:
        header["data"]["cost"].update(shipping="0.0000", coupon="0.0000",
                                      grand_total=header["data"]["cost"]["subtotal"])
    lines["data"] = [[dict(inventory_id=999, item={"type": "PART", "no": "Fiction-1"}, color_id=color,
                            new_or_used="U", quantity=quantity, description="Training", unit_price="4.0000",
                            currency_code=currency)]]
    orders = SimulatedOrders()
    orders.filed.clear()
    orders.set_documents(501, header, lines)
    orders.record(501, filed=False)
    with running_simulator(orders) as port:
        if version == 1:
            require(after_admission_busy(lambda key: scan(lab, port, key), discovery_was_busy)["status"] == "complete")
        result = after_admission_busy(lambda key: collect(lab, port, key, order_id=501),
                                      lambda r: (r["status"], r["reason"]) == ("deferred", "admission-busy"))
    require(result["status"] == "accepted" and result["revision"] == version)
    require(all(method == "GET" for method, _, _ in orders.requests))
    return header, lines


def setup(lab, *, hold=True, split=False, prior_attempt=False, admit_stock=admit, second_bin_units=1):
    bundle = example()
    s = bundle["sources"]
    if prior_attempt:
        step = example(interrupted=True)["sources"]["order_fulfillment_steps"]["rows"][0]
        s["order_fulfillment_steps"]["rows"].append(dict(step, order_id=15))
    if not hold:
        s["reserved_inventory"]["rows"].clear()
    s["inventory_items"]["rows"][0]["quantity"] = 3 + int(hold) + second_bin_units
    s["inventory_locations"]["rows"][1]["quantity"] = second_bin_units
    s["inventory_locations"]["rows"][0]["quantity"] = 3 + int(hold)
    s["orders"]["rows"][0]["total_amount"] = "12.00"
    s["order_items"]["rows"][0].update(quantity=3, quantity_reserved=3)
    claims = s["order_item_allocations"]["rows"]
    claims[0]["quantity_reserved"] = 3
    if split:
        s["inventory_items"]["rows"][0]["quantity"] -= 1
        s["inventory_locations"]["rows"][0]["quantity"] -= 1
        claims[0]["quantity_reserved"] = 2
        claims.append(dict(claims[0], allocation_id=72, inventory_location_id=32, quantity_reserved=1))
    if prior_attempt:
        # An unresolved attempt already excludes the lot before admission.
        # A recorded local completion clears that earlier fence but cannot
        # establish that another pick is safe for this paid order.
        unresolved = opening_plan(snapshot(bundle))
        require(unresolved["lines"][0]["reasons"] == ["unresolved_dispatch"])
        s["order_fulfillment_steps"]["rows"][0].update(state="COMPLETED", has_remote_result=True,
                                                      has_completed_at=True)
    plan = opening_plan(snapshot(bundle))
    if prior_attempt:
        require(not plan["lines"][0]["reasons"])
    run = plan["runs"][0]["run_id"]
    order = plan["orders"][0]["order_id"]
    _apply_with_custody(lab, lab.database, plan, opening_cost=_terms(plan, "parts", "0.001"))
    owner = signed_in(Browser, lab)
    a = bin_with_capacity(owner, "A-01", 4)
    bin_with_capacity(owner, "A-02", second_bin_units)
    part = item(owner, "part", "Fiction-1", "Training plate", 2)
    path = f"{ROUTE}/{run}/{order}"
    owner.call(path, expected=404)
    admit_stock(lab, run, preview(lab, run)["reviewed_sha256"])
    page = owner.call(path)
    source = page["sources"][0]
    require(page["orderRevision"] == page["version"] == source["pickable"] == 0 and source["status"] == "review")
    request = dict(commandId=str(uuid4()), runId=run, orderId=order, claimId=source["claimId"],
                   positionId=source["positionId"], expectedOrderRevision=1, expectedVersion=0, action="pick",
                   binCode="A-01", toteCode="ONE", condition="U", itemNumber="Fiction-1", colorId=2, quantity=2, pickId=None)
    settle_setup(owner)
    return owner, path, a, part, request


def fresh(body, **changes):
    return dict(body, commandId=str(uuid4()), **changes)


def submit(client, body, expected=200):
    return client.call(ROUTE, "POST", body, expected=expected, headers=CAPACITY)


def check_position_export(owner, pick, expected):
    """Compare (bin units, buyer reservations in bin, build holds) with the two reviewed positions."""
    today = day()
    positions = report(owner, today, today)["openingInventory"]
    by_bin = {p["binCode"]: p for p in positions}
    require(len(positions) == len(by_bin) == len(expected) and by_bin.keys() == expected.keys())
    require(by_bin[pick["binCode"]]["positionId"] == pick["positionId"])
    verify_pages(owner, [p for p in positions if p["binQuantity"]], limit=1)
    for code, (units, _, _) in expected.items():
        position = by_bin[code]
        if not units:
            verify_pages(owner, [], locationId=position["locationId"])
            key = position["positionId"]
            for term in (key, key.replace("-", "").upper(), "{" + key + "}", "(" + key.upper() + ")"):
                verify_pages(owner, [position], q=term)
            verify_pages(owner, [], q=key[:-1])
            verify_pages(owner, [position], positionId=position["positionId"])
        require(position["binQuantity"] == units and position["runId"] == pick["runId"])
        result = owner.call("receiving/bins/" + position["locationId"] + "/movements?opening=true")
        require(result["complete"] and result["physicalOnHand"] == units and not result["positions"])
        require(result["openingInventory"] == [position] and result["freeToBackQuantity"] == 0)
        require(units - position["unclaimedQuantity"] - position["buildQuantity"] == expected[code][1])

    # Empty positions still have valuation history but never produce a bin CSV detail.
    rows = download(owner, "positions")
    require(sorted(r["location_code"] for r in rows) == sorted(k for k, v in expected.items() if v[0]))
    for row in rows:
        code = row["location_code"]
        position = by_bin[code]
        units, reserved, held = expected[code]
        require((row["origin"], row["opening_run_id"], row["opening_inventory_id"]) ==
                ("opening", pick["runId"], "999"))
        require((row["position_id"], row["location_id"]) == (position["positionId"], position["locationId"]))
        require(all(row[key] == "" for key in ("purchase_id", "purchase_reference", "delivery_id", "delivery_reference",
                                               "origin_placement_id", "known_landed_adjustment_minor",
                                               "landed_coverage_complete")))
        require((row["currency"], row["item_cost_precision"]) == ("USD", "opening-declaration"))
        require(int(row["bin_units"]) == int(row["known_basis_units"]) == units)
        require(Decimal(row["known_item_basis_minor"]) == Decimal("0.1") * units)
        require((int(row["buyer_reserved_in_bins"]), int(row["build_hold_units"])) == (reserved, held))
        require(row["offer_backed_units"] == row["quarantined_units"] == "0")


def verify(lab):
    def sql(query):
        return lab.sql(query, lab.database, "bv_migrator")

    owner, path, a, part, pick = setup(lab)

    def check_bins(reserved):
        # A-01 also has a build hold. The other bin holds one unclaimed piece.
        check_position_export(owner, pick, {"A-01": (reserved+1, reserved, 1), "A-02": (1, 0, 0)})

    Browser(lab).call(path, expected=401)
    owner.call(path, headers={"X-Workspace-Id": str(uuid4())}, expected=409)
    submit(owner, pick, 409)
    sale(lab)
    peer = signed_in(Browser, lab)
    before = capture(lab)
    source, = owner.call(path)["sources"]
    require((source["reserved"], source["pickable"], source["inTote"], source["unitCostUsd"]) == (3, 3, 0, "0.001"))
    require(source["status"] == "ready")
    check_bins(3)
    route = "fulfillment/orders"
    queue = owner.call(route + "?filter=ready")
    require(queue["counts"]["ready"] == 1 and queue["counts"]["shortage"] == queue["counts"]["review"] == 0)
    require(queue["orders"][0]["nextAction"] == "opening-pick" and queue["orders"][0]["shortage"] == 0)
    line, = owner.call(route + "/501")["lines"]
    require((line["reserved"], line["shortfall"], line["reason"], line["sources"]) == (3, 0, None, []))
    for change in (dict(binCode="A-02"), dict(quantity=4), dict(condition="N"), dict(itemNumber="Other"),
                   dict(colorId=0), dict(claimId=str(uuid4())),
                   dict(positionId=str(uuid4())), dict(orderId=str(uuid4())), dict(expectedOrderRevision=2)):
        submit(owner, fresh(pick, **change), 409)
    submit(owner, fresh(pick, pickId=str(uuid4())), 400)
    submit(owner, fresh(pick, action="inspect-return"), 400)
    rejects(sql, "INSERT INTO brickvault.sim_lot_bindings(inventory_id) VALUES(999)", "sim_lot_interval")
    require(not owner.call(path)["events"])

    with ThreadPoolExecutor(2) as pool:
        one, two = pool.map(lambda client: submit(client, pick), (owner, peer))
    require(one == two and one["kind"] == "fulfillment-opening-pick" and one["revision"] == 1)
    require(submit(owner, dict(pick, quantity=1), 409)["code"] == "command_mismatch")
    require(submit(owner, fresh(pick), 409)["code"] == "opening_pick_stale")
    require(detail(owner, a)["bin"]["physicalQuantity"] == 2)
    require(owner.call(f"{ADD_PART}/bins?catalogId={part}&catalogRevision=1&quantity=2")["bins"][0]["remainingQuantity"] == 2)
    placed = owner.call(path)
    require(owner.call("fulfillment/orders/501/custody")["opening"] == placed)
    require(owner.call("fulfillment/commands/" + pick["commandId"]) == one)
    require(placed["events"][0]["costUsd"] == "0.002" and placed["sources"][0]["pickable"] == 1)
    check_bins(1)
    stop(lab)
    start(lab)
    owner = signed_in(Browser, lab)
    require(submit(owner, pick) == one and owner.call(path) == placed)

    put = fresh(pick, action="inspect-return", pickId=one["entityId"], expectedVersion=1, quantity=1)
    for change in (dict(pickId=str(uuid4())), dict(quantity=3), dict(toteCode="OTHER"), dict(binCode="A-02"),
                   dict(condition="N")):
        submit(owner, fresh(put, **change), 409)
    other = item(owner, "part", "Fiction-2", "Second training part", 2)
    owner.call(LOCKS, "POST", lock(a, 0, other))
    require(submit(owner, put, 409)["code"] == "opening_pick_bin")
    owner.call(LOCKS, "POST", lock(a, 1))
    for revision, limit in ((2, 2), (3, 4)):
        owner.call("locations/capacities", "POST", dict(commandId=str(uuid4()), expectedRevision=revision,
                   locationId=a, pieceLimit=limit, reason="Recheck space before returning stock"))
        if limit == 2:
            require(owner.call(ROUTE, "POST", put, expected=409)["code"] == "quantity_unavailable")
            refused = submit(owner, put, 409)
            require(refused["code"] == "location_capacity_exceeded" and refused["capacity"]["remainingQuantity"] == 0)
    require(submit(owner, put)["revision"] == 2)
    require(detail(owner, a)["bin"]["physicalQuantity"] == 3)
    partial = owner.call(path)
    require([e["remainingInTote"] for e in partial["events"]] == [1, 0])
    require(partial["events"][1]["costUsd"] == "0.001")
    check_bins(2)
    # Spend the returned slot again. Two different scans target one version.
    with ThreadPoolExecutor(2) as pool:
        replies = list(pool.map(lambda client: submit(client, fresh(pick, expectedVersion=2), (200, 409)),
                                (owner, signed_in(Browser, lab))))
    winner, = [r for r in replies if r.get("revision") == 3]
    require(len([r for r in replies if r.get("code") == "opening_pick_stale"]) == 1)
    require(detail(owner, a)["bin"]["physicalQuantity"] == 1)
    ready = owner.call(route + "?filter=ready")
    require(ready["orders"][0]["nextAction"] == "opening-pack" and ready["counts"]["ready"] == 1)
    history = owner.call(route + "/501")["timeline"]
    require(sum(e["kind"] == "custody" for e in history) == 3)
    require(sql("""SELECT sum(quantity),sum(cost_minor)=0.300,range_agg(slots)
                   FROM brickvault.opening_pick_balances""") == "3|t|{[1,4)}")
    require(sql("SELECT sum(build_units) FROM brickvault.opening_position_custody") == "1")
    check_bins(0)

    # Cancellation stops new picks. Only inspected, original tote slots can
    # return to the bin, and the reservation remains until a separate release.
    sale(lab, 2, status="CANCELLED")
    changed = owner.call(path)
    require(owner.call(route + "/501")["order"]["nextAction"] == "opening-inspect")
    require(changed["orderRevision"] == 2 and changed["sources"][0]["status"] == "review")
    check_bins(0)
    require(submit(owner, fresh(put, expectedVersion=3), 409)["code"] == "opening_pick_stale")
    require(submit(owner, fresh(pick, expectedVersion=3, expectedOrderRevision=2), 409)["code"] == "opening_pick_review")
    submit(owner, fresh(put, expectedVersion=3, expectedOrderRevision=2))
    check_bins(1)
    submit(owner, fresh(put, expectedVersion=4, expectedOrderRevision=2), 409)
    last = fresh(put, expectedVersion=4, expectedOrderRevision=2, pickId=winner["entityId"], quantity=2)
    require(submit(owner, last) == submit(owner, last))
    final = owner.call(path)
    require(len(final["events"]) == final["version"] == 5)
    row, = final["sources"]
    require((row["reserved"], row["inTote"], row["pickable"]) == (3, 0, 0))
    require(detail(owner, a)["bin"]["physicalQuantity"] == 4)
    check_bins(3)
    require(sql("SELECT count(*) FROM brickvault.opening_pick_balances") == "0")
    require(sql("""SELECT count(*),sum(CASE WHEN action='pick' THEN cost_minor ELSE -cost_minor END)=0
                   FROM brickvault.opening_pick_events JOIN brickvault.audit USING(command_id)""") == "5|t")
    require(sql("""SELECT (SELECT count(*) FROM brickvault.purchases),
                          (SELECT count(*) FROM brickvault.offers),
                          (SELECT count(*) FROM brickvault.fulfillment_events),
                          (SELECT count(*) FROM brickvault.financial_settlement_entries),
                          (SELECT count(*) FROM brickvault.sim_publication_intents),
                          (SELECT count(*) FROM brickvault.sim_customer_demand_allocations),
                          (SELECT count(*) FROM brickvault.jobs JOIN brickvault.opening_pick_events USING(command_id))
                """) == "0|0|0|0|0|0|0")
    # Shipping documents and postage now reference the pick journal. PostgreSQL
    # rejects a standalone TRUNCATE before invoking the immutable-history trigger.
    require(sql("""
        DO $check$
        BEGIN
            TRUNCATE brickvault.opening_pick_events;
            RAISE EXCEPTION 'Expected a dependent shipping table to prevent truncation';
        EXCEPTION WHEN feature_not_supported THEN
            NULL;
        END $check$;
        SELECT count(*) FROM pg_constraint
        WHERE contype='f' AND confrelid='brickvault.opening_pick_events'::regclass
          AND conrelid IN ('brickvault.fulfillment_shipping_documents'::regclass,
                           'brickvault.fulfillment_postage'::regclass)
    """) == "2")
    # Including the dependants reaches the trigger. Require its exact rejection.
    for statement in ("DELETE FROM brickvault.opening_pick_events", "TRUNCATE brickvault.opening_pick_events CASCADE",
                      "UPDATE brickvault.opening_pick_events SET quantity=1"):
        rejects(sql, statement, "immutable_opening_pick")
    after = capture(lab)
    require(after["gates"]["opening_pick_events"] == 5 and assess(before, after)["branch"] == "preserve")
    require(submit(owner, pick) == one)


def empty_bin(lab):
    owner, path, a, _, pick = setup(lab, hold=False, split=True)
    sale(lab)
    first = submit(owner, pick)
    other = owner.call(path)["sources"][1]
    check_position_export(owner, pick, {"A-01": (0, 0, 0), "A-02": (1, 1, 0)})
    submit(owner, fresh(pick, expectedVersion=1, quantity=1, claimId=other["claimId"],
                        positionId=other["positionId"], binCode=other["binCode"]))
    check_position_export(owner, pick, {"A-01": (0, 0, 0), "A-02": (0, 0, 0)})
    measured = detail(owner, a)["bin"]
    require((measured["positionCount"], measured["physicalQuantity"]) == (0, 0))
    require(owner.call(f"receiving/bins/{a}", expected=409)["code"] == "opening_stock_in_scope")
    owner.call("locations/archives", "POST", dict(commandId=str(uuid4()), locationId=a, expectedRevision=2,
               confirmedLabel="A-01", reason="Retire an emptied shelf", expectedPhysicalQuantity=0, expectedPositionCount=0))
    put = fresh(pick, action="inspect-return", expectedVersion=2, pickId=first["entityId"])
    require(submit(owner, put, 409)["code"] == "location_destination_archived")
    require([s["inTote"] for s in owner.call(path)["sources"]] == [2, 1])


def reject_mismatch(lab):
    owner, path, _, _, pick = setup(lab)
    sale(lab, color=3)
    require(owner.call(path)["sources"][0]["pickable"] == 0)
    changed = owner.call("fulfillment/orders/501")
    require(changed["order"]["nextAction"] == "opening-review")
    require(changed["openingReservations"] == [dict(inventoryId="999", reserved=3, inBin=3, inTote=0, packed=0, shipped=0)])
    line, = changed["lines"]
    require(line["colorId"] == 3 and line["reserved"] == 0)
    require(submit(owner, pick, 409)["code"] == "opening_pick_review")
    sale(lab, 2)
    require(submit(owner, fresh(pick, expectedOrderRevision=2), 409)["code"] == "opening_pick_review")
    require(not owner.call(path)["events"])


def reject_terms(lab):
    owner, path, _, _, pick = setup(lab)
    for version, changed in enumerate((dict(payment="Pending"), dict(method="Pickup"),
                                       dict(subtotal="11.0000"), dict(currency="EUR")), start=1):
        sale(lab, version, **changed)
        source, = owner.call(path)["sources"]
        require(source["status"] == "review" and source["pickable"] == 0)
        refused = submit(owner, fresh(pick, expectedOrderRevision=version), 409)
        require(refused["code"] == "opening_pick_review")
    require(not owner.call(path)["events"])


def prior_fulfillment(lab):
    owner, path, a, _, pick = setup(lab, prior_attempt=True)
    sale(lab)
    require(owner.call(path)["sources"][0]["status"] == "review")
    require(owner.call("fulfillment/orders?filter=ready")["counts"]["ready"] == 0)
    require(submit(owner, pick, 409)["code"] == "opening_pick_review")
    require(detail(owner, a)["bin"]["physicalQuantity"] == 4 and not owner.call(path)["events"])


def split_totes(lab):
    from datetime import datetime, timezone
    from order_simulator import demand_sale
    from verify_fulfillment_custody import seed_pick_stock

    owner, path, _, _, pick = setup(lab, split=True)
    sale(lab)
    first, second = owner.call(path)["sources"]
    require([(s["binCode"], s["pickable"]) for s in (first, second)] == [("A-01", 2), ("A-02", 1)])
    picked = submit(owner, pick)
    other = fresh(pick, claimId=second["claimId"], positionId=second["positionId"],
                  binCode="A-02", quantity=1, expectedVersion=1)
    for tote in ("NEW", "one"):
        require(submit(owner, fresh(other, toteCode=tote), 409)["code"] == "opening_pick_tote")
    last = submit(owner, other)
    require([s["inTote"] for s in owner.call(path)["sources"]] == [2, 1])

    # Create a second order with an ordinary receipt, offer and allocation.
    seed_pick_stock(lab, owner)
    orders = SimulatedOrders()
    orders.filed.clear()
    orders.record(501, filed=False)
    orders.record(71049, filed=False)
    orders.set_documents(71049, *demand_sale(datetime.now(timezone.utc), quantity=1))
    with running_simulator(orders) as port:
        require(after_admission_busy(lambda key: scan(lab, port, key), discovery_was_busy)["status"] == "complete")
        result = after_admission_busy(lambda key: collect(lab, port, key, order_id=71049),
                                      lambda r: (r["status"], r["reason"]) == ("deferred", "admission-busy"))
    require(result["status"] == "accepted")
    native = "fulfillment/orders/71049/custody"
    current = owner.call(native)
    source = current["sources"][0]
    fields = {key: source[key] for key in ("inventoryId", "positionId", "binCode", "itemNumber", "colorId", "condition")}
    request = dict(fields, commandId=str(uuid4()), action="pick", quantity=1, toteCode="one",
                   expectedOrderRevision=current["orderRevision"], expectedVersion=current["version"])
    for code in ("ONE", "one"):
        require(owner.call(native + "/commands", "POST", fresh(request, toteCode=code), expected=409)["code"]
                == "fulfillment_blocked")
    submit(owner, fresh(pick, expectedVersion=2, action="inspect-return", pickId=picked["entityId"]))
    require([s["inTote"] for s in owner.call(path)["sources"]] == [0, 1])
    require(owner.call(native + "/commands", "POST", request, expected=409)["code"] == "fulfillment_blocked")
    submit(owner, fresh(other, expectedVersion=3, action="inspect-return", pickId=last["entityId"]))
    owner.call(native + "/commands", "POST", request, expected=(200, 201))
    require(submit(owner, fresh(pick, expectedVersion=4), 409)["code"] == "opening_pick_tote")
    submit(owner, fresh(pick, expectedVersion=4, toteCode="TWO"))
    require([s["inTote"] for s in owner.call(path)["sources"]] == [2, 0])


def workbench(lab):
    from verify import run_workbench_tests

    from unittest.mock import patch

    owner, path, a, _, pick = setup(lab)
    sale(lab)
    run_workbench_tests(lab, "opening-picks")
    page = owner.call(path)
    require([entry["action"] for entry in page["events"]] == ["pick", "inspect-return", "pack", "unpack"])
    require(page["sources"][0]["packed"] == 0 and page["events"][2]["remainingInParcel"] == 0)
    require(page["sources"][0]["inTote"] == 1 and page["sources"][0]["pickable"] == 2)
    require(detail(owner, a)["bin"]["physicalQuantity"] == 3)

    # Cancel a repacked piece and inspect both transitions in Workbench.
    repack = fresh(pick, expectedVersion=4, action="pack", confirmedOrder="501", quantity=1,
                   pickId=page["events"][0]["id"], packId=None, toteCode="BIN-TEST",
                   parcelId=page["events"][2]["parcelId"], parcelLabel="BOX-A")
    del repack["binCode"]
    owner.call("fulfillment/opening-packs", "POST", repack)
    sale(lab, 2, status="CANCELLED")
    with patch.dict("os.environ", {"BV_OPENING_CANCELLED": "1"}):
        run_workbench_tests(lab, "opening-picks")
    page = owner.call(path)
    require([event["action"] for event in page["events"][4:]] == ["pack", "unpack", "inspect-return"])
    require(detail(owner, a)["bin"]["physicalQuantity"] == 4 and page["sources"][0]["reserved"] == 3)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--workbench", action="store_true")
    args = parser.parse_args()
    exercises = (workbench,) if args.workbench else (verify, empty_bin, reject_mismatch, reject_terms, split_totes, prior_fulfillment)
    with TemporaryDirectory(prefix="bv-m8-picks-") as root:
        for exercise in exercises:
            with isolated_instance(Path(root), exercise.__name__, local_port(probe_listener)) as instance:
                exercise(instance)
    print("Opening picks Workbench workflow verified." if args.workbench else
          "Opening picks, exact retry, inspected returns and cancellation custody verified.")
