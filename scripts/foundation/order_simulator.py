"""Fictional received-order lists served exclusively on loopback."""

import argparse
from threading import Lock

from inventory_simulator import server_for


ORDERS = "/api/store/v1/orders"
LIST_PATHS = {filed: f"{ORDERS}?direction=in&filed={str(filed).lower()}" for filed in (False, True)}


class SimulatedOrders:
    def __init__(self):
        self.filed = {71001: False, 71002: True}
        self.failed = set()
        self.requests = []
        self.lock = Lock()

    def record(self, order_id, *, filed):
        if type(filed) is not bool or type(order_id) is not int or not 1 <= order_id <= 2**63 - 1:
            raise ValueError("Expected a positive order ID and a filing state.")
        with self.lock:
            self.filed[order_id] = filed

    def set_available(self, *, filed, available):
        with self.lock:
            if available:
                self.failed.discard(filed)
            else:
                self.failed.add(filed)

    def read(self, method, path, peer):
        with self.lock:
            self.requests.append((method, path, peer))
            if method != "GET":
                return 405, {"meta": {"code": 405, "message": "METHOD_NOT_ALLOWED"}}
            for filed, scope_path in LIST_PATHS.items():
                if path != scope_path:
                    continue
                if filed in self.failed:
                    return 503, {"meta": {"code": 503, "message": "SERVICE_UNAVAILABLE"}}
                data = [
                    {"order_id": order_id, "status": "COMPLETED" if order_id == 71002 else "PAID",
                     "buyer_name": "Fictional private buyer", "total_count": 3, "unique_count": 2}
                    for order_id, current in self.filed.items() if current == filed
                ]
                return 200, {"meta": {"code": 200, "message": "OK"}, "data": data}
            return 404, {"meta": {"code": 404, "message": "RESOURCE_NOT_FOUND"}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--scenario", choices=("baseline", "interrupted", "catch-up"), default="baseline")
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("Choose an unprivileged port.")
    store = SimulatedOrders()
    if args.scenario != "baseline":
        store.record(71001, filed=True)
        store.record(71003, filed=False)
        store.record(71004, filed=True)
    if args.scenario == "interrupted":
        store.set_available(filed=True, available=False)
    with server_for(store, args.port) as server:
        print(f"Fictional received orders on 127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            return


if __name__ == "__main__":
    main()
