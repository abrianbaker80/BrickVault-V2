"""Select the active slice of two sealed fictional ledgers for installed catch-up."""

from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256

from ledger import _apply
from opening import opening_plan, receipt
from opening_cost_sql import verify_saved_cost
from opening_costs import OpeningDecision, cost_report, cost_summary, proposed_decision
from snapshot import decode, encode
from values import require
from verify_volume import fixture
from volume_controls import verify_volume_rows


@dataclass(frozen=True)
class Part:
    listing: int
    number: str
    bin_code: str
    quantity: int


def _seal(instance, *, later):
    plan = opening_plan(encode(fixture(later=later)).encode())
    db = "bv_m2_batch_later" if later else "bv_m2_batch_first"
    instance.create_db(db)
    instance.migrate(db)
    instance.grants(db)
    decision = None
    expected = receipt(plan)
    if not later:
        # A fictional declaration belongs only to this opening. Subsequent
        # Add Part commands have their own receipt and cost evidence.
        terms = proposed_decision(plan, scope="parts", unit_cost="0.003")
        decision = OpeningDecision(data=terms, expected_sha256=sha256(terms).hexdigest())
        report = cost_report(plan, decision)
        require(report["controls"]["declared_lots"] == 2000)
        require(report["controls"]["declared_units"] == 32000)
        require(report["controls"]["declared_amount"] == "96.000")
        expected["opening_cost"] = cost_summary(report)
    summary = _apply(instance, db, plan, opening_cost=decision)
    require(summary == expected and not summary["fenced_lines"] and not summary["exception_counts"])
    require(not summary["publish_allowed"] and not summary["promotion_allowed"])
    verify_volume_rows(instance, db, later=later)
    if not later:
        print("Opening costs verified for 32000 fictional units before separate Add Part receipts.", flush=True)
    return db


def opening_parts(instance):
    """Read only the sixty training lots chosen in advance for the outage."""
    db = _seal(instance, later=False)
    rows = instance.sql("""
        BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
        SET LOCAL search_path=pg_catalog,brickvault;
        SELECT json_agg(json_build_object('listing', (i.fact->>'bl_inventory_id')::int,
                'number', i.fact->>'item_no', 'bin_code', loc.fact->>'code',
                'quantity', p.quantity) ORDER BY i.original_key::int)
        FROM opening_positions p
        JOIN opening_sources i ON i.run_id=p.run_id AND i.source=p.lot
        JOIN opening_sources loc ON loc.run_id=p.run_id AND loc.source=p.location_id
        WHERE i.stream='inventory_items' AND i.original_key::int BETWEEN 41 AND 100
          AND loc.stream='locations' AND loc.fact->'archived'='false'::jsonb;
        COMMIT;
    """, db, "bv_migrator")
    parts = [Part(**row) for row in decode(rows)]
    require(parts == [Part(90000+i, f"Training-{i}", f"B-{i:04d}", 16) for i in range(41, 101)])
    return parts


def check_claims(instance, actual):
    """The second source snapshot is an independent expectation, never input to the collector."""
    db = _seal(instance, later=True)
    rows = instance.sql("""
        BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
        SET LOCAL search_path=pg_catalog,brickvault;
        SELECT json_agg(json_build_array(o.fact->>'remote', i.fact->>'bl_inventory_id',
                   i.fact->>'item_no', loc.fact->>'code', p.quantity, c.quantity)
                   ORDER BY o.fact->>'remote')
        FROM opening_claims c
        JOIN opening_lines l ON l.run_id=c.run_id AND l.line_id=c.line_id
        JOIN opening_sources o ON o.run_id=l.run_id AND o.source=l.order_id
        JOIN opening_positions p ON p.run_id=c.run_id AND p.placement=c.placement AND p.lot=l.lot
        JOIN opening_sources i ON i.run_id=p.run_id AND i.source=p.lot
        JOIN opening_sources loc ON loc.run_id=p.run_id AND loc.source=p.location_id;
        COMMIT;
    """, db, "bv_migrator")
    match_claims(decode(rows), actual)
    verify_volume_rows(instance, "bv_m2_batch_first", later=False)
    # Reopen the baseline after both restarts. The second independent
    # snapshot must not inherit the first opening's declaration.
    first = opening_plan(encode(fixture(later=False)).encode())
    terms = proposed_decision(first, scope="parts", unit_cost="0.003")
    decision = OpeningDecision(data=terms, expected_sha256=sha256(terms).hexdigest())
    saved = verify_saved_cost(instance, "bv_m2_batch_first", cost_report(first, decision), decision)
    require(instance.sql("SELECT count(*) FROM brickvault.opening_cost_balances", db, "bv_migrator") == "0")
    # Only this fixture independently establishes the later shipments.
    # Reservations stay inside on-hand value until physical handoff.
    changes = instance.sql("""
        BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
        SET LOCAL search_path=pg_catalog,brickvault;
        WITH shipped AS (
            SELECT a.run_id, (a.fact->>'placement')::uuid AS placement, line.lot,
                   sum((a.fact->>'packed')::bigint) AS units
            FROM opening_sources a
            JOIN opening_lines line ON line.run_id=a.run_id AND line.line_id::text=a.fact->>'line'
            JOIN opening_orders o ON (o.run_id,o.order_id)=(line.run_id,line.order_id)
            WHERE a.stream='order_item_allocations' AND a.fact->>'consumed' IS NOT NULL
              AND o.disposition='shipment_history' AND line.historical>0 AND line.bridge=0
            GROUP BY a.run_id, (a.fact->>'placement')::uuid, line.lot
        ), reserved AS (
            SELECT run_id, placement, sum(quantity) AS units
            FROM opening_claims WHERE line_id IS NOT NULL GROUP BY run_id, placement
        )
        SELECT json_agg(json_build_array(p.position_id,p.lot,p.placement,p.location_id,
                                         p.quantity,coalesce(s.units,0),coalesce(c.units,0)))
        FROM opening_positions p
        LEFT JOIN shipped s ON (s.run_id,s.lot,s.placement)=(p.run_id,p.lot,p.placement)
        LEFT JOIN reserved c ON (c.run_id,c.placement)=(p.run_id,p.placement);
        COMMIT;
    """, db, "bv_migrator")
    result = match_cost_layers(saved["layers"], decode(changes))
    require(result == dict(units=32000, shipped=80, remaining=31920, reserved=120,
                           opening_cost="96.000", shipped_cost="0.240",
                           remaining_cost="95.760", reserved_cost="0.360"))
    print("All 2000 opening positions reconciled. USD 0.240 shipped and USD 95.760 remained, "
          "including USD 0.360 reserved.", flush=True)


def match_cost_layers(layers, results):
    """Check a closed fictional interval without any receipts, transfers or returns."""
    index = {row["position_id"]: row for row in layers}
    require(len(index) == len(layers) == len(results) and index)
    counts = dict(units=0, shipped=0, remaining=0, reserved=0)
    amounts = {k: Decimal(0) for k in ("opening_cost", "shipped_cost", "remaining_cost", "reserved_cost")}
    for key, lot, placement, location, remaining, shipped, reserved in results:
        require(key in index)
        row = index.pop(key)
        require((lot, placement, location) == (row["lot"], row["placement"], row["location_id"]))
        require(row["basis"] == "owner_declared" and placement is not None and location is not None)
        require(all(type(n) is int and n >= 0 for n in (remaining, shipped, reserved)))
        require(remaining + shipped == row["quantity"] and reserved <= remaining)
        rate = Decimal(row["unit_cost"])
        require(Decimal(row["extended_cost"]) == rate * row["quantity"])
        counts["units"] += row["quantity"]
        counts["remaining"] += remaining
        counts["shipped"] += shipped
        counts["reserved"] += reserved
        amounts["opening_cost"] += Decimal(row["extended_cost"])
        amounts["remaining_cost"] += remaining * rate
        amounts["shipped_cost"] += shipped * rate
        amounts["reserved_cost"] += reserved * rate
    require(not index and amounts["opening_cost"] == amounts["remaining_cost"] + amounts["shipped_cost"])
    return dict(counts, **{k: str(v) for k, v in amounts.items()})


def match_claims(expected, actual):
    """Compare complete rows by order ID, independent of response order."""
    require(len(expected) == len(actual) == 60 and sum(row[-1] for row in expected) == 120)
    require(len({row[0] for row in expected}) == 60)
    require(sorted(map(encode, expected)) == sorted(map(encode, actual)))
