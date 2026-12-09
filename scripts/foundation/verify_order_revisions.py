"""Qualify durable order contents using the installed worker, signed-in API and Workbench."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
import json
import subprocess
import sys
from threading import Event
from time import monotonic
from uuid import uuid4

from instance import DOTNET, NO_WINDOW
from inventory_simulator import running_simulator
from order_simulator import ORDERS, SimulatedOrders, order_documents
from recovery import row_signatures
from runtime import start, stop
from verify_market_observations import MANAGE


ORDER = 71001
PAGE = f"marketplace/orders/{ORDER}/revisions"
HOLD_TABLES = ("stock_build_holds", "stock_build_hold_releases", "current_build_holds")


def collect(instance, port, key=None, *, order_id=ORDER, success=True):
    result = subprocess.run(
        [sys.executable, str(MANAGE), "read-order", "--state", str(instance.path),
         "--simulator-port", str(port), "--order-id", str(order_id), "--request-id", key or str(uuid4())],
        capture_output=True, text=True, timeout=45, creationflags=NO_WINDOW,
    )
    if not success:
        assert result.returncode != 0, "A conflicting request or unknown order was accepted."
        return None
    if result.returncode:
        raise AssertionError(f"Order collector failed ({result.returncode}): {result.stderr[-2000:]}")
    return json.loads(result.stdout)


def assert_lines(revision, expected):
    ordered = sorted(revision["lines"], key=lambda row: (row["batch"], row["line"]))
    actual = [(str(line["inventoryId"]), line["itemNumber"], line["quantity"], line["colorId"],
               line["condition"], line["unitPrice"], line["batch"], line["line"]) for line in ordered]
    assert actual == expected, actual


@contextmanager
def paused_items(instance, order, header, items):
    waiting, resume = Event(), Event()

    class PausedItems(SimulatedOrders):
        def read(self, method, path, peer):
            if path == f"{ORDERS}/{order}/items":
                waiting.set()
                if not resume.wait(20):
                    raise TimeoutError("Timed out waiting to resume the open items request.")
            return super().read(method, path, peer)

    store, key = PausedItems(), str(uuid4())
    store.set_documents(order, header, items)
    with running_simulator(store) as port:
        directory = instance.path / "release"
        with subprocess.Popen(
            [DOTNET, directory / "BrickVault.Api.dll", "read-order", "--port", str(port),
             "--order-id", str(order), "--request-id", key], cwd=directory, env=instance.app_env("bv_worker"),
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW,
        ) as process:
            try:
                assert waiting.wait(15)
                yield process, resume, port, key
            finally:
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=10)
                resume.set()
    assert len(store.requests) == 2


def check_interrupted_read(instance, client, first, order=ORDER, version=1):
    page = f"marketplace/orders/{order}/revisions"
    header, items = order_documents(order)
    for doc in (header, items):
        doc["meta"]["simulator_revision"] = version
    with paused_items(instance, order, header, items) as (process, resume, port, key):
        pending = client.call(page)
        assert pending["latestAttempt"]["status"] == "pending" and pending["selected"] == first
        process.kill()
        process.wait(timeout=10)
        resume.set()
        receipt = collect(instance, port, key, order_id=order)
        assert (receipt["headerSimulatorRevision"], receipt["itemsSimulatorRevision"]) == (version, None)
        assert receipt["status"] == "interrupted" and client.call(page)["openReview"] == receipt
        assert collect(instance, port, key, order_id=order) == receipt and client.call(page)["selected"] == first


def check_partial_version_fence(instance, client, store, port):
    order = 71002
    page = f"marketplace/orders/{order}/revisions"

    def sample(marker, *, item_marker=None, available=True, amended=False):
        header, items = order_documents(order, "amended" if amended else "baseline")
        header["meta"]["simulator_revision"] = marker
        items["meta"]["simulator_revision"] = marker if item_marker is None else item_marker
        store.set_documents(order, header, items if available else None)
        return collect(instance, port, order_id=order)

    check_interrupted_read(instance, client, None, order=order, version=3)
    assert sample(2)["status"] == "stale" and client.call(page)["selected"] is None
    check_intake(client, order, revision=None, review=True)
    unknown = sample(4, available=False)
    assert unknown["status"] == "review"
    assert (unknown["headerSimulatorRevision"], unknown["itemsSimulatorRevision"]) == (4, None)
    assert sample(2)["status"] == "stale"
    view = client.call(page)
    assert view["selected"] is None and view["openReview"] == unknown
    assert sample(4)["status"] == "accepted"
    accepted = client.call(page)["selected"]
    assert accepted["revision"] == 1 and accepted["simulatorRevision"] == 4

    partial = sample(6, item_marker=8, amended=True)
    assert partial["status"] == "review"
    assert (partial["headerSimulatorRevision"], partial["itemsSimulatorRevision"]) == (6, 8)
    stop(instance)
    start(instance)
    assert sample(7, amended=True)["status"] == "stale"
    view = client.call(page)
    assert view["selected"] == accepted and view["openReview"] == partial
    check_intake(client, order, revision=1, review=True)

    queue = "marketplace/order-discovery?contents=review&limit=1"
    first_page = client.call(queue)
    first_row, = first_page["orders"]
    assert first_row["orderId"] == str(order) and first_row["contents"] == {"acceptedRevision": 1, "openReview": True}
    cursor = first_page["nextBefore"]
    assert cursor == first_row["orderId"]
    second_page = client.call(queue + "&before=" + cursor)
    second_row, = second_page["orders"]
    assert second_row["orderId"] == str(ORDER) and second_row["contents"] == {"acceptedRevision": 2, "openReview": True}
    assert second_page["nextBefore"] is None

    header, items = order_documents(order, "amended")
    for document in (header, items):
        document["meta"]["simulator_revision"] = 8
    with paused_items(instance, order, header, items) as (process, resume, paused_port, key):
        # Only the two reads that witness the in-flight state belong inside the collector's HTTP deadline.
        paused_at = monotonic()
        pending = client.call(page)
        pending_queue = client.call(queue)
        resume.set()
        paused_seconds = monotonic() - paused_at
        attempt = pending["latestAttempt"]
        assert (attempt["id"], attempt["status"]) == (key, "pending")
        assert pending["selected"] == accepted and pending["openReview"] == partial
        assert pending_queue == first_page
        assert first_row["contents"] == {"acceptedRevision": pending["selected"]["revision"],
                                         "openReview": pending["openReview"] is not None}
        exit_code = process.wait(timeout=20)
        assert exit_code == 0, f"Resolving collector exited {exit_code} after {paused_seconds:.3f}s paused."
        resolved = collect(instance, paused_port, key, order_id=order)
        evidence = {field: resolved[field] for field in ("status", "reason", "stage", "simulatorRevision",
                    "headerSimulatorRevision", "itemsSimulatorRevision", "revision")}
        assert resolved["status"] == "accepted", f"Resolution after {paused_seconds:.3f}s paused: {evidence}"
    view = client.call(page)
    assert view["latestAttempt"] == resolved
    assert view["previous"] == accepted and view["selected"]["revision"] == 2 and view["openReview"] is None
    check_intake(client, order, revision=2, review=False)
    assert client.call(queue)["orders"] == [second_row]


def check_intake(client, order, *, revision, review):
    queue = "marketplace/order-discovery?contents="
    rows = client.call(queue + "all")["orders"]
    row = next(row for row in rows if row["orderId"] == str(order))
    assert row["contents"] == {"acceptedRevision": revision, "openReview": review}
    for view, matches in (("awaiting", revision is None), ("review", review)):
        filtered = client.call(queue + view)["orders"]
        assert (row in filtered) == matches
        expected = [item for item in rows if (item["contents"]["acceptedRevision"] is None
                    if view == "awaiting" else item["contents"]["openReview"])]
        assert filtered == expected


def qualify_order_revisions(instance, client, run_tests):
    holds = row_signatures(instance, instance.database, HOLD_TABLES)
    assert holds["current_build_holds"]["rows"] > 0
    type(client)(instance).call(PAGE, expected=401)
    client.call("marketplace/orders/79999/revisions", expected=404)
    assert client.call(PAGE)["selected"] is None
    check_intake(client, ORDER, revision=None, review=False)
    client.call("marketplace/order-discovery?contents=unrecognized", expected=400)
    assert all("contents" not in row for row in client.call("marketplace/order-discovery")["orders"])
    store, key = SimulatedOrders(), str(uuid4())
    with running_simulator(store) as port:
        collect(instance, port, order_id=79999, success=False)
        assert store.requests == []
        with ThreadPoolExecutor(max_workers=2) as pool:
            receipts = list(pool.map(lambda _: collect(instance, port, key), range(2)))
        original = client.call(PAGE)
        assert receipts[0] == receipts[1] == original["latestAttempt"]
        assert original["previous"] is None and original["openReview"] is None
        first = original["selected"]
        assert first["revision"] == first["simulatorRevision"] == 1 and first["observedAt"]
        assert first["status"] == "PAID" and first["dateOrdered"] and first["totalCount"] == 3
        assert first["uniqueCount"] == first["batchCount"] == 2
        assert first["cost"]["subtotal"] is None and first["cost"]["shipping"] == "0.0000"
        assert first["cost"]["currencyCode"] == "USD"
        assert_lines(first, [("41001", "LAB-TRAIN", 1, 0, "U", "1.2300", 1, 1),
                             ("41002", "LAB-TRAIN", 2, 0, "U", None, 2, 1)])
        assert first["lines"][0]["description"] != first["lines"][1]["description"]
        assert "Fictional private buyer" not in json.dumps(original)
        collect(instance, port, key, order_id=71002, success=False)
        assert store.requests == [("GET", f"{ORDERS}/{ORDER}{suffix}", "127.0.0.1") for suffix in ("", "/items")]

        check_interrupted_read(instance, client, first)
        stop(instance)
        start(instance)
        assert collect(instance, port, key) == receipts[0] and len(store.requests) == 2
        store.set_documents(ORDER, *order_documents(ORDER, "reordered"))
        assert collect(instance, port)["status"] == "unchanged"
        assert client.call(PAGE)["selected"] == first

        store.set_documents(ORDER, *order_documents(ORDER, "amended"))
        assert collect(instance, port)["status"] == "accepted"
        second_page = client.call(PAGE)
        second = second_page["selected"]
        assert second["revision"] == second["simulatorRevision"] == 2 and second_page["previous"] == first
        assert second["totalCount"] == 6 and second["cost"]["subtotal"] == "2.7600"
        assert_lines(second, [("41003", "LAB-BRICK", 4, 5, "N", "0.0750", 1, 1),
                              ("41001", "LAB-TRAIN", 2, 0, "U", "1.2300", 2, 1)])
        assert client.call(PAGE + "?revision=1")["selected"] == first

        def expect_review(header, items):
            store.set_documents(ORDER, header, items)
            attempt = collect(instance, port)
            page = client.call(PAGE)
            assert attempt["status"] == "review" and attempt["reason"] and page["openReview"] == attempt
            assert page["selected"] == second and len(page["revisions"]) == 2
            return attempt

        header, items = order_documents(ORDER, "amended")
        malformed = deepcopy(items)
        malformed["data"][0][0]["description"] = chr(0xD800)
        invalid = expect_review(header, malformed)
        assert (invalid["stage"], invalid["reason"]) == ("items", "invalid-response")
        wrong_header = deepcopy(header)
        wrong_header["data"]["order_id"] += 1
        expect_review(wrong_header, items)
        wrong_items = deepcopy(items)
        wrong_items["meta"]["simulator_order_id"] += 1
        expect_review(header, wrong_items)
        crossing = deepcopy(items)
        crossing["meta"]["simulator_revision"] += 1
        expect_review(header, crossing)
        expect_review(header, None)
        missing_lot = deepcopy(items)
        del missing_lot["data"][0][0]["inventory_id"]
        expect_review(header, missing_lot)
        ambiguous = deepcopy(items)
        ambiguous["data"][1][0]["inventory_id"] = ambiguous["data"][0][0]["inventory_id"]
        expect_review(header, ambiguous)
        reused_header, reused_items = order_documents(ORDER, "amended")
        for doc in (reused_header, reused_items):
            doc["meta"]["simulator_revision"] = 3
        reused_items["data"][0][0]["inventory_id"] = 41002
        conflict = expect_review(reused_header, reused_items)
        assert (conflict["stage"], conflict["reason"]) == ("coherence", "ambiguous-lot")
        expect_review(*order_documents(ORDER, "review"))
        prior_requests = list(store.requests)
        check_intake(client, ORDER, revision=2, review=True)
        # Other higher-numbered orders were discovered first and have no open review.
        review_page = client.call("marketplace/order-discovery?contents=review&limit=1")
        assert [row["orderId"] for row in review_page["orders"]] == [str(ORDER)]
        assert review_page["nextBefore"] is None and store.requests == prior_requests
        run_tests(instance, "order-revisions")
        check_partial_version_fence(instance, client, store, port)

        # A higher source version can confirm the same contents. It still fences later stale changes.
        for doc in (header, items):
            doc["meta"]["simulator_revision"] = 4
        store.set_documents(ORDER, header, items)
        assert collect(instance, port)["status"] == "unchanged"
        assert client.call(PAGE)["openReview"] is None
        reverse_header, reverse_items = order_documents(ORDER, "reversed")
        store.set_documents(ORDER, reverse_header, reverse_items)
        assert collect(instance, port)["status"] == "stale"
        assert client.call(PAGE)["selected"] == second
        for doc in (reverse_header, reverse_items):
            doc["meta"]["simulator_revision"] = 4
        expect_review(reverse_header, reverse_items)
        for doc in (reverse_header, reverse_items):
            doc["meta"]["simulator_revision"] = 5
        store.set_documents(ORDER, reverse_header, reverse_items)
        final_key = str(uuid4())
        final = collect(instance, port, final_key)
        assert final["status"] == "accepted" and final["revision"] == 3
        saved = client.call(PAGE)
        assert saved["openReview"] is None and saved["previous"] == second
        assert saved["selected"]["lines"] == first["lines"] and saved["selected"]["cost"] == first["cost"]
        assert [summary["revision"] for summary in saved["revisions"]] == [3, 2, 1]
        assert row_signatures(instance, instance.database, HOLD_TABLES) == holds
    print("Order contents passed concurrent replay, restart, amendments, review and reversal.", flush=True)
    return saved, final_key, final


def check_restored_revisions(instance, client, before):
    saved, key, receipt = before
    assert client.call(PAGE) == saved
    store = SimulatedOrders()
    with running_simulator(store) as port:
        assert collect(instance, port, key) == receipt and store.requests == []
    assert client.call(PAGE + "?revision=2")["selected"] == saved["previous"]
    print("Persisted order contents and exact no-fetch replay passed.", flush=True)
