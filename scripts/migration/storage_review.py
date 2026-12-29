"""Reconstruct private storage decisions from one verified restore. No write path."""

from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path
import re

from archive_evidence import scan
from observer import guarded
from opening import opening_plan
from snapshot import RESTORED, decode, digest, identity
from values import require

# No free-form notes, user preferences, credentials, or unrelated application
# settings are returned. Only the same five keys read by the V1 recommender.
_FIELDS = {
    "locations": """location_id,location_code,location_name,location_type,parent_location_id,
        full_path,is_archived,sort_order,capacity_quantity,max_skus,allow_new,allow_used,
        accepts_parts,accepts_minifigs,accepts_sets,allow_color_mixing_override,allow_part_mixing_override,
        dimensions_length_mm::text,dimensions_width_mm::text,dimensions_height_mm::text,
        concat_ws(' ',location_code,location_name,full_path,notes) ~* '(smoke-bin-|smk-)' AS test_marker""",
    "parts": """part_id,part_num,bricklink_part_num,category_id,dimensions_length_mm::text,
        dimensions_width_mm::text,dimensions_height_mm::text""",
    "colors": "color_id",
    "category_packing_ratios": "category_id,packing_efficiency::text,packing_efficiency_loose::text",
    "category_height_rules": "category_id,height_type",
    "location_color_preferences": "location_id,color_id,preference_type",
    "location_part_color_locks": "location_id,part_num,color_id",
    "location_code_aliases": "alias_id,location_id,alias_code,retired_at::text,expires_at::text",
    "app_settings": "setting_key,setting_value",
}
_DEFAULTS = {"location_allow_color_mixing": False, "location_allow_part_mixing": False,
             "location_prefer_consolidation": True, "location_max_bin_fill_percent": 90,
             "location_practical_volume_mode": True}
_GROUPS = {"room", "cabinet", "shelf", "area", "closet", "wall", "door"}


def _query():
    from source_map import SOURCES
    statements = ["BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;",
                  "SET LOCAL search_path=pg_catalog; SET LOCAL TIME ZONE 'UTC';",
                  "SET LOCAL DateStyle='ISO, YMD'; SET LOCAL extra_float_digits=3;"]
    for table, fields in _FIELDS.items():
        where = ""
        if table == "app_settings":
            where = " WHERE setting_key IN (" + ",".join(f"'{key}'" for key in _DEFAULTS) + ")"
        order = ",".join(SOURCES[table].key)
        statements.append(f"""SELECT json_build_array('{table}',row_to_json(r)) FROM
            (SELECT {fields} FROM public.{table}{where} ORDER BY {order}) r;""")
    return "\n".join([*statements, "COMMIT;"])


def _rows(text):
    tables = {name: [] for name in _FIELDS}
    for line in text.splitlines():
        name, row = decode(line)
        require(name in tables and isinstance(row, dict))
        if name == "app_settings":
            require(row["setting_key"] in _DEFAULTS)
        tables[name].append(row)
    return tables


def _settings(rows):
    values = {r["setting_key"]: r["setting_value"] for r in rows}
    require(len(values) == len(rows) and values.keys() <= _DEFAULTS.keys())
    result = {}
    for key, fallback in _DEFAULTS.items():
        value = fallback
        source = "absent"
        if key in values:
            source = "stored"
            text = (values[key] or "").strip().casefold()
            if type(fallback) is bool:
                if text in ("true", "false", "1", "0", "yes", "no", "on", "off"):
                    value = text in ("true", "1", "yes", "on")
                else:
                    value, source = None, "review"
            else:
                value = _exact(text, 1, 100, 1)
                if value is None:
                    source = "review"
        result[key] = {"value": value, "source": source}
    return result


def _exact(raw, minimum, maximum, factor):
    # Never round a source measurement into a different fit or fill decision.
    if not isinstance(raw, str) or len(raw) > 40:
        return None
    try:
        value = Decimal(raw)
    except InvalidOperation:
        return None
    if not value.is_finite() or not minimum <= value <= maximum:
        return None
    if len(value.as_tuple().digits) > 24:
        return None
    scaled = value * factor
    return int(scaled) if scaled == scaled.to_integral_value() else None


def _dimensions(row, warnings):
    source = [row["dimensions_" + axis + "_mm"] for axis in ("length", "width", "height")]
    if all(value is None for value in source):
        warnings.append("unmeasured")
        return None
    if any(_exact(value, Decimal("0.01"), 100000, 100) is None for value in source):
        warnings.append("review_dimensions")
    return source


def _ratio(row):
    original = row["packing_efficiency"]
    loose = row["packing_efficiency_loose"]
    base = "0.65" if original is None else original
    return dict(base=original, loose=loose, stacked_percent=_exact(base, Decimal("0.01"), 1, 100),
                loose_percent=_exact(base if loose is None else loose, Decimal("0.01"), 1, 100))


def _label(raw):
    # Validate the printed token before case folding. Whitespace and non-ASCII
    # characters cannot be silently converted into a different registered code.
    return raw.upper() if raw and re.fullmatch("[A-Za-z0-9][A-Za-z0-9._-]{0,47}", raw) else ""


def _classify(tables, identify):
    settings = _settings(tables["app_settings"])
    locations = {row["location_id"]: row for row in tables["locations"]}
    require(len(locations) == len(tables["locations"]))
    parents = {row["parent_location_id"] for row in locations.values()}
    aliases = tables["location_code_aliases"]
    codes = defaultdict(set)
    for key, row in locations.items():
        if label := _label(row["location_code"]):
            codes[label].add(key)
    for alias in aliases:
        label = _label(alias["alias_code"])
        if alias["retired_at"] is None and label:
            codes[label].add(alias["location_id"])

    def reference(key):
        return identify("locations", key) if key in locations else None

    def location(key, row):
        warnings = []
        path, cabinets, drawers, seen = [], [], [], set()
        cabinet_code = None
        cursor = key
        while cursor is not None:
            if cursor in seen or cursor not in locations:
                warnings.append("invalid_ancestry")
                break
            seen.add(cursor)
            node = locations[cursor]
            if node["is_archived"] and cursor != key:
                warnings.append("archived_parent")
            name, role = node["location_name"] or "", (node["location_type"] or "").casefold()
            if not name.strip() or not role.strip() or node["is_archived"] is None:
                warnings.append("incomplete_location")
            if cursor != key and role == "cabinet":
                cabinets.append(name)
                cabinet_code = _label(node["location_code"])
            if cursor != key and role == "drawer":
                if cabinets:
                    warnings.append("invalid_ancestry")
                drawers.append((_label(node["location_code"]), name))
            path.append(name)
            cursor = node["parent_location_id"]
        path.reverse()
        stored_path = row["full_path"] or ""
        if "/".join(path) != stored_path or any("/" in segment for segment in path):
            warnings.append("review_path")
        code = _label(row["location_code"])
        if not code:
            warnings.append("review_label")
        elif len(codes[code]) != 1:
            warnings.append("conflicting_label")
        if row["is_archived"]:
            kind = "archived"
        elif row["test_marker"] or "unassigned" in ((row["location_name"] or "").casefold(), stored_path.casefold()):
            kind = "placeholder"
        elif key in parents or (row["location_type"] or "").casefold() in _GROUPS:
            kind = "container"
        else:
            kind = "bin"

        flags = {"part": row["accepts_parts"], "minifigure": row["accepts_minifigs"], "set": row["accepts_sets"]}
        accepted = [label for label, enabled in flags.items() if enabled is True]
        # Explicit permission for all three legacy types still excludes other
        # catalog classes. Missing flags and an empty list never imply "any".
        profile = ("+".join(accepted) if kind == "bin" and accepted
                   and all(type(value) is bool for value in flags.values()) else None)
        conditions = [k for k in ("new", "used") if row["allow_" + k] is not False]
        coords = re.search(r"-D([0-9]{1,6})-B([0-9]{1,6})$", code)
        address = None
        # V1 ranked by path segment two, even if that segment was an area.
        # Retain that observation separately from the physical cabinet.
        legacy_key = stored_path.split("/")[1] if "/" in stored_path else None
        if kind == "bin" and coords:
            drawer_code = code.rsplit("-B", 1)[0]
            drawer_number = re.fullmatch(r"drawer[ _-]*([0-9]{1,6})", drawers[0][1], re.I) if drawers else None
            if (len(drawers) != 1 or drawers[0][0] != drawer_code or cabinet_code != code[:coords.start()]
                    or drawer_number and int(drawer_number[1]) != int(coords[1])):
                warnings.append("review_drawer_hierarchy")
        if kind == "bin" and (len(cabinets) != 1 or cabinets[0] != legacy_key):
            warnings.append("review_cabinet_hierarchy")
        if (kind == "bin" and coords and len(cabinets) == 1 and cabinets[0] == legacy_key
                and not {"incomplete_location", "invalid_ancestry", "archived_parent", "review_path",
                         "review_drawer_hierarchy", "review_label",
                         "conflicting_label"}.intersection(warnings)
                and len(cabinets[0]) <= 48 and cabinets[0].strip() == cabinets[0] and cabinets[0]
                and all(int(x) > 0 for x in coords.groups())):
            address = dict(cabinet=cabinets[0], drawer=int(coords[1]), slot=int(coords[2]))
        if kind == "bin":
            if profile is None:
                warnings.append("review_storage_profile")
            if not conditions:
                warnings.append("no_condition_allowed")
            if address is None:
                warnings.append("review_address")
            if row["max_skus"] is not None and not 1 <= row["max_skus"] <= 1000000:
                warnings.append("review_sku_limit")
            if row["capacity_quantity"] is not None and row["capacity_quantity"] < 1:
                warnings.append("review_piece_limit")
            if row["sort_order"] is None or not 0 <= row["sort_order"] <= 999999:
                warnings.append("review_sort_order")
        mixing = {}
        for axis in ("part", "color"):
            field = "allow_" + axis + "_mixing"
            override = row[field + "_override"]
            mixing[axis] = dict(override=override, effective=settings["location_" + field]["value"]
                                if override is None else override)
        return dict(source=reference(key), kind=kind, path=path, code=row["location_code"],
                    legacy_cabinet_key=legacy_key, cabinet_ancestors=list(reversed(cabinets)),
                    address=address, dimensions_mm=_dimensions(row, warnings),
                    piece_limit=row["capacity_quantity"], sku_limit=row["max_skus"],
                    sort_order=row["sort_order"], storage_types=accepted, storage_profile=profile,
                    storage_flags=flags, conditions=conditions,
                    mixing=mixing, issues=warnings)

    bins = [location(key, row) for key, row in locations.items()]
    addresses = defaultdict(list)
    active_bins = {row["source"] for row in bins if row["kind"] == "bin"}
    for row in bins:
        if row["address"] and row["kind"] == "bin":
            addr = row["address"]
            addresses[addr["cabinet"].upper(), addr["drawer"], addr["slot"]].append(row)
    for matches in addresses.values():
        if len(matches) > 1:
            for row in matches:
                row["issues"].append("conflicting_slot")
    ratios = {r["category_id"]: _ratio(r) for r in tables["category_packing_ratios"]}
    parts, numbers = [], defaultdict(set)
    for row in tables["parts"]:
        key, category = row["part_id"], row["category_id"]
        source = identify("parts", key)
        for value in (row["part_num"], row["bricklink_part_num"]):
            if value:
                numbers[value].add(source)
        warnings = []
        ratio = ratios.get(category)
        if ratio and None in (ratio["loose_percent"], ratio["stacked_percent"]):
            warnings.append("review_packing_precision")
        parts.append(dict(source=source, category=category, dimensions_mm=_dimensions(row, warnings),
                          ratio_source="category" if ratio and (ratio["base"] is not None or ratio["loose"] is not None)
                          else "fallback",
                          loose_percent=ratio["loose_percent"] if ratio else 65,
                          stacked_percent=ratio["stacked_percent"] if ratio else 65, issues=warnings))

    colors = {row["color_id"] for row in tables["colors"]}
    restrictions = []
    for name in ("location_part_color_locks", "location_color_preferences"):
        for row in tables[name]:
            warnings = []
            key, color = row["location_id"], row["color_id"]
            target = reference(key)
            if target not in active_bins:
                warnings.append("inactive_location")
            if color not in colors:
                warnings.append("unmapped_color")
            if name == "location_part_color_locks":
                matches = numbers[row["part_num"]]
                if len(matches) != 1:
                    warnings.append("unresolved_lock_part")
                detail = dict(kind="lock", part=next(iter(matches)) if len(matches) == 1 else None)
            else:
                detail = dict(kind="preference", preference=row["preference_type"])
            source = identify(name, key) if name == "location_part_color_locks" else identify(name, key, color)
            restrictions.append(dict(source=source, location=target, color=identify("colors", color) if color in colors else None,
                                     issues=warnings, **detail))

    labels = []
    for row in aliases:
        target = reference(row["location_id"])
        state = ("retired" if row["retired_at"] else "review_expiry" if row["expires_at"] else "review")
        if target not in active_bins:
            state = "inactive"
        label = _label(row["alias_code"])
        if not label:
            state = "invalid_label"
        elif state not in ("retired", "inactive") and len(codes[label]) > 1:
            state = "conflict"
        labels.append(dict(source=identify("location_code_aliases", row["alias_id"]), location=target,
                           label=row["alias_code"], status=state))
    return dict(settings=settings, locations=bins, parts=parts, category_ratios={str(k): v for k, v in ratios.items()},
                height_rules=tables["category_height_rules"], restrictions=restrictions, aliases=labels,
                dispositions=dict(Counter(row["kind"] for row in bins)), active=False, publish_allowed=False)


def review_storage(read, capture, *, release):
    """Return a private review record. No settings or inventory are written."""
    require(isinstance(release, str) and re.fullmatch("[0-9a-f]{40}", release) and release != "0" * 40)
    data, proof = capture
    plan = opening_plan(data, **proof)
    bundle = decode(data)
    require(bundle["format"] == RESTORED)
    entries = {name: bundle["sources"][name] for name in _FIELDS}
    expected = {name: bundle["archive_roots"][name] for name in _FIELDS}
    query = guarded(read)
    probe = Path(__file__).with_name("probe.sql").read_text(encoding="utf-8")

    def check():
        require(query(probe).encode() == proof["probe_data"])
        roots, _ = scan(query, entries)
        if roots != expected:
            raise ValueError("Storage evidence no longer matches this capture")

    check()
    result = query(_query())
    require(query(_query()) == result)
    check()
    tables = _rows(result)
    for name, rows in tables.items():
        if name != "app_settings":
            require(len(rows) == entries[name]["count"])
    return dict(format="brickvault-storage-review-v1", release=release, release_source="caller",
                plan_sha256=plan["runs"][0]["plan_sha256"], archive_roots=expected,
                **_classify(tables, identity(bundle["installation"])))
