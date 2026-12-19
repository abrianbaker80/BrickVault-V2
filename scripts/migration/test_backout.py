"""Failure cases for the fictional source, return projection and movement comparison."""

from copy import deepcopy
from datetime import datetime
from decimal import Decimal
from pathlib import Path
import sys
from unittest import TestCase
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "foundation"))
try:
    from backout_market import LATER_ORDER, observe, sale
    from backout_projection import project, seed_rows, verify_rows
    from backout_shipment import decimal_text
    from inventory_simulator import PATH, READBACK_SOLD_LOT
    from order_simulator import LIST_PATHS, ORDERS, READBACK_ORDER, SimulatedOrders
    from verify_market import Market
finally:
    sys.path.pop(0)


START = "2026-01-02T09:00:00Z"
END = "2026-01-02T13:00:00Z"
FIRST = datetime.fromisoformat("2026-01-02T10:00:00Z")
SECOND = datetime.fromisoformat("2026-01-02T12:00:00Z")
TRACKING = "TRAIN-PARCEL"


class BackoutTests(TestCase):
    def setUp(self):
        store = self.store = Market()
        self.initial = deepcopy(store.lots)
        self.seed = seed_rows()
        link = dict(positionId="position", deliveryId="delivery", purchaseId="purchase")
        source = dict(link, locationCode=f"READBACK-{READBACK_SOLD_LOT}", quantity=4)
        basis = dict(purchaseId="purchase", deliveryId="delivery", itemCostMinor="0.4",
                     remainingItemCostMinor="0.2", currency="USD", receivedQuantity=4, currentOnHandQuantity=2)
        events = [dict(id=action, action=action, recordedAt=f"2026-01-02T11:0{n}:00Z", toteCode="TOTE",
                       inventoryId=str(READBACK_SOLD_LOT) if n < 3 else None,
                       positionId="position" if n < 3 else None, parcelId="parcel" if n > 1 else None)
                  for n, action in ((3, "handoff"), (2, "pack"), (1, "pick"))]
        parcel = dict(id="parcel", label="Label", toteCode="TOTE", packedQuantity=2, handoffEventId="handoff")
        balance = dict(link, state="shipped", quantity=2, inventoryId=str(READBACK_SOLD_LOT), pickId="pick",
                       binCode=source["locationCode"], itemNumber="LAB-READBACK-56", condition="U", colorId=0,
                       parcelId="parcel", parcelLabel="Label", toteCode="TOTE",
                       variantDetails="Complete \u00b7 Box included \u00b7 No instructions \u00b7 "
                                      "Original box included. Printed instructions missing.")
        cost = dict(link, quantity=2, eventId="handoff", action="handoff", pickId="pick", parcelId="parcel",
                    currency="USD", itemCostMinor="0.2")
        self.proof = dict(source=source, basis=basis, set_contents=dict(includesBox=True, includesInstructions=False),
                          postage=dict(trackingNumber=TRACKING, parcelId="parcel", currency="USD", actualCost="4.875"),
                          custody=dict(orderId=str(READBACK_ORDER), orderRevision=3, providerStatus="SHIPPED",
                                       current=True, sources=[], amendments=[], restockReviews=[], costs=[cost],
                                       balances=[balance], parcels=[parcel], events=events))
        header, items = sale(FIRST, amended=True)
        header["data"].update(status="SHIPPED", sent_drive_thru=True)
        header["data"]["shipping"]["tracking_no"] = TRACKING
        header["meta"]["simulator_revision"] = items["meta"]["simulator_revision"] = 3
        store.set_shipping_documents(header, items)
        store.set_shipping_documents(*sale(SECOND, LATER_ORDER))
        for filed, key in ((True, READBACK_ORDER), (False, LATER_ORDER)):
            store.orders[filed] = [SimulatedOrders.summary(store.shipping_orders[key])]
        store.received_writes = 3
        store.lots[READBACK_SOLD_LOT]["quantity"] -= 3

    def observe(self, corrupt=None):
        def read(port, path, store_id):
            status, data = self.store.read(path)
            self.assertEqual(status, 200)
            if corrupt:
                corrupt(path, data)
            return data
        with patch("backout_market._get", side_effect=read):
            return observe(1, 1, self.store.store_id, self.initial, FIRST, later_at=SECOND, tracking=TRACKING)

    def test_original_shipment_and_later_buyer_keep_one_exact_bin(self):
        market = self.observe()
        rows = project(self.seed, market, self.proof)
        verify_rows(self.seed, rows, market, self.proof, START, END)
        shipped, paid = rows["orders"]
        self.assertEqual((shipped["total_amount"], paid["total_amount"]), ("79.00", "39.50"))
        self.assertEqual([row["quantity_reserved"] for row in rows["order_items"]], [0, 1])
        self.assertEqual([row["quantity"] for row in rows["inventory_locations"]], [2, 3, 2, 5])
        self.assertEqual([row["consumed_at"] for row in rows["order_item_allocations"]],
                         [shipped["packed_at"], None])
        self.assertEqual(self.seed, seed_rows())

    def test_shipped_balance_is_required_before_deduction_and_again_on_readback(self):
        market = self.observe()
        rows = project(self.seed, market, self.proof)
        for field, value in (
                ("state", "recovery"), ("quantity", 1), ("quantity", True), ("pickId", "wrong"),
                ("positionId", "wrong"), ("deliveryId", "wrong"), ("purchaseId", "wrong"),
                ("inventoryId", "41564"), ("toteCode", "OTHER"), ("binCode", "OTHER"),
                ("itemNumber", "OTHER"), ("condition", "N"), ("colorId", False), ("colorId", 2),
                ("parcelId", "wrong"), ("parcelLabel", "wrong"), ("variantDetails", "No box")):
            with self.subTest(field=field, value=value):
                bad = deepcopy(self.proof)
                bad["custody"]["balances"][0][field] = value
                with self.assertRaises(ValueError):
                    project(self.seed, market, bad)
                with self.assertRaises(ValueError):
                    verify_rows(self.seed, rows, market, bad, START, END)
        for count in (0, 2):
            bad = deepcopy(self.proof)
            bad["custody"]["balances"] *= count
            with self.assertRaises(ValueError):
                project(self.seed, market, bad)
        self.assertEqual(self.seed, seed_rows())

    def test_shipment_cost_and_physical_links_must_match_on_replay(self):
        market = self.observe()
        rows = project(self.seed, market, self.proof)
        for mutate in (
                lambda p: p["custody"]["costs"][0].update(action="return"),
                lambda p: p["custody"]["costs"][0].update(eventId="pick"),
                lambda p: p["custody"]["events"][0].update(toteCode="OTHER"),
                lambda p: p["custody"]["parcels"][0].update(packedQuantity=1),
                lambda p: p["basis"].update(purchaseId="wrong"),
                lambda p: p["basis"].update(currency="EUR"),
                lambda p: p["basis"].update(currentOnHandQuantity=1),
                lambda p: p["basis"].update(itemCostMinor="0.04"),
                lambda p: p["basis"].update(remainingItemCostMinor="0"),
                lambda p: p["custody"]["costs"][0].update(itemCostMinor=0.2),
                lambda p: p["custody"]["costs"][0].update(itemCostMinor="0.2001"),
                lambda p: p["set_contents"].update(includesInstructions=True),
                lambda p: p["postage"].update(trackingNumber="Other"),
                lambda p: p["postage"].update(actualCost="4.88")):
            bad = deepcopy(self.proof)
            mutate(bad)
            with self.assertRaises(ValueError):
                verify_rows(self.seed, rows, market, bad, START, END)
        # Even a balanced sum cannot move one unit of cost to the other half.
        bad = deepcopy(self.proof)
        bad["basis"]["remainingItemCostMinor"] = "0.3"
        bad["custody"]["costs"][0]["itemCostMinor"] = "0.1"
        with self.assertRaises(ValueError):
            project(self.seed, market, bad)

    def test_order_terms_must_identify_the_shipped_balance(self):
        market = self.observe()
        rows = project(self.seed, market, self.proof)
        for change in (dict(color_id=7), dict(new_or_used="N"), dict(quantity=3),
                       dict(item={"type": "SET", "no": "Different"})):
            with self.subTest(change=change), patch.dict(market["orders"][0]["line"], change):
                with self.assertRaises(ValueError):
                    project(self.seed, market, self.proof)
                with self.assertRaises(ValueError):
                    verify_rows(self.seed, rows, market, self.proof, START, END)

    def test_archive_keeps_exact_minor_units_and_rejects_binary_floats(self):
        self.assertEqual(decimal_text(Decimal("0.2000000")), "0.2")
        self.assertEqual(decimal_text(Decimal("10.00")), "10")
        self.assertEqual(decimal_text(Decimal("0.000")), "0")
        self.assertEqual(decimal_text(Decimal("1.00000000000000001")), "1.00000000000000001")
        for invalid in (None, True, 0.2, Decimal("NaN"), Decimal("Infinity")):
            with self.assertRaises(ValueError):
                decimal_text(invalid)

    def test_incomplete_or_contradictory_reads_do_not_reconstruct(self):
        path = f"{ORDERS}/{READBACK_ORDER}"
        for endpoint, change in (
                (LIST_PATHS[True], lambda d: d["data"][0].update(status="PAID")),
                (LIST_PATHS[False], lambda d: d["data"].clear()),
                (path, lambda d: d["data"]["shipping"].update(tracking_no="OTHER")),
                (path, lambda d: d["data"].update(sent_drive_thru=False)),
                (path, lambda d: d["data"]["cost"].pop("grand_total")),
                (path + "/items", lambda d: d["meta"].update(simulator_order_token="a" * 64)),
                (path + "/items", lambda d: d["meta"].update(simulator_revision=2)),
                (path + "/items", lambda d: d["data"][0][0].update(inventory_id=41561)),
                (PATH, lambda d: d["meta"]["inventory_scopes"].pop()),
                (PATH + "?status=Y", lambda d: d["data"].pop()),
                ("/api/store/v1/simulator/checkpoint", lambda d: d["data"].update(pendingWrites=1))):
            with self.subTest(endpoint=endpoint), self.assertRaises(ValueError):
                self.observe(lambda p, d: change(d) if p == endpoint else None)

    def test_consistent_store_drift_still_conflicts_with_original_lot(self):
        for key, value in (("quantity", 0), ("includes_instructions", True), ("unit_price", "1.0000")):
            with self.subTest(key=key), patch.dict(self.store.lots[READBACK_SOLD_LOT], {key: value}):
                with self.assertRaises(ValueError):
                    self.observe()

    def test_status_without_matching_local_handoff_is_insufficient(self):
        market = self.observe()
        for proof in (None, dict(self.proof, source=dict(locationCode="OTHER")),
                      dict(self.proof, source=dict(self.proof["source"], locationCode="OTHER")),
                      dict(self.proof, postage=dict(self.proof["postage"], trackingNumber="OTHER"))):
            with self.assertRaises(ValueError):
                project(self.seed, market, proof)

    def test_changed_terms_wrong_bin_and_duplicate_deductions_fail_reimport(self):
        market = self.observe()
        for mutate in (
                lambda r: r["order_item_allocations"][0].update(inventory_location_id=21),
                lambda r: r["orders"][0].update(total_amount="39.50"),
                lambda r: r["orders"][0].update(drive_thru_sent=False),
                lambda r: r["orders"][0].update(shipped_at="2026-01-02T11:05:00"),
                lambda r: r["orders"][0].update(shipped_at="2027-12-31T01:22:33"),
                lambda r: r["inventory_items"][2].update(cost_per_unit="6.2500"),
                lambda r: r["inventory_items"][2].update(price_paid="3.13"),
                lambda r: r["order_items"][1].update(price_per_unit="2.0000"),
                lambda r: r["order_items"][0].update(quantity_reserved=2),
                lambda r: r["inventory_items"][2].update(quantity=0),
                lambda r: r["inventory_locations"][2].update(quantity=0),
                lambda r: r["inventory_items"][2].update(price_per_unit="1.0000")):
            rows = project(self.seed, market, self.proof)
            mutate(rows)
            with self.assertRaises(ValueError):
                verify_rows(self.seed, rows, market, self.proof, START, END)

    def test_matching_but_invented_consumption_and_pack_times_fail_reimport(self):
        market = self.observe()
        rows = project(self.seed, market, self.proof)
        rows["orders"][0]["packed_at"] = rows["order_item_allocations"][0]["consumed_at"] = "2026-01-02T11:01:59"
        with self.assertRaises(ValueError):
            verify_rows(self.seed, rows, market, self.proof, START, END)
