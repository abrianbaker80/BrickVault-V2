"""Exercise both fictional snapshots and refusal paths across the whole importer."""

import contextlib
from copy import deepcopy
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from examples import example, uid
import rehearse
import snapshot
from snapshot import digest, encode, stage
from source_map import SOURCES


def rows(bundle, name):
    return bundle["sources"][name]["rows"]


def update(bundle, name):
    entry = bundle["sources"][name]
    entry["count"] = len(entry["rows"])
    entry["checksum"] = digest(sorted(entry["rows"], key=lambda r: r[entry["key"][0]]))


def reasons(bundle):
    return {e["reason"] for e in stage(bundle)["logical"]["exceptions"]}


class SnapshotTests(unittest.TestCase):
    def test_ordinary_snapshot_keeps_separate_sets_and_no_synthetic_remote_line(self):
        result = snapshot.rehearse(encode(example()).encode())
        self.assertEqual(result["identical_runs"], 2)
        self.assertIs(result["publish_allowed"], False)
        self.assertIs(result["promotion_allowed"], False)
        self.assertEqual(result["evidence"]["absent"], ["inventory_sync_acknowledgements"])
        self.assertEqual(len(SOURCES), 90)
        logical = result["logical"]
        self.assertEqual(logical["exceptions"], [])
        self.assertEqual(len(logical["crosswalk"]), 22)
        self.assertIsNone(logical["custody"]["lines"][0]["remote"])
        self.assertIsNone(logical["custody"]["orders"][0]["currency"])
        lots = logical["stock"]["lots"]
        self.assertEqual([(r["has_box"], r["has_instructions"]) for r in lots[1:]],
                         [(True, True), (False, False)])
        self.assertNotEqual(lots[1]["source"], lots[2]["source"])
        self.assertEqual(logical["controls"]["stock"]["paid_value_by_currency"], {"CAD": "3.69", "USD": "4.00"})

    def test_interruption_keeps_all_evidence_but_adds_no_stock(self):
        result = snapshot.rehearse(encode(example(interrupted=True)).encode())
        logical = result["logical"]
        self.assertEqual(result["evidence"]["absent"], [])
        self.assertEqual(len(logical["crosswalk"]), 30)
        self.assertEqual(logical["effects"]["counts"], dict(total=7, fenced=3, historical=4))
        self.assertEqual(logical["custody"]["figures"][0]["disposition"], "held_for_repair")
        self.assertEqual(logical["controls"]["stock"], example()["controls"]["stock"])
        self.assertEqual(logical["controls"]["custody"]["consumed_at_packing"], 1)
        self.assertEqual(logical["controls"]["custody"]["active_reservations"], 1)
        self.assertCountEqual([e["reason"] for e in logical["exceptions"]],
                              ["pending_client_request"] * 2 + ["packed_bridge", "verify_packed_deduction",
                               "verify_awaiting_parts_custody", "unresolved_dispatch"])

    def test_stable_identity_independent_of_snapshot_order_and_build(self):
        sample = example(interrupted=True)
        original = deepcopy(sample)
        before = stage(sample)
        self.assertEqual(sample, original)
        sample["snapshot"] = uid(300)
        sample["captured_at"] = "2026-01-03T12:00:00Z"
        for entry in sample["sources"].values():
            entry.get("rows", []).reverse()
        with patch.object(snapshot, "IMPORTER", "next"):
            after = stage(sample)
        self.assertNotEqual(before["evidence"], after["evidence"])
        self.assertEqual(before["logical_sha256"], after["logical_sha256"])
        sample["installation"] = uid(301)
        other = stage(sample)["logical"]["crosswalk"]
        self.assertFalse({r["source"] for r in after["logical"]["crosswalk"]} & {r["source"] for r in other})

    def test_unknown_missing_or_ambiguous_source_fails_closed(self):
        for mutation in (
            lambda b: b["sources"].pop("client_inventory"),
            lambda b: b["sources"].pop("schema_migrations"),
            lambda b: b["sources"].update(unmapped={}),
            lambda b: b["sources"]["colors"].update(key=["color_name"]),
            lambda b: b["sources"]["colors"].update(definition_sha256=digest("drift")),
            lambda b: b["sources"]["inventory_items"].update(count=True),
            lambda b: b["sources"]["order_items"].update(checksum=digest("drift")),
            lambda b: b["sources"]["inventory_events"].update(rows=[]),
            lambda b: b.update(captured_at="2026-02-01T11:00:00"),
            lambda b: b.update(installation=uid(0)),
            lambda b: b.update(format="live"),
            lambda b: b.update(archive_sha256="missing"),
        ):
            bundle = example()
            mutation(bundle)
            with self.assertRaises(ValueError):
                stage(bundle)

    def test_rejects_rehashed_duplicates_invalid_keys_wrong_precision_and_private_columns(self):
        for name, mutation in (
            ("orders", lambda rs: rs.append(dict(rs[0]))),
            ("parts", lambda rs: rs[0].update(part_id=True)),
            ("orders", lambda rs: rs[0].update(buyer_name="must never appear")),
            ("order_items", lambda rs: rs[0].update(price_per_unit="1.00001")),
            ("order_items", lambda rs: rs[0].update(quantity=-1)),
            ("order_items", lambda rs: rs[0].pop("color_id")),
            ("client_inventory", lambda rs: rs[0].update(journal_id="bad")),
        ):
            bundle = example(interrupted=True)
            mutation(rows(bundle, name))
            update(bundle, name)
            with self.assertRaises(ValueError):
                stage(bundle)

    def test_decision_rows_block_without_leaking_archived_contents(self):
        bundle = example()
        bundle["sources"]["ingest_jobs"].update(count=1, checksum=digest("private"))
        self.assertEqual(reasons(bundle), {"requires_mapping"})
        self.assertNotIn("private", encode(stage(bundle)["evidence"]["manifest"]["ingest_jobs"]))

    def test_control_mismatches_block_even_if_projection_checksum_matches(self):
        for field, replacement in (("recorded_units", 4), ("paid_value_by_currency", {"CAD": "7.69"}),
                                   ("unknown_cost_units", True)):
            sample = example()
            sample["controls"]["stock"][field] = replacement
            with self.assertRaises(ValueError):
                stage(sample)
        sample = example()
        rows(sample, "inventory_items")[0]["price_paid"] = "1.24"
        update(sample, "inventory_items")
        with self.assertRaises(ValueError):
            stage(sample)

    def test_money_without_currency_is_compared_per_source(self):
        for table, field in (("inventory_items", "cost_per_unit"), ("inventory_items", "price_per_unit"),
                             ("orders", "total_amount"), ("orders", "shipping_cost"), ("order_items", "price_per_unit")):
            bundle = example()
            rows(bundle, table)[0][field] = "0.01"
            update(bundle, table)
            with self.assertRaises(ValueError):
                stage(bundle)

    def test_lost_projection_and_nondeterministic_result_are_hard_failures(self):
        original = snapshot.catalog.stage_catalog

        def missing(*args):
            value = original(*args)
            value["rows"].pop()
            return value

        with patch.object(snapshot.catalog, "stage_catalog", missing), self.assertRaises(ValueError):
            stage(example())
        with patch.object(snapshot, "stage", side_effect=[{"a": 1}, {"a": 2}]), self.assertRaises(ValueError):
            snapshot.rehearse(encode(example()).encode())

    def test_definition_and_offset_validation_even_with_approved_probe(self):
        bundle = example()
        sources = bundle["sources"]
        observed = [dict(source=k, key=v["key"], count=v["count"], definition_sha256=v["definition_sha256"])
                    for k, v in sources.items() if k not in snapshot.CLIENTS]
        approved = digest({r["source"]: r["definition_sha256"] for r in observed})
        probe = [dict(server_version=180007, read_only=True, isolation="repeatable read"),
                 *observed, dict(relations=len(observed))]
        opts = dict(probe_data="\n".join(map(encode, probe)).encode(), approved_schema=approved)
        self.assertEqual(snapshot.rehearse(encode(bundle).encode(), **opts)["identical_runs"], 2)
        for client in snapshot.CLIENTS:
            changed = deepcopy(bundle)
            changed["sources"][client]["definition_sha256"] = digest("invalid")
            changed["schema_sha256"] = digest({k: v["definition_sha256"] for k, v in changed["sources"].items()})
            for mode in ({}, opts):
                with self.assertRaises(ValueError):
                    snapshot.rehearse(encode(changed).encode(), **mode)
        for offset in ("+00:99", "-13:60", "+24:00", "-24:01"):
            with self.assertRaises(ValueError):
                stage(dict(bundle, captured_at="2026-01-01T05:20:00" + offset))

    def test_require_exact_staged_rows_even_when_controls_unchanged(self):
        original = snapshot.stock.stage_stock
        for field, value in (("quantity", 100), ("price_paid", "7.33"), ("cost_per_unit", "1.0000"),
                             ("price_per_unit", None), ("price_currency", "USD")):
            def altered(*args):
                result = original(*args)
                lot = result["lots"][0]
                (lot if field == "quantity" else lot["money"])[field] = value
                return result

            with patch.object(snapshot.stock, "stage_stock", altered), self.assertRaises(ValueError):
                stage(example())

    def test_strict_json(self):
        for raw in (b'{"key":1,"key":2}', b'{"nested":{"a":2,"a":2}}', b'{"x":NaN}', b'{"x":2.50}'):
            with self.assertRaises(ValueError):
                snapshot.decode(raw)


class CustodyTests(unittest.TestCase):
    def test_zero_color_is_a_real_key_in_parts_and_build_holds(self):
        bundle = example()
        for table in ("colors", "inventory_items", "reserved_inventory", "order_items", "color_mappings"):
            field = "bricklink_color_id" if table == "color_mappings" else "color_id"
            rows(bundle, table)[0][field] = 0
            update(bundle, table)
        logical = stage(bundle)["logical"]
        self.assertEqual(logical["exceptions"], [])
        expected = snapshot.identity(bundle["installation"])("colors", 0)
        self.assertEqual(logical["stock"]["lots"][0]["color"], expected)
        self.assertEqual(logical["stock"]["build_holds"][0]["color"], expected)
        self.assertEqual(logical["custody"]["lines"][0]["color"], expected)

    def test_shared_bin_does_not_silently_release_build_holds(self):
        bundle = example()
        rows(bundle, "reserved_inventory")[0]["quantity_reserved"] = 2
        update(bundle, "reserved_inventory")
        bundle["controls"]["stock"]["active_build_units"] = 2
        self.assertEqual(reasons(bundle), {"combined_holds_exceed_stock"})

    def test_shipped_consumption_stays_history(self):
        bundle = example(interrupted=True)
        rows(bundle, "orders")[1].update(order_status="shipped", shipped_at="2026-01-02T11:00:00")
        update(bundle, "orders")
        result = stage(bundle)["logical"]
        self.assertNotIn("verify_packed_deduction", reasons(bundle))
        self.assertEqual(result["custody"]["orders"][1]["disposition"], "shipment_history")
        self.assertEqual(result["controls"]["stock"]["recorded_units"], 5)

    def test_contradictions_remain_visible_after_shipping(self):
        for count, picked, packed, location, reason in (
            (1, 2, 2, 31, "line_overallocated"),
            (1, 7, 1, 31, "line_overallocated"),
            (2, 1, 1, 31, "verify_historical_deduction"),
            (1, 1, 1, 33, "verify_substitution"),
        ):
            bundle = example(interrupted=True)
            rows(bundle, "orders")[1].update(order_status="shipped", shipped_at="2026-01-02T11:00:00")
            rows(bundle, "order_items")[1].update(quantity=count, quantity_picked=picked, quantity_packed=packed)
            rows(bundle, "order_item_allocations")[1].update(
                quantity_picked=packed, quantity_packed=packed, quantity_reserved=packed, inventory_location_id=location)
            bundle["controls"]["custody"].update(ordered=count + 1, picked=picked, packed=packed,
                                                  consumed_at_packing=packed)
            for name in ("orders", "order_items", "order_item_allocations"):
                update(bundle, name)
            self.assertIn(reason, reasons(bundle))

    def test_completed_figure_with_deleted_inventory_remains_history(self):
        bundle = example(interrupted=True)
        rows(bundle, "inventory_mutation_requests").append(
            dict(request_id=uid(11), has_request_payload=True, has_response_payload=True))
        rows(bundle, "pending_minifigures")[0].update(
            status="completed", completion_request_id=uid(11), original_inventory_id=88,
            completed_at="2026-02-03T22:48:00+00:00")
        for name in ("pending_minifigures", "inventory_mutation_requests"):
            update(bundle, name)
        bundle["controls"]["custody"]["awaiting_parts"] = 0
        result = stage(bundle)["logical"]
        self.assertEqual(result["custody"]["figures"][0]["disposition"], "completion_history")
        self.assertNotIn("figure_completion_mismatch", reasons(bundle))
        self.assertEqual(result["controls"]["stock"]["recorded_units"], 5)
        figures = rows(bundle, "pending_minifigures")
        figures.append(dict(figures[0], pending_id=uid(88), unit_index=2))
        update(bundle, "pending_minifigures")
        self.assertIn("duplicate_figure_completion", reasons(bundle))

    def test_orphans_wrong_bindings_and_cancellations_are_fenced(self):
        for stream, patch_values, reason in (
            ("orders", dict(order_status="cancelled"), "cancelled_custody"),
            ("orders", dict(order_status="npx"), "status_review"),
            ("orders", dict(order_direction="out"), "purchase_review"),
            ("order_items", dict(inventory_id=812), "unbound_demand"),
            ("order_items", dict(order_id=812), "orphan_order_line"),
            ("order_items", dict(bl_inventory_id=812), "demand_lot_mismatch"),
            ("order_item_allocations", dict(inventory_location_id=33), "verify_substitution"),
            ("order_item_allocations", dict(inventory_location_id=800), "orphan_allocation"),
            ("parts", dict(part_num="changed"), "unresolved_part_number"),
            ("sync_queue", dict(inventory_id=888), "missing_effect_target"),
            ("sync_queue", dict(attempt_inventory_id=888), "verify_historical_binding"),
        ):
            sample = example()
            rows(sample, stream)[0].update(patch_values)
            update(sample, stream)
            self.assertIn(reason, reasons(sample))

    def test_shortage_survives_without_inventing_a_reservation(self):
        bundle = example()
        rows(bundle, "order_items")[0].update(quantity_reserved=0)
        rows(bundle, "order_item_allocations").clear()
        rows(bundle, "order_item_shortages").append(
            dict(shortage_id=99, order_id=15, order_item_id=61, required_qty=1, packed_qty=0, shortage_qty=1))
        bundle["controls"]["custody"].update(active_reservations=0, shortages=1)
        for table in ("order_items", "order_item_allocations", "order_item_shortages"):
            update(bundle, table)
        self.assertEqual(reasons(bundle), {"uncovered_demand", "verify_shortage"})


class CommandTests(unittest.TestCase):
    def test_examples_nonoverwrite_and_sanitized_diagnostics(self):
        with TemporaryDirectory() as tmp, contextlib.redirect_stdout(StringIO()), \
                contextlib.redirect_stderr(StringIO()) as errors:
            root = Path(tmp)
            for mode, expected in (([], 0), (["--interrupted"], 2)):
                source = root / f"case{expected}.json"
                target = root / f"receipt{expected}.json"
                self.assertEqual(rehearse.main(["example", *mode, str(source)]), 0)
                immutable = source.read_bytes()
                args = ["run", str(source), str(target)]
                self.assertEqual(rehearse.main(args), expected)
                receipt = target.read_bytes()
                self.assertEqual(snapshot.decode(receipt)["identical_runs"], 2)
                self.assertEqual(rehearse.main(args), 1)
                self.assertEqual(target.read_bytes(), receipt)
                self.assertEqual(source.read_bytes(), immutable)
            bad = root / "never-echo"
            bad.write_text('{"never-echo":null}', encoding="utf-8")
            self.assertEqual(rehearse.main(["run", str(bad), str(root / "rejected")]), 1)
            self.assertFalse((root / "rejected").exists())
            (root / ".git").touch()
            self.assertEqual(rehearse.main(["example", str(root / "tracked")]), 1)
            self.assertFalse((root / "tracked").exists())
            self.assertNotIn("never-echo", errors.getvalue())
