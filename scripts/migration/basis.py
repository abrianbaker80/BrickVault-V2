"""Opening cost evidence for offline rehearsals. No purchase or COGS posting."""

from collections import defaultdict
import re

from values import integer, require, uuid_string


def _scaled(value, whole_digits, scale):
    """Represent the two source numeric types as exact integers, without rounding."""
    if value is None:
        return None
    require(isinstance(value, str) and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value))
    whole, _, fraction = value.partition(".")
    require(len(whole) <= whole_digits and len(fraction) <= scale)
    return int(whole + fraction.ljust(scale, "0"))


def _extend(unit, count, scale):
    if unit is None:
        return None
    whole, fraction = divmod(unit * count, 10**scale)
    return f"{whole}.{fraction:0{scale}d}"


def _layer(lot, placements):
    quantity = integer(lot["quantity"], 0)
    money = lot["money"]
    cost = _scaled(money["cost_per_unit"], 6, 4)
    paid = _scaled(money["price_paid"], 10, 2)
    currency = money["price_currency"]
    require(isinstance(currency, str) and re.fullmatch("[A-Z]{3}", currency))
    require(money["cost_currency"] is None)
    require(money["cost_basis"] == ("unknown" if cost is None else "legacy_possibly_weighted"))

    def balances(units):
        return dict(quantity=units, extended_cost=_extend(cost, units, 4), paid_value=_extend(paid, units, 2))

    # A position subdivides the legacy lot. Reservations, packed history and
    # build holds are never another receipt or a reason to extend cost again.
    placed = sum(count for _, count in placements)
    if placed > quantity:
        # Source placements remain in the staged evidence. There is no proof
        # of which positions own the excess, so attribute none of the lot.
        state = "overplaced"
        splits = [dict(placement=None, **balances(quantity))] if quantity else []
    else:
        state = "balanced" if placed == quantity else "unlocated"
        splits = [dict(placement=key, **balances(count)) for key, count in sorted(placements) if count]
        if placed < quantity:
            splits.append(dict(placement=None, **balances(quantity - placed)))
    return dict(
        lot=lot["source"], **balances(quantity),
        unit_cost=money["cost_per_unit"], cost_basis=money["cost_basis"], cost_currency=None,
        paid_unit=money["price_paid"], paid_currency=currency, placement_state=state, splits=splits,
    )


def opening_basis(logical):
    """Return one opening layer per staged lot, including zero-quantity bindings.

    Positive splits partition the lot and its values. A null placement holds
    unresolved units for review. A null amount remains unknown at every level.
    Only the paid price carries source currency evidence.
    """
    stock = logical["stock"]
    lots = {}
    for lot in stock["lots"]:
        source = uuid_string(lot["source"])
        require(source not in lots)
        lots[source] = lot
    positions = defaultdict(list)
    seen = set()
    for row in stock["placements"]:
        source = uuid_string(row["source"])
        parent = uuid_string(row["lot"])
        require(source not in seen and parent in lots)
        seen.add(source)
        positions[parent].append((source, integer(row["quantity"], 0)))
    return [_layer(lots[key], positions[key]) for key in sorted(lots)]
