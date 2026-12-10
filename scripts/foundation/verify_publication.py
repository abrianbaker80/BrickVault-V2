"""Exercise the signed-in simulator publication workflow and its actual loopback wire."""

from contextlib import contextmanager
import json
import subprocess
import sys
from threading import Thread
from time import monotonic, sleep
from urllib.request import urlopen
from uuid import uuid4

from instance import NO_WINDOW
from publication_simulator import PublicationStore, server_for
from recovery import row_signatures
from runtime import start, stop
from verify_customer_demand import write
from verify_focused import isolated_instance
from verify_lot_ownership import STOCK, signed_in
from verify_market_observations import MANAGE


PAGE = "marketplace/publication"
ITEM = "LAB-PUBLICATION-SETS"
CONTENTS = ((True, True), (False, False), (True, False), (False, True))


@contextmanager
def simulator(store):
    with server_for(store, 0) as server:
        server_thread = Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        try:
            yield server.server_port
        finally:
            store.release.set()
            server.shutdown()
            server_thread.join(timeout=4)


def operator(instance, action, *args):
    result = subprocess.run([sys.executable, str(MANAGE), action, "--state", str(instance.path), *args],
                            capture_output=True, text=True, timeout=60, creationflags=NO_WINDOW)
    assert result.returncode == 0, (action, result.stderr[-1500:])
    return result.stdout


def poll(client, id, states, timeout=40):
    deadline = monotonic() + timeout
    while True:
        row = client.call(f"{PAGE}/{id}")
        if row["state"] in states:
            return row
        if monotonic() >= deadline:
            raise AssertionError(f"Expected {states}, saw {row['state']}: {row['reason']}")
        sleep(0.25)


def seed(client, configurations=CONTENTS):
    catalog = write(client, "catalog", 0, itemType="set", itemNumber=ITEM, variant=None,
                    name="Fictional publication train", colorState="not-applicable", colorId=None, condition="used",
                    completeness="complete", source="Publication qualification", license="operator-owned",
                    mapping="confirmed")["entityId"]
    offers = []
    for number, (box, instructions) in enumerate(configurations):
        key = f"PUB-{number + 1}"
        contents = {"includesBox": box, "includesInstructions": instructions}
        bin_id = write(client, "locations", 0, code=key, name="Fictional publication shelf")["entityId"]
        purchase = write(client, "receiving/purchases", 0, reference=key, source="Fictional seller", currency="USD",
                         orderedQuantity=6, pendingChargeMinor=None)["entityId"]
        delivery = write(client, "receiving/deliveries", 1, purchaseId=purchase, catalogId=catalog, quantity=6,
                         reference=key, itemCostMinor=1750, setContents=contents)["entityId"]
        position = write(client, "receiving/putaway", 2, purchaseId=purchase, deliveryId=delivery, catalogId=catalog,
                         locationId=bin_id, confirmedLocationCode=key, quantity=6, setContents=contents)["entityId"]
        offers.append(write(client, "receiving/offers", 3, purchaseId=purchase, catalogId=catalog, currency="USD",
                            unitPriceMinor=2500 + number * 500, setContents=contents,
                            backing=[{"placementId": position, "quantity": 6}])["entityId"])
    return offers


def submit(client, offer, operation, **fields):
    preview = client.call(f"{PAGE}/preview?offerId={offer}")
    assert operation in preview["operations"], (operation, preview["reasons"])
    body = {"commandId": str(uuid4()), "offerId": offer, "token": preview["token"], "operation": operation,
            "reason": "Authorize only the selected fictional lot", **fields}
    queued = client.call(PAGE + "/intents", "POST", body)
    assert queued["id"] == body["commandId"] and queued["state"] in ("queued", "dispatching", "confirmed")
    return queued["id"], body


def resolve(client, row, action):
    body = {"commandId": str(uuid4()), "reviewToken": row["reviewToken"], "resolution": action,
            "reason": "Compared this simulator reading with the recorded intent"}
    return client.call(f"{PAGE}/{row['id']}/resolve", "POST", body)


def writes(store):
    with store.lock:
        assert all(peer == "127.0.0.1" for _, _, _, peer in store.requests)
        return [(method, path, body) for method, path, body, _ in store.requests if method != "GET"]


def checkpoint(port):
    with urlopen(f"http://127.0.0.1:{port}/api/store/v1/simulator/checkpoint", timeout=5) as response:
        assert response.status == 200
        document = json.load(response)
        assert document["meta"]["code"] == 200
        return document["data"]


def exercise(instance, client, store, port):
    offers = seed(client)
    prices = f"SELECT count(*) FROM brickvault.read_offer_evidence(ARRAY['{offers[0]}'::uuid]);"
    assert instance.sql(prices, role="bv_api") == "1" and instance.sql(prices, role="bv_worker") == "0"
    assert instance.sql("SELECT NOT has_column_privilege('bv_worker','brickvault.offers','currency','SELECT');") == "t"
    stable = row_signatures(instance, instance.database, STOCK)
    store.index_scopes = ["Y", "S"]
    incomplete, authorized = submit(client, offers[0], "create", targetQuantity=1, terms={"description": "Original box and instructions"})
    stale_editor = {**authorized, "commandId": str(uuid4()), "targetQuantity": 2}
    assert client.call(PAGE + "/intents", "POST", stale_editor, expected=409)["code"] == "publication_stale"
    assert not writes(store), "The default service dispatched before an explicit opt-in."
    operator(instance, "configure-publication", "--simulator-port", str(port))
    blocked = poll(client, incomplete, {"blocked", "confirmed", "uncertain"})
    assert blocked["state"] == "blocked" and blocked["reason"] == "inventory_index_incomplete" and not writes(store), blocked
    resolve(client, blocked, "cancel")
    with store.lock:
        store.index_scopes = ["Y", "S", "B", "C", "N", "R"]
        store.lots[42001] = {"inventory_id": 42001, "item": {"type": "SET", "no": ITEM}, "color_id": 0,
                             "new_or_used": "U", "completeness": "C", "includes_box": True,
                             "includes_instructions": True, "quantity": 1, "provider_scope": "B",
                             "description": "Other matched listing", "remarks": "Unbound fixture", "unit_price": "25.00",
                             "bulk": 1, "is_retain": True, "is_stock_room": True, "stock_room_id": "B", "tiers": []}
    hidden, _ = submit(client, offers[0], "create", targetQuantity=1, terms={"description": "Original box and instructions"})
    blocked = poll(client, hidden, {"blocked", "confirmed", "uncertain"})
    assert blocked["state"] == "blocked" and blocked["reason"] == "create_matching_lot_outside_qualified_scope", blocked
    unbound, = client.call(PAGE)["remoteOnly"]
    assert unbound["inventoryId"] == "42001" and unbound["providerScope"] == "B" and not writes(store)
    resolve(client, blocked, "cancel")
    with store.lock:
        del store.lots[42001]
    all_rows = []
    for index, offer in enumerate(offers):
        id, body = submit(client, offer, "create", targetQuantity=index + 1,
                          terms={"description": f"Fictional set configuration {index + 1}", "privateRemarks": f"Shelf {index + 1}"})
        row = poll(client, id, {"confirmed", "uncertain", "blocked", "rejected"})
        assert row["state"] == "confirmed" and row["observed"]["quantity"] == index + 1, row
        assert row["observed"]["setContents"] == {"includesBox": CONTENTS[index][0], "includesInstructions": CONTENTS[index][1]}
        assert row["observed"]["terms"]["unitPriceMinor"] == 2500 + index * 500
        assert client.call(PAGE + "/intents", "POST", body)["id"] == id
        all_rows.append(row)
    identities = [row["observed"]["inventoryId"] for row in all_rows]
    assert len(set(identities)) == 4 and [method for method, _, _ in writes(store)] == ["POST"] * 4

    def change(index, operation, **fields):
        id, _ = submit(client, offers[index], operation, **fields)
        return poll(client, id, {"confirmed", "blocked", "uncertain", "rejected", "observed-converged"})

    selected = change(2, "quantity", quantityDelta=1)
    assert selected["state"] == "confirmed" and selected["observed"]["quantity"] == 4, selected
    assert writes(store)[-1][2] == {"quantity": "+1"}
    terms = change(2, "terms", terms={"description": "Box only revised", "unitPriceMinor": 3400,
                                      "tiers": [{"minimumQuantity": 3, "unitPriceMinor": 3100}]})
    assert terms["state"] == "confirmed" and terms["observed"]["terms"]["privateRemarks"] == "Shelf 3", terms
    assert "quantity" not in writes(store)[-1][2] and "remarks" not in writes(store)[-1][2]
    sweep = str(uuid4())
    operator(instance, "observe-inventory", "--sweep-id", sweep, "--simulator-port", str(port))
    compared = client.call(f"marketplace/lot-readback?sweepId={sweep}")["rows"]
    related = next(row for row in compared if row["inventoryId"] == identities[2])
    assert related["state"] == "matched" and related["expected"]["description"] == "Box only revised", related
    assert related["expected"]["unitPriceMinor"] == 3400 and related["expected"]["quantity"] == 4
    assert change(1, "withdraw")["state"] == "confirmed" and writes(store)[-1][2] == {"quantity": "-2"}
    assert change(1, "retain")["state"] == "confirmed"
    removed = change(1, "delete")
    assert removed["state"] == "confirmed" and removed["observed"] is None
    prior, = client.call(f"marketplace/lot-ownership?inventoryId={identities[1]}")["bindings"]
    assert prior["retiredAt"] and prior["offerId"] == offers[1]

    store.inject("partial")
    deferred = change(3, "terms", terms={"unitPriceMinor": 4100})
    assert deferred["state"] == "uncertain" and deferred["outcome"]["code"] == "acknowledged" and deferred["fenced"], deferred
    calls = len(writes(store))
    with store.lock:
        store.read_failure = False
    resolve(client, deferred, "refresh")
    recovered = poll(client, deferred["id"], {"confirmed"})
    assert recovered["observed"]["terms"]["unitPriceMinor"] == 4100 and len(writes(store)) == calls

    store.inject("reject")
    rejected = change(0, "quantity", quantityDelta=1)
    assert rejected["state"] == "rejected" and rejected["outcome"]["httpStatus"] == 422 and not rejected["fenced"], rejected
    with store.lock:
        store.lots[int(identities[0])]["description"] = "Independent manual edit"
    blocked = change(0, "quantity", quantityDelta=1)
    assert blocked["state"] == "blocked" and blocked["reason"] == "remote_lot_changed" and blocked["attemptId"] is None, blocked
    calls = len(writes(store))
    resolve(client, blocked, "refresh")
    until = monotonic() + 35
    while (refreshed := client.call(f"{PAGE}/{blocked['id']}"))["reason"] != "review_observation_recorded":
        assert monotonic() < until, refreshed
        sleep(0.2)
    assert refreshed["observed"]["terms"]["description"] == "Independent manual edit"
    accepted = resolve(client, refreshed, "acknowledge")
    assert accepted["reason"] == "accepted_remote_observation" and accepted["events"][-1]["operatorReason"]
    assert len(writes(store)) == calls
    assert change(0, "quantity", quantityDelta=1)["state"] == "confirmed"
    assert row_signatures(instance, instance.database, STOCK) == stable
    return offers, identities


def check_journal_history(instance, client, fence, other_offer):
    fence_id = fence["id"]
    offer = fence["offerId"]
    # Populate the long receipt history in one fixture transaction, without adding simulator writes.
    # A single timestamp forces continuation through the UUID tie break.
    instance.sql(f"""
        WITH recent AS (
            INSERT INTO brickvault.sim_publication_intents(id,offer_id,command,basis,state,reason,created_at)
            SELECT generated.id,i.offer_id,jsonb_set(i.command,'{{commandId}}',to_jsonb(generated.id::text)),i.basis,
                'cancelled','qualification_history',statement_timestamp()
            FROM brickvault.sim_publication_intents i
            CROSS JOIN (SELECT gen_random_uuid() AS id FROM generate_series(1,105)) generated
            WHERE i.id='{fence_id}'
            RETURNING id
        )
        INSERT INTO brickvault.sim_publication_events(intent_id,revision,state,reason,command_id,command_hash)
        SELECT id,1,'cancelled','qualification_history',id,'fixture-history' FROM recent;
    """)
    first = client.call(PAGE)
    assert len(first["rows"]) == 100 and all(row["id"] != fence_id for row in first["rows"])
    assert first["activeFence"] == {"id": fence_id, "offerId": offer, "state": fence["state"]}
    assert first["nextBefore"] == first["rows"][-1]["id"]
    prior = client.call(f"{PAGE}?before={first['nextBefore']}")
    assert prior["activeFence"] == first["activeFence"]
    assert sum(row["id"] == fence_id for row in prior["rows"]) == 1
    assert not ({row["id"] for row in first["rows"]} & {row["id"] for row in prior["rows"]})
    assert prior["nextBefore"] is None
    scoped = client.call(f"{PAGE}?offerId={offer}")
    assert scoped["activeFence"] == first["activeFence"] and len(scoped["rows"]) == 100
    assert client.call(f"{PAGE}?offerId={other_offer}")["activeFence"] == first["activeFence"]
    wrong_scope = client.call(f"{PAGE}?offerId={other_offer}&before={first['nextBefore']}", expected=404)
    assert wrong_scope["code"] == "unknown_publication_cursor"
    assert len(client.call(f"{PAGE}?limit=1")["rows"]) == 1
    client.call(f"{PAGE}?limit=101", expected=400)
    assert client.call(f"{PAGE}/{fence_id}")["events"] == fence["events"]
    command = fence["events"][0]["commandId"]
    assert client.call(f"{PAGE}/commands/{command}")["id"] == fence_id
    client.call(f"{PAGE}/commands/{command}", headers={"X-Workspace-Id": str(uuid4())}, expected=409)


def verify_fence(instance, client, store, port, offers, ids):
    store.inject("delay-sale")
    id, _ = submit(client, offers[2], "quantity", quantityDelta=1)
    try:
        assert store.entered.wait(20), "The supervised writer did not reach the delayed response fixture."
        inflight = client.call(f"{PAGE}/{id}")
        assert inflight["state"] == "dispatching" and inflight["attemptId"] and inflight["fenced"]
        queued, _ = submit(client, offers[3], "quantity", quantityDelta=1)
        calls = len(writes(store))
        pending = checkpoint(port)
        assert pending["receivedWrites"] == calls and pending["pendingWrites"] == 1
        competing = json.loads(operator(instance, "publish-simulator", "--simulator-port", str(port)))
        assert competing["status"] == "busy" and len(writes(store)) == calls
        stop(instance)
    finally:
        store.release.set()
    start(instance)
    client = type(client)(instance)
    client.login((instance.path / "owner-login.txt").read_text().splitlines()[1])
    uncertain = poll(client, id, {"uncertain", "observed-converged"})
    assert uncertain["attemptId"] == inflight["attemptId"] and uncertain["fenced"]
    check_journal_history(instance, client, uncertain, offers[3])
    resolve(client, uncertain, "refresh")
    deadline = monotonic() + 30
    while (refreshed := client.call(f"{PAGE}/{id}"))["reason"] != "fenced_after_fresh_read":
        assert monotonic() < deadline, refreshed
        sleep(0.2)
    assert refreshed["state"] == "uncertain" and refreshed["observed"]["quantity"] == 4
    with store.lock:
        store.lots[int(ids[2])]["quantity"] += 1  # Manual edit can mimic the expected scoped delta.
    resolve(client, refreshed, "refresh")
    converged = poll(client, id, {"observed-converged"})
    assert converged["observed"]["inventoryId"] == ids[2] and converged["observed"]["quantity"] == 5
    assert checkpoint(port) == {**pending, "pendingWrites": 0}
    assert resolve(client, converged, "acknowledge")["fenced"]
    assert client.call(f"{PAGE}/{queued}")["state"] == "queued" and len(writes(store)) == calls
    def wait_reason(reason):
        deadline = monotonic() + 40
        while (result := client.call(f"{PAGE}/{id}"))["reason"] != reason:
            assert monotonic() < deadline, result
            sleep(.2)
        return result
    resolve(client, client.call(f"{PAGE}/{id}"), "inspect-settlement")
    reviewed = wait_reason("settlement_evidence_ready")
    assert reviewed["fenced"] and "close-settlement" in reviewed["resolutions"]
    with store.lock:
        store.lots[int(ids[2])]["remarks"] = "Changed after the operator inspected this lot"
    resolve(client, reviewed, "close-settlement")
    assert wait_reason("settlement_evidence_incomplete_or_changed")["fenced"]
    resolve(client, client.call(f"{PAGE}/{id}"), "inspect-settlement")
    resolve(client, wait_reason("settlement_evidence_ready"), "close-settlement")
    closed = wait_reason("operator_closed_unattributed")
    assert not closed["fenced"] and closed["state"] != "confirmed"
    assert client.call(f"{PAGE}?limit=1")["activeFence"] is None
    assert client.call(f"{PAGE}/{queued}")["reason"] == "fresh_approval_after_uncertain_write"
    assert len(writes(store)) == calls


def verify_consolidation(lab, port, browser):
    store = PublicationStore()
    with simulator(store) as simulator_port, isolated_instance(lab, "publication-consolidation", port) as instance:
        client = signed_in(browser, instance)
        offers = seed(client, CONTENTS[:3])
        operator(instance, "configure-publication", "--simulator-port", str(simulator_port))
        original, _ = submit(client, offers[0], "create", targetQuantity=1, terms={"description": "Both inclusions"})
        original = poll(client, original, {"confirmed"})
        existing = original["observed"]["inventoryId"]
        store.inject("delay-consolidate")
        second, _ = submit(client, offers[1], "create", targetQuantity=2, terms={"description": "No inclusions"})
        try:
            assert store.entered.wait(20)
            third, _ = submit(client, offers[2], "create", targetQuantity=1, terms={"description": "Box only"})
            competing = json.loads(operator(instance, "publish-simulator", "--simulator-port", str(simulator_port)))
            assert competing["status"] == "busy" and len(writes(store)) == 2
        finally:
            store.release.set()
        result = poll(client, second, {"uncertain", "confirmed", "observed-converged"})
        assert result["state"] == "uncertain" and result["fenced"] and result["reason"] == "possible_consolidation", result
        assert result["affectedInventoryIds"] == [existing] and result["outcome"]["returnedInventoryId"] == existing
        assert client.call(f"{PAGE}/{third}")["state"] == "queued" and len(writes(store)) == 2
        retained, = client.call(f"marketplace/lot-ownership?inventoryId={existing}")["bindings"]
        assert retained["offerId"] == offers[0]
        assert client.call(f"{PAGE}/preview?offerId={offers[1]}")["bindingId"] is None


def verify_publication_reserve(lab, port, browser):
    from inventory_simulator import running_simulator
    from order_simulator import SimulatedOrders
    from verify_marketplace_admission import budget, collect, scan

    store = PublicationStore()
    with simulator(store) as sim, isolated_instance(lab, "publication-reserve", port) as instance:
        client = signed_in(browser, instance)
        first, second, *_ = seed(client)
        operator(instance, "configure-publication", "--simulator-port", str(sim))
        budget(instance, 5, 4)  # The commissioning GET used the only non-order call.
        queued = [submit(client, offer, "create", targetQuantity=1, terms={"description": "Verified fictional variant"})[0]
                  for offer in (first, second)]
        for command in queued:
            deadline = monotonic() + 30
            while (row := client.call(f"{PAGE}/{command}"))["reason"] != "admission-budget":
                assert monotonic() < deadline, row["reason"]
                sleep(.25)
        assert len(store.requests) == 1 and not writes(store)
        orders = SimulatedOrders()
        orders.filed.pop(71002)
        with running_simulator(orders) as inbox:
            assert scan(instance, inbox, str(uuid4()))["status"] == "complete"
            assert collect(instance, inbox, order_id=71001)["status"] == "accepted"
            assert len(orders.requests) == 4 and client.call("marketplace/admission")["orderRemaining"] == 0


def verify_store_identity(lab, port, browser):
    store = PublicationStore()
    original = store.store_id
    with simulator(store) as sim, isolated_instance(lab, "publication-identity", port) as instance:
        client = signed_in(browser, instance)
        offer, other, *_ = seed(client)
        operator(instance, "configure-publication", "--simulator-port", str(sim))
        store.next_index_status = 429
        store.inject("replace-before-send")
        first, _ = submit(client, offer, "create", targetQuantity=1, terms={"description": "Original inspected box"})
        rejected = poll(client, first, {"rejected", "uncertain", "confirmed"})
        assert rejected["state"] == "rejected" and rejected["outcome"]["httpStatus"] == 412 and not store.lots
        assert any(e["state"] == "queued" and e["reason"] == "throttled" for e in rejected["events"])
        with store.lock:
            store.store_id = original
        store.inject("replace-after-apply")
        second, _ = submit(client, other, "create", targetQuantity=1, terms={"description": "One inspected set"})
        uncertain = poll(client, second, {"uncertain", "confirmed"})
        assert uncertain["fenced"] and uncertain["reason"] == "simulator_identity_unverified" and not uncertain["affectedInventoryIds"]
        assert client.call(f"{PAGE}/preview?offerId={other}")["bindingId"] is None
        resolve(client, uncertain, "refresh")
        deadline = monotonic() + 30
        while (refreshed := client.call(f"{PAGE}/{second}"))["reason"] != "simulator_identity_unverified":
            assert monotonic() < deadline
            sleep(.2)
        assert refreshed["fenced"] and len(writes(store)) == 2
        assert instance.sql("SELECT count(*) FROM brickvault.sim_order_scan_scopes WHERE order_ids @> '[\"71991\"]'::jsonb;") == "0"
        with store.lock:
            store.store_id = original
            store.orders[False] = []
        store.next_index_status = 503
        resolve(client, refreshed, "refresh")
        final = poll(client, second, {"confirmed"})
        assert final["observed"]["inventoryId"] == uncertain["outcome"]["returnedInventoryId"]
        assert any(e["reason"] == "maintenance" for e in final["events"])


def qualify_publication(lab, port, browser):
    store = PublicationStore()
    with simulator(store) as simulator_port, isolated_instance(lab, "publication", port) as instance:
        client = signed_in(browser, instance)
        type(client)(instance).call(PAGE, expected=401)
        offers, ids = exercise(instance, client, store, simulator_port)
        verify_fence(instance, client, store, simulator_port, offers, ids)
    verify_consolidation(lab, port, browser)
    verify_store_identity(lab, port, browser)
    verify_publication_reserve(lab, port, browser)
    print("Confirmed simulator listing changes, bound receipts, read-first discrepancy review and delayed-write fencing passed.", flush=True)
