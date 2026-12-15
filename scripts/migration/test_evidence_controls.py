"""Inject deterministic mapper errors without changing source IDs or row counts."""

from unittest import TestCase
from unittest.mock import patch

from examples import example, history_and_pending, uid
from history import CACHE, CHANGES, RECOMMENDATIONS
from pending import DETAILS, EVENTS, JOBS
import snapshot


def sample():
    bundle = example()
    for name, rows in history_and_pending().items():
        bundle["sources"][name].update(rows=rows, count=len(rows), checksum=snapshot.digest(rows))
    return bundle


class EvidenceControlsTests(TestCase):
    def reject(self, module, name, corrupt):
        project = getattr(module, name)

        def altered(*args):
            result = project(*args)
            corrupt(result)
            return result

        with patch.object(module, name, altered), self.assertRaises(ValueError):
            snapshot.stage(sample())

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
