"""Fictional operator counts against translated opening positions."""

from copy import deepcopy
from unittest import TestCase

from examples import example, uid
from opening import opening_plan
from physical_evidence import physical_found, physical_report, physical_worksheet
from snapshot import decode, encode
from verify_opening_custody import capture, snapshot


RELEASE = "ab" * 20
AS_OF = "2026-01-07T20:30:00Z"


def count(template, quantity, evidence=1):
    return dict(template, evidence_id=uid(evidence), witness_id=uid(100),
                observed_at="2026-01-07T14:15:00-06:00", counted_units=quantity)


def report(plan, rows):
    return physical_report(plan, rows, release=RELEASE, as_of=AS_OF)


class PhysicalEvidenceTests(TestCase):
    def setUp(self):
        self.plan = opening_plan(capture(0))
        self.sheet = physical_worksheet(self.plan, release=RELEASE)
        self.first, self.second = [r for r in self.sheet if r["identity"]["item_type"] == "PART"]
        self.sets = [r for r in self.sheet if r["identity"]["item_type"] == "SET"]

    def test_blind_worksheet_and_empty_inventory_evidence(self):
        self.assertEqual(len(self.sheet), 4)
        self.assertEqual([self.first["bin_code"], self.second["bin_code"]], ["A-01", "A-02"])
        self.assertEqual(self.first["identity"]["color_name"], "Example Blue")
        self.assertEqual(self.first["lot"], self.second["lot"])
        for row in self.sheet:
            self.assertNotIn("quantity", row)
            for k in ("counted_units", "observed_at", "evidence_id", "witness_id"):
                self.assertIsNone(row[k])
        with self.assertRaises(ValueError):
            report(self.plan, self.sheet)
        empty = report(self.plan, [])
        self.assertEqual(empty["controls"]["unknown_units"], 5)
        self.assertEqual(empty["controls"]["witnessed_units"], 0)
        self.assertEqual(empty["controls"]["shortage_units"], 0)
        self.assertTrue(all(p["counted_units"] is None and p["outstanding"] == ["missing_count"]
                            for p in empty["positions"]))

    def test_all_counts_reconcile_without_granting_authority_or_releasing_claims(self):
        rows = [count(self.first, 2), count(self.second, 1, 2),
                count(self.sets[0], 1, 3), count(self.sets[1], 1, 4)]
        result = report(self.plan, rows)
        self.assertEqual(result, report(self.plan, rows[::-1]))
        self.assertEqual(result, decode(encode(result).encode()))
        self.assertEqual(result["outcome"], "hold")
        for action in ("posting", "opening", "publish", "promotion", "replay", "cutover"):
            self.assertFalse(result[action + "_allowed"])
        controls = result["controls"]
        self.assertEqual((controls["recorded_units"], controls["witnessed_units"]), (5, 5))
        self.assertEqual((controls["unknown_units"], controls["outstanding_positions"]), (0, 0))
        held, = [p for p in result["positions"] if p["build_units"]]
        self.assertEqual((held["build_units"], held["customer_units"], held["witnessed_units"]), (1, 1, 2))
        self.assertEqual(report(self.plan, rows)["observations_sha256"], result["observations_sha256"])
        self.assertNotEqual(report(self.plan, rows[1:])["observations_sha256"], result["observations_sha256"])

    def test_zero_is_a_count_and_equal_totals_do_not_cancel_an_error_in_another_bin(self):
        data = report(self.plan, [count(self.first, 3), count(self.second, 0, 2)])
        controls = data["controls"]
        self.assertEqual((controls["counted_units"], controls["witnessed_units"], controls["unknown_units"]), (3, 2, 2))
        self.assertEqual((controls["shortage_units"], controls["excess_units"]), (1, 1))
        self.assertEqual((controls["mismatched_positions"], controls["outstanding_positions"]), (2, 4))
        zero, = [row for row in data["positions"] if row["counted_units"] == 0]
        self.assertEqual(zero["outstanding"], ["shortage"])
        self.assertEqual(zero["unknown_units"], 0)

    def test_unexpected_stock_never_fills_shortages_or_credits_a_similar_set(self):
        lot = self.sets[0]["lot"]
        blank = physical_found(self.plan, lot, self.first["location_id"], release=RELEASE)
        extra = count(blank, 1)
        data = report(self.plan, [extra, count(self.sets[0], 0, 2)])
        self.assertEqual(data["found"], [extra])
        self.assertEqual(data["controls"]["witnessed_units"], 0)
        self.assertEqual(data["controls"]["unknown_units"], 4)
        self.assertEqual(data["controls"]["excess_units"], 1)
        self.assertEqual(data["controls"]["shortage_units"], 1)
        for invalid in ([extra, count(blank, 1, 2)], [count(blank, 0)],
                        [dict(extra, location_id=uid(3))], [dict(extra, lot=uid(3))],
                        [dict(count(self.first, 3), position_id=None)]):
            with self.assertRaises(ValueError):
                report(self.plan, invalid)
        with self.assertRaises(ValueError):
            physical_found(self.plan, lot, self.second["location_id"], release=RELEASE)

    def test_picked_and_disputed_custody_do_not_establish_losses_or_surplus(self):
        for stage in (1, 2):
            plan = opening_plan(capture(stage))
            row = physical_worksheet(plan, release=RELEASE)[0]
            result = report(plan, [count(row, 1)])
            position, = [p for p in result["positions"] if p["counted_units"] is not None]
            self.assertEqual(position["uncompared_units"], 1)
            self.assertEqual(position["unknown_units"], position["recorded_units"])
            self.assertEqual(result["controls"]["mismatched_positions"], 0)
            self.assertEqual(result["controls"]["witnessed_units"], 0)
            if stage == 1:
                self.assertIn("picked_custody", position["outstanding"])
                self.assertEqual((position["customer_units"], position["picked_units"]), (1, 1))
            else:
                self.assertIn("custody_review", position["outstanding"])

    def test_unplaced_units_do_not_gain_a_witness_or_lose_unassigned_claims(self):
        bundle = example()
        bundle["sources"]["inventory_locations"]["rows"].pop(0)
        plan = opening_plan(snapshot(bundle))
        result = report(plan, [])
        unplaced, = [p for p in result["positions"] if p["location_id"] is None]
        self.assertEqual(unplaced["unknown_units"], 2)
        self.assertIn("unplaced", unplaced["outstanding"])
        self.assertEqual(result["controls"]["unassigned_claim_units"], 2)
        self.assertEqual(result["controls"]["customer_units"], 1)
        self.assertEqual(result["controls"]["build_units"], 1)
        rows = physical_worksheet(plan, release=RELEASE)
        self.assertNotIn(unplaced["position_id"], {r["position_id"] for r in rows})
        with self.assertRaises(ValueError):
            report(plan, [dict(count(rows[0], 2), position_id=unplaced["position_id"])])

    def test_ambiguous_bin_or_duplicate_placement_cannot_be_counted_twice(self):
        for source, updates in (("locations", {"location_code": "a-01"}),
                                ("locations", {"is_archived": True}),
                                ("inventory_locations", {"location_id": 21})):
            bundle = example()
            bundle["sources"][source]["rows"][1].update(updates)
            plan = opening_plan(snapshot(bundle))
            choices = physical_worksheet(plan, release=RELEASE)
            self.assertFalse(any(r["lot"] == self.first["lot"] and
                                 (source == "inventory_locations" or r["bin_code"] == "A-02") for r in choices))
            self.assertTrue(any("unverified_bin" in p["outstanding"] for p in report(plan, [])["positions"]))

    def test_duplicate_evidence_or_position_and_changed_plan_are_rejected(self):
        row = count(self.first, 2)
        for rows in ([row, count(self.first, 1, 2)], [row, count(self.second, 1)]):
            with self.assertRaises(ValueError):
                report(self.plan, rows)
        with self.assertRaises(ValueError):
            report(opening_plan(capture(1)), [row])
        altered = deepcopy(self.plan)
        altered["positions"][0]["quantity"] += 1
        with self.assertRaises(ValueError):
            report(altered, [row])

    def test_identity_and_count_fields_are_exact_and_typed(self):
        item = next(r for r in self.sets if r["identity"]["has_box"])
        row = count(item, 1)
        for change in (dict(counted_units=True), dict(counted_units=-1), dict(counted_units=1.0),
                       dict(counted_units="1"), dict(counted_units=2**63), dict(evidence_id=uid(0)),
                       dict(witness_id=""), dict(unknown=""), dict(bin_code="wrong"),
                       dict(location_id=self.first["location_id"]), dict(position_id=self.first["position_id"]),
                       dict(lot=self.first["lot"]), dict(identity=dict(item["identity"], has_box=1)),
                       dict(identity=dict(item["identity"], has_instructions=False)), dict(identity={}),
                       dict(release="cc" * 20), dict(plan_sha256="0" * 64)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                report(self.plan, [dict(row, **change)])
        for invalid in (None, {}, (), [None], [dict(row, identity=None)], [{}]):
            with self.assertRaises(ValueError):
                report(self.plan, invalid)

    def test_evidence_window_compares_instants_and_requires_full_release(self):
        row = count(self.first, 0)
        for value in ("2026-01-02T21:59:59+02:00", "2026-01-07T16:00:00-05:00", "2026-01-07T20:00:00", None):
            with self.assertRaises(ValueError):
                report(self.plan, [dict(row, observed_at=value)])
        for value in ("2026-01-01T00:00:00Z", "2026-01-07", False):
            with self.assertRaises(ValueError):
                physical_report(self.plan, [], release=RELEASE, as_of=value)
        for release in ("0000000", "a" * 41, "z" * 40, None, 1):
            with self.assertRaises(ValueError):
                physical_worksheet(self.plan, release=release)
