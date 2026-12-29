"""Fictional, nonposting comparisons of already consumed V1 allocations."""

from copy import deepcopy
from unittest import TestCase

from delta import compare_snapshots
from examples import delta_example, history_and_pending, uid
from history import CACHE
from opening import opening_plan
from reconciliation import reconciliation_report
from snapshot import encode, identity
from test_delta import raw, updated
from test_snapshot import rows


def history():
    bundle = delta_example()
    rows(bundle, "inventory_items")[-1].update(item_type="MINIFIG", item_no="Figure-3",
                                               set_subcondition=None, bl_inventory_id=8123456789)
    rows(bundle, "orders")[-1].update(total_amount="8.00")
    rows(bundle, "order_items")[-1].update(inventory_id=13, item_type="MINIFIG", item_no="Figure-3",
                                          color_id=0, bl_inventory_id=8123456789,
                                          quantity=2, quantity_picked=2, quantity_packed=2)
    rows(bundle, "order_item_allocations")[-1].update(inventory_location_id=34, quantity_reserved=2,
                                                     quantity_picked=2, quantity_packed=2)
    return bundle


def captures(earlier, later=None):
    def snapshot(bundle):
        streams = [key for key, value in bundle["sources"].items() if "rows" in value]
        return raw(updated(bundle, *streams))

    return snapshot(earlier), snapshot(dict(later or earlier, snapshot=uid(105), captured_at="2026-01-06T10:00:00Z"))


class PackingHistoryTests(TestCase):
    def test_unchanged_identity_only_explains_the_color_convention(self):
        for remote in (None, 987654321):
            bundle = history()
            rows(bundle, "order_items")[-1]["bl_order_item_id"] = remote
            earlier, later = captures(bundle)
            result = compare_snapshots(earlier, later)
            self.assertEqual(result, compare_snapshots(earlier, later))
            self.assertEqual(result["review"], {})
            self.assertFalse(result["publish_allowed"] or result["promotion_allowed"])
            self.assertEqual(result["lots"], result["placements"])
            self.assertEqual(result["lots"]["new_packed_units"], 0)
            proof = result["packing_history"]
            row, = proof["rows"]
            self.assertEqual(row["classification"], "corroborated_minifig_color")
            self.assertEqual(row["reasons"], [])
            self.assertEqual(row["earlier"], row["later"])
            identify = identity(bundle["installation"])
            self.assertEqual(row["source"], identify("order_item_allocations", 73))
            self.assertEqual(row["earlier"]["catalog"], identify("minifigs", 5))
            self.assertEqual(row["earlier"]["listing"], identify(CACHE, 8123456789))
            self.assertEqual(row["earlier"]["color_representation"], "order_zero_stock_absent")
            self.assertEqual(proof["controls"]["corroborated_minifig_color"], dict(allocations=1, units=2))
            self.assertEqual(proof["controls"]["disputed"]["allocations"], 0)
            report = reconciliation_report(earlier, later)
            self.assertEqual(report["changes"]["packing_history"], proof["controls"])
            self.assertTrue(report["review"])
            self.assertFalse(any(value for key, value in report.items() if key.endswith("_allowed")))
            self.assertEqual(report["earlier"]["custody"]["historical"], 2)
            self.assertEqual(report["later"]["custody"]["historical"], 2)
            self.assertNotIn(row["source"], encode(report))
            for field in ("order", "line", "lot", "placement", "location", "catalog", "listing"):
                self.assertNotIn(row["earlier"][field], encode(report))
            for private in ("Figure-3", "A-02", "8123456789", "987654321"):
                self.assertNotIn(private, encode(proof))
            facts = {r["source"]: r["fact"] for r in opening_plan(earlier)["sources"]}
            self.assertEqual(facts[row["earlier"]["line"]]["color"], identify("colors", 0))
            self.assertIsNone(facts[row["earlier"]["lot"]]["color"])

    def check_dispute(self, earlier, reason, later=None):
        result = compare_snapshots(*captures(earlier, later))
        proof = result["packing_history"]
        self.assertEqual(proof["controls"]["corroborated_minifig_color"], dict(allocations=0, units=0))
        self.assertIn(reason, proof["controls"]["disputed"]["reason_counts"])
        self.assertTrue(result["review"])
        self.assertEqual(result["lots"]["new_packed_units"], 0)
        self.assertEqual(result["placements"]["new_packed_units"], 0)
        return result

    def test_missing_listing_case_and_independent_hold_are_separate_findings(self):
        bundle = history()
        rows(bundle, "order_items")[-1]["item_no"] = "figure-3"
        rows(bundle, "inventory_items")[-1].update(bl_inventory_id=None, condition="C")
        result = self.check_dispute(bundle, "missing_current_listing")
        self.assertEqual(result["review"]["earlier_unresolved_consumption"], 1)
        self.assertEqual(result["review"]["unresolved_consumption"], 1)
        row, = result["packing_history"]["rows"]
        self.assertIsNone(row["later"]["current_listing"])
        self.assertIn("ambiguous_condition", row["earlier"]["fences"])
        self.assertTrue({"independent_hold", "item_number_case_mismatch", "condition_mismatch"} <= set(row["reasons"]))
        report = reconciliation_report(*captures(bundle))
        counts = report["changes"]["packing_history"]["disputed"]
        self.assertEqual(counts["earlier"], dict(allocations=1, units=2))
        self.assertEqual(counts["earlier"], counts["later"])
        self.assertNotIn(row["source"], encode(report))

    def test_related_cache_exception_blocks_without_clearing_any_unrelated_holds(self):
        bundle = history()
        cache = rows(bundle, CACHE)
        cache.extend(history_and_pending()[CACHE])
        cache[-1].update(bl_inventory_id=8123456789, quantity=0)
        result = self.check_dispute(bundle, "independent_hold")
        row, = result["packing_history"]["rows"]
        self.assertIn("cached_quantity_difference", row["later"]["fences"])
        self.assertNotIn("later_fenced_lines", result["review"])
        cache[-1]["quantity"] = 1
        cache[0]["quantity"] = 99
        result = compare_snapshots(*captures(bundle))
        self.assertEqual(result["review"], dict(earlier_exceptions=1, later_exceptions=1))
        self.assertEqual(result["packing_history"]["controls"]["corroborated_minifig_color"]["units"], 2)

    def check_listing_hold(self, bundle, reason):
        for side in ("earlier", "later", "both"):
            with self.subTest(side=side):
                first = history() if side == "later" else bundle
                second = history() if side == "earlier" else bundle
                result = self.check_dispute(first, "independent_hold", second)
                row, = result["packing_history"]["rows"]
                counts = result["packing_history"]["controls"]["disputed"]
                for name in ("earlier", "later"):
                    self.assertEqual(reason in row[name]["fences"], side in (name, "both"))
                    self.assertEqual(counts[name], dict(allocations=1, units=2))
                self.assertEqual(result["review"]["earlier_unresolved_consumption"], 1)
                self.assertEqual(result["review"]["unresolved_consumption"], 1)
                self.assertNotIn("8123456789", encode(result["packing_history"]))

    def test_attempted_listing_hold_survives_absent_or_conflicting_local_target(self):
        for target in (11, 99, None):
            with self.subTest(target=target):
                bundle = history()
                queue = rows(bundle, "sync_queue")[0]
                queue.update(inventory_id=target, operation="DELETE", attempt_operation="DELETE",
                             attempt_inventory_id=8123456789, status="IN_PROGRESS", has_processed_at=False)
                self.check_listing_hold(bundle, "invalid_dispatch_evidence" if target is None else "unresolved_dispatch")
                queue["attempt_inventory_id"] = 1012
                result = compare_snapshots(*captures(bundle))
                self.assertEqual(result["packing_history"]["controls"]["corroborated_minifig_color"]["units"], 2)
                self.assertIn("earlier_exceptions", result["review"])

    def test_unbound_line_carries_direct_and_inherited_fences_to_its_listing(self):
        for status, picked, reason in (("cancelled", 1, "cancelled_custody"), ("paid", 0, "unbound_demand"),
                                       ("cancelled", 0, "cancelled_custody")):
            with self.subTest(status=status, picked=picked):
                bundle = history()
                line = rows(bundle, "order_items")[0]
                line.update(inventory_id=None, bl_inventory_id=8123456789, quantity_reserved=0, quantity_picked=picked)
                rows(bundle, "order_item_allocations").pop(0)
                order = rows(bundle, "orders")[0]
                order["order_status"] = status
                if status == "cancelled" and not picked:
                    # Only the order is flagged. Its line inherits the fence.
                    order["packed_at"] = "2026-01-01T12:00:00"
                self.check_listing_hold(bundle, reason)
                line["bl_inventory_id"] = 1012
                result = compare_snapshots(*captures(bundle))
                self.assertEqual(result["packing_history"]["controls"]["corroborated_minifig_color"]["units"], 2)
                self.assertIn("later_fenced_lines", result["review"])

    def test_only_exact_minifig_with_unambiguous_catalog_and_listing(self):
        for table, changes, reason in [
            ("order_items", dict(item_no=None), "missing_item_number"),
            ("order_items", dict(item_no="Other"), "item_number_mismatch"),
            ("order_items", dict(condition="N"), "condition_mismatch"),
            ("order_items", dict(color_id=77), "other_color_representation"),
            ("order_items", dict(bl_inventory_id=None), "missing_line_listing"),
            ("order_items", dict(bl_inventory_id=1012), "listing_mismatch"),
            ("inventory_items", dict(bl_inventory_id=1012), "ambiguous_current_listing"),
            ("minifigs", dict(minifig_num="figure-3"), "catalog_case_mismatch"),
            ("minifigs", dict(minifig_num="Other"), "missing_catalog"),
            ("orders", dict(bl_order_id=501), "independent_hold"),
            ("order_items", dict(inventory_id=99), "missing_lot"),
            ("order_item_allocations", dict(inventory_location_id=99), "unverified_placement"),
            ("inventory_locations", dict(location_id=99), "unverified_placement"),
            ("locations", dict(is_archived=True), "archived_location"),
        ]:
            with self.subTest(table=table, changes=changes):
                bundle = history()
                rows(bundle, table)[-1].update(changes)
                self.check_dispute(bundle, reason)
        for number in ("Figure-3", "figure-3"):
            bundle = history()
            rows(bundle, "minifigs").append(dict(minifig_id=99, minifig_num=number))
            self.check_dispute(bundle, "ambiguous_catalog")
        bundle = history()
        lines = rows(bundle, "order_items")
        lines.append(dict(lines[-1], order_item_id=64, bl_order_item_id=700))
        self.check_dispute(bundle, "ambiguous_order_listing")
        lines[-2]["bl_order_item_id"] = 700
        lines[-1]["bl_inventory_id"] = 999
        result = self.check_dispute(bundle, "independent_hold")
        self.assertIn("duplicate_remote_line", result["packing_history"]["rows"][0]["earlier"]["fences"])

    def test_zero_is_not_an_alias_for_missing_or_a_generic_color(self):
        for stream, patch in (("colors", dict(color_id=0)), ("color_mappings", dict(bricklink_color_id=0))):
            earlier, later = history(), history()
            rows(later, stream)[0].update(patch)
            self.check_dispute(earlier, "local_color_zero", later)
            self.check_dispute(later, "local_color_zero", earlier)
        part = delta_example()
        rows(part, "order_items")[-1]["color_id"] = 0
        self.check_dispute(part, "other_color_representation")
        for name in ("inventory_items", "reserved_inventory", "order_items"):
            rows(part, name)[0]["color_id"] = 0
        rows(part, "colors")[0]["color_id"] = 0
        rows(part, "color_mappings")[0]["bricklink_color_id"] = 0
        self.assertEqual(compare_snapshots(*captures(part))["review"], {})
        bundle = history()
        rows(bundle, "inventory_items")[-1].update(item_type="SET", item_no="Sample-2", set_subcondition="C")
        rows(bundle, "order_items")[-1].update(item_type="SET", item_no="Sample-2")
        self.check_dispute(bundle, "outside_minifig_convention")

    def test_time_quantities_and_shipment_are_independent_gates(self):
        packed = "2026-01-03T11:00:00"
        for table, changes, reason in [
            ("orders", dict(order_status="packed", shipped_at=None), "not_shipped_incoming"),
            ("orders", dict(order_status="paid", packed_at=None, shipped_at=None), "not_shipped_incoming"),
            ("orders", dict(order_direction="out"), "not_shipped_incoming"),
            ("orders", dict(shipped_at="2026-01-03T10:00:00"), "unverified_packing_time"),
            ("orders", dict(shipped_at="2026-01-06T10:00:00"), "shipment_after_capture"),
            ("orders", dict(date_ordered="2026-01-04T09:00:00"), "unverified_packing_time"),
            ("inventory_items", dict(date_added=packed), "unverified_lot_creation"),
            ("inventory_items", dict(date_added=None), "unverified_lot_creation"),
            ("order_items", dict(quantity=3), "line_totals_disagree"),
            ("order_items", dict(quantity_picked=1), "line_totals_disagree"),
            ("order_item_allocations", dict(consumed_at="2026-01-03T11:00:01"), "unverified_packing_time"),
            ("order_item_allocations", dict(is_substitution=True), "allocation_conflict"),
            ("order_item_allocations", dict(quantity_packed=0), "allocation_conflict"),
            ("order_item_allocations", dict(released_at=packed), "allocation_conflict"),
        ]:
            with self.subTest(table=table, changes=changes):
                bundle = history()
                rows(bundle, table)[-1].update(changes)
                self.check_dispute(bundle, reason)

    def test_no_matching_across_a_changed_source_or_reused_key(self):
        for table, patch, reason in [
            ("orders", dict(bl_order_id=888), "changed_order"),
            ("order_items", dict(bl_order_item_id=900), "changed_line"),
            ("inventory_items", dict(date_added="2026-01-01T09:00:00"), "changed_lot"),
            ("inventory_locations", dict(is_primary=False), "changed_placement"),
            ("locations", dict(location_code="B-42"), "changed_location"),
            ("minifigs", dict(minifig_id=10), "changed_catalog"),
            ("order_item_allocations", dict(consumed_at="2026-01-03T11:00:00.0"), "changed_allocation"),
        ]:
            with self.subTest(table=table):
                later = history()
                rows(later, table)[-1].update(patch)
                self.check_dispute(history(), reason, later)

    def test_new_or_removed_history_cannot_explain_a_loss(self):
        prior = history()
        for table in ("orders", "order_items", "order_item_allocations"):
            rows(prior, table).pop()
        for table in ("inventory_items", "inventory_locations"):
            rows(prior, table)[-1]["quantity"] += 2
        result = self.check_dispute(prior, "new_consumption", history())
        self.assertEqual(result["review"]["unresolved_consumption"], 1)
        self.assertEqual(result["placements"]["short"], 2)
        self.assertEqual(result["lots"]["short"], 2)
        removed = self.check_dispute(history(), "removed_consumption", prior)
        self.assertEqual(removed["review"]["earlier_unresolved_consumption"], 1)

    def test_split_claims_require_complete_unchanged_evidence(self):
        earlier = history()
        claims = rows(earlier, "order_item_allocations")
        claims[-1].update(quantity_reserved=1, quantity_picked=1, quantity_packed=1)
        claims.append(dict(claims[-1], allocation_id=74, inventory_location_id=35))
        places = rows(earlier, "inventory_locations")
        places.append(dict(places[-1], inventory_location_id=35, location_id=21, quantity=0, is_primary=False))
        proof = compare_snapshots(*captures(earlier))["packing_history"]
        self.assertEqual(proof["controls"]["corroborated_minifig_color"], dict(allocations=2, units=2))
        later = deepcopy(earlier)
        rows(later, "order_item_allocations")[-1]["allocation_id"] = 75
        self.check_dispute(earlier, "disputed_sibling", later)
        rows(later, "order_item_allocations")[-1].update(allocation_id=74, is_substitution=True)
        self.check_dispute(earlier, "allocation_conflict", later)
        later = deepcopy(earlier)
        rows(later, "order_item_allocations").append(dict(claims[-1], allocation_id=75,
            consumed_at=None, released_at="2026-01-03T10:30:00", quantity_picked=0, quantity_packed=0))
        self.check_dispute(earlier, "other_line_claims", later)

    def test_invalid_remote_order_and_orphan_line_are_rejected_before_classification(self):
        for table, changes in (("orders", dict(bl_order_id=None)), ("order_item_allocations", dict(order_item_id=98))):
            bundle = history()
            rows(bundle, table)[-1].update(changes)
            with self.assertRaises(ValueError):
                compare_snapshots(*captures(bundle))
