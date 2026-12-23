"""Compare an installed six-scope reconciliation to the fictional four-lot store."""

from decimal import Decimal

from inventory_simulator import PATH, READBACK_DRIFT, READBACK_LOTS, READBACK_SET, READBACK_SOLD_LOT, SimulatedStore
from publication_simulator import PublicationStore
from verify_inventory_reconciliation import ROUTE, collect, detail


def expected_listing(lot, sold, edited):
    """Independent expectations for the two offsetting edits and the sold set."""
    if lot.inventory_id == READBACK_SOLD_LOT:
        return lot.quantity - sold, READBACK_DRIFT if edited else lot.description
    if edited:
        return {41561: 3, 41562: 2}.get(lot.inventory_id, lot.quantity), lot.description
    return lot.quantity, lot.description


class Market(PublicationStore):
    """Serve both the historical observation routes and the full inventory index."""

    def __init__(self):
        super().__init__()
        self.set_readback_state("baseline")

    def set_readback_state(self, state):
        rows = SimulatedStore(set_lot_readback=state).readback_lots()
        lots = {row["inventory_id"]: row for row in rows}
        for lot in READBACK_LOTS:
            lots[lot.inventory_id].update(
                provider_scope="Y", stock_room_id=None, tiers=[],
                includes_box=lot.includes_box, includes_instructions=lot.includes_instructions,
            )
        with self.lock:
            self.lots = lots

    def check_reads(self, offset, *, index=False, partial=False):
        paths = [PATH] if index else []
        if not partial:
            paths.extend([PATH + "?status=Y", PATH + "?status=S"])
        with self.lock:
            observed = [(method, path, peer) for method, path, _, peer in self.requests[offset:]]
        assert observed == [("GET", path, "127.0.0.1") for path in paths], observed


def full_read(instance, store, port, client, bindings, *, sold=0, edited=False, retain=None):
    """Require fresh persisted evidence, including empty scopes and actual binding identities."""
    previous = client.call(ROUTE)["latestComplete"]
    partial = retain is not None
    if partial:
        assert previous == retain["attempt"]
    offset = len(store.requests)
    if partial:
        with store.lock:
            store.index_scopes.remove("R")
    try:
        result = collect(instance, port, client)
    finally:
        if partial:
            with store.lock:
                store.index_scopes.append("R")

    store.check_reads(offset, index=True, partial=partial)
    page = client.call(ROUTE)
    attempt = result["attempt"]
    assert result["source"] == "bricklink-simulator" and result["nextAfter"] is None
    assert attempt == page["attempts"][0] and attempt["inventoryId"] is None
    assert attempt["startedAt"] and attempt["finishedAt"] and attempt != previous
    scopes = [(row["scope"], row["quantity"], row["lotCount"]) for row in result["scopes"]]
    if partial:
        assert (attempt["status"], attempt["reason"]) == ("partial", "inventory_index_incomplete"), attempt
        assert page["latestComplete"] == previous and not result["lots"]
        assert detail(client, previous["id"]) == retain
        assert scopes == [(code, None, None) for code in "YSBCNR"]
        return result

    assert attempt["status"] == "complete" and attempt == page["latestComplete"], attempt
    assert scopes == [("Y", 14 - sold, 4), *((code, 0, 0) for code in "SBCNR")], scopes
    assert len(result["lots"]) == len(READBACK_LOTS)
    for row, lot in zip(result["lots"], READBACK_LOTS, strict=True):
        key = str(lot.inventory_id)
        binding = bindings[key]
        expected, description = expected_listing(lot, sold, edited)
        assert (row["inventoryId"], row["bindingId"], row["offerId"], row["quantity"]) == (
            key, binding["id"], binding["offerId"], expected), row
        assert (row["scope"], row["stockRoomId"], row["retained"], row["itemNumber"], row["itemType"],
                row["condition"], row["completeness"], row["colorId"]) == (
            "Y", None, False, READBACK_SET, "SET", "U", "C", 0), row
        assert row["setContents"] == binding["setContents"] == {
            "includesBox": lot.includes_box, "includesInstructions": lot.includes_instructions}
        assert row["description"] == description and row["unitPriceMinor"] == Decimal(lot.unit_price) * 100
    return result
