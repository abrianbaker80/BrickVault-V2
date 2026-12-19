"""Fictional pending unit comparisons. No linked receipt proves physical custody."""

from copy import deepcopy
from unittest import TestCase

from delta import compare_snapshots
from effects import RECEIPTS
from examples import example, uid
from figure_custody import FIGURES
from opening import opening_plan
from reconciliation import reconciliation_report
from snapshot import encode, identity
from test_delta import raw, updated
from test_snapshot import rows


def held():
    bundle = example()
    rows(bundle, "inventory_items")[-1].update(item_type="MINIFIG", item_no="Figure-3", set_subcondition=None)
    rows(bundle, FIGURES).append(dict(
        pending_id=uid(50), intake_request_id=uid(1), unit_index=1, minifig_no="Figure-3", condition="U",
        status="awaiting_parts", completion_request_id=None, inventory_id=None, original_inventory_id=None,
        completed_at=None))
    return bundle


def complete(bundle, when="2026-01-02T09:00:00Z"):
    rows(bundle, RECEIPTS).append(dict(request_id=uid(80), has_request_payload=True, has_response_payload=True))
    rows(bundle, FIGURES)[0].update(status="completed", completion_request_id=uid(80), inventory_id=13,
                                   original_inventory_id=13, completed_at=when)
    return bundle


def captures(first, second=None):
    def snapshot(bundle):
        return raw(updated(bundle, FIGURES, RECEIPTS, "minifigs", "inventory_items", "inventory_locations"))

    return snapshot(first), snapshot(dict(second or first, snapshot=uid(105), captured_at="2026-01-04T10:00:00Z"))


def comparison(first, second=None):
    return compare_snapshots(*captures(first, second))["figure_custody"]


class FigureCustodyTests(TestCase):
    def test_separate_units_equal_hold_counts_and_nonposting_controls(self):
        first = held()
        figures = rows(first, FIGURES)
        figures.append(dict(figures[0], pending_id=uid(51), unit_index=2))
        second = complete(deepcopy(first), "2026-01-03T09:15:00Z")
        rows(second, FIGURES).append(dict(figures[1], pending_id=uid(52), unit_index=3))
        earlier, later = captures(first, second)
        plan = opening_plan(later)
        result = compare_snapshots(earlier, later)
        self.assertEqual(result, compare_snapshots(earlier, later))
        self.assertEqual(plan, opening_plan(later))
        self.assertEqual(result["lots"], result["placements"])
        self.assertEqual(result["lots"], dict(before=5, after=5, new_packed_units=0, excess=0, short=0,
                                             unresolved_keys=0))
        self.assertFalse(result["publish_allowed"] or result["promotion_allowed"])
        proof = result["figure_custody"]
        self.assertFalse(proof["posting_allowed"] or proof["replay_allowed"] or proof["custody_verified"])
        controls = proof["controls"]
        self.assertEqual(controls["transitions"], dict(held_to_completed=1, unchanged_hold=1, added=1))
        self.assertEqual(controls["review_figures"], result["review"]["figure_custody"])
        self.assertEqual(result["review"]["figure_custody"], 3)
        for side, count in (("earlier", 2), ("later", 3)):
            self.assertEqual(controls[side], dict(figures=count, awaiting_parts=2, completed=count - 2,
                                                  with_inventory_candidates=count,
                                                  reason_counts={"verify_awaiting_parts_custody": 2}))
        identify = identity(first["installation"])
        indexed = {r["source"]: r for r in proof["rows"]}
        self.assertEqual(list(indexed), sorted(identify(FIGURES, uid(i)) for i in (50, 51, 52)))
        completed = indexed[identify(FIGURES, uid(50))]
        self.assertEqual(completed["earlier"]["disposition"], "held_for_repair")
        self.assertEqual(completed["later"]["disposition"], "completion_history")
        self.assertEqual(completed["later"]["completion"], identify(RECEIPTS, uid(80)))
        self.assertEqual(len({r["later"]["unit"] for r in proof["rows"]}), 3)
        for row in proof["rows"]:
            self.assertEqual(row["later"]["catalog"], identify("minifigs", 5))
            self.assertEqual(row["later"]["inventory_candidates"], [identify("inventory_items", 13)])
        for private in ("Figure-3", "Example Blue", "A-02", "2026-", uid(1), uid(50), uid(80), uid(100)):
            self.assertNotIn(private, encode(proof))
        report = reconciliation_report(earlier, later)
        self.assertEqual(report["changes"]["figure_custody"], controls)
        self.assertFalse(any(value for key, value in report.items() if key.endswith("_allowed")))
        for label in ("source", "catalog", "intake", "unit", "number", "condition", "completion", "lot"):
            value = completed["source"] if label == "source" else completed["later"][label]
            self.assertNotIn(value, encode(report))
        rows(second, FIGURES).reverse()
        self.assertEqual(proof, comparison(first, second))

    def test_equal_count_key_replacement_exposes_reused_unit_and_receipt_on_both_rows(self):
        first = complete(held())
        second = deepcopy(first)
        rows(second, FIGURES)[0]["pending_id"] = uid(70)
        proof = comparison(first, second)
        self.assertEqual(proof["controls"]["transitions"], dict(added=1, removed=1))
        for row in proof["rows"]:
            self.assertIn("shared_intake_unit", row["reasons"])
            self.assertIn("shared_completion_receipt", row["reasons"])
            self.assertIsNone(row["earlier" if row["transition"] == "added" else "later"])

    def test_identity_changes_under_one_key_including_catalog_only(self):
        for stream, field, value, change in (
            (FIGURES, "unit_index", 2, "unit"), (FIGURES, "intake_request_id", uid(2), "intake"),
            (FIGURES, "condition", "N", "condition"), (FIGURES, "minifig_no", "Changed", "number"),
            ("minifigs", "minifig_id", 90, "catalog"),
        ):
            with self.subTest(field=field):
                second = held()
                rows(second, stream)[0][field] = value
                row, = comparison(held(), second)["rows"]
                self.assertEqual(row["transition"], "changed_identity")
                self.assertIn(change, row["changed_fields"])
                self.assertNotIn("Changed", encode(row))

    def test_exact_unique_catalog_and_condition_sensitive_inventory_candidates(self):
        for numbers, reason in (([], "missing_catalog"), (["FIGURE-3"], "catalog_case_mismatch"),
                                (["Figure-3", "Figure-3"], "ambiguous_catalog"),
                                (["Figure-3", "FIGURE-3"], "ambiguous_catalog")):
            with self.subTest(numbers=numbers):
                bundle = held()
                rows(bundle, "minifigs")[:] = [dict(minifig_id=i, minifig_num=n) for i, n in enumerate(numbers, 1)]
                rows(bundle, "inventory_items")[-1]["condition"] = "N"
                row, = comparison(bundle)["rows"]
                self.assertIsNone(row["earlier"]["catalog"])
                self.assertIn(reason, row["earlier"]["reasons"])
                self.assertEqual("catalog_case_collision" in row["earlier"]["reasons"], len(set(numbers)) > 1)
                self.assertEqual(row["earlier"]["inventory_candidates"], [])

    def test_duplicate_evidence_flags_every_participant_and_cross_role_reuse(self):
        bundle = complete(held())
        figures = rows(bundle, FIGURES)
        figures.append(dict(figures[0], pending_id=uid(55)))
        figures.append(dict(rows(held(), FIGURES)[0], pending_id=uid(56), intake_request_id=uid(80)))
        proof = comparison(bundle)
        for side in ("earlier", "later"):
            self.assertEqual(proof["controls"][side]["reason_counts"], dict(
                shared_intake_unit=2, shared_completion_receipt=2, receipt_role_conflict=3,
                verify_awaiting_parts_custody=1))
        bundle = complete(held())
        rows(bundle, FIGURES)[0]["completion_request_id"] = uid(1)
        self.assertIn("receipt_role_conflict", comparison(bundle)["rows"][0]["reasons"])

    def test_missing_fenced_and_changed_payload_evidence_for_both_roles(self):
        for index, role in enumerate(("intake", "completion")):
            with self.subTest(role=role):
                first, second = complete(held()), complete(held())
                rows(first, RECEIPTS)[index]["has_request_payload"] = False
                rows(second, RECEIPTS)[index]["has_response_payload"] = False
                result = compare_snapshots(*captures(first, second))
                self.assertEqual(result["streams"][RECEIPTS]["changed"], 0)
                self.assertEqual(result["review"]["figure_custody"], 1)
                row, = result["figure_custody"]["rows"]
                self.assertIn(role + "_receipt", row["changed_fields"])
                for side in ("earlier", "later"):
                    self.assertIn("fenced_" + role + "_receipt", row[side]["reasons"])
                    self.assertEqual(row[side][role + "_receipt"], dict(disposition="fenced",
                                                                       has_request_payload=side == "later",
                                                                       has_response_payload=side == "earlier"))
                rows(first, RECEIPTS).pop(index)
                missing, = comparison(first, complete(held()))["rows"]
                self.assertIsNone(missing["earlier"][role + "_receipt"])
                self.assertIn("missing_" + role + "_receipt", missing["reasons"])
                self.assertEqual(missing["later"][role + "_receipt"]["disposition"], "historical")

    def test_reversal_and_completion_timing_compare_instants(self):
        first = complete(held())
        row, = comparison(first, held())["rows"]
        self.assertEqual(row["transition"], "completion_reversed")
        row, = comparison(held(), first)["rows"]
        self.assertIn("completion_by_earlier_capture", row["reasons"])
        row, = comparison(first, complete(held(), "2026-01-02T10:00:00+01:00"))["rows"]
        self.assertEqual(row["transition"], "unchanged_completion")
        self.assertEqual(row["reasons"], [])
        row, = comparison(first, complete(held(), "2026-01-04T10:00:01Z"))["rows"]
        self.assertEqual(row["transition"], "changed_completion")
        self.assertEqual(row["changed_fields"], ["completion_time"])
        self.assertIn("completion_after_capture", row["later"]["reasons"])

    def test_unchanged_destination_must_be_possible_at_completion(self):
        for added, reason in (("2026-01-31T10:00:00", "destination_created_after_completion"),
                              ("2026-01-02T23:00:00.000001", "destination_created_after_completion"),
                              ("2026-01-02T23:00:00", None), (None, "missing_destination_creation_time")):
            with self.subTest(added=added):
                first = complete(held(), "2026-01-02T10:00:00+01:00")
                rows(first, "inventory_items")[-1]["date_added"] = added
                result = compare_snapshots(*captures(first))
                row, = result["figure_custody"]["rows"]
                self.assertEqual(row["transition"], "unchanged_completion")
                self.assertEqual(row["reasons"], [reason] if reason else [])
                self.assertEqual(result["review"].get("figure_custody", 0), int(bool(reason)))

    def test_changed_receipt_or_destination_never_restores_or_credits_stock(self):
        for patch, reason in ((dict(inventory_id=None), "unlinked_destination"),
                              (dict(inventory_id=88), "missing_destination"),
                              (dict(inventory_id=11), "destination_identity_mismatch"),
                              (dict(original_inventory_id=12), "destination_differs_from_original"),
                              (dict(completion_request_id=uid(83)), "missing_completion_receipt")):
            with self.subTest(reason=reason):
                second = complete(held())
                rows(second, FIGURES)[0].update(patch)
                row, = comparison(complete(held()), second)["rows"]
                self.assertEqual(row["transition"], "changed_completion")
                self.assertIn(reason, row["later"]["reasons"])
        second = complete(held())
        rows(second, "inventory_items")[-1].update(date_added="2026-01-03T10:00:00", quantity=2)
        rows(second, "inventory_locations")[-1]["quantity"] = 2
        result = compare_snapshots(*captures(complete(held()), second))
        row, = result["figure_custody"]["rows"]
        self.assertEqual(row["transition"], "changed_completion")
        self.assertIn("rebound_destination", row["reasons"])
        for key in ("lots", "placements"):
            self.assertEqual(result[key]["excess"], 1)
            self.assertEqual(result["review"]["unexplained_" + key], 1)
