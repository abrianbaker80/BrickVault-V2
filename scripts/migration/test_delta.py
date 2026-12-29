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
from history import CACHE
import rehearse
from snapshot import decode, digest, encode, identity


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


def shipment_with_edits():
    """Pack from 32, move one from 31 to 32, and adjust two other lots in the same bin."""
    earlier, later = example(), delta_example()
    for bundle, quantities in ((earlier, (3, 1, 2, 3)), (later, (2, 1, 3, 2))):
        lots = bundle["sources"]["inventory_items"]["rows"]
        places = bundle["sources"]["inventory_locations"]["rows"]
        for place, qty in zip(places, quantities, strict=True):
            place["quantity"] = qty
        for lot in lots:
            lot["quantity"] = sum(p["quantity"] for p in places if p["inventory_id"] == lot["inventory_id"])
        updated(bundle, "inventory_items", "inventory_locations")
    return earlier, later


class DeltaTests(TestCase):
    def test_debit_is_checked_per_lot_and_placement(self):
        result = compare_snapshots(raw(example()), raw(delta_example()))
        self.assertEqual(result["review"], {})
        self.assertEqual(result["lot_evidence_changes"], [])
        self.assertEqual(result["listing_binding_changes"], [])
        self.assertEqual(result["lots"], result["placements"])
        self.assertEqual(result["movement_trace"], dict(lots=[], placements=[]))
        self.assertEqual(result["lots"], dict(before=5, after=4, new_packed_units=1,
                                             excess=0, short=0, unresolved_keys=0))
        self.assertEqual(sum(c["retained"] for c in result["streams"].values()), 22)
        self.assertEqual(sum(c["added"] for c in result["streams"].values()), 3)
        self.assertEqual(result["streams"]["inventory_locations"]["changed"], 1)
        self.assertIs(result["publish_allowed"], False)
        self.assertIs(result["promotion_allowed"], False)
        self.assertNotIn("Fiction-1", encode(result))
        self.assertNotIn(uid(100), encode(result))

    def test_changed_completed_action_needs_review_even_with_the_same_local_and_remote_lot(self):
        earlier, later = example(), delta_example()
        identify = identity(earlier["installation"])
        later["sources"]["sync_queue"]["rows"][0].update(operation="DELETE", attempt_operation="DELETE")
        result = compare_snapshots(raw(earlier), raw(updated(later, "sync_queue")))
        self.assertEqual(result["review"], {"changed_sync_queue": 1})
        change, = result["operation_evidence_changes"]
        self.assertEqual(change["source"], identify("sync_queue", 10))
        self.assertEqual(change["changed_fields"], ["queued_action", "action"])
        self.assertEqual((change["before"]["action"], change["after"]["action"]), ("UPDATE", "DELETE"))
        for side in ("before", "after"):
            self.assertEqual(change[side]["attempt_remote_lot"], identify(CACHE, 999))
            self.assertEqual(change[side]["target"], identify("inventory_items", 11))
        self.assertFalse(result["publish_allowed"] or result["promotion_allowed"])

    def test_operation_review_preserves_retargeting_and_lost_completion_evidence(self):
        later = delta_example()
        later["sources"]["sync_queue"]["rows"][0].update(
            inventory_id=12, attempt_inventory_id=1012, status="PENDING", retry_count=0,
            has_remote_result=False, has_processed_at=False)
        result = compare_snapshots(raw(example()), raw(updated(later, "sync_queue")))
        self.assertEqual(result["review"]["changed_sync_queue"], 1)
        change, = result["operation_evidence_changes"]
        self.assertCountEqual(change["changed_fields"], [
            "target", "attempt_remote_lot", "state", "attempts", "has_remote_result", "has_completion_time"])
        self.assertEqual(change["before"]["state"], "COMPLETED")
        self.assertIs(change["after"]["has_remote_result"], False)
        self.assertEqual(change["after"]["attempts"], 0)

    def test_unchanged_queue_entry_does_not_inherit_a_siblings_change(self):
        later = delta_example()
        rows = later["sources"]["sync_queue"]["rows"]
        rows.append(dict(rows[0], queue_id=12))
        result = compare_snapshots(raw(example()), raw(updated(later, "sync_queue")))
        self.assertEqual(result["streams"]["sync_queue"], dict(retained=1, changed=1, added=1, removed=0))
        self.assertEqual(result["operation_evidence_changes"], [])
        self.assertEqual(result["review"], {})

    def test_malformed_fulfillment_reference_keeps_the_other_step_evidence(self):
        steps = "order_fulfillment_steps"
        for invalid in (dict(operation_id=None), dict(action=None)):
            with self.subTest(invalid=invalid):
                earlier, later = example(interrupted=True), example(interrupted=True)
                later.update(snapshot=uid(104), captured_at="2026-01-04T10:00:00Z", database_sha256=digest("later"))
                earlier["sources"][steps]["rows"][0].update(invalid)
                step = later["sources"][steps]["rows"][0]
                step.update(order_id=15, action="SHIP_STATUS", attempts=2, state="COMPLETED",
                            has_completed_at=True, has_remote_result=True)
                step.update(invalid)
                report = compare_snapshots(raw(updated(earlier, steps)), raw(updated(later, steps)))
                change, = report["operation_evidence_changes"]
                self.assertEqual(report["review"]["changed_" + steps], 1)
                self.assertEqual(report["streams"][steps]["changed"], 1)
                fields = ["target", "state", "attempts", "has_remote_result", "has_completion_time"]
                if "operation_id" in invalid:
                    fields.append("action")
                    self.assertIsNone(change["after"]["operation"])
                else:
                    self.assertEqual(change["after"]["action"], "unknown")
                    self.assertIsNotNone(change["after"]["operation"])
                self.assertCountEqual(change["changed_fields"], fields)
                self.assertFalse(report["publish_allowed"] or report["promotion_allowed"])

    def test_step_and_acknowledgement_review_keeps_distinct_identities_and_absent_evidence(self):
        earlier, later = example(interrupted=True), example(interrupted=True)
        later.update(snapshot=uid(104), captured_at="2026-01-04T10:00:00Z", database_sha256=digest("later"))
        steps, acks = "order_fulfillment_steps", "inventory_sync_acknowledgements"
        later["sources"][steps]["rows"][0].update(operation_id=uid(9), action="SHIP_STATUS")
        later["sources"][acks]["rows"][0].update(source="reconciliation", has_remote_snapshot=False)
        result = compare_snapshots(raw(earlier), raw(updated(later, steps, acks)))
        for stream in (steps, acks):
            self.assertEqual(result["review"]["changed_" + stream], 1)
        step, ack = result["operation_evidence_changes"]
        self.assertEqual(step["changed_fields"], ["operation", "action"])
        self.assertEqual(ack["changed_fields"], ["origin", "has_remote_snapshot"])
        self.assertTrue(ack["before"]["has_remote_snapshot"])
        self.assertFalse(ack["after"]["has_remote_snapshot"])
        self.assertNotIn(uid(9), encode(result))

    def test_unit_cost_and_paid_evidence_are_compared_separately_from_stock(self):
        original = example()
        key = identity(original["installation"])("inventory_items", 11)
        for field, value in (("cost_per_unit", None), ("cost_per_unit", "0.0000"),
                             ("cost_per_unit", "1.2321"), ("price_paid", None),
                             ("price_paid", "0.00"), ("price_paid", "1.24"),
                             ("price_currency", "USD"), ("price_source", "manual")):
            with self.subTest(field=field, value=value):
                later = delta_example()
                later["sources"]["inventory_items"]["rows"][0][field] = value
                result = compare_snapshots(raw(original), raw(updated(later, "inventory_items")))
                self.assertEqual(result["review"], {"changed_" + field: 1})
                change, = result["lot_evidence_changes"]
                self.assertEqual(change["lot"], key)
                self.assertFalse(change["identity_changed"])
                self.assertEqual(change["changed_fields"], [field])
                self.assertEqual(change["before"][field], original["sources"]["inventory_items"]["rows"][0][field])
                self.assertEqual(change["after"][field], value)
                self.assertIsNone(change["after"]["cost_currency"])
                self.assertEqual((change["before"]["quantity"], change["after"]["quantity"]), (3, 2))
                self.assertEqual(result["lots"]["new_packed_units"], 1)
                self.assertNotIn("Fiction-1", encode(result))

    def test_equal_amounts_and_local_timestamps_keep_original_stream_difference(self):
        later = delta_example()
        rows = later["sources"]["inventory_items"]["rows"]
        rows[0].update(cost_per_unit="1.232", date_added="2026-01-01 10:00:00.000000")
        rows[1].update(price_paid="2", price_per_unit="9")
        result = compare_snapshots(raw(example()), raw(updated(later, "inventory_items")))
        self.assertEqual(result["review"], {})
        self.assertEqual(result["lot_evidence_changes"], [])
        self.assertEqual(result["streams"]["inventory_items"]["changed"], 2)
        self.assertEqual(result["lots"]["new_packed_units"], 1)

    def test_changed_selling_price_requires_review_separately_from_paid_and_cost_fields(self):
        later = delta_example()
        rows = later["sources"]["inventory_items"]["rows"]
        rows[0].update(cost_per_unit="1.232", date_added="2026-01-01 10:00:00.000000")
        rows[1].update(price_paid="2", price_per_unit="12.34")
        result = compare_snapshots(raw(example()), raw(updated(later, "inventory_items")))
        self.assertEqual(result["review"], {"asking_prices": 1})
        self.assertEqual(result["lot_evidence_changes"], [])
        self.assertEqual(result["streams"]["inventory_items"]["changed"], 2)
        self.assertEqual(result["lots"]["new_packed_units"], 1)
        row, = result["asking_prices"]["rows"]
        self.assertEqual(row["transition"], "changed")
        self.assertEqual(row["earlier"]["price_per_unit"], "9.0000")
        self.assertEqual(row["later"]["price_per_unit"], "12.34")

    def test_command_compares_asks_with_and_without_history(self):
        with TemporaryDirectory() as tmp, redirect_stdout(StringIO()):
            a, b, diff, report = (str(Path(tmp) / name) for name in ("a", "b", "diff", "report"))
            self.assertEqual(rehearse.main(["example", a]), 0)
            self.assertEqual(rehearse.main(["example", "--changed-asks", b]), 0)
            self.assertEqual(rehearse.main(["compare", a, b, diff]), 2)
            self.assertEqual(rehearse.main(["reconcile", a, b, report]), 2)
            detail = decode(Path(diff).read_bytes())
            summary = decode(Path(report).read_bytes())
        asks = detail["asking_prices"]
        self.assertEqual(detail["review"], {"asking_prices": 2})
        self.assertEqual(asks["controls"], summary["changes"]["asking_prices"])
        self.assertEqual(asks["controls"]["transitions"], {"changed": 2, "unchanged": 1})
        self.assertEqual(asks["controls"]["history_transitions"], {"added": 1})
        self.assertEqual(detail["lot_evidence_changes"], [])
        self.assertEqual(detail["lots"]["unresolved_keys"], 0)
        identify = identity(example()["installation"])
        indexed = {row["lot"]: row for row in asks["rows"]}
        part = indexed[identify("inventory_items", 11)]["later"]
        boxed = indexed[identify("inventory_items", 12)]["later"]
        self.assertEqual((part["price_per_unit"], part["history"]), ("4.0001", []))
        self.assertEqual(boxed["price_per_unit"], "9.5000")
        self.assertEqual(boxed["history"][0]["source"], identify("price_history", 81))
        self.assertNotIn(identify("inventory_items", 11), encode(summary))
        self.assertNotIn("9.5000", encode(summary))
        self.assertIsNone(asks["currency"])
        self.assertFalse(asks["posting_allowed"] or asks["publish_allowed"])

    def test_opposing_changes_and_unknown_to_zero_survive_unchanged_store_totals(self):
        earlier, later = example(), delta_example()
        for bundle, costs, paid in ((earlier, (None, "0.0000"), ("2.00", "2.00")),
                                    (later, ("0.0000", None), ("2.01", "1.99"))):
            for lot, cost, amount in zip(bundle["sources"]["inventory_items"]["rows"][1:], costs, paid):
                lot.update(cost_per_unit=cost, price_paid=amount)
            updated(bundle, "inventory_items")
        result = compare_snapshots(raw(earlier), raw(later))
        self.assertEqual(result["review"], {"changed_cost_per_unit": 2, "changed_price_paid": 2})
        changes = result["lot_evidence_changes"]
        self.assertEqual([r["lot"] for r in changes], sorted(identity(earlier["installation"])("inventory_items", i)
                                                           for i in (12, 13)))
        self.assertEqual({(r["before"]["cost_per_unit"], r["after"]["cost_per_unit"]) for r in changes},
                         {(None, "0.0000"), ("0.0000", None)})
        self.assertTrue(all(r["changed_fields"] == ["cost_per_unit", "price_paid"] for r in changes))

    def test_changed_creation_date_withholds_the_new_debit_even_when_before_packing(self):
        for when in ("2026-01-01T10:00:00.000001", "2026-01-03T11:00:00.000001", None):
            later = delta_example()
            later["sources"]["inventory_items"]["rows"][0]["date_added"] = when
            result = compare_snapshots(raw(example()), raw(updated(later, "inventory_items")))
            self.assertEqual(result["review"]["changed_date_added"], 1)
            self.assertEqual(result["review"]["rebound_inventory_items"], 1)
            change, = result["lot_evidence_changes"]
            self.assertEqual(change["changed_fields"], ["date_added"])
            self.assertTrue(change["identity_changed"])
            self.assertEqual(change["after"]["date_added"], when)
            self.assertEqual(result["lots"]["new_packed_units"], 0)
            self.assertEqual(result["placements"]["short"], 1)

    def test_even_an_unchanged_key_cannot_prove_packing_before_creation(self):
        for when in ("2026-01-03T11:00:00.000001", None):
            earlier, later = example(), delta_example()
            for bundle in (earlier, later):
                bundle["sources"]["inventory_items"]["rows"][0]["date_added"] = when
                updated(bundle, "inventory_items")
            result = compare_snapshots(raw(earlier), raw(later))
            self.assertEqual(result["lot_evidence_changes"], [])
            self.assertEqual(result["review"]["unverified_packing_time"], 1)
            self.assertEqual(result["lots"]["short"], 1)
            self.assertEqual(result["placements"]["new_packed_units"], 0)

    def test_command_flags_a_lost_cost_even_when_the_shipment_reconciles(self):
        later = delta_example()
        later["sources"]["inventory_items"]["rows"][0]["cost_per_unit"] = None
        with TemporaryDirectory() as tmp, redirect_stdout(StringIO()):
            first, second, report = (Path(tmp) / name for name in ("first", "second", "comparison"))
            first.write_bytes(raw(example()))
            second.write_bytes(raw(updated(later, "inventory_items")))
            self.assertEqual(rehearse.main(["compare", str(first), str(second), str(report)]), 2)
            result = decode(report.read_bytes())
            self.assertEqual(result["review"], {"changed_cost_per_unit": 1})
            self.assertIsNone(result["lot_evidence_changes"][0]["after"]["cost_per_unit"])
            self.assertFalse(result["publish_allowed"] or result["promotion_allowed"])

    def test_listing_reappearing_under_a_new_key_keeps_each_observation_separate(self):
        earlier, later = example(), delta_example()
        identify = identity(earlier["installation"])
        earlier["sources"]["inventory_items"]["rows"][1]["cost_per_unit"] = "0.0042"
        sources = later["sources"]
        sources["inventory_items"]["rows"][1].update(inventory_id=14, price_paid=None, price_currency="EUR",
                                                       price_source="import", date_added="2026-01-03T09:00:00")
        sources["inventory_locations"]["rows"][2]["inventory_id"] = 14
        result = compare_snapshots(raw(updated(earlier, "inventory_items")),
                                   raw(updated(later, "inventory_items", "inventory_locations")))
        self.assertEqual(result["review"]["changed_listing_bindings"], 1)
        self.assertEqual(result["lot_evidence_changes"], [])
        group, = result["listing_binding_changes"]
        self.assertEqual(group["listing"], identify(CACHE, 1012))
        self.assertEqual(group["before"], [dict(lot=identify("inventory_items", 12), quantity=1,
            cost_per_unit="0.0042", cost_currency=None, price_paid="2.00", price_currency="USD",
            price_source="manual", date_added="2026-01-01T10:00:00")])
        self.assertEqual(group["after"], [dict(lot=identify("inventory_items", 14), quantity=1,
            cost_per_unit=None, cost_currency=None, price_paid=None, price_currency="EUR",
            price_source="import", date_added="2026-01-03T09:00:00")])
        self.assertEqual(result["lots"]["new_packed_units"], 1)  # unaffected listing
        self.assertNotIn("Sample-2", encode(group))
        lots = {row["source"]: row for row in result["movement_trace"]["lots"]}
        old, new = (lots[identify("inventory_items", key)] for key in (12, 14))
        self.assertEqual((old["after"], old["difference"]), (None, -1))
        self.assertEqual((new["before"], new["difference"]), (None, 1))
        self.assertIn("listing_uncertain", old["identity_review"])
        self.assertIn("listing_uncertain", new["identity_review"])

        sources["inventory_locations"]["rows"][2]["inventory_location_id"] = 35
        moved = compare_snapshots(raw(earlier), raw(updated(later, "inventory_locations")))
        placements = moved["movement_trace"]["placements"]
        self.assertEqual({row["source"]: row["difference"] for row in placements},
                         {identify("inventory_locations", 33): -1, identify("inventory_locations", 35): 1})
        for row in placements:
            self.assertIn("listing_uncertain", row["identity_review"])
        self.assertEqual(moved["placements"]["new_packed_units"], 1)

    def test_swapped_listings_do_not_imply_cost_or_custody_continuity(self):
        earlier = example()
        identify = identity(earlier["installation"])
        rows = earlier["sources"]["inventory_items"]["rows"]
        rows[0].update(bl_inventory_id=1012, cost_per_unit=None)
        rows[1].update(bl_inventory_id=999, cost_per_unit="0.0010")
        result = compare_snapshots(raw(updated(earlier, "inventory_items")), raw(delta_example()))
        self.assertEqual(result["review"]["changed_listing_bindings"], 2)
        changes = result["listing_binding_changes"]
        self.assertEqual([r["listing"] for r in changes], sorted(identify(CACHE, i) for i in (999, 1012)))
        for remote, start, end in ((999, 12, 11), (1012, 11, 12)):
            group = next(r for r in changes if r["listing"] == identify(CACHE, remote))
            self.assertEqual([r["lot"] for r in group["before"]], [identify("inventory_items", start)])
            self.assertEqual([r["lot"] for r in group["after"]], [identify("inventory_items", end)])
        self.assertEqual(result["review"]["changed_cost_per_unit"], 2)
        self.assertTrue(all(r["identity_changed"] for r in result["lot_evidence_changes"]))
        self.assertEqual(result["placements"]["new_packed_units"], 0)

    def test_duplicate_listing_changes_block_even_the_original_unchanged_key(self):
        for left, right in (([11], [11, 12]), ([11, 12], [11]), ([11, 12], [11, 13]), ([11, 12], [11, 12])):
            with self.subTest(left=left, right=right):
                earlier, later = example(), delta_example()
                identify = identity(earlier["installation"])
                for bundle, owners in ((earlier, left), (later, right)):
                    for lot in bundle["sources"]["inventory_items"]["rows"]:
                        if lot["inventory_id"] in owners:
                            lot["bl_inventory_id"] = 999
                    updated(bundle, "inventory_items")
                result = compare_snapshots(raw(earlier), raw(later))
                self.assertEqual(result["placements"]["new_packed_units"], 0)
                self.assertEqual(result["lots"]["short"], 1)
                for level in ("lots", "placements"):
                    row, = result["movement_trace"][level]
                    self.assertIn("listing_uncertain", row["identity_review"])
                self.assertEqual(result["review"]["unresolved_consumption"], 1)
                if left == right:
                    self.assertEqual(result["listing_binding_changes"], [])
                    self.assertNotIn("changed_listing_bindings", result["review"])
                    continue
                group, = result["listing_binding_changes"]
                self.assertEqual(group["listing"], identify(CACHE, 999))
                for side, owners in (("before", left), ("after", right)):
                    self.assertEqual([r["lot"] for r in group[side]],
                                     sorted(identify("inventory_items", i) for i in owners))

    def test_unbound_and_unmatched_listings_are_never_paired(self):
        earlier, later = example(), delta_example()
        earlier["sources"]["inventory_items"]["rows"][1]["bl_inventory_id"] = None
        later["sources"]["inventory_items"]["rows"][1]["bl_inventory_id"] = 123456789
        later["sources"]["inventory_items"]["rows"][2]["bl_inventory_id"] = None
        result = compare_snapshots(raw(updated(earlier, "inventory_items")), raw(updated(later, "inventory_items")))
        self.assertEqual(result["listing_binding_changes"], [])
        self.assertNotIn("changed_listing_bindings", result["review"])
        self.assertEqual(result["lots"]["new_packed_units"], 1)
        self.assertNotIn("123456789", encode(result))

    def test_rebinding_does_not_repeat_a_previous_deduction(self):
        earlier, later = delta_example(), delta_example()
        later.update(snapshot=uid(110), captured_at="2026-01-06T11:45:00Z")
        later["sources"]["inventory_items"]["rows"][1]["bl_inventory_id"] = 999
        result = compare_snapshots(raw(earlier), raw(updated(later, "inventory_items")))
        self.assertEqual(result["review"]["changed_listing_bindings"], 1)
        self.assertEqual(result["placements"]["new_packed_units"], 0)
        self.assertEqual(result["lots"]["unresolved_keys"], 0)

    def test_packing_cannot_mask_opposite_edits_or_a_bin_transfer(self):
        earlier, later = shipment_with_edits()
        result = compare_snapshots(raw(earlier), raw(later))
        self.assertEqual(result["review"], dict(unexplained_lots=2, unexplained_placements=4))
        self.assertEqual(result["lots"], dict(before=9, after=8, new_packed_units=1,
                                             excess=1, short=1, unresolved_keys=2))
        self.assertEqual(result["placements"], dict(before=9, after=8, new_packed_units=1,
                                                   excess=2, short=2, unresolved_keys=4))
        identify = identity(earlier["installation"])
        trace = result["movement_trace"]
        self.assertEqual({r["source"]: r["difference"] for r in trace["lots"]},
                         {identify("inventory_items", 12): 1, identify("inventory_items", 13): -1})
        self.assertTrue(all(r["new_packed_units"] == 0 and not r["allocations"] for r in trace["lots"]))
        positions = {r["source"]: r for r in trace["placements"]}
        packed = identify("inventory_locations", 32)
        self.assertEqual({k: r["difference"] for k, r in positions.items()},
                         {identify("inventory_locations", i): d for i, d in ((31, -1), (32, 1), (33, 1), (34, -1))})
        self.assertEqual(positions[packed]["before"], positions[packed]["after"])
        self.assertEqual(positions[packed]["new_packed_units"], 1)
        self.assertEqual([a for r in positions.values() for a in r["allocations"]], [
            dict(allocation=identify("order_item_allocations", 73), order=identify("orders", 17),
                 line=identify("order_items", 63), placement=packed, quantity=1)])

    def test_wrong_bin_hidden_by_correct_lot_and_store_totals(self):
        result = compare_snapshots(raw(example()), raw(delta_example(wrong_bin=True)))
        self.assertEqual(result["lots"]["unresolved_keys"], 0)
        self.assertEqual(result["placements"]["excess"], 1)
        self.assertEqual(result["placements"]["short"], 1)
        self.assertEqual(result["review"]["unexplained_placements"], 2)
        self.assertEqual(result["review"]["later_fenced_lines"], 1)

        identify = identity(example()["installation"])
        trace = result["movement_trace"]
        self.assertEqual(trace["lots"], [])
        rows = trace["placements"]
        a, b = (identify("inventory_locations", key) for key in (31, 32))
        self.assertEqual([r["source"] for r in rows], sorted((a, b)))
        by_key = {r["source"]: r for r in rows}
        lot = identify("inventory_items", 11)
        for key, location, start, packed, delta in ((a, 21, 2, 0, -1), (b, 22, 1, 1, 1)):
            row = by_key[key]
            self.assertEqual(row["before"], dict(lot=lot, location=identify("locations", location), quantity=start))
            self.assertEqual(row["after"], dict(row["before"], quantity=1))
            self.assertEqual((row["new_packed_units"], row["difference"], row["identity_review"]), (packed, delta, []))
        self.assertEqual(by_key[a]["allocations"], [])
        self.assertEqual(by_key[b]["allocations"], [dict(allocation=identify("order_item_allocations", 73),
                         order=identify("orders", 17), line=identify("order_items", 63), placement=b, quantity=1)])
        self.assertNotIn("A-01", encode(trace))
        self.assertEqual(trace, compare_snapshots(raw(example()), raw(delta_example(wrong_bin=True)))["movement_trace"])

    def test_changed_bin_identity_cannot_explain_a_deduction(self):
        first, second = example(), delta_example()
        second["sources"]["locations"]["rows"][1]["location_code"] = "RENAMED"
        report = compare_snapshots(raw(first), raw(updated(second, "locations")))
        self.assertEqual(report["review"]["rebound_locations"], 1)
        place, = report["movement_trace"]["placements"]
        self.assertEqual(place["identity_review"], ["location_changed"])
        self.assertEqual((place["difference"], place["allocations"]), (-1, []))
        self.assertNotIn("RENAMED", encode(report))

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
