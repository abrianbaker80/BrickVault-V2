"""Invented extracts with independently specified balances and custody."""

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


def deletion_example():
    """One completed request with no wire record and one stale historical binding."""
    bundle = example()
    queue = bundle["sources"]["sync_queue"]
    first, = queue["rows"]
    first.update(operation="DELETE", attempt_operation="DELETE", attempt_inventory_id=888)
    queue["rows"].append(dict(first, queue_id=12, inventory_id=None, retry_count=0,
                              has_dispatch_attempt=False, attempt_operation=None,
                              attempt_inventory_id=None, has_remote_result=False, has_processed_at=False))
    queue.update(count=2, checksum=digest(queue["rows"]))
    return bundle


def reloaded_shipments():
    """A later reload reused two local keys. Only one old listing survives."""
    bundle = example()
    sources = bundle["sources"]
    order = dict(sources["orders"]["rows"][0], order_id=16, bl_order_id=502,
                 date_ordered="2025-12-10T10:00:00", packed_at="2025-12-10T12:00:00",
                 shipped_at="2025-12-11T09:00:00", order_status="completed", total_amount="8.00")
    sources["orders"]["rows"].append(order)
    entries = []
    for key, local, remote, destination in ((62, 12, 999, 11), (63, 13, 888, None)):
        line = dict(sources["order_items"]["rows"][0], order_item_id=key, order_id=16,
                    inventory_id=local, bl_inventory_id=remote, quantity_packed=1,
                    quantity_picked=1, quantity_reserved=0)
        sources["order_items"]["rows"].append(line)
        original = dict(inventory_id=local, bl_inventory_id=remote, item_type="PART",
                        item_no="Fiction-1", condition="U", color_id=2)
        replacement = dict(inventory_id=local, bl_inventory_id=1000 + local, item_type="SET",
                           item_no="Sample-2", condition="U", color_id=None)
        entries.append(dict(order_item_id=key, line_sha256=digest(line), order_sha256=digest(order),
                            original=original, replacement=replacement, destination_id=destination))
    for name in ("orders", "order_items"):
        stream = sources[name]
        stream.update(count=len(stream["rows"]), checksum=digest(stream["rows"]))
    controls = bundle["controls"]
    controls["custody"].update(ordered=3, picked=2, packed=2)
    controls["money"]["line_price"].update({"62": "4.0000", "63": "4.0000"})
    controls["money"]["total_and_shipping"]["16"] = ["8.00", "0.00"]
    review = dict(format="shipment-links-1", installation=uid(100), entries=entries,
                  archive_sha256=digest("fictional prior inventory"), audit_sha256=digest("fictional audit"),
                  reloaded_at="2026-01-01T10:00:00")
    return bundle, review


def listing_example():
    """A cached quantity matches V1's order arithmetic despite a build hold."""
    bundle = example()
    key = "bricklink_store_inventory_cache"
    rows = history_and_pending()[key]
    bundle["sources"][key].update(count=len(rows), checksum=digest(rows), rows=rows)
    return bundle


def changed_asks_example():
    """Two revised asking prices. Only one has a matching history entry."""
    bundle = example()
    bundle.update(snapshot=uid(165), captured_at="2026-01-04T10:00:00Z",
                  database_sha256=digest("price example database"), archive_sha256=digest("price example archive"))
    sources = bundle["sources"]
    prices = {11: "4.0001", 12: "9.5000"}
    for lot in sources["inventory_items"]["rows"]:
        key = lot["inventory_id"]
        if key in prices:
            lot["price_per_unit"] = prices[key]
    expected = bundle["controls"]["money"]["lot_cost_and_price"]
    expected["11"] = ["1.2320", "4.0001"]
    expected["12"] = [None, "9.5000"]
    sources["price_history"]["rows"].append(dict(price_history_id=81, inventory_id=12, old_price="9.0000",
                                                  new_price="9.5000", changed_at="2026-01-03T10:00:00"))
    for name in ("inventory_items", "price_history"):
        rows = sources[name]["rows"]
        sources[name].update(count=len(rows), checksum=digest(rows))
    return bundle


def delta_example(*, wrong_bin=False):
    """A later capture after one shipment, optionally debited from the wrong bin."""
    bundle = example()
    bundle.update(snapshot=uid(104 if wrong_bin else 103), captured_at="2026-01-04T10:00:00Z",
                  database_sha256=digest(["later example database", wrong_bin]),
                  archive_sha256=digest(["later example archive", wrong_bin]))
    sources = bundle["sources"]
    lots = {row["inventory_id"]: row for row in sources["inventory_items"]["rows"]}
    bins = {row["inventory_location_id"]: row for row in sources["inventory_locations"]["rows"]}
    lots[11]["quantity"] = 2
    if wrong_bin:
        # Both active claims stay on placement 31. Consumption always references 32.
        bins[31]["quantity"] = 1
    else:
        bins[32]["quantity"] = 0

    packed = "2026-01-03T11:00:00"
    shipment = {
        "orders": (17, 503, "in", "shipped", "2026-01-03T10:00:00", packed, "2026-01-03T12:00:00",
                   "4.00", "0.00", True),
        "order_items": (63, 17, 11, None, 999, "PART", "Fiction-1", 2, "U", 1, "4.0000", 0, 1, 1),
        "order_item_allocations": (73, 63, 32, 1, 1, 1, False, None, packed),
    }
    for name, values in shipment.items():
        sources[name]["rows"].append(dict(zip(FIELDS[name], values, strict=True)))
    for name in ("inventory_items", "inventory_locations", *shipment):
        rows = sources[name]["rows"]
        sources[name].update(count=len(rows), checksum=digest(rows))

    controls = bundle["controls"]
    controls["stock"].update(recorded_units=4, placed_units=4, legacy_cost_units=2,
                             paid_value_by_currency={"USD": "4.00", "CAD": "2.46"})
    controls["custody"].update(ordered=2, picked=1, packed=1, consumed_at_packing=1)
    controls["money"]["line_price"]["63"] = "4.0000"
    controls["money"]["total_and_shipping"]["17"] = ["4.00", "0.00"]
    return bundle


def packing_example(*, later=False):
    """A shipped figure and a shipped part drawn from two bins before either capture."""
    from controls import source_controls

    bundle = example()
    bundle.update(snapshot=uid(109 if later else 108),
                  captured_at="2026-01-06T12:00:00Z" if later else "2026-01-05T12:00:00Z",
                  database_sha256=digest(["packing database", later]),
                  archive_sha256=digest(["packing archive", later]))
    sources = bundle["sources"]

    def add(name, *values):
        sources[name]["rows"].append(dict(zip(FIELDS[name], values, strict=True)))

    created = "2026-01-01T09:00:00"
    packed = "2026-01-03T11:00:00"
    add("inventory_items", 14, None, None, "MINIFIG", "Figure-3", "U", None, False, False,
        0, 21, None, "2.0000", None, "USD", "import", 1014, created)
    add("inventory_items", 15, 1, 2, "PART", "Fiction-1", "N", None, False, False,
        0, 21, None, "1.0000", None, "USD", "import", None, created)
    add("inventory_locations", 35, 14, 21, 0, True)
    add("inventory_locations", 36, 15, 21, 0, True)
    add("inventory_locations", 37, 15, 22, 0, False)
    add("orders", 17, 503, "in", "shipped", "2026-01-03T10:00:00", packed, "2026-01-03T12:00:00",
        "7.00", "0.00", True)
    add("order_items", 63, 17, 14, None, 1014, "MINIFIG", "Figure-3", 0, "U", 1, "2.0000", 0, 1, 1)
    add("order_items", 64, 17, 15, None, 1015, "PART", "Fiction-1", 2, "N", 5, "1.0000", 0, 5, 5)
    for key, line, placement, count in ((73, 63, 35, 1), (74, 64, 36, 2), (75, 64, 37, 3)):
        add("order_item_allocations", key, line, placement, count, count, count, False, None, packed)
    add("sync_queue", 11, 15, "DELETE", "COMPLETED", 1, True, "DELETE", 1015, True, True)
    tables = {name: data["rows"] for name, data in sources.items() if "rows" in data}
    for name, rows in tables.items():
        sources[name].update(count=len(rows), checksum=digest(rows))
    bundle["controls"] = source_controls(tables)
    return bundle


def history_and_pending():
    when = "2026-01-01T10:00:00"
    return {
        "price_history": [
            dict(price_history_id=81, inventory_id=11, old_price="3.7500", new_price="4.0000", changed_at=when),
        ],
        "smart_pricing_history": [
            dict(smart_pricing_history_id=82, item_type="PART", item_no="Fiction-1", color_id=2, condition="U",
                 currency_code="CAD", classification="ANCHOR", recommended_price="4.2500",
                 previous_recommended_price="4.1250", recorded_at=when, review_required=True,
                 review_status="pending", reviewed_at=None),
        ],
        "bricklink_store_inventory_cache": [
            dict(bl_inventory_id=key, quantity=quantity, last_refreshed_at=when + "+00:00")
            for key, quantity in ((999, 2), (1012, 1), (1013, 1))
        ],
        "inventory_workbench_operation_rows": [
            dict(row_id=83, operation_id=uid(4), inventory_id=11, success=True, has_before_state=True,
                 has_after_state=True, has_sync_result=False),
        ],
        "inventory_repricing_jobs": [
            dict(job_id=uid(8), status="completed", phase="completed", total_items=3, processed_items=3,
                 succeeded_items=2, failed_items=0, skipped_items=1, attempt_count=1,
                 has_terminal_result=True, has_completed_at=True),
        ],
        "bricklink_notification_events": [
            dict(notification_event_row_id=84, processing_status="received"),
            dict(notification_event_row_id=85, processing_status="processed"),
        ],
    }
