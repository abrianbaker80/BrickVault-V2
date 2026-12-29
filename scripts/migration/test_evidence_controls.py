"""Inject deterministic mapper errors without changing source IDs or row counts."""

from unittest import TestCase
from unittest.mock import patch

from examples import example, history_and_pending, uid
from history import CACHE, CHANGES, RECOMMENDATIONS
from opening import opening_plan
from pending import DETAILS, EVENTS, JOBS, WORKBENCH
import snapshot

STEPS = "order_fulfillment_steps"


def sample():
    bundle = example()
    for name, rows in history_and_pending().items():
        bundle["sources"][name].update(rows=rows, count=len(rows), checksum=snapshot.digest(rows))
    return bundle


def operations(stream, *changes):
    bundle = example(interrupted=True)
    entry = bundle["sources"][stream]
    original, = entry["rows"]
    rows = [dict(original, **change) for change in changes]
    entry.update(rows=rows, count=len(rows), checksum=snapshot.digest(rows))
    return bundle


class EvidenceControlsTests(TestCase):
    def reject(self, module, name, corrupt, bundle=None):
        project = getattr(module, name)

        def altered(*args):
            result = project(*args)
            corrupt(result)
            return result

        with patch.object(module, name, altered), self.assertRaises(ValueError):
            snapshot.stage(sample() if bundle is None else bundle)

    def reject_effects(self, bundle, stream, mutate):
        # Give the corrupted mapper a matching exception list and balanced counts.
        def corrupt(result):
            mutate([r for r in result["rows"] if r["stream"] == stream])
            fenced = [r for r in result["rows"] if r["disposition"] == "fenced"]
            result["exceptions"] = [dict(source=r["source"], reason=r["reason"]) for r in fenced]
            result["counts"].update(fenced=len(fenced), historical=len(result["rows"]) - len(fenced))

        self.reject(snapshot.effects, "stage_effects", corrupt, bundle)

    def test_interrupted_tracking_cannot_be_rewritten_as_completed_shipping(self):
        bundle = example(interrupted=True)
        identify = snapshot.identity(bundle["installation"])
        result = snapshot.stage(bundle)["logical"]
        step, = (r for r in result["effects"]["rows"] if r["stream"] == STEPS)
        self.assertEqual(step, dict(stream=STEPS, source=identify(STEPS, 12), action="TRACKING",
                                    state="IN_PROGRESS", operation=identify("fulfillment_operation", uid(2)),
                                    target=identify("orders", 16), attempts=1, same_target_actions=1,
                                    has_remote_result=False, has_completion_time=False,
                                    disposition="fenced", reason="unresolved_dispatch"))
        self.assertIn(dict(source=step["source"], reason="unresolved_dispatch"), result["exceptions"])
        for change in (
            dict(action="SHIP_STATUS", state="COMPLETED", has_remote_result=True, has_completion_time=True,
                 disposition="historical", reason="legacy_completion_recorded"),
            dict(reason="incomplete_completion_evidence"), dict(state="FAILED"), dict(action="DRIVE_THRU"),
            dict(attempts=True), dict(same_target_actions=True), dict(has_remote_result=0), dict(has_completion_time=0),
            dict(operation=uid(404)), dict(extra=True),
        ):
            with self.subTest(change=change):
                self.reject_effects(bundle, STEPS, lambda rows: rows[0].update(change))

    def test_fulfillment_targets_and_operations_cannot_swap_between_sources(self):
        bundle = operations(STEPS, {}, dict(step_id=13, order_id=15, operation_id=uid(3)))
        snapshot.stage(bundle)
        for key in ("target", "operation"):
            with self.subTest(key=key):
                def swap(rows):
                    first, second = rows
                    first[key], second[key] = second[key], first[key]
                self.reject_effects(bundle, STEPS, swap)

    def test_fulfillment_repeat_and_conflict_evidence(self):
        complete = dict(state="COMPLETED", has_remote_result=True, has_completed_at=True)
        for change, reason in (
            ({}, "duplicate_fulfillment_action"),
            (dict(order_id=15), "inconsistent_fulfillment_order"),
            (dict(order_id=True, action="PACK_STATUS"), "inconsistent_fulfillment_order"),
            (dict(operation_id=uid(3)), "possible_repeat_dispatch"),
            (dict(action="SHIP_STATUS", **complete), "legacy_completion_recorded"),
            (dict(action="DRIVE_THRU", state="COMPLETED"), "incomplete_completion_evidence"),
            (dict(action="PACK_STATUS", state="PENDING", attempts=0), "pending_without_send_evidence"),
            (dict(action=None), "invalid_fulfillment_operation"),
            (dict(operation_id="invalid"), "invalid_fulfillment_operation"),
            (dict(action="private"), "invalid_dispatch_evidence"),
            (dict(attempts=True), "invalid_dispatch_evidence"),
        ):
            with self.subTest(change=change):
                bundle = operations(STEPS, complete, dict(step_id=13, **change))
                effects = snapshot.stage(bundle)["logical"]["effects"]
                first, second = (r for r in effects["rows"] if r["stream"] == STEPS)
                self.assertEqual(second["reason"], reason)
                self.assertNotIn("private", snapshot.encode(second))
                if reason in ("duplicate_fulfillment_action", "inconsistent_fulfillment_order"):
                    self.assertEqual(first["reason"], reason)
                self.reject_effects(bundle, STEPS, lambda rows: rows[1].update(reason="unresolved_dispatch"))

    def test_workbench_parent_facts_are_checked_even_without_child_rows(self):
        bundle = example(interrupted=True)
        for change in (
            dict(processed=22), dict(processed=True), dict(selection_count=True), dict(succeeded=True),
            dict(failed=False), dict(state="running"), dict(target=uid(10)),
            dict(disposition="fenced", reason="unresolved_workbench_operation"),
        ):
            with self.subTest(change=change):
                self.reject_effects(bundle, WORKBENCH, lambda rows: rows[0].update(change))
        for change, reason in (
            (dict(status="private"), "unresolved_workbench_operation"),
            (dict(status="running", processed=0), "unresolved_workbench_operation"),
            (dict(status="failed", failed=-1), "invalid_workbench_totals"),
            (dict(processed=True), "invalid_workbench_totals"),
            (dict(processed=22), "invalid_workbench_totals"),
            (dict(selection_count=0, processed=0, succeeded=0), "invalid_workbench_totals"),
        ):
            with self.subTest(change=change):
                bundle = operations(WORKBENCH, change)
                effects = snapshot.stage(bundle)["logical"]["effects"]
                row, = (r for r in effects["rows"] if r["stream"] == WORKBENCH)
                self.assertEqual(row["reason"], reason)
                self.assertNotIn("private", snapshot.encode(row))
                self.reject_effects(bundle, WORKBENCH, lambda rows: rows[0].update(
                    state="completed", selection_count=1, processed=1, succeeded=1, failed=0,
                    disposition="historical", reason="workbench_completion_recorded"))

    def test_equal_totals_cannot_hide_an_incorrect_bin_or_claim(self):
        identify = snapshot.identity(sample()["installation"])
        other_bin = identify("inventory_locations", 32)
        for group, change in (
            ("build_holds", dict(placement=other_bin)),
            ("build_holds", dict(project=identify("build_projects", 52))),
            ("build_holds", dict(lot=identify("inventory_items", 12))),
            ("placements", dict(location=identify("locations", 22))),
            ("placements", dict(lot=identify("inventory_items", 13))),
            ("locations", dict(code="A-03")),
            ("lots", dict(primary_location=identify("locations", 22))),
            ("allocations", dict(placement=other_bin)),
            ("allocations", dict(line=identify("order_items", 62))),
            ("allocations", dict(substitution=True)),
            ("lines", dict(order=identify("orders", 18))),
            ("lines", dict(lot=identify("inventory_items", 12))),
        ):
            with self.subTest(group=group, change=change):
                def corrupt(result):
                    result[group][0].update(change)
                if group in ("allocations", "lines"):
                    self.reject(snapshot.orders, "stage_orders", corrupt)
                else:
                    self.reject(snapshot.stock, "stage_stock", corrupt)

        def swap_build_counts(result):
            first, second = result["placements"][:2]
            first["active_build_units"], second["active_build_units"] = 0, 1

        self.reject(snapshot.stock, "stage_stock", swap_build_counts)

    def test_fenced_queue_facts_survive_into_the_opening_plan(self):
        bundle = example()
        entry = bundle["sources"]["sync_queue"]
        update = entry["rows"][0]
        # A second CREATE sent as an UPDATE belongs with other updates.
        converted = dict(update, operation="CREATE")
        missing = dict(update, queue_id=11, inventory_id=82, retry_count=0, has_dispatch_attempt=False,
                       attempt_operation=None, attempt_inventory_id=None, has_remote_result=False,
                       has_processed_at=False)
        invalid = dict(update, queue_id=12, operation="DELETE", retry_count=2, attempt_inventory_id=777)
        orphan = dict(missing, queue_id=13, inventory_id=None)
        malformed = dict(update, queue_id=14, retry_count=True, attempt_operation="private value")
        repeated = dict(missing, queue_id=15, inventory_id=11, status="PENDING")
        rows = [converted, missing, invalid, orphan, malformed, repeated]
        entry.update(rows=rows, count=len(rows), checksum=snapshot.digest(rows))
        plan = opening_plan(snapshot.encode(bundle).encode())
        facts = {r["original_key"]: r["fact"] for r in plan["sources"] if r["stream"] == "sync_queue"}
        identify = snapshot.identity(bundle["installation"])
        self.assertEqual(facts["10"]["disposition"], "historical")
        self.assertEqual(facts["10"]["queued_action"], "CREATE")
        self.assertEqual(facts["11"]["target"], identify("inventory_items", 82))
        self.assertEqual(facts["11"]["same_target_actions"], 1)
        self.assertEqual(facts["11"]["attempts"], 0)
        self.assertEqual(facts["12"]["attempt_remote_lot"], "777")
        self.assertEqual(facts["12"]["attempts"], 2)
        self.assertEqual(facts["13"]["attempts"], 0)
        self.assertNotIn("target", facts["13"])
        self.assertNotIn("same_target_actions", facts["13"])
        self.assertNotIn("attempts", facts["14"])
        self.assertNotIn("private value", snapshot.encode(facts))
        for key in ("10", "12", "15"):
            self.assertEqual(facts[key]["same_target_actions"], 3)
        header, = plan["runs"]
        self.assertFalse(header["publish_allowed"])
        for key, reasons in (("11", {"missing_wire_intent", "missing_effect_target"}),
                             ("12", {"invalid_wire_intent", "verify_historical_binding"}),
                             ("13", {"missing_wire_intent"}), ("14", {"invalid_wire_intent"}),
                             ("15", {"possible_repeat_dispatch"})):
            self.assertEqual(facts[key]["disposition"], "fenced")
            self.assertEqual({r["reason"] for r in header["exceptions"] if r["source"] == facts[key]["source"]},
                             reasons)

    def test_queue_facts_are_independent_of_the_mapper_and_totals(self):
        for change in (
            dict(action="DELETE", queued_action="DELETE"), dict(queued_action="CREATE"),
            dict(attempts=123), dict(attempts=True), dict(same_target_actions=2),
            dict(has_remote_result=False), dict(has_dispatch_attempt=1), dict(has_completion_time=False),
            dict(state="FAILED"), dict(target=uid(500)), dict(attempt_remote_lot="1000"),
            dict(attempt_remote_lot=999), dict(extra=True),
        ):
            with self.subTest(change=change):
                def corrupt(result):
                    next(r for r in result["rows"] if r["stream"] == "sync_queue").update(change)
                self.reject(snapshot.effects, "stage_effects", corrupt)

    def test_acknowledgements_preserve_independent_snapshot_flags(self):
        name = "inventory_sync_acknowledgements"
        for local, remote in ((True, True), (True, False), (False, True), (False, False)):
            bundle = example(interrupted=True)
            entry = bundle["sources"][name]
            entry["rows"][0].update(has_local_snapshot=local, has_remote_snapshot=remote)
            entry["checksum"] = snapshot.digest(entry["rows"])
            plan = opening_plan(snapshot.encode(bundle).encode())
            fact = next(r["fact"] for r in plan["sources"] if r["stream"] == name)
            self.assertIs(fact["has_local_snapshot"], local)
            self.assertIs(fact["has_remote_snapshot"], remote)
            self.assertEqual(fact["disposition"], "historical" if local and remote else "fenced")
            project = snapshot.effects.stage_effects

            def corrupt(tables, identify):
                result = project(tables, identify)
                row = next(r for r in result["rows"] if r["stream"] == name)
                row["has_remote_snapshot"] = int(remote)
                return result

            with patch.object(snapshot.effects, "stage_effects", corrupt), self.assertRaises(ValueError):
                snapshot.stage(bundle)

    def test_balanced_counts_cannot_clear_a_queue_fence(self):
        bundle = example()
        entry = bundle["sources"]["sync_queue"]
        entry["rows"][0].update(status="REVIEW_REQUIRED")
        entry["checksum"] = snapshot.digest(entry["rows"])
        project = snapshot.effects.stage_effects

        def settle(tables, identify):
            result = project(tables, identify)
            row = next(r for r in result["rows"] if r["stream"] == "sync_queue")
            row.update(disposition="historical", reason="legacy_completion_recorded")
            result["exceptions"].clear()
            result["counts"].update(fenced=0, historical=len(result["rows"]))
            return result

        with patch.object(snapshot.effects, "stage_effects", settle), self.assertRaises(ValueError):
            snapshot.stage(bundle)

    def test_values_and_bindings_by_source(self):
        snapshot.stage(sample())
        for stream, changes in (
            (CHANGES, dict(new_price="9.9999")), (CHANGES, dict(lot=uid(104))),
            (RECOMMENDATIONS, dict(review_status="approved")), (RECOMMENDATIONS, dict(matching_lots=True)),
            (CACHE, dict(recorded_quantity=2)), (CACHE, dict(quantity=3)),
            (DETAILS, dict(success=1)), (DETAILS, dict(target=uid(102))),
            (JOBS, dict(processed_items=2)), (JOBS, dict(phase="queued")),
            (EVENTS, dict(processing_status="processed")),
        ):
            with self.subTest(stream=stream, changes=changes):
                def corrupt(result):
                    next(row for row in result["rows"] if row["stream"] == stream).update(changes)
                if stream in (DETAILS, JOBS, EVENTS):
                    self.reject(snapshot.pending, "stage_pending", corrupt)
                else:
                    self.reject(snapshot.price_history, "stage_history", corrupt)

    def test_same_totals_do_not_cover_swapped_events_or_missing_exceptions(self):
        def swap(result):
            first, second = result["rows"][-2:]
            first["source"], second["source"] = second["source"], first["source"]
            result["exceptions"][0]["source"] = second["source"]

        self.reject(snapshot.pending, "stage_pending", swap)
        self.reject(snapshot.pending, "stage_pending", lambda r: r["controls"].update(fenced=0))
        self.reject(snapshot.price_history, "stage_history", lambda r: r["controls"].update(fenced_rows=1))
        self.reject(snapshot.price_history, "stage_history", lambda r: r["exceptions"].clear())

    def test_reclassifying_an_unresolved_event_cannot_remove_its_fence(self):
        def settle(result):
            result["rows"][-2].update(disposition="historical", reason="notification_disposition_recorded")
            result["controls"].update(fenced=0, historical=4)
            result["exceptions"].clear()

        self.reject(snapshot.pending, "stage_pending", settle)

    def test_source_is_checked_again_after_mapping(self):
        project = snapshot.price_history.stage_history

        def change_input(tables, identify):
            tables[CHANGES][0]["new_price"] = "9.9999"
            return project(tables, identify)

        with patch.object(snapshot.price_history, "stage_history", change_input), self.assertRaises(ValueError):
            snapshot.stage(sample())

    def test_unknown_states_remain_private_and_incomplete_targets_stay_fenced(self):
        for name, change in ((EVENTS, dict(processing_status="sensitive")),
                             (JOBS, dict(status="sensitive", phase="sensitive")),
                             (DETAILS, dict(inventory_id=None)), (DETAILS, dict(operation_id=uid(77))),
                             (CHANGES, dict(inventory_id=77)), (RECOMMENDATIONS, dict(review_status="approved"))):
            bundle = sample()
            entry = bundle["sources"][name]
            entry["rows"][0].update(change)
            entry["checksum"] = snapshot.digest(entry["rows"])
            result = snapshot.stage(bundle)["logical"]
            row = next(r for group in ("pricing", "prior_work") for r in result[group]["rows"] if r["stream"] == name)
            self.assertEqual(row["disposition"], "fenced")
            self.assertNotIn("sensitive", snapshot.encode(result))
