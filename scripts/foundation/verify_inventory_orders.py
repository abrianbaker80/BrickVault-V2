"""Trace a simulator inventory ID through saved order revisions in a disposable release lab."""

from datetime import datetime
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from urllib.parse import urlencode
from uuid import uuid4

from inventory_simulator import running_simulator
from order_simulator import LIST_PATHS, ORDERS, SimulatedOrders, order_documents
from recovery import row_signatures
from verify_focused import isolated_instance
from verify_lot_ownership import STOCK, signed_in
from verify_order_discovery import scan
from verify_order_revisions import check_interrupted_read, collect


PAGE = "marketplace/lot-ownership/orders"
BOXED = 41001
LOOSE = 41002
AMENDED = 71001
INTERRUPTED = 71002
MORE = (*range(90000, 90018), 110002)
UNRELATED = 110003
UNREAD = 110004
FIELDS = {"orderId", "lotRevision", "lotQuantity", "lotObservedAt", "latestRevision", "latestStatus",
          "latestRead", "reviewRequired"}
FACTS = (*STOCK, "commands", "sim_order_scans", "sim_order_scan_scopes", "sim_order_read_requests",
         "sim_order_read_headers", "sim_order_read_attempts", "sim_order_revisions", "fulfillment_order_terms",
         "sim_lot_bindings", "sim_lot_binding_retirements", "sim_order_lot_resolutions", "sim_publication_intents",
         "sim_marketplace_calls", "sim_marketplace_call_outcomes")


def route(inventory_id, before=None):
    query = {"inventoryId": inventory_id}
    if before is not None:
        query["before"] = before
    return f"{PAGE}?{urlencode(query)}"


def ledger(instance):
    return (row_signatures(instance, instance.database, FACTS),
            instance.sql("SELECT command_id FROM brickvault.jobs ORDER BY command_id"))


def verify(instance, owner, store, port):
    def history(inventory_id, orders, *, before=None, next_before=None):
        with store.lock:
            requests = list(store.requests)
        page = owner.call(route(inventory_id, before))
        with store.lock:
            assert store.requests == requests, "Inventory order history contacted the simulator."
        assert set(page) == {"source", "asOf", "inventoryId", "rows", "nextBefore"}, page
        assert page["source"] == "bricklink-simulator" and page["inventoryId"] == str(inventory_id), page
        assert datetime.fromisoformat(page["asOf"]).tzinfo is not None, page
        rows = page["rows"]
        assert [row["orderId"] for row in rows] == [str(order) for order in orders], page
        assert page["nextBefore"] == (None if next_before is None else str(next_before)), page
        # Strict field names exclude buyer, shipping, payment, private order terms and arbitrary line data.
        assert all(set(row) == FIELDS and datetime.fromisoformat(row["lotObservedAt"]).tzinfo for row in rows), page
        return rows

    before_reads = ledger(instance)
    type(owner)(instance).call(route(LOOSE), expected=401)
    owner.call(PAGE, expected=400)
    for invalid in ("", "0", "-1", "041002", "41002.0", "9223372036854775808"):
        owner.call(route(invalid), expected=400)
        owner.call(route(LOOSE, invalid), expected=400)
    history(LOOSE, [])
    assert ledger(instance) == before_reads

    for order in (*MORE, UNRELATED, UNREAD):
        store.record(order, filed=order % 2 == 0)
    attempt = scan(instance, port, str(uuid4()))
    assert attempt["status"] == "complete", attempt
    history(LOOSE, [])  # Discovery alone contains no accepted line evidence.

    for order in (AMENDED, INTERRUPTED):
        store.set_documents(order, *order_documents(order))
        attempt = collect(instance, port, order_id=order)
        assert attempt["status"] == "accepted" and attempt["revision"] == 1, attempt
    original = owner.call(f"marketplace/orders/{AMENDED}/revisions")["selected"]
    second = owner.call(f"marketplace/orders/{INTERRUPTED}/revisions")["selected"]
    filed, initial = history(LOOSE, [INTERRUPTED, AMENDED])
    assert initial == dict(orderId=str(AMENDED), lotRevision=1, lotQuantity=2, lotObservedAt=original["observedAt"],
                           latestRevision=1, latestStatus="PAID", latestRead="accepted", reviewRequired=False), initial
    assert filed["latestStatus"] == "COMPLETED" and filed["lotObservedAt"] == second["observedAt"], filed

    accepted_header, accepted_items = order_documents(AMENDED, "amended")
    accepted_header["data"]["status"] = "SHIPPED"
    store.set_documents(AMENDED, accepted_header, accepted_items)
    attempt = collect(instance, port, order_id=AMENDED)
    assert attempt["status"] == "accepted" and attempt["revision"] == 2, attempt
    amended = owner.call(f"marketplace/orders/{AMENDED}/revisions")["selected"]
    historical, = history(LOOSE, [AMENDED], before=INTERRUPTED)
    current, = history(BOXED, [AMENDED], before=INTERRUPTED)
    assert historical == dict(initial, latestRevision=2, latestStatus="SHIPPED"), historical
    assert current == dict(historical, lotRevision=2, lotQuantity=2, lotObservedAt=amended["observedAt"]), current

    store.set_documents(AMENDED, *order_documents(AMENDED, "review"))
    assert collect(instance, port, order_id=AMENDED)["status"] == "review"
    in_review, = history(LOOSE, [AMENDED], before=INTERRUPTED)
    assert in_review == dict(historical, latestRead="review", reviewRequired=True), in_review
    store.set_documents(AMENDED, *order_documents(AMENDED))
    assert collect(instance, port, order_id=AMENDED)["status"] == "stale"
    stale, = history(LOOSE, [AMENDED], before=INTERRUPTED)
    assert stale == dict(in_review, latestRead="stale"), stale
    store.set_documents(AMENDED, accepted_header, accepted_items)
    assert collect(instance, port, order_id=AMENDED)["status"] == "unchanged"
    cleared, = history(LOOSE, [AMENDED], before=INTERRUPTED)
    assert cleared == dict(historical, latestRead="unchanged"), cleared

    check_interrupted_read(instance, owner, second, order=INTERRUPTED)
    interrupted, _ = history(LOOSE, [INTERRUPTED, AMENDED])
    assert interrupted == dict(filed, latestRead="interrupted", reviewRequired=True), interrupted

    # Mixed-width IDs distinguish numeric ordering from lexicographic ordering.
    for order in MORE:
        store.set_documents(order, *order_documents(order))
        assert collect(instance, port, order_id=order)["status"] == "accepted"
    store.set_documents(UNRELATED, *order_documents(UNRELATED, "amended"))
    assert collect(instance, port, order_id=UNRELATED)["status"] == "accepted"
    most_recent = list(reversed(MORE)) + [INTERRUPTED]
    before_reads = ledger(instance)
    top = history(LOOSE, most_recent, next_before=INTERRUPTED)
    assert top[-1] == interrupted, top
    tail, = history(LOOSE, [AMENDED], before=INTERRUPTED)
    assert tail == cleared, tail
    history(LOOSE, most_recent[1:] + [AMENDED], before=most_recent[0])
    history(LOOSE, [], before=AMENDED)
    for other_lot in (4100, 410020, 9223372036854775807):
        history(other_lot, [])
    assert ledger(instance) == before_reads

    with store.lock:
        assert all(method == "GET" and peer == "127.0.0.1" and (target in LIST_PATHS.values() or
                   target.startswith(ORDERS + "/")) for method, target, peer in store.requests), store.requests


def qualify_inventory_orders(lab, port, browser):
    store = SimulatedOrders()
    with running_simulator(store) as simulator_port, isolated_instance(lab, "inventory-orders", port) as instance:
        verify(instance, signed_in(browser, instance), store, simulator_port)
    print("Verified exact simulator lot order history, review states, read-only evidence and numeric pagination.")


if __name__ == "__main__":
    from instance import probe_listener
    from verify import Browser
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "migration"))
    from rehearsal import local_port

    with TemporaryDirectory(prefix="bv-inventory-orders-") as root:
        qualify_inventory_orders(Path(root), local_port(probe_listener), Browser)
