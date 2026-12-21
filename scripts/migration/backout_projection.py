"""Build and re-import a small fictional V1-shaped recovery target. No V1 adapter."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import backout_target
from backout_market import LATER_ORDER
from backout_shipment import verify_shipment
from controls import source_controls
from delta import compare_snapshots
from examples import example, uid
from inventory_simulator import READBACK_LOTS, READBACK_SET, READBACK_SOLD_LOT
from opening import opening_plan, receipt
from order_simulator import READBACK_ORDER
from snapshot import FIELDS, digest, encode
from values import integer, require, stamp
from verify_postgres import expect_rejection


def _add(tables, name, *values):
    tables[name].append(dict(zip(FIELDS[name], values, strict=True)))


def seed_rows():
    tables = {name: [] for name in FIELDS}
    _add(tables, "sets", 1, READBACK_SET)
    for n, lot in enumerate(READBACK_LOTS, 1):
        _add(tables, "locations", n, f"READBACK-{lot.inventory_id}", None, False)
        # No per-unit rounding of V2 cost into legacy columns. Retain the exact
        # receipt layer, parcel cost and remaining balance with the projection.
        _add(tables, "inventory_items", 10+n, None, None, "SET", READBACK_SET, "U", "C",
             lot.includes_box, lot.includes_instructions, lot.quantity, n, None, lot.unit_price,
             None, "USD", "manual", lot.inventory_id, "2026-01-01T00:00:00")
        _add(tables, "inventory_locations", 20+n, 10+n, n, lot.quantity, True)
    return tables


def _instant(value):
    return datetime.fromisoformat(stamp(value, aware=True))


def capture_time(micros):
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    return (epoch + timedelta(microseconds=integer(micros))).isoformat()


def _wall(value):
    # Only the invented legacy fixture uses UTC wall time.
    return _instant(value).astimezone(timezone.utc).replace(tzinfo=None).isoformat()


def _custody_times(proof, ordered):
    handoff, pack, pick = (_instant(event["recordedAt"]) for event in proof["custody"]["events"])
    require(ordered <= pick <= pack <= handoff)
    return handoff


def _verify_window(market, proof, start, finish, frozen_at):
    # The first buyer predates the frozen capture. Only the preserve branch
    # has a later buyer. The order list need not be chronological.
    orders = {sale["order"]["order_id"]: sale["order"] for sale in market["orders"]}
    expected = {READBACK_ORDER} if proof is None else {READBACK_ORDER, LATER_ORDER}
    require(orders.keys() == expected and len(orders) == len(market["orders"]))
    baseline, end = _instant(start), _instant(finish)
    first = _instant(orders[READBACK_ORDER]["date_ordered"])
    require(baseline < end and baseline <= first <= end)
    frozen = _instant(frozen_at) if frozen_at is not None else None
    if frozen is not None:
        require(first < frozen <= end)
    if proof is not None:
        handoff = _custody_times(proof, first)
        later = _instant(orders[LATER_ORDER]["date_ordered"])
        require(handoff < later <= end)
        if frozen is not None:
            require(handoff <= frozen < later)


def _money(value):
    number = Decimal(value)
    require(number.is_finite() and number == number.quantize(Decimal("0.01")))
    return format(number, ".2f")


def _match_shipment(market, proof):
    verify_shipment(proof)
    sale, = [entry for entry in market["orders"] if entry["order"]["status"] == "SHIPPED"]
    order, line = sale["order"], sale["line"]
    balance, = proof["custody"]["balances"]
    require(order["order_id"] == READBACK_ORDER and order["sent_drive_thru"] is True)
    require(order["shipping"]["tracking_no"] == proof["postage"]["trackingNumber"])
    require(str(line["inventory_id"]) == balance["inventoryId"])
    require(line["item"]["type"] == "SET" and line["item"]["no"] == balance["itemNumber"])
    require(integer(line["color_id"], 0) == balance["colorId"] and line["new_or_used"] == balance["condition"])
    require(integer(line["quantity"]) == balance["quantity"] == integer(order["total_count"]))


def project(seed, market, proof):
    if proof is not None:
        _match_shipment(market, proof)
    tables = deepcopy(seed)
    history = 0
    lots = {row["bl_inventory_id"]: row for row in tables["inventory_items"]}
    places = {row["inventory_id"]: row for row in tables["inventory_locations"]}
    for n, sale in enumerate(market["orders"], 1):
        order, line = sale["order"], sale["line"]
        remote = line["inventory_id"]
        lot = lots[remote]
        place = places[lot["inventory_id"]]
        count = line["quantity"]
        packed = shipped = None
        consumed = 0
        require(remote == READBACK_SOLD_LOT and order["total_count"] == count)
        if order["status"] == "SHIPPED":
            require(proof is not None)
            handoff, pack, _ = proof["custody"]["events"]
            require(proof["source"]["locationCode"] == next(row["location_code"] for row in tables["locations"]
                    if row["location_id"] == place["location_id"]))
            packed, shipped = _wall(pack["recordedAt"]), _wall(handoff["recordedAt"])
            _custody_times(proof, _instant(order["date_ordered"]))
            consumed = count
            lot["quantity"] -= consumed
            place["quantity"] -= consumed
            history += consumed
        else:
            require(order["status"] == "PAID" and count == 1)
        cost = order["cost"]
        _add(tables, "orders", 30+n, order["order_id"], "in", order["status"].lower(),
             _wall(order["date_ordered"]), packed, shipped, _money(cost["grand_total"]),
             _money(cost["shipping"]), order.get("sent_drive_thru", False))
        _add(tables, "order_items", 40+n, 30+n, lot["inventory_id"], None, remote,
             line["item"]["type"], line["item"]["no"], None, line["new_or_used"], count,
             line["unit_price"], count-consumed, consumed, consumed)
        _add(tables, "order_item_allocations", 50+n, 40+n, place["inventory_location_id"],
             count, consumed, consumed, False, None, packed)
    require(history == (2 if proof else 0))
    return tables


def _snapshot(tables, when, number):
    # Include the optional acknowledgement stream, even when empty.
    bundle = example(interrupted=True)
    for name, rows in tables.items():
        bundle["sources"][name].update(rows=rows, count=len(rows), checksum=digest(rows))
    bundle.update(controls=source_controls(tables), captured_at=when, snapshot=uid(number),
                  database_sha256=digest(tables), archive_sha256=digest(["fixture", tables]))
    return encode(bundle).encode()


def verify_rows(before, after, market, proof, start, finish, *, frozen_at=None):
    if proof is not None:
        _match_shipment(market, proof)
    _verify_window(market, proof, start, finish, frozen_at)
    shipped = 2 if proof else 0
    # Validate the complete seven-table image, including empty out-of-scope
    # streams and unique primary keys, before it can leave the disposable lab.
    backout_target._projection(after)
    # Only quantity can change on the original stock records. In particular,
    # never turn the V2 posting into a made-up legacy purchase or unit cost.
    for name in ("sets", "locations", "inventory_items", "inventory_locations"):
        for original_row, row in zip(before[name], after[name], strict=True):
            expected = dict(original_row)
            if "quantity" in expected:
                expected["quantity"] = row["quantity"]
            require(encode(expected) == encode(row))
    original = _snapshot(before, start, 201)
    restored = _snapshot(after, finish, 202)
    delta = compare_snapshots(original, restored)
    require(not delta["review"] and not delta["promotion_allowed"] and not delta["publish_allowed"])
    require(delta["lots"] == delta["placements"] == dict(before=14, after=14-shipped,
            new_packed_units=shipped, excess=0, short=0, unresolved_keys=0))
    checked = receipt(opening_plan(restored))
    require(checked["custody"] == dict(ordered=1+shipped, reserved=1, uncovered=0,
                                      picked=0, bridge=0, historical=shipped))
    require(not checked["fenced_lines"] and not checked["exception_counts"])
    # Reconcile by remote ID. Balanced stock alone cannot detect a swapped
    # customer order, price, payment amount or drive-through disposition.
    orders = {row["bl_order_id"]: row for row in after["orders"]}
    lines = {row["order_id"]: row for row in after["order_items"]}
    allocations = {row["order_item_id"]: row for row in after["order_item_allocations"]}
    require(len(orders) == len(lines) == len(allocations) == len(market["orders"])
            == len(after["orders"]) == len(after["order_items"]) == len(after["order_item_allocations"]))
    sold, = [r for r in after["inventory_items"] if r["bl_inventory_id"] == READBACK_SOLD_LOT]
    place, = [r for r in after["inventory_locations"] if r["inventory_id"] == sold["inventory_id"]]
    for sale in market["orders"]:
        order, line = sale["order"], sale["line"]
        saved = orders[order["order_id"]]
        item = lines[saved["order_id"]]
        allocation = allocations[item["order_item_id"]]
        slot = {READBACK_ORDER: 1, LATER_ORDER: 2}[order["order_id"]]
        require((saved["order_id"], item["order_item_id"], allocation["allocation_id"]) ==
                (30+slot, 40+slot, 50+slot))
        require(item["inventory_id"] == sold["inventory_id"] and item["bl_inventory_id"] == READBACK_SOLD_LOT)
        require(all(item[k] == sold[k] for k in ("item_type", "item_no", "condition", "price_per_unit")))
        require(item["color_id"] is None and line["item"]["type"] == item["item_type"]
                and line["item"]["no"] == item["item_no"] and line["new_or_used"] == item["condition"])
        require(line["completeness"] == sold["set_subcondition"] and line["currency_code"] == sold["price_currency"])
        require(integer(line["color_id"], 0) == 0 and allocation["inventory_location_id"] == place["inventory_location_id"])
        require(allocation["released_at"] is None and allocation["is_substitution"] is False)
        consumed = shipped if order["status"] == "SHIPPED" else 0
        require(integer(item["quantity"]) == integer(order["total_count"]) == integer(allocation["quantity_reserved"])
                == (2 if consumed else 1))
        require(item["quantity_reserved"] == item["quantity"] - consumed)
        for record in (item, allocation):
            require(integer(record["quantity_picked"], 0) == integer(record["quantity_packed"], 0) == consumed)
        if order["status"] == "SHIPPED":
            handoff, pack, _ = proof["custody"]["events"]
            require(saved["packed_at"] == allocation["consumed_at"] == _wall(pack["recordedAt"]))
            require(saved["shipped_at"] == _wall(handoff["recordedAt"]))
        else:
            require(saved["packed_at"] is saved["shipped_at"] is allocation["consumed_at"] is None)
        require(saved["order_status"] == order["status"].lower() and saved["order_direction"] == "in")
        require(saved["date_ordered"] == _wall(order["date_ordered"]))
        require(saved["drive_thru_sent"] is order.get("sent_drive_thru", False))
        require(Decimal(saved["total_amount"]) == Decimal(order["cost"]["grand_total"]))
        require(Decimal(saved["shipping_cost"]) == Decimal(order["cost"]["shipping"]))
        require(item["bl_inventory_id"] == line["inventory_id"] and item["quantity"] == line["quantity"])
        require(item["price_per_unit"] == line["unit_price"] and item["bl_order_item_id"] is None)
    inventory = {row["inventory_id"]: row for row in market["inventory"]}
    require(len(inventory) == len(market["inventory"]) == len(after["inventory_items"]))
    for lot in after["inventory_items"]:
        observed = inventory[lot["bl_inventory_id"]]
        position, = [p for p in after["inventory_locations"] if p["inventory_id"] == lot["inventory_id"]]
        require(position["location_id"] == lot["location_id"] and position["quantity"] == lot["quantity"])
        reserved = sum(line["quantity_reserved"] for line in after["order_items"]
                       if line["inventory_id"] == lot["inventory_id"])
        require(lot["quantity"] - reserved == observed["quantity"])
        require(lot["price_per_unit"] == observed["unit_price"])
        require(lot["has_box"] is observed["includes_box"] and lot["has_instructions"] is observed["includes_instructions"])


def exercise_target(sql, market, proof, boundary):
    seed = seed_rows()
    before, empty = backout_target.read(sql)
    require(before == seed and empty is None)
    recovered = project(before, market, proof)
    start = capture_time(boundary["baseline_us"])
    frozen = capture_time(boundary["frozen_us"])
    # A delayed replay must never make a future-dated order appear admissible.
    finish = datetime.now(timezone.utc).isoformat()
    evidence = dict(market=market, shipment=proof, boundary=boundary, recovered_at=finish)
    verify_rows(before, recovered, market, proof, start, finish, frozen_at=frozen)
    for _ in range(2):
        backout_target.apply(sql, seed, recovered, evidence)
        rows, saved = backout_target.read(sql)
        require(encode(saved) == encode(evidence) and encode(rows) == encode(recovered))
        verify_rows(before, rows, saved["market"], saved["shipment"], start, saved["recovered_at"], frozen_at=frozen)
    if proof is not None:
        altered = deepcopy(evidence)
        altered["shipment"]["basis"]["remainingItemCostMinor"] = "0"
        expect_rejection(lambda: backout_target.apply(sql, seed, recovered, altered))
    expect_rejection(lambda: backout_target.apply(sql, seed, recovered, dict(evidence, market={})))
    expect_rejection(lambda: backout_target.apply(sql, seed, seed, evidence))
    require(backout_target.read(sql) == (rows, saved))
    return digest([rows, saved])
