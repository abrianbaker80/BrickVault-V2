"""Two invented extracts with independently specified balances and custody."""

from uuid import UUID

from snapshot import FORMAT, FIELDS, digest
from source_map import SOURCES


def uid(number):
    return str(UUID(int=number))


def example(*, interrupted=False):
    tables = {name: [] for name in FIELDS}

    def add(name, *values):
        tables[name].append(dict(zip(FIELDS[name], values, strict=True)))

    when = "2026-01-01T10:00:00"
    add("parts", 1, "Fiction-1", None)
    add("colors", 2, "Example Blue", "0000FF")
    add("color_mappings", 3, 2, "ldraw", 22)
    add("sets", 4, "Sample-2")
    add("minifigs", 5, "Figure-3")
    add("build_projects", 51)
    add("locations", 21, "A-01", None, False)
    add("locations", 22, "A-02", None, False)
    add("inventory_items", 11, 1, 2, "PART", "Fiction-1", "U", None, False, False,
        3, 21, "1.2320", "4.0000", "1.23", "CAD", "import", 999, when)
    for key, contents in ((12, True), (13, False)):
        add("inventory_items", key, None, None, "SET", "Sample-2", "U", "C", contents, contents,
            1, 22, None, "9.0000", "2.00", "USD", "manual", 1000 + key, when)
    add("inventory_locations", 31, 11, 21, 2, True)
    add("inventory_locations", 32, 11, 22, 1, False)
    add("inventory_locations", 33, 12, 22, 1, True)
    add("inventory_locations", 34, 13, 22, 1, True)
    add("reserved_inventory", 41, 51, 11, 31, 1, 2, 1, "BORROWED", None, None, None)
    add("orders", 15, 501, "in", "paid", when, None, None, "4.00", "0.00", False)
    add("order_items", 61, 15, 11, None, 999, "PART", "Fiction-1", 2, "U", 1, "4.0000", 1, 0, 0)
    add("order_item_allocations", 71, 61, 31, 1, 0, 0, False, None, None)
    add("sync_queue", 10, 11, "UPDATE", "COMPLETED", 1, True, "UPDATE", 999, True, True)
    add("inventory_mutation_requests", uid(1), True, True)
    add("inventory_workbench_operations", uid(4), "completed", 1, 1, 1, 0)
    if interrupted:
        add("orders", 16, 502, "in", "packed", when, when, None, "4.00", "0.00", False)
        add("order_items", 62, 16, 11, None, 999, "PART", "Fiction-1", 2, "U", 1, "4.0000", 0, 1, 1)
        add("order_item_allocations", 72, 62, 31, 1, 1, 1, False, None, when)
        add("order_fulfillment_steps", 12, uid(2), 16, "TRACKING", "IN_PROGRESS", 1, False, False)
        add("pending_minifigures", uid(5), uid(1), 1, "Figure-3", "U", "awaiting_parts",
            None, None, None, None)
        add("client_inventory", uid(6), uid(1), 1)
        add("client_workbench", uid(7), uid(4))
        add("inventory_sync_acknowledgements", uid(3), 10, 11, "dispatch", True, True)

    sources = {}
    for name, spec in SOURCES.items():
        if name == "inventory_sync_acknowledgements" and not interrupted:
            continue
        # Surrogates for private source metadata, never evidence of a DB capture.
        entry = dict(key=list(spec.key), definition_sha256=digest(["fiction", name, FIELDS.get(name)]),
                     count=len(tables.get(name, [])), checksum=digest(tables.get(name, [])))
        if name in tables:
            entry["rows"] = tables[name]
        sources[name] = entry
    controls = {
        "money": {
            "lot_cost_and_price": {"11": ["1.2320", "4.0000"], "12": [None, "9.0000"], "13": [None, "9.0000"]},
            "line_price": {"61": "4.0000"},
            "total_and_shipping": {"15": ["4.00", "0.00"]},
        },
        "stock": dict(recorded_units=5, placed_units=5, active_build_units=1,
                      retained_zero_bindings=0, unknown_cost_units=2, legacy_cost_units=3,
                      paid_value_by_currency={"USD": "4.00", "CAD": "3.69"}),
        "custody": dict(ordered=2 if interrupted else 1, picked=int(interrupted),
                        packed=int(interrupted), active_reservations=1,
                        consumed_at_packing=int(interrupted), shortages=0, awaiting_parts=int(interrupted)),
    }
    if interrupted:
        controls["money"]["line_price"]["62"] = "4.0000"
        controls["money"]["total_and_shipping"]["16"] = ["4.00", "0.00"]
    return dict(format=FORMAT, installation=uid(100), snapshot=uid(102 if interrupted else 101),
                captured_at="2026-01-02T10:00:00Z", database_sha256=digest("example database"),
                migration_sha256=digest(["example migration history", interrupted]),
                archive_sha256=digest(["example archive", interrupted]),
                schema_sha256=digest({k: v["definition_sha256"] for k, v in sources.items()}),
                sources=sources, controls=controls)
