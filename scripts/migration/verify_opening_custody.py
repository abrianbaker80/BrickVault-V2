"""Follow one fictional order through four independent V1 opening captures."""

from decimal import Decimal

from controls import source_controls
from examples import example, uid
from ledger import _apply_with_custody
from opening import opening_plan
from opening_custody import read_custody
from placement_claims import claim_evidence
from snapshot import decode, digest, encode, rehearse
from values import require
from verify_opening_cost import _terms


def snapshot(bundle):
    tables = {k: v["rows"] for k, v in bundle["sources"].items() if "rows" in v}
    for name, rows in tables.items():
        bundle["sources"][name].update(checksum=digest(rows), count=len(rows))
    bundle["controls"] = source_controls(tables)
    return encode(bundle).encode()


def capture(stage):
    require(stage in range(4))
    bundle = example()
    bundle.update(snapshot=uid(1800 + stage), captured_at=f"2026-01-0{stage + 2}T20:00:00Z")
    first = {k: v["rows"][0] for k, v in bundle["sources"].items() if v.get("rows")}
    if stage >= 1:
        first["order_items"]["quantity_picked"] = 1
        first["order_item_allocations"]["quantity_picked"] = 1
    if stage >= 2:
        packed = "2026-01-04T10:00:00"
        first["orders"].update(order_status="packed", packed_at=packed)
        first["order_items"].update(quantity_reserved=0, quantity_packed=1)
        first["order_item_allocations"].update(quantity_packed=1, consumed_at=packed)
        first["inventory_items"]["quantity"] -= 1
        first["inventory_locations"]["quantity"] -= 1
    if stage == 3:
        first["orders"].update(order_status="shipped", shipped_at="2026-01-05T10:00:00")
    return snapshot(bundle)


def _open(lab, db, raw, *, declare=False):
    lab.create_db(db)
    lab.migrate(db)
    lab.grants(db)
    plan = opening_plan(raw)
    terms = _terms(plan, "parts", "0.001") if declare else None
    result = _apply_with_custody(lab, db, plan, opening_cost=terms)
    require(_apply_with_custody(lab, db, plan, opening_cost=terms) == result)
    return result[1], read_custody(lab, db)


def disputed_examples():
    packed = decode(capture(2))
    packed["sources"]["order_item_allocations"]["rows"][0]["inventory_location_id"] = 33
    yield "packed", snapshot(packed), 3, 0

    binding = example()
    binding["sources"]["order_items"]["rows"][0]["bl_inventory_id"] = 1012
    yield "binding", snapshot(binding), 4, 1

    held = example()
    held["sources"]["reserved_inventory"]["rows"][0]["color_id"] = 18
    for name in ("order_items", "orders", "order_item_allocations"):
        held["sources"][name]["rows"] = []
    yield "color", snapshot(held), 3, 1

    for picked in (0, 1):
        released = example()
        source = released["sources"]
        source["order_items"]["rows"][0].update(quantity_reserved=0, quantity_picked=picked)
        source["orders"]["rows"][0]["order_status"] = "cancelled"
        source["order_item_allocations"]["rows"][0].update(
            quantity_picked=picked, inventory_location_id=33, released_at="2026-01-02T00:00:00")
        yield f"released_{picked}", snapshot(released), 4 if picked else 0, 0


def verify_custody(lab):
    """One build hold stays put. Only V1 packing changes the source balance."""
    initial = None
    for index, (units, reserved, picked, bridge, shipped) in enumerate((
            (2, 1, 0, 0, 0), (2, 1, 1, 0, 0), (1, 0, 0, 1, 0), (1, 0, 0, 0, 1))):
        raw = capture(index)
        db = f"bv_m2_custody_{index}"
        summary, actual = _open(lab, db, raw, declare=index == 0)
        evidence = claim_evidence(rehearse(raw)["logical"])
        require(not evidence["unmatched"])
        hold, = [c for c in actual["assignments"] if c["line_id"] is None]
        position, = [r for r in actual["positions"] if r["position_id"] == hold["position_id"]]
        original, = [p for p in evidence["lots"][position["lot"]]["positions"]
                     if p["placement"] == position["placement"]]
        require((original["recorded"], original["build"], original["customer"], original["picked"])
                == (units, 1, reserved, picked))
        require((position["quantity"], position["build_units"], position["customer_units"],
                 position["picked_units"], position["unclaimed_units"]) ==
                (units, 1, reserved, picked, None if bridge else 0))
        # Follow the old claim through consumption even after it leaves opening_claims.
        proof = lab.sql("""
            SELECT o.order_id,l.line_id,a.source,l.lot,p.placement,p.position_id,p.location_id,
                   l.reserved,l.picked,l.bridge,l.historical
            FROM brickvault.opening_sources a
            JOIN brickvault.opening_lines l ON l.run_id=a.run_id AND l.line_id::text=a.fact->>'line'
            JOIN brickvault.opening_orders o ON (o.run_id,o.order_id)=(l.run_id,l.order_id)
            JOIN brickvault.opening_positions p ON (p.run_id,p.lot)=(l.run_id,l.lot)
                 AND p.placement::text=a.fact->>'placement'
            WHERE a.stream='order_item_allocations'
        """, db, "bv_migrator").split("|")
        require(len(proof) == 11 and proof[7:] == list(map(str, (reserved, picked, bridge, shipped))))
        keys = proof[:7] + [hold["claim_id"]]
        if initial is None:
            initial = keys
            require(summary["declared_usd"] == dict(recorded="0.003", build="0.001", customer="0.001",
                                                     picked="0.000", review="0.000", unclaimed="0.001"))
            rate = Decimal(position["unit_cost"])
        else:
            require("declared_usd" not in summary and position["unit_cost"] is None)
        require(keys == initial and keys[5] == position["position_id"])
        customers = [c for c in actual["assignments"] if c["line_id"] is not None]
        require(len(customers) == reserved)
        if customers:
            c, = customers
            require([c["order_id"], c["line_id"], c["claim_id"], c["declared_lot"],
                     c["placement"], c["position_id"]] == keys[:6])
        # The bridge is still physically present until handoff. This comparison
        # uses the original rate and a closed interval without other movements.
        require(rate * (position["quantity"] + bridge + shipped) == Decimal("0.002"))

    for placement, review, outcome in ((33, 4, "mismatch"), (9999, 3, "unresolved")):
        bundle = example()
        bundle["sources"]["order_item_allocations"]["rows"][0]["inventory_location_id"] = placement
        summary, actual = _open(lab, f"bv_m2_misplaced_{placement}", snapshot(bundle), declare=True)
        claim, = [c for c in actual["assignments"] if c["line_id"] is not None]
        require(claim["assignment"] == outcome and summary["review_units"] == review)
        require(summary["unassigned_claim_units"] == int(outcome == "unresolved"))
        require(summary["declared_usd"]["review"] == "0.003")
        require(all(p["unclaimed_units"] is None and p["customer_cost"] is None
                    for p in actual["positions"] if p["requires_review"]))
    for label, raw, review, disputes in disputed_examples():
        summary, rows = _open(lab, "bv_m2_custody_" + label, raw)
        require(summary["review_units"] == review and summary["disputed_claims"] == disputes)
        if label != "binding":
            require(not any(c["line_id"] for c in rows["assignments"]))
    print("Opening custody verified through reservation, pick, packed bridge and shipment. "
          "Cross-lot and unlocated claims retained for review.", flush=True)
