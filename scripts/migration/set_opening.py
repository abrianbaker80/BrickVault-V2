"""Read the four training sets from the sealed, nonposting rollback opening."""

from hashlib import sha256

from backout_projection import _snapshot, seed_rows
from fixture_archive import _Receipt
from inventory_simulator import READBACK_LOTS, READBACK_SET, ReadbackLot
from ledger import _apply, _readback
from opening import opening_plan, receipt
from snapshot import decode, digest, encode
from values import require

DATABASE = "bv_m2_opening_sets"


def _plan(seed, archive):
    # Accept only the exact pre-outage fixture and the in-process dump receipt.
    require(isinstance(archive, _Receipt) and archive._seed == digest(seed) == digest(seed_rows()))
    require(archive._archive.startswith(b"PGDMP") and sha256(archive._archive).hexdigest() == archive.sha256)
    bundle = decode(_snapshot(seed, "2026-01-02T09:00:00Z", 201))
    bundle["archive_sha256"] = archive.sha256
    return opening_plan(encode(bundle).encode())


def _checked_lots(rows, archive_sha256):
    require(isinstance(rows, list) and len(rows) == len(READBACK_LOTS))
    lots = []
    for n, (row, expected) in enumerate(zip(rows, READBACK_LOTS, strict=True), 1):
        # Canonical JSON preserves the distinction between 0/1 and false/true.
        require(encode(row) == encode(dict(
            archive=archive_sha256, item=str(10+n), placement=str(20+n), location=str(n),
            code=f"READBACK-{expected.inventory_id}", number=READBACK_SET,
            listing=str(expected.inventory_id), box=expected.includes_box, instructions=expected.includes_instructions,
            quantity=expected.quantity, price=expected.unit_price)))
        # The archived source has no listing description. Only the separate
        # fictional store supplies that text, never an inferred buyer promise.
        lots.append(ReadbackLot(int(row["listing"]), row["box"], row["instructions"], row["quantity"],
                                row["price"], expected.description))
    return tuple(lots)


def check_sweep(lots, page, sweep):
    """Verify all four observed offers before creating the first receipt."""
    require(page["attempt"]["id"] == sweep and page["attempt"]["status"] == "complete")
    rows = page["lots"]
    require(len(rows) == len(lots) == 4)
    for row, lot in zip(sorted(rows, key=lambda r: r["inventoryId"]), lots, strict=True):
        require((row["inventoryId"], row["scope"], row["itemNumber"], row["itemType"], row["colorId"],
                 row["condition"], row["completeness"], row["quantity"], row["description"], row["unitPrice"]) ==
                (str(lot.inventory_id), "Y", READBACK_SET, "SET", 0, "U", "C", lot.quantity,
                 lot.description, lot.unit_price))


def read_opening(instance, seed, archive):
    return _verify(instance, seed, archive, create=True)


def recheck_opening(instance, seed, archive):
    return _verify(instance, seed, archive, create=False)


def _verify(instance, seed, archive, *, create):
    plan = _plan(seed, archive)
    summary = receipt(plan)
    require(not summary["publish_allowed"] and not summary["promotion_allowed"])
    require(not summary["exception_counts"] and not summary["fenced_lines"])
    require(summary["rows"] == dict(runs=1, sources=13, lots=4, positions=4, orders=0, lines=0, claims=0, seals=1))
    require(summary["controls"]["recorded_units"] == summary["controls"]["unknown_cost_units"] == 14)
    if create:
        instance.create_db(DATABASE)
        instance.migrate(DATABASE)
        instance.grants(DATABASE)
        require(_apply(instance, DATABASE, plan) == summary)
    else:
        # A missing opening must fail before a retry could populate it.
        require(_readback(instance, DATABASE, plan) == summary)
    require(_apply(instance, DATABASE, plan) == summary)

    # Read the committed rows with their original keys. Missing joins or
    # disputed facts must block the entire batch before any receiving command.
    rows = instance.sql("""
        BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
        SET LOCAL search_path = pg_catalog, brickvault;
        SELECT json_agg(json_build_object(
            'archive', r.evidence->>'archive_sha256', 'item', i.original_key,
            'placement', p.original_key, 'location', loc.original_key, 'code', loc.fact->'code',
            'number', i.fact->'item_no', 'listing', i.fact->'bl_inventory_id',
            'box', i.fact->'has_box', 'instructions', i.fact->'has_instructions',
            'quantity', b.quantity, 'price', i.fact->'money'->'price_per_unit') ORDER BY i.original_key)
        FROM opening_runs r
        JOIN opening_seals s USING (run_id)
        JOIN opening_lots l USING (run_id)
        JOIN opening_positions b ON b.run_id=l.run_id AND b.lot=l.lot
        JOIN opening_sources i ON i.run_id=r.run_id AND i.source=l.lot AND i.stream='inventory_items'
        JOIN opening_sources p ON p.run_id=r.run_id AND p.source=b.placement AND p.stream='inventory_locations'
        JOIN opening_sources loc ON loc.run_id=r.run_id AND loc.source=b.location_id AND loc.stream='locations'
        JOIN opening_sources cat ON cat.run_id=r.run_id AND cat.stream='sets' AND cat.original_key='1'
        WHERE NOT r.publish_allowed AND r.exceptions='[]'::jsonb AND s.source_count=13
          AND i.fact->>'item_type'='SET' AND i.fact->>'item_no'=cat.fact->>'set_num'
          AND i.fact->>'condition'='U' AND i.fact->>'set_subcondition'='C'
          AND i.fact->>'primary_location'=loc.source::text AND loc.fact->'archived'='false'::jsonb
          AND p.fact->>'lot'=l.lot::text AND p.fact->>'location'=loc.source::text
          AND p.fact->'is_primary'='true'::jsonb AND l.placement_state='balanced'
          AND l.quantity=b.quantity AND i.fact->'quantity'=to_jsonb(l.quantity)
          AND p.fact->'quantity'=to_jsonb(b.quantity)
          AND i.fact->'money'->'cost_currency'='null'::jsonb
          AND i.fact->'money'->'cost_per_unit'='null'::jsonb AND i.fact->'money'->'price_paid'='null'::jsonb
          AND l.cost_basis='unknown' AND l.unit_cost IS NULL AND l.extended_cost IS NULL AND b.extended_cost IS NULL
          AND l.paid_unit IS NULL AND l.paid_value IS NULL AND b.paid_value IS NULL;
        COMMIT;
    """, DATABASE, "bv_migrator")
    return _checked_lots(decode(rows), archive.sha256)
