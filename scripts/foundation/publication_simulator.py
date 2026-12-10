"""Loopback-only fictional marketplace for outgoing publication exercises."""

import argparse
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import json
import re
from threading import Event, Lock
from uuid import uuid4

from inventory_simulator import PATH
from order_simulator import LIST_PATHS


class PublicationStore:
    def __init__(self):
        self.lock = Lock()
        self.lots = {}
        self.orders = {False: [], True: []}
        self.shipping_orders = {}
        self.shipping_documents = {}
        self.requests = []
        self.next_id = 41601
        self.store_id = str(uuid4())
        self.received_writes = self.pending_writes = 0
        self.fault = None
        self.entered = Event()
        self.release = Event()
        self.read_failure = False
        self.next_index_status = None
        self.index_available = True
        self.index_scopes = ["Y", "S", "B", "C", "N", "R"]

    def inject(self, fault):
        with self.lock:
            self.fault = fault
            self.entered.clear()
            self.release.clear()

    @staticmethod
    def result(code, data=None):
        return code, {"meta": {"code": code, "message": "Fictional simulator result"}, "data": data}

    def set_shipping_documents(self, header, items):
        order_id = header["data"]["order_id"]
        with self.lock:
            data = deepcopy(header["data"])
            data["shipping"]["tracking_no"] = self.shipping_orders.get(order_id, {}).get("shipping", {}).get("tracking_no", "")
            self.shipping_orders[order_id] = data
            self.shipping_documents[order_id] = (deepcopy(header["meta"]), deepcopy(items))

    def order_token(self, order_id):
        if order_id not in self.shipping_documents:
            return None
        serialized = json.dumps([self.shipping_orders[order_id],self.shipping_documents[order_id]],sort_keys=True,separators=(",",":"))
        return hashlib.sha256(serialized.encode()).hexdigest()

    def read(self, path):
        if path == "/api/store/v1/simulator/checkpoint":
            return self.result(200, {"storeId": self.store_id, "receivedWrites": self.received_writes,
                                     "pendingWrites": self.pending_writes})
        for filed, endpoint in LIST_PATHS.items():
            if path == endpoint:
                return self.result(200, deepcopy(self.orders[filed]))
        order_match = re.fullmatch(r"/api/store/v1/orders/([1-9][0-9]{0,18})(/items)?", path)
        if order_match:
            order_id = int(order_match[1])
            if order_id not in self.shipping_documents:
                return self.result(404)
            meta,items = self.shipping_documents[order_id]
            document = deepcopy(items) if order_match[2] else {"meta":dict(meta),"data":deepcopy(self.shipping_orders[order_id])}
            document["meta"]["simulator_order_token"] = self.order_token(order_id)
            return 200,document
        if path == PATH:
            if self.next_index_status is not None:
                status, self.next_index_status = self.next_index_status, None
                return self.result(status)
            if not self.index_available:
                return self.result(503)
            status, document = self.result(200, [deepcopy(lot) for lot in self.lots.values()])
            document["meta"].update(inventory_count=len(self.lots), inventory_scopes=list(self.index_scopes), simulator_id=self.store_id)
            return status, document
        if (identity := re.fullmatch(re.escape(PATH) + r"/([1-9][0-9]{0,18})", path)) is not None:
            key = int(identity[1])
            lot = self.lots.get(key)
            status, document = self.result(200 if lot is not None else 404, deepcopy(lot))
            document["meta"]["inventory_id"] = key
            return status, document
        if path in (f"{PATH}?status=Y", f"{PATH}?status=S"):
            scope = path[-1]
            if scope == "S" and self.read_failure:
                return self.result(503)
            return self.result(200, [deepcopy(lot) for lot in self.lots.values() if lot["provider_scope"] == scope])
        return self.result(404)

    def handle(self, method, path, body, peer, expected_store=None, if_match=None):
        with self.lock:
            self.requests.append((method, path, deepcopy(body), peer))
            if method == "GET":
                if expected_store is not None and expected_store != self.store_id:
                    return self.result(412)
                status, document = self.read(path)
                document["meta"]["simulator_id"] = self.store_id
                return status, document
            if self.fault == "replace-before-send":
                self.store_id, self.fault = str(uuid4()), None
            if expected_store != self.store_id:
                return self.result(412)
            self.received_writes += 1
            self.pending_writes += 1
            fault, self.fault = self.fault, None
        try:
            if fault == "reject":
                return self.result(422)
            if fault == "throttle":
                return self.result(429)
            if fault in ("delay", "delay-sale", "delay-consolidate"):
                self.entered.set()
                if not self.release.wait(90):
                    return self.result(503)
                fault = fault.removeprefix("delay-")
            with self.lock:
                try:
                    order = re.fullmatch(r"/api/store/v1/orders/([1-9][0-9]{0,18})(/status)?", path)
                    if order:
                        token = self.order_token(int(order[1]))
                        if token is None or if_match != '"' + token + '"' or expected_store != self.store_id:
                            return self.result(412)
                    reply = self.write(method, path, body, fault)
                except (KeyError, ValueError, TypeError):
                    return self.result(422)
                if fault == "drop":
                    return None
                if fault == "partial":
                    self.read_failure = True
                if fault == "replace-after-apply":
                    self.store_id = str(uuid4())
                    self.orders[False] = [{"order_id": 71991}]
                if fault == "unknown-id":
                    return self.result(reply[0], {})
                return reply
        finally:
            with self.lock:
                self.pending_writes -= 1

    def write(self, method, path, body, fault):
        order_match = re.fullmatch(r"/api/store/v1/orders/([1-9][0-9]{0,18})(/status)?", path)
        if method == "PUT" and order_match:
            order = self.shipping_orders.get(int(order_match[1]))
            if order is None:
                return self.result(404)
            if order_match[2]:
                if body != {"field": "status", "value": "SHIPPED"} or order["status"] not in ("PAID", "PACKED"):
                    return self.result(422)
                order["status"] = "SHIPPED"
                return self.result(200, {})
            if set(body) != {"shipping"} or set(body["shipping"]) != {"tracking_no"}:
                return self.result(422)
            number = body["shipping"]["tracking_no"]
            if not isinstance(number, str) or not number.strip():
                return self.result(422)
            if order["shipping"].get("tracking_no") not in (None, "", number):
                return self.result(409)
            order["shipping"]["tracking_no"] = number
            return self.result(200, deepcopy(order))
        matched = re.fullmatch(re.escape(PATH) + r"/([1-9][0-9]{0,18})", path)
        if method == "POST" and path == PATH:
            if fault == "consolidate" and (found := next((lot for lot in self.lots.values()
                                                          if lot["item"] == body["item"]), None)) is not None:
                found["quantity"] += body["quantity"]
                return self.result(201, deepcopy(found))
            key = self.next_id
            self.next_id += 1
            self.lots[key] = {**deepcopy(body), "inventory_id": key,
                              "provider_scope": "S" if body["is_stock_room"] else "Y"}
            return self.result(201, deepcopy(self.lots[key]))
        if matched is None or (key := int(matched[1])) not in self.lots:
            return self.result(404)
        if method == "DELETE":
            del self.lots[key]
            return 204, None
        if method != "PUT":
            return self.result(405)
        current = self.lots[key]
        changed = deepcopy(body)
        if "quantity" in changed:
            delta = changed["quantity"]
            if not isinstance(delta, str) or re.fullmatch(r"[+-][1-9][0-9]*", delta) is None:
                return self.result(422)
            changed["quantity"] = current["quantity"] + int(delta) - int(fault == "sale")
            if changed["quantity"] < 0:
                return self.result(422)
        if fault == "manual-edit":
            changed["remarks"] = "Independent private edit"
        if "is_stock_room" in changed:
            changed["provider_scope"] = "S" if changed["is_stock_room"] else "Y"
        current.update(changed)
        return self.result(200, deepcopy(current))


def server_for(store, port):
    class Handler(BaseHTTPRequestHandler):
        def reply(self):
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 <= size <= 16384:
                self.send_error(413)
                return
            try:
                body = json.loads(self.rfile.read(size)) if size else None
                result = store.handle(self.command, self.path, body, self.client_address[0], self.headers.get("X-BV-Simulator-Id"), self.headers.get("If-Match"))
            except (ValueError, json.JSONDecodeError):
                result = store.result(422)
            if result is None:
                self.close_connection = True
                return
            status, document = result
            payload = json.dumps(document).encode() if document is not None else b""
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            if status in (429, 503):
                self.send_header("Retry-After", "2")
            self.send_header("Content-Length", str(len(payload)))
            try:
                self.end_headers()
                self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

        do_GET = do_POST = do_PUT = do_DELETE = reply

        def log_message(self, *args):
            pass

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("Choose an unprivileged port.")
    with server_for(PublicationStore(), args.port) as server:
        print(f"Fictional publication simulator on 127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
