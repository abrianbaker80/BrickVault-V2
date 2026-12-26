"""Independent seller, custody and hold checks for the installed return rehearsal."""

from copy import deepcopy
from decimal import Decimal
from unittest import TestCase
from unittest.mock import Mock, patch

import verify_opening_reservation_volume as volume
from opening import opening_plan
from opening_return import project
from opening_return_market import _sale, reconcile
from snapshot import digest, encode, identity
from test_effect_boundary import sample
from verify_opening_return import _read, _seed, boundary, check_labels, check_window, compare_positions
from verify_volume import fixture


class ReturnBoundaryTests(TestCase):
    def test_registry_labels_match_each_bin_and_location_id(self):
        lab = Mock()
        bins = [dict(locationId=str(n), binCode=f"B-{n:04d}") for n in range(1, 201)]
        labels = [row["locationId"] + "|" + row["binCode"] for row in bins]
        lab.sql.return_value = "\n".join(reversed(labels))
        check_labels(lab, bins)
        for changes in ([], [labels[0]], ["200|B-0001"], [labels[-1], labels[-1]]):
            lab.sql.return_value = "\n".join(labels[:-1] + changes)
            with self.assertRaises(ValueError):
                check_labels(lab, bins)

    def test_payment_must_predate_protection_and_match_the_injected_sale(self):
        sale = dict(header=dict(date_ordered="1970-01-01T00:00:01Z",
                                payment=dict(date_paid="1970-01-01T00:00:03Z")), line=dict(quantity=3))
        pin = digest([sale["header"], sale["line"]])
        check_window(sale, pin, 1, 5000000, dict(recordedAt="1970-01-01T00:00:04Z"))
        with self.assertRaises(ValueError):
            check_window(sale, pin, 1, 5000000, dict(recordedAt="1970-01-01T00:00:02Z"))
        with self.assertRaises(ValueError):
            check_window(sale, pin, 1000000, 5000000)
        sale["line"]["quantity"] = 4
        with self.assertRaises(ValueError):
            check_window(sale, pin, 1, 5000000)

    def test_preserve_needs_exactly_one_admission_and_reservation_and_no_other_business_stream(self):
        before, after = sample(1), sample(2)
        self.assertEqual(boundary(before, after, preserved=False)["branch"], "catch_up")
        for name in ("opening_positions", "opening_claims", "opening_stock_admissions",
                     "opening_reservations", "opening_cost_declarations"):
            after["facts"][name] = [1, "c"*64]
        for name in ("locations", "location_labels"):
            before["facts"][name][0] = 0
            after["facts"][name][0] = 200
        after["gates"].update(opening_stock_admissions=1, opening_reservations=1)
        self.assertEqual(boundary(before, after, preserved=True)["branch"], "preserve")
        for count in (199, 201):
            drift = deepcopy(after)
            drift["facts"]["location_labels"][0] = count
            with self.assertRaises(ValueError):
                boundary(before, drift, preserved=True)
        with self.assertRaises(ValueError):
            boundary(before, after, preserved=False)
        for gate in ("write_calls", "pending_writes", "publisher", "active_jobs", "pending_dispatches"):
            with self.subTest(gate=gate), self.assertRaises(ValueError):
                boundary(before, dict(after, gates=dict(after["gates"], **{gate: 1})), preserved=True)
        for name in ("financial_settlement_entries", "fulfillment_movements", "deliveries"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                extra = deepcopy(after)
                extra["facts"][name][1] = "d"*64
                boundary(before, extra, preserved=True)


class ReturnReadbackTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bundle = fixture(later=True)
        cls.seed = _seed(cls.bundle)
        orders, market = volume.SimulatedOrders(), volume.store()
        orders.filed.clear()
        volume.opening_sales(orders, market)
        volume.new_sale(orders, market)
        cls.observed = _read(orders, market)
        cls.sale, _ = reconcile(cls.seed, cls.observed, edited=False)

    def test_header_and_items_each_require_numeric_revision_and_batch_count(self):
        for index in range(2):
            for key in ("simulator_revision", "simulator_batch_count"):
                for value in (None, True, "1", 2):
                    docs = [dict(meta=dict(simulator_order_id=80102, simulator_batch_count=1, simulator_revision=1))
                            for _ in range(2)]
                    if value is None:
                        del docs[index]["meta"][key]
                    else:
                        docs[index]["meta"][key] = value
                    with self.subTest(index=index, key=key, value=value), \
                            patch("opening_return_market._get", side_effect=docs), self.assertRaises(ValueError):
                        _sale(1, dict(order_id=80102), True)

    def test_reject_changed_amounts_and_fulfillment_even_when_reads_are_stable(self):
        for number in (80041, 80102):
            for mutation in ("shipping", "grand_total", "fee", "notice", "tracking", "timestamp"):
                if mutation == "timestamp" and number == 80102:
                    continue  # New timestamps are checked against the injected sale and reservation.
                observation = deepcopy(self.observed)
                header, = [r["header"] for r in observation["orders"] if r["header"]["order_id"] == number]
                if mutation == "shipping":
                    header["cost"].update(shipping="4.0000", grand_total="6.5000")
                elif mutation == "grand_total":
                    header["cost"]["grand_total"] = "0.0000"
                elif mutation == "fee":
                    header["cost"]["additional_fee"] = "0.1000"
                elif mutation == "notice":
                    header["sent_drive_thru"] = True
                elif mutation == "timestamp":
                    header["date_ordered"] = "2026-01-10T16:00:00Z"
                else:
                    header["shipping"]["tracking_no"] = "TRAINING"
                with self.subTest(number=number, mutation=mutation), self.assertRaises(ValueError):
                    reconcile(self.seed, observation, edited=False)

    def test_only_the_known_manual_edit_stays_visible(self):
        observation = deepcopy(self.observed)
        lots = {row["inventory_id"]: row for row in observation["lots"]}
        lots[90042]["quantity"] -= 1
        self.assertEqual(reconcile(self.seed, observation, edited=True), (self.sale, {"90042": -1}))
        with self.assertRaises(ValueError):
            reconcile(self.seed, observation, edited=False)
        lots[90043]["quantity"] -= 1
        lots[90044]["quantity"] += 1
        with self.assertRaises(ValueError):
            reconcile(self.seed, observation, edited=True)

    def test_duplicate_orders_changed_scope_and_rebound_lines_fail(self):
        for change in ("duplicate", "filed", "binding", "color"):
            observation = deepcopy(self.observed)
            one, two = observation["orders"][:2]
            if change == "duplicate":
                observation["orders"][0] = two
            elif change == "filed":
                one["filed"] = not one["filed"]
            elif change == "binding":
                one["line"], two["line"] = two["line"], one["line"]
            else:
                observation["lots"][0]["color_id"] += 1
            with self.subTest(change=change), self.assertRaises(ValueError):
                reconcile(self.seed, observation, edited=False)

    def test_compare_every_placement_and_exact_opening_cost(self):
        rows = project(self.bundle, self.sale["header"], self.sale["line"], bin_code="B-0041")
        plan = opening_plan(encode(self.bundle).encode())
        identify = identity(self.bundle["installation"])
        ids = {p["placement"]: p["position_id"] for p in plan["positions"]}
        positions = []
        for lot in rows["inventory_items"]:
            n, qty = lot["inventory_id"], lot["quantity"]
            claim = (2 if 41 <= n <= 100 else 0) + (3 if n == 41 else 0)
            cost = str(Decimal("0.001") * qty)
            positions.append(dict(positionId=ids[identify("inventory_locations", n)], runId=plan["runs"][0]["run_id"],
                                  inventoryId=str(lot["bl_inventory_id"]), binCode=f"B-{lot['location_id']:04d}",
                                  itemNumber=lot["item_no"], colorId=2, condition="U", buildQuantity=0,
                                  shippedQuantity=0, binQuantity=qty, openQuantity=qty, originalQuantity=qty,
                                  customerQuantity=claim, unclaimedQuantity=qty-claim, currency="USD",
                                  unitCost="0.001", remainingItemCost=cost, originalItemCost=cost, shippedItemCost="0"))
        self.assertEqual(compare_positions(self.bundle, plan, positions, rows), "31.920")
        for change in (dict(remainingItemCost="0.010"), dict(binCode="B-0001"),
                       dict(customerQuantity=4), dict(positionId=positions[0]["positionId"])):
            with self.subTest(change=change), self.assertRaises(ValueError):
                changed = list(positions)
                changed[40] = dict(changed[40], **change)
                compare_positions(self.bundle, plan, changed, rows)
