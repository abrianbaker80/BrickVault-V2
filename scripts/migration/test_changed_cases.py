"""Ensure every changed observation remains individually reviewable in the offline register."""

from unittest import TestCase

from examples import delta_example, example, uid
from history import CACHE
from review_register import review_register
from review_sheet import review_sheet
from snapshot import decode, digest, encode, identity
from test_delta import updated
from test_review_register import inputs, saved


class ChangedEvidenceTests(TestCase):
    def compare(self, first, second):
        pair, options = inputs(first, second)
        comparison = decode(options["comparison"])
        register = review_register(*pair, **options)
        self.assertEqual(register, review_register(*pair, **options))
        page = review_sheet(*pair, **options).decode()
        self.assertEqual(register["outcome"], "hold")
        for action in ("opening", "posting", "promotion", "publish", "replay"):
            self.assertIs(register[action + "_allowed"], False)
        cases = register["cases"]
        self.assertEqual(len(cases), len({r["case_id"] for r in cases}))
        self.assertEqual(page.count("<article>"), len(cases))
        self.assertIn("Cutover on hold", page)
        for row in cases:
            self.assertEqual(page.count(row["case_id"]), 1)
            self.assertEqual(row["status"], "pending")
            self.assertIsNone(row["owner"])
            self.assertIsNone(row["reviewer"])
        for kind, key, source in (("operation", "operation_evidence_changes", "source"),
                                  ("lot_evidence", "lot_evidence_changes", "lot"),
                                  ("binding", "listing_binding_changes", "listing")):
            found = [r for r in cases if r["kind"] == kind]
            self.assertEqual(register["counts"][kind], len(comparison[key]))
            self.assertEqual([r["index"] for r in found], list(range(len(comparison[key]))))
            for row, observation in zip(found, comparison[key], strict=True):
                self.assertEqual((row["side"], row["source"]), ("pair", observation[source]))
                for field in ("before", "after", "changed_fields", "stream", "identity_changed"):
                    if field in observation:
                        self.assertEqual(row[field], observation[field])
        for private in ("Fiction-1", "original_key", uid(100), uid(9)):
            self.assertNotIn(private, page)
            self.assertNotIn(private, encode(register))
        return cases, page

    def test_completed_update_replaced_by_deletion_has_its_own_case(self):
        later = delta_example()
        later["sources"]["sync_queue"]["rows"][0].update(operation="DELETE", attempt_operation="DELETE")
        pair = example(), updated(later, "sync_queue")
        cases, page = self.compare(*pair)
        change, = cases
        self.assertEqual((change["kind"], change["stream"]), ("operation", "sync_queue"))
        self.assertEqual(change["changed_fields"], ["queued_action", "action"])
        self.assertEqual(change["before"]["attempt_remote_lot"], identity(pair[0]["installation"])(CACHE, 999))
        for term in ("1 pending case", "Operation changes", "UPDATE", "DELETE", "Action shows the recorded attempt"):
            self.assertIn(term, page)
        captures, options = inputs(*pair)
        for name in ("report", "comparison"):
            supplied = decode(options[name])
            if name == "comparison":
                supplied["operation_evidence_changes"][0]["after"]["action"] = "UPDATE"
            else:
                supplied["changes"]["operation_evidence_changes"] = 0
            with self.assertRaises(ValueError):
                review_sheet(*captures, **(options | {name: saved(supplied)}))

    def test_target_move_and_lost_result_do_not_authorize_a_retry(self):
        later = delta_example()
        later["sources"]["sync_queue"]["rows"][0].update(
            inventory_id=12, attempt_inventory_id=1012, status="PENDING", retry_count=0,
            has_remote_result=False, has_processed_at=False)
        cases, page = self.compare(example(), updated(later, "sync_queue"))
        change, = [r for r in cases if r["kind"] == "operation"]
        self.assertNotEqual(change["before"]["target"], change["after"]["target"])
        self.assertIs(change["after"]["has_remote_result"], False)
        self.assertEqual(change["after"]["attempts"], 0)
        self.assertIn("Recorded retry count (changed)", page)
        self.assertIn("The retry count cannot establish", page)
        self.assertNotIn(">Attempts (changed)<", page)
        self.assertIn("COMPLETED", page)
        self.assertIn("PENDING", page)

    def test_step_and_acknowledgement_keep_distinct_changes(self):
        earlier, later = example(interrupted=True), example(interrupted=True)
        later.update(snapshot=uid(104), captured_at="2026-01-04T10:00:00Z", database_sha256=digest("later"))
        steps, acks = "order_fulfillment_steps", "inventory_sync_acknowledgements"
        later["sources"][steps]["rows"][0].update(operation_id=uid(9), action="SHIP_STATUS")
        later["sources"][acks]["rows"][0].update(source="reconciliation", has_remote_snapshot=False)
        cases, page = self.compare(earlier, updated(later, steps, acks))
        step, acknowledgement = [r for r in cases if r["kind"] == "operation"]
        self.assertEqual([step["stream"], acknowledgement["stream"]], [steps, acks])
        self.assertEqual(acknowledgement["changed_fields"], ["origin", "has_remote_snapshot"])
        self.assertIn("SHIP_STATUS", page)
        self.assertIn(">Attempts<", page)
        self.assertNotIn("Recorded retry count", page)

    def test_sibling_change_does_not_invent_a_dispatch(self):
        later = delta_example()
        rows = later["sources"]["sync_queue"]["rows"]
        rows.append(dict(rows[0], queue_id=12))
        cases, _ = self.compare(example(), updated(later, "sync_queue"))
        self.assertFalse(any(row["kind"] == "operation" for row in cases))

    def test_new_and_missing_keys_keep_separate_links_and_costs(self):
        later = delta_example()
        rows = later["sources"]["inventory_items"]["rows"]
        rows[1].update(inventory_id=14, bl_inventory_id=5678, cost_per_unit="0.0000", price_paid=None)
        later["sources"]["inventory_locations"]["rows"][2]["inventory_id"] = 14
        cases, page = self.compare(example(), updated(later, "inventory_items", "inventory_locations"))
        found = [r for r in cases if r["kind"] == "presence"]
        self.assertEqual(len(found), 4)
        self.assertEqual({(r["side"], r["stream"]) for r in found},
                         {(side, stream) for side in ("earlier", "later")
                          for stream in ("inventory_items", "listing_bindings")})
        section = page.split('<section id="presence">')[1].split("</section>")[0]
        for row in found:
            article, = [part.split("</article>")[0] for part in section.split("<article>") if row["case_id"] in part]
            self.assertIn(row["source"], article)
            self.assertIn("Earlier only" if row["side"] == "earlier" else "Later only", article)
            if row["side"] == "later":
                self.assertIn("0.0000", article)
                self.assertIn("Unknown", article)
            if row["stream"] == "listing_bindings":
                for lot in row["before"] or row["after"]:
                    self.assertIn(lot["lot"], article)
            else:
                self.assertIn("Absent", article)

    def test_swapped_listings_preserve_both_lots_and_unknown_cost(self):
        first = example()
        rows = first["sources"]["inventory_items"]["rows"]
        rows[0].update(bl_inventory_id=1012, cost_per_unit=None)
        rows[1].update(bl_inventory_id=999, cost_per_unit="0.0010")
        cases, page = self.compare(updated(first, "inventory_items"), delta_example())
        lots = [r for r in cases if r["kind"] == "lot_evidence"]
        bindings = [r for r in cases if r["kind"] == "binding"]
        self.assertEqual((len(lots), len(bindings)), (2, 2))
        self.assertTrue(all(r["identity_changed"] for r in lots))
        self.assertCountEqual([r["before"]["cost_per_unit"] for r in lots], [None, "0.0010"])
        self.assertIn("0.0010", page)
        self.assertIn("Lot evidence changes", page)
        self.assertIn("Listing binding changes", page)

    def test_shared_listing_keeps_every_owner_in_one_case(self):
        second = delta_example()
        second["sources"]["inventory_items"]["rows"][1]["bl_inventory_id"] = 999
        cases, page = self.compare(example(), updated(second, "inventory_items"))
        row, = [r for r in cases if r["kind"] == "binding"]
        self.assertEqual((len(row["before"]), len(row["after"])), (1, 2))
        for owner in row["after"]:
            self.assertIn(owner["lot"], page)

    def test_unknown_cost_and_zero_amount_are_separate_from_bin_counts(self):
        later = delta_example()
        later["sources"]["inventory_items"]["rows"][0].update(cost_per_unit=None, price_paid="0.00")
        cases, page = self.compare(example(), updated(later, "inventory_items"))
        row, = cases
        self.assertEqual(row["kind"], "lot_evidence")
        self.assertFalse(row["identity_changed"])
        self.assertCountEqual(row["changed_fields"], ["price_paid", "cost_per_unit"])
        self.assertIsNone(row["after"]["cost_per_unit"])
        self.assertEqual(row["after"]["price_paid"], "0.00")
        self.assertIn("0.00", page)
        self.assertIn("Unknown", page)
        self.assertIn("Cost per unit (changed)", page)
        self.assertIn("Price paid (changed)", page)
