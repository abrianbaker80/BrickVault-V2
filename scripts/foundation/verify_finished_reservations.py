"""Verify one finished unit serves at most one buyer in a disposable simulator lab."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier
from decimal import Decimal
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from inventory_simulator import provider_lot, running_simulator
from order_simulator import SimulatedOrders, order_documents
from publication_simulator import PublicationStore
from recovery import row_signatures
from verify_customer_demand import write
from verify_finished_comparison import BIN, CONTENTS, ITEM, LOT, PRICE, build_draft, make_id, receive, show_lot
from verify_finished_ownership import (DESCRIPTION, HEADERS as OWNERSHIP_HEADERS, decision, no_writes,
                                       save, sweep)
from verify_focused import isolated_instance
from verify_lot_ownership import LOTS, command as bind_command, signed_in
from verify_management_exports import download
from verify_order_discovery import scan
from verify_order_revisions import check_interrupted_read, collect
from verify_publication import simulator


HEADERS = {**OWNERSHIP_HEADERS, "X-BrickVault-Finished-Buyers": "1", "X-BrickVault-Buyer-Demand": "1"}
FULFILLMENT_HEADERS = {**HEADERS, "X-BrickVault-Finished-Fulfillment": "1"}
FIRST = 71001
SECOND = 71002
STABLE = ("project_outputs", "project_output_transfers", "project_output_dispositions",
          "finished_draft_events", "finished_ownership_events", "deliveries", "placements",
          "sim_lot_bindings", "sim_publication_intents", "sim_publication_events", "sim_publication_reads",
          "fulfillment_shipping_documents", "fulfillment_postage")


def stock_facts(instance):
    return (row_signatures(instance, instance.database, STABLE),
            instance.sql("SELECT command_id FROM brickvault.jobs ORDER BY command_id"))


def make_listing(instance, owner, store, port):
    _, draft = build_draft(owner)
    owner.call("finished-drafts", "POST", draft, headers=HEADERS, expected=(200, 201))
    show_lot(store, description=DESCRIPTION)
    bind = decision(draft, sweep(instance, port))
    save(owner, bind, headers=HEADERS)
    history = owner.call(f"finished-drafts/{draft['positionId']}/ownership", headers=HEADERS)
    event, = history["rows"]
    assert event["command"] == bind, event
    return draft, bind["commandId"], datetime.fromisoformat(event["recordedAt"])


def order_read(store, order, ordered_at, revision, *, quantity=1, status="PAID", description=DESCRIPTION,
               price="19.5000", receipt_lot=None):
    header, items = order_documents(order)
    line = items["data"][0][0]
    line.update(inventory_id=LOT, quantity=quantity, description=description, unit_price=price)
    line["item"]["no"] = ITEM
    items["data"] = [[line]]
    if receipt_lot is not None:
        items["data"][0].append(dict(line, inventory_id=receipt_lot, quantity=1))
    header["data"].update(date_ordered=ordered_at.isoformat(), unique_count=len(items["data"][0]),
                          total_count=quantity + int(receipt_lot is not None), status=status)
    for document in (header, items):
        document["meta"].update(simulator_revision=revision, simulator_batch_count=1)
    store.set_documents(order, header, items)


def buyer_line(owner, order, revision, *, provider_status="PAID"):
    page = owner.call(f"marketplace/orders/{order}/customer-demand", headers=HEADERS)
    assert (page["orderId"], page["revision"], page["providerStatus"]) == (str(order), revision, provider_status), page
    line, = page["lines"]
    assert line["inventoryId"] == str(LOT) and line["positions"] == [], line
    assert not line.get("selectionToken"), line
    return line


def check_line(line, draft, binding, *, state, quantity, backed):
    assert (line["status"], line["quantity"], line["backedQuantity"], line["shortfallQuantity"]) == (
        state, quantity, backed, quantity - backed), line
    assert (line["bindingId"], line["offerId"]) == (binding, draft["offerId"]), line
    assert line["finished"] == dict(positionId=draft["positionId"], locationId=draft["locationId"], binCode=BIN,
                                    reserved=bool(backed)), line


def check_fulfillment(owner, order, demand, *, inspection=False, untrusted=False, legacy=False, receipt_position=None):
    path = f"fulfillment/orders/{order}"
    if legacy:
        owner.call(path, headers=HEADERS, expected=426)
        owner.call(path + "/custody", headers=HEADERS, expected=426)
        owner.call(path + "/shipping", headers=HEADERS, expected=426)
    detail = owner.call(path, headers=FULFILLMENT_HEADERS)
    custody = owner.call(path + "/custody", headers=FULFILLMENT_HEADERS)
    shipping = owner.call(path + "/shipping", headers=FULFILLMENT_HEADERS)
    assert detail["order"]["orderId"] == custody["orderId"] == shipping["orderId"] == str(order)
    assert detail["order"]["revision"] == custody["orderRevision"] == shipping["revision"]
    finished = {**demand["finished"], "inventoryId": demand["inventoryId"], "eventId": demand["eventId"],
                "bindingId": demand["bindingId"], "inspectionRequired": inspection,
                "review": demand["status"] == "review" or inspection or untrusted}
    assert finished["eventId"], demand
    line, = [line for line in detail["lines"] if line["inventoryId"] == finished["inventoryId"]]
    assert line["finished"] == finished, line
    assert custody["finished"] == shipping["finished"] == [finished], (custody, shipping)
    assert not line["sources"] and not custody["balances"], (line, custody)
    assert line["reserved"] == demand["backedQuantity"], line
    if untrusted:
        assert custody["current"] is False, custody
    if receipt_position is None:
        assert not custody["sources"], custody
    else:
        receipt, = [line for line in detail["lines"] if line["inventoryId"] != finished["inventoryId"]]
        placement, = receipt["sources"]
        pick, = custody["sources"]
        assert receipt.get("finished") is None and receipt["reserved"] == 1, receipt
        assert placement["positionId"] == pick["positionId"] == receipt_position, (placement, pick)
        assert pick["inventoryId"] == receipt["inventoryId"] and pick["quantity"] == 1, pick


def check_legacy_fulfillment(owner, order):
    path = f"fulfillment/orders/{order}"
    detail = owner.call(path, headers=HEADERS)
    custody = owner.call(path + "/custody", headers=HEADERS)
    shipping = owner.call(path + "/shipping", headers=HEADERS)
    assert all("finished" not in line for line in detail["lines"]), detail
    assert "finished" not in custody and "finished" not in shipping, (custody, shipping)


def stock(owner, draft):
    page = owner.call(f"inventory/positions?positionId={draft['positionId']}", headers=HEADERS)
    row, = page["finished"]["rows"]
    assert page["matchingUnits"] == 1 and not page["rows"], page
    assert (row["positionId"], row["locationId"], row["binCode"]) == (draft["positionId"], draft["locationId"], BIN), row
    return row


def check_buyer(owner, draft, binding, order, revision, *, review=False):
    row = stock(owner, draft)
    assert row["buyer"] == dict(orderId=str(order), inventoryId=str(LOT), revision=revision,
                                bindingId=binding, review=review), row
    return row


def position_export(owner, draft, *, reserved, costs=None):
    row, = [row for row in download(owner, "positions") if row["position_id"] == draft["positionId"]]
    assert (row["origin"], row["location_id"], row["currency"]) == ("project-output", draft["locationId"], "USD"), row
    assert (row["bin_units"], row["buyer_reserved_in_bins"], row["offer_backed_units"], row["known_basis_units"]) == (
        "1", str(int(reserved)), str(int(not reserved)), "1"), row
    assert Decimal(row["known_item_basis_minor"]) == 300, row
    basis = tuple(row[key] for key in ("known_item_basis_minor", "known_landed_adjustment_minor",
                                        "landed_coverage_complete", "item_cost_precision"))
    if costs is not None:
        assert basis == costs, row
    return basis


def verify_reservations(instance, owner, store, port):
    draft, binding, bound_at = make_listing(instance, owner, store, port)
    destination = write(owner, "locations", 0, code="RESERVATION-DEST", name="Fictional empty destination")["entityId"]
    original_costs = position_export(owner, draft, reserved=False)
    assert stock(owner, draft).get("buyer") is None
    baseline = stock_facts(instance)
    ordered_at = max(datetime.now(timezone.utc), bound_at + timedelta(microseconds=1))
    orders = SimulatedOrders()
    with running_simulator(orders) as order_port:
        order_read(orders, FIRST, ordered_at, 1)
        order_read(orders, SECOND, ordered_at, 1)
        assert scan(instance, order_port, make_id())["status"] == "complete"
        key = make_id()
        accepted = collect(instance, order_port, key, order_id=FIRST)
        assert accepted["status"] == "accepted", accepted
        legacy = {k: v for k, v in HEADERS.items() if k != "X-BrickVault-Finished-Buyers"}
        owner.call(f"marketplace/orders/{FIRST}/customer-demand", headers=legacy, expected=426)
        owner.call(f"inventory/positions?positionId={draft['positionId']}", headers=legacy, expected=426)
        first = buyer_line(owner, FIRST, 1)
        check_line(first, draft, binding, state="active", quantity=1, backed=1)
        check_fulfillment(owner, FIRST, first, legacy=True)
        original = check_buyer(owner, draft, binding, FIRST, 1)
        requests = list(orders.requests)
        assert collect(instance, order_port, key, order_id=FIRST) == accepted and orders.requests == requests
        assert collect(instance, order_port, order_id=FIRST)["status"] == "unchanged"
        assert buyer_line(owner, FIRST, 1) == first and stock(owner, draft) == original

        assert collect(instance, order_port, order_id=SECOND)["status"] == "accepted"
        waiting = buyer_line(owner, SECOND, 1)
        check_line(waiting, draft, binding, state="active", quantity=1, backed=0)
        check_fulfillment(owner, SECOND, waiting, legacy=True)
        check_buyer(owner, draft, binding, FIRST, 1)
        transfer = dict(commandId=make_id(), positionId=draft["positionId"], expectedRevision=1,
                        sourceLocationId=draft["locationId"], confirmedSourceLocationCode=BIN,
                        destinationLocationId=destination, confirmedDestinationLocationCode="RESERVATION-DEST",
                        reason="Attempt an ordinary move of a buyer-reserved unit")
        owner.call("finished-transfers", "POST", transfer, headers=HEADERS, expected=409)

        order_read(orders, FIRST, ordered_at, 2, status="CANCELLED")
        assert collect(instance, order_port, order_id=FIRST)["status"] == "accepted"
        released = buyer_line(owner, FIRST, 2, provider_status="CANCELLED")
        assert released["status"] == "cancelled" and released["backedQuantity"] == 0, released
        assert released.get("finished") is None, released
        check_legacy_fulfillment(owner, FIRST)
        reassigned = buyer_line(owner, SECOND, 1)
        check_line(reassigned, draft, binding, state="active", quantity=1, backed=1)
        check_fulfillment(owner, SECOND, reassigned)
        check_buyer(owner, draft, binding, SECOND, 1)

        order_read(orders, SECOND, ordered_at, 2, quantity=2)
        assert collect(instance, order_port, order_id=SECOND)["status"] == "accepted"
        check_line(buyer_line(owner, SECOND, 2), draft, binding, state="active", quantity=2, backed=1)
        check_buyer(owner, draft, binding, SECOND, 2)
        position_export(owner, draft, reserved=True, costs=original_costs)

        order_read(orders, SECOND, ordered_at, 3, quantity=2, description="Different box or manual terms")
        assert collect(instance, order_port, order_id=SECOND)["status"] == "accepted"
        check_line(buyer_line(owner, SECOND, 3), draft, binding, state="review", quantity=2, backed=1)
        check_buyer(owner, draft, binding, SECOND, 3, review=True)
        order_read(orders, SECOND, ordered_at, 4, quantity=2)
        assert collect(instance, order_port, order_id=SECOND)["status"] == "accepted"
        check_line(buyer_line(owner, SECOND, 4), draft, binding, state="active", quantity=2, backed=1)
        check_buyer(owner, draft, binding, SECOND, 4)

        for revision, status in ((5, "SHIPPED"), (6, "CANCELLED")):
            order_read(orders, SECOND, ordered_at, revision, quantity=2, status=status)
            assert collect(instance, order_port, order_id=SECOND)["status"] == "accepted"
            held = buyer_line(owner, SECOND, revision, provider_status=status)
            assert (held["status"], held["backedQuantity"], held["bindingId"], held["offerId"]) == (
                "review", 1, binding, draft["offerId"]), held
            assert held["finished"]["reserved"] is True, held
            check_buyer(owner, draft, binding, SECOND, revision, review=True)
            check_fulfillment(owner, SECOND, held)
        position_export(owner, draft, reserved=True, costs=original_costs)

    offer_row, = [row for row in download(owner, "offers") if row["offer_id"] == draft["offerId"]]
    assert (offer_row["binding_id"], offer_row["simulator_lot_id"], int(offer_row["draft_unit_price_minor"])) == (
        binding, str(LOT), PRICE), offer_row
    assert offer_row["backed_units"] == offer_row["known_draft_value_minor"] == "0", offer_row
    assert not [row for row in download(owner, "offer-backing") if row["offer_id"] == draft["offerId"]]
    assert all(method == "GET" and peer == "127.0.0.1" for method, _, peer in orders.requests)
    assert stock_facts(instance) == baseline
    no_writes(store)


def verify_invalid_orders(instance, owner, store, port):
    draft, _, bound_at = make_listing(instance, owner, store, port)
    ordered_at = max(datetime.now(timezone.utc), bound_at + timedelta(microseconds=1))
    baseline = stock_facts(instance)
    orders = SimulatedOrders()
    scenarios = ((FIRST, bound_at - timedelta(days=1), {}),
                 (SECOND, ordered_at, dict(description="Different inspected set terms")),
                 (71003, ordered_at, dict(price="19.5100")))
    for order, timestamp, terms in scenarios:
        orders.record(order, filed=False)
        order_read(orders, order, timestamp, 1, **terms)
    with running_simulator(orders) as order_port:
        assert scan(instance, order_port, make_id())["status"] == "complete"
        for order, _, _ in scenarios:
            assert collect(instance, order_port, order_id=order)["status"] == "accepted"
            line = buyer_line(owner, order, 1)
            assert (line["backedQuantity"], line["shortfallQuantity"]) == (0, 1), line
            assert line.get("finished") is None and stock(owner, draft).get("buyer") is None, line
            check_legacy_fulfillment(owner, order)
    position_export(owner, draft, reserved=False)
    assert all(method == "GET" and peer == "127.0.0.1" for method, _, peer in orders.requests)
    assert stock_facts(instance) == baseline
    no_writes(store)


def verify_reinspection(instance, owner, store, port):
    draft, binding, bound_at = make_listing(instance, owner, store, port)
    ordered_at = max(datetime.now(timezone.utc), bound_at + timedelta(microseconds=1))
    orders = SimulatedOrders()
    third = 71003
    for order in (FIRST, SECOND, third):
        orders.record(order, filed=False)
        order_read(orders, order, ordered_at, 1)
    with running_simulator(orders) as order_port:
        assert scan(instance, order_port, make_id())["status"] == "complete"
        for order in (FIRST, SECOND, third):
            assert collect(instance, order_port, order_id=order)["status"] == "accepted"
        missing = dict(commandId=make_id(), positionId=draft["positionId"], locationId=draft["locationId"],
                       confirmedLocationCode=BIN, expectedRevision=1, expectedInspectionVersion=0, countedQuantity=0,
                       assessment="missing", reason="Empty training bin", closeReview=False)
        owner.call("finished-inspections", "POST", missing, headers=HEADERS, expected=(200, 201))
        protected = buyer_line(owner, FIRST, 1)
        check_line(protected, draft, binding, state="review", quantity=1, backed=1)
        assert protected["reason"] == "finished_inspection_required"
        check_fulfillment(owner, FIRST, protected, inspection=True)
        check_buyer(owner, draft, binding, FIRST, 1, review=True)
        order_read(orders, FIRST, ordered_at, 2, status="CANCELLED")
        assert collect(instance, order_port, order_id=FIRST)["status"] == "accepted"
        assert not stock(owner, draft).get("buyer")
        check_legacy_fulfillment(owner, FIRST)
        recheck = dict(missing, commandId=make_id(), expectedInspectionVersion=1, countedQuantity=1,
                       assessment="match", observedContents=CONTENTS, reason="Inspected the recovered set", closeReview=True)
        owner.call("finished-inspections", "POST", recheck, headers=HEADERS, expected=(200, 201))
        assert collect(instance, order_port, order_id=third)["status"] == "unchanged"
        check_buyer(owner, draft, binding, SECOND, 1)
        check_line(buyer_line(owner, third, 1), draft, binding, state="active", quantity=1, backed=0)
        reassigned = buyer_line(owner, SECOND, 1)
        check_fulfillment(owner, SECOND, reassigned)
        selected = owner.call(f"marketplace/orders/{SECOND}/revisions")["selected"]
        check_interrupted_read(instance, owner, selected, order=SECOND)
        check_fulfillment(owner, SECOND, buyer_line(owner, SECOND, 1), untrusted=True)
    no_writes(store)


def check_mixed_pick_list(owner, revision):
    from verify_fulfillment_shipping import fetch_document

    path = f"fulfillment/orders/{FIRST}/"
    shipping = owner.call(path + "shipping", headers=FULFILLMENT_HEADERS)
    command = dict(commandId=make_id(), orderId=str(FIRST), expectedRevision=revision, kind="pick", format="Letter",
                   parcelId=None, expectedPackVersion=None, expectedAddressReviewId=None, expectedPickBasis=shipping["pickBasis"])
    receipt = owner.call("fulfillment/documents", "POST", command, headers=FULFILLMENT_HEADERS, expected=(200, 201))
    assert owner.call("fulfillment/documents", "POST", command, headers=FULFILLMENT_HEADERS) == receipt
    document, _ = fetch_document(owner, path + "documents/" + receipt["entityId"] + "/print")
    assert b"Finished items are separate." in document and b"MIXED-BIN" in document and BIN.encode() not in document


def verify_mixed_reduction(instance, owner, store, port):
    draft, binding, _ = make_listing(instance, owner, store, port)
    receipt_lot = LOT + 2
    _, purchase, placement = receive(owner, draft["catalogId"], "MIXED-BIN", setContents=CONTENTS)
    offer = write(owner, "receiving/offers", placement["revision"], purchaseId=purchase,
                  catalogId=draft["catalogId"], currency="USD", unitPriceMinor=PRICE,
                  backing=[dict(placementId=placement["entityId"], quantity=1)], setContents=CONTENTS)["entityId"]
    with store.lock:
        store.lots[receipt_lot] = dict(provider_lot(receipt_lot, ITEM, "Training set", DESCRIPTION, 1,
                                                    "19.5000", "Y"), provider_scope="Y")
    sweep(instance, port)
    choice = owner.call(f"{LOTS}?inventoryId={receipt_lot}&offerId={offer}", headers=HEADERS)
    owner.call(LOTS + "/bind", "POST", bind_command(choice, offer, CONTENTS), headers=HEADERS, expected=(200, 201))
    ordered_at = datetime.now(timezone.utc)
    orders = SimulatedOrders()
    with running_simulator(orders) as order_port:
        for revision, quantity, status in ((1, 2, "PAID"), (2, 1, "PAID"), (3, 1, "CANCELLED")):
            order_read(orders, FIRST, ordered_at, revision, quantity=quantity, status=status, receipt_lot=receipt_lot)
            if revision == 1:
                assert scan(instance, order_port, make_id())["status"] == "complete"
            assert collect(instance, order_port, order_id=FIRST)["status"] == "accepted"
            page = owner.call(f"marketplace/orders/{FIRST}/customer-demand", headers=HEADERS)
            finished, ordinary = page["lines"]
            if status == "PAID":
                check_line(finished, draft, binding, state="active", quantity=quantity, backed=1)
                assert ordinary["backedQuantity"] == 1 and ordinary["positions"] and not ordinary.get("finished")
                check_fulfillment(owner, FIRST, finished, legacy=True, receipt_position=placement["entityId"])
                if revision == 2:
                    check_mixed_pick_list(owner, revision)
            else:
                assert all(line["status"] == "cancelled" for line in page["lines"])
                check_legacy_fulfillment(owner, FIRST)
            requests = instance.sql("SELECT inventory_id FROM brickvault.fulfillment_restock_reviews").strip()
            assert requests == (str(receipt_lot) if status == "CANCELLED" else ""), requests
    no_writes(store)


def verify_racing_buyers(instance, owner, store, port):
    draft, binding, bound_at = make_listing(instance, owner, store, port)
    baseline = stock_facts(instance)
    ordered_at = max(datetime.now(timezone.utc), bound_at + timedelta(microseconds=1))
    orders = SimulatedOrders()
    for order in (FIRST, SECOND):
        order_read(orders, order, ordered_at, 1)
    with running_simulator(orders) as order_port:
        assert scan(instance, order_port, make_id())["status"] == "complete"
        gate = Barrier(2, timeout=10)

        def accept(order):
            gate.wait()
            return collect(instance, order_port, order_id=order)["status"]

        with ThreadPoolExecutor(max_workers=2) as pool:
            assert list(pool.map(accept, (FIRST, SECOND))) == ["accepted", "accepted"]
        winner = int(stock(owner, draft)["buyer"]["orderId"])
        assert winner in (FIRST, SECOND)
        for order in (FIRST, SECOND):
            check_line(buyer_line(owner, order, 1), draft, binding,
                       state="active", quantity=1, backed=int(order == winner))
        # Cancel the waiting line first. It never held the unit.
        waiting = SECOND if winner == FIRST else FIRST
        for order in (waiting, winner):
            order_read(orders, order, ordered_at, 2, status="CANCELLED")
            assert collect(instance, order_port, order_id=order)["status"] == "accepted"
            if order == waiting:
                check_buyer(owner, draft, binding, winner, 1)
    assert stock(owner, draft).get("buyer") is None
    assert instance.sql("SELECT count(*) FROM brickvault.fulfillment_restock_reviews").strip() == "0"
    assert instance.sql(f"SELECT count(*) FROM brickvault.fulfillment_order_queue WHERE order_id IN ({FIRST},{SECOND}) "
                        "AND next_action='closed'").strip() == "2"
    position_export(owner, draft, reserved=False)
    assert stock_facts(instance) == baseline
    no_writes(store)


def qualify_finished_reservations(lab, port, browser):
    for label, exercise in (("finished-reservations", verify_reservations), ("finished-terms", verify_invalid_orders),
                            ("finished-competing", verify_racing_buyers), ("finished-reinspection", verify_reinspection),
                            ("finished-mixed", verify_mixed_reduction)):
        store = PublicationStore()
        with simulator(store) as simulator_port, isolated_instance(lab, label, port) as instance:
            exercise(instance, signed_in(browser, instance), store, simulator_port)
    print("Verified one-unit finished buyer coverage, safe reassignment, fulfillment evidence and reconciled CSVs.")


if __name__ == "__main__":
    from instance import probe_listener
    from verify import Browser
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "migration"))
    from rehearsal import local_port

    with TemporaryDirectory(prefix="bv-finished-reservations-") as root:
        qualify_finished_reservations(Path(root), local_port(probe_listener), Browser)
