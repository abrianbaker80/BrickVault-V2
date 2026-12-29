"""Check sealed per-bin demand and exact opening cost against the original plan."""

from collections import Counter
from decimal import Decimal, localcontext

from snapshot import decode, digest, encode
from values import require


def _disputed_lots(plan, sources):
    # A settled historical reference or cancellation has no current claim.
    # A disputed line may also name a different listing or a bin that lost
    # the active claim at packing or after a cancelled pick.
    review = {r["lot"] for r in plan["lots"] if r["placement_state"] != "balanced"}
    disputed = set()
    listings = set()
    for row in plan["lines"]:
        line = sources[row["line_id"]]
        if "shipment_link" in line:
            continue
        if row["reasons"] in ([], ["cancelled"]) and not (row["bridge"] or row["uncovered"]):
            continue
        disputed.add(row["line_id"])
        review.add(row["lot"])
        if line["remote_lot"] is not None:
            listings.add(line["remote_lot"])
    for source in plan["sources"]:
        fact = source["fact"]
        if source["stream"] == "inventory_items" and fact["bl_inventory_id"] in listings:
            review.add(source["source"])
        if source["stream"] == "order_item_allocations" and fact["line"] in disputed:
            if fact["consumed"] or fact["picked"] or fact["packed"]:
                place = sources.get(fact["placement"])
                if place:
                    review.add(place["lot"])
    return review


def _assign(plan, sources, review, issues):
    lines = {r["line_id"]: r for r in plan["lines"]}
    positions = {(p["lot"], p["placement"]): p["position_id"] for p in plan["positions"] if p["placement"]}
    assignments = []
    for c in plan["claims"]:
        key = c["claim_id"]
        fact = sources[key]
        line = lines.get(c["line_id"])
        declared = line["lot"] if line else fact["lot"]
        actual = sources.get(c["placement"], {}).get("lot")
        position = positions.get((actual, c["placement"]))
        if not position:
            state = "unresolved"
        elif declared != actual:
            state = "mismatch"
        elif key in issues or (line and (line["reasons"] or line["uncovered"] or line["bridge"]
                                         or c["picked"] > c["quantity"])):
            state = "review"
        else:
            state = "matched"
        if state != "matched":
            review.add(declared)
            if actual:
                review.add(actual)
        assignments.append(dict(c, position_id=position, order_id=line["order_id"] if line else None,
                                declared_lot=declared, placed_lot=actual, assignment=state))
    return sorted(assignments, key=lambda a: a["claim_id"])


def expected_custody(plan, projection=None):
    """Resolve each physical claim once. Keep each disputed lot intact for review."""
    header, = plan["runs"]
    issues = {e["source"] for e in header["exceptions"]}
    sources = {r["source"]: r["fact"] for r in plan["sources"]}
    review = _disputed_lots(plan, sources)
    claims = _assign(plan, sources, review, issues)
    builds, customers, picked = Counter(), Counter(), Counter()
    for row in claims:
        target = builds if row["line_id"] is None else customers
        target[row["position_id"]] += row["quantity"]
        picked[row["position_id"]] += row["picked"]

    for row in plan["positions"]:
        key = row["position_id"]
        if (not row["placement"] or issues.intersection((row["lot"], row["placement"], row["location_id"]))
                or builds[key] + customers[key] > row["quantity"] or picked[key] > customers[key]):
            review.add(row["lot"])

    prices = {} if projection is None else {r["position_id"]: r["unit_cost"] for r in projection["positions"]}
    positions = []
    with localcontext() as context:
        context.prec = 64
        for row in plan["positions"]:
            key = row["position_id"]
            rate = prices[key] if projection is not None else None
            blocked = row["lot"] in review or None in review
            available = None if blocked else row["quantity"] - builds[key] - customers[key]
            entry = {k: row[k] for k in ("run_id", "position_id", "lot", "placement", "location_id", "quantity")}
            entry.update(build_units=builds[key], customer_units=customers[key], picked_units=picked[key],
                         requires_review=blocked, currency="USD" if rate else None, unit_cost=rate,
                         unclaimed_units=available)
            for name in ("recorded", "customer", "build", "unclaimed", "picked"):
                units = row["quantity"] if name == "recorded" else entry[name + "_units"]
                known = rate is not None and (name == "recorded" or not blocked)
                entry[name + "_cost"] = format(Decimal(rate) * units, ".3f") if known else None
            positions.append(entry)
    return dict(assignments=claims, positions=sorted(positions, key=lambda r: r["position_id"]))


def check_custody(plan, projection, actual):
    """Compare every identifier, amount, unresolved assignment and split before totaling."""
    require(encode(actual) == encode(expected_custody(plan, projection)))
    rows, claims = actual["positions"], actual["assignments"]
    matched = [r for r in rows if not r["requires_review"]]
    summary = dict(positions=len(rows), assignments=len(claims), evidence_sha256=digest(actual),
                   recorded_units=sum(r["quantity"] for r in rows),
                   review_units=sum(r["quantity"] for r in rows if r["requires_review"]),
                   unassigned_claim_units=sum(c["quantity"] for c in claims if c["position_id"] is None),
                   disputed_claims=sum(c["assignment"] != "matched" for c in claims),
                   undeclared_units=sum(r["quantity"] for r in rows if r["unit_cost"] is None))
    for name in ("build_units", "customer_units", "picked_units", "unclaimed_units"):
        summary[name] = sum(r[name] for r in matched)
    require(summary["recorded_units"] == sum(summary[k] for k in
            ("review_units", "build_units", "customer_units", "unclaimed_units")))
    require(summary["picked_units"] <= summary["customer_units"])
    if projection is not None:
        with localcontext() as context:
            context.prec = 64
            usd = {}
            for name in ("recorded", "review", "customer", "build", "unclaimed", "picked"):
                field = ("recorded" if name == "review" else name) + "_cost"
                usd[name] = sum((Decimal(r[field]) for r in rows if r[field] is not None and
                                 (name != "review" or r["requires_review"])), Decimal(0))
            require(usd["recorded"] == Decimal(projection["controls"]["declared_amount"]))
            require(usd["recorded"] == usd["review"] + usd["customer"] + usd["build"] + usd["unclaimed"])
            summary["declared_usd"] = {k: format(v, ".3f") for k, v in usd.items()}
    return summary


def read_custody(lab, db):
    # Native numeric fields would become JSON numbers. Keep the
    # scale in text and leave all unknowns null, including undeclared runs.
    return decode(lab.sql("""
        BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
        SELECT json_build_object(
            'assignments', coalesce((SELECT json_agg(a ORDER BY claim_id)
                                     FROM brickvault.opening_claim_assignments a),'[]'),
            'positions', coalesce((SELECT json_agg(p ORDER BY position_id) FROM (
                SELECT run_id,position_id,lot,placement,location_id,quantity,
                       build_units,customer_units,picked_units,unclaimed_units,requires_review,
                       currency,unit_cost::text,recorded_cost::text,build_cost::text,
                       customer_cost::text,picked_cost::text,unclaimed_cost::text
                FROM brickvault.opening_position_custody
            ) p),'[]'));
        COMMIT;
    """, db, "bv_migrator"))
