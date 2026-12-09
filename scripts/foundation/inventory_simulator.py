"""A fictional BrickLink store for the M4 inventory observation workflow."""

import argparse
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from threading import Lock, Thread


BOXED = "Used set with original box and printed manual."
LOOSE = "Used set without box or printed manual."
SCOPES = {"Y": (41001, BOXED), "S": (41002, LOOSE)}
PATH = "/api/store/v1/inventories"
DEMAND_LOT = 41491
DEMAND_SET = "LAB-TRAIN-49"


class SimulatedStore:
    def __init__(self, *, demand_lot=False):
        self.demand_lot = demand_lot
        self.quantities = {"Y": 3, "S": 2}
        self.unavailable = set()
        self.requests = []
        self.lock = Lock()

    def change(self, scope, *, quantity=None, available=True):
        if scope not in SCOPES or (quantity is not None and (type(quantity) is not int or quantity < 0)):
            raise ValueError("Unknown inventory scope or invalid quantity.")
        with self.lock:
            if quantity is not None:
                self.quantities[scope] = quantity
            if available:
                self.unavailable.discard(scope)
            else:
                self.unavailable.add(scope)

    def read(self, method, path, peer):
        with self.lock:
            self.requests.append((method, path, peer))
            if method != "GET":
                return 405, {"meta": {"code": 405, "message": "METHOD_NOT_ALLOWED"}}
            for scope, (lot_id, description) in SCOPES.items():
                if path != f"{PATH}?status={scope}":
                    continue
                if scope in self.unavailable:
                    return 503, {"meta": {"code": 503, "message": "SERVICE_UNAVAILABLE"}}
                lot = {
                    "inventory_id": lot_id,
                    "item": {"type": "SET", "no": "LAB-TRAIN", "name": "Fictional train", "category_id": 1},
                    "color_id": 0, "new_or_used": "U", "completeness": "C",
                    "description": description, "remarks": "Private simulator shelf note",
                    "quantity": self.quantities[scope], "unit_price": "19.5000", "bulk": 1,
                    "is_retain": False, "is_stock_room": scope == "S",
                }
                if scope == "S":
                    lot["stock_room_id"] = "A"
                lots = [lot]
                if self.demand_lot and scope == "Y":
                    lots.append({**lot, "inventory_id": DEMAND_LOT,
                                 "item": {**lot["item"], "no": DEMAND_SET, "name": "Fictional reservation train"},
                                 "quantity": 2})
                return 200, {"meta": {"code": 200, "message": "OK", "description": "OK"}, "data": lots}
            return 404, {"meta": {"code": 404, "message": "RESOURCE_NOT_FOUND"}}


def server_for(store, port):
    class Handler(BaseHTTPRequestHandler):
        def reply(self):
            status, document = store.read(self.command, self.path, self.client_address[0])
            payload = json.dumps(document).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            try:
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                # A collector can stop after requesting a scope and before reading its response.
                pass

        do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = do_HEAD = reply

        def log_message(self, *args):
            pass

    return HTTPServer(("127.0.0.1", port), Handler)


@contextmanager
def running_simulator(store):
    with server_for(store, 0) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            thread.join()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--available-quantity", type=int, default=3)
    parser.add_argument("--stockroom-unavailable", action="store_true")
    parser.add_argument("--demand-lot", action="store_true", help="Include the fictional customer-reservation lot.")
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535 or args.available_quantity < 0:
        parser.error("Choose an unprivileged port and a nonnegative quantity.")
    store = SimulatedStore(demand_lot=args.demand_lot)
    store.change("Y", quantity=args.available_quantity)
    store.change("S", available=not args.stockroom_unavailable)
    with server_for(store, args.port) as server:
        print(f"Fictional inventory available on 127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            return


if __name__ == "__main__":
    main()
