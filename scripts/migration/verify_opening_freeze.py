"""Rehearse a new filed sale and a changed open order against a frozen, admitted opening."""

import argparse
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import uuid4

from verify_opening_picks import (Browser, SimulatedOrders, after_admission_busy, assess, capture,
                                  check_position_export, collect, day, discovery_was_busy, fresh,
                                  isolated_instance, local_port, order_documents, probe_listener,
                                  report, require, running_simulator, scan, setup, signed_in, start,
                                  stop, submit)
from verify_batch import DISCOVERY, ORDERS, Market, detail, observe, provider_lot, requests, running, simulator


QUEUE = "fulfillment/orders"


def opening_line(units):
    return dict(inventory_id=999, item={"type": "PART", "no": "Fiction-1"},
                color_id=2, new_or_used="U", quantity=units, description="Training",
                unit_price="4.0000", currency_code="USD")


def record(orders, number, revision, units, *, filed, price=4):
    header, items = order_documents(number)
    for document in (header, items):
        document["meta"].update(simulator_batch_count=1, simulator_revision=revision)
    header["data"].update(unique_count=1, total_count=units)
    header["data"]["cost"]["subtotal"] = f"{price * units}.0000"
    items["data"] = [[dict(opening_line(units), unit_price=f"{price}.0000")]]
    orders.set_documents(number, header, items)
    orders.record(number, filed=filed)


def listing(lab, owner, market, port, expected):
    offset = len(market.requests)
    key = str(uuid4())
    result = observe(lab, port, key)
    market.check_reads(offset)
    page = detail(owner, key)
    require(result["id"] == key and result["status"] == "complete" and page["attempt"] == result)
    row, = page["lots"]
    require((row["inventoryId"], row["itemType"], row["itemNumber"], row["colorId"], row["condition"],
             row["scope"], row["description"], row["quantity"], Decimal(row["unitPrice"])) ==
            ("999", "PART", "Fiction-1", 2, "U", "Y", "Training", expected, Decimal("4.00")))
    return key


def discover(lab, owner, orders, port, *, filed):
    offset = len(orders.requests)
    attempt = after_admission_busy(lambda key: scan(lab, port, key), discovery_was_busy)
    require(orders.requests[offset:][-2:] == requests(False, True))
    require(attempt["status"] == "complete")
    require([(s["filed"], s["status"], s["orderCount"]) for s in attempt["scopes"]] ==
            [(False, "read", 1), (True, "read", int(filed))])
    page = owner.call(DISCOVERY + "?contents=all")
    require(page["latestComplete"] == page["latestAttempt"] == attempt and page["nextBefore"] is None)
    expected = [("501", False)] + ([("502", True)] if filed else [])
    require(sorted((r["orderId"], r["filed"]) for r in page["orders"]) == expected)
    for row in page["orders"]:
        require(row["lastSeenAt"] == attempt["scopes"][int(row["filed"])]["observedAt"])


def read_order(lab, owner, orders, port, number, revision, units, status):
    offset = len(orders.requests)
    result = after_admission_busy(lambda key: collect(lab, port, key, order_id=number),
                                  lambda r: (r["status"], r["reason"]) == ("deferred", "admission-busy"))
    require(orders.requests[offset:][-2:] ==
            [("GET", f"{ORDERS}/{number}{suffix}", "127.0.0.1") for suffix in ("", "/items")])
    require((result["orderId"], result["status"], result["revision"]) == (str(number), status, revision))
    require(result["headerSimulatorRevision"] == result["itemsSimulatorRevision"] == revision)
    page = owner.call(f"marketplace/orders/{number}/revisions")
    require(page["latestAttempt"] == result and len(page["revisions"]) == revision)
    line, = page["selected"]["lines"]
    require((line["inventoryId"], line["quantity"]) == ("999", units))
    return result


def stock(owner, pick):
    check_position_export(owner, pick, {"A-01": (4, 3, 1), "A-02": (1, 0, 0)})
    today = day()
    data = report(owner, today, today)
    require(not data["inventory"] and not data["orderTotals"])
    rows = data["openingInventory"]
    require(all(r["currency"] == "USD" and r["unitCost"] == "0.001" for r in rows))
    require([sum(r[k] for r in rows) for k in ("openQuantity", "customerQuantity", "buildQuantity",
                                               "unclaimedQuantity", "shippedQuantity")] == [5, 3, 1, 1, 0])
    require(sum(Decimal(r["remainingItemCost"]) for r in rows) == Decimal("0.005"))


def demand(owner, number):
    review, = owner.call(f"{QUEUE}/{number}")["openingDemandReviews"]
    require(review["inventoryId"] == "999")
    return review


def shared_demand(lab, owner):
    before = capture(lab)
    view = demand(owner, 501)
    require(view == demand(owner, 502))
    require(not view["blockers"])
    require((view["incrementalQuantity"], view["eligibleUnclaimedQuantity"], view["shortfall"]) == (2, 1, 1))
    require([(r["orderId"], r["revision"], r["requestedQuantity"], r["protectedQuantity"],
              r["incrementalQuantity"], r["blockers"]) for r in view["orders"]] ==
            [("501", 2, 4, 3, 1, []), ("502", 1, 1, 0, 1, [])])
    require([(p["binCode"], p["binQuantity"], p["protectedQuantity"], p["buildQuantity"],
              p["unclaimedQuantity"], p["blockers"]) for p in view["positions"]] ==
            [("A-01", 4, 3, 1, 0, []), ("A-02", 1, 0, 0, 1, [])])
    require(len({p["positionId"] for p in view["positions"]}) == 2)
    after = capture(lab)
    for key in ("facts", "gates", "purchases", "bin_revisions"):
        require(before[key] == after[key])
    return view


def check_count_hold(owner, original):
    from verify_opening_counts import closure, history, observation, post

    route = history(original["positions"][1])
    post(owner, observation(owner.call(route), 0))
    blocked = demand(owner, 501)
    require(blocked == demand(owner, 502))
    require(blocked["positions"][1]["blockers"] == ["count-shortage"])
    require(blocked["positions"][1]["unclaimedQuantity"] == 1)
    require(blocked["eligibleUnclaimedQuantity"] == 0 and "count-shortage" in blocked["blockers"])
    post(owner, observation(owner.call(route), 1))
    require(demand(owner, 502) == blocked)
    post(owner, closure(owner.call(route)))
    require(demand(owner, 501) == original)


def check_listing(lab, owner, market, port, original):
    # A high provider balance is not a second stock source.
    with market.lock:
        market.lots[999]["quantity"] = 80
    listing(lab, owner, market, port, 80)
    require(demand(owner, 502) == original)

    for change, blocker in (({"description": "Different condition note"}, "terms-changed"),
                            ({"color_id": 3}, "identity-changed")):
        with market.lock:
            market.lots[999].update(description="Training", color_id=2)
            market.lots[999].update(change)
        offset = len(market.requests)
        result = observe(lab, port, str(uuid4()))
        market.check_reads(offset)
        require(result["status"] == "complete")
        blocked = demand(owner, 502)
        require(blocked == demand(owner, 501) and blocker in blocked["blockers"])
        require(blocked["shortfall"] is None and blocked["eligibleUnclaimedQuantity"] is None)
    with market.lock:
        market.lots[999].update(description="Training", color_id=2, quantity=1)
    listing(lab, owner, market, port, 1)
    require(demand(owner, 501) == original)


def review(owner, path, pick):
    queue = owner.call(QUEUE + "?filter=review")
    require(queue["counts"]["all"] == queue["counts"]["review"] == len(queue["orders"]) == 2)
    required = reserved = 0
    for number, revision, units, action in (("501", 2, 4, "opening-review"), ("502", 1, 1, "review-line")):
        route = f"{QUEUE}/{number}"
        page = owner.call(route)
        row, = [r for r in queue["orders"] if r["orderId"] == number]
        require(not page["reservationChoices"] and page["protection"] is None)
        require(row == page["order"] and row["review"] and row["nextAction"] == action and row["revision"] == revision)
        line, = page["lines"]
        require((line["inventoryId"], line["quantity"], line["reserved"], line["sources"]) == ("999", units, 0, []))
        required += line["quantity"]
        claims = page["openingReservations"]
        require(claims == ([dict(inventoryId="999", reserved=3, inBin=3, inTote=0, packed=0, shipped=0)]
                           if number == "501" else []))
        reserved += sum(r["reserved"] for r in claims)

        shipping = owner.call(route + "/shipping")
        require(shipping["openingStock"] is (number == "501"))
        require(shipping["missingOpeningClaim"] is (number == "502"))
        require(not shipping["shippingEligible"] and shipping["destination"] is None)
        require(not shipping["pickLines"] and not shipping["parcels"] and not shipping["documents"])
        require(owner.call(route + "/dispatch") == dict(steps=[], events=[]))
        request = dict(commandId=str(uuid4()), orderId=number, expectedRevision=revision, kind="pick",
                       format="Letter", parcelId=None, expectedPackVersion=None, expectedAddressReviewId=None,
                       expectedPickBasis=shipping["pickBasis"])
        require(owner.call("fulfillment/documents", "POST", request, expected=409)["code"] ==
                "shipping_basis_changed")
        postage = dict(commandId=str(uuid4()), orderId=number, expectedRevision=revision, parcelId=str(uuid4()),
                       expectedPackVersion=1, expectedAddressReviewId=None, destinationConfirmed=True,
                       carrier="Training", service="Parcel", purchaseReference="TRAIN-1",
                       actualCost=1, currency="USD", trackingNumber="TRAIN01")
        require(owner.call("fulfillment/postage", "POST", postage, expected=409)["code"] ==
                "shipping_basis_changed")
    require((required, reserved) == (5, 3))
    source, = owner.call(path)["sources"]
    require((source["status"], source["reserved"], source["pickable"]) == ("review", 3, 0))
    require(submit(owner, fresh(pick, expectedOrderRevision=2), 409)["code"] == "opening_pick_review")
    stock(owner, pick)


def receipt_revision(lab, owner, orders, port):
    """An ordinary pick list stays recoverable if the buyer later adds an opening lot."""
    from datetime import datetime, timezone
    from order_simulator import demand_sale
    from verify_fulfillment_custody import seed_pick_stock
    from verify_fulfillment_shipping import fetch_document

    seed_pick_stock(lab, owner)
    placed = datetime.now(timezone.utc)
    orders.record(71049, filed=False)
    orders.set_documents(71049, *demand_sale(placed, quantity=1))
    require(after_admission_busy(lambda key: scan(lab, port, key), discovery_was_busy)["status"] == "complete")

    def shipping(revision):
        result = after_admission_busy(lambda key: collect(lab, port, key, order_id=71049),
                                      lambda r: (r["status"], r["reason"]) == ("deferred", "admission-busy"))
        require((result["status"], result["revision"]) == ("accepted", revision))
        return owner.call(QUEUE + "/71049/shipping")

    normal = shipping(1)
    require(owner.call(QUEUE + "/71049")["openingDemandReviews"] == [])
    require(normal["shippingEligible"] and normal["destination"] and normal["pickLines"])
    require(not normal["missingOpeningClaim"] and not normal["openingStock"])
    command = dict(commandId=str(uuid4()), orderId="71049", expectedRevision=1, kind="pick", format="Letter",
                   parcelId=None, expectedPackVersion=None, expectedAddressReviewId=None,
                   expectedPickBasis=normal["pickBasis"])
    receipt = owner.call("fulfillment/documents", "POST", command)
    path = QUEUE + "/71049/documents/" + receipt["entityId"] + "/print"
    original, _ = fetch_document(owner, path)
    selected, = normal["pickLines"]
    other, = {"PICK-A01", "PICK-B01"} - {selected["bin"]}
    require(selected["quantity"] == 1 and selected["bin"].encode() in original and other.encode() not in original)

    header, items = demand_sale(placed, quantity=1, revision=2)
    header["data"].update(total_count=2, unique_count=2)
    header["data"]["cost"]["subtotal"] = "23.5000"
    items["data"][0].append(opening_line(1))
    orders.set_documents(71049, header, items)
    changed = shipping(2)
    mixed = demand(owner, 71049)
    require("mixed-order" in mixed["blockers"] and mixed["shortfall"] is None)
    require(demand(owner, 501) == mixed)
    require(changed["missingOpeningClaim"] and not changed["openingStock"])
    require(not changed["shippingEligible"] and not changed["destination"] and not changed["pickLines"])
    require([r["id"] for r in changed["documents"]] == [receipt["entityId"]])
    require(owner.call("fulfillment/documents", "POST", command) == receipt)
    require(fetch_document(owner, path)[0] == original)
    require(owner.call("fulfillment/documents", "POST", fresh(command), expected=409)["code"] ==
            "shipping_basis_changed")


def prepared_receipt(lab, workbench):
    """Existing postage cannot authorize a receipt handoff after an unclaimed lot enters the opening."""
    from base64 import b64encode
    from datetime import datetime, timezone
    from unittest.mock import patch

    from order_simulator import demand_sale
    from verify_fulfillment_custody import seed_pick_stock
    from verify_fulfillment_shipping import fetch_document, label_pdf
    from verify_location_registry import detail as bin_detail
    from verify_opening_stock import (_apply_with_custody, _terms, admit, bin_with_capacity, example, item,
                                      opening_plan, preview, settle_setup, snapshot)

    plan = opening_plan(snapshot(example()))
    run = plan["runs"][0]["run_id"]
    _apply_with_custody(lab, lab.database, plan, opening_cost=_terms(plan, "parts", "0.001"))
    owner = signed_in(Browser, lab)
    bin_with_capacity(owner, "A-01", 4)
    bin_with_capacity(owner, "A-02", 1)
    item(owner, "part", "Fiction-1", "Training plate", 2)
    seed_pick_stock(lab, owner)
    placed = datetime.now(timezone.utc)
    route = QUEUE + "/71049/"
    custody = route + "custody"
    orders = SimulatedOrders()
    orders.filed.clear()
    orders.record(71049, filed=False)

    def collect_pair(revision, status):
        header, items = demand_sale(placed, quantity=1, revision=revision, status=status)
        header["data"].update(total_count=2, unique_count=2)
        header["data"]["cost"]["subtotal"] = "23.5000"
        items["data"][0].append(opening_line(1))
        orders.set_documents(71049, header, items)
        with running_simulator(orders) as port:
            if revision == 1:
                require(after_admission_busy(lambda key: scan(lab, port, key), discovery_was_busy)["status"] == "complete")
            result = after_admission_busy(lambda key: collect(lab, port, key, order_id=71049),
                                          lambda r: (r["status"], r["reason"]) == ("deferred", "admission-busy"))
        require((result["status"], result["revision"]) == ("accepted", revision))
        require(all(method == "GET" and peer == "127.0.0.1" for method, _, peer in orders.requests))

    def send(body, expected=(200, 201)):
        return owner.call(custody + "/commands", "POST", body, expected=expected)

    collect_pair(1, "PAID")
    initial = owner.call(custody)
    require(not initial["missingOpeningClaim"])
    source, = initial["sources"]
    original_units = bin_detail(owner, source["locationId"])["bin"]["physicalQuantity"]
    selection = {key: source[key] for key in ("inventoryId", "positionId", "binCode", "itemNumber", "colorId", "condition")}
    selection.update(quantity=1, toteCode="FREEZE-TOTE")
    pick = dict(commandId=str(uuid4()), expectedOrderRevision=1, expectedVersion=0, action="pick", **selection)
    picked = send(pick)
    parcel = dict(parcelId=str(uuid4()), parcelLabel="FREEZE-BOX")
    packed_item = dict(**selection, **parcel, pickId=picked["entityId"])
    pack = dict(commandId=str(uuid4()), expectedOrderRevision=1, expectedVersion=1, action="pack", **packed_item)
    packed = send(pack)
    shipping = owner.call(route + "shipping")
    require(shipping["shippingEligible"] and not shipping["missingOpeningClaim"])
    box, = shipping["parcels"]
    require(box["id"] == parcel["parcelId"] and box["packedQuantity"] == 1 and box["handoffEventId"] is None)
    basis = dict(orderId="71049", expectedRevision=1, parcelId=box["id"], expectedPackVersion=box["packVersion"],
                 expectedAddressReviewId=shipping["addressReviewId"])
    slip = dict(**basis, commandId=str(uuid4()), kind="packing", format="Letter", expectedPickBasis=None)
    pdf = label_pdf()
    postage = dict(**basis, commandId=str(uuid4()), destinationConfirmed=True, existingPostageId=None,
                   carrier="Training Carrier", service="Tracked parcel", purchaseReference="TRAIN-FREEZE",
                   actualCost=4.875, currency="USD", trackingNumber="TRAIN-FREEZE-71049", labelPdf=b64encode(pdf).decode())
    issued = owner.call("fulfillment/documents", "POST", slip)
    purchased = owner.call("fulfillment/postage", "POST", postage)
    print_path = route + "documents/" + issued["entityId"] + "/print"
    label_path = route + "documents/" + purchased["entityId"] + "/label"
    original = fetch_document(owner, print_path)[0]
    require(b"FREEZE-BOX" in original and fetch_document(owner, label_path)[0] == pdf)
    documents = owner.call(route + "shipping")["documents"]
    require({row["id"] for row in documents} == {issued["entityId"], purchased["entityId"]})
    handoff = dict(commandId=str(uuid4()), action="handoff", expectedOrderRevision=1, expectedVersion=2,
                   **parcel, toteCode=selection["toteCode"], reason="Training collection", evidence="Training witness")

    settle_setup(owner)
    admit(lab, run, preview(lab, run)["reviewed_sha256"])
    blocked = owner.call(custody)
    require(blocked["missingOpeningClaim"] and blocked["version"] == 2 and blocked["parcels"] == [box])
    held = owner.call(route + "shipping")
    require(held["missingOpeningClaim"] and not held["shippingEligible"] and held["destination"] is None)
    require(held["documents"] == documents)
    require(bin_detail(owner, source["locationId"])["bin"]["physicalQuantity"] == original_units - 1)
    today = day()
    opening = report(owner, today, today)["openingInventory"]
    require([sum(p[key] for p in opening) for key in
             ("buildQuantity", "customerQuantity", "unclaimedQuantity", "shippedQuantity")] == [1, 1, 1, 0])
    before = capture(lab)
    require(send(handoff, 409)["code"] == "fulfillment_blocked")
    require(send(pick) == picked and send(pack) == packed)
    require(owner.call("fulfillment/documents", "POST", slip) == issued)
    require(owner.call("fulfillment/postage", "POST", postage) == purchased)
    require(fetch_document(owner, print_path)[0] == original and fetch_document(owner, label_path)[0] == pdf)
    require(owner.call(custody) == blocked and owner.call(route + "shipping") == held)
    require(owner.call(route + "dispatch") == dict(steps=[], events=[]))
    require(report(owner, today, today)["openingInventory"] == opening)
    after = capture(lab)
    require(after["gates"]["write_calls"] == after["gates"]["dispatches"] == 0)
    require(before["facts"] == after["facts"])
    if workbench:
        from verify import run_workbench_tests
        with patch.dict("os.environ", BV_PREPARED_RECEIPT="1"):
            run_workbench_tests(lab, "opening-freeze")

    # A cancellation puts the packed unit in recovery. The opening restriction
    # must still permit inspection and return of this receipt to its own bin.
    collect_pair(2, "CANCELLED")
    cancelled = owner.call(custody)
    balance, = cancelled["balances"]
    require(cancelled["missingOpeningClaim"] and balance["state"] == "recovery")
    recover = dict(commandId=str(uuid4()), action="recover", expectedOrderRevision=2, expectedVersion=cancelled["version"],
                   **packed_item, sourceState="recovery", inspection="sellable", reason="Cancelled parcel",
                   evidence="Inspected contents and original bin")
    require(send(recover) == send(recover))
    require(not owner.call(custody)["balances"] and not owner.call(route + "dispatch")["steps"])
    require(bin_detail(owner, source["locationId"])["bin"]["physicalQuantity"] == original_units)
    require(report(owner, today, today)["openingInventory"] == opening)
    require(owner.call(route + "shipping")["documents"] == documents)
    print("Prepared receipt handoff blocked after admission. Saved documents, command replay and inspected recovery verified.")


def sealed_claim(lab, prior_attempt):
    # Neither a past fulfillment attempt nor a changed price can be cleared by
    # two new simulator reads that agree with each other.
    owner, path, _, _, pick = setup(lab, prior_attempt=prior_attempt)
    orders = SimulatedOrders()
    orders.filed.clear()
    price = 4 if prior_attempt else 5
    record(orders, 501, 1, 3, filed=False, price=price)
    record(orders, 502, 1, 1, filed=True, price=price)
    market = Market()
    lot = provider_lot(999, "Fiction-1", "Fictional plate", "Training", 1, f"{price}.0000", "Y")
    lot["item"]["type"] = "PART"
    lot.update(provider_scope="Y", color_id=2, completeness=None)
    market.lots = {999: lot}
    with running_simulator(orders) as port, simulator(market) as inventory_port:
        discover(lab, owner, orders, port, filed=True)
        require(observe(lab, inventory_port, str(uuid4()))["status"] == "complete")
        market.check_reads(0)
        read_order(lab, owner, orders, port, 502, 1, 1, "accepted")
        pending = demand(owner, 502)
        original, other = pending["orders"]
        require(original["orderId"] == "501" and original["revision"] is None and
                original["protectedQuantity"] == 3 and other["orderId"] == "502")
        require("untrusted-order" in original["blockers"] and pending["shortfall"] is None)
        read_order(lab, owner, orders, port, 501, 1, 3, "accepted")
        view = demand(owner, 501)
        require(view == demand(owner, 502))
        require(("prior-custody" if prior_attempt else "terms-changed") in view["orders"][0]["blockers"])
        require(all(view[k] is None for k in ("shortfall", "incrementalQuantity", "eligibleUnclaimedQuantity")))
        require(owner.call(path)["sources"][0]["pickable"] == 0)
        stock(owner, pick)


def verify(lab, workbench):
    owner, path, _, _, pick = setup(lab)
    orders = SimulatedOrders()
    orders.filed.clear()
    record(orders, 501, 1, 3, filed=False)
    market = Market()
    lot = provider_lot(999, "Fiction-1", "Fictional plate", "Training", 3, "4.0000", "Y")
    lot["item"]["type"] = "PART"
    lot.update(provider_scope="Y", color_id=2, completeness=None)
    market.lots = {999: lot}
    with running_simulator(orders) as port, simulator(market) as inventory_port:
        discover(lab, owner, orders, port, filed=False)
        read_order(lab, owner, orders, port, 501, 1, 3, "accepted")
        sweeps = {listing(lab, owner, market, inventory_port, 3)}
        source, = owner.call(path)["sources"]
        require((source["status"], source["reserved"], source["pickable"]) == ("ready", 3, 3))
        stock(owner, pick)
        before = capture(lab)
        stop(lab)
        require(not running(lab))
        record(orders, 502, 1, 1, filed=True)
        record(orders, 501, 2, 4, filed=False)
        with market.lock:
            market.lots[999]["quantity"] = 1

        started = monotonic()
        accepted = {}
        shared = None
        for status in ("accepted", "unchanged"):
            start(lab)
            owner = signed_in(Browser, lab)
            if accepted:
                # Replay the committed reads before making a fresh pass through both scopes.
                count = len(orders.requests)
                for number, receipt in accepted.items():
                    require(collect(lab, port, receipt["id"], order_id=number) == receipt)
                require(len(orders.requests) == count)
            discover(lab, owner, orders, port, filed=True)
            for number, revision, units in ((502, 1, 1), (501, 2, 4)):
                receipt = read_order(lab, owner, orders, port, number, revision, units, status)
                if status == "accepted":
                    accepted[number] = receipt
                    if number == 502:
                        require(not owner.call(QUEUE + "/502")["reservationChoices"])
                        single = demand(owner, 502)
                        require((single["incrementalQuantity"], single["eligibleUnclaimedQuantity"], single["shortfall"]) == (1, 1, 0))
            sweeps.add(listing(lab, owner, market, inventory_port, 1))
            review(owner, path, pick)
            fresh_view = shared_demand(lab, owner)
            require(shared is None or fresh_view == shared)
            shared = fresh_view
            if status == "accepted":
                stop(lab)
                require(not running(lab))

        require(len(sweeps) == 3)
        require(all(method == "GET" and peer == "127.0.0.1" for method, _, peer in orders.requests))
        require(all(method == "GET" and peer == "127.0.0.1" for method, _, _, peer in market.requests))
        after = capture(lab)
        decision = assess(before, after)
        require(decision["branch"] == "preserve" and not decision["publish_allowed"])
        require(decision["reasons"] == ["ledger_changed", "baseline_not_clear", "current_not_clear"])
        require("sim_order_revisions" in decision["changed"])
        for frame in (before, after):
            require(frame["gates"]["opening_stock_admissions"] == 1)
            require(all(frame["gates"][k] == 0 for k in ("opening_pick_events", "opening_handoffs", "opening_count_events",
                                                         "publisher", "publications", "dispatches", "write_calls")))
        elapsed = monotonic() - started
        if workbench:
            from verify import run_workbench_tests
            run_workbench_tests(lab, "opening-freeze")
        check_count_hold(owner, shared)
        check_listing(lab, owner, market, inventory_port, shared)
        receipt_revision(lab, owner, orders, port)
        require(all(method == "GET" and peer == "127.0.0.1" for method, _, peer in orders.requests))
        print(f"Fictional catch-up checked across two restarts in {elapsed:.2f}s. "
              "Five units requested, three reserved, one held for a build and one unclaimed. "
              "Both orders require review. Preserve the ledger. Zero simulator writes.", flush=True)
        print("Shared opening demand verified against protected claims, build holds and count shortages.", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--workbench", action="store_true")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="bv-m8-opening-freeze-") as root:
        with isolated_instance(Path(root), "opening-freeze", local_port(probe_listener)) as instance:
            verify(instance, args.workbench)
        with isolated_instance(Path(root), "prepared-receipt", local_port(probe_listener)) as instance:
            prepared_receipt(instance, args.workbench)
        for prior in (False, True):
            label = "past-attempt" if prior else "price-mismatch"
            with isolated_instance(Path(root), label, local_port(probe_listener)) as instance:
                sealed_claim(instance, prior)
        print("Original order prices and earlier fulfillment attempts kept conflicting demand in review.", flush=True)
