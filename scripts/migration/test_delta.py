"""Fictional two-snapshot checks. Never consult the current store or a running app."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from controls import source_controls
from delta import compare_snapshots
from examples import delta_example, example, uid
import rehearse
from snapshot import decode, digest, encode


def raw(bundle):
    return encode(bundle).encode()


def updated(bundle, *names):
    sources = bundle["sources"]
    for name in names:
        entry = sources[name]
        rows = sorted(entry["rows"], key=lambda r: r[entry["key"][0]])
        entry.update(count=len(rows), checksum=digest(rows))
    bundle["controls"] = source_controls({k: v["rows"] for k, v in sources.items() if "rows" in v})
    return bundle


class DeltaTests(TestCase):
    def test_debit_is_checked_per_lot_and_placement(self):
        result = compare_snapshots(raw(example()), raw(delta_example()))
        self.assertEqual(result["review"], {})
        self.assertEqual(result["lots"], result["placements"])
        self.assertEqual(result["lots"], dict(before=5, after=4, new_packed_units=1,
                                             excess=0, short=0, unresolved_keys=0))
        self.assertEqual(sum(c["retained"] for c in result["streams"].values()), 22)
        self.assertEqual(sum(c["added"] for c in result["streams"].values()), 3)
        self.assertEqual(result["streams"]["inventory_locations"]["changed"], 1)
        self.assertIs(result["publish_allowed"], False)
        self.assertIs(result["promotion_allowed"], False)
        self.assertNotIn("Fiction-1", encode(result))
        self.assertNotIn(uid(100), encode(result))

    def test_wrong_bin_hidden_by_correct_lot_and_store_totals(self):
        result = compare_snapshots(raw(example()), raw(delta_example(wrong_bin=True)))
        self.assertEqual(result["lots"]["unresolved_keys"], 0)
        self.assertEqual(result["placements"]["excess"], 1)
        self.assertEqual(result["placements"]["short"], 1)
        self.assertEqual(result["review"]["unexplained_placements"], 2)
        self.assertEqual(result["review"]["later_fenced_lines"], 1)

    def test_transition_to_shipped_never_debits_a_prior_pack_twice(self):
        earlier = delta_example()
        earlier.update(snapshot=uid(108), captured_at="2026-01-03T11:45:00Z")
        earlier["sources"]["orders"]["rows"][1].update(order_status="packed", shipped_at=None, drive_thru_sent=False)
        updated(earlier, "orders")
        result = compare_snapshots(raw(earlier), raw(delta_example()))
        self.assertEqual(result["placements"]["new_packed_units"], 0)
        self.assertEqual(result["lots"]["unresolved_keys"], 0)
        self.assertIn("earlier_exceptions", result["review"])

    def test_substitution_and_conflicting_binding_cannot_explain_deduction(self):
        for table, fields in [("order_item_allocations", dict(is_substitution=True)),
                              ("order_items", dict(item_no="Changed")),
                              ("order_items", dict(bl_inventory_id=1012))]:
            bundle = delta_example()
            bundle["sources"][table]["rows"][-1].update(fields)
            result = compare_snapshots(raw(example()), raw(updated(bundle, table)))
            self.assertEqual(result["lots"]["short"], 1)
            self.assertEqual(result["review"]["unresolved_consumption"], 1)

    def test_changed_prior_consumption_dropped_sources_and_reused_keys(self):
        earlier = delta_example()
        later = delta_example()
        later.update(snapshot=uid(110), captured_at="2026-01-06T11:45:00Z")
        sources = later["sources"]
        sources["order_item_allocations"]["rows"][-1]["consumed_at"] = "2026-01-03T11:05:00"
        sources["inventory_mutation_requests"]["rows"].clear()
        sources["inventory_items"]["rows"][0]["bl_inventory_id"] = 888
        updated(later, "order_item_allocations", "inventory_mutation_requests", "inventory_items")
        result = compare_snapshots(raw(earlier), raw(later))
        for key in ("changed_consumption", "removed_sources", "rebound_inventory_items"):
            self.assertEqual(result["review"][key], 1)
        self.assertEqual(result["lots"]["new_packed_units"], 0)

    def test_retained_history_must_still_match_its_lot_in_both_snapshots(self):
        earlier, later = delta_example(), delta_example()
        later.update(snapshot=uid(109), captured_at="2026-01-06T11:45:00Z")
        for bundle in (earlier, later):
            bundle["sources"]["order_items"]["rows"][1]["bl_inventory_id"] = 1012
            updated(bundle, "order_items")
        result = compare_snapshots(raw(earlier), raw(later))
        self.assertEqual(result["review"], {"earlier_unresolved_consumption": 1, "unresolved_consumption": 1})
        self.assertEqual(result["lots"]["new_packed_units"], 0)

    def test_backfilled_consumption_on_a_prior_shipment_cannot_clear_a_loss(self):
        earlier, later = delta_example(), delta_example()
        later.update(snapshot=uid(109), captured_at="2026-01-06T11:45:00Z")
        for bundle, count in ((earlier, 4), (later, 3)):
            bundle["sources"]["inventory_items"]["rows"][0]["quantity"] = count
            bundle["sources"]["inventory_locations"]["rows"][1]["quantity"] = count - 2
            updated(bundle, "inventory_items", "inventory_locations")
        later["sources"]["order_items"]["rows"][1].update(quantity=2, quantity_picked=2, quantity_packed=2)
        allocations = later["sources"]["order_item_allocations"]["rows"]
        allocations.append(dict(allocations[-1], allocation_id=74))
        updated(later, "order_items", "order_item_allocations")
        result = compare_snapshots(raw(earlier), raw(later))
        self.assertEqual(result["review"]["prior_order_not_open"], 1)
        self.assertEqual(result["lots"]["short"], 1)
        self.assertEqual(result["placements"]["new_packed_units"], 0)

    def test_contradictory_local_packing_times_never_credit_a_deduction(self):
        for name, changes in [
            ("order_item_allocations", dict(consumed_at="2026-02-01T00:00:00")),
            ("orders", dict(shipped_at="2026-01-03T10:30:00")),
            ("orders", dict(date_ordered="2026-01-04T09:00:00")),
            ("orders", dict(packed_at=None)),
            ("orders", dict(shipped_at=None)),
        ]:
            later = delta_example()
            later["sources"][name]["rows"][-1].update(changes)
            result = compare_snapshots(raw(example()), raw(updated(later, name)))
            self.assertEqual(result["review"]["unverified_packing_time"], 1)
            self.assertEqual(result["lots"]["short"], 1)
            self.assertEqual(result["placements"]["new_packed_units"], 0)

    def test_existing_hold_reassigned_to_another_placement(self):
        later = example()
        later.update(snapshot=uid(108), captured_at="2026-01-03T11:45:00Z")
        later["sources"]["reserved_inventory"]["rows"][0]["inventory_location_id"] = 32
        result = compare_snapshots(raw(example()), raw(updated(later, "reserved_inventory")))
        self.assertEqual(result["review"], {"rebound_reserved_inventory": 1})

    def test_command_validates_both_files_before_reading_either(self):
        with TemporaryDirectory() as tmp, redirect_stderr(StringIO()):
            existing = Path(tmp) / "earlier"
            existing.write_bytes(raw(example()))
            with patch.object(Path, "read_bytes", side_effect=AssertionError("unexpected read")):
                for paths in [(tmp, str(existing)), (str(existing), tmp)]:
                    self.assertEqual(rehearse.main(["compare", *paths, str(Path(tmp) / "report")]), 1)

    def test_incompatible_or_chronologically_ambiguous_pair_rejected(self):
        for fields in [dict(installation=uid(300)), dict(snapshot=uid(101)),
                       dict(captured_at="2026-01-02T11:00:00+01:00"),
                       dict(migration_sha256=digest("new migration"))]:
            with self.assertRaises(ValueError):
                compare_snapshots(raw(example()), raw(dict(delta_example(), **fields)))
        with self.assertRaises(ValueError):
            compare_snapshots(raw(delta_example()), raw(example()))
        with self.assertRaises(ValueError):
            compare_snapshots(raw(example()), raw(example(interrupted=True)))

    def test_command_does_not_replace_a_receipt(self):
        with TemporaryDirectory() as tmp, redirect_stderr(StringIO()), redirect_stdout(StringIO()):
            first = str(Path(tmp) / "first")
            self.assertEqual(rehearse.main(["example", first]), 0)
            for opt, status in (("--shipped", 0), ("--wrong-bin", 2)):
                later, report = first + opt, first + opt + ".report"
                self.assertEqual(rehearse.main(["example", opt, later]), 0)
                args = ["compare", first, later, report]
                self.assertEqual(rehearse.main(args), status)
                data = Path(report).read_bytes()
                self.assertEqual(bool(decode(data)["review"]), bool(status))
                self.assertEqual(rehearse.main(args), 1)
                self.assertEqual(Path(report).read_bytes(), data)
