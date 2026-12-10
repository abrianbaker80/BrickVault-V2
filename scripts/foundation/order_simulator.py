"""Fictional received-order lists served exclusively on loopback."""

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import re
from threading import Lock

from inventory_simulator import (BOXED, DEMAND_LOT, DEMAND_SET, LOOSE, READBACK_LOTS, READBACK_SET,
                                 READBACK_SOLD_LOT, server_for)


ORDERS = "/api/store/v1/orders"
LIST_PATHS = {filed: f"{ORDERS}?direction=in&filed={str(filed).lower()}" for filed in (False, True)}
READBACK_ORDER = 71056


def order_documents(order_id, scenario="baseline"):
    """Return one fictional header and its nested batches as they appeared on separate reads."""
    boxed = {"inventory_id": 41001, "item": {"type": "SET", "no": "LAB-TRAIN"},
             "color_id": 0, "new_or_used": "U", "completeness": "C", "quantity": 1,
             "description": "Original box and printed instructions included", "unit_price": "1.2300",
             "currency_code": "USD"}
    loose = {**boxed, "inventory_id": 41002, "quantity": 2,
             "description": "No box or printed instructions", "unit_price": None}
    brick = {"inventory_id": 41003, "item": {"type": "PART", "no": "LAB-BRICK"},
             "color_id": 5, "new_or_used": "N", "quantity": 4,
             "description": None, "unit_price": "0.0750", "currency_code": "USD"}
    batches = [[boxed], [loose]]
    version = 1
    if scenario == "reordered":
        batches.reverse()
    elif scenario in ("amended", "review"):
        batches = [[brick], [{**boxed, "quantity": 2}]]
        version = 2
    elif scenario == "reversed":
        version = 3
    elif scenario != "baseline":
        raise ValueError("Unknown simulated order contents.")
    meta = {"code": 200, "message": "OK", "simulator_order_id": order_id,
            "simulator_revision": version, "simulator_batch_count": len(batches)}
    header = {"order_id": order_id, "status": "COMPLETED" if order_id == 71002 else "PAID",
              "date_ordered": "2026-01-05T12:00:00Z", "buyer_name": "Fictional private buyer",
              "shipping": {"method": "Sample parcel", "address": {"name": {"full": "Training Recipient"},
                           "full": "42 Example Lane\nFixture Town, ZZ 00000", "country_code": "US"}},
              "payment": {"method": "Training payment", "status": "Received", "currency_code": "USD",
                          "date_paid": "2026-01-05T12:05:00Z"},
              "unique_count": sum(map(len, batches)),
              "total_count": sum(line["quantity"] for batch in batches for line in batch),
              "cost": {"currency_code": "USD", "subtotal": "2.7600" if version == 2 else None,
                       "shipping": "0.0000"}}
    details = {"meta": dict(meta), "data": header}
    items = {"meta": dict(meta), "data": batches}
    if scenario == "review":
        items["data"] = batches[:1]
    return details, items


def store_sale(order_id, ordered_at):
    """Orders 71011/71012 use the buyer-visible terms of the fictional store at sale time."""
    if order_id not in (71011, 71012) or ordered_at.utcoffset() is None:
        raise ValueError("Choose a sample sale and an order time with a UTC offset.")
    header, items = order_documents(order_id, "amended" if order_id == 71011 else "baseline")
    for document in (header, items):
        document["meta"]["simulator_revision"] = 1
    for batch in items["data"]:
        for line in batch:
            if line["inventory_id"] == 41001:
                line["description"] = BOXED
            elif line["inventory_id"] == 41002:
                line.update(description=LOOSE, quantity=1)
    header["data"]["date_ordered"] = ordered_at.astimezone(timezone.utc).isoformat()
    header["data"]["total_count"] = sum(line["quantity"] for batch in items["data"] for line in batch)
    return header, items


def demand_sale(ordered_at, *, quantity=3, revision=1, status="PAID"):
    """A fictional customer order with one stable inventory lot on a single receipt position."""
    if ordered_at.utcoffset() is None or type(quantity) is not int or quantity < 1:
        raise ValueError("Customer sale requires a known date and a positive whole quantity.")
    header, items = order_documents(71049)
    line = items["data"][0][0]
    line.update(inventory_id=DEMAND_LOT, quantity=quantity, description=BOXED, unit_price="19.5000")
    line["item"]["no"] = DEMAND_SET
    items["data"] = [[line]]
    header["data"].update(date_ordered=ordered_at.astimezone(timezone.utc).isoformat(),
                          unique_count=1, total_count=quantity, status=status)
    for doc in (header, items):
        doc["meta"].update(simulator_revision=revision, simulator_batch_count=1)
    return header, items


def set_lot_sale(ordered_at):
    """Buy one box-only set from its specific inventory lot."""
    if ordered_at.utcoffset() is None:
        raise ValueError("Set-lot sale requires an order time with a UTC offset.")
    header, items = order_documents(READBACK_ORDER)
    lot = next(lot for lot in READBACK_LOTS if lot.inventory_id == READBACK_SOLD_LOT)
    line = items["data"][0][0]
    line["item"]["no"] = READBACK_SET
    line.update(inventory_id=lot.inventory_id, quantity=1, description=lot.description, unit_price=lot.unit_price)
    items["data"] = [[line]]
    header["data"].update(date_ordered=ordered_at.astimezone(timezone.utc).isoformat(),
                          unique_count=1, total_count=1)
    header["data"]["cost"]["subtotal"] = lot.unit_price
    for document in (header, items):
        document["meta"]["simulator_batch_count"] = 1
    return header, items


class SimulatedOrders:
    def __init__(self):
        self.filed = {71001: False, 71002: True}
        self.failed = set()
        self.documents = {}
        self.summaries = {}
        self.requests = []
        self.lock = Lock()

    def record(self, order_id, *, filed):
        if type(filed) is not bool or type(order_id) is not int or not 1 <= order_id <= 2**63 - 1:
            raise ValueError("Expected a positive order ID and a filing state.")
        with self.lock:
            self.filed[order_id] = filed

    def set_documents(self, order_id, header, items):
        with self.lock:
            self.documents[order_id] = deepcopy((header, items))
            if header is not None and header.get("data", {}).get("order_id") == order_id:
                self.summaries[order_id] = self.summary(header["data"])

    @staticmethod
    def summary(header):
        return {field: header[field] for field in ("order_id", "status", "buyer_name", "total_count", "unique_count")}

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
                    self.summaries.get(order_id) or self.summary(order_documents(order_id)[0]["data"])
                    for order_id, current in self.filed.items() if current == filed
                ]
                return 200, {"meta": {"code": 200, "message": "OK"}, "data": data}
            match = re.fullmatch(re.escape(ORDERS) + r"/([1-9][0-9]{0,18})(/items)?", path)
            if match and int(match[1]) in self.filed:
                order_id = int(match[1])
                documents = self.documents.get(order_id) or order_documents(order_id)
                document = documents[bool(match[2])]
                if document is None:
                    return 503, {"meta": {"code": 503, "message": "SERVICE_UNAVAILABLE"}}
                return 200, deepcopy(document)
            return 404, {"meta": {"code": 404, "message": "RESOURCE_NOT_FOUND"}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--scenario", choices=("baseline", "interrupted", "catch-up"), default="baseline")
    parser.add_argument("--contents", choices=("baseline", "reordered", "amended", "review", "reversed"),
                        default="baseline", help="Order 71001 detail and item responses.")
    parser.add_argument("--sale-at", type=datetime.fromisoformat,
                        help="Also list fictional orders 71011 and 71012 with this offset-aware order time.")
    parser.add_argument("--demand-sale-at", type=datetime.fromisoformat,
                        help="Also list fictional customer order 71049 at this offset-aware time.")
    parser.add_argument("--set-lot-sale-at", type=datetime.fromisoformat,
                        help="Also list fictional order 71056 for one unit from set lot 41563.")
    args = parser.parse_args()
    if args.demand_sale_at is not None and args.demand_sale_at.utcoffset() is None:
        parser.error("Choose a customer sale time with a UTC offset.")
    if args.sale_at is not None and args.sale_at.utcoffset() is None:
        parser.error("--sale-at requires a timestamp with a UTC offset")
    if args.set_lot_sale_at is not None and args.set_lot_sale_at.utcoffset() is None:
        parser.error("--set-lot-sale-at requires a timestamp with a UTC offset")
    if not 1024 <= args.port <= 65535:
        parser.error("Choose an unprivileged port.")
    store = SimulatedOrders()
    store.set_documents(71001, *order_documents(71001, args.contents))
    if args.sale_at is not None:
        for order_id in (71011, 71012):
            store.record(order_id, filed=False)
            store.set_documents(order_id, *store_sale(order_id, args.sale_at))
    if args.demand_sale_at is not None:
        store.record(71049, filed=False)
        store.set_documents(71049, *demand_sale(args.demand_sale_at))
    if args.set_lot_sale_at is not None:
        store.record(READBACK_ORDER, filed=False)
        store.set_documents(READBACK_ORDER, *set_lot_sale(args.set_lot_sale_at))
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
