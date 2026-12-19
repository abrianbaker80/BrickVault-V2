"""Stage V1 stock evidence without opening stock, valuing receipts or allocating orders.

The caller supplies a projected snapshot and stable source-key translator. Invalid
projections abort. Relational inconsistencies retain the evidence and block use
of the staged result through exceptions, including both sides of duplicate keys.
"""

from collections import Counter, defaultdict
from datetime import datetime
from operator import itemgetter
import re


FIELDS = {
    "inventory_items": (
        "inventory_id", "part_id", "color_id", "item_type", "item_no", "condition",
        "set_subcondition", "has_box", "has_instructions", "quantity", "location_id",
        "cost_per_unit", "price_per_unit", "price_paid", "price_currency", "price_source",
        "bl_inventory_id", "date_added",
    ),
    "inventory_locations": (
        "inventory_location_id", "inventory_id", "location_id", "quantity", "is_primary",
    ),
    "locations": ("location_id", "location_code", "parent_location_id", "is_archived"),
    "reserved_inventory": (
        "reservation_id", "build_project_id", "inventory_id", "inventory_location_id",
        "part_id", "color_id", "quantity_reserved", "reservation_type", "resolution",
        "resolved_at", "returned_at",
    ),
}

_ITEM_TYPES = (
    "PART", "MINIFIG", "SET", "BOOK", "GEAR", "CATALOG", "INSTRUCTION",
    "UNSORTED_LOT", "ORIGINAL_BOX",
)
_PRICE_SOURCES = (
    "manual", "bricklink_order", "personal_collection", "import", "automation",
    "brickeconomy_sync",
)
# V1's inventory service accepts a subset of three-letter currency codes.
_PAID_CURRENCIES = (
    "USD", "EUR", "GBP", "CAD", "AUD", "JPY", "CHF", "SEK", "NOK", "DKK",
    "PLN", "CZK", "HUF", "SGD", "HKD", "NZD", "MXN", "BRL", "ZAR", "INR",
)
_LOCAL_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,6})?"
)


def _integer(value, *, minimum=1, maximum=2**31 - 1):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError("Invalid stock integer")
    return value


def _boolean(value):
    if type(value) is not bool:
        raise ValueError("Invalid stock flag")
    return value


def _text(value, maximum):
    if (not isinstance(value, str) or not value.strip() or len(value) > maximum
            or not value.isprintable()):
        raise ValueError("Invalid stock text")
    return value


def _timestamp(value):
    # All projected timestamps are V1 local timestamps without a time zone.
    if value is not None:
        if not isinstance(value, str) or not _LOCAL_TIMESTAMP.fullmatch(value):
            raise ValueError("Invalid stock timestamp")
        try:
            datetime.fromisoformat(value)
        except ValueError:
            raise ValueError("Invalid stock timestamp") from None
    return value


def _rows(tables, table):
    key_name, fields = FIELDS[table][0], set(FIELDS[table])
    if not isinstance(tables.get(table), list):
        raise ValueError("Missing stock projection")
    index = {}
    for row in tables[table]:
        if not isinstance(row, dict) or row.keys() != fields:
            raise ValueError("Unexpected stock projection")
        key = _integer(row[key_name])
        if key in index:
            raise ValueError("Duplicate stock primary key")
        index[key] = row
    return [index[key] for key in sorted(index)]


def _money(row, totals):
    # These are numeric(10,4) and numeric(12,2) in V1. Preserve the source
    # strings and count paid value in exact hundredths regardless of currency.
    cost, price, paid = row["cost_per_unit"], row["price_per_unit"], row["price_paid"]
    currency = row["price_currency"]
    for value, pattern in (
        (cost, r"[0-9]{1,6}(\.[0-9]{1,4})?"),
        (price, r"[0-9]{1,6}(\.[0-9]{1,4})?"),
        (paid, r"[0-9]{1,10}(\.[0-9]{1,2})?"),
    ):
        if value is not None and (not isinstance(value, str) or not re.fullmatch(pattern, value)):
            raise ValueError("Invalid stock amount")
    if (not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency)
            or row["price_source"] not in _PRICE_SOURCES):
        raise ValueError("Invalid paid price metadata")
    if paid is not None:
        whole, _, fraction = paid.partition(".")
        totals[currency] += (int(whole) * 100 + int(fraction.ljust(2, "0"))) * row["quantity"]

    # V1 merges may weight any of these fields. Neither a merge nor a source
    # receipt can be established from this row. Only price_paid names a currency.
    return {
        "cost_per_unit": cost,
        "cost_basis": "unknown" if cost is None else "legacy_possibly_weighted",
        "cost_currency": None,
        "price_per_unit": price,
        "price_paid": paid,
        "price_currency": currency,
        "price_source": row["price_source"],
    }


def _lot(row, ref, flag, totals):
    source = ref("inventory_items", row["inventory_id"])
    kind, condition = row["item_type"], row["condition"]
    if kind not in _ITEM_TYPES or condition not in ("N", "U", "C", "I", "S", "B"):
        raise ValueError("Invalid stock identity")
    if condition not in ("N", "U"):
        flag("ambiguous_condition", source)
    part = ref("parts", row["part_id"], optional=True)
    color = ref("colors", row["color_id"], optional=True)
    if kind == "PART" and (part is None or color is None):
        flag("missing_part_identity", source)
    if kind != "PART" and (part is not None or color is not None):
        raise ValueError("Unexpected non-part identity")

    sub = row["set_subcondition"]
    box, manual = _boolean(row["has_box"]), _boolean(row["has_instructions"])
    if kind == "SET":
        if sub is None:
            flag("unknown_set_completeness", source)
        elif sub not in ("C", "B", "S"):
            raise ValueError("Invalid set completeness")
    elif sub is not None or box or manual:
        raise ValueError("Unexpected set contents")

    remote = row["bl_inventory_id"]
    if remote is not None:
        remote = str(_integer(remote, maximum=2**63 - 1))
    if row["date_added"] is None:
        flag("missing_stock_date", source)
    if row["price_currency"] not in _PAID_CURRENCIES:
        flag("unrecognized_paid_currency", source)
    return {
        "source": source, "item_type": kind, "item_no": _text(row["item_no"], 50),
        "part": part, "color": color,
        "color_state": "local" if color else ("unknown" if kind == "PART" else "inapplicable"),
        "condition": condition, "set_subcondition": sub,
        "has_box": box if kind == "SET" else None,
        "has_instructions": manual if kind == "SET" else None,
        "quantity": _integer(row["quantity"], minimum=0),
        "primary_location": ref("locations", row["location_id"], optional=True),
        "bl_inventory_id": remote, "date_added": _timestamp(row["date_added"]),
        "money": _money(row, totals),
    }


def _hold(row, ref, flag):
    source = ref("reserved_inventory", row["reservation_id"])
    kind, resolution = row["reservation_type"], row["resolution"]
    resolved, returned = _timestamp(row["resolved_at"]), _timestamp(row["returned_at"])
    if (kind not in ("BORROWED", "PERMANENT")
            or resolution not in (None, "RETURNED", "CONSUMED")
            or (resolution is None) != (resolved is None)
            or (resolution == "RETURNED") != (returned is not None)):
        raise ValueError("Invalid build reservation lifecycle")
    # Migration 085 leaves legacy permanent rows unresolved for review. Never
    # consume them here or count an already resolved row a second time.
    if (kind == "PERMANENT") != (resolution == "CONSUMED"):
        flag("ambiguous_build_resolution", source)
    return {
        "source": source, "project": ref("build_projects", row["build_project_id"]),
        "lot": ref("inventory_items", row["inventory_id"]),
        "placement": ref("inventory_locations", row["inventory_location_id"], optional=True),
        "part": ref("parts", row["part_id"]), "color": ref("colors", row["color_id"]),
        "quantity": _integer(row["quantity_reserved"]), "reservation_type": kind,
        "resolution": resolution, "resolved_at": resolved, "returned_at": returned,
        "active": resolution is None,
    }


def _check_locations(locations, flag):
    codes = Counter(loc["code"].casefold() for loc in locations.values()
                    if not loc["archived"] and loc["code"] is not None)
    # Walk each parent edge at most once, including cyclic hierarchies.
    usable = {}
    for source, loc in locations.items():
        if not loc["archived"] and loc["code"] is not None and codes[loc["code"].casefold()] > 1:
            flag("duplicate_location_code", source)
        path, current = set(), source
        while current in locations and current not in usable and current not in path:
            path.add(current)
            if locations[current]["archived"]:
                break
            current = locations[current]["parent"]
        valid = current is None or usable.get(current, False)
        for member in path:
            usable[member] = valid
            if not valid and not locations[member]["archived"]:
                flag("invalid_location_ancestry", member)
    return usable


def _check_duplicates(records, fields, reason, flag):
    key = itemgetter(*fields)
    counts = Counter(map(key, records))
    for row in records:
        if counts[key(row)] > 1:
            flag(reason, row["source"])


def stage_stock(tables, identify):
    """Return deterministic source balances and discrepancies, never saleable units."""
    if not isinstance(tables, dict):
        raise ValueError("Invalid stock projection")
    exceptions = set()

    def flag(reason, source):
        exceptions.add((reason, source))

    def ref(table, key, *, optional=False):
        if optional and key is None:
            return None
        return identify(table, _integer(key, minimum=0 if table == "colors" else 1))

    locations = {}
    for row in _rows(tables, "locations"):
        source = ref("locations", row["location_id"])
        code = row["location_code"]
        locations[source] = {
            "source": source, "code": None if code is None else _text(code, 20),
            "parent": ref("locations", row["parent_location_id"], optional=True),
            "archived": _boolean(row["is_archived"]),
        }
    usable = _check_locations(locations, flag)

    paid = Counter()
    lots = [_lot(row, ref, flag, paid) for row in _rows(tables, "inventory_items")]
    by_lot = {lot["source"]: lot for lot in lots}
    bound = [lot for lot in lots if lot["bl_inventory_id"] is not None]
    _check_duplicates(bound, ("bl_inventory_id",), "duplicate_remote_binding", flag)

    placements, distribution = {}, defaultdict(list)
    for row in _rows(tables, "inventory_locations"):
        source = ref("inventory_locations", row["inventory_location_id"])
        lot = ref("inventory_items", row["inventory_id"])
        location = ref("locations", row["location_id"])
        if lot not in by_lot:
            flag("orphan_placement", source)
        quantity = _integer(row["quantity"], minimum=0)
        if location not in locations or (quantity and not usable.get(location)):
            flag("unavailable_location", source)
        elif quantity and locations[location]["code"] is None:
            flag("missing_location_code", source)
        placements[source] = {
            "source": source, "lot": lot, "location": location,
            "quantity": quantity,
            "is_primary": _boolean(row["is_primary"]),
        }
        distribution[lot].append(placements[source])
    _check_duplicates(placements.values(), ("lot", "location"), "duplicate_placement", flag)

    holds = [_hold(row, ref, flag) for row in _rows(tables, "reserved_inventory")]
    active = [hold for hold in holds if hold["active"]]
    _check_duplicates([h for h in active if h["placement"] is not None],
                      ("project", "placement"), "duplicate_build_hold", flag)
    held_by_lot, held_by_placement = Counter(), Counter()
    for hold in active:
        lot, place = by_lot.get(hold["lot"]), placements.get(hold["placement"])
        held_by_lot[hold["lot"]] += hold["quantity"]
        held_by_placement[hold["placement"]] += hold["quantity"]
        if lot is None or lot["part"] != hold["part"] or lot["color"] != hold["color"]:
            flag("build_inventory_mismatch", hold["source"])
        if place is None or place["lot"] != hold["lot"]:
            flag("build_placement_mismatch", hold["source"])

    for place in placements.values():
        place["active_build_units"] = held_by_placement[place["source"]]
        if place["active_build_units"] > place["quantity"]:
            flag("build_exceeds_placement", place["source"])

    for lot in lots:
        source = lot["source"]
        rows = distribution[source]
        primary = [row for row in rows if row["is_primary"]]
        lot["placed_units"] = sum(row["quantity"] for row in rows)
        lot["active_build_units"] = held_by_lot[source]
        if lot["active_build_units"] > lot["quantity"]:
            flag("build_exceeds_lot", source)
        if lot["placed_units"] != lot["quantity"]:
            flag("placement_quantity_mismatch", source)
        if lot["quantity"] and not lot["placed_units"]:
            flag("unlocated_stock", source)
        if (len(primary) > 1 or (lot["quantity"] and (not primary or not primary[0]["quantity"]))
                or (primary and primary[0]["location"] != lot["primary_location"])
                or (lot["primary_location"] is not None and not usable.get(lot["primary_location"]))):
            flag("primary_location_mismatch", source)

    controls = {
        "recorded_units": sum(lot["quantity"] for lot in lots),
        "placed_units": sum(row["quantity"] for row in placements.values()),
        "active_build_units": sum(held_by_lot.values()),
        "retained_zero_bindings": sum(lot["quantity"] == 0 for lot in bound),
        "unknown_cost_units": sum(lot["quantity"] for lot in lots if lot["money"]["cost_per_unit"] is None),
        "legacy_cost_units": sum(lot["quantity"] for lot in lots if lot["money"]["cost_per_unit"] is not None),
        "paid_value_by_currency": {
            code: f"{value // 100}.{value % 100:02d}" for code, value in sorted(paid.items())
        },
    }
    return {
        "locations": list(locations.values()), "lots": lots,
        "placements": list(placements.values()), "build_holds": holds, "controls": controls,
        "exceptions": [{"reason": reason, "source": source} for reason, source in sorted(exceptions)],
    }
