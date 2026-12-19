"""Historical prices and cache evidence. No listing, receipt or publication action."""

from collections import Counter, defaultdict
from datetime import datetime
from operator import itemgetter
import re

from values import amount, integer, require, stamp, token

CHANGES = "price_history"
RECOMMENDATIONS = "smart_pricing_history"
CACHE = "bricklink_store_inventory_cache"
FIELDS = {
    CHANGES: ("price_history_id", "inventory_id", "old_price", "new_price", "changed_at"),
    RECOMMENDATIONS: (
        "smart_pricing_history_id", "item_type", "item_no", "color_id", "condition",
        "currency_code", "classification", "recommended_price", "previous_recommended_price",
        "recorded_at", "review_required", "review_status", "reviewed_at",
    ),
    CACHE: ("bl_inventory_id", "quantity", "last_refreshed_at"),
}
_scope = itemgetter("item_type", "item_no", "color_id", "condition")


def _indexed(tables, stream):
    key = FIELDS[stream][0]
    require(isinstance(tables.get(stream), list))
    index = {}
    for row in tables[stream]:
        require(isinstance(row, dict) and row.keys() == set(FIELDS[stream]))
        value = integer(row[key])
        require(value not in index)
        index[value] = row
    return index


def _recommendation(row, scopes, reasons):
    token(row["item_type"], 20)
    token(row["item_no"], 40)
    if row["color_id"] is not None:
        integer(row["color_id"], 0)
    require(row["condition"] in ("N", "U"))
    require(row["classification"] in ("ANCHOR", "FILLER", "BULK"))
    require(re.fullmatch("[A-Z]{3}", token(row["currency_code"], 3)))
    for field in ("recommended_price", "previous_recommended_price"):
        # Smart prices are numeric(12,4), wider than actual changes.
        value = row[field]
        require(value is None or (isinstance(value, str)
                and re.fullmatch(r"(?:0|[1-9][0-9]{0,7})(?:\.[0-9]{1,4})?", value)))

    status = row["review_status"]
    require(status in ("pending", "approved", "dismissed") and type(row["review_required"]) is bool)
    recorded = datetime.fromisoformat(stamp(row["recorded_at"]))
    reviewed = row["reviewed_at"]
    if reviewed is not None:
        reviewed = datetime.fromisoformat(stamp(reviewed))
    if status == "pending" and row["review_required"]:
        reasons.append("pending_price_review")
    if ((status == "pending") != (reviewed is None) or
            (reviewed is not None and reviewed < recorded)):
        reasons.append("inconsistent_price_review")

    # One recommendation describes an item scope and can span distinct lots.
    # Matching scope never proves application to any particular lot.
    matches = scopes[_scope(row)]
    if not matches:
        reasons.append("unmatched_price_recommendation")
    return dict(matching_lots=matches, **{key: row[key] for key in FIELDS[RECOMMENDATIONS][1:]})


def stage_history(tables, identify):
    inventory, bindings, scopes = {}, defaultdict(list), Counter()
    for lot in tables["inventory_items"]:
        local = integer(lot["inventory_id"])
        require(local not in inventory)
        inventory[local] = lot
        scopes[_scope(lot)] += 1
        integer(lot["quantity"], 0)
        if lot["bl_inventory_id"] is not None:
            bindings[integer(lot["bl_inventory_id"])].append(local)

    changes, recommendations, cache = (_indexed(tables, stream) for stream in FIELDS)
    rows, exceptions = [], []

    def record(stream, key, reasons, **fields):
        source = identify(stream, key)
        rows.append(dict(source=source, stream=stream,
                         disposition="fenced" if reasons else "historical", **fields))
        exceptions.extend(dict(source=source, reason=reason) for reason in reasons)

    for key, row in sorted(changes.items()):
        local = integer(row["inventory_id"])
        reasons = [] if local in inventory else ["unmatched_price_change"]
        old = row["old_price"]
        # Neither paid-price metadata nor a recommendation states this currency.
        record(CHANGES, key, reasons, lot=identify("inventory_items", local), currency=None,
               old_price=None if old is None else amount(old, 4), new_price=amount(row["new_price"], 4),
               changed_at=stamp(row["changed_at"]))

    for key, row in sorted(recommendations.items()):
        reasons = []
        details = _recommendation(row, scopes, reasons)
        record(RECOMMENDATIONS, key, reasons, **details)

    matched = 0
    for key, row in sorted(cache.items()):
        quantity = integer(row["quantity"], 0)
        candidates = bindings.get(key, [])
        reasons, source, recorded = [], None, None
        if len(candidates) != 1:
            reasons.append("ambiguous_cached_binding" if candidates else "unmatched_cached_binding")
        else:
            matched += 1
            local = candidates[0]
            source = identify("inventory_items", local)
            recorded = inventory[local]["quantity"]
            if recorded != quantity:
                reasons.append("cached_quantity_difference")
        record(CACHE, key, reasons, bl_inventory_id=str(key), quantity=quantity,
               last_refreshed_at=stamp(row["last_refreshed_at"], aware=True),
               lot=source, recorded_quantity=recorded)

    # An empty cache establishes zero coverage. A partial cache is evidence
    # for individual comparisons only, never proof that missing listings sold.
    missing = Counter()
    for key in sorted(bindings.keys() - cache.keys()):
        for local in sorted(bindings[key]):
            kind = "positive" if inventory[local]["quantity"] else "zero"
            missing[kind] += 1
            if cache:
                exceptions.append(dict(source=identify("inventory_items", local),
                                       reason="missing_cached_binding_" + kind))

    controls = dict(price_changes=len(changes), recommendations=len(recommendations),
                    cache_observations=len(cache), matched_cache_rows=matched,
                    bound_lots=sum(map(len, bindings.values())),
                    missing_cache_positive=missing["positive"], missing_cache_zero=missing["zero"],
                    fenced_rows=sum(row["disposition"] == "fenced" for row in rows))
    return dict(rows=rows, exceptions=exceptions, controls=controls)
