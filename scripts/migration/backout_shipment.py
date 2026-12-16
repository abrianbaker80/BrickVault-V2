"""Validate the one fictional shipment before deducting any stock on return."""

from decimal import Decimal

from inventory_simulator import READBACK_LOTS, READBACK_SET, READBACK_SOLD_LOT
from order_simulator import READBACK_ORDER
from values import amount, integer, require, token


def _only(rows):
    require(isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict))
    return rows[0]


def decimal_text(value):
    """Keep protocol precision without carrying database padding or binary floats."""
    require(type(value) in (Decimal, int) and Decimal(value).is_finite())
    text = format(value, "f") if isinstance(value, Decimal) else str(value)
    return text.rstrip("0").rstrip(".") if "." in text else text


def _costs(cost, basis, postage):
    # The captured API reports item amounts in USD minor units, but postage
    # in USD. Preserve both conventions. A zero or a rounded split must fail.
    require(cost["currency"] == basis["currency"] == postage["currency"] == "USD")
    received = Decimal(amount(basis["itemCostMinor"], 1))
    shipped = Decimal(amount(cost["itemCostMinor"], 1))
    remaining = Decimal(amount(basis["remainingItemCostMinor"], 1))
    require(received == shipped + remaining == Decimal("0.4"))
    require(shipped == remaining == Decimal("0.2"))
    require(Decimal(amount(postage["actualCost"], 3)) == Decimal("4.875"))


def verify_shipment(proof):
    """Match the source receipt, sole shipped balance and cost to the same parcel."""
    try:
        _verify(proof)
    except (KeyError, TypeError) as error:
        raise ValueError("Incomplete shipment evidence") from error


def _verify(proof):
    state, source, basis = proof["custody"], proof["source"], proof["basis"]
    require(state["orderId"] == str(READBACK_ORDER) and state["providerStatus"] == "SHIPPED")
    require(integer(state["orderRevision"]) == 3)
    require(state["current"] is True and state["sources"] == state["amendments"] == state["restockReviews"] == [])
    balance = _only(state["balances"])
    cost = _only(state["costs"])
    parcel = _only(state["parcels"])
    require([e["action"] for e in state["events"]] == ["handoff", "pack", "pick"])
    handoff, pack, pick = state["events"]
    require(len({token(e["id"]) for e in state["events"]}) == 3)
    require(balance["state"] == "shipped" and cost["action"] == "handoff")
    require(balance["pickId"] == cost["pickId"] == pick["id"])
    require(cost["eventId"] == handoff["id"] == parcel["handoffEventId"])
    require(balance["parcelId"] == cost["parcelId"] == pack["parcelId"] == handoff["parcelId"]
            == proof["postage"]["parcelId"] == token(parcel["id"]))
    require(balance["parcelLabel"] == token(parcel["label"]))
    token(proof["postage"]["trackingNumber"])
    require(all(r["toteCode"] == token(parcel["toteCode"]) for r in (handoff, pick, pack, balance)))
    require(balance["inventoryId"] == pick["inventoryId"] == pack["inventoryId"] == str(READBACK_SOLD_LOT))
    require(pick["positionId"] == pack["positionId"] == source["positionId"])
    for field in ("positionId", "deliveryId", "purchaseId"):
        require(balance[field] == cost[field] == token(source[field]))
    for field in ("deliveryId", "purchaseId"):
        require(source[field] == basis[field])
    require(balance["binCode"] == source["locationCode"] == f"READBACK-{READBACK_SOLD_LOT}")
    require(integer(balance["quantity"]) == integer(cost["quantity"]) == integer(parcel["packedQuantity"]) == 2)
    require(integer(source["quantity"]) == integer(basis["receivedQuantity"]) == 4)
    require(integer(basis["currentOnHandQuantity"]) + cost["quantity"] == basis["receivedQuantity"])
    require(balance["itemNumber"] == READBACK_SET and balance["condition"] == "U")
    require(integer(balance["colorId"], 0) == 0)
    lot, = [row for row in READBACK_LOTS if row.inventory_id == READBACK_SOLD_LOT]
    require(proof["set_contents"]["includesBox"] is lot.includes_box is True)
    require(proof["set_contents"]["includesInstructions"] is lot.includes_instructions is False)
    require(balance["variantDetails"] == "Complete \u00b7 Box included \u00b7 No instructions \u00b7 " + lot.description)
    _costs(cost, basis, proof["postage"])
