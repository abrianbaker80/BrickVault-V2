"""Fictional new packing deductions between two verified captures."""

from unittest import TestCase

from delta import compare_snapshots
from examples import delta_example, example, uid
from test_delta import raw, updated
from test_snapshot import rows


def split():
    # A delayed import. The order predates the first capture but the two
    # one-piece draws from separate bins both happened between captures.
    earlier, later = example(), delta_example()
    rows(earlier, "inventory_items")[0]["quantity"] += 1
    rows(earlier, "inventory_locations")[0]["quantity"] += 1
    rows(later, "orders")[-1].update(date_ordered="2026-01-01T11:00:00", total_amount="8.00")
    rows(later, "order_items")[-1].update(quantity=2, quantity_picked=2, quantity_packed=2)
    draws = rows(later, "order_item_allocations")
    draws.append(dict(draws[-1], allocation_id=74, inventory_location_id=31))
    return earlier, later


def compare(*bundles):
    def validated(bundle):
        streams = [k for k, v in bundle["sources"].items() if "rows" in v]
        return raw(updated(bundle, *streams))
    return compare_snapshots(*(validated(bundle) for bundle in bundles))


def timing(later, packed, shipped):
    rows(later, "orders")[-1].update(packed_at=packed, shipped_at=shipped,
                                     order_status="shipped" if shipped else "packed")
    for draw in rows(later, "order_item_allocations")[1:]:
        draw.update(consumed_at=packed)


def ship_original_order(later):
    # A separate order takes one piece of the same lot from placement 31.
    packed = "2026-01-03T13:00:00"
    rows(later, "orders")[0].update(packed_at=packed, shipped_at=packed, order_status="shipped")
    rows(later, "order_items")[0].update(quantity_reserved=0, quantity_picked=1, quantity_packed=1)
    rows(later, "order_item_allocations")[0].update(quantity_picked=1, quantity_packed=1, consumed_at=packed)
    rows(later, "inventory_items")[0]["quantity"] -= 1
    rows(later, "inventory_locations")[0]["quantity"] -= 1


class PackingWindowTests(TestCase):
    def assert_credited(self, result):
        for level in ("lots", "placements"):
            self.assertEqual(result[level]["new_packed_units"], 2)
            self.assertEqual(result["movement_trace"][level], [])
        self.assertEqual(result["packing_history"]["rows"], [])

    def assert_withheld(self, result, reason="unresolved_consumption"):
        self.assertNotIn("packing_deductions", result)
        for level in ("lots", "placements"):
            self.assertEqual(result[level]["new_packed_units"], 0)
            self.assertEqual(result[level]["short"], 2)
            self.assertTrue(all(not r["allocations"] for r in result["movement_trace"][level]))
        self.assertEqual(result["review"][reason], 2)
        self.assertEqual(result["packing_history"]["controls"]["disputed"]["later"],
                         dict(allocations=2, units=2))

    def test_delayed_import_can_cover_two_bins_or_separate_draws_from_one_bin(self):
        earlier, later = split()
        result = compare(earlier, later)
        self.assert_credited(result)
        self.assertEqual(result["review"], {})
        bins = rows(earlier, "inventory_locations")
        bins[0]["quantity"] -= 1
        bins[1]["quantity"] += 1
        rows(later, "order_item_allocations")[-1].update(inventory_location_id=32)
        self.assert_credited(compare(earlier, later))

    def test_unknown_offset_limits_are_exclusive_at_first_capture_and_inclusive_at_second(self):
        for moment, reason in (
            ("2026-01-01T22:00:00", "packed_by_earlier_capture"),  # UTC-12 equals the first capture
            ("2026-01-01T22:00:00.000001", None),
            ("2026-01-05T00:00:00", None),                       # UTC+14 equals the second capture
            ("2026-01-05T00:00:00.000001", "packed_after_later_capture"),
        ):
            with self.subTest(moment=moment):
                earlier, later = split()
                earlier["captured_at"] = "2026-01-02T04:00:00-06:00"
                later["captured_at"] = "2026-01-04T12:00:00+02:00"
                timing(later, moment, moment)
                result = compare(earlier, later)
                if reason is None:
                    self.assert_credited(result)
                else:
                    self.assert_withheld(result, "unverified_packing_time")
                    counts = result["packing_history"]["controls"]["disputed"]["reason_counts"]
                    self.assertEqual(counts[reason], 2)

    def test_future_handoff_or_packing_cannot_clear_a_loss_even_if_local_times_agree(self):
        for packed, shipped in (("2026-01-03T11:00:00", "2026-01-05T00:00:00.000001"),
                                ("2026-03-01T11:00:00", "2026-03-01T12:00:00"),
                                ("2026-03-01T11:00:00", None)):
            with self.subTest(packed=packed, shipped=shipped):
                earlier, later = split()
                timing(later, packed, shipped)
                self.assert_withheld(compare(earlier, later), "unverified_packing_time")

    def test_packing_and_handoff_must_fit_the_same_window_together(self):
        for packed, fits in (("2026-01-02T09:59:59.999999", False),
                             ("2026-01-02T10:00:00", False),
                             ("2026-01-02T10:00:00.000001", True)):
            with self.subTest(packed=packed):
                earlier, later = split()
                earlier["captured_at"] = "2026-01-02T04:00:00-06:00"
                later["captured_at"] = "2026-01-04T12:00:00+02:00"
                timing(later, packed, "2026-01-04T10:00:00")
                result = compare(earlier, later)
                if fits:
                    self.assert_credited(result)
                else:
                    self.assert_withheld(result, "unverified_packing_time")
                    counts = result["packing_history"]["controls"]["disputed"]["reason_counts"]
                    self.assertEqual(counts["packing_and_shipment_span_window"], 2)

    def test_either_capture_can_dispute_an_otherwise_stable_bin_or_catalog_identity(self):
        for issue in ("duplicate_placement", "duplicate_location_code", "invalid_location_ancestry",
                      "unresolved_part_number", "unresolved_stock_color"):
            for side in ("earlier", "later"):
                with self.subTest(issue=issue, side=side):
                    earlier, later = split()
                    affected = earlier if side == "earlier" else later
                    if issue == "duplicate_placement":
                        places = rows(affected, "inventory_locations")
                        places.append(dict(places[1], inventory_location_id=35, quantity=0))
                    elif issue == "duplicate_location_code":
                        locations = rows(affected, "locations")
                        locations.append(dict(locations[1], location_id=23))
                    elif issue == "invalid_location_ancestry":
                        for source in (earlier, later):
                            locations = rows(source, "locations")
                            locations[1].update(parent_location_id=23)
                            if source is not affected:
                                locations.append(dict(locations[0], location_id=23, location_code="A"))
                    elif issue == "unresolved_part_number":
                        rows(affected, "parts")[0].update(part_num="Other")
                    else:
                        rows(affected, "colors").clear()
                    result = compare(earlier, later)
                    self.assert_withheld(result)
                    counts = result["packing_history"]["controls"]["disputed"]["reason_counts"]
                    self.assertIn(side + "_" + issue, counts)

    def test_matching_incomplete_part_or_ambiguous_condition_is_insufficient(self):
        for change in ("missing_part_identity", "ambiguous_condition"):
            with self.subTest(change=change):
                earlier, later = split()
                for source in (earlier, later):
                    lot = rows(source, "inventory_items")[0]
                    if change == "missing_part_identity":
                        lot.update(part_id=None)
                    else:
                        lot.update(condition="C")
                        for line in rows(source, "order_items"):
                            line.update(condition="C")
                self.assert_withheld(compare(earlier, later))

    def test_duplicate_bin_holds_the_split_but_keeps_another_draw_in_the_same_lot(self):
        earlier, later = split()
        for source in (earlier, later):
            places = rows(source, "inventory_locations")
            places.append(dict(places[1], inventory_location_id=35, quantity=0))
        ship_original_order(later)
        result = compare(earlier, later)
        for level in ("lots", "placements"):
            self.assertEqual((result[level]["new_packed_units"], result[level]["short"]), (1, 2))
        self.assertEqual(result["review"]["unresolved_consumption"], 2)
        self.assertEqual(len(result["packing_deductions"]), 1)

    def test_stale_primary_and_other_holds_do_not_dispute_exact_draws(self):
        earlier, later = split()
        for source in (earlier, later):
            rows(source, "inventory_items")[0].update(location_id=22)
            rows(source, "inventory_items")[1].update(condition="C")
            places = rows(source, "inventory_locations")
            places[0].update(is_primary=False)
            places[1].update(is_primary=True)
        rows(later, "reserved_inventory")[0].update(quantity_reserved=4)
        rows(later, "inventory_items")[0].update(price_per_unit="5.0000")
        result = compare(earlier, later)
        self.assert_credited(result)
        self.assertGreater(result["review"]["later_exceptions"], 1)
        self.assertIn("asking_prices", result["review"])

    def test_whole_line_must_match_every_packed_unit(self):
        for changes in (dict(quantity_reserved=1), dict(quantity_picked=1),
                        dict(quantity_packed=1), dict(quantity=3), dict(quantity=1)):
            with self.subTest(changes=changes):
                earlier, later = split()
                rows(later, "order_items")[-1].update(changes)
                self.assert_withheld(compare(earlier, later))
        earlier, later = example(), delta_example()
        draws = rows(later, "order_item_allocations")
        draws.append(dict(draws[-1], allocation_id=74))
        result = compare(earlier, later)
        self.assertEqual(result["review"]["unresolved_consumption"], 2)
        for level in ("lots", "placements"):
            self.assertEqual((result[level]["new_packed_units"], result[level]["short"]), (0, 1))

    def test_mixed_claims_cannot_credit_even_the_uncontested_bin(self):
        for change in ("substitution", "released", "wrong_lot", "rebound_bin", "active", "shortage"):
            with self.subTest(change=change):
                earlier, later = split()
                draws = rows(later, "order_item_allocations")
                if change == "substitution":
                    draws[-1].update(is_substitution=True)
                elif change == "released":
                    draws[-1].update(released_at=draws[-1]["consumed_at"])
                elif change == "wrong_lot":
                    draws[-1].update(inventory_location_id=33)
                elif change == "rebound_bin":
                    rows(later, "locations")[0].update(location_code="RENAMED")
                elif change == "active":
                    draws.append(dict(draws[-1], allocation_id=75, consumed_at=None, quantity_picked=0,
                                      quantity_packed=0))
                else:
                    rows(later, "order_item_shortages").append(dict(shortage_id=81, order_id=17,
                        order_item_id=63, required_qty=3, packed_qty=2, shortage_qty=1))
                self.assert_withheld(compare(earlier, later))

    def test_one_bad_timestamp_blocks_its_split_and_keeps_an_unrelated_order_for_the_same_lot(self):
        earlier, later = split()
        draws = rows(later, "order_item_allocations")
        draws[-1].update(consumed_at="2026-01-03T11:00:01")
        ship_original_order(later)
        result = compare(earlier, later)
        for level in ("lots", "placements"):
            self.assertEqual((result[level]["new_packed_units"], result[level]["short"]), (1, 2))
        self.assertEqual(result["review"]["unverified_packing_time"], 1)
        self.assertEqual(result["review"]["unresolved_consumption"], 1)
        counts = result["packing_history"]["controls"]["disputed"]["reason_counts"]
        self.assertEqual(counts["disputed_sibling"], 1)

    def test_ambiguous_order_or_line_never_supplies_a_deduction(self):
        for change in ("duplicate_order", "duplicate_line", "duplicate_listing", "missing_listing"):
            with self.subTest(change=change):
                earlier, later = split()
                orders, lines = rows(later, "orders"), rows(later, "order_items")
                if change == "duplicate_order":
                    orders.append(dict(orders[-1], order_id=18))
                elif change == "duplicate_line":
                    lines[-1].update(bl_order_item_id=901)
                    lines.append(dict(lines[-1], order_item_id=64, bl_inventory_id=1001))
                elif change == "duplicate_listing":
                    lines.append(dict(lines[-1], order_item_id=64))
                else:
                    lines[-1].update(bl_inventory_id=None)
                self.assert_withheld(compare(earlier, later))

    def test_closed_order_reappearing_under_a_new_local_key_is_still_closed(self):
        earlier, later = split()
        rows(earlier, "orders").append(dict(rows(earlier, "orders")[0], order_id=16,
                                            bl_order_id=503, order_status="cancelled"))
        self.assert_withheld(compare(earlier, later), "prior_order_not_open")

    def test_handoff_does_not_repeat_a_previously_supported_bridge(self):
        earlier, packed = split()
        _, shipped = split()
        packed.update(snapshot=uid(111), captured_at="2026-01-03T11:30:00Z")
        timing(packed, "2026-01-03T11:00:00", None)
        self.assert_credited(compare(earlier, packed))
        result = compare(packed, shipped)
        for level in ("lots", "placements"):
            self.assertEqual(result[level]["new_packed_units"], 0)
            self.assertEqual(result["movement_trace"][level], [])
        self.assertEqual(result["packing_history"]["rows"], [])
