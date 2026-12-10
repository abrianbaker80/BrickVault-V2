"""Exercise quota, restart-safe cooldown and unattended fictional order intake through installed commands."""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import subprocess
import sys
from threading import Event, Thread
import time
from uuid import uuid4

from instance import NO_WINDOW, RELEASE, init
from inventory_simulator import SimulatedStore, running_simulator
from order_simulator import LIST_PATHS, ORDERS, SimulatedOrders, order_documents
from runtime import start, stop
from verify_market_observations import observe
from verify_order_discovery import scan
from verify_order_revisions import collect


MANAGE = Path(__file__).with_name("manage.py")
USAGE = "marketplace/admission"
DISCOVERY = "marketplace/order-discovery"
FIRST_ORDER = f"{ORDERS}/71001"
FIRST_REVISIONS = "marketplace/orders/71001/revisions"
FIRST_INTAKE_REQUESTS = [("GET", path, "127.0.0.1") for path in (
    LIST_PATHS[False], LIST_PATHS[True], FIRST_ORDER, FIRST_ORDER + "/items",
)]


class DelayedFirstIntake(SimulatedOrders):
    def __init__(self):
        super().__init__()
        self.items_received = Event()
        self.release_items = Event()

    def read(self, method, path, peer):
        response = super().read(method, path, peer)
        if method == "GET" and path == FIRST_ORDER + "/items":
            self.items_received.set()
            if not self.release_items.wait(8):
                return 503, {"meta": {"code": 503, "message": "ITEMS_FIXTURE_TIMED_OUT"}}
        return response


def check_first_intake_budget(client, orders):
    usage = client.call(USAGE)
    assert orders.requests == FIRST_INTAKE_REQUESTS, orders.requests
    assert (usage["rollingUsed"], usage["otherRemaining"], usage["orderRemaining"]) == (8, 0, 0), usage


def wait_for_first_revision(client, orders, deadline):
    while True:
        view = client.call(FIRST_REVISIONS)
        attempt = view["latestAttempt"]
        revision = view["selected"]
        if attempt and attempt["status"] == "accepted" and revision and revision["revision"] == 1:
            assert revision["requestId"] == attempt["id"] and not view["openReview"], view
            return view
        if (attempt and attempt["status"] != "pending") or time.monotonic() >= deadline:
            raise AssertionError(
                f"First order revision was not accepted: attempt={attempt}, "
                f"selected={revision and revision['revision']}, wire_requests={orders.requests}, allowance={client.call(USAGE)}"
            )
        time.sleep(0.1)


def command(instance, action, *arguments):
    result = subprocess.run([sys.executable, "-B", MANAGE, action, "--state", instance.path, *arguments],
                            capture_output=True, text=True, timeout=45, creationflags=NO_WINDOW)
    assert result.returncode == 0, f"{action} failed ({result.returncode}): {result.stderr[-500:]}"
    return result.stdout


def budget(instance, limit, reserve):
    command(instance, "configure-marketplace-admission", "--daily-limit", str(limit), "--order-reserve", str(reserve))


def tick(instance, port):
    return json.loads(command(instance, "collect-orders-if-due", "--simulator-port", str(port), "--interval-seconds", "10"))


def hint(instance, order, key):
    return json.loads(command(instance, "hint-simulated-order", "--order-id", str(order), "--hint-id", str(key)))


@contextmanager
def throttled_server():
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            body = b'{"meta":{"code":429},"data":null}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Retry-After", "60")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server.server_port, requests
        finally:
            server.shutdown()
            thread.join()


def qualify_marketplace_admission(lab, port, browser, *, release=RELEASE):
    instance = init(lab / "marketplace-admission", lab / "admission-keys", port, release=release)
    try:
        start(instance)
        client = browser(instance)
        client.login((instance.path / "owner-login.txt").read_text().splitlines()[1])
        budget(instance, 8, 4)
        inventory = SimulatedStore()
        with running_simulator(inventory) as inventory_port:
            for _ in range(2):
                assert observe(instance, inventory_port, str(uuid4()))["status"] == "complete"
            denied = observe(instance, inventory_port, str(uuid4()))
            assert denied["scopes"][0]["reason"] == "admission-budget"
            assert len(inventory.requests) == 4
        usage = client.call(USAGE)
        assert (usage["dailyUsed"], usage["rollingUsed"], usage["otherRemaining"], usage["orderRemaining"]) == (4, 4, 0, 4)
        assert usage["nextOtherEligibleAt"] is not None and usage["nextOrderEligibleAt"] is None
        print("Fictional per-request usage exhausted non-order headroom while preserving the order reserve.", flush=True)

        orders = DelayedFirstIntake()
        orders.filed.pop(71002)
        with running_simulator(orders) as simulator_port:
            assert scan(instance, simulator_port, str(uuid4()))["status"] == "complete"
            assert client.call(USAGE)["awaitingContents"] == 1
            command(instance, "configure-order-discovery", "--simulator-port", str(simulator_port), "--interval-seconds", "10",
                    "--collect-contents")
            deadline = time.monotonic() + 25
            try:
                assert orders.items_received.wait(max(0, deadline - time.monotonic())), (
                    f"First order items never reached the simulator: wire_requests={orders.requests}, "
                    f"attempt={client.call(FIRST_REVISIONS)['latestAttempt']}, allowance={client.call(USAGE)}"
                )
                pending = client.call(FIRST_REVISIONS)
                assert pending["selected"] is None and pending["latestAttempt"]["status"] == "pending", pending
                assert pending["latestAttempt"]["headerSimulatorRevision"] == 1, pending
                check_first_intake_budget(client, orders)
                orders.release_items.set()
                view = wait_for_first_revision(client, orders, deadline)
            finally:
                orders.release_items.set()
                command(instance, "disable-order-discovery")
            check_first_intake_budget(client, orders)
            denied = collect(instance, simulator_port)
            assert (denied["status"], denied["reason"]) == ("deferred", "admission-budget"), denied
            check_first_intake_budget(client, orders)
            reread = client.call(FIRST_REVISIONS)
            assert reread["selected"] == view["selected"] and reread["openReview"] is None, reread
            print("The running supervisor accepted first contents from the reserve and respected the exhausted account budget.", flush=True)

            budget(instance, 50, 10)
            orders.record(71002, filed=True)
            assert scan(instance, simulator_port, str(uuid4()))["status"] == "complete"
            assert collect(instance, simulator_port, order_id=71002)["status"] == "accepted"
            # Represent a fixture with older accepted reads to exercise historical cadence without waiting real minutes.
            instance.sql("""UPDATE brickvault.sim_order_read_requests SET started_at=clock_timestamp()-interval '3 minutes';
                UPDATE brickvault.sim_order_read_attempts SET finished_at=clock_timestamp()-interval '3 minutes';""", role="bv_migrator")
            for order in (71001, 71002):
                orders.set_documents(order, *order_documents(order, "amended"))
            advanced = [tick(instance, simulator_port)["intake"]["attempt"] for _ in range(2)]
            assert {row["orderId"] for row in advanced} == {"71001", "71002"}
            assert all(row["status"] == "accepted" and row["revision"] == 2 for row in advanced)

            hint_id = uuid4()
            assert hint(instance, 79999, uuid4()) == {"added": True}
            assert hint(instance, 71001, hint_id) == {"added": True}
            orders.set_documents(71001, *order_documents(71001, "reversed"))
            assert tick(instance, simulator_port)["intake"]["attempt"]["revision"] == 3
            assert hint(instance, 71001, hint_id) == {"added": False}
            assert tick(instance, simulator_port)["intake"]["attempt"] is None
            assert all("79999" not in request[1] for request in orders.requests)
            original = client.call("marketplace/orders/71001/revisions")["selected"]
            complete = client.call(DISCOVERY)["latestComplete"]["id"]
            print("Open and historical orders rotated, hints deduplicated, and undiscovered hints made no HTTP request.", flush=True)

        with throttled_server() as (throttle_port, requests):
            attempt = scan(instance, throttle_port, str(uuid4()))
            assert [scope["reason"] for scope in attempt["scopes"]] == ["throttled", "admission-cooldown"]
            before_restart = client.call(USAGE)
            assert before_restart["cooldownUntil"] and before_restart["nextOrderEligibleAt"] == before_restart["cooldownUntil"]
            assert client.call(DISCOVERY)["latestComplete"]["id"] == complete
            stop(instance)
            start(instance)
            assert client.call(USAGE)["cooldownUntil"] == before_restart["cooldownUntil"]
            denied = collect(instance, throttle_port)
            assert (denied["status"], denied["reason"]) == ("deferred", "admission-cooldown")
            assert client.call("marketplace/orders/71001/revisions")["selected"] == original
            assert len(requests) == 1 and client.call(USAGE)["rollingUsed"] == before_restart["rollingUsed"]
        print("Shared Retry-After survived restart without extra HTTP or changed accepted order evidence.", flush=True)
    finally:
        stop(instance)
