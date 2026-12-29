"""Exercise outage catch-up, handoff recovery and fictional shipment dispatch in a disposable V2 instance."""

from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import uuid4

from rehearsal import local_port

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "foundation"))
from instance import PG_BIN, probe_listener
from inventory_simulator import READBACK_LOTS, running_simulator
from order_simulator import ORDERS, READBACK_ORDER, SimulatedOrders
from set_opening import check_sweep, read_opening, recheck_opening
from backout_market import sale
from backout_projection import seed_rows
from backout_readback import Readback
from effect_boundary import assess, capture
from fixture_archive import capture_seed
from recovery import row_signatures
from recovery_exclusion import frozen_source
from runtime import running, start, stop
from verify import Browser
from verify_backout import rehearse_return, shipment_proof
from verify_dispatch import reconcile_dispatch
from verify_focused import isolated_instance
from verify_handoff import handoff
from verify_lot_ownership import STOCK, signed_in
from verify_market import Market, expected_listing, full_read
from verify_market_observations import OBSERVATIONS, detail, observe
from verify_marketplace_admission import tick
from verify_order_discovery import DISCOVERY, requests, scan
from verify_order_revisions import collect
from verify_publication import simulator
from verify_set_lot_readback import BINDINGS, READBACK, RESERVATIONS, SOLD, check_observed, comparison, seed_bindings


ORDER = str(READBACK_ORDER)
CONTENTS = [("GET", f"{ORDERS}/{ORDER}{suffix}", "127.0.0.1") for suffix in ("", "/items")]
IMMUTABLE = tuple(name for name in STOCK if name != "current_offer_backing") + BINDINGS + (
    "sim_publication_intents", "fulfillment_movements",
)
OBLIGATION = RESERVATIONS + ("sim_customer_demand_frontiers", "sim_order_revisions", "fulfillment_order_terms")
STABLE = IMMUTABLE + ("current_offer_backing",) + OBLIGATION


def discover(instance, client, port, *, filed=None, revision=None):
    key = str(uuid4())
    attempt = scan(instance, port, key)
    page = client.call(DISCOVERY + "?contents=all")
    assert attempt["id"] == key and attempt["status"] == "complete" and attempt["finishedAt"]
    assert page["latestAttempt"] == page["latestComplete"] == attempt and page["nextBefore"] is None
    assert [(s["filed"], s["status"], s["orderCount"]) for s in attempt["scopes"]] == [
        (False, "read", int(filed is False)), (True, "read", int(filed is True))]
    # Discovery retains earlier sightings. A matching row alone cannot prove fresh coverage.
    if filed is None:
        assert page["orders"] == []
    else:
        row, = page["orders"]
        assert (row["orderId"], row["filed"]) == (ORDER, filed)
        assert row["lastSeenAt"] and row["lastSeenAt"] == attempt["scopes"][int(filed)]["observedAt"]
        assert row["contents"] == {"acceptedRevision": revision, "openReview": False}
    return attempt


def sweep(instance, client, inventory, port):
    key = str(uuid4())
    offset = len(inventory.requests)
    attempt = observe(instance, port, key)
    inventory.check_reads(offset)
    page = client.call(OBSERVATIONS)
    assert attempt["id"] == key and attempt["status"] == "complete" and attempt["finishedAt"]
    assert page["attempts"][0] == page["latestComplete"] == attempt
    assert [(s["scope"], s["status"], s["lotCount"]) for s in attempt["scopes"]] == [
        ("Y", "read", 4), ("S", "read", 0)]
    return key


def check_demand(client, binding, quantity=1, revision=1):
    demand = client.call(f"marketplace/orders/{ORDER}/customer-demand")
    assert (demand["orderId"], demand["providerStatus"], demand["revision"]) == (ORDER, "PAID", revision)
    line, = demand["lines"]
    assert (line["inventoryId"], line["bindingId"], line["offerId"], line["status"], line["quantity"],
            line["backedQuantity"], line["shortfallQuantity"]) == (
        SOLD, binding["id"], binding["offerId"], "active", quantity, quantity, 0)
    reserved, = line["positions"]
    original, = binding["offer"]["backing"]
    assert all(reserved[k] == original[k] for k in ("purchaseId", "deliveryId", "positionId", "locationId", "locationCode"))
    assert reserved["buyerReservedQuantity"] == quantity and reserved["physicalQuantity"] == original["quantity"]
    assert line["protectedQuantity"] == reserved["totalBuyerReservedQuantity"] == quantity
    assert reserved["offerBackedQuantity"] == original["quantity"] - quantity


def check_revision(client, attempt, accepted, *, revision=1, quantity=1):
    page = client.call(f"marketplace/orders/{ORDER}/revisions")
    assert page["latestAttempt"] == attempt and page["openReview"] is None
    assert attempt["orderId"] == ORDER and attempt["revision"] == revision
    assert attempt["headerSimulatorRevision"] == attempt["itemsSimulatorRevision"] == revision
    assert len(page["revisions"]) == revision and page["selected"]["requestId"] == accepted["id"]
    line, = page["selected"]["lines"]
    assert (line["inventoryId"], line["quantity"]) == (SOLD, quantity)


def verify_passes(instance, client, orders, order_port, inventory, inventory_port, bindings, accepted, stable, quantity,
                  *, edited=False):
    revision = accepted["revision"]
    receipts = set()
    for _ in range(2):
        offset = len(orders.requests)
        discovery = discover(instance, client, order_port, filed=True, revision=revision)
        attempt = collect(instance, order_port, order_id=READBACK_ORDER)
        assert orders.requests[offset:] == requests(False, True) + CONTENTS
        assert attempt["status"] == "unchanged"
        check_revision(client, attempt, accepted, revision=revision, quantity=quantity)
        check_demand(client, bindings[SOLD], quantity, revision)
        observed = sweep(instance, client, inventory, inventory_port)
        current = client.call(READBACK)
        assert current["attempt"]["id"] == observed and current["nextAfter"] is None
        issues = {}
        for row, lot in zip(current["rows"], READBACK_LOTS, strict=True):
            key = str(lot.inventory_id)
            remaining = lot.quantity - (quantity if key == SOLD else 0)
            assert row["inventoryId"] == row["lot"]["inventoryId"] == key
            assert row["bindingId"] == bindings[key]["id"] and row["offerId"] == bindings[key]["offerId"]
            assert row["expected"]["backedQuantity"] == row["expected"]["quantity"] == remaining
            assert row["expected"]["description"] == lot.description and row["lot"]["scope"] == "Y"
            assert (row["lot"]["quantity"], row["lot"]["description"]) == expected_listing(lot, quantity, edited)
            assert row["state"] == ("mismatch" if row["issues"] else "matched")
            if row["issues"]:
                issues[key] = row["issues"]
        assert issues == ({"41561": ["quantity_mismatch"], "41562": ["quantity_mismatch"],
                           SOLD: ["description_mismatch"]} if edited else {})
        complete = full_read(instance, inventory, inventory_port, client, bindings, sold=quantity, edited=edited)
        receipts.update((discovery["id"], attempt["id"], observed, complete["attempt"]["id"]))
        assert inventory.received_writes == inventory.pending_writes == 0
        assert row_signatures(instance, instance.database, STABLE) == stable
    assert len(receipts) == 8
    return complete


def amend(instance, client, inventory, orders, order_port, bindings, ordered_at, stable):
    """A changed open order needs new contents. An older or torn pair cannot replace them."""
    revisions = f"marketplace/orders/{ORDER}/revisions"
    first = client.call(revisions)["selected"]
    original = sale(ordered_at)
    header, items = sale(ordered_at, amended=True)
    with inventory.lock:
        inventory.lots[int(SOLD)]["quantity"] -= 1
    orders.set_documents(READBACK_ORDER, header, original[1])
    discover(instance, client, order_port, filed=True, revision=1)
    mixed = collect(instance, order_port, order_id=READBACK_ORDER)
    page = client.call(revisions)
    assert (mixed["status"], mixed["headerSimulatorRevision"], mixed["itemsSimulatorRevision"]) == ("review", 2, 1)
    assert page["openReview"] == mixed and page["selected"] == first
    blocked = client.call(f"fulfillment/orders/{ORDER}/custody")
    assert not blocked["current"] and not blocked["sources"]
    assert row_signatures(instance, instance.database, STABLE) == stable

    orders.set_documents(READBACK_ORDER, header, items)
    accepted = collect(instance, order_port, order_id=READBACK_ORDER)
    assert accepted["status"] == "accepted" and client.call(revisions)["previous"] == first
    check_revision(client, accepted, accepted, revision=2, quantity=2)
    check_demand(client, bindings[SOLD], quantity=2, revision=2)
    amended = row_signatures(instance, instance.database, STABLE)
    assert all(amended[name] == stable[name] for name in IMMUTABLE)
    assert amended["current_buyer_reservations"]["rows"] == 1

    orders.set_documents(READBACK_ORDER, *original)
    older = collect(instance, order_port, order_id=READBACK_ORDER)
    assert (older["status"], older["reason"]) == ("stale", "older-revision")
    assert client.call(revisions)["selected"]["requestId"] == accepted["id"]
    assert row_signatures(instance, instance.database, STABLE) == amended
    orders.set_documents(READBACK_ORDER, header, items)
    return accepted, amended


def exercise(instance, inventory, inventory_port, orders, order_port, *, readback=None):
    client = signed_in(Browser, instance)
    seed = seed_rows()
    archive = capture_seed(PG_BIN, seed)
    lots = read_opening(instance, seed, archive)
    initial = sweep(instance, client, inventory, inventory_port)
    check_sweep(lots, detail(client, initial), initial)
    # The separate fictional supplier receipts establish USD costs. None of
    # the source rates or listing prices is used as a purchase cost.
    # JSON number 0.4 minor units is USD 0.004 for four sets. A cent-rounded
    # receipt would lose the entire cost before the outage even starts.
    bindings = seed_bindings(client, initial, lots=lots, sold_cost_minor=0.4)
    check_observed(comparison(client, initial, bindings, current=True))
    full_read(instance, inventory, inventory_port, client, bindings)
    empty = discover(instance, client, order_port)
    before = row_signatures(instance, instance.database, STABLE)
    assert all(before[name]["rows"] == 0 for name in OBLIGATION + ("sim_publication_intents", "fulfillment_movements"))

    initial_lots = deepcopy(inventory.lots)
    baseline = capture(instance)
    frozen = monotonic()
    with frozen_source(instance) as source:
        ordered_at = datetime.now(timezone.utc)
        orders.record(READBACK_ORDER, filed=False)
        orders.set_documents(READBACK_ORDER, *sale(ordered_at))
        inventory.set_readback_state("sale")
        alternate = monotonic()
        catch_up = rehearse_return(source, baseline, inventory, inventory_port, initial_lots, ordered_at, archive,
                                   order_port=order_port, readback=readback)
        alternate_elapsed = monotonic() - alternate
    orders.set_available(filed=False, available=False)
    start(instance)
    restarted = monotonic()
    client = signed_in(Browser, instance)
    partial = scan(instance, order_port, str(uuid4()))
    page = client.call(DISCOVERY)
    assert partial["status"] == "incomplete" and page["latestAttempt"] == partial
    assert page["latestComplete"] == empty and not page["orders"]
    assert [(s["filed"], s["status"], s["orderCount"]) for s in partial["scopes"]] == [
        (False, "failed", None), (True, "read", 0)]
    reduced = sweep(instance, client, inventory, inventory_port)
    rows = comparison(client, reduced, bindings, current=True)
    check_observed(rows, sold=True)
    assert rows[SOLD]["issues"] == ["quantity_mismatch"]
    assert row_signatures(instance, instance.database, STABLE) == before

    orders.set_available(filed=False, available=True)
    discover(instance, client, order_port, filed=False)
    offset = len(orders.requests)
    accepted = tick(instance, order_port)["intake"]["attempt"]
    assert accepted["status"] == "accepted"
    # A second list read may be due on a slower machine, before the automatic content read.
    assert orders.requests[offset:] in (CONTENTS, requests(False, True) + CONTENTS)
    check_revision(client, accepted, accepted)
    check_demand(client, bindings[SOLD])
    reserved = monotonic()
    stable = row_signatures(instance, instance.database, STABLE)
    assert all(stable[name] == before[name] for name in IMMUTABLE)
    assert all(stable[name]["rows"] == 1 for name in OBLIGATION)
    decision = assess(baseline, capture(instance))
    assert decision["branch"] == "preserve" and "sim_customer_demand_allocations" in decision["changed"]
    print(f"Fictional sale during outage. Stop through restart excluding alternate branch "
          f"{restarted - frozen - alternate_elapsed:.2f}s. "
          f"Restart through verified reservation including failed scan {reserved - restarted:.2f}s.", flush=True)

    prior = client.call(DISCOVERY)
    second = monotonic()
    stop(instance)
    assert not running(instance)
    orders.record(READBACK_ORDER, filed=True)
    orders.set_available(filed=True, available=False)
    inventory.set_readback_state("description-drift")
    # The sold variant is unchanged in quantity. The other two edits cancel in the store total.
    with inventory.lock:
        inventory.lots[41561]["quantity"] += 1
        inventory.lots[41562]["quantity"] -= 1
    start(instance)
    client = signed_in(Browser, instance)
    # The filed read now fails. The last known row still says unfiled even though
    # the current unfiled response is empty. It cannot establish fresh coverage.
    incomplete = scan(instance, order_port, str(uuid4()))
    retained = client.call(DISCOVERY)
    assert retained["latestAttempt"] == incomplete and incomplete["status"] == "incomplete"
    assert retained["latestComplete"] == prior["latestComplete"]
    assert retained["orders"] == prior["orders"] and retained["orders"][0]["filed"] is False
    assert [(s["filed"], s["status"], s["orderCount"]) for s in incomplete["scopes"]] == [
        (False, "read", 0), (True, "failed", None)]
    orders.set_available(filed=True, available=True)
    discover(instance, client, order_port, filed=True, revision=1)
    offset = len(orders.requests)
    replay = collect(instance, order_port, accepted["id"], order_id=READBACK_ORDER)
    assert replay == accepted and len(orders.requests) == offset
    edited = verify_passes(instance, client, orders, order_port, inventory, inventory_port, bindings, accepted,
                           stable, 1, edited=True)
    # Restore only the quantities in the simulator. The description must still fail independently.
    inventory.set_readback_state("description-drift")
    changed = sweep(instance, client, inventory, inventory_port)
    rows = comparison(client, changed, bindings, sold=True, current=True)
    check_observed(rows, sold=True, drift=True)
    assert rows[SOLD]["issues"] == ["description_mismatch"]
    assert row_signatures(instance, instance.database, STABLE) == stable

    # Correct the fixture externally. The application must never rewrite the simulated listing.
    inventory.set_readback_state("sale")
    full_read(instance, inventory, inventory_port, client, bindings, sold=1, retain=edited)
    assert row_signatures(instance, instance.database, STABLE) == stable
    verify_passes(instance, client, orders, order_port, inventory, inventory_port, bindings, accepted, stable, 1)
    filing_elapsed = monotonic() - second
    print(f"Filing change, two passes with offsetting edits, partial coverage and two clean passes took "
          f"{filing_elapsed:.2f}s. "
          "One reservation remained against the original position.", flush=True)
    amended, after = amend(instance, client, inventory, orders, order_port, bindings, ordered_at, stable)
    verify_passes(instance, client, orders, order_port, inventory, inventory_port, bindings, amended, after, 2)
    print("Mixed and stale revisions blocked. Two fresh checks confirmed two reserved in one position.", flush=True)
    backing = after["current_offer_backing"]
    client, tracking = handoff(instance, client, inventory, inventory_port, bindings, backing)
    assert inventory.received_writes == inventory.pending_writes == 0
    assert all(method == "GET" and peer == "127.0.0.1" for method, _, _, peer in inventory.requests)
    print("Only loopback GETs during catch-up. Beginning the fictional publisher exercise.", flush=True)
    # Copy the accepted fixture to the inventory simulator and verify the same order on that
    # transport before commissioning it for a separate, local-only shipment exercise.
    inventory.set_shipping_documents(*orders.documents[READBACK_ORDER])
    inventory.orders[True] = [orders.summaries[READBACK_ORDER]]
    discover(instance, client, inventory_port, filed=True, revision=2)
    attempt = collect(instance, inventory_port, order_id=READBACK_ORDER)
    assert attempt["status"] == "unchanged"
    check_revision(client, attempt, amended, revision=2, quantity=2)
    client = reconcile_dispatch(instance, client, inventory, inventory_port, bindings, tracking, backing, baseline)
    assert recheck_opening(instance, seed, archive) == lots
    print("All four set variants traced from sealed opening through shipment. "
          "The source ledger still records 14 unknown-cost units.", flush=True)
    attested = capture(instance)
    proof = shipment_proof(client, bindings[SOLD], tracking)
    with frozen_source(instance) as source:
        preserve = rehearse_return(source, baseline, inventory, inventory_port, initial_lots, ordered_at, archive,
                                   proof=proof, attested=attested, readback=readback)
    return dict(catch_up=catch_up, preserve=preserve,
                restart_us=round((restarted - frozen - alternate_elapsed) * 1_000_000),
                reservation_us=round((reserved - restarted) * 1_000_000),
                filing_us=round(filing_elapsed * 1_000_000))


def verify_readback():
    """Close all disposable services before releasing the two verified fictional images."""
    if not __debug__:
        raise RuntimeError("Run the rehearsal with assertions enabled.")
    readback = Readback()
    inventory = Market()
    orders = SimulatedOrders()
    orders.filed.clear()
    with TemporaryDirectory(prefix="bv-m8-catchup-") as directory:
        with simulator(inventory) as inventory_port, running_simulator(orders) as order_port:
            with isolated_instance(Path(directory), "catchup", local_port(probe_listener)) as instance:
                receipt = exercise(instance, inventory, inventory_port, orders, order_port, readback=readback)
    assert all(method == "GET" and peer == "127.0.0.1" for method, _, peer in orders.requests)
    return receipt, readback.finish(receipt)


def verify():
    return verify_readback()[0]


if __name__ == "__main__":
    if len(sys.argv) != 1:
        raise SystemExit("The fictional rehearsal takes no arguments.")
    verify()
