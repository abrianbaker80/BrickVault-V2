"""Qualify the supervised simulator order reader on a fresh installed instance."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import subprocess
import sys
from threading import Event
from uuid import uuid4
import time

from instance import NO_WINDOW
from inventory_simulator import running_simulator
from order_simulator import LIST_PATHS, SimulatedOrders
from runtime import operator_lease, running, start, stop
from verify_focused import isolated_instance
from verify_lot_ownership import signed_in
from verify_market_observations import MANAGE
from verify_order_discovery import DISCOVERY, requests, scan, sightings


INTERVAL = 10


class ScheduledOrders(SimulatedOrders):
    def __init__(self):
        super().__init__()
        self.activity = Event()
        self.release_first = Event()

    def read(self, method, path, peer):
        reply = super().read(method, path, peer)
        self.activity.set()
        if path == LIST_PATHS[False] and not self.release_first.is_set():
            self.release_first.wait(8)
        return reply

    def expect_quiet(self, expected, seconds):
        with self.lock:
            assert self.requests == expected, self.requests
            self.activity.clear()
        assert not self.activity.wait(seconds), self.requests


def operator(instance, action, *args, timeout=30):
    return subprocess.run([sys.executable, str(MANAGE), action, "--state", str(instance.path), *args],
                          capture_output=True, text=True, check=True, timeout=timeout, creationflags=NO_WINDOW).stdout


def check_due(instance, port):
    reply = json.loads(operator(instance, "discover-orders-if-due", "--simulator-port", str(port),
                                "--interval-seconds", str(INTERVAL), timeout=7))
    # The native nonblocking scan lease reports a five-second retry when another scan holds it.
    assert reply == {"attempt": None, "retryAfterSeconds": 5}, reply


def wait_attempt(client, previous=None):
    deadline = time.monotonic() + 25
    while True:
        page = client.call(DISCOVERY)
        if (attempt := page["latestAttempt"]) and attempt["id"] != previous and attempt["finishedAt"]:
            return page, attempt
        if time.monotonic() >= deadline:
            raise AssertionError(f"Scheduled read did not finish a new attempt: {page['latestAttempt']}")
        time.sleep(0.2)


def through_intervals(attempt, count, margin):
    finished = datetime.fromisoformat(attempt["finishedAt"])
    deadline = finished + timedelta(seconds=count * INTERVAL + margin)
    return max(0, (deadline - datetime.now(timezone.utc)).total_seconds())


def qualify_scheduled_orders(lab, port, browser):
    store = ScheduledOrders()
    with running_simulator(store) as simulator_port, isolated_instance(lab, "scheduled-orders", port) as instance:
        client = signed_in(browser, instance)
        disabled = {"status": "disabled", "simulatorPort": None, "intervalSeconds": None, "collectContents": False}
        assert json.loads(operator(instance, "status"))["orderDiscovery"] == disabled
        store.expect_quiet([], 1.5)
        initial = client.call(DISCOVERY)
        assert initial["latestAttempt"] is None and initial["latestComplete"] is None and not initial["orders"]
        operator(instance, "configure-order-discovery", "--simulator-port", str(simulator_port),
                 "--interval-seconds", "3600")
        try:
            assert store.activity.wait(15), "Running service did not notice the configured schedule."
            assert store.requests == requests(False)
            # Start competing claims while the supervised reader still holds its in-flight unfiled request.
            with ThreadPoolExecutor(max_workers=2) as pool:
                list(pool.map(lambda _: check_due(instance, simulator_port), range(2)))
            assert store.requests == requests(False), "Competing due checks reached the simulator."
        finally:
            store.release_first.set()

        original, complete = wait_attempt(client)
        assert original["latestComplete"] == complete and complete["status"] == "complete"
        assert sightings(original) == [("71002", True), ("71001", False)]
        assert store.requests == requests(False, True)

        # Shortening a running schedule takes effect without restarting the instance.
        store.record(71003, filed=False)
        store.set_available(filed=True, available=False)
        operator(instance, "configure-order-discovery", "--simulator-port", str(simulator_port),
                 "--interval-seconds", str(INTERVAL))
        enabled = {"status": "enabled", "simulatorPort": simulator_port, "intervalSeconds": INTERVAL, "collectContents": False}
        assert json.loads(operator(instance, "status"))["orderDiscovery"] == enabled
        partial, incomplete = wait_attempt(client, complete["id"])
        assert incomplete["status"] == "incomplete" and partial["latestComplete"] == complete
        assert [(scope["filed"], scope["status"], scope["orderCount"]) for scope in incomplete["scopes"]] == [
            (False, "read", 2), (True, "failed", None)]
        assert sightings(partial) == [("71003", False), *sightings(original)]
        assert partial["orders"][1] == original["orders"][0]

        stop(instance)
        assert not running(instance)
        store.record(71003, filed=True)
        store.record(71004, filed=True)
        store.set_available(filed=True, available=True)
        # Two real periods pass while offline. A restart should run one immediate catch-up, never a burst.
        store.expect_quiet(requests(False, True, False, True), through_intervals(incomplete, 2, 0.25))
        start(instance)
        client = signed_in(browser, instance)
        caught_up, recovered = wait_attempt(client, incomplete["id"])
        assert recovered["status"] == "complete" and caught_up["latestComplete"] == recovered
        assert sightings(caught_up) == [("71004", True), ("71003", True), ("71002", True), ("71001", False)]
        assert store.requests == requests(False, True, False, True, False, True)

        operator(instance, "disable-order-discovery")
        status = json.loads(operator(instance, "status"))
        assert status["orderDiscovery"] == disabled and status["running"] and status["ready"], status
        assert scan(instance, simulator_port, recovered["id"]) == recovered
        store.expect_quiet(requests(False, True, False, True, False, True), through_intervals(recovered, 1, 2))
        assert client.call(DISCOVERY) == caught_up

        # A scheduled competitor must also defer when an operator already holds the scan lock.
        store.release_first.clear()
        with ThreadPoolExecutor(max_workers=1) as pool:
            manual = pool.submit(scan, instance, simulator_port, str(uuid4()))
            try:
                assert store.activity.wait(15)
                check_due(instance, simulator_port)
                try:
                    with operator_lease(instance.path / "operator.lock"):
                        raise AssertionError("A lifecycle transition could start before manual transport drained.")
                except BlockingIOError:
                    pass
                assert store.requests == requests(False, True, False, True, False, True, False)
            finally:
                store.release_first.set()
            assert manual.result()["status"] == "complete"
        assert store.requests == requests(False, True, False, True, False, True, False, True)
    print("Scheduled discovery opt-in, concurrent due checks, partial evidence, restart catch-up and disable passed.",
          flush=True)
