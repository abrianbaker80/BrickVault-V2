"""Exercise a larger, wholly fictional opening with independent reconciliations."""

from decimal import Decimal
from time import monotonic

from controls import source_controls
from delta import compare_snapshots
from examples import example, uid
from ledger import _apply
from opening import opening_plan, receipt
from snapshot import FIELDS, digest, encode, identity
from values import require
from verify_postgres import expect_rejection
from volume_controls import verify_volume_rows


def fixture(*, later, shifted=False):
    # The small example supplies only the interchange header and schema.
    require(not shifted or later)
    bundle = example()
    tables = {name: [] for name in FIELDS}

    def add(name, *args):
        tables[name].append(dict(zip(FIELDS[name], args, strict=True)))

    add("colors", 2, "Training Blue", "0000FF")
    for key in range(1, 201):
        add("locations", key, f"B-{key:04d}", None, False)

    for key in range(1, 2001):
        code, location, listing = f"Training-{key}", 1 + (key - 1) % 200, 90000 + key
        shipped = later and key <= 40
        quantity = 14 if shipped else 16
        if shifted:
            # Same bin, cost and overall quantity. Only the two lot balances differ.
            quantity += {1401: -1, 1601: 1}.get(key, 0)
        cost = None if key % 5 == 0 else "0.0010"
        add("parts", key, code, None)
        add("inventory_items", key, key, 2, "PART", code, "U", None, False, False, quantity, location,
            cost, "1.2500", None, "USD", "manual", listing, "2026-01-01T08:00:00")
        add("inventory_locations", key, key, location, quantity, True)
        add("sync_queue", key, key, "UPDATE", "COMPLETED", 1, True, "UPDATE", listing, True, True)
        if later and key <= 100:
            packed = "2026-01-03T11:00:00" if shipped else None
            consumed = 2 if shipped else 0
            add("orders", key, 80000 + key, "in", "shipped" if shipped else "paid", "2026-01-03T10:00:00",
                packed, "2026-01-03T12:00:00" if shipped else None, "2.50", "0.00", shipped)
            add("order_items", key, key, key, None, listing, "PART", code, 2, "U", 2, "1.2500",
                2 - consumed, consumed, consumed)
            add("order_item_allocations", key, key, key, 2, consumed, consumed, False, None, packed)

    for name, entry in bundle["sources"].items():
        if "rows" in entry:
            rows = tables[name]
            entry.update(rows=rows, count=len(rows), checksum=digest(rows))
    capture = 1002 if later else 1001
    bundle.update(snapshot=uid(1003 if shifted else capture), controls=source_controls(tables),
                  captured_at="2026-01-04T10:00:00Z" if later else "2026-01-02T10:00:00Z",
                  database_sha256=digest(tables), archive_sha256=digest(["synthetic", tables]))
    return bundle


def _cost(plan):
    return sum(Decimal(row["extended_cost"]) for row in plan["positions"] if row["extended_cost"] is not None)


def verify_shift(delta, installation):
    identify = identity(installation)
    for scope, stream in (("lots", "inventory_items"), ("placements", "inventory_locations")):
        rows = delta["movement_trace"][scope]
        require(len(rows) == 2 and {r["source"]: r["difference"] for r in rows} == {
            identify(stream, 1401): -1, identify(stream, 1601): 1})
        for row in rows:
            require(not row["allocations"] and not row["identity_review"] and row["before"]["quantity"] == 16)
            if scope == "placements":
                require(row["before"]["location"] == row["after"]["location"] == identify("locations", 1))
                key = 1401 if row["difference"] == -1 else 1601
                require(row["before"]["lot"] == row["after"]["lot"] == identify("inventory_items", key))


def verify_volume(lab, reject_write):
    earlier, later = (encode(fixture(later=side)).encode() for side in (False, True))
    start = monotonic()
    delta = compare_snapshots(earlier, later)
    require(delta["lots"] == delta["placements"] == dict(before=32000, after=31920, new_packed_units=80,
                                                         excess=0, short=0, unresolved_keys=0))
    require(not delta["review"] and not delta["publish_allowed"] and not delta["promotion_allowed"])
    require(delta["streams"]["orders"]["added"] == 100)
    # Verify each shipped line by original key even when there are no residuals.
    first = opening_plan(earlier)
    identify = identity(first["runs"][0]["installation"])
    expected = [dict(lot=identify("inventory_items", i), order=identify("orders", i),
                     allocation=identify("order_item_allocations", i), line=identify("order_items", i),
                     placement=identify("inventory_locations", i), quantity=2) for i in range(1, 41)]
    require(delta["packing_deductions"] == sorted(expected, key=lambda row: row["order"]))
    require(delta["streams"]["sync_queue"] == dict(retained=2000, changed=0, removed=0, added=0))
    final = opening_plan(later)
    repeat = opening_plan(later)
    require(final == repeat)
    require(_cost(first) == Decimal("25.6000") and _cost(final) == Decimal("25.5360"))
    summary = receipt(final)
    require(summary["controls"]["unknown_cost_units"] == 6384 and summary["controls"]["legacy_cost_units"] == 25536)
    require(summary["custody"] == dict(ordered=200, reserved=120, picked=0, uncovered=0, bridge=0, historical=80))
    require(not summary["fenced_lines"] and not summary["exception_counts"])
    translated = monotonic() - start
    for index, plan in enumerate((first, final, repeat)):
        db = f"bv_m2_opening_volume_{index}"
        lab.create_db(db)
        lab.migrate(db)
        lab.grants(db)
        started = monotonic()
        expected = receipt(first) if index == 0 else summary
        require(_apply(lab, db, plan) == expected)
        verify_volume_rows(lab, db, later=index != 0)
        # A later observation cannot overwrite the sealed baseline.
        if index == 0:
            reject_write(lambda: _apply(lab, db, final))
        require(_apply(lab, db, plan) == expected)
        verify_volume_rows(lab, db, later=index != 0)
        print(f"Fictional volume database {index + 1} applied, rechecked and replayed in {monotonic() - started:.2f}s.")
    shifted = encode(fixture(later=True, shifted=True)).encode()
    disputed = compare_snapshots(earlier, shifted)
    require(disputed["lots"] == disputed["placements"] == dict(delta["lots"], excess=1, short=1, unresolved_keys=2))
    require(disputed["review"] == dict(unexplained_lots=2, unexplained_placements=2))
    verify_shift(disputed, first["runs"][0]["installation"])
    altered = opening_plan(shifted)
    require(receipt(altered)["controls"] == summary["controls"] and _cost(altered) == _cost(final))
    db = "bv_m2_opening_volume_disputed"
    lab.create_db(db)
    lab.migrate(db)
    lab.grants(db)
    # A sealed plan can faithfully represent an incorrect source. The independent
    # SQL check must detect the shift even when all the aggregate controls pass.
    require(_apply(lab, db, altered) == receipt(altered))
    expect_rejection(lambda: verify_volume_rows(lab, db, later=True))
    print(f"Fictional volume translation and comparison took {translated:.2f}s. "
          "2000 lots, 100 orders, 80 shipped units, 120 reserved. No operational postings.")
