"""Run the installed collector across an outage with sixty fictional paid orders."""

from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import uuid4

from batch_opening import check_claims, opening_parts
from rehearsal import local_port

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "foundation"))
from instance import probe_listener
from inventory_simulator import provider_lot, running_simulator
from order_simulator import ORDERS, SimulatedOrders, order_documents
from recovery import row_signatures
from runtime import running, start, stop
from verify import Browser
from verify_add_part import base_request, save
from verify_catchup import IMMUTABLE, OBLIGATION, STABLE
from verify_customer_demand import write
from verify_focused import isolated_instance
from verify_lot_ownership import LOTS, command, selection, signed_in
from verify_market import Market
from verify_market_observations import detail, observe
from verify_order_discovery import DISCOVERY, requests, scan
from verify_order_revisions import collect
from verify_publication import simulator
from verify_set_lot_readback import READBACK


def store():
    # Independent fictional seller records for the selected slice, including
    # its confirmed USD selling terms. No legacy rate is a purchase receipt.
    inventory = Market()
    inventory.lots.clear()
    for i in range(41, 101):
        lot = provider_lot(90000+i, f"Training-{i}", "Fictional brick", "Used blue brick", 16, "1.2500", "Y")
        lot["item"]["type"] = "PART"
        lot.update(provider_scope="Y", color_id=2, completeness=None)
        inventory.lots[90000+i] = lot
    return inventory


def sweep(instance, client, inventory, port, parts, sold):
    offset = len(inventory.requests)
    key = str(uuid4())
    result = observe(instance, port, key)
    inventory.check_reads(offset)
    page = detail(client, key)
    assert result["id"] == key and result["status"] == "complete" and page["attempt"] == result
    assert len(page["lots"]) == len(parts)
    for part, row in zip(parts, sorted(page["lots"], key=lambda row: int(row["inventoryId"])), strict=True):
        assert (row["inventoryId"], row["itemType"], row["itemNumber"], row["colorId"], row["condition"],
                row["quantity"], row["description"], row["scope"], row["completeness"], Decimal(row["unitPrice"])) == (
            str(part.listing), "PART", part.number, 2, "U", part.quantity - sold, "Used blue brick", "Y", None, Decimal("1.25"))
    return key


def receive(client, parts, sweep_id):
    # Keep the simulated purchasing evidence separate from the migration ledger.
    # Exercise normal Add Part, including a lost-response retry, with cost unknown.
    purchase = write(client, "receiving/purchases", 0, reference="Training bulk intake",
                     source="Fictional supplier", currency="USD", orderedQuantity=960, pendingChargeMinor=None)
    result = {}
    revision = purchase["revision"]
    for part in parts:
        catalog = write(client, "catalog", 0, itemType="part", itemNumber=part.number, variant=None,
                        name="Fictional brick", colorId=2, colorState="known", condition="used",
                        completeness="not-applicable", source="Training", license="operator-owned", mapping="confirmed")
        location = write(client, "locations", 0, code=part.bin_code, name="Training bin")
        body = base_request(catalog["entityId"], purchase["entityId"], location["entityId"], part.bin_code)
        body.update(expectedRevision=revision, quantity=part.quantity, draftPrice=dict(currency="USD", unitPriceMinor=125))
        receipt = save(client, body)
        assert save(client, body) == receipt
        revision = receipt["purchaseRevision"]
        offer = receipt["offerId"]
        key = str(part.listing)
        compared = selection(client, key, offer)
        assert compared["sweepId"] == sweep_id and not compared["reasons"]
        bind = command(compared, offer, None)
        bind["reason"] = "Compared part, color, condition, price, quantity and bin in the training store."
        binding = client.call(LOTS + "/bind", "POST", bind, expected=(200, 201))
        result[key] = dict(binding=binding["entityId"], receipt=receipt, location=location["entityId"])
    return result


def sales(orders, inventory, *, opening_time=None):
    when = opening_time or datetime.now(timezone.utc).isoformat()
    for i in range(41, 101):
        key = 80000+i
        header, items = order_documents(key)
        for document in (header, items):
            document["meta"]["simulator_batch_count"] = 1
        header["data"].update(date_ordered=when, unique_count=1, total_count=2)
        header["data"]["payment"]["date_paid"] = when
        header["data"]["cost"]["subtotal"] = "2.5000"
        if opening_time:
            header["data"]["cost"]["grand_total"] = "2.5000"
        items["data"] = [[dict(inventory_id=90000+i, item={"type": "PART", "no": f"Training-{i}"},
                               color_id=2, new_or_used="U", quantity=2, description="Used blue brick",
                               unit_price="1.2500", currency_code="USD")]]
        orders.set_documents(key, header, items)
        orders.record(key, filed=i % 2 == 0)
        with inventory.lock:
            inventory.lots[90000+i]["quantity"] -= 2


def discover(instance, client, orders, port, accepted):
    offset = len(orders.requests)
    attempt = scan(instance, port, str(uuid4()))
    assert orders.requests[offset:] == requests(False, True)
    assert attempt["status"] == "complete"
    assert [(r["filed"], r["status"], r["orderCount"]) for r in attempt["scopes"]] == [
        (False, "read", 30), (True, "read", 30)]
    # A restart must recover the pending set from persisted results on every page.
    seen = set()
    pending = []
    cursor = ""
    while True:
        page = client.call(DISCOVERY + "?contents=all&limit=17" + cursor)
        assert page["latestAttempt"] == page["latestComplete"] == attempt
        for row in page["orders"]:
            key = int(row["orderId"])
            assert key not in seen and row["filed"] is (key % 2 == 0)
            seen.add(key)
            assert row["lastSeenAt"] == attempt["scopes"][int(row["filed"])]["observedAt"]
            assert row["contents"] == {"acceptedRevision": 1 if key in accepted else None, "openReview": False}
            if row["contents"]["acceptedRevision"] is None:
                pending.append(key)
        if page["nextBefore"] is None:
            break
        assert page["orders"] and page["orders"][-1]["orderId"] == page["nextBefore"]
        cursor = "&before=" + page["nextBefore"]
    assert seen == set(range(80041, 80101))
    return pending


def reserve(instance, orders, port, keys, accepted):
    for key in keys:
        offset = len(orders.requests)
        result = collect(instance, port, order_id=key)
        assert (result["orderId"], result["status"], result["revision"]) == (str(key), "accepted", 1)
        assert orders.requests[offset:] == [("GET", f"{ORDERS}/{key}{suffix}", "127.0.0.1") for suffix in ("", "/items")]
        accepted[key] = result


def check_sales(client, bindings, sweep_id):
    page = client.call(READBACK + "?limit=100")
    assert page["attempt"]["id"] == sweep_id and page["nextAfter"] is None
    rows = page["rows"]
    assert sorted(row["inventoryId"] for row in rows) == sorted(bindings)
    claims = []
    for row in sorted(rows, key=lambda r: r["inventoryId"]):
        listing = row["inventoryId"]
        binding = bindings[listing]
        receipt = binding["receipt"]
        assert row["state"] == "matched" and not row["issues"]
        assert row["bindingId"] == binding["binding"] and row["offerId"] == receipt["offerId"]
        assert row["lot"]["quantity"] == row["expected"]["backedQuantity"] == row["expected"]["quantity"] == 14
        order = str(int(listing) - 10000)
        page = client.call(f"marketplace/orders/{order}/customer-demand")
        assert (page["orderId"], page["providerStatus"], page["revision"]) == (order, "PAID", 1)
        line, = page["lines"]
        assert (line["bindingId"], line["offerId"], line["inventoryId"], line["status"], line["shortfallQuantity"]) == (
            binding["binding"], receipt["offerId"], listing, "active", 0)
        pos, = line["positions"]
        assert (pos["purchaseId"], pos["deliveryId"], pos["positionId"], pos["locationId"]) == (
            receipt["purchaseId"], receipt["deliveryId"], receipt["placementId"], binding["location"])
        assert pos["buyerReservedQuantity"] == pos["totalBuyerReservedQuantity"] == line["quantity"] == 2
        assert line["protectedQuantity"] == line["backedQuantity"] == 2 and pos["offerBackedQuantity"] == 14
        claims.append([page["orderId"], line["inventoryId"], row["lot"]["itemNumber"], pos["locationCode"],
                       pos["physicalQuantity"], pos["buyerReservedQuantity"]])
    return claims


def exercise(instance, inventory, inventory_port, orders, port):
    parts = opening_parts(instance)
    client = signed_in(Browser, instance)
    initial = sweep(instance, client, inventory, inventory_port, parts, 0)
    bindings = receive(client, parts, initial)
    assert instance.sql("""
        SELECT count(*),sum(quantity),count(item_cost_minor)
        FROM brickvault.deliveries
    """) == "60|960|0"
    baseline = row_signatures(instance, instance.database, STABLE)
    assert all(baseline[key]["rows"] == 0 for key in OBLIGATION + ("fulfillment_movements", "sim_publication_intents"))
    print("Sealed opening to Add Part verified for 60 lots. Stopping before simulated sales.", flush=True)
    stop(instance)
    assert not running(instance)
    sales(orders, inventory)
    started = monotonic()
    start(instance)
    client = signed_in(Browser, instance)
    accepted = {}
    pending = discover(instance, client, orders, port, accepted)
    reserve(instance, orders, port, pending[:30], accepted)
    half = row_signatures(instance, instance.database, STABLE)
    assert half["current_buyer_reservations"]["rows"] == 30
    print("First 30 reservations recorded. Restarting the installed application.", flush=True)
    stop(instance)
    assert not running(instance)
    start(instance)
    client = signed_in(Browser, instance)
    pending = discover(instance, client, orders, port, accepted)
    assert len(pending) == 30 and not accepted.keys() & set(pending)
    key, last = list(accepted.items())[-1]
    count = len(orders.requests)
    assert collect(instance, port, last["id"], order_id=key) == last and len(orders.requests) == count
    assert row_signatures(instance, instance.database, STABLE) == half
    reserve(instance, orders, port, pending, accepted)
    assert not discover(instance, client, orders, port, accepted)
    current = sweep(instance, client, inventory, inventory_port, parts, 2)
    claims = check_sales(client, bindings, current)
    after = row_signatures(instance, instance.database, STABLE)
    assert all(after[key] == baseline[key] for key in IMMUTABLE)
    assert all(after[key]["rows"] == 60 for key in OBLIGATION)
    elapsed = monotonic() - started
    check_claims(instance, claims)
    assert all(method == "GET" and peer == "127.0.0.1" for method, _, peer in orders.requests)
    assert all(method == "GET" and peer == "127.0.0.1" for method, _, _, peer in inventory.requests)
    print(f"Batch catch-up verified after two starts in {elapsed:.2f}s. "
          "60 orders matched the later ledger. 960 on hand, 120 reserved, 840 still offered. Simulator GETs only.")


def verify():
    if not __debug__ or len(sys.argv) != 1:
        raise SystemExit("Run the fictional batch rehearsal without arguments and with assertions enabled.")
    orders = SimulatedOrders()
    orders.filed.clear()
    inventory = store()
    with TemporaryDirectory(prefix="bv-m8-batch-") as root:
        with simulator(inventory) as inventory_port, running_simulator(orders) as order_port:
            with isolated_instance(Path(root), "batch", local_port(probe_listener)) as instance:
                exercise(instance, inventory, inventory_port, orders, order_port)


if __name__ == "__main__":
    verify()
