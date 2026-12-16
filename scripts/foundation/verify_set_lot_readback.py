"""Qualify the four fictional used-set lots through installed collectors and signed-in readback."""

from datetime import datetime, timezone
from decimal import Decimal
from uuid import uuid4

from inventory_simulator import (PATH, READBACK_DRIFT, READBACK_LOTS, READBACK_MISSING_LOT, READBACK_NAME,
                                 READBACK_SET, READBACK_SOLD_LOT, SimulatedStore, running_simulator)
from order_simulator import READBACK_ORDER, SimulatedOrders, set_lot_sale
from recovery import row_signatures
from runtime import start, stop
from verify_customer_demand import write
from verify_lot_ownership import LOTS, STOCK, command, order_lines, selection, signed_in
from verify_market_observations import detail, observe
from verify_order_discovery import scan
from verify_order_revisions import collect


READBACK = "marketplace/lot-readback"
BINDINGS = ("sim_lot_bindings", "sim_lot_binding_retirements", "current_sim_lot_bindings")
RESERVATIONS = ("sim_customer_demand_events", "sim_customer_demand_allocations", "current_buyer_reservations")
SOLD = str(READBACK_SOLD_LOT)
MISSING = str(READBACK_MISSING_LOT)


def seed_bindings(client, sweep, *, lots=READBACK_LOTS, sold_cost_minor=None):
    catalog = write(client, "catalog", 0, itemType="set", itemNumber=READBACK_SET, variant=None,
                    name=READBACK_NAME, colorState="not-applicable", colorId=None, condition="used",
                    completeness="complete", source="Readback qualification", license="operator-owned",
                    mapping="confirmed")["entityId"]
    bindings = {}
    for lot in lots:
        inventory_id = str(lot.inventory_id)
        code = "READBACK-" + inventory_id
        contents = dict(includesBox=lot.includes_box, includesInstructions=lot.includes_instructions)
        location = write(client, "locations", 0, code=code, name="Fictional set shelf")["entityId"]
        purchase = write(client, "receiving/purchases", 0, reference="RECEIPT-" + code, source="Fictional supplier",
                         currency="USD", orderedQuantity=lot.quantity, pendingChargeMinor=None)["entityId"]
        cost = dict(itemCostMinor=1250)
        if inventory_id == SOLD and sold_cost_minor is not None:
            cost = dict(itemCostMinor=sold_cost_minor, amountScaleVersion=2)
        delivery = write(client, "receiving/deliveries", 1, purchaseId=purchase, catalogId=catalog,
                         quantity=lot.quantity, reference="Inspected sets " + inventory_id,
                         setContents=contents, **cost)["entityId"]
        position = write(client, "receiving/putaway", 2, purchaseId=purchase, deliveryId=delivery, catalogId=catalog,
                         locationId=location, confirmedLocationCode=code, quantity=lot.quantity,
                         setContents=contents)["entityId"]
        offer = write(client, "receiving/offers", 3, purchaseId=purchase, catalogId=catalog, currency="USD",
                      unitPriceMinor=int(Decimal(lot.unit_price) * 100), setContents=contents,
                      backing=[{"placementId": position, "quantity": lot.quantity}])["entityId"]
        compared = selection(client, inventory_id, offer)
        assert compared["sweepId"] == sweep and not compared["reasons"], compared
        receipt = client.call(LOTS + "/bind", "POST", command(compared, offer, contents), expected=(200, 201))
        binding, = selection(client, inventory_id, offer)["bindings"]
        assert binding["id"] == receipt["entityId"] and binding["setContents"] == contents
        share, = binding["offer"]["backing"]
        assert share == {"purchaseId": purchase, "deliveryId": delivery, "positionId": position,
                         "locationId": location, "locationCode": code, "quantity": lot.quantity}
        bindings[inventory_id] = binding
    return bindings


def comparison(client, sweep, bindings, *, sold=False, current=False):
    query = READBACK if current else f"{READBACK}?sweepId={sweep}"
    page = client.call(query)
    assert page["source"] == "bricklink-simulator" and page["attempt"]["id"] == sweep and page["asOf"], page
    assert page["nextAfter"] is None
    assert [row["inventoryId"] for row in page["rows"]] == list(bindings)
    rows = {row["inventoryId"]: row for row in page["rows"]}
    for lot in READBACK_LOTS:
        key = str(lot.inventory_id)
        row, binding = rows[key], bindings[key]
        assert (row["bindingId"], row["offerId"], row["bindingSweepId"], row["bindingObservedAt"]) == (
            binding["id"], binding["offerId"], binding["sweepId"], binding["observedAt"]), row
        expected = row["expected"]
        remaining = lot.quantity - int(sold and key == SOLD)
        assert (expected["initialQuantity"], expected["backedQuantity"], expected["quantity"]) == (
            lot.quantity, remaining, remaining), row
        assert (expected["scope"], expected["stockRoomId"], expected["description"], expected["currency"],
                Decimal(expected["unitPrice"]), expected["setContents"]) == (
            "Y", None, lot.description, "USD", Decimal(lot.unit_price), binding["setContents"]), row
    return rows


def check_observed(rows, *, sold=False, drift=False, consolidation=False, incomplete=False):
    merged_quantity = next(lot.quantity for lot in READBACK_LOTS if str(lot.inventory_id) == MISSING)
    for lot in READBACK_LOTS:
        key = str(lot.inventory_id)
        row = rows[key]
        issues = {"incomplete_sweep"} if incomplete else set()
        if consolidation and key == MISSING:
            assert row["state"] == ("unverified" if incomplete else "missing"), row
            assert row["lot"] is None and row["observedAt"] is None, row
            assert set(row["issues"]) == issues | {"lot_not_observed"}, row
            continue
        assert row["observedAt"] and row["lot"]["inventoryId"] == key
        assert (row["lot"]["itemNumber"], row["lot"]["itemType"], row["lot"]["scope"],
                Decimal(row["lot"]["unitPrice"])) == (READBACK_SET, "SET", "Y", Decimal(lot.unit_price)), row
        expected_quantity = lot.quantity - int(sold and key == SOLD)
        if consolidation and key == SOLD:
            expected_quantity += merged_quantity
        assert row["lot"]["quantity"] == expected_quantity, row
        assert row["lot"]["description"] == (READBACK_DRIFT if drift and key == SOLD else lot.description), row
        if drift and key == SOLD:
            issues.add("description_mismatch")
        if expected_quantity != row["expected"]["quantity"]:
            issues.add("quantity_mismatch")
        state = "mismatch" if issues else "matched"
        assert row["state"] == ("unverified" if incomplete else state) and set(row["issues"]) == issues, row


def accept_set_sale(instance, client, binding):
    store = SimulatedOrders()
    store.record(READBACK_ORDER, filed=False)
    store.set_documents(READBACK_ORDER, *set_lot_sale(datetime.now(timezone.utc)))
    request_id = str(uuid4())
    with running_simulator(store) as port:
        assert scan(instance, port, str(uuid4()))["status"] == "complete"
        accepted = collect(instance, port, request_id, order_id=READBACK_ORDER)
        assert accepted["status"] == "accepted"
        request_count = len(store.requests)
        assert collect(instance, port, request_id, order_id=READBACK_ORDER) == accepted
        assert len(store.requests) == request_count
    lines = order_lines(client, READBACK_ORDER)
    assert set(lines) == {SOLD} and lines[SOLD]["binding"]["id"] == binding["id"], lines
    demand, = client.call(f"marketplace/orders/{READBACK_ORDER}/customer-demand")["lines"]
    assert (demand["inventoryId"], demand["bindingId"], demand["offerId"], demand["status"], demand["quantity"],
            demand["backedQuantity"], demand["shortfallQuantity"]) == (
        SOLD, binding["id"], binding["offerId"], "active", 1, 1, 0), demand
    reserved, = demand["positions"]
    original, = binding["offer"]["backing"]
    source_fields = ("purchaseId", "deliveryId", "positionId", "locationId", "locationCode")
    assert {field: reserved[field] for field in source_fields} == {field: original[field] for field in source_fields}
    assert reserved["buyerReservedQuantity"] == 1 and reserved["physicalQuantity"] == original["quantity"], reserved


def exercise(instance, client):
    type(client)(instance).call(READBACK, expected=401)
    empty = client.call(READBACK)
    assert empty["attempt"] is None and not empty["rows"]
    store = SimulatedStore(set_lot_readback="baseline")
    immutable_tables = tuple(table for table in STOCK if table != "current_offer_backing") + BINDINGS
    with running_simulator(store) as port:
        def sweep(state, expected):
            store.set_readback_state(state)
            sweep_id = str(uuid4())
            attempt = observe(instance, port, sweep_id)
            assert attempt["status"] == expected, attempt
            return sweep_id, attempt

        baseline, _ = sweep("baseline", "complete")
        original_observation = detail(client, baseline)
        bindings = seed_bindings(client, baseline)
        pristine = row_signatures(instance, instance.database, immutable_tables)
        check_observed(comparison(client, baseline, bindings, current=True))

        accept_set_sale(instance, client, bindings[SOLD])
        assert row_signatures(instance, instance.database, immutable_tables) == pristine
        stable_tables = STOCK + BINDINGS + RESERVATIONS
        after_sale = row_signatures(instance, instance.database, stable_tables)
        sale, _ = sweep("sale", "complete")
        check_observed(comparison(client, sale, bindings, sold=True, current=True), sold=True)
        drift, _ = sweep("description-drift", "complete")
        check_observed(comparison(client, drift, bindings, sold=True, current=True), sold=True, drift=True)
        consolidated, _ = sweep("consolidation", "complete")
        check_observed(comparison(client, consolidated, bindings, sold=True, current=True), sold=True, drift=True,
                       consolidation=True)

        incomplete, incomplete_attempt = sweep("incomplete", "incomplete")
        assert [(s["scope"], s["status"], s["lotCount"]) for s in incomplete_attempt["scopes"]] == [
            ("Y", "read", 3), ("S", "failed", None)]
        partial = comparison(client, incomplete, bindings, sold=True, current=True)
        check_observed(partial, sold=True, drift=True, consolidation=True, incomplete=True)
        assert {key: row["observedAt"] for key, row in partial.items() if row["lot"] is not None} == {
            key: incomplete_attempt["scopes"][0]["observedAt"] for key in bindings if key != MISSING}
        check_observed(comparison(client, baseline, bindings, sold=True))
        assert detail(client, baseline) == original_observation
        first = client.call(f"{READBACK}?sweepId={sale}&limit=2")
        second = client.call(f"{READBACK}?sweepId={sale}&limit=2&after={first['nextAfter']}")
        assert first["nextAfter"] == "41562" and second["nextAfter"] is None
        assert [row["inventoryId"] for row in first["rows"] + second["rows"]] == list(bindings)
        for inventory_id, binding in bindings.items():
            assert selection(client, inventory_id, binding["offerId"])["bindings"] == [binding]
        assert observe(instance, port, incomplete) == incomplete_attempt
        assert store.requests == [("GET", f"{PATH}?status={scope}", "127.0.0.1") for _ in range(5) for scope in ("Y", "S")]
        assert row_signatures(instance, instance.database, stable_tables) == after_sale


def qualify_set_lot_readback(lab, port, init, browser, run_tests):
    instance = init(lab / "set-lot-readback", lab / "set-lot-readback-keys", port)
    try:
        start(instance)
        exercise(instance, signed_in(browser, instance))
        run_tests(instance, "set-lot-readback")
    finally:
        stop(instance)
    print("Four backed set lots, selected-lot sale, description drift, consolidation and incomplete readback passed.", flush=True)
