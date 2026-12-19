"""Select the active slice of two sealed fictional ledgers for installed catch-up."""

from dataclasses import dataclass
from hashlib import sha256

from ledger import _apply
from opening import opening_plan, receipt
from opening_cost_sql import verify_cost_positions
from opening_costs import OpeningDecision, cost_report, proposed_decision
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
    summary = _apply(instance, db, plan)
    require(summary == receipt(plan) and not summary["fenced_lines"] and not summary["exception_counts"])
    require(not summary["publish_allowed"] and not summary["promotion_allowed"])
    verify_volume_rows(instance, db, later=later)
    if not later:
        # A fictional declaration belongs only to this opening. Subsequent
        # Add Part commands have their own receipt and cost evidence.
        terms = proposed_decision(plan, scope="parts", unit_cost="0.003")
        decision = OpeningDecision(data=terms, expected_sha256=sha256(terms).hexdigest())
        report = cost_report(plan, decision)
        require(report["controls"]["declared_lots"] == 2000)
        require(report["controls"]["declared_units"] == 32000)
        require(report["controls"]["declared_amount"] == "96.000")
        verify_cost_positions(instance, db, report, decision)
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


def match_claims(expected, actual):
    """Compare complete rows by order ID, independent of response order."""
    require(len(expected) == len(actual) == 60 and sum(row[-1] for row in expected) == 120)
    require(len({row[0] for row in expected}) == 60)
    require(sorted(map(encode, expected)) == sorted(map(encode, actual)))
