"""Read the fictional volume seller over loopback, independently of the installed collector."""

from collections import Counter
from decimal import Decimal

from backout_market import LIST_PATHS, ORDERS, PATH, SimulatedOrders, _get
from snapshot import encode
from values import integer, require


def _sale(port, summary, filed):
    number = integer(summary["order_id"])
    docs = [_get(port, f"{ORDERS}/{number}{suffix}", None) for suffix in ("", "/items")]
    for doc in docs:
        meta = doc["meta"]
        require(integer(meta.get("simulator_order_id")) == number and integer(meta.get("simulator_batch_count")) == 1)
        require(integer(meta.get("simulator_revision")) == 1)
    header = docs[0]["data"]
    require(encode(summary) == encode(SimulatedOrders.summary(header)))
    batch, = docs[1]["data"]
    line, = batch
    require(header["status"] == "PAID" and integer(header["unique_count"]) == 1)
    require(header["payment"]["status"] == "Received" and integer(header["total_count"]) == integer(line["quantity"]))
    require(header["cost"]["currency_code"] == line["currency_code"] == header["payment"]["currency_code"] == "USD")
    require(Decimal(header["cost"]["subtotal"]) == Decimal(line["unit_price"]) * line["quantity"])
    return dict(header=header, line=line, filed=filed)


def observe(order_port, market_port, store_id):
    orders = []
    for filed, path in LIST_PATHS.items():
        rows = _get(order_port, path, None)["data"]
        require(len(rows) == (31 if filed else 30))
        orders.extend(_sale(order_port, row, filed) for row in rows)
    inventory = _get(market_port, PATH, store_id)
    require(inventory["meta"]["inventory_scopes"] == list("YSBCNR"))
    require(inventory["meta"]["inventory_count"] == len(inventory["data"]) == 60)
    require(encode(inventory["data"]) == encode(_get(market_port, PATH + "?status=Y", store_id)["data"]))
    require(_get(market_port, PATH + "?status=S", store_id)["data"] == [])
    checkpoint = _get(market_port, "/api/store/v1/simulator/checkpoint", store_id)["data"]
    require(checkpoint == dict(storeId=store_id, pendingWrites=0, receivedWrites=0))
    return dict(orders=orders, lots=inventory["data"], checkpoint=checkpoint)


def reconcile(seed, observed, *, edited):
    """Match existing claims individually. A lower seller quantity never edits custody."""
    by_order = {r["order_id"]: r["bl_order_id"] for r in seed["orders"] if r["order_status"] == "paid"}
    originals = {r["bl_order_id"]: r for r in seed["orders"]}
    prior_lines = [r for r in seed["order_items"] if r["order_id"] in by_order]
    lines = {by_order[r["order_id"]]: r for r in prior_lines}
    require(len(by_order) == len(prior_lines) == len(lines) == 60)
    sales = {r["header"]["order_id"]: r for r in observed["orders"]}
    require(len(sales) == len(observed["orders"]) == 61 and sales.keys() == lines.keys() | {80102})
    remote = {integer(r["inventory_id"]): r for r in observed["lots"]}
    require(len(remote) == len(observed["lots"]) == 60)
    original = {r["bl_inventory_id"]: r for r in seed["inventory_items"]}
    demand = Counter()
    for number, sale in sales.items():
        require(sale["filed"] is (number % 2 == 0))
        header = sale["header"]
        require(header.get("sent_drive_thru", False) is False and not header["shipping"].get("tracking_no"))
        cost = header["cost"]
        require(cost.keys() == {"currency_code", "subtotal", "shipping", "grand_total"})
        require(cost["currency_code"] == "USD" and Decimal(cost["shipping"]) == 0)
        require(Decimal(cost["grand_total"]) == Decimal(cost["subtotal"]))
        line = sale["line"]
        key = integer(line["inventory_id"])
        require(key in remote and key in original)
        lot, source = remote[key], original[key]
        require(lot["provider_scope"] == "Y" and not lot["is_stock_room"])
        require(lot["item"]["type"] == line["item"]["type"] == source["item_type"] == "PART")
        require(lot["item"]["no"] == line["item"]["no"] == source["item_no"])
        require(lot["new_or_used"] == line["new_or_used"] == source["condition"])
        require(lot["color_id"] == line["color_id"] == source["color_id"])
        require(Decimal(lot["unit_price"]) == Decimal(line["unit_price"]) == Decimal(source["price_per_unit"]))
        demand[key] += integer(line["quantity"])
        if number in lines:
            prior = originals[number]
            require(Decimal(cost["grand_total"]) == Decimal(prior["total_amount"]))
            require(Decimal(cost["shipping"]) == Decimal(prior["shipping_cost"]))
            require(header["date_ordered"] == header["payment"]["date_paid"] == prior["date_ordered"] + "+00:00")
            require(not prior["drive_thru_sent"] and not prior["shipped_at"] and not prior["packed_at"])
            existing = lines[number]
            require(existing["bl_inventory_id"] == key and existing["inventory_id"] == source["inventory_id"])
            require(existing["quantity_reserved"] == existing["quantity"] == line["quantity"])
            require(Decimal(existing["price_per_unit"]) == Decimal(line["unit_price"]))
        else:
            require(Decimal(cost["grand_total"]) == Decimal("3.75"))
    require(demand.keys() == remote.keys() and sum(demand.values()) == 123)
    differences = {}
    for key, lot in remote.items():
        delta = integer(lot["quantity"], 0) - (original[key]["quantity"] - demand[key])
        if delta:
            differences[str(key)] = delta
    require(differences == ({"90042": -1} if edited else {}))
    return sales[80102], differences
