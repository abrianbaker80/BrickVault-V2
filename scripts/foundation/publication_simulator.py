"""Loopback-only fictional marketplace for outgoing publication exercises."""

import argparse
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import json
import re
from threading import Event, Lock
from urllib.parse import parse_qs, unquote, urlsplit
from uuid import uuid4

from inventory_simulator import PATH
from order_simulator import LIST_PATHS


ORDER_WRITE = re.compile(r"/api/store/v1/orders/([1-9][0-9]{0,18})(/status|/drive_thru)?")
TRACKING_COMPONENT = re.compile(r"[^,\x00-\x1f\x7f]{1,150}")
PRICE_GUIDE = re.compile(r"/api/store/v1/items/([a-z_]+)/([^/]+)/price")


class PublicationStore:
    def __init__(self):
        self.lock = Lock()
        self.lots = {}
        self.orders = {False: [], True: []}
        self.shipping_orders = {}
        self.shipping_documents = {}
        self.shipping_readbacks = {}
        self.shipping_wire = []
        self.shipping_faults = {}
        self.price_guides = {}
        self.price_guide_failures = {}
        self.unsettled_shipping = set()
        self.paused_shipping_confirmation = set()
        self.deferred_status_replies = {}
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

    def inject_shipping(self, order_id, action, fault):
        with self.lock:
            self.shipping_faults[(order_id, action)] = fault

    def set_price_guide(self, item_type, item_number, color, guide, condition, currency, **statistics):
        with self.lock:
            self.price_guides[(item_type, item_number, str(color), guide, condition, currency)] = deepcopy(statistics)

    def fail_price_guide_once(self, item_type, item_number, color, guide, condition, currency, status=503):
        with self.lock:
            self.price_guide_failures[(item_type, item_number, str(color), guide, condition, currency)] = status

    def read_price_guide(self, match, query):
        filters = parse_qs(query, keep_blank_values=True)
        names = ("color_id", "guide_type", "new_or_used", "currency_code")
        if set(filters) != set(names) or any(len(filters[name]) != 1 for name in names):
            return self.result(400)
        color, guide, condition, currency = (filters[name][0] for name in names)
        if not re.fullmatch(r"[0-9]+", color) or guide not in ("sold", "stock") or condition not in ("N", "U") or not re.fullmatch(r"[A-Z]{3}", currency):
            return self.result(400)
        item_type, item_number = match[1].upper(), unquote(match[2])
        key = item_type, item_number, color, guide, condition, currency
        if (failure := self.price_guide_failures.pop(key, None)) is not None:
            return self.result(failure)
        statistics = self.price_guides.get(key, {"unit_quantity": 0, "total_quantity": 0})
        return self.result(200, {
            "item": {"no": item_number, "type": item_type},
            "new_or_used": condition,
            "currency_code": currency,
            **deepcopy(statistics),
        })

    def defer_status_reply(self, order_id):
        applied, release = Event(), Event()
        with self.lock:
            if order_id in self.deferred_status_replies:
                raise ValueError("A fictional status reply is already deferred for this order.")
            self.deferred_status_replies[order_id] = (applied, release)
        return applied, release

    def override_shipping_readback(self, order_id, **changes):
        # These fields affect the response only, modelling delayed or incomplete provider reads.
        with self.lock:
            self.shipping_readbacks[order_id] = changes
            if not changes:
                self.unsettled_shipping.discard(order_id)

    def release_shipping_confirmation(self, order_id):
        with self.lock:
            self.paused_shipping_confirmation.discard(order_id)

    @staticmethod
    def result(code, data=None):
        return code, {"meta": {"code": code, "message": "Fictional simulator result"}, "data": data}

    def set_shipping_documents(self, header, items):
        order_id = header["data"]["order_id"]
        with self.lock:
            data = deepcopy(header["data"])
            previous = self.shipping_orders.get(order_id, {})
            data["shipping"]["tracking_no"] = previous.get("shipping", {}).get("tracking_no", data["shipping"].get("tracking_no", ""))
            data["sent_drive_thru"] = previous.get("sent_drive_thru", data.get("sent_drive_thru", False))
            self.shipping_orders[order_id] = data
            self.shipping_documents[order_id] = (deepcopy(header["meta"]), deepcopy(items))

    def observed_shipping_order(self, order_id):
        data = deepcopy(self.shipping_orders[order_id])
        changes = self.shipping_readbacks.get(order_id, {})
        if changes.get("tracking_missing"):
            data["shipping"].pop("tracking_no", None)
        elif "tracking_no" in changes:
            data["shipping"]["tracking_no"] = changes["tracking_no"]
        if "sent_drive_thru" in changes:
            if changes["sent_drive_thru"] is None:
                data.pop("sent_drive_thru", None)
            else:
                data["sent_drive_thru"] = changes["sent_drive_thru"]
        return data

    def order_token(self, order_id, observed=None):
        if order_id not in self.shipping_documents:
            return None
        order = self.shipping_orders[order_id] if observed is None else observed
        serialized = json.dumps([order, self.shipping_documents[order_id]], sort_keys=True, separators=(",",":"))
        return hashlib.sha256(serialized.encode()).hexdigest()

    def read(self, path):
        target = urlsplit(path)
        if (price := PRICE_GUIDE.fullmatch(target.path)) is not None:
            return self.read_price_guide(price, target.query)
        if path == "/api/store/v1/simulator/checkpoint":
            return self.result(200, {"storeId": self.store_id, "receivedWrites": self.received_writes,
                                     "pendingWrites": self.pending_writes + len(self.unsettled_shipping)})
        for filed, endpoint in LIST_PATHS.items():
            if path == endpoint:
                return self.result(200, deepcopy(self.orders[filed]))
        order_match = re.fullmatch(r"/api/store/v1/orders/([1-9][0-9]{0,18})(/items)?", path)
        if order_match:
            order_id = int(order_match[1])
            if order_id not in self.shipping_documents:
                return self.result(404)
            meta,items = self.shipping_documents[order_id]
            order = self.observed_shipping_order(order_id)
            document = deepcopy(items) if order_match[2] else {"meta":dict(meta),"data":order}
            # Both reads name the same observed snapshot; compare writes against independently
            # authoritative state, so a stale false marker cannot fence a second notification.
            document["meta"]["simulator_order_token"] = self.order_token(order_id, order)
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

    def handle(self, method, path, body, peer, expected_store=None, if_match=None, *, body_present=False):
        order = ORDER_WRITE.fullmatch(path)
        if order is not None:
            # Record what the client received (including missing headers) separately from the
            # authoritative store and from the generic request list used by inventory tests.
            order_id = int(order[1])
            action = "read" if method == "GET" and order[2] is None else {
                None: "tracking", "/status": "status", "/drive_thru": "drive-thru"
            }[order[2]]
            with self.lock:
                record = {"orderId": order_id, "method": method, "path": path, "action": action,
                          "body": deepcopy(body), "bodyPresent": body_present, "ifMatch": bool(if_match)}
                self.shipping_wire.append(record)
            result = self._handle(method, path, body, peer, expected_store, if_match, order_id, action, body_present)
            with self.lock:
                record["httpStatus"] = result[0] if result else None
                record["metaCode"] = result[1]["meta"]["code"] if result and result[1] else None
                if action == "read" and result and result[0] == 200:
                    observed = result[1]["data"]
                    record.update(orderStatus=observed.get("status"), tracking=observed["shipping"].get("tracking_no"),
                                  sentDriveThru=observed.get("sent_drive_thru"))
            return result
        return self._handle(method, path, body, peer, expected_store, if_match, None, None, body_present)

    def _handle(self, method, path, body, peer, expected_store, if_match, order_id, action, body_present):
        with self.lock:
            self.requests.append((method, path, deepcopy(body), peer))
            if method == "GET":
                if expected_store is not None and expected_store != self.store_id:
                    return self.result(412)
                if expected_store is not None and order_id in self.paused_shipping_confirmation:
                    # Withhold this confirmation without signalling a store-wide maintenance window.
                    return self.result(404)
                status, document = self.read(path)
                document["meta"]["simulator_id"] = self.store_id
                return status, document
            if self.fault == "replace-before-send":
                self.store_id, self.fault = str(uuid4()), None
            if expected_store != self.store_id:
                return self.result(412)
            self.received_writes += 1
            self.pending_writes += 1
            fault = self.shipping_faults.pop((order_id, action), None)
            if fault is None:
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
                    if order_id is not None:
                        token = self.order_token(order_id)
                        if token is None or if_match != '"' + token + '"' or expected_store != self.store_id:
                            return self.result(412)
                    if action == "drive-thru" and body_present:
                        return self.result(422)
                    reply = self.write(method, path, body, fault)
                except (KeyError, ValueError, TypeError):
                    return self.result(422)
                if fault in ("drop", "drop-drive-thru-with-stale-readback", "drop-status-and-hold-confirmation"):
                    if fault == "drop-status-and-hold-confirmation" and reply[0] == 200:
                        self.paused_shipping_confirmation.add(order_id)
                    if fault == "drop-drive-thru-with-stale-readback" and reply[0] == 200:
                        self.shipping_readbacks[order_id] = {"sent_drive_thru": False}
                        self.unsettled_shipping.add(order_id)
                    return None
                if fault == "truncate-tracking-readback" and reply[0] == 200:
                    self.shipping_readbacks[order_id] = {"tracking_no": body["shipping"]["tracking_no"][:-1]}
                if fault == "partial":
                    self.read_failure = True
                if fault == "replace-after-apply":
                    self.store_id = str(uuid4())
                    self.orders[False] = [{"order_id": 71991}]
                if fault == "unknown-id":
                    return self.result(reply[0], {})
                deferred = self.deferred_status_replies.pop(order_id, None) if action == "status" and reply[0] == 200 else None
            if deferred is not None:
                applied, release = deferred
                applied.set()
                if not release.wait(15):
                    return None
            return reply
        finally:
            with self.lock:
                self.pending_writes -= 1

    def write(self, method, path, body, fault):
        order_match = ORDER_WRITE.fullmatch(path)
        if order_match and order_match[2] == "/drive_thru":
            order = self.shipping_orders.get(int(order_match[1]))
            if order is None:
                return self.result(404)
            if method != "POST" or body is not None or order["status"] != "SHIPPED" or not order["shipping"].get("tracking_no"):
                return self.result(422)
            if order.get("sent_drive_thru") is not False:
                return self.result(409)
            order["sent_drive_thru"] = True
            status, document = self.result(200)
            del document["data"]
            return status, document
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
            if not isinstance(number, str):
                return self.result(422)
            numbers = number.split(", ")
            if (any(item.strip() != item or not any(c.isalnum() for c in item)
                    or TRACKING_COMPONENT.fullmatch(item) is None for item in numbers)
                    or len(set(numbers)) != len(numbers)):
                return self.result(422)
            previous = order["shipping"].get("tracking_no") or ""
            if previous and previous != number and not (number.startswith(previous + ", ")
                    and len(numbers) == len(previous.split(", ")) + 1):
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
                result = store.handle(self.command, self.path, body, self.client_address[0],
                                      self.headers.get("X-BV-Simulator-Id"), self.headers.get("If-Match"), body_present=size > 0)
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
