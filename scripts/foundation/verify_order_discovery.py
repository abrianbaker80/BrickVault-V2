"""Exercise order discovery through the installed collector and signed-in Workbench."""

from concurrent.futures import ThreadPoolExecutor
import json
import subprocess
from threading import Event
from uuid import uuid4

from instance import DOTNET, NO_WINDOW
from inventory_simulator import running_simulator
from order_simulator import LIST_PATHS, SimulatedOrders
from recovery import row_signatures
from runtime import start, stop
from verify_market_observations import run_sweep


DISCOVERY = "marketplace/order-discovery"


def sightings(page):
    rows = [(row["orderId"], row["filed"]) for row in page["orders"]]
    assert len(dict(rows)) == len(rows) and all(row["lastSeenAt"] for row in page["orders"])
    assert all(set(row) == {"orderId", "filed", "lastSeenAt"} for row in page["orders"])
    assert "Fictional private buyer" not in json.dumps(page)
    return rows


def requests(*scopes):
    return [("GET", LIST_PATHS[filed], "127.0.0.1") for filed in scopes]


def scan(instance, port, sweep_id):
    return run_sweep(instance, port, sweep_id, "discover-orders")


def stop_during_filing_read(instance, client, previous):
    waiting, release = Event(), Event()

    class PausedOrders(SimulatedOrders):
        def read(self, method, path, peer):
            if path == LIST_PATHS[True]:
                waiting.set()
                if not release.wait(20):
                    raise TimeoutError("Collector did not stop before the filed response.")
            return super().read(method, path, peer)

    store, identifier = PausedOrders(), str(uuid4())
    with running_simulator(store) as port:
        directory = instance.path / "release"
        with subprocess.Popen(
            [DOTNET, directory / "BrickVault.Api.dll", "discover-orders", "--port", str(port),
             "--sweep-id", identifier], cwd=directory, env=instance.app_env("bv_worker"),
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=NO_WINDOW,
        ) as process:
            try:
                assert waiting.wait(15)
                live = client.call(DISCOVERY)
                assert live["latestComplete"] == previous and live["latestAttempt"]["status"] == "unfinished"
                assert [s["status"] for s in live["latestAttempt"]["scopes"]] == ["read", "pending"]
            finally:
                process.kill()
                process.wait(timeout=10)
                release.set()
        closed = scan(instance, port, identifier)
        assert closed["status"] == "incomplete" and closed["scopes"][1]["status"] == "interrupted"
        assert closed == scan(instance, port, identifier)
    assert store.requests == requests(False, True)
    assert client.call(DISCOVERY)["latestComplete"] == previous


def qualify_order_discovery(instance, client, run_tests):
    hold_tables = ("stock_build_holds", "stock_build_hold_releases", "current_build_holds")
    holds = row_signatures(instance, instance.database, hold_tables)
    assert holds["current_build_holds"]["rows"] > 0
    initial = client.call(DISCOVERY)
    assert initial == {"source": "bricklink-simulator", "latestAttempt": None,
                       "latestComplete": None, "orders": [], "nextBefore": None}
    type(client)(instance).call(DISCOVERY, expected=401)
    first, partial, catch_up = (str(uuid4()) for _ in range(3))
    store = SimulatedOrders()
    with running_simulator(store) as port:
        with ThreadPoolExecutor(max_workers=2) as pool:
            repeated = list(pool.map(lambda _: scan(instance, port, first), range(2)))
        baseline = repeated[0]
        assert baseline == repeated[1] and baseline["status"] == "complete"
        assert store.requests == requests(False, True)
        original = client.call(DISCOVERY)
        assert original["latestComplete"] == original["latestAttempt"] == baseline
        assert sightings(original) == [("71002", True), ("71001", False)]

        stop(instance)
        try:
            store.record(71001, filed=True)
            store.record(71003, filed=False)
            store.record(71004, filed=True)
            store.set_available(filed=True, available=False)
        finally:
            start(instance)
        incomplete = scan(instance, port, partial)
        latest = client.call(DISCOVERY)
        assert latest["latestComplete"] == baseline and latest["latestAttempt"] == incomplete
        assert [(x["filed"], x["status"], x["orderCount"]) for x in incomplete["scopes"]] == [
            (False, "read", 1), (True, "failed", None)]
        assert sightings(latest) == [("71003", False), ("71002", True), ("71001", False)]
        assert latest["orders"][1:] == original["orders"]
        run_tests(instance, "order-discovery")
        store.set_available(filed=True, available=True)
        assert scan(instance, port, first) == baseline and scan(instance, port, partial) == incomplete
        recovered = scan(instance, port, catch_up)
        assert recovered["status"] == "complete" and store.requests == requests(False, True, False, True, False, True)
        page = client.call(DISCOVERY)
        assert page["latestComplete"] == page["latestAttempt"] == recovered
        assert sightings(page) == [("71004", True), ("71003", False), ("71002", True), ("71001", True)]
        first_page = client.call(DISCOVERY + "?limit=2")
        second_page = client.call(DISCOVERY + "?limit=2&before=" + first_page["nextBefore"])
        assert first_page["orders"] + second_page["orders"] == page["orders"] and second_page["nextBefore"] is None

    # A store can file an order after the unfiled list is returned and before the filed list arrives.
    class FilingDuringRead(SimulatedOrders):
        def read(self, method, path, peer):
            reply = super().read(method, path, peer)
            if path == LIST_PATHS[False]:
                self.record(71001, filed=True)
            return reply

    moving = FilingDuringRead()
    with running_simulator(moving) as port:
        overlap = scan(instance, port, str(uuid4()))
    assert overlap["status"] == "complete" and [s["orderCount"] for s in overlap["scopes"]] == [1, 2]
    assert moving.requests == requests(False, True)
    assert sightings(client.call(DISCOVERY)) == sightings(page)
    empty_unfiled = SimulatedOrders()
    empty_unfiled.record(71001, filed=True)
    with running_simulator(empty_unfiled) as port:
        complete_empty = scan(instance, port, str(uuid4()))
        assert complete_empty["status"] == "complete" and complete_empty["scopes"][0]["orderCount"] == 0
        empty_unfiled.set_available(filed=False, available=False)
        empty_unfiled.record(71005, filed=True)
        failed = scan(instance, port, str(uuid4()))
        assert [(s["status"], s["orderCount"]) for s in failed["scopes"]] == [("failed", None), ("read", 3)]
        other_scope = client.call(DISCOVERY)
        assert other_scope["latestAttempt"] == failed and other_scope["latestComplete"] == complete_empty
        assert sightings(other_scope) == [("71005", True), *sightings(page)]
    assert empty_unfiled.requests == requests(False, True, False, True)
    stop_during_filing_read(instance, client, complete_empty)
    saved = client.call(DISCOVERY)
    print("Order discovery passed both filing scopes, catch-up, duplicate sighting, interrupted collector and replay.", flush=True)
    assert row_signatures(instance, instance.database, hold_tables) == holds
    return saved, holds


def check_restored_discovery(instance, client, before):
    page, holds = before
    assert client.call(DISCOVERY) == page
    assert row_signatures(instance, instance.database, holds) == holds
    print("Persisted discovery retained the original receipts, scope coverage and last sightings.", flush=True)
