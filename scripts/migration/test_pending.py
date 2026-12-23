"""Fictional pending-work projections and local receipt reconciliation."""

from copy import deepcopy
from json import dumps
from unittest import TestCase
from uuid import NAMESPACE_DNS, UUID, uuid5

from pending import DETAILS, EVENTS, FIELDS, JOBS, WORKBENCH, stage_pending


def identify(stream, key):
    return str(uuid5(NAMESPACE_DNS, f"{stream}/{key}"))


def projection(name, *values):
    return dict(zip(FIELDS[name], values, strict=True))


OP = str(UUID(int=1))
JOB = str(UUID(int=2))


def example():
    return {
        "inventory_items": [dict(inventory_id=7), dict(inventory_id=8)],
        WORKBENCH: [dict(operation_id=OP, status="completed", selection_count=2, processed=2,
                         succeeded=2, failed=0)],
        DETAILS: [projection(DETAILS, 1, OP, 7, True, True, True, False),
                  projection(DETAILS, 2, OP, 8, True, True, True, True)],
        JOBS: [projection(JOBS, JOB, "completed", "completed", 2, 2, 1, 0, 1, 1, True, True)],
        EVENTS: [projection(EVENTS, 1, "processed"), projection(EVENTS, 2, "ignored")],
    }


class PendingTests(TestCase):
    def stage(self, tables):
        original = deepcopy(tables)
        result = stage_pending(tables, identify)
        self.assertEqual(tables, original)
        expected = [identify(stream, item[fields[0]]) for stream, fields in FIELDS.items()
                    for item in tables.get(stream, [])]
        actual = [item["source"] for item in result["rows"]]
        self.assertCountEqual(expected, actual)
        self.assertEqual(len(actual), len(set(actual)))
        issues = [dict(source=r["source"], reason=r["reason"])
                  for r in result["rows"] if r["disposition"] == "fenced"]
        self.assertEqual(issues, result["exceptions"])
        self.assertEqual(result["controls"]["fenced"], len(issues))
        return result

    def test_local_history_and_counts_are_deterministic(self):
        tables = example()
        result = self.stage(tables)
        self.assertEqual(result["controls"], dict(total=5, historical=5, fenced=0, workbench_rows=2,
                         workbench_successes=2, repricing_jobs=1, repricing_processed=2, notifications=2))
        first, second = result["rows"][:2]
        self.assertEqual(first["operation"], identify(WORKBENCH, OP))
        self.assertEqual(first["target"], identify("inventory_items", 7))
        self.assertFalse(first["has_sync_result"])
        self.assertTrue(second["has_sync_result"])
        for stream in tables:
            tables[stream].reverse()
        self.assertEqual(result, self.stage(tables))
        self.assertNotIn(JOB, dumps(result))
        self.assertNotIn(OP, dumps(result))

    def test_all_observed_children_are_fenced_on_unsettled_or_mismatched_parent(self):
        for change in (dict(status="running"), dict(selection_count=3), dict(processed=1),
                       dict(succeeded=1, failed=1), dict(succeeded=1), None):
            tables = example()
            if change is None:
                tables[WORKBENCH].clear()
            else:
                tables[WORKBENCH][0].update(change)
            self.assertEqual(self.stage(tables)["controls"]["fenced"], 2)
        tables = example()
        tables[DETAILS].pop()
        self.assertEqual(self.stage(tables)["exceptions"][0]["reason"], "workbench_row_totals_disagree")
        tables[DETAILS].clear()
        self.assertEqual(self.stage(tables)["controls"]["workbench_rows"], 0)

    def test_failed_operation_keeps_counts_but_has_no_authorizing_result(self):
        tables = example()
        tables[DETAILS][0]["success"] = False
        tables[WORKBENCH][0].update(failed=1, succeeded=1)
        result = self.stage(tables)
        self.assertEqual(result["controls"]["workbench_successes"], 1)
        self.assertEqual([r["reason"] for r in result["exceptions"]], ["unsettled_workbench_parent"] * 2)

    def test_partial_evidence_unknown_and_duplicate_targets(self):
        for change in (dict(has_before_state=False), dict(has_after_state=False),
                       dict(inventory_id=None), dict(inventory_id=404)):
            tables = example()
            tables[DETAILS][0].update(change)
            issues = self.stage(tables)["exceptions"]
            self.assertEqual([e["source"] for e in issues], [identify(DETAILS, 1)])
        tables = example()
        tables[DETAILS][0]["inventory_id"] = 8
        self.assertEqual(self.stage(tables)["controls"]["fenced"], 2)

    def test_repricing_requires_complete_terminal_evidence_and_counts(self):
        cases = [dict(status=k) for k in ("queued", "running", "failed", "completed_with_errors", "cancelled")]
        cases += [dict(phase="applying"), dict(has_terminal_result=False), dict(has_completed_at=False),
                  dict(total_items=3), dict(processed_items=3), dict(succeeded_items=2), dict(skipped_items=0),
                  dict(failed_items=1, skipped_items=0), dict(attempt_count=0)]
        for change in cases:
            tables = example()
            tables[JOBS][0].update(change)
            issues = self.stage(tables)["exceptions"]
            self.assertEqual([e["source"] for e in issues], [identify(JOBS, JOB)])

    def test_pending_and_unrecognized_events_remain_fenced_and_sanitized(self):
        for status in ("received", "error", "private value"):
            tables = example()
            tables[EVENTS][0].update(processing_status=status)
            tables[JOBS][0].update(status="private value", phase="private value")
            result = self.stage(tables)
            self.assertEqual(result["controls"]["fenced"], 2)
            self.assertNotIn("private value", dumps(result))

    def test_invalid_raw_fields_and_identity_collisions_stop_the_projection(self):
        for name, change in ((JOBS, dict(terminal_result="sensitive")), (EVENTS, dict(auth_header="sensitive")),
                             (DETAILS, dict(success=1)), (DETAILS, dict(has_after_state=1)),
                             (DETAILS, dict(operation_id="invalid")), (DETAILS, dict(row_id=True)),
                             (JOBS, dict(job_id="invalid")), (JOBS, dict(skipped_items=-1)),
                             (JOBS, dict(total_items=False)), (JOBS, dict(has_completed_at=1))):
            tables = example()
            tables[name][0].update(change)
            with self.assertRaises(ValueError) as error:
                stage_pending(tables, identify)
            self.assertNotIn("sensitive", str(error.exception))
        for name in (*FIELDS, WORKBENCH):
            tables = example()
            tables[name].append(dict(tables[name][0]))
            with self.assertRaises(ValueError):
                stage_pending(tables, identify)
        with self.assertRaises(ValueError):
            stage_pending(example(), lambda *_: OP)
