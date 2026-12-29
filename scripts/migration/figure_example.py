"""Fictional inspection records for a repair between two captures."""

from controls import source_controls
from examples import example, uid
from snapshot import FIELDS, digest


def figure_example(*, later=False):
    """One unit completes and a new bag arrives. Two bags remain held."""
    bundle = example()
    bundle.update(snapshot=uid(161 if later else 160),
                  captured_at="2026-01-06T12:00:00Z" if later else "2026-01-05T12:00:00Z",
                  database_sha256=digest(["inspection database", later]),
                  archive_sha256=digest(["inspection archive", later]))
    sources = bundle["sources"]

    def add(name, *values):
        sources[name]["rows"].append(dict(zip(FIELDS[name], values, strict=True)))

    # Intake 1 produced two individual bags. Only unit 2 ever completes.
    add("pending_minifigures", uid(5), uid(1), 1, "Figure-3", "U", "awaiting_parts", None, None, None, None)
    if later:
        add("inventory_mutation_requests", uid(51), True, True)
        add("inventory_mutation_requests", uid(52), True, True)
        add("pending_minifigures", uid(50), uid(1), 2, "Figure-3", "U", "completed",
            uid(51), 15, 15, "2026-01-06T09:30:00+00:00")
        add("pending_minifigures", uid(53), uid(52), 1, "Figure-3", "U", "awaiting_parts", None, None, None, None)
        add("inventory_items", 15, None, None, "MINIFIG", "Figure-3", "U", None, False, False,
            1, 22, None, "3.0000", None, "USD", "manual", None, "2026-01-06T09:30:00")
        add("inventory_locations", 35, 15, 22, 1, True)
    else:
        add("pending_minifigures", uid(50), uid(1), 2, "Figure-3", "U", "awaiting_parts", None, None, None, None)
    tables = {name: data["rows"] for name, data in sources.items() if "rows" in data}
    for name in ("inventory_mutation_requests", "inventory_items", "inventory_locations", "pending_minifigures"):
        rows = tables[name]
        sources[name].update(count=len(rows), checksum=digest(rows))
    bundle["controls"] = source_controls(tables)
    return bundle
