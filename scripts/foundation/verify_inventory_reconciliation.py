"""Qualify standalone inventory coverage and targeted reads against the loopback store."""

import json
from time import monotonic, sleep
from uuid import uuid4

from instance import RELEASE, init
from inventory_simulator import PATH
from publication_simulator import PublicationStore
from runtime import start, stop
from verify_market_observations import observe
from verify_publication import operator, simulator


ROUTE = "marketplace/inventory-reconciliation"


class CoverageStore(PublicationStore):
    def __init__(self):
        super().__init__()
        self.mode = None
        for index, scope in enumerate(("Y", "Y", "S", "B", "C", "N", "R"), 1):
            identifier = 41700 + index
            room = {"S": "A", "B": "B", "C": "C"}.get(scope)
            self.lots[identifier] = {
                "inventory_id": identifier, "provider_scope": scope, "item": {"no": "LAB-SCOPE", "type": "SET"},
                "new_or_used": "U", "completeness": "C", "color_id": 0, "quantity": 2 if scope == "Y" else index,
                "description": "Fictional scope set", "remarks": "Private simulator annotation", "unit_price": "8.2500",
                "bulk": 1, "is_retain": scope == "N", "is_stock_room": room is not None, "stock_room_id": room,
                "tiers": [], "includes_box": True, "includes_instructions": False,
            }

    def read(self, path):
        code, envelope = super().read(path)
        if path == PATH and self.mode == "missing_scope":
            envelope["meta"]["inventory_scopes"].remove("R")
        elif path == PATH and self.mode == "wrong_count":
            envelope["meta"]["inventory_count"] += 1
        elif path == PATH and self.mode == "duplicate":
            envelope["data"].append(envelope["data"][0])
            envelope["meta"]["inventory_count"] += 1
        elif path == PATH + "?status=S" and self.mode == "mismatch":
            envelope["data"] = []
        elif path.startswith(PATH + "/") and self.mode == "target_duplicate":
            envelope["data"] = [envelope["data"], envelope["data"]]
        elif path.startswith(PATH + "/") and self.mode == "unverified_404":
            del envelope["meta"]["inventory_id"]
        return code, envelope


def submit(client, inventory_id=None):
    command = {"commandId": str(uuid4()), "inventoryId": inventory_id}
    first = client.call(ROUTE, "POST", command)
    assert first["id"] == command["commandId"] and first["inventoryId"] == inventory_id
    assert client.call(ROUTE, "POST", command)["id"] == first["id"]
    client.call(ROUTE, "POST", {**command, "inventoryId": "99999"}, expected=409)
    return first["id"]


def detail(client, request):
    return client.call(f"{ROUTE}/{request}")


def collect(instance, port, client, inventory_id=None):
    request = submit(client, inventory_id)
    result = json.loads(operator(instance, "collect-inventory-reconciliation", "--simulator-port", str(port)))
    assert result["requestId"] == request, result
    return detail(client, request)


def qualify_inventory_reconciliation(lab, port, browser, *, release=RELEASE, run_tests=None):
    instance = init(lab / "inventory-reconciliation", lab / "reconciliation-keys", port, release=release)
    store = CoverageStore()
    try:
        start(instance)
        anon = browser(instance)
        anon.call(ROUTE, expected=401)
        client = browser(instance)
        client.login((instance.path / "owner-login.txt").read_text().splitlines()[1])
        client.call(ROUTE, "POST", {"commandId": str(uuid4())}, headers={"X-Workspace-Id": str(uuid4())}, expected=409)
        assert json.loads(operator(instance, "status"))["inventoryReconciliation"]["status"] == "disabled"
        assert client.call(ROUTE)["collectorStatus"] == "disabled"
        settings = instance.path / "inventory-reconciliation-simulator.json"
        settings.write_text('{"simulatorPort":"invalid"}', encoding="utf-8")
        assert client.call(ROUTE)["collectorStatus"] == "invalid"
        settings.unlink()
        with simulator(store) as simulator_port:
            old = str(uuid4())
            assert observe(instance, simulator_port, old)["status"] == "complete"
            historical = client.call("marketplace/observations/" + old)
            assert {lot["scope"] for lot in historical["lots"]} == {"Y", "S"}
            start_at = len(store.requests)
            sweep = submit(client)
            assert detail(client, sweep)["attempt"]["status"] == "queued"
            assert len(store.requests) == start_at
            operator(instance, "configure-inventory-reconciliation", "--simulator-port", str(simulator_port))
            assert client.call(ROUTE)["collectorStatus"] == "enabled"
            deadline = monotonic() + 30
            while True:
                full = detail(client, sweep)
                if full["attempt"]["status"] == "complete":
                    break
                assert full["attempt"]["status"] in {"queued", "running"} and monotonic() < deadline, full["attempt"]
                sleep(0.2)
            operator(instance, "disable-inventory-reconciliation")
            assert [(method, path) for method, path, _, _ in store.requests[start_at:]] == [
                ("GET", PATH), ("GET", PATH + "?status=Y"), ("GET", PATH + "?status=S")]
            assert [(s["scope"], s["quantity"], s["lotCount"]) for s in full["scopes"]] == [
                ("Y", 4, 2), ("S", 3, 1), ("B", 4, 1), ("C", 5, 1), ("N", 6, 1), ("R", 7, 1)]
            assert len(full["lots"]) == 7 and all(lot["bindingId"] is None for lot in full["lots"])
            assert "Private simulator annotation" not in json.dumps(full)
            first = client.call(f"{ROUTE}/{sweep}?limit=1")
            remaining = client.call(f"{ROUTE}/{sweep}?after={first['nextAfter']}")
            assert first["lots"] + remaining["lots"] == full["lots"] and remaining["scopes"] == full["scopes"]

            prior = len(store.requests)
            target = collect(instance, simulator_port, client, "41705")
            assert (target["attempt"]["targetStatus"], target["lots"][0]["scope"]) == ("observed", "C")
            assert all(scope["quantity"] is None for scope in target["scopes"])
            missing = collect(instance, simulator_port, client, "41799")
            assert missing["attempt"]["targetStatus"] == "missing" and missing["lots"] == []
            assert [path for _, path, _, _ in store.requests[prior:]] == [PATH + "/41705", PATH + "/41799"]

            for mode in ("target_duplicate", "unverified_404"):
                store.mode = mode
                rejected = collect(instance, simulator_port, client, "41705" if mode == "target_duplicate" else "41799")
                assert rejected["attempt"]["targetStatus"] == "unknown" and rejected["lots"] == []
            for mode in ("missing_scope", "wrong_count", "duplicate", "mismatch"):
                store.mode = mode
                rejected = collect(instance, simulator_port, client)
                assert rejected["attempt"]["status"] == "partial" and rejected["attempt"]["reason"]
                assert all(scope["quantity"] is None and scope["lotCount"] is None for scope in rejected["scopes"])
                assert client.call(ROUTE)["latestComplete"]["id"] == sweep
            assert client.call("marketplace/observations/" + old) == historical

            interrupted = submit(client, "41705")
            instance.sql(f"INSERT INTO brickvault.sim_inventory_reconciliation_starts(request_id) VALUES ('{interrupted}');",
                         role="bv_worker")
            prior = len(store.requests)
            worked = json.loads(operator(instance, "collect-inventory-reconciliation", "--simulator-port", str(simulator_port)))
            assert worked["status"] == "idle" and len(store.requests) == prior
            assert detail(client, interrupted)["attempt"]["status"] == "interrupted"
            if run_tests is not None:
                store.mode = None
                operator(instance, "configure-inventory-reconciliation", "--simulator-port", str(simulator_port))
                try:
                    run_tests(instance, "inventory-reconciliation")
                finally:
                    operator(instance, "disable-inventory-reconciliation")
            assert instance.sql(f"SELECT store_id IS NULL AND restore_generation IS NULL FROM "
                                f"brickvault.sim_inventory_reconciliation_outcomes WHERE request_id='{sweep}';") == "t"
            store.mode = None
            operator(instance, "configure-publication", "--simulator-port", str(simulator_port))
            operator(instance, "disable-publication")
            replacement = CoverageStore()
            with simulator(replacement) as different_port:
                foreign = collect(instance, different_port, client)
                assert foreign["attempt"]["status"] == "partial" and foreign["attempt"]["reason"] == "simulator_identity_unverified"
                assert foreign["lots"] == []
                wrong_target = collect(instance, different_port, client, "41701")
                assert wrong_target["attempt"]["targetStatus"] == "unknown" and wrong_target["lots"] == []
            assert all(method == "GET" and peer == "127.0.0.1" for method, _, _, peer in store.requests)
        assert instance.sql("SELECT count(*) FROM brickvault.sim_publication_intents;") == "0"
        print("Standalone six-scope coverage, targeted evidence, durable interruption and unchanged legacy captures passed.", flush=True)
    finally:
        stop(instance)
