"""Project stable catalog and build keys without copying private project names."""

from values import integer, require, token

FIELDS = {
    "parts": ("part_id", "part_num", "bricklink_part_num"),
    "colors": ("color_id", "color_name", "rgb_hex"),
    "sets": ("set_id", "set_num"),
    "minifigs": ("minifig_id", "minifig_num"),
    "build_projects": ("build_project_id",),
    "color_mappings": ("mapping_id", "bricklink_color_id", "source_system", "source_color_id"),
}


def stage_catalog(tables, identify):
    rows = []
    exceptions = []
    indexes = {}
    for stream, fields in FIELDS.items():
        indexes[stream] = {r[fields[0]]: r for r in tables[stream]}
        for key, row in indexes[stream].items():
            source = identify(stream, key)
            entry = dict(source=source, stream=stream)
            if stream == "color_mappings":
                require(row["source_system"] in ("rebrickable", "ldraw", "leocad"))
                target = integer(row["bricklink_color_id"], 0)
                entry.update(system=row["source_system"], external=integer(row["source_color_id"], 0),
                             color=identify("colors", target))
                if target not in indexes["colors"]:
                    exceptions.append(dict(source=source, reason="missing_color_target"))
            else:
                for field in fields[1:]:
                    value = row[field]
                    if field != "bricklink_part_num" or value is not None:
                        token(value, 100)
                    entry[field] = value
            rows.append(entry)

    numbers = {stream: {row[FIELDS[stream][1]] for row in tables[stream]}
               for stream in ("sets", "minifigs")}
    for row in tables["inventory_items"]:
        source = identify("inventory_items", row["inventory_id"])
        kind = row["item_type"]
        if kind == "PART":
            part = indexes["parts"].get(row["part_id"])
            if not part or row["item_no"] not in (part["part_num"], part["bricklink_part_num"]):
                exceptions.append(dict(source=source, reason="unresolved_part_number"))
            if row["color_id"] not in indexes["colors"]:
                exceptions.append(dict(source=source, reason="unresolved_stock_color"))
        elif kind in ("SET", "MINIFIG"):
            if row["item_no"] not in numbers["sets" if kind == "SET" else "minifigs"]:
                exceptions.append(dict(source=source, reason="unresolved_catalog_number"))
        else:
            exceptions.append(dict(source=source, reason="catalog_mapping_required"))
    for row in tables["reserved_inventory"]:
        if row["build_project_id"] not in indexes["build_projects"]:
            exceptions.append(dict(source=identify("reserved_inventory", row["reservation_id"]),
                                   reason="missing_build_project"))
    return dict(rows=rows, exceptions=exceptions)
