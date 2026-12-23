"""Compare each customer's prospective basis with the verified opening custody."""

from collections import Counter
from decimal import Decimal, localcontext

from snapshot import decode, digest, encode
from values import require


def expected_basis(plan, custody):
    positions = {p["position_id"]: p for p in custody["positions"]}
    orders = {o["order_id"]: o["disposition"] for o in plan["orders"]}
    lines = {l["line_id"]: l for l in plan["lines"]}
    next_slot = {key: p["build_units"] for key, p in positions.items()}
    result = []
    for c in sorted(custody["assignments"], key=lambda r: r["claim_id"]):
        if c["line_id"] is None:
            continue
        key = c["position_id"]
        p = positions.get(key)
        row = {field: c[field] for field in (
            "run_id", "order_id", "line_id", "claim_id", "declared_lot", "placed_lot",
            "position_id", "placement", "quantity", "picked")}
        row.update(location_id=p["location_id"] if p else None, currency=None, unit_cost_minor=None,
                   claim_slots=None, item_cost_minor=None, picked_cost_minor=None)
        units = c["quantity"]
        if (c["assignment"] != "matched" or not p or p["requires_review"] or
                orders.get(c["order_id"]) != "open" or lines[c["line_id"]]["reserved"] < units or
                p["customer_units"] < units):
            row["coverage"] = "review"
        elif p["quantity"] > 2**31 - 1 or units > 1_000_000:
            row["coverage"] = "outside_limit"
        else:
            start = next_slot[key]
            require(0 <= start < start + units <= p["quantity"])
            row["claim_slots"] = "{[%d,%d)}" % (start, start + units)
            if p["unit_cost"] is None:
                row["coverage"] = "undeclared"
            else:
                require(p["currency"] == "USD")
                rate = Decimal(p["unit_cost"]) * 100
                row.update(coverage="declared", currency="USD", unit_cost_minor=format(rate, ".3f"),
                           item_cost_minor=format(rate * units, ".3f"),
                           picked_cost_minor=format(rate * c["picked"], ".3f"))
        if p:
            next_slot[key] += units
        result.append(row)
    return result


def check_basis(plan, custody, rows):
    """Compare complete rows before summing. Picked units are already reserved."""
    with localcontext() as context:
        context.prec = 64
        require(encode(expected_basis(plan, custody)) == encode(rows))
        counts = Counter()
        total, picked = Decimal(0), Decimal(0)
        for row in rows:
            counts[row["coverage"]] += row["quantity"]
            if row["coverage"] == "declared":
                total += Decimal(row["item_cost_minor"])
                picked += Decimal(row["picked_cost_minor"])
        units = sum(counts.values())
        require(units == sum(r["reserved"] for r in plan["lines"]))
        require(units == plan["runs"][0]["controls"]["custody"]["active_reservations"])
        return dict(claims=len(rows), reserved_units=units, declared_units=counts["declared"],
                    undeclared_units=counts["undeclared"], review_units=counts["review"],
                    outside_limit_units=counts["outside_limit"], evidence_sha256=digest(rows),
                    declared_usd=format(total / 100, ".3f") if counts["declared"] else None,
                    picked_within_declared_usd=format(picked / 100, ".3f") if counts["declared"] else None)


def read_basis(lab, db):
    return decode(lab.sql("""
        BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
        SELECT coalesce(json_agg(r ORDER BY claim_id),'[]') FROM (
            SELECT run_id,order_id,line_id,claim_id,declared_lot,placed_lot,position_id,
                   placement,location_id,quantity,picked,coverage,currency,unit_cost_minor::text,
                   claim_slots::text,item_cost_minor::text,picked_cost_minor::text
            FROM brickvault.opening_fulfillment_basis
        ) r;
        COMMIT;
    """, db, "bv_migrator"))
