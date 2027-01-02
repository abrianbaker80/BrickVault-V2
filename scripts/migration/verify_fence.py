"""Rehearse an issuer handover at the only HTTP entry points to one fictional store."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from copy import deepcopy
from http.client import HTTPConnection, RemoteDisconnected
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
from time import monotonic, sleep
from uuid import uuid4

from issuer import Channel, Journal
from rehearsal import local_port
from snapshot import decode, digest, encode
from verify_postgres import disposable

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "foundation"))
from instance import PG_BIN, probe_listener
from inventory_simulator import PATH, READBACK_SOLD_LOT
from order_simulator import LIST_PATHS, ORDERS, order_documents
from publication_worker import publication_status
from recovery import row_signatures
from runtime import start, stop
from verify import Browser
from verify_focused import isolated_instance
from verify_lot_ownership import STOCK, signed_in
from verify_market import Market
from verify_publication import ITEM, PAGE, operator, poll, resolve, seed, simulator, submit, writes


CHECKPOINT = "/api/store/v1/simulator/checkpoint"
LEGACY = ("PUT", f"{PATH}/{READBACK_SOLD_LOT}", {"quantity": "+1"})
CREATE = ("POST", PATH, {
    "item": {"type": "SET", "no": ITEM}, "new_or_used": "U", "completeness": "C", "color_id": 0,
    "includes_box": True, "includes_instructions": True, "quantity": 1, "description": "Box and manual",
    "remarks": "Training shelf", "unit_price": "25.00", "bulk": 1, "is_retain": False,
    "is_stock_room": False, "stock_room_id": None, "tiers": [],
})


def request(port, store, action, status=200):
    method, path, body = action[:3]
    headers = {"X-BV-Simulator-Id": store, "Content-Type": "application/json"}
    if len(action) == 4:
        headers["If-Match"] = action[3]
    connection = HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        connection.request(method, path, None if body is None else encode(body), headers)
        response = connection.getresponse()
        document = decode(response.read())
        assert response.status == document["meta"]["code"] == status
        if method == "GET" and status == 200:
            assert document["meta"]["simulator_id"] == store
        return document
    finally:
        connection.close()


def compare(port, store, expected, count):
    def read(path):
        return request(port, store, ("GET", path, None))

    checkpoint = dict(storeId=store, receivedWrites=count, pendingWrites=0)
    assert read(CHECKPOINT)["data"] == checkpoint
    for path in LIST_PATHS.values():
        assert read(path)["data"] == []
    index = read(PATH)
    assert index["meta"]["inventory_scopes"] == list("YSBCNR")
    assert index["meta"]["inventory_count"] == len(index["data"]) == len(expected)
    actual = {lot["inventory_id"]: lot for lot in index["data"]}
    assert encode(actual) == encode(expected)
    assert read(PATH + "?status=Y")["data"] == index["data"]
    assert read(PATH + "?status=S")["data"] == []
    assert read(CHECKPOINT)["data"] == checkpoint
    return digest([checkpoint, index])


def review(journal, turn, port, expected, count, *, receipt=None, lost=False):
    """Both read passes must agree with independently expected lots and the issuer receipt."""
    outcome = "unknown" if lost else "acknowledged"
    evidence = dict(store=turn.store, request=turn.request, generation=turn.generation,
                    outcome=outcome, decision="read_back")
    if turn.issuer == "v2":
        assert not receipt["fenced"] and receipt["attemptId"]
        observed = receipt["observed"]
        key = int(observed["inventoryId"])
        assert observed["quantity"] == expected[key]["quantity"] and observed["itemNumber"] == ITEM
        if lost:
            assert receipt["reason"] == "operator_closed_unattributed" and receipt["state"] == "observed-converged"
            assert receipt["operation"] == "quantity" and receipt["desired"] == observed
            assert receipt["outcome"]["sent"] and receipt["outcome"]["httpStatus"] is None
            assert digest(("PUT", f"{PATH}/{key}", {"quantity": "+1"})) == turn.request
        else:
            assert receipt["operation"] == "create" and receipt["state"] == "confirmed"
            assert receipt["outcome"]["returnedInventoryId"] == str(key) and digest(CREATE) == turn.request
        evidence.update(attempt=receipt["attemptId"], intent=receipt["id"],
                        decision=receipt["reason"] if lost else receipt["state"])
    first = compare(port, turn.store, expected, count)
    assert compare(port, turn.store, expected, count) == first
    evidence["comparison"] = first
    assert journal.record_review(turn, outcome, evidence)
    assert not journal.record_review(turn, outcome, evidence)
    assert journal.history()[-1]["proof"] == digest(evidence)


def settle(client, intent):
    """Exercise the normal V2 review workflow. Matching quantity alone cannot close the fence."""
    def wait(reason):
        deadline = monotonic() + 40
        while (row := client.call(f"{PAGE}/{intent}"))["reason"] != reason:
            assert monotonic() < deadline, (row["state"], row["reason"])
            sleep(.2)
        return row

    current = client.call(f"{PAGE}/{intent}")
    assert current["fenced"]
    if current["state"] == "uncertain":
        resolve(client, current, "refresh")
        current = poll(client, intent, {"observed-converged"})
    assert current["state"] == "observed-converged" and current["fenced"]
    assert resolve(client, current, "acknowledge")["fenced"]
    resolve(client, client.call(f"{PAGE}/{intent}"), "inspect-settlement")
    reviewed = wait("settlement_evidence_ready")
    assert reviewed["fenced"] and "close-settlement" in reviewed["resolutions"]
    resolve(client, reviewed, "close-settlement")
    closed = wait("operator_closed_unattributed")
    assert client.call(f"{PAGE}?limit=1")["activeFence"] is None
    return closed


def competing_requests(sql):
    """Race independent connections, then lose the issuing process before it records a reply."""
    store = str(uuid4())
    Journal(sql).initialize(store)
    barrier = Barrier(2, timeout=10)

    def race(action):
        def run():
            journal = Journal(sql)
            barrier.wait()
            return action(journal)
        with ThreadPoolExecutor(max_workers=2) as pool:
            calls = [pool.submit(run) for _ in range(2)]
            return [call.result(timeout=15) for call in calls]

    grants = race(lambda j: j.grant(store, 0, "legacy", LEGACY))
    winner, = [grant for grant in grants if grant is not None]
    admissions = race(lambda j: j.admit(winner, LEGACY))
    assert sorted(admissions) == [False, True]
    assert Journal(sql).freeze(winner)
    pending, = Journal(sql).history()
    assert pending["state"] == "sending" and pending["frozen"]
    assert Journal(sql).grant(store, 1, "v2", CREATE) is None
    assert not Journal(sql).admit(winner, LEGACY)
    print("Two competing grants and admissions each had one winner. An unfinished send blocked failover.", flush=True)
    return dict(grants=sum(g is not None for g in grants), admissions=sum(admissions),
                state=pending["state"], frozen=pending["frozen"])


def order_handover(stack, sql):
    """Use one journal across both write families, separate from the installed-worker receipt."""
    store = Market()
    identity = store.store_id
    journal = Journal(sql)
    journal.initialize(identity)
    first, second = 71851, 71852
    endpoint, other = f"{ORDERS}/{first}", f"{ORDERS}/{second}"
    header, items = order_documents(first)
    store.set_shipping_documents(header, items)
    expected = header["data"]
    expected["sent_drive_thru"] = False
    header, items = order_documents(second)
    header["data"]["shipping"]["tracking_no"] = "TRAIN-02"
    store.set_shipping_documents(header, items)
    lots = deepcopy(store.lots)

    def issue(previous, issuer, action):
        turn = journal.grant(identity, previous, issuer, action)
        assert turn is not None
        port = stack.enter_context(simulator(Channel(store, Journal(sql), turn)))
        return turn, port

    def read(path):
        return request(observer, identity, ("GET", path, None))

    def token(path):
        return '"' + read(path)["meta"]["simulator_order_token"] + '"'

    def blocked(turn):
        for issuer, action in (("legacy", LEGACY), ("v2", CREATE)):
            assert Journal(sql).grant(identity, turn.generation, issuer, action) is None

    def review_order(turn, count):
        blocked(turn)
        checkpoint = dict(storeId=identity, receivedWrites=count, pendingWrites=0)
        assert read(CHECKPOINT)["data"] == checkpoint
        observed = read(endpoint)
        assert observed["meta"]["simulator_order_id"] == first
        assert encode(observed["data"]) == encode(expected)
        assert read(endpoint) == observed and read(CHECKPOINT)["data"] == checkpoint
        evidence = dict(store=identity, request=turn.request, generation=turn.generation,
                        outcome="acknowledged", decision="read_back", comparison=digest([checkpoint, observed]))
        assert journal.record_review(turn, "acknowledged", evidence)
        assert not journal.record_review(turn, "acknowledged", evidence)
        assert journal.history()[-1]["proof"] == digest(evidence)

    expired, observer = issue(0, "legacy", LEGACY)
    assert journal.freeze(expired)
    tracking = ("PUT", endpoint, {"shipping": {"tracking_no": "TRAIN-01"}}, token(endpoint))
    track, port = issue(1, "legacy", tracking)
    request(observer, identity, LEGACY, 403)
    request(port, identity, LEGACY, 403)
    request(port, identity, ("PUT", other, tracking[2], tracking[3]), 403)
    request(port, identity, (*tracking[:3], token(other)), 403)
    assert not writes(store)
    store.inject_shipping(first, "tracking", "delay")
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(request, port, identity, tracking)
        try:
            assert store.entered.wait(15) and store.pending_writes == 1
            assert journal.freeze(track)
            assert Journal(sql).history()[-1]["state"] == "sending"
            blocked(track)
            request(port, identity, tracking, 403)
        finally:
            store.release.set()
        assert pending.result(timeout=10)["data"]["order_id"] == first
    expected["shipping"]["tracking_no"] = "TRAIN-01"
    review_order(track, 1)
    status = ("PUT", endpoint + "/status", {"field": "status", "value": "SHIPPED"}, token(endpoint))
    ship, ship_port = issue(2, "legacy", status)
    request(port, identity, tracking, 403)
    request(ship_port, identity, (*status[:3], tracking[3]), 403)
    assert request(ship_port, identity, status)["data"] == {}
    assert journal.freeze(ship)
    expected["status"] = "SHIPPED"
    review_order(ship, 2)
    notice = ("POST", endpoint + "/drive_thru", None, token(endpoint))
    notify, notify_port = issue(3, "legacy", notice)
    assert "data" not in request(notify_port, identity, notice)
    request(notify_port, identity, notice, 403)
    assert journal.freeze(notify)
    expected["sent_drive_thru"] = True
    review_order(notify, 3)

    inventory, lot_port = issue(4, "legacy", LEGACY)
    request(lot_port, identity, notice, 403)
    request(notify_port, identity, notice, 403)
    request(lot_port, identity, LEGACY)
    assert journal.freeze(inventory)
    lots[READBACK_SOLD_LOT]["quantity"] += 1
    review(journal, inventory, lot_port, lots, 4)

    # This client exercises the V2 permit only. It cannot manufacture a V2 settlement.
    lost = ("PUT", other + "/status", status[2], token(other))
    change, update = issue(5, "v2", lost)
    store.inject_shipping(second, "status", "drop-status-and-hold-confirmation")
    try:
        request(update, identity, lost)
    except RemoteDisconnected:
        pass
    else:
        raise AssertionError("Expected the status reply to be lost.")
    assert journal.freeze(change)
    request(observer, identity, ("GET", other, None), 404)
    blocked(change)
    store.release_shipping_confirmation(second)
    late = read(other)
    assert late["meta"]["simulator_order_id"] == late["data"]["order_id"] == second
    assert late["data"]["status"] == "SHIPPED" and late["data"]["sent_drive_thru"] is False
    late_notice = ("POST", other + "/drive_thru", None, '"' + late["meta"]["simulator_order_token"] + '"')
    reopened = Journal(sql)
    # Negative control only. Even a structurally valid inventory settlement
    # cannot clear an order send merely because the later read looks correct.
    inventory_proof = dict(store=identity, request=change.request, generation=change.generation,
                           outcome="unknown", decision="operator_closed_unattributed",
                           attempt=str(uuid4()), intent=str(uuid4()), comparison=compare(observer, identity, lots, 5))
    assert not reopened.record_review(change, "unknown", inventory_proof)
    denied = reopened.grant(identity, change.generation, "v2", late_notice) is None
    assert denied
    blocked(change)
    for stale, action in ((notify_port, notice), (lot_port, LEGACY), (update, lost), (update, late_notice)):
        request(stale, identity, action, 403)
    history = reopened.history()
    assert all(row["frozen"] and row["store"] == identity for row in history)
    assert [row["state"] for row in history] == ["ready", *["verified"] * 4, "unknown"]
    assert history[-1]["proof"] is None and history[-1]["outcome"] == "unknown"
    actions = (tracking, status, notice, LEGACY, lost)
    assert [row["request"] for row in history[1:]] == [digest(action) for action in actions]
    sent = writes(store)
    assert sent == [action[:3] for action in actions]
    checkpoint = read(CHECKPOINT)["data"]
    assert checkpoint == dict(storeId=identity, receivedWrites=5, pendingWrites=0)
    print("Order and inventory grants serialized. One Drive Thru sent. Lost status remained frozen.", flush=True)
    # Journal requests include the order version. The store log records the actual method, path and body.
    fields = ("generation", "issuer", "request", "order_write", "frozen", "state", "outcome", "proof")
    return dict(history=[{key: row[key] for key in fields} for row in history],
                frozen_issuers=sum(row["frozen"] for row in history),
                unresolved_sends=sum(row["state"] not in ("ready", "verified") for row in history),
                writes=[digest(action) for action in sent], received_writes=checkpoint["receivedWrites"],
                pending_writes=checkpoint["pendingWrites"], notices=sum(path.endswith("/drive_thru") for _, path, _ in sent),
                late_status=late["data"]["status"], blocked_notice=digest(late_notice) if denied else None)


def _restart_disabled(instance):
    assert publication_status(instance)["status"] == "disabled"
    try:
        start(instance)
    except (OSError, RuntimeError) as error:
        unavailable = []
        for offset, role in enumerate(("gateway", "API", "PostgreSQL")):
            port = instance.port + offset
            try:
                probe_listener("127.0.0.1", port)
            except OSError:
                unavailable.append(f"{role} (127.0.0.1:{port})")
        detail = ", ".join(unavailable) if unavailable else "none detected"
        error.add_note(f"Loopback listeners unavailable after the restart failed: {detail}.")
        raise
    assert publication_status(instance)["status"] == "disabled"


def exercise(stack, sql, instance):
    store = Market()
    identity = store.store_id
    journal = Journal(sql)
    journal.initialize(identity)

    def issue(previous, issuer, action):
        turn = journal.grant(identity, previous, issuer, action)
        assert turn is not None
        port = stack.enter_context(simulator(Channel(store, Journal(sql), turn)))
        return turn, port

    def blocked(turn, issuer, action):
        assert Journal(sql).grant(identity, turn.generation, issuer, action) is None

    expected = deepcopy(store.lots)
    # Leave one unused legacy endpoint running. It must remain dead even when
    # an identical request is granted to that same issuer much later.
    unused, obsolete = issue(0, "legacy", LEGACY)
    assert journal.freeze(unused)
    expired, stale_v2 = issue(1, "v2", CREATE)
    assert journal.freeze(expired)
    legacy, old = issue(2, "legacy", LEGACY)
    request(obsolete, identity, LEGACY, 403)
    request(old, identity, CREATE, 403)
    request(old, str(uuid4()), LEGACY, 403)
    # Commission the actual installed worker against an expired endpoint
    # while only the separate legacy client has a current permission.
    client = signed_in(Browser, instance)
    offer, = seed(client, [(True, True)])
    stable = row_signatures(instance, instance.database, STOCK)
    terms = dict(description=CREATE[2]["description"], privateRemarks=CREATE[2]["remarks"])
    stale, _ = submit(client, offer, "create", targetQuantity=1, terms=terms)
    operator(instance, "configure-publication", "--simulator-port", str(stale_v2))
    refused = poll(client, stale, {"confirmed", "blocked", "uncertain", "rejected"})
    assert refused["state"] == "rejected" and refused["outcome"]["httpStatus"] == 403
    assert refused["outcome"]["sent"] and not refused["fenced"]
    operator(instance, "disable-publication")
    stop(instance)
    assert not writes(store)
    store.inject("delay")
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(request, old, identity, LEGACY)
        try:
            assert store.entered.wait(15) and store.pending_writes == 1
            assert journal.freeze(legacy)
            assert Journal(sql).history()[-1]["state"] == "sending"
            blocked(legacy, "v2", CREATE)
            request(old, identity, LEGACY, 403)
        finally:
            store.release.set()
        assert pending.result(timeout=10)["data"]["inventory_id"] == READBACK_SOLD_LOT
    blocked(legacy, "v2", CREATE)
    expected[READBACK_SOLD_LOT]["quantity"] += 1
    review(journal, legacy, old, expected, 1)
    assert writes(store) == [LEGACY]
    print("Legacy simulator drained. In-flight and unverified writes both blocked transfer.", flush=True)

    # Occupy the foundation listeners before opening the next simulator endpoint.
    _restart_disabled(instance)
    create, port = issue(3, "v2", CREATE)
    request(old, identity, LEGACY, 403)
    request(stale_v2, identity, CREATE, 403)
    blocked(create, "legacy", LEGACY)
    client = signed_in(Browser, instance)
    command, _ = submit(client, offer, "create", targetQuantity=1, terms=terms)
    operator(instance, "configure-publication", "--simulator-port", str(port))
    created = poll(client, command, {"confirmed", "blocked", "uncertain", "rejected"})
    assert created["state"] == "confirmed" and not created["fenced"], (created["state"], created["reason"])
    assert journal.freeze(create)
    operator(instance, "disable-publication")
    key = int(created["observed"]["inventoryId"])
    assert key not in expected and writes(store) == [LEGACY, CREATE]
    expected[key] = dict(CREATE[2], inventory_id=key, provider_scope="Y")
    review(journal, create, port, expected, 2, receipt=created)

    adjust = ("PUT", f"{PATH}/{key}", {"quantity": "+1"})
    change, update = issue(4, "v2", adjust)
    request(port, identity, CREATE, 403)
    # The old listener is frozen before switching the supervised worker to
    # the new endpoint. Wait for a stopped supervisor before queuing work.
    stop(instance)
    _restart_disabled(instance)
    client = signed_in(Browser, instance)
    store.inject("drop")
    intent, _ = submit(client, offer, "quantity", quantityDelta=1)
    operator(instance, "configure-publication", "--simulator-port", str(update))
    lost = poll(client, intent, {"uncertain", "observed-converged", "rejected", "confirmed", "blocked"})
    assert lost["fenced"] and lost["state"] in ("uncertain", "observed-converged"), lost["reason"]
    assert journal.freeze(change) and writes(store) == [LEGACY, CREATE, adjust]
    assert store.pending_writes == 0 and journal.history()[-1]["state"] == "unknown"
    blocked(change, "legacy", LEGACY)
    operator(instance, "disable-publication")
    stop(instance)
    journal = Journal(sql)
    assert journal.history()[-1]["state"] == "unknown"
    blocked(change, "legacy", LEGACY)
    _restart_disabled(instance)
    client = signed_in(Browser, instance)
    assert client.call(f"{PAGE}/{intent}")["attemptId"] == lost["attemptId"]
    request(update, identity, adjust, 403)
    operator(instance, "configure-publication", "--simulator-port", str(update))
    closed = settle(client, intent)
    assert closed["attemptId"] == lost["attemptId"]
    operator(instance, "disable-publication")
    publisher = publication_status(instance)["status"]
    assert publisher == "disabled"
    final = row_signatures(instance, instance.database, STOCK)
    assert final == stable
    stop(instance)
    blocked(change, "legacy", LEGACY)
    expected[key]["quantity"] += 1
    review(journal, change, update, expected, 3, receipt=closed, lost=True)
    print("Lost V2 reply survived restart. Review closed without attribution or replay.", flush=True)

    returned, new = issue(5, "legacy", LEGACY)
    for expired_port, action in ((old, LEGACY), (obsolete, LEGACY), (stale_v2, CREATE), (port, CREATE), (update, adjust)):
        request(expired_port, identity, action, 403)
    request(new, identity, LEGACY)
    request(new, identity, LEGACY, 403)
    assert journal.freeze(returned)
    expected[READBACK_SOLD_LOT]["quantity"] += 1
    review(journal, returned, new, expected, 4)
    sent = writes(store)
    assert sent == [LEGACY, CREATE, adjust, LEGACY]
    history = journal.history()
    assert [(r["issuer"], r["frozen"], r["state"], r["outcome"]) for r in history] == [
        ("legacy", True, "ready", None), ("v2", True, "ready", None), ("legacy", True, "verified", "acknowledged"),
        ("v2", True, "verified", "acknowledged"), ("v2", True, "verified", "unknown"),
        ("legacy", True, "verified", "acknowledged")]
    assert all(row["store"] == identity for row in history)
    assert store.received_writes == len(sent) and store.pending_writes == 0
    requests = [digest(action) for action in sent]
    assert requests == [row["request"] for row in history if row["state"] == "verified"]
    print("Fictional return verified. Four authorized writes. All six listeners frozen.", flush=True)
    # Retain the ordered decisions and review digests without listener nonces or store identifiers.
    fields = ("generation", "issuer", "request", "frozen", "state", "outcome", "proof")
    return dict(history=[{key: row[key] for key in fields} for row in history],
                stock_before_sha256=digest(stable), stock_after_sha256=digest(final), publisher=publisher,
                writes=requests, received_writes=store.received_writes, pending_writes=store.pending_writes,
                frozen_issuers=sum(row["frozen"] for row in history))


def verify():
    if not __debug__:
        raise SystemExit("Run the fictional rehearsal with assertions enabled and no arguments.")
    started = monotonic()
    with disposable(PG_BIN) as sql:
        race = competing_requests(sql)
    with disposable(PG_BIN) as sql, ExitStack() as stack:
        orders = order_handover(stack, sql)
    with TemporaryDirectory(prefix="bv-issuer-") as directory, disposable(PG_BIN) as sql:
        with isolated_instance(Path(directory), "handover", local_port(probe_listener)) as instance:
            with ExitStack() as stack:
                receipt = exercise(stack, sql, instance)
    return dict(receipt, race=race, order_handover=orders, elapsed_us=round((monotonic() - started) * 1_000_000))


if __name__ == "__main__":
    if len(sys.argv) != 1:
        raise SystemExit("Run the fictional rehearsal with assertions enabled and no arguments.")
    from recovery_rehearsal import _handover
    _handover(verify())
