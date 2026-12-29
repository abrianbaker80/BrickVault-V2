"""Fictional projections for the offline V1 operation reader."""

import json
import unittest
from copy import deepcopy
from uuid import NAMESPACE_URL, UUID, uuid5

from effects import FIELDS, KEYS, stage_effects


def identify(name, *keys):
    return str(uuid5(NAMESPACE_URL, json.dumps([name, *keys])))


def projection(name, *values):
    return dict(zip(FIELDS[name], values, strict=True))


def uid(number):
    return str(UUID(int=number))


QUEUE = projection("sync_queue", 1, 12, "UPDATE", "COMPLETED", 1, True, "UPDATE", 987, True, True)
ACK = projection("inventory_sync_acknowledgements", uid(1), 1, 12, "reconciliation", True, True)
STEP = projection("order_fulfillment_steps", 2, uid(2), 16, "TRACKING", "COMPLETED", 1, True, True)
RECEIPT = projection("inventory_mutation_requests", uid(3), True, True)
WORKBENCH = projection("inventory_workbench_operations", uid(4), "completed", 3, 3, 3, 0)
INVENTORY_SLOT = projection("client_inventory", uid(5), uid(3), 1)
WORKBENCH_SLOT = projection("client_workbench", uid(5), uid(4))


class EffectTests(unittest.TestCase):
    def stage(self, **tables):
        before = deepcopy(tables)
        result = stage_effects(tables, identify)
        self.assertEqual(tables, before)
        self.assertEqual(result, json.loads(json.dumps(result)))
        expected = [
            identify(name, *(row[field] for field in KEYS[name]))
            for name, items in tables.items() for row in items
        ]
        rows = result["rows"]
        self.assertCountEqual([row["source"] for row in rows], expected)
        self.assertEqual(len(expected), len(set(expected)))
        fenced = [row for row in rows if row["disposition"] == "fenced"]
        self.assertEqual(
            result["exceptions"], [{"source": row["source"], "reason": row["reason"]} for row in fenced],
        )
        self.assertEqual(result["counts"], {
            "total": len(rows), "fenced": len(fenced), "historical": len(rows) - len(fenced),
        })
        return rows

    def test_only_local_history_and_pending_clients_even_with_matching_ids(self):
        rows = self.stage(
            sync_queue=[QUEUE], inventory_sync_acknowledgements=[ACK],
            order_fulfillment_steps=[STEP], inventory_mutation_requests=[RECEIPT],
            inventory_workbench_operations=[WORKBENCH],
            client_inventory=[INVENTORY_SLOT], client_workbench=[WORKBENCH_SLOT],
        )
        self.assertEqual(len(rows), 7)
        indexed = {row["stream"]: row for row in rows}
        for name, row in indexed.items():
            if name.startswith("client_"):
                self.assertEqual(row["disposition"], "fenced")
                self.assertEqual(row["reason"], "pending_client_request")
            else:
                self.assertEqual(row["disposition"], "historical")
        self.assertEqual(
            indexed["client_workbench"]["candidate_receipt"],
            indexed["inventory_workbench_operations"]["source"],
        )
        self.assertEqual(
            indexed["client_inventory"]["candidate_receipt"],
            indexed["inventory_mutation_requests"]["source"],
        )
        self.assertEqual(indexed["sync_queue"]["target"], identify("inventory_items", 12))
        self.assertEqual(indexed["order_fulfillment_steps"]["target"], identify("orders", 16))
        self.assertNotIn(uid(3), json.dumps(rows))

    def test_dispatch_with_result_still_fenced_beside_acknowledgement(self):
        queue = dict(QUEUE, status="REVIEW_REQUIRED", has_processed_at=False)
        for origin in ("dispatch", "reconciliation"):
            pending, observation = self.stage(
                sync_queue=[queue], inventory_sync_acknowledgements=[dict(ACK, source=origin)],
            )
            self.assertEqual(pending["reason"], "unresolved_dispatch")
            self.assertEqual(pending["disposition"], "fenced")
            self.assertTrue(pending["has_remote_result"])
            self.assertEqual(observation["reason"], "revision_observation_only")
            self.assertEqual(observation["queue"], pending["source"])
        for diff in ({"inventory_id": 99}, {"queue_id": 8}, {"has_local_snapshot": False},
                     {"has_remote_snapshot": False}, {"source": "other"}):
            _, observation = self.stage(
                sync_queue=[QUEUE], inventory_sync_acknowledgements=[dict(ACK, **diff)],
            )
            self.assertEqual(observation["disposition"], "fenced")

    def test_attempts_absent_evidence_and_unknown_states_never_authorize_a_send(self):
        pending = dict(QUEUE, status="PENDING", retry_count=0, has_dispatch_attempt=False,
                       attempt_operation=None, attempt_inventory_id=None,
                       has_processed_at=False, has_remote_result=False)
        unclaimed, = self.stage(sync_queue=[pending])
        self.assertEqual(unclaimed["reason"], "pending_without_send_evidence")
        self.assertEqual(unclaimed["disposition"], "fenced")
        for change in ({"retry_count": 1}, {"has_remote_result": True}, {"has_dispatch_attempt": True, "attempt_operation": "UPDATE", "attempt_inventory_id": 987},
                       {"status": "IN_PROGRESS"}, {"status": "FAILED"}, {"status": "REVIEW_REQUIRED"}):
            row, = self.stage(sync_queue=[dict(pending, **change)])
            self.assertEqual(row["disposition"], "fenced")
            self.assertEqual(row["reason"], "unresolved_dispatch")
        for change in ({"has_processed_at": False}, {"has_remote_result": False}, {"retry_count": 0},
                       {"inventory_id": None}, {"operation": "other"}, {"retry_count": True}):
            row, = self.stage(sync_queue=[dict(QUEUE, **change)])
            self.assertEqual(row["disposition"], "fenced")
        for change in ({"state": "IN_PROGRESS"}, {"state": "PENDING"}, {"state": "REVIEW_REQUIRED"},
                       {"has_completed_at": False}, {"has_remote_result": False}, {"attempts": -1}):
            row, = self.stage(order_fulfillment_steps=[dict(STEP, **change)])
            self.assertEqual(row["disposition"], "fenced")

    def test_distinguish_followup_step_from_repeated_action_and_sort_deterministically(self):
        steps = [STEP, dict(STEP, step_id=3, action="SHIP_STATUS"), dict(STEP, step_id=4)]
        rows = self.stage(order_fulfillment_steps=steps)
        self.assertEqual(rows, self.stage(order_fulfillment_steps=steps[::-1]))
        self.assertEqual([row["disposition"] for row in rows], ["fenced", "historical", "fenced"])
        self.assertEqual(rows[0]["reason"], "duplicate_fulfillment_action")
        self.assertEqual({row["operation"] for row in rows}, {identify("fulfillment_operation", uid(2))})
        inconsistent = self.stage(order_fulfillment_steps=[STEP, dict(steps[1], order_id=17)])
        self.assertTrue(all(row["reason"] == "inconsistent_fulfillment_order" for row in inconsistent))

    def test_possible_repeat_of_a_completed_lot_update_does_not_inherit_its_result(self):
        pending = dict(QUEUE, queue_id=2, status="PENDING", retry_count=0, has_dispatch_attempt=False,
                       attempt_operation=None, attempt_inventory_id=None,
                       has_processed_at=False, has_remote_result=False)
        first, second = self.stage(sync_queue=[pending, QUEUE])
        self.assertEqual(first["disposition"], "historical")
        self.assertEqual(second["disposition"], "fenced")
        self.assertEqual(second["reason"], "possible_repeat_dispatch")
        self.assertEqual(second["same_target_actions"], 2)
        self.assertFalse(second["has_remote_result"])
        self.assertEqual(second["target"], first["target"])
        self.assertNotEqual(second["source"], first["source"])

    def test_wire_intent_preserves_converted_create_and_flags_update_retry(self):
        converted = dict(QUEUE, operation="CREATE")
        retry = dict(QUEUE, queue_id=2, status="IN_PROGRESS", has_processed_at=False, has_remote_result=False)
        first, second = self.stage(sync_queue=[converted, retry])
        self.assertEqual(first["queued_action"], "CREATE")
        self.assertEqual(first["action"], "UPDATE")
        self.assertEqual(first["attempt_remote_lot"], "987")
        self.assertEqual(second["reason"], "possible_repeat_dispatch")
        for change in (dict(attempt_operation=None), dict(attempt_operation="DELETE"),
                       dict(attempt_inventory_id=None), dict(attempt_inventory_id=True),
                       dict(has_dispatch_attempt=False, attempt_operation=None, attempt_inventory_id=None)):
            row, = self.stage(sync_queue=[dict(converted, **change)])
            self.assertEqual(row["disposition"], "fenced")

    def test_conflicting_or_partial_receipts(self):
        for diff in ({"status": "queued"}, {"status": "running"}, {"status": "failed", "failed": 1},
                     {"succeeded": 2}, {"failed": 1}, {"processed": 2}, {"selection_count": True}):
            row, = self.stage(inventory_workbench_operations=[dict(WORKBENCH, **diff)])
            self.assertEqual(row["disposition"], "fenced")
        for field in ("has_request_payload", "has_response_payload"):
            row, = self.stage(inventory_mutation_requests=[dict(RECEIPT, **{field: False})])
            self.assertEqual(row["disposition"], "fenced")

    def test_client_slot_retained_without_request_or_protocol_and_with_apparent_duplicates(self):
        for value in (None, 0, 2, True):
            row, = self.stage(client_inventory=[dict(INVENTORY_SLOT, receipt_protocol_version=value)])
            self.assertEqual(row["reason"], "unverified_receipt_protocol")
            self.assertEqual(row["disposition"], "fenced")
        rows = self.stage(client_workbench=[
            WORKBENCH_SLOT, dict(WORKBENCH_SLOT, journal_id=uid(6)),
            dict(WORKBENCH_SLOT, journal_id=uid(7), request_id=None),
        ])
        self.assertEqual([row["reason"] for row in rows], [
            "duplicate_client_request", "duplicate_client_request", "unidentified_client_request",
        ])
        self.assertEqual(rows[0]["request"], rows[1]["request"])
        self.assertNotEqual(rows[0]["source"], rows[1]["source"])
        self.assertTrue(all(row["disposition"] == "fenced" for row in rows))
        cross_stream = self.stage(
            client_workbench=[dict(WORKBENCH_SLOT, request_id=uid(3))], client_inventory=[INVENTORY_SLOT],
        )
        self.assertTrue(all(row["reason"] == "duplicate_client_request" for row in cross_stream))

    def test_no_untrusted_values_echoed_and_ambiguous_identity_rejected(self):
        sentinel = "fixture-secret-user-value"
        rows = self.stage(
            sync_queue=[dict(QUEUE, status=sentinel, operation=sentinel)],
            client_inventory=[dict(INVENTORY_SLOT, request_id=sentinel)],
            order_fulfillment_steps=[dict(STEP, action=sentinel)],
            inventory_workbench_operations=[dict(WORKBENCH, status=sentinel)],
        )
        self.assertNotIn(sentinel, json.dumps(rows))
        self.assertTrue(all(row["disposition"] == "fenced" for row in rows))
        for items in ([QUEUE, QUEUE], [dict(QUEUE, queue_id=True)], [dict(QUEUE, has_remote_result=1)],
                      [dict(QUEUE, payload=sentinel)]):
            with self.assertRaises(ValueError) as caught:
                stage_effects({"sync_queue": items}, identify)
            self.assertNotIn(sentinel, str(caught.exception))
        with self.assertRaises(ValueError):
            stage_effects({"sync_queue": [QUEUE], "order_fulfillment_steps": [STEP]}, lambda *_: uid(1))
        with self.assertRaises(ValueError):
            stage_effects({"sync_queue": iter([QUEUE])}, identify)
