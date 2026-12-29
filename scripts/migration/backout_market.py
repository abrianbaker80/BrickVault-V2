"""Read only the two fixed, fictional outage scenarios over loopback."""

from decimal import Decimal
from http.client import HTTPConnection
import re

from inventory_simulator import PATH, READBACK_LOTS, READBACK_SOLD_LOT
from order_simulator import LIST_PATHS, ORDERS, READBACK_ORDER, SimulatedOrders, set_lot_sale
from snapshot import decode, encode
from values import require


LATER_ORDER = READBACK_ORDER + 1


def sale(ordered_at, order_id=READBACK_ORDER, *, amended=False):
    """The example buyer pays the exact subtotal, with no tax, fees or shipping."""
    header, items = set_lot_sale(ordered_at)
    for doc in (header, items):
        doc["meta"].update(simulator_order_id=order_id, simulator_revision=2 if amended else 1)
    data = header["data"]
    data["order_id"] = order_id
    data["payment"]["date_paid"] = data["date_ordered"]
    line = items["data"][0][0]
    data["total_count"] = line["quantity"] = 2 if amended else 1
    total = Decimal(line["unit_price"]) * line["quantity"]
    data["cost"].update(subtotal=str(total), grand_total=str(total))
    return header, items


def _get(port, path, store_id):
    connection = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        require(response.status == 200)
        doc = decode(response.read())
        require(doc["meta"]["code"] == 200 and doc["meta"].get("simulator_id") == store_id)
        return doc
    finally:
        connection.close()


def _order(port, store_id, summary, when, tracking):
    order_id = summary["order_id"]
    path = f"{ORDERS}/{order_id}"
    header, items = (_get(port, path + suffix, store_id) for suffix in ("", "/items"))
    data = header["data"]
    require(encode(summary) == encode(SimulatedOrders.summary(data)))
    token = header["meta"].get("simulator_order_token")
    if store_id:
        require(isinstance(token, str) and re.fullmatch("[0-9a-f]{64}", token))
    for doc in (header, items):
        meta = doc["meta"]
        require(meta["simulator_order_id"] == order_id and meta["simulator_batch_count"] == 1)
        require(meta["simulator_revision"] == (3 if tracking else 1))
        require(meta.get("simulator_order_token") == token)
    # An order status alone must never imply physical handoff. Match all terms,
    # including the original payment, amended line, variant and parcel evidence.
    expected, lines = sale(when, order_id, amended=bool(tracking))
    if store_id:
        expected["data"]["shipping"]["tracking_no"] = tracking or ""
        expected["data"]["sent_drive_thru"] = bool(tracking)
    if tracking:
        expected["data"]["status"] = "SHIPPED"
    require(encode(data) == encode(expected["data"]) and encode(items["data"]) == encode(lines["data"]))
    return dict(order=data, line=items["data"][0][0], revision=header["meta"]["simulator_revision"], token=token)


def observe(order_port, market_port, store_id, initial_lots, ordered_at, *, later_at=None, tracking=None):
    """Demand fresh coverage of both order scopes and all inventory, including empty scopes."""
    require(bool(tracking) == (later_at is not None))
    require((order_port == market_port) == bool(tracking))
    store = store_id if tracking else None
    orders = []
    for filed in (False, True):
        rows = _get(order_port, LIST_PATHS[filed], store)["data"]
        expected = ([READBACK_ORDER] if filed else [LATER_ORDER]) if tracking else ([] if filed else [READBACK_ORDER])
        require([row["order_id"] for row in rows] == expected)
        for row in rows:
            when = later_at if row["order_id"] == LATER_ORDER else ordered_at
            orders.append(_order(order_port, store, row, when, tracking if filed else None))
    index = _get(market_port, PATH, store_id)
    require(index["meta"]["inventory_scopes"] == list("YSBCNR"))
    require(index["meta"]["inventory_count"] == len(index["data"]) == len(READBACK_LOTS))
    require(encode(index["data"]) == encode(_get(market_port, PATH + "?status=Y", store_id)["data"]))
    require(_get(market_port, PATH + "?status=S", store_id)["data"] == [])
    lots = {lot["inventory_id"]: lot for lot in index["data"]}
    expected_lots = {key: dict(value) for key, value in initial_lots.items()}
    expected_lots[READBACK_SOLD_LOT]["quantity"] -= sum(r["line"]["quantity"] for r in orders)
    require(encode(lots) == encode(expected_lots))
    checkpoint = _get(market_port, "/api/store/v1/simulator/checkpoint", store_id)["data"]
    require(checkpoint == dict(storeId=store_id, pendingWrites=0, receivedWrites=3 if tracking else 0))
    return dict(checkpoint=checkpoint, orders=sorted(orders, key=lambda r: r["order"]["order_id"]),
                inventory=index["data"])
