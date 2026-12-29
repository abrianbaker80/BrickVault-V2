"""Preserve historical purchase evidence without creating receipts, costs or postings."""

from collections import Counter, defaultdict
from decimal import Decimal, localcontext

from opening import opening_plan
from snapshot import decode, encode, identity
from values import require


def _history(plan):
    header, = plan["runs"]
    facts = defaultdict(dict)
    for r in plan["sources"]:
        if r["stream"] in {"orders", "order_items", "inventory_items", "order_item_allocations"}:
            facts[r["stream"]][r["source"]] = r["fact"]
    orders, lines, lots = facts["orders"], facts["order_items"], facts["inventory_items"]
    disputed = defaultdict(list)
    for key, allocation in facts["order_item_allocations"].items():
        if not allocation["released"] or allocation["consumed"] or allocation["picked"] or allocation["packed"]:
            disputed[allocation["line"]].append(key)
    by_order = defaultdict(list)
    remote_orders = Counter(r["remote"] for r in orders.values())
    remote_lines = Counter((r["order"], r["remote"]) for r in lines.values() if r["remote"])
    for row in plan["lines"]:
        by_order[row["order_id"]].append(row)

    results = []
    for key, order in sorted(orders.items()):
        if order["direction"] != "out":
            continue
        require(order["disposition"] == "purchase_review" and order["currency"] is None)
        reasons = {"verify_purchase_direction", "unknown_order_currency"}
        if remote_orders[order["remote"]] > 1:
            reasons.add("duplicate_remote_order")
        cancelled = order["status"].lower() == "cancelled"
        if cancelled and (order["packed_at"] or order["shipped_at"]):
            reasons.add("cancelled_custody")
        if Decimal(order["total"]) == 0:
            reasons.add("verify_zero_total")
        if order["shipping"] is None:
            reasons.add("missing_shipping")
        elif Decimal(order["shipping"]) == 0:
            reasons.add("verify_zero_shipping")

        details = []
        merchandise = Decimal(0)
        for posting in sorted(by_order[key], key=lambda r: r["line_id"]):
            item = lines[posting["line_id"]]
            require(item["order"] == key)
            issues = set(posting["reasons"])
            if item["remote"] is None:
                issues.add("missing_remote_line")
            elif remote_lines[key, item["remote"]] > 1:
                issues.add("duplicate_remote_line")
            # A matching lot number is a reference, never proof of receipt.
            reference = item["lot"]
            if reference is None:
                issues.add("no_lot_reference")
            elif reference not in lots:
                issues.add("missing_referenced_lot")
            elif any(item[k] is not None and item[k] != lots[reference][k]
                     for k in ("item_type", "item_no", "condition", "color")):
                issues.add("lot_identity_difference")
            allocations = sorted(disputed[item["source"]])
            if allocations or any(item[k] for k in ("reserved", "picked", "packed")):
                issues.add("verify_purchase_custody")
                if cancelled:
                    reasons.add("cancelled_custody")
            merchandise += Decimal(posting["line_total"])
            details.append(dict(line=item["source"], remote_line=item["remote"], lot_reference=reference,
                                remote_lot=item["remote_lot"], quantity=item["quantity"],
                                disputed_allocations=allocations,
                                reported_custody={k: item[k] for k in ("reserved", "picked", "packed")},
                                unit_price=item["unit_price"], extended=posting["line_total"],
                                identity={k: item[k] for k in ("item_type", "item_no", "condition", "color")},
                                receipt=None, reasons=sorted(issues)))
        if not details:
            reasons.add("missing_order_lines")
        gap = None
        if details and order["shipping"] is not None:
            # Nominal comparison within one order. Never assign a residual to
            # freight, discounts, rounding, tax or the referenced inventory.
            gap = Decimal(order["total"]) - Decimal(order["shipping"]) - merchandise
            if gap:
                reasons.add("unexplained_amount")
        results.append(dict(order=key, remote_order=order["remote"], ordered_at=order["ordered"],
                            packed_at=order["packed_at"], shipped_at=order["shipped_at"],
                            status=order["status"], currency=None, recorded_total=order["total"],
                            shipping=order["shipping"], merchandise=format(merchandise, ".4f") if details else None,
                            difference=None if gap is None else format(gap, ".4f"),
                            lines=details, reasons=sorted(reasons)))
    unclassified = sorted(item["source"] for item in lines.values() if item["order"] not in orders)
    return dict(mode="offline_purchase_history", input_sha256=header["input_sha256"],
                plan_sha256=header["plan_sha256"], publish_allowed=False, promotion_allowed=False,
                opening_allowed=False, posting_allowed=False, review=bool(results or unclassified),
                orders=results, unclassified_lines=unclassified)


def _units(value):
    """Read an already validated V1 decimal into ten-thousandths independently."""
    whole, _, fraction = value.partition(".")
    return int(whole + fraction.ljust(4, "0"))


def _check(report, bundle):
    identify = identity(bundle["installation"])
    parents = {o["order_id"]: o for o in bundle["sources"]["orders"]["rows"]}
    expected = {identify("orders", k): o for k, o in parents.items() if o["order_direction"] == "out"}
    lines, detached = {}, []
    for item in bundle["sources"]["order_items"]["rows"]:
        key = identify("order_items", item["order_item_id"])
        if item["order_id"] not in parents:
            detached.append(key)
        elif parents[item["order_id"]]["order_direction"] == "out":
            lines[key] = item
    require(sorted(detached) == report["unclassified_lines"])
    allocations = defaultdict(list)
    for r in bundle["sources"]["order_item_allocations"]["rows"]:
        if r["released_at"] is None or r["consumed_at"] is not None or r["quantity_picked"] or r["quantity_packed"]:
            allocations[r["order_item_id"]].append(identify("order_item_allocations", r["allocation_id"]))
    counts = dict(orders=len(expected), lines=len(lines), ordered_units=sum(r["quantity"] for r in lines.values()),
                  lot_references=sum(r["inventory_id"] is not None for r in lines.values()),
                  without_remote_line=sum(r["bl_order_item_id"] is None for r in lines.values()),
                  unclassified_lines=len(detached))
    for order in report["orders"]:
        require(order["order"] in expected)
        raw = expected.pop(order["order"])
        require(order["currency"] is None and order["remote_order"] == str(raw["bl_order_id"]))
        require(order["status"] == raw["order_status"] and order["ordered_at"] == raw["date_ordered"])
        require(all(order[k] == raw[k] for k in ("packed_at", "shipped_at")))
        require((order["recorded_total"], order["shipping"]) == (raw["total_amount"], raw["shipping_cost"]))
        subtotal = 0
        custody = bool(raw["packed_at"] or raw["shipped_at"])
        for line in order["lines"]:
            require(line["line"] in lines)
            item = lines.pop(line["line"])
            lot = item["inventory_id"]
            require(item["order_id"] == raw["order_id"] and line["receipt"] is None)
            for field, key in (("remote_line", "bl_order_item_id"), ("remote_lot", "bl_inventory_id")):
                require(line[field] == (None if item[key] is None else str(item[key])))
            color = item["color_id"]
            require(line["identity"] == dict(item_type=item["item_type"], item_no=item["item_no"],
                                             condition=item["condition"],
                                             color=None if color is None else identify("colors", color)))
            quantities = {k: item["quantity_" + k] for k in ("reserved", "picked", "packed")}
            require(encode(quantities) == encode(line["reported_custody"]))
            ids = sorted(allocations[item["order_item_id"]])
            require(line["disputed_allocations"] == ids)
            custody |= bool(ids) or any(quantities.values())
            require(line["lot_reference"] == (None if lot is None else identify("inventory_items", lot)))
            require((line["unit_price"], line["quantity"]) == (item["price_per_unit"], item["quantity"]))
            amount = _units(item["price_per_unit"]) * item["quantity"]
            require(_units(line["extended"]) == amount)
            subtotal += amount
        require(("cancelled_custody" in order["reasons"]) == (raw["order_status"].lower() == "cancelled" and custody))
        require(order["merchandise"] is None if not order["lines"] else _units(order["merchandise"]) == subtotal)
        if raw["shipping_cost"] is None or not order["lines"]:
            require(order["difference"] is None)
        else:
            difference = _units(raw["total_amount"]) - _units(raw["shipping_cost"]) - subtotal
            require(_units(order["difference"]) == difference)
    require(not expected and not lines)
    return counts


def purchase_report(data, **options):
    """Verify the original input and opening translation before grouping any lines."""
    plan = opening_plan(data, **options)
    with localcontext() as context:
        context.prec = 64
        result = _history(plan)
        require(encode(_history(plan)) == encode(result))
    result["controls"] = _check(result, decode(data))
    return result
