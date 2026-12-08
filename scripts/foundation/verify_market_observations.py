"""Check dated simulator observations through the installed CLI and signed-in Workbench."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys
from threading import Event
from uuid import uuid4

from instance import DOTNET, NO_WINDOW
from inventory_simulator import BOXED, LOOSE, PATH, SimulatedStore, running_simulator
from runtime import start, stop


OBSERVATIONS = "marketplace/observations"
MANAGE = Path(__file__).with_name("manage.py")


def observe(instance, port, sweep_id):
    result = subprocess.run(
        [sys.executable, str(MANAGE), "observe-inventory", "--state", str(instance.path),
         "--simulator-port", str(port), "--sweep-id", str(sweep_id)],
        capture_output=True, text=True, check=True, timeout=45, creationflags=NO_WINDOW,
    )
    return json.loads(result.stdout)


def detail(client, sweep_id):
    result = client.call(f"{OBSERVATIONS}/{sweep_id}")
    assert result["source"] == "bricklink-simulator" and result["attempt"]["id"] == str(sweep_id)
    assert "Private simulator shelf note" not in json.dumps(result)
    return result


def assert_lots(snapshot, expected):
    lots = sorted(snapshot["lots"], key=lambda row: row["inventoryId"])
    assert [(row["inventoryId"], row["scope"], row["quantity"], row["description"]) for row in lots] == expected
    for row in lots:
        assert row["itemNumber"] == "LAB-TRAIN" and row["itemType"] == "SET"
        assert row["isStockRoom"] == (row["scope"] == "S")


def qualify_collector_interruption(instance, client, last_complete):
    waiting, release = Event(), Event()

    class PausedStockroom(SimulatedStore):
        def read(self, method, path, peer):
            reply = super().read(method, path, peer)
            if path == f"{PATH}?status=S":
                waiting.set()
                if not release.wait(15):
                    raise TimeoutError("Interrupted collector test did not release the stockroom read.")
            return reply

    store, sweep_id = PausedStockroom(), str(uuid4())
    with running_simulator(store) as port:
        release_dir = instance.path / "release"
        with subprocess.Popen(
            [DOTNET, release_dir / "BrickVault.Api.dll", "observe-inventory", "--port", str(port),
             "--sweep-id", sweep_id], env=instance.app_env("bv_worker"), cwd=release_dir,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW,
        ) as collector:
            try:
                assert waiting.wait(15), "Collector did not reach the stockroom scope."
                unfinished = detail(client, sweep_id)
                assert unfinished["attempt"]["status"] == "unfinished"
                assert [s["status"] for s in unfinished["attempt"]["scopes"]] == ["read", "pending"]
                assert_lots(unfinished, [("41001", "Y", 3, BOXED)])
            finally:
                collector.kill()
                collector.wait(timeout=10)
                release.set()
        closed = observe(instance, port, sweep_id)
        assert closed["status"] == "incomplete" and closed["scopes"][1]["status"] == "interrupted"
        assert closed == observe(instance, port, sweep_id)
        assert store.requests == [("GET", f"{PATH}?status={scope}", "127.0.0.1") for scope in ("Y", "S")]
        assert client.call(OBSERVATIONS)["latestComplete"]["id"] == last_complete
        assert detail(client, sweep_id)["lots"] == unfinished["lots"]
        return sweep_id


def qualify_market_observations(instance, client, run_browser_tests):
    store = SimulatedStore()
    first, partial, latest = [str(uuid4()) for _ in range(3)]
    initial_lots = [("41001", "Y", 3, BOXED), ("41002", "S", 2, LOOSE)]
    changed_lots = [("41001", "Y", 1, BOXED), ("41002", "S", 2, LOOSE)]
    empty = client.call(OBSERVATIONS)
    assert empty["latestComplete"] is None and not empty["attempts"]
    with running_simulator(store) as port:
        # Two callers resuming the same sweep must receive the same recorded result.
        with ThreadPoolExecutor(max_workers=2) as pool:
            attempts = list(pool.map(lambda _: observe(instance, port, first), range(2)))
        assert attempts[0] == attempts[1] and attempts[0]["status"] == "complete"
        original = detail(client, first)
        assert_lots(original, initial_lots)
        store.change("Y", quantity=1)
        store.change("S", available=False)
        incomplete = observe(instance, port, partial)
        assert incomplete["status"] == "incomplete"
        assert [(s["scope"], s["status"]) for s in incomplete["scopes"]] == [("Y", "read"), ("S", "failed")]
        page = client.call(OBSERVATIONS)
        assert page["latestComplete"] == attempts[0] and page["attempts"] == [incomplete, attempts[0]]
        assert_lots(detail(client, partial), changed_lots[:1])
        run_browser_tests(instance, "market-observations")
        stop(instance)
        start(instance)
        assert observe(instance, port, first) == attempts[0]
        assert observe(instance, port, partial) == incomplete
        store.change("S", available=True)
        assert observe(instance, port, latest)["status"] == "complete"
        assert detail(client, first) == original
        assert_lots(detail(client, latest), changed_lots)
        assert store.requests == [
            ("GET", f"{PATH}?status={scope}", "127.0.0.1")
            for _ in range(3) for scope in ("Y", "S")
        ], "A sweep replay or a write reached the simulator."
    interrupted = qualify_collector_interruption(instance, client, latest)
    snapshot = client.call(OBSERVATIONS)
    assert [entry["id"] for entry in snapshot["attempts"]] == [interrupted, latest, partial, first]
    assert snapshot["latestComplete"]["id"] == latest
    page = client.call(OBSERVATIONS + "?limit=1")
    earlier = client.call(f"{OBSERVATIONS}?limit=1&before={page['nextBefore']}")
    assert earlier["attempts"] == [snapshot["latestComplete"]]
    return snapshot, [detail(client, sweep_id) for sweep_id in (first, partial, latest, interrupted)]


def verify_restored_market_observations(client, before):
    page, details = before
    assert client.call(OBSERVATIONS) == page
    for original in details:
        assert detail(client, original["attempt"]["id"]) == original
    print("Restored complete and incomplete simulated inventory sweeps, exact lot identities and source descriptions.", flush=True)
