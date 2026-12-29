"""Synthetic projected V1 rows. No database, catalog service or publisher."""

import copy
import json
import unittest
from uuid import NAMESPACE_URL, uuid5

from stock import FIELDS, stage_stock


def identify(table, key):
    return str(uuid5(NAMESPACE_URL, f"fictional/{table}/{key}"))


def sample():
    return {
        "inventory_items": [{
            "inventory_id": 1, "part_id": 7, "color_id": 7, "item_type": "PART",
            "item_no": "001a-2", "condition": "U", "set_subcondition": None,
            "has_box": False, "has_instructions": False, "quantity": 5, "location_id": 2,
            "cost_per_unit": "0.0010", "price_per_unit": "4.9000", "price_paid": "1.23",
            "price_currency": "CAD", "price_source": "import", "bl_inventory_id": 2**63 - 1,
            "date_added": "2025-01-02T03:04:05.123456",
        }],
        "locations": [
            dict(location_id=1, location_code=None, parent_location_id=None, is_archived=False),
            dict(location_id=2, location_code="A1", parent_location_id=1, is_archived=False),
            dict(location_id=3, location_code="A2", parent_location_id=1, is_archived=False),
        ],
        "inventory_locations": [
            dict(inventory_location_id=11, inventory_id=1, location_id=2, quantity=3, is_primary=True),
            dict(inventory_location_id=12, inventory_id=1, location_id=3, quantity=2, is_primary=False),
        ],
        "reserved_inventory": [{
            "reservation_id": 1, "build_project_id": 8, "inventory_id": 1,
            "inventory_location_id": 11, "part_id": 7, "color_id": 7, "quantity_reserved": 2,
            "reservation_type": "BORROWED", "resolution": None, "resolved_at": None,
            "returned_at": None,
        }],
    }


def reasons(tables):
    return {row["reason"] for row in stage_stock(tables, identify)["exceptions"]}


class StockStagingTests(unittest.TestCase):
    def test_exact_balances_keep_distribution_separate_from_holds(self):
        tables = sample()
        original = copy.deepcopy(tables)
        result = stage_stock(tables, identify)
        self.assertEqual(tables, original)
        self.assertEqual(result["exceptions"], [])
        self.assertEqual(result["controls"], {
            "recorded_units": 5, "placed_units": 5, "active_build_units": 2,
            "retained_zero_bindings": 0, "unknown_cost_units": 0, "legacy_cost_units": 5,
            "paid_value_by_currency": {"CAD": "6.15"},
        })
        lot, = result["lots"]
        self.assertEqual(lot["part"], identify("parts", 7))
        self.assertEqual(lot["color"], identify("colors", 7))
        self.assertEqual(lot["item_no"], "001a-2")
        self.assertEqual(lot["bl_inventory_id"], "9223372036854775807")
        self.assertEqual(lot["money"]["cost_per_unit"], "0.0010")
        self.assertEqual(lot["money"]["cost_basis"], "legacy_possibly_weighted")
        self.assertIsNone(lot["money"]["cost_currency"])
        self.assertIsNone(lot["has_box"])
        self.assertEqual(lot["primary_location"], identify("locations", 2))
        self.assertEqual([(p["quantity"], p["active_build_units"]) for p in result["placements"]],
                         [(3, 2), (2, 0)])
        self.assertEqual(result["build_holds"][0]["placement"], result["placements"][0]["source"])
        for rows in tables.values():
            rows.reverse()
        self.assertEqual(json.dumps(result, allow_nan=False), json.dumps(stage_stock(tables, identify)))

    def test_zero_cost_unknown_cost_and_currency_are_independent(self):
        tables = sample()
        lot, = tables["inventory_items"]
        lot.update(cost_per_unit=None, price_paid=None)
        tables["inventory_items"].extend([
            dict(lot, inventory_id=2, quantity=0, location_id=None, bl_inventory_id=444),
            dict(lot, inventory_id=3, cost_per_unit="0", price_paid="0", bl_inventory_id=None),
            dict(lot, inventory_id=4, price_paid="9999999999.99", price_currency="USD",
                 quantity=2147483647, bl_inventory_id=None),
        ])
        for key in (3, 4):
            tables["inventory_locations"].append(
                dict(inventory_location_id=key, inventory_id=key, location_id=2,
                     quantity=tables["inventory_items"][key - 1]["quantity"], is_primary=True))
        result = stage_stock(tables, identify)
        self.assertEqual(result["exceptions"], [])
        self.assertEqual(result["lots"][0]["money"]["cost_basis"], "unknown")
        self.assertEqual(result["controls"]["unknown_cost_units"], 2147483652)
        self.assertEqual(result["controls"]["legacy_cost_units"], 5)
        self.assertEqual(result["controls"]["retained_zero_bindings"], 1)
        self.assertEqual(result["lots"][1]["bl_inventory_id"], "444")
        self.assertEqual(result["controls"]["paid_value_by_currency"],
                         {"CAD": "0.00", "USD": "21474836469978525163.53"})

    def test_set_variants_and_unknown_color_do_not_collapse(self):
        tables = sample()
        lot, = tables["inventory_items"]
        lot.update(color_id=None, condition="I", date_added=None)
        for key, box, manual, sub in [(2, True, False, "C"), (3, False, True, None)]:
            tables["inventory_items"].append(dict(
                lot, inventory_id=key, item_type="SET", part_id=None, condition="U",
                set_subcondition=sub, has_box=box, has_instructions=manual,
                quantity=0, bl_inventory_id=None))
        part, first, second = stage_stock(tables, identify)["lots"]
        self.assertEqual(part["color_state"], "unknown")
        self.assertEqual(first["color_state"], "inapplicable")
        self.assertNotEqual(first["source"], second["source"])
        self.assertEqual((first["has_box"], first["has_instructions"]), (True, False))
        self.assertEqual((second["has_box"], second["has_instructions"]), (False, True))
        self.assertEqual(reasons(tables), {
            "missing_part_identity", "ambiguous_condition", "unknown_set_completeness",
            "missing_stock_date", "build_inventory_mismatch",
        })

    def test_unrecognized_paid_currency_keeps_its_own_control(self):
        tables = sample()
        tables["inventory_items"][0]["price_currency"] = "ZZZ"
        self.assertEqual(reasons(tables), {"unrecognized_paid_currency"})
        self.assertEqual(stage_stock(tables, identify)["controls"]["paid_value_by_currency"],
                         {"ZZZ": "6.15"})

    def test_discrepancies_cannot_cancel_across_lots(self):
        tables = sample()
        lot, = tables["inventory_items"]
        lot["quantity"] = 3
        tables["inventory_items"].append(dict(lot, inventory_id=2, quantity=2, location_id=None))
        result = stage_stock(tables, identify)
        self.assertEqual(result["controls"]["recorded_units"], result["controls"]["placed_units"])
        for reason in ("duplicate_remote_binding", "placement_quantity_mismatch"):
            self.assertEqual({row["source"] for row in result["exceptions"] if row["reason"] == reason},
                             {identify("inventory_items", 1), identify("inventory_items", 2)})
        self.assertIn("unlocated_stock", reasons(tables))

    def test_location_and_primary_fences(self):
        for table, index, change, reason in [
            ("locations", 0, dict(parent_location_id=3), "invalid_location_ancestry"),
            ("locations", 0, dict(is_archived=True), "unavailable_location"),
            ("locations", 1, dict(parent_location_id=99), "invalid_location_ancestry"),
            ("locations", 1, dict(is_archived=True), "unavailable_location"),
            ("locations", 1, dict(location_code=None), "missing_location_code"),
            ("locations", 1, dict(location_code="a2"), "duplicate_location_code"),
            ("inventory_items", 0, dict(location_id=3), "primary_location_mismatch"),
            ("inventory_locations", 0, dict(is_primary=False), "primary_location_mismatch"),
            ("inventory_locations", 1, dict(is_primary=True), "primary_location_mismatch"),
            ("inventory_locations", 1, dict(location_id=2), "duplicate_placement"),
            ("inventory_locations", 1, dict(location_id=99), "unavailable_location"),
            ("inventory_locations", 1, dict(inventory_id=99), "orphan_placement"),
        ]:
            with self.subTest(change=change):
                tables = sample()
                tables[table][index].update(change)
                self.assertIn(reason, reasons(tables))

    def test_resolved_builds_never_move_stock_again(self):
        tables = sample()
        hold, = tables["reserved_inventory"]
        stamp = "2025-01-03 12:00:01"
        tables["reserved_inventory"].extend([
            dict(hold, reservation_id=2, resolution="RETURNED", resolved_at=stamp,
                 returned_at=stamp, inventory_location_id=None),
            dict(hold, reservation_id=3, resolution="CONSUMED", resolved_at=stamp,
                 reservation_type="PERMANENT"),
        ])
        result = stage_stock(tables, identify)
        self.assertEqual(result["exceptions"], [])
        self.assertEqual([row["active"] for row in result["build_holds"]], [True, False, False])
        self.assertEqual(result["controls"]["active_build_units"], 2)
        self.assertEqual(result["controls"]["placed_units"], 5)

    def test_active_hold_identity_and_overcommit(self):
        tables = sample()
        hold, = tables["reserved_inventory"]
        tables["reserved_inventory"].append(dict(hold, reservation_id=2))
        self.assertEqual(reasons(tables), {"duplicate_build_hold", "build_exceeds_placement"})
        tables["reserved_inventory"][1].update(build_project_id=9, quantity_reserved=4)
        self.assertEqual(reasons(tables), {"build_exceeds_placement", "build_exceeds_lot"})
        hold.update(inventory_location_id=None, reservation_type="PERMANENT", part_id=4)
        self.assertTrue({"build_placement_mismatch", "build_inventory_mismatch",
                         "ambiguous_build_resolution"}.issubset(reasons(tables)))
        hold.update(inventory_location_id=11, inventory_id=9)
        self.assertIn("build_placement_mismatch", reasons(tables))

    def test_strict_projection_rejects_private_and_malformed_data_without_echo(self):
        for table, change in [
            ("inventory_items", dict(inventory_id=True)), ("inventory_items", dict(color_id=False)),
            ("inventory_items", dict(quantity=-1)), ("inventory_items", dict(quantity=2.0)),
            ("inventory_items", dict(bl_inventory_id=2**63)), ("inventory_items", dict(has_box=1)),
            ("inventory_items", dict(cost_per_unit=0.01)), ("inventory_items", dict(price_paid="1.000")),
            ("inventory_items", dict(price_per_unit="NaN")), ("inventory_items", dict(price_paid="-1")),
            ("inventory_items", dict(price_currency="usD")), ("inventory_items", dict(price_source="private")),
            ("inventory_items", dict(remarks="private")), ("inventory_items", dict(item_no=1)),
            ("inventory_items", dict(date_added="2025-02-31T00:00:00")),
            ("inventory_locations", dict(quantity=True)), ("locations", dict(is_archived=0)),
            ("reserved_inventory", dict(quantity_reserved=0)), ("reserved_inventory", dict(part_id=None)),
            ("reserved_inventory", dict(resolution="CONSUMED")),
            ("reserved_inventory", dict(returned_at="2025-01-01T12:00:00")),
        ]:
            with self.subTest(change=change):
                tables = sample()
                tables[table][0].update(change)
                with self.assertRaises(ValueError) as error:
                    stage_stock(tables, identify)
                self.assertNotIn("private", str(error.exception))

    def test_no_missing_tables_columns_or_duplicate_source_keys(self):
        for table, fields in FIELDS.items():
            tables = sample()
            self.assertEqual(set(tables[table][0]), set(fields))
            with self.assertRaises(ValueError):
                stage_stock({key: rows for key, rows in tables.items() if key != table}, identify)
            tables[table].append(tables[table][0])
            with self.assertRaises(ValueError):
                stage_stock(tables, identify)
            del tables[table][0][fields[-1]]
            with self.assertRaises(ValueError):
                stage_stock(tables, identify)
