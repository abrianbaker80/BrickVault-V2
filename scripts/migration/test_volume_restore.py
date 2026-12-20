"""Fictional faults at the restore and signed-in readback boundaries."""

from copy import deepcopy
from decimal import Decimal
import sys
from unittest import TestCase
from unittest.mock import Mock, patch

from test_effect_boundary import sample
from volume_restore import unchanged

with patch.object(sys, "path", sys.path.copy()):
    import verify_opening_reservation_volume as volume


def frozen(*, restored):
    evidence = sample(1)
    evidence["gates"].update(opening_stock_admissions=1, opening_reservations=1, publisher=int(restored))
    for table, count in dict(opening_stock_admissions=1, opening_reservations=1, opening_positions=2000,
                             opening_claims=60, sim_order_revisions=61, sim_order_scans=3,
                             sim_inventory_sweeps=3, sim_inventory_lots=180, sim_publication_intents=0,
                             sim_publication_events=0, fulfillment_dispatch_steps=0, fulfillment_dispatch_events=0,
                             fulfillment_events=0, fulfillment_movements=0, fulfillment_shipping_documents=0).items():
        evidence["facts"][table][0] = count
    return evidence


def check_pair(before, restored):
    return unchanged(before, dict(before, captured_us=2), restored=restored)


class VolumeRestoreTests(TestCase):
    def test_only_frozen_source_and_review_held_target_are_accepted(self):
        source, target = frozen(restored=False), frozen(restored=True)
        self.assertEqual(check_pair(source, False), check_pair(target, True))
        for data, restored in ((source, True), (target, False)):
            with self.assertRaises(ValueError):
                check_pair(data, restored)
        for name in ("write_calls", "dispatches", "pending_calls", "publications", "pending_dispatches"):
            bad = deepcopy(target)
            bad["gates"][name] = 1
            with self.subTest(name=name), self.assertRaises(ValueError):
                check_pair(bad, True)

    def test_replay_cannot_add_a_journal_entry_or_change_any_fact_at_the_same_count(self):
        before = frozen(restored=True)
        for table in ("opening_reservations", "commands", "audit", "opening_cost_declarations", "opening_claims",
                      "sim_inventory_lots", "sim_order_revisions"):
            after = deepcopy(before)
            after["captured_us"] += 1
            after["facts"][table][1] = "f" * 64
            with self.subTest(table=table), self.assertRaises(ValueError):
                unchanged(before, after, restored=True)
        for table in ("opening_claims", "opening_positions", "sim_order_revisions", "sim_inventory_sweeps"):
            bad = deepcopy(before)
            bad["facts"][table][0] -= 1
            with self.subTest(missing=table), self.assertRaises(ValueError):
                check_pair(bad, True)

    def test_even_balanced_totals_cannot_move_the_reservation_or_change_a_bin_or_cost(self):
        positions, bins = [], []
        for k in range(1, 2001):
            units = 14 if k <= 40 else 16
            held = 5 if k == 41 else 2 if 42 <= k <= 100 else 0
            code = f"B-{(k-1)%200+1:04d}"
            value = str(Decimal("0.001") * units)
            positions.append(dict(inventoryId=str(k+90000), positionId=str(k), runId="run", binCode=code,
                                  itemNumber=f"Training-{k}", colorId=2, condition="U", currency="USD",
                                  unitCost="0.001", remainingItemCost=value, originalItemCost=value,
                                  shippedItemCost="0", binQuantity=units, originalQuantity=units, openQuantity=units,
                                  shippedQuantity=0, buildQuantity=0, customerQuantity=held, unclaimedQuantity=units-held))
            bins.append(dict(opening_inventory_id=str(k+90000), position_id=str(k), opening_run_id="run",
                             location_code=code, currency="USD", known_item_basis_minor=str(Decimal("0.1") * units),
                             known_basis_units=str(units), bin_units=str(units), buyer_reserved_in_bins=str(held),
                             item_cost_precision="opening-declaration"))
        with patch.object(volume, "report", return_value=dict(openingInventory=positions)), \
                patch.object(volume, "download", return_value=bins):
            volume.check_stock(None, 3)
            for field, value in (("binCode", "B-0042"), ("unitCost", "0.002"), ("positionId", "42")):
                with patch.dict(positions[40], {field: value}), self.subTest(field=field), self.assertRaises(ValueError):
                    volume.check_stock(None, 3)
            with patch.dict(positions[40], remainingItemCost="0.017"), \
                    patch.dict(positions[41], remainingItemCost="0.015"), self.assertRaises(ValueError):
                volume.check_stock(None, 3)
            for i, n in ((40, 2), (41, 5)):
                positions[i].update(customerQuantity=n, unclaimedQuantity=16-n)
                bins[i]["buyer_reserved_in_bins"] = str(n)
            with self.assertRaises(ValueError):
                volume.check_stock(None, 3)

    def test_wrong_order_or_receipt_and_duplicate_effect_fail_despite_unchanged_counts(self):
        body = dict(commandId="command", positionId="position")
        receipt = dict(commandId="command", entityId="command", kind="fulfillment-opening-reservation", revision=1)
        original = [dict(orderId=str(k), nextAction="opening-pick", providerStatus="PAID", revision=1,
                         shortage=0, review=False) for k in range(80100, 80040, -1)]
        later = dict(original[0], orderId="80102", review=True, nextAction="opening-protected")
        queue = dict(orders=[later, *original], nextBefore=None,
                     counts=dict(all=61, ready=60, review=1, shortage=0, pickup=0, closed=0))
        page = dict(order=later, reservationChoices=[], timeline=[dict(outcome="opening-reserved", id="command")],
                    protection=dict(body, orderRevision=1, inventoryId="90041", binCode="B-0041", quantity=3),
                    openingReservations=[dict(inventoryId="90041", reserved=3, inBin=3, inTote=0, packed=0, shipped=0)])
        calls = {"fulfillment/orders?filter=all&limit=100": queue, volume.ORDER: page,
                 "fulfillment/commands/command": receipt.copy(), volume.ORDER+"/dispatch": dict(steps=[], events=[])}
        client = Mock()
        client.call.side_effect = calls.__getitem__
        volume.check_orders(client, body, receipt)
        for obj, field, value in ((original[0], "orderId", "80099"), (later, "nextAction", "opening-pick"),
                                  (calls["fulfillment/commands/command"], "revision", 2),
                                  (page["protection"], "quantity", 2), (page, "timeline", page["timeline"]*2)):
            with patch.dict(obj, {field: value}), self.subTest(field=field), self.assertRaises(ValueError):
                volume.check_orders(client, body, receipt)
