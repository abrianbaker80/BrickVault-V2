"""A fictional BrickLink store for the M4 inventory observation workflow."""

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from threading import Lock, Thread


BOXED = "Used set with original box and printed manual."
LOOSE = "Used set without box or printed manual."
SCOPES = {"Y": (41001, BOXED), "S": (41002, LOOSE)}
PATH = "/api/store/v1/inventories"
DEMAND_LOT = 41491
DEMAND_SET = "LAB-TRAIN-49"
READBACK_SET = "LAB-READBACK-56"
READBACK_NAME = "Fictional readback train"


@dataclass(frozen=True)
class ReadbackLot:
    inventory_id: int
    includes_box: bool
    includes_instructions: bool
    quantity: int
    unit_price: str
    description: str


READBACK_LOTS = (
    ReadbackLot(41561, True, True, 2, "49.5000", BOXED),
    ReadbackLot(41562, False, False, 3, "29.5000", LOOSE),
    ReadbackLot(41563, True, False, 4, "39.5000", "Original box included. Printed instructions missing."),
    ReadbackLot(41564, False, True, 5, "34.5000", "Printed instructions included. Original box missing."),
)
READBACK_STATES = ("baseline", "sale", "description-drift", "consolidation", "incomplete")
READBACK_SOLD_LOT = 41563
READBACK_MISSING_LOT = 41564
READBACK_DRIFT = "Used set. Original box and printed instructions included."


def provider_lot(lot_id, item_number, name, description, quantity, unit_price, scope):
    lot = {
        "inventory_id": lot_id,
        "item": {"type": "SET", "no": item_number, "name": name, "category_id": 1},
        "color_id": 0, "new_or_used": "U", "completeness": "C",
        "description": description, "remarks": "Private simulator shelf note",
        "quantity": quantity, "unit_price": unit_price, "bulk": 1,
        "is_retain": False, "is_stock_room": scope == "S",
    }
    if scope == "S":
        lot["stock_room_id"] = "A"
    return lot


class SimulatedStore:
    def __init__(self, *, demand_lot=False, set_lot_readback=None):
        if set_lot_readback is not None and (set_lot_readback not in READBACK_STATES or demand_lot):
            raise ValueError("Choose a valid set-lot readback state by itself.")
        self.demand_lot = demand_lot
        self.readback_state = set_lot_readback
        self.quantities = {"Y": 3, "S": 2}
        self.unavailable = set()
        self.requests = []
        self.lock = Lock()

    def set_readback_state(self, state):
        if self.readback_state is None or state not in READBACK_STATES:
            raise ValueError("Choose a state for the set-lot readback fixture.")
        with self.lock:
            self.readback_state = state

    def readback_lots(self):
        consolidated = self.readback_state in ("consolidation", "incomplete")
        merged_quantity = next(lot.quantity for lot in READBACK_LOTS if lot.inventory_id == READBACK_MISSING_LOT)
        lots = []
        for lot in READBACK_LOTS:
            if consolidated and lot.inventory_id == READBACK_MISSING_LOT:
                continue
            quantity, description = lot.quantity, lot.description
            if lot.inventory_id == READBACK_SOLD_LOT:
                if self.readback_state != "baseline":
                    quantity -= 1
                if self.readback_state in ("description-drift", "consolidation", "incomplete"):
                    description = READBACK_DRIFT
                if consolidated:
                    quantity += merged_quantity
            lots.append(provider_lot(lot.inventory_id, READBACK_SET, READBACK_NAME, description, quantity, lot.unit_price, "Y"))
        return lots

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
                if scope in self.unavailable or (scope == "S" and self.readback_state == "incomplete"):
                    return 503, {"meta": {"code": 503, "message": "SERVICE_UNAVAILABLE"}}
                if self.readback_state is not None:
                    lots = self.readback_lots() if scope == "Y" else []
                else:
                    lots = [provider_lot(lot_id, "LAB-TRAIN", "Fictional train", description,
                                         self.quantities[scope], "19.5000", scope)]
                    if self.demand_lot and scope == "Y":
                        lots.append(provider_lot(DEMAND_LOT, DEMAND_SET, "Fictional reservation train",
                                                 description, 2, "19.5000", scope))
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
    parser.add_argument("--available-quantity", type=int, help="Set the available quantity in the default fixture.")
    parser.add_argument("--stockroom-unavailable", action="store_true")
    parser.add_argument("--demand-lot", action="store_true", help="Include the fictional customer-reservation lot.")
    parser.add_argument("--set-lot-readback", choices=READBACK_STATES,
                        help="Serve one stage of the fictional four-lot set readback.")
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535 or (args.available_quantity is not None and args.available_quantity < 0):
        parser.error("Choose an unprivileged port and a nonnegative quantity.")
    if args.set_lot_readback and (args.demand_lot or args.available_quantity is not None or args.stockroom_unavailable):
        parser.error("The set-lot readback fixture defines its own quantities and scope availability.")
    store = SimulatedStore(demand_lot=args.demand_lot, set_lot_readback=args.set_lot_readback)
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
